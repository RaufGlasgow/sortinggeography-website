// Player bug reports (1.0.4 app -> POST /api/bug) and the Mac's pull of them
// (src/bug.js). Plain Node: `node --test scripts/test_bug.mjs`. The real worker
// is driven with a fake KV store and a fake rate limiter; nothing leaves the Mac.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import worker from '../src/worker.js';
import { BUG_TTL_SECONDS, SCREENSHOT_MAX_BYTES, DESCRIPTION_MAX, REPORT_KEY_RE } from '../src/bug.js';

const SITE = 'https://sortinggeography.com';
const APP_TOKEN = 'app-token-for-tests';
const PULL_TOKEN = 'pull-token-for-tests';
const PNG_MAGIC = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];

function fakeKV() {
  const m = new Map();
  return {
    m,
    puts: [],
    async get(k, type) {
      if (!m.has(k)) return null;
      const v = m.get(k);
      if (type === 'arrayBuffer') return v instanceof Uint8Array ? v.buffer.slice(v.byteOffset, v.byteOffset + v.byteLength) : new TextEncoder().encode(v).buffer;
      return typeof v === 'string' ? v : new TextDecoder().decode(v);
    },
    async put(k, v, opts) { m.set(k, v); this.puts.push([k, opts]); },
    async delete(k) { m.delete(k); },
    // Real KV lists in byte order, in pages; a small page size tests the cursor.
    async list({ prefix = '', cursor } = {}) {
      const all = [...m.keys()].filter((k) => k.startsWith(prefix)).sort();
      const start = cursor ? Number(cursor) : 0;
      const keys = all.slice(start, start + 7).map((name) => ({ name }));
      const end = start + 7 >= all.length;
      return { keys, list_complete: end, ...(end ? {} : { cursor: String(start + 7) }) };
    },
  };
}

function fakeLimit(max = 1000) {
  const seen = new Map();
  return { seen, async limit({ key }) { const n = (seen.get(key) || 0) + 1; seen.set(key, n); return { success: n <= max }; } };
}

function envWith(extra = {}) {
  return { BUG_REPORTS: fakeKV(), BUG_LIMIT: fakeLimit(), BUG_WEBHOOK_TOKEN: APP_TOKEN, BUG_PULL_TOKEN: PULL_TOKEN, ...extra };
}

const ctx = () => ({ waitUntil() {} });

function pngBase64(extraBytes = 32) {
  const bytes = new Uint8Array(PNG_MAGIC.length + extraBytes);
  bytes.set(PNG_MAGIC);
  return Buffer.from(bytes).toString('base64');
}

// Exactly what the app's BugReport.toJson() sends.
function appReport(over = {}) {
  return {
    description: 'The map froze after I sorted Chile.',
    screenshot: pngBase64(),
    screenshot_type: 'image/png',
    email: 'player@example.com',
    device_info: {
      platform: 'ios', model: 'iPhone15,2', os_version: 'iOS 18.2', app_version: '1.0.4',
      build_number: '42', dataset_version: '2026.12', network_status: 'unknown', game_language: 'en',
    },
    timestamp: '2027-01-01T11:00:00.000Z',
    ...over,
  };
}

async function post(env, body, { token = APP_TOKEN, ip = '203.0.113.1', type = 'application/json; charset=utf-8' } = {}) {
  const headers = { 'Content-Type': type, 'CF-Connecting-IP': ip };
  if (token !== null) headers.Authorization = `Bearer ${token}`;
  const res = await worker.fetch(new Request(`${SITE}/api/bug`, {
    method: 'POST', headers, body: typeof body === 'string' ? body : JSON.stringify(body),
  }), env, ctx());
  return res;
}

async function pull(env, path, { token = PULL_TOKEN, method = 'GET', body } = {}) {
  const headers = token === null ? {} : { Authorization: `Bearer ${token}` };
  if (body) headers['Content-Type'] = 'application/json';
  return worker.fetch(new Request(`${SITE}${path}`, { method, headers, body: body && JSON.stringify(body) }), env, ctx());
}

const reportKeys = (env) => [...env.BUG_REPORTS.m.keys()].filter((k) => k.startsWith('r:')).sort();

// ---- POST /api/bug -----------------------------------------------------------
test('a good report from the app is stored with its screenshot, 90 days each, and answered 201 with a reference', async () => {
  const env = envWith();
  const res = await post(env, appReport());
  assert.equal(res.status, 201);
  const body = await res.json();
  assert.equal(body.success, true);
  assert.match(body.reference_id, /^SG-[A-Z2-7]{12}$/);
  assert.equal(body.reference_id, `SG-${body.id.toUpperCase()}`);

  const [key] = reportKeys(env);
  assert.match(key, REPORT_KEY_RE);
  assert.ok(key.endsWith(`-${body.id}`));
  const stored = JSON.parse(env.BUG_REPORTS.m.get(key));
  assert.equal(stored.description, 'The map froze after I sorted Chile.');
  assert.equal(stored.email, 'player@example.com');
  assert.equal(stored.timestamp, '2027-01-01T11:00:00.000Z');
  assert.equal(stored.has_screenshot, true);
  assert.equal(stored.device_info.dataset_version, '2026.12');
  assert.equal(stored.screenshot, undefined, 'the screenshot is stored on its own key, not in the report');

  const png = env.BUG_REPORTS.m.get(`s:${body.id}`);
  assert.deepEqual([...png.slice(0, 8)], PNG_MAGIC);
  for (const [, opts] of env.BUG_REPORTS.puts) assert.equal(opts.expirationTtl, BUG_TTL_SECONDS);
  assert.equal(BUG_TTL_SECONDS, 90 * 24 * 3600);
});

test('the child path (no email, no screenshot) is stored too; unknown fields are dropped', async () => {
  const env = envWith();
  const r = appReport({ extra: 'x', device_info: { ...appReport().device_info, user_id: 'nope' } });
  delete r.email; delete r.screenshot; delete r.screenshot_type;
  const res = await post(env, r);
  assert.equal(res.status, 201);
  const stored = JSON.parse(env.BUG_REPORTS.m.get(reportKeys(env)[0]));
  assert.equal(stored.email, null);
  assert.equal(stored.has_screenshot, false);
  assert.equal(stored.extra, undefined);
  assert.equal(stored.device_info.user_id, undefined);
  assert.equal([...env.BUG_REPORTS.m.keys()].filter((k) => k.startsWith('s:')).length, 0);
});

test('missing or wrong app token: 401 and nothing stored', async () => {
  for (const token of [null, '', 'wrong-token-for-tests', PULL_TOKEN]) {
    const env = envWith();
    const res = await post(env, appReport(), { token });
    assert.equal(res.status, 401, `token ${token}`);
    assert.equal(env.BUG_REPORTS.m.size, 0);
  }
});

test('not set up yet (no secret, KV or limiter): 503, which the app keeps queued', async () => {
  for (const missing of ['BUG_WEBHOOK_TOKEN', 'BUG_REPORTS', 'BUG_LIMIT']) {
    const res = await post(envWith({ [missing]: undefined }), appReport());
    assert.equal(res.status, 503, missing);
  }
});

test('invalid or oversize fields: 400 and nothing stored', async () => {
  const bad = {
    'short description': { description: 'too short' },
    'long description': { description: 'x'.repeat(DESCRIPTION_MAX + 1) },
    'description not text': { description: 42 },
    'no description': { description: undefined },
    'bad email': { email: 'not-an-email' },
    'long email': { email: `${'a'.repeat(250)}@example.com` },
    'no timestamp': { timestamp: undefined },
    'bad timestamp': { timestamp: 'yesterday' },
    'no device_info': { device_info: undefined },
    'device_info array': { device_info: [] },
    'device field not text': { device_info: { ...appReport().device_info, model: 7 } },
    'device field too long': { device_info: { ...appReport().device_info, model: 'm'.repeat(201) } },
    'screenshot not base64': { screenshot: 'not base64!!' },
    'screenshot bad padding': { screenshot: 'abc' },
    'screenshot not PNG': { screenshot: Buffer.from('GIF89a not a png at all').toString('base64') },
    'screenshot over 2 MB': { screenshot: pngBase64(SCREENSHOT_MAX_BYTES) },
    'screenshot_type jpeg': { screenshot_type: 'image/jpeg' },
  };
  for (const [name, over] of Object.entries(bad)) {
    const env = envWith();
    const res = await post(env, appReport(over));
    assert.equal(res.status, 400, name);
    assert.equal((await res.json()).success, false, name);
    assert.equal(env.BUG_REPORTS.m.size, 0, name);
  }
  for (const [name, body, type] of [['not JSON', '{oops', undefined], ['array', '[]', undefined], ['form post', 'a=b', 'application/x-www-form-urlencoded']]) {
    const res = await post(envWith(), body, type ? { type } : {});
    assert.equal(res.status, 400, name);
  }
});

test('a description the app allowed (5000 emoji, over 5000 UTF-16 units) is accepted', async () => {
  const env = envWith();
  const res = await post(env, appReport({ description: '\u{1F30D}'.repeat(DESCRIPTION_MAX) }));
  assert.equal(res.status, 201);
});

test('a body past the size cap is refused 413 whatever Content-Length says', async () => {
  const env = envWith();
  const huge = JSON.stringify(appReport({ screenshot: 'A'.repeat(4 * 1024 * 1024) }));
  const res = await post(env, huge);
  assert.equal(res.status, 413);
  assert.equal(env.BUG_REPORTS.m.size, 0);
});

test('rate limit: the 6th report in a minute from one IP is 429; another IP is not held up', async () => {
  const env = envWith({ BUG_LIMIT: fakeLimit(5) });
  for (let i = 0; i < 5; i += 1) assert.equal((await post(env, appReport())).status, 201);
  assert.equal((await post(env, appReport())).status, 429);
  assert.equal((await post(env, appReport(), { token: 'guess' })).status, 429, 'token guesses are limited too');
  assert.equal((await post(env, appReport(), { ip: '198.51.100.9' })).status, 201);
  assert.equal(reportKeys(env).length, 6);
});

test('wrangler.toml binds BUG_LIMIT at 5 a minute (namespace 1002) and the BUG_REPORTS namespace', () => {
  const toml = readFileSync(new URL('../wrangler.toml', import.meta.url), 'utf8');
  assert.match(toml, /\[\[ratelimits\]\]\nname = "BUG_LIMIT"\nnamespace_id = "1002"\nsimple = \{ limit = 5, period = 60 \}/);
  assert.match(toml, /\[\[kv_namespaces\]\]\nbinding = "BUG_REPORTS"\n/);
  assert.doesNotMatch(toml, /GITHUB_TOKEN|ghp_|github_pat_/, 'no GitHub token anywhere near the worker');
});

test('report text is never logged', async () => {
  const lines = [];
  const orig = { log: console.log, error: console.error, warn: console.warn };
  for (const k of Object.keys(orig)) console[k] = (...a) => lines.push(a.join(' '));
  try {
    const env = envWith();
    await post(env, appReport({ description: 'SECRET-WORDS in the report' }));
    await post(env, appReport({ description: 'SECRET-WORDS', email: 'bad' }));
    await pull(env, '/api/bug/pending');
  } finally { Object.assign(console, orig); }
  assert.ok(!lines.some((l) => /SECRET-WORDS|player@example\.com/.test(l)), lines.join('\n'));
});

test('other methods and unknown bug paths are refused', async () => {
  const env = envWith();
  assert.equal((await worker.fetch(new Request(`${SITE}/api/bug`), env, ctx())).status, 405);
  assert.equal((await worker.fetch(new Request(`${SITE}/api/bug`, { method: 'OPTIONS' }), env, ctx())).status, 405);
  assert.equal((await pull(env, '/api/bug/pending', { method: 'POST', body: {} })).status, 405);
  assert.equal((await pull(env, '/api/bug/ack')).status, 405);
  assert.equal((await pull(env, '/api/bug/nothing-here')).status, 404);
});

test('every bug answer carries the site security headers', async () => {
  const res = await post(envWith(), appReport());
  assert.equal(res.headers.get('X-Content-Type-Options'), 'nosniff');
  assert.ok(res.headers.get('Strict-Transport-Security'));
  assert.equal(res.headers.get('Cache-Control'), 'no-store');
});

// ---- GET /api/bug/health -----------------------------------------------------
test('health says whether the token and KV are there, and nothing else', async () => {
  let res = await pull(envWith(), '/api/bug/health', { token: null });
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, token_configured: true, kv: true });
  res = await pull(envWith({ BUG_WEBHOOK_TOKEN: undefined, BUG_REPORTS: undefined }), '/api/bug/health', { token: null });
  assert.deepEqual(await res.json(), { ok: true, token_configured: false, kv: false });
});

// ---- the Mac's pull ----------------------------------------------------------
test('pulling needs its own token: none, the app token, or a wrong one is 401; an unset or reused pull secret fails closed', async () => {
  const env = envWith();
  await post(env, appReport());
  const id = reportKeys(env)[0].slice(-12);
  for (const path of ['/api/bug/pending', `/api/bug/screenshot/${id}`]) {
    for (const token of [null, APP_TOKEN, 'wrong']) assert.equal((await pull(env, path, { token })).status, 401, `${path} ${token}`);
  }
  assert.equal((await pull(env, '/api/bug/ack', { method: 'POST', token: APP_TOKEN, body: { keys: reportKeys(env) } })).status, 401);
  assert.equal(reportKeys(env).length, 1, 'the app token cannot acknowledge (delete) reports');

  assert.equal((await pull({ ...env, BUG_PULL_TOKEN: undefined }, '/api/bug/pending', { token: '' })).status, 401);
  const same = { ...env, BUG_PULL_TOKEN: APP_TOKEN };
  assert.equal((await pull(same, '/api/bug/pending', { token: APP_TOKEN })).status, 401, 'pull secret equal to the app token reads nothing');
});

test('pending returns reports oldest first, 50 a page, after the given key; ack removes them and their screenshots', async () => {
  const env = envWith();
  const realNow = Date.now;
  let t = 1_800_000_000_000;
  Date.now = () => t;
  try {
    for (let i = 0; i < 53; i += 1) {
      t += 1000;
      assert.equal((await post(env, appReport({ description: `Report number ${String(i).padStart(2, '0')}` }))).status, 201);
    }
  } finally { Date.now = realNow; }

  let res = await pull(env, '/api/bug/pending');
  assert.equal(res.status, 200);
  let page = await res.json();
  assert.equal(page.reports.length, 50);
  assert.equal(page.more, true);
  assert.deepEqual(page.reports.map((r) => r.description), Array.from({ length: 50 }, (_, i) => `Report number ${String(i).padStart(2, '0')}`));
  assert.equal(page.last_key, page.reports[49].key);
  assert.ok(page.reports.every((r) => REPORT_KEY_RE.test(r.key) && r.reference_id && r.device_info));

  res = await pull(env, `/api/bug/pending?after=${encodeURIComponent(page.last_key)}`);
  const rest = await res.json();
  assert.deepEqual(rest.reports.map((r) => r.description), ['Report number 50', 'Report number 51', 'Report number 52']);
  assert.equal(rest.more, false);

  // The screenshot, as PNG bytes.
  const shot = await pull(env, `/api/bug/screenshot/${page.reports[0].id}`);
  assert.equal(shot.status, 200);
  assert.equal(shot.headers.get('Content-Type'), 'image/png');
  assert.deepEqual([...new Uint8Array(await shot.arrayBuffer()).slice(0, 8)], PNG_MAGIC);

  // Acknowledge the first page: those reports and screenshots go, the rest stay.
  res = await pull(env, '/api/bug/ack', { method: 'POST', body: { keys: page.reports.map((r) => r.key) } });
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, removed: 50 });
  assert.equal(reportKeys(env).length, 3);
  assert.equal([...env.BUG_REPORTS.m.keys()].filter((k) => k.startsWith('s:')).length, 3);
  assert.equal((await pull(env, `/api/bug/screenshot/${page.reports[0].id}`)).status, 404);

  page = await (await pull(env, '/api/bug/pending')).json();
  assert.deepEqual(page.reports.map((r) => r.description), ['Report number 50', 'Report number 51', 'Report number 52']);

  // Acknowledging again is harmless.
  assert.equal((await pull(env, '/api/bug/ack', { method: 'POST', body: { keys: [rest.reports[0].key, rest.reports[0].key] } })).status, 200);
  assert.equal(reportKeys(env).length, 2);
});

test('pull and ack refuse keys that are not report keys', async () => {
  const env = envWith();
  assert.equal((await pull(env, '/api/bug/pending?after=s:abc')).status, 400);
  assert.equal((await pull(env, '/api/bug/screenshot/..%2Fr')).status, 400);
  for (const body of [{}, { keys: [] }, { keys: ['s:aaaaaaaaaaaa'] }, { keys: ['LAUNCH'] }, { keys: Array(101).fill('r:0000000000000-aaaaaaaaaaaa') }]) {
    assert.equal((await pull(env, '/api/bug/ack', { method: 'POST', body })).status, 400, JSON.stringify(body).slice(0, 60));
  }
});
