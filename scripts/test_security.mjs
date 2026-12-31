// Security headers and the report-only CSP (Story 18.10). Plain Node:
// `node --test scripts/test_security.mjs`. Drives the real worker with fakes.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';

import worker from '../src/worker.js';
import { SECURITY_HEADERS, CSP_REPORT_ONLY, CSP_REPORT_LOG_CHARS, REPORT_MAX_BYTES, stripQueries } from '../src/security.js';

const SITE = new URL('../', import.meta.url);
const ORIGIN = 'https://sortinggeography.com';
const NOT_SERVED = new Set(['docs', 'src', 'scripts', 'node_modules', '.git', '.github', '.wrangler', 'functions']);
const IGNORED = new Set(readFileSync(new URL('.assetsignore', SITE), 'utf8').split('\n')
  .map((l) => l.trim().replace(/^\/|\/$/g, '')).filter((l) => l && !l.startsWith('#')));

function served(ext, dir = '') {
  return readdirSync(new URL(dir || '.', SITE), { withFileTypes: true }).flatMap((e) => {
    const rel = dir + e.name;
    if (e.isDirectory()) {
      return NOT_SERVED.has(e.name) || (dir === '' && IGNORED.has(e.name)) || e.name.startsWith('.') ? [] : served(ext, rel + '/');
    }
    return rel.endsWith(ext) && !(dir === '' && IGNORED.has(e.name)) ? [rel] : [];
  });
}

const kv = () => { const m = new Map(); return { m, get: async (k) => m.get(k) ?? null, put: async (k, v) => m.set(k, v),
  delete: async (k) => m.delete(k), list: async () => ({ keys: [], list_complete: true }) }; };
function env(extra = {}) {
  return {
    LAUNCH_EMAILS: kv(), SUBSCRIBE_LIMIT: { limit: async () => ({ success: true }) },
    ASSETS: { fetch: async (req) => {
      const path = new URL(req.url).pathname;
      if (path.endsWith('.css')) return new Response('body{}', { headers: { 'Content-Type': 'text/css' } });
      if (path.endsWith('.png')) return new Response('png', { headers: { 'Content-Type': 'image/png' } });
      if (path === '/missing/') return new Response('not found', { status: 404, headers: { 'Content-Type': 'text/html' } });
      return new Response('<!doctype html><html><body><h1>x</h1></body></html>', { headers: { 'Content-Type': 'text/html' } });
    } },
    ...extra,
  };
}
const ctx = () => ({ waitUntil() {} });
globalThis.HTMLRewriter = class { onDocument() { return this; } on() { return this; } transform(r) { return r; } };

const ROUTES = [
  ['a page', 'GET', '/', { Accept: 'text/html' }],
  ['a stylesheet', 'GET', '/style.css', { Accept: 'text/css' }],
  ['an image', 'GET', '/images/google-play-badge.png', { Accept: 'image/*' }],
  ['a 404 page', 'GET', '/missing/', { Accept: 'text/html' }],
  ['the /index.html redirect', 'GET', '/index.html', {}],
  ['the /privacy.html redirect', 'GET', '/privacy.html', {}],
  ['a signup GET (405)', 'GET', '/api/subscribe', {}],
  ['an unsigned unsubscribe (403)', 'GET', '/api/unsubscribe?email=x%40example.com', {}],
  ['the backlog GET (405)', 'GET', '/api/send-welcome-backlog', {}],
  ['the export without a key (401)', 'GET', '/api/export-emails', {}],
  ['announcements (200)', 'GET', '/api/announcements', {}],
  ['announcements HEAD (200)', 'HEAD', '/api/announcements', {}],
  ['announcements POST (405)', 'POST', '/api/announcements', {}],
  ['a CSP report (204)', 'POST', '/api/csp-report', { 'Content-Type': 'application/csp-report' }],
];

const ANNOUNCEMENTS = JSON.parse(readFileSync(new URL('src/announcements.json', SITE), 'utf8'));

test('announcements GET returns the JSON file with cache and content headers, without CORS', async () => {
  const res = await worker.fetch(new Request(`${ORIGIN}/api/announcements`), {}, ctx());
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Content-Type'), 'application/json; charset=utf-8');
  assert.equal(res.headers.get('Cache-Control'), 'public, max-age=300');
  assert.equal(res.headers.get('Access-Control-Allow-Origin'), null);
  const data = await res.json();
  assert.deepEqual(data, ANNOUNCEMENTS);
  assert.ok(Array.isArray(data.announcements), 'the empty list parses as an array');
});

test('announcements HEAD has the GET headers and no body', async () => {
  const get = await worker.fetch(new Request(`${ORIGIN}/api/announcements`), {}, ctx());
  const head = await worker.fetch(new Request(`${ORIGIN}/api/announcements`, { method: 'HEAD' }), {}, ctx());
  assert.equal(head.status, 200);
  assert.deepEqual([...head.headers], [...get.headers]);
  assert.equal(await head.text(), '');
});

for (const method of ['POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']) {
  test(`announcements refuses ${method}`, async () => {
    const res = await worker.fetch(new Request(`${ORIGIN}/api/announcements`, { method }), {}, ctx());
    assert.equal(res.status, 405);
  });
}

// Match the app's launch locale tags (pt_PT/es_419 normalize to BCP-47).
const ANNOUNCEMENT_LOCALES = ['en', 'de', 'pt-PT', 'nl', 'es-419', 'fr', 'ja', 'it', 'ru'];
function requireAnnouncementTranslations(item) {
  for (const field of ['title', 'body']) {
    for (const locale of ANNOUNCEMENT_LOCALES) {
      assert.equal(typeof item[field]?.[locale], 'string', `${item.id}: ${locale} ${field}`);
      assert.ok(item[field][locale].trim(), `${item.id}: nonempty ${locale} ${field}`);
    }
  }
}

test('announcement translation gate rejects every missing or blank launch-language field', () => {
  const complete = {
    id: 'contract-fixture',
    title: Object.fromEntries(ANNOUNCEMENT_LOCALES.map((locale) => [locale, 'Title'])),
    body: Object.fromEntries(ANNOUNCEMENT_LOCALES.map((locale) => [locale, 'Body'])),
  };
  assert.doesNotThrow(() => requireAnnouncementTranslations(complete));
  for (const field of ['title', 'body']) {
    for (const locale of ANNOUNCEMENT_LOCALES) {
      for (const value of [undefined, '', '  ']) {
        const incomplete = { ...complete, [field]: { ...complete[field], [locale]: value } };
        assert.throws(() => requireAnnouncementTranslations(incomplete), { name: 'AssertionError' });
      }
    }
  }
});

test('announcements.json satisfies the app contract before deploy', () => {
  assert.ok(Array.isArray(ANNOUNCEMENTS.announcements));
  for (const item of ANNOUNCEMENTS.announcements) {
    assert.equal(typeof item.id, 'string');
    assert.ok(item.id.trim());
    assert.ok(['info', 'event', 'maintenance'].includes(item.type), `${item.id}: type`);
    for (const field of ['starts_at', 'ends_at']) {
      assert.equal(typeof item[field], 'string', `${item.id}: ${field}`);
      assert.match(item[field], /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|\+00:00)$/, `${item.id}: UTC timestamp`);
      assert.ok(Number.isFinite(Date.parse(item[field])), `${item.id}: valid ${field}`);
    }
    assert.ok(Date.parse(item.starts_at) < Date.parse(item.ends_at), `${item.id}: starts_at < ends_at`);
    requireAnnouncementTranslations(item);
    if (item.min_version !== undefined) assert.match(item.min_version, /^\d+\.\d+\.\d+$/);
    if (item.url !== undefined) assert.equal(new URL(item.url).protocol, 'https:');
  }
});

for (const [name, method, path, headers] of ROUTES) {
  test(`every header on ${name}`, async () => {
    const init = { method, headers };
    if (method === 'POST') init.body = '{"csp-report":{}}';
    const res = await worker.fetch(new Request(ORIGIN + path, init), env(), ctx());
    for (const [k, v] of Object.entries(SECURITY_HEADERS)) assert.equal(res.headers.get(k), v, `${path}: ${k}`);
  });
}

test('a signup POST (the JSON answer) carries every header', async () => {
  const body = new FormData();
  body.set('email', 'x@example.com');
  const res = await worker.fetch(new Request(`${ORIGIN}/api/subscribe`, { method: 'POST', body, headers: { Origin: ORIGIN } }), env(), ctx());
  assert.equal(res.status, 200);
  for (const [k, v] of Object.entries(SECURITY_HEADERS)) assert.equal(res.headers.get(k), v, k);
});

test('the headers are exactly the agreed values', () => {
  assert.deepEqual(Object.keys(SECURITY_HEADERS).sort(), [
    'Content-Security-Policy', 'Content-Security-Policy-Report-Only',
    'Cross-Origin-Opener-Policy', 'Permissions-Policy',
    'Referrer-Policy', 'Strict-Transport-Security', 'X-Content-Type-Options', 'X-Frame-Options',
  ]);
  assert.equal(SECURITY_HEADERS['Strict-Transport-Security'], 'max-age=31536000', 'no includeSubDomains yet');
  assert.equal(SECURITY_HEADERS['Referrer-Policy'], 'strict-origin-when-cross-origin');
  assert.equal(SECURITY_HEADERS['X-Content-Type-Options'], 'nosniff');
  assert.equal(SECURITY_HEADERS['X-Frame-Options'], 'SAMEORIGIN');
  assert.equal(SECURITY_HEADERS['Permissions-Policy'], 'camera=(), microphone=(), geolocation=(), interest-cohort=()');
  assert.equal(SECURITY_HEADERS['Cross-Origin-Opener-Policy'], 'same-origin');
  assert.equal(SECURITY_HEADERS['Content-Security-Policy'], "frame-ancestors 'self'", 'only frame-ancestors is enforced yet');
});

function directives() {
  return Object.fromEntries(CSP_REPORT_ONLY.split(';').map((d) => d.trim().split(/\s+/)).map(([k, ...v]) => [k, v]));
}

test('the report-only CSP: scripts self only, no wildcards, reports to /api/csp-report', () => {
  const d = directives();
  assert.deepEqual(d['script-src'], ["'self'"], 'no unsafe-inline or unsafe-eval for scripts');
  assert.deepEqual(d['default-src'], ["'self'"]);
  assert.deepEqual(d['object-src'], ["'none'"]);
  assert.deepEqual(d['frame-ancestors'], ["'self'"]);
  assert.deepEqual(d['report-uri'], ['/api/csp-report']);
  for (const [k, v] of Object.entries(d)) {
    for (const s of v) assert.doesNotMatch(s, /^\*|^https?:$|^data:$|^https:\/\//, `${k} ${s}: the site loads nothing from elsewhere`);
  }
});

// ---- what the site actually loads must be what the CSP allows -----------------
const SAME = (u) => !/^[a-z][a-z0-9+.-]*:/i.test(u) && !u.startsWith('//') || u.startsWith(ORIGIN + '/');

for (const page of served('.html')) {
  test(`${page}: no inline <script>, and every resource it loads is our own`, () => {
    const t = readFileSync(new URL(page, SITE), 'utf8').replace(/<!--[\s\S]*?-->/g, '');
    for (const m of t.matchAll(/<script\b([^>]*)>/gi)) {
      const attrs = m[1];
      const type = (attrs.match(/\btype\s*=\s*["']?([^"'\s>]+)/i) || [])[1];
      const data = type && !/javascript|module/i.test(type);           // JSON-LD etc. never runs
      assert.ok(/\bsrc\s*=/.test(attrs) || data, `${page}: inline <script${attrs}> would need 'unsafe-inline'`);
    }
    assert.doesNotMatch(t, /\son[a-z]+\s*=/i, `${page}: an inline on…= handler would need 'unsafe-inline'`);
    assert.doesNotMatch(t, /href\s*=\s*["']\s*javascript:/i, `${page}: a javascript: URL`);
    const loads = [
      ...[...t.matchAll(/<(?:script|img|iframe|source|embed|audio|video|track)\b[^>]*\bsrc\s*=\s*["']([^"']+)/gi)].map((m) => m[1]),
      ...[...t.matchAll(/<link\b[^>]*\brel\s*=\s*["'][^"']*(?:stylesheet|preload|icon|manifest)[^"']*["'][^>]*\bhref\s*=\s*["']([^"']+)/gi)].map((m) => m[1]),
      ...[...t.matchAll(/<form\b[^>]*\baction\s*=\s*["']([^"']+)/gi)].map((m) => m[1]),
      ...[...t.matchAll(/url\(\s*["']?([^"')]+)/gi)].map((m) => m[1]),
    ];
    for (const u of loads) assert.ok(SAME(u), `${page} loads ${u}, which the CSP does not allow`);
    assert.doesNotMatch(t, /<(?:iframe|object|embed)\b/i, `${page}: frames and objects are 'none'`);
  });
}

for (const file of [...served('.js'), ...served('.css')]) {
  test(`${file}: fetches and url()s are our own`, () => {
    const t = readFileSync(new URL(file, SITE), 'utf8');
    for (const m of t.matchAll(/(?:fetch|import|importScripts)\(\s*["'`]([^"'`]+)/g)) assert.ok(SAME(m[1]), `${file}: ${m[1]}`);
    for (const m of t.matchAll(/url\(\s*["']?([^"')]+)/g)) assert.ok(SAME(m[1]), `${file}: ${m[1]} (img-src and font-src are 'self' only)`);
    assert.doesNotMatch(t, /\beval\(|new Function\(/, `${file}: eval would need 'unsafe-eval'`);
  });
}

// ---- the report endpoint -------------------------------------------------------
test('a CSP report is logged (at most 2000 characters), stored nowhere, answered 204', async () => {
  const e = env();
  const logs = [];
  const real = console.log;
  console.log = (...a) => logs.push(a.join(' '));
  try {
    const res = await worker.fetch(new Request(`${ORIGIN}/api/csp-report`, { method: 'POST', body: 'x'.repeat(5000).slice(0, REPORT_MAX_BYTES - 10),
      headers: { 'Content-Type': 'application/csp-report' } }), e, ctx());
    assert.equal(res.status, 204);
  } finally { console.log = real; }
  assert.equal(logs.length, 1);
  assert.ok(logs[0].length <= CSP_REPORT_LOG_CHARS + 20, `logged ${logs[0].length} characters`);
  assert.equal(e.LAUNCH_EMAILS.m.size, 0, 'nothing stored');
});

test('a CSP report over 8 KB is refused unread; GET is 405', async () => {
  const big = await worker.fetch(new Request(`${ORIGIN}/api/csp-report`, { method: 'POST', body: 'x',
    headers: { 'Content-Length': '9000' } }), env(), ctx());
  assert.equal(big.status, 413);
  assert.equal((await worker.fetch(new Request(`${ORIGIN}/api/csp-report`), env(), ctx())).status, 405);
});

// ---- review H1 / H2 ---------------------------------------------------------------
function logged(fn) {
  const logs = [];
  const real = console.log;
  console.log = (...a) => logs.push(a.join(' '));
  return fn().finally(() => { console.log = real; }).then((r) => [r, logs]);
}

test('a report over 8 KB with NO Content-Length (streamed) is refused, and nothing is logged (H1)', async () => {
  const big = new ReadableStream({
    start(c) { for (let i = 0; i < 64; i += 1) c.enqueue(new TextEncoder().encode('x'.repeat(16384))); c.close(); },
  });
  const [res, logs] = await logged(() => worker.fetch(new Request(`${ORIGIN}/api/csp-report`,
    { method: 'POST', body: big, duplex: 'half' }), env(), ctx()));
  assert.equal(res.headers.get('Content-Length'), null);
  assert.equal(res.status, 413);
  assert.equal(logs.length, 0);
});

test('a report exactly at the limit is accepted', async () => {
  const [res] = await logged(() => worker.fetch(new Request(`${ORIGIN}/api/csp-report`,
    { method: 'POST', body: 'x'.repeat(REPORT_MAX_BYTES) }), env(), ctx()));
  assert.equal(res.status, 204);
});

test('a report from the unsubscribe page never logs the address or the token (H2)', async () => {
  const report = JSON.stringify({ 'csp-report': {
    'document-uri': `${ORIGIN}/api/unsubscribe?email=a%40example.com&t=SECRETTOKEN#frag`,
    referrer: `${ORIGIN}/api/unsubscribe?email=b%40example.com&t=TOKEN2`,
    'blocked-uri': 'https://evil.example/x.js?email=c@example.com',
    'source-file': 'chrome-extension://abc/inject.js?q=1',
  } });
  const [res, logs] = await logged(() => worker.fetch(new Request(`${ORIGIN}/api/csp-report`,
    { method: 'POST', body: report, headers: { 'Content-Type': 'application/csp-report' } }), env(), ctx()));
  assert.equal(res.status, 204);
  assert.equal(logs.length, 1);
  for (const leak of ['email', 'example.com&', '%40', 'SECRETTOKEN', 'TOKEN2', '@example.com', 'frag', '?q=1']) {
    assert.equal(logs[0].includes(leak), false, `logged "${leak}": ${logs[0]}`);
  }
  assert.ok(logs[0].includes(`${ORIGIN}/api/unsubscribe`), 'the path is kept');
});

test('stripQueries keeps scheme, host and path of every URL, in any report format', () => {
  assert.equal(stripQueries('"documentURL":"https://sortinggeography.com/api/unsubscribe?email=x&t=y"'),
    '"documentURL":"https://sortinggeography.com/api/unsubscribe"');
  assert.equal(stripQueries('a http://h/p#x b https://h2/?q c'), 'a http://h/p b https://h2/ c');
});

test('stripping stays fast on a worst-case body (no regex blow-up)', () => {
  // 32 KB: big enough that a quadratic regex takes seconds, small enough that it
  // still finishes and FAILS here instead of hanging the run.
  for (const body of ['a'.repeat(REPORT_MAX_BYTES), 'a'.repeat(32768)]) {
    const t0 = performance.now();
    stripQueries(body);
    const ms = performance.now() - t0;
    assert.ok(ms < 200, `${body.length} letters took ${ms.toFixed(1)} ms`);
  }
});


// ---- fonts are our own (team-lead 2026-11-20, Story 18.3) ----------------------
// The CSP allows fonts and styles from 'self' only. A design that loads Google
// Fonts would break once the CSP is enforced, and send every visitor's address
// to Google. Fonts live under /fonts/<family>/, each family with its OFL text.
const THIRD_PARTY_FONTS = /fonts\.googleapis\.com|fonts\.gstatic\.com|use\.typekit\.net|fonts\.bunny\.net/i;

function servedFiles(dir = '') {
  return readdirSync(new URL(dir || '.', SITE), { withFileTypes: true }).flatMap((e) => {
    const rel = dir + e.name;
    if (e.isDirectory()) {
      return NOT_SERVED.has(e.name) || (dir === '' && IGNORED.has(e.name)) || e.name.startsWith('.') ? [] : servedFiles(rel + '/');
    }
    return dir === '' && IGNORED.has(e.name) ? [] : [rel];
  });
}
const FONT_FILE = /\.(woff2?|ttf|otf|eot)$/i;

for (const file of servedFiles().filter((f) => /\.(html|css|js|mjs|svg)$/i.test(f))) {
  test(`${file}: no third-party font service`, () => {
    const t = readFileSync(new URL(file, SITE), 'utf8');
    assert.doesNotMatch(t, THIRD_PARTY_FONTS, `${file} loads fonts from a third party`);
  });
}

// review-share F1: every font file anywhere on the site (loose, nested, in images/) must sit under fonts/,
// with the SIL OFL 1.1 text in its own folder or an ancestor folder below fonts/.
test('every font file we serve is under fonts/ beside its OFL licence', () => {
  for (const f of servedFiles().filter((x) => FONT_FILE.test(x))) {
    assert.ok(f.startsWith('fonts/') && f.split('/').length >= 3, `${f}: font files belong in fonts/<family>/`);
    const parts = f.split('/').slice(0, -1);
    let lic = null;
    for (let i = parts.length; i >= 2; i -= 1) {            // fonts/<family>[/...]; never fonts/ itself
      const cand = parts.slice(0, i).join('/') + '/OFL.txt';
      try { lic = readFileSync(new URL(cand, SITE), 'utf8'); break; } catch { /* look higher */ }
    }
    assert.ok(lic !== null, `${f}: no OFL.txt in its folder or above it below fonts/`);
    assert.match(lic, /SIL Open Font License, Version 1\.1/, `${f}: its OFL.txt is not the OFL`);
  }
});

// ---- security fix B4 (2026-11-23 audit) ---------------------------------------
test('local secret files are excluded from deploy (.assetsignore) and git (.gitignore) (B4)', () => {
  const assetsIgnore = new Set(readFileSync(new URL('.assetsignore', SITE), 'utf8').split('\n').map((l) => l.trim()).filter(Boolean));
  for (const entry of ['.dev.vars', '.env', '.env.*', '.gitignore']) {
    assert.ok(assetsIgnore.has(entry), `.assetsignore must list ${entry}`);
  }
  const gitIgnore = new Set(readFileSync(new URL('.gitignore', SITE), 'utf8').split('\n').map((l) => l.trim()).filter(Boolean));
  for (const entry of ['.dev.vars', '.env*']) {
    assert.ok(gitIgnore.has(entry), `.gitignore must list ${entry}`);
  }
});
