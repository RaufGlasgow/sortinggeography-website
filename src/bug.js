// Player bug reports from the 1.0.4 app (owner, 1 Jan 2027: "we should NEVER
// have released the game without a bug reporting process").
//
// The worker only STORES reports. It holds no GitHub token: the Mac pulls them
// (GET /api/bug/pending, /api/bug/screenshot/<id>), opens the GitHub issues
// itself with the signed-in `gh` CLI, then acknowledges them (POST /api/bug/ack).
//
// The app side (packages/sort_platform/lib/src/bug_report/ in the game repo):
//   POST /api/bug, Authorization: Bearer <SG_BUG_WEBHOOK_TOKEN>, JSON
//   { description, screenshot?, screenshot_type?, email?, timestamp,
//     device_info: { platform, model, os_version, app_version, build_number,
//                    dataset_version, network_status, game_language } }
// It reads 200/201 as sent (shows reference_id), 400/413/422 as rejected
// (dropped: retrying cannot help), 401/403 and 429 and anything else as
// "keep it queued and try later". So a report that COULD be stored later
// (missing binding, missing secret, KV down) must never answer 4xx-rejected.
//
// Report text is never logged: not on success, not on failure.
//
// Storage, one KV namespace BUG_REPORTS, 90 days each:
//   r:<13-digit ms time>-<id>  the report JSON (keys sort oldest first)
//   s:<id>                     the screenshot PNG bytes, when one was sent
//
// Two different secrets: BUG_WEBHOOK_TOKEN is built into the app, so anyone
// can dig it out of the binary; it only lets a caller ADD reports, rate
// limited per IP. BUG_PULL_TOKEN reads them (they may hold an email address)
// and lives only on the Mac. If the two are ever the same value, pulling is
// refused: the app's token must never read reports.
//
// For the Mac's puller: KV lists are eventually consistent (a new key can
// show up in a list up to a minute late, a deleted one can linger). So use
// `after` only to page through ONE pull (pass the last_key the previous page
// returned), start every pull with no `after`, rely on ack for "done", and
// skip a report whose id already has an issue.

import { secretsEqual } from './token.js';
import { readCapped } from './security.js';

export const BUG_TTL_SECONDS = 90 * 24 * 60 * 60;
export const DESCRIPTION_MIN = 10;      // the app's BugReport.minDescriptionLength
export const DESCRIPTION_MAX = 5000;    // the app's BugReport.maxDescriptionLength
export const SCREENSHOT_MAX_BYTES = 2 * 1024 * 1024; // decoded PNG
// Base64 of the largest screenshot, plus room for the rest of the report.
export const BUG_BODY_MAX_BYTES = Math.ceil(SCREENSHOT_MAX_BYTES / 3) * 4 + 64 * 1024;
export const ACK_BODY_MAX_BYTES = 16 * 1024;
export const PULL_PAGE = 50;
export const ACK_MAX_KEYS = 100;
export const EMAIL_MAX = 254;
export const DEVICE_FIELD_MAX = 200;
export const DEVICE_FIELDS = ['platform', 'model', 'os_version', 'app_version', 'build_number',
  'dataset_version', 'network_status', 'game_language'];

export const REPORT_KEY_RE = /^r:\d{13}-[a-z2-7]{12}$/;
const ID_RE = /^[a-z2-7]{12}$/;
const B64_RE = /^[A-Za-z0-9+/]*={0,2}$/;
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/; // the app's _emailShape
const PNG_MAGIC = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const JSON_HEADERS = { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' };

function json(status, body, extra = {}) {
  return new Response(JSON.stringify(body), { status, headers: { ...JSON_HEADERS, ...extra } });
}
function fail(status, error) {
  return json(status, { success: false, error });
}

function bearer(request) {
  const auth = request.headers.get('Authorization') || '';
  return auth.startsWith('Bearer ') ? auth.slice('Bearer '.length) : '';
}

// 12 characters of base32 (60 random bits): the report id, also the player's
// reference ("SG-" + upper case).
function newId() {
  const alphabet = 'abcdefghijklmnopqrstuvwxyz234567';
  const bytes = crypto.getRandomValues(new Uint8Array(12));
  let s = '';
  for (const b of bytes) s += alphabet[b & 31];
  return s;
}

// Control characters out; description keeps its line breaks and tabs.
function clean(s, keepLines) {
  return keepLines
    ? s.replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '')
    : s.replace(/[\u0000-\u001F\u007F]/g, ' ');
}

// What a player sees as "one character": Flutter's maxLength counts grapheme
// clusters, JavaScript's .length counts UTF-16 units, so an emoji-heavy report
// the app allowed could look too long here. Count graphemes only when needed.
function graphemes(s) {
  if (s.length <= DESCRIPTION_MAX) return s.length;
  if (s.length > DESCRIPTION_MAX * 8) return Infinity; // no real report is this long
  let n = 0;
  for (const _ of new Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(s)) n += 1;
  return n;
}

function decodeBase64(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

// Returns { report, png } or { error } naming the first bad field. Unknown
// top-level and device fields are dropped, never stored.
export function validateBugReport(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return { error: 'body must be a JSON object' };

  if (typeof body.description !== 'string') return { error: 'description is required' };
  const description = clean(body.description, true).trim();
  if (description.length < DESCRIPTION_MIN) return { error: `description must be at least ${DESCRIPTION_MIN} characters` };
  if (graphemes(description) > DESCRIPTION_MAX) return { error: `description must be at most ${DESCRIPTION_MAX} characters` };

  let email = null;
  if (body.email != null) {
    if (typeof body.email !== 'string') return { error: 'email must be a string' };
    const e = body.email.trim();
    if (e) {
      if (e.length > EMAIL_MAX || !EMAIL_RE.test(e)) return { error: 'email is not an email address' };
      email = e;
    }
  }

  if (typeof body.timestamp !== 'string' || body.timestamp.length > 40 || Number.isNaN(Date.parse(body.timestamp))) {
    return { error: 'timestamp must be an ISO-8601 time' };
  }
  const timestamp = new Date(Date.parse(body.timestamp)).toISOString();

  const di = body.device_info;
  if (!di || typeof di !== 'object' || Array.isArray(di)) return { error: 'device_info must be an object' };
  const device_info = {};
  for (const k of DEVICE_FIELDS) {
    const v = di[k];
    if (v == null) { device_info[k] = ''; continue; }
    if (typeof v !== 'string') return { error: `device_info.${k} must be a string` };
    if (v.length > DEVICE_FIELD_MAX) return { error: `device_info.${k} is too long` };
    device_info[k] = clean(v, false).trim();
  }

  let png = null;
  if (body.screenshot != null) {
    if (typeof body.screenshot !== 'string') return { error: 'screenshot must be base64 text' };
    if (body.screenshot_type != null && body.screenshot_type !== 'image/png') return { error: 'screenshot_type must be image/png' };
    const b64 = body.screenshot.replace(/\s+/g, '');
    if (b64.length === 0 || b64.length % 4 !== 0 || !B64_RE.test(b64)) return { error: 'screenshot is not base64' };
    if ((b64.length / 4) * 3 - (b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0) > SCREENSHOT_MAX_BYTES) {
      return { error: 'screenshot is larger than 2 MB' };
    }
    try { png = decodeBase64(b64); } catch { return { error: 'screenshot is not base64' }; }
    if (png.length < PNG_MAGIC.length || PNG_MAGIC.some((b, i) => png[i] !== b)) return { error: 'screenshot is not a PNG' };
  } else if (body.screenshot_type != null && body.screenshot_type !== 'image/png') {
    return { error: 'screenshot_type must be image/png' };
  }

  return { report: { description, email, timestamp, device_info }, png };
}

// POST /api/bug ----------------------------------------------------------------
export async function handleBugReport(request, env) {
  // Not set up yet: 503, which the app keeps queued (nothing is lost).
  if (!env.BUG_REPORTS || !env.BUG_LIMIT || !env.BUG_WEBHOOK_TOKEN) {
    return fail(503, 'Bug reports are not open right now.');
  }
  // Rate limit first, so guessing the token is rate limited too.
  const ip = request.headers.get('CF-Connecting-IP') || 'unknown';
  const { success: allowed } = await env.BUG_LIMIT.limit({ key: ip });
  if (!allowed) return fail(429, 'Too many reports. Please wait a minute.');

  if (!secretsEqual(bearer(request), env.BUG_WEBHOOK_TOKEN)) return fail(401, 'Unauthorized');

  if (!(request.headers.get('Content-Type') || '').toLowerCase().startsWith('application/json')) {
    return fail(400, 'Content-Type must be application/json');
  }
  if (Number(request.headers.get('Content-Length') || 0) > BUG_BODY_MAX_BYTES) return fail(413, 'Report too large');
  const text = await readCapped(request, BUG_BODY_MAX_BYTES);
  if (text === null) return fail(413, 'Report too large');

  let body;
  try { body = JSON.parse(text); } catch { return fail(400, 'Body must be valid JSON'); }
  const { report, png, error } = validateBugReport(body);
  if (error) return fail(400, error);

  const id = newId();
  const receivedAt = Date.now();
  const key = `r:${String(receivedAt).padStart(13, '0')}-${id}`;
  const stored = {
    id,
    reference_id: `SG-${id.toUpperCase()}`,
    received_at: new Date(receivedAt).toISOString(),
    has_screenshot: png !== null,
    ...report,
  };
  try {
    // Screenshot first: a report must never point at a screenshot that is not there.
    if (png) await env.BUG_REPORTS.put(`s:${id}`, png, { expirationTtl: BUG_TTL_SECONDS });
    await env.BUG_REPORTS.put(key, JSON.stringify(stored), { expirationTtl: BUG_TTL_SECONDS });
  } catch {
    return fail(503, 'Could not save the report. Please try again later.');
  }
  return json(201, { success: true, reference_id: stored.reference_id, id });
}

// GET /api/bug/health ----------------------------------------------------------
export function handleBugHealth(env) {
  return json(200, { ok: true, token_configured: !!env.BUG_WEBHOOK_TOKEN, kv: !!env.BUG_REPORTS });
}

// The Mac's side -----------------------------------------------------------------
// Fails closed: no pull secret, or the pull secret equal to the app's token,
// and nothing is readable.
function pullAllowed(request, env) {
  if (!env.BUG_PULL_TOKEN) return false;
  if (env.BUG_WEBHOOK_TOKEN && secretsEqual(env.BUG_PULL_TOKEN, env.BUG_WEBHOOK_TOKEN)) return false;
  return secretsEqual(bearer(request), env.BUG_PULL_TOKEN);
}

// GET /api/bug/pending?after=<key>: up to 50 reports after <key>, oldest first.
export async function handleBugPending(request, env) {
  if (!pullAllowed(request, env)) return fail(401, 'Unauthorized');
  if (!env.BUG_REPORTS) return fail(503, 'BUG_REPORTS is not bound');
  const after = new URL(request.url).searchParams.get('after') || '';
  if (after && !REPORT_KEY_RE.test(after)) return fail(400, 'after must be a report key');

  // KV lists keys in byte order, which for r:<13-digit time> is oldest first.
  const names = [];
  let cursor;
  let more = false;
  do {
    const page = await env.BUG_REPORTS.list({ prefix: 'r:', ...(cursor ? { cursor } : {}) });
    for (const k of page.keys) {
      if (k.name <= after || !REPORT_KEY_RE.test(k.name)) continue;
      if (names.length === PULL_PAGE) { more = true; break; }
      names.push(k.name);
    }
    cursor = page.list_complete ? null : page.cursor;
  } while (cursor && !more);
  if (cursor) more = true;

  const reports = [];
  for (const key of names) {
    const value = await env.BUG_REPORTS.get(key);
    if (!value) continue; // expired or acknowledged between list and get
    try { reports.push({ key, ...JSON.parse(value) }); } catch { /* skip unreadable */ }
  }
  return json(200, { reports, more, last_key: names.length ? names[names.length - 1] : (after || null) });
}

// GET /api/bug/screenshot/<id>: the PNG bytes.
export async function handleBugScreenshot(request, env, id) {
  if (!pullAllowed(request, env)) return fail(401, 'Unauthorized');
  if (!env.BUG_REPORTS) return fail(503, 'BUG_REPORTS is not bound');
  if (!ID_RE.test(id)) return fail(400, 'Not a report id');
  const png = await env.BUG_REPORTS.get(`s:${id}`, 'arrayBuffer');
  if (!png) return fail(404, 'No screenshot');
  return new Response(png, { status: 200, headers: { 'Content-Type': 'image/png', 'Cache-Control': 'no-store' } });
}

// POST /api/bug/ack {keys:[...]}: the Mac has opened issues for these; delete
// each report and its screenshot. Deleting a key that is already gone is fine.
export async function handleBugAck(request, env) {
  if (!pullAllowed(request, env)) return fail(401, 'Unauthorized');
  if (!env.BUG_REPORTS) return fail(503, 'BUG_REPORTS is not bound');
  const text = await readCapped(request, ACK_BODY_MAX_BYTES);
  if (text === null) return fail(413, 'Too large');
  let body;
  try { body = JSON.parse(text); } catch { return fail(400, 'Body must be valid JSON'); }
  const keys = body && Array.isArray(body.keys) ? body.keys : null;
  if (!keys || keys.length === 0 || keys.length > ACK_MAX_KEYS) return fail(400, `keys must list 1-${ACK_MAX_KEYS} report keys`);
  if (!keys.every((k) => typeof k === 'string' && REPORT_KEY_RE.test(k))) return fail(400, 'keys must be report keys');
  const unique = [...new Set(keys)];
  for (const k of unique) {
    await env.BUG_REPORTS.delete(`s:${k.slice(-12)}`);
    await env.BUG_REPORTS.delete(k);
  }
  return json(200, { ok: true, removed: unique.length });
}
