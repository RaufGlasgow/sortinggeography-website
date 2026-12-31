// Every page as the REAL worker sends it (Story 18.9c). Starts `wrangler dev`
// (workerd, the same runtime and HTMLRewriter as Cloudflare; local only, no
// account, nothing deployed), fetches each served page as a browser would, and
// checks:
//   - no '<!--' and no '-->' is left anywhere in what is sent;
//   - the page equals its source minus its comments, built here WITHOUT any
//     regex (split on '<!--', cut at '-->'), plus only the two attributes the
//     worker stamps on <html>. scripts/check_comments.py guarantees that
//     method is right: no '<!--' or '-->' inside a script, style or attribute;
//   - the <h1> and </main> survive.
// Run: node --test scripts/test_served.mjs   (needs `wrangler` on PATH, or
// WRANGLER="npx --yes wrangler@4.74.0").
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { fileURLToPath } from 'node:url';
import { SECURITY_HEADERS } from '../src/security.js';

const SITE = new URL('../', import.meta.url);
const NOT_SERVED = new Set(['docs', 'src', 'scripts', 'node_modules', '.git', '.github', '.wrangler', 'functions']);
// Story 20.3c: what .assetsignore lists (top-level or subpath like /de/countries/) is never uploaded, so it must 404.
const IGNORED = new Set(readFileSync(new URL('.assetsignore', SITE), 'utf8').split('\n')
  .map((l) => l.trim().replace(/^\/|\/$/g, '')).filter((l) => l && !l.startsWith('#')));
function isIgnored(rel) {
  const parts = rel.replace(/^\/|\/$/g, '').split('/').filter(Boolean);
  for (let i = 1; i <= parts.length; i += 1) {
    if (IGNORED.has(parts.slice(0, i).join('/'))) return true;
  }
  return false;
}
function servedPages(dir = '') {
  return readdirSync(new URL(dir || '.', SITE), { withFileTypes: true }).flatMap((e) => {
    const rel = dir + e.name;
    if (e.isDirectory()) return NOT_SERVED.has(e.name) || isIgnored(rel) || e.name.startsWith('.') ? [] : servedPages(rel + '/');
    return e.name.endsWith('.html') ? [rel] : [];
  });
}

// Sample translated country sheets (5 countries per served language, short + full)
// so serial worker checks stay fast even with ~3,500 pages on disk.
const TRANSLATED_SHEET_RE = /^([a-z]{2,3}(?:-[a-z0-9]{2,4})?)\/countries\/([a-z]{2})\/(?:all\/)?index\.html$/;
const TRANSLATED_SHEET_SAMPLE = 5;
function pagesToCheck() {
  const all = servedPages();
  const pickedByLang = new Map();
  const out = [];
  for (const page of all) {
    const m = TRANSLATED_SHEET_RE.exec(page);
    if (!m) {
      out.push(page);
      continue;
    }
    const [, lang, iso] = m;
    if (!pickedByLang.has(lang)) pickedByLang.set(lang, new Set());
    const picked = pickedByLang.get(lang);
    if (picked.has(iso) || picked.size < TRANSLATED_SHEET_SAMPLE) {
      picked.add(iso);
      out.push(page);
    }
  }
  return out;
}

async function freePort() {
  return new Promise((resolve) => {
    const s = createServer().listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => resolve(port)); });
  });
}

let dev;
let base;
let log = '';

before(async () => {
  const port = await freePort();
  base = `http://127.0.0.1:${port}`;
  const cmd = (process.env.WRANGLER || 'wrangler').split(' ');
  dev = spawn(cmd[0], [...cmd.slice(1), 'dev', '--ip', '127.0.0.1', '--port', String(port), '--log-level', 'warn'],
    // detached: wrangler gets its own process group, so after() can stop
    // npx, wrangler AND workerd together. Killing only npx left workerd
    // holding the pipes open on GitHub's runner and the job never ended.
    { cwd: fileURLToPath(SITE), env: { ...process.env, WRANGLER_SEND_METRICS: 'false', CI: '1' },
      stdio: ['ignore', 'pipe', 'pipe'], detached: true });
  dev.stdout.on('data', (d) => { log += d; });
  dev.stderr.on('data', (d) => { log += d; });
  const deadline = Date.now() + 90_000;
  for (;;) {
    if (dev.exitCode !== null) throw new Error(`wrangler dev exited ${dev.exitCode}:\n${log}`);
    try {
      const r = await fetch(base + '/robots.txt', { signal: AbortSignal.timeout(3000) });
      await r.text();
      if (r.ok) break;
    } catch {}
    if (Date.now() > deadline) throw new Error(`wrangler dev did not start in 90 s:\n${log}`);
    await new Promise((r) => setTimeout(r, 500));
  }
});

// Stop the whole group, force it after 5 s, and let go of the pipes, so the
// test process always exits.
after(async () => {
  if (!dev) return;
  const group = (sig) => { try { process.kill(-dev.pid, sig); } catch {} };
  const gone = new Promise((r) => (dev.exitCode !== null || dev.signalCode !== null ? r() : dev.once('exit', r)));
  group('SIGTERM');
  const forced = setTimeout(() => group('SIGKILL'), 5000);
  await Promise.race([gone, new Promise((r) => setTimeout(r, 8000))]);
  clearTimeout(forced);
  group('SIGKILL');
  dev.stdout.destroy();
  dev.stderr.destroy();
  dev.unref();
});

test('the site has pages to check', () => {
  assert.ok(servedPages().length >= 6, servedPages().join(', '));
});

test('the bundled announcements endpoint serves the JSON file and supports HEAD', async () => {
  const res = await fetch(base + '/api/announcements');
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), JSON.parse(readFileSync(new URL('src/announcements.json', SITE), 'utf8')));
  assert.equal(res.headers.get('Content-Type'), 'application/json; charset=utf-8');
  assert.equal(res.headers.get('Cache-Control'), 'public, max-age=300');
  for (const [k, v] of Object.entries(SECURITY_HEADERS)) assert.equal(res.headers.get(k), v, k);
  const head = await fetch(base + '/api/announcements', { method: 'HEAD' });
  assert.equal(head.status, 200);
  assert.equal(head.headers.get('Content-Type'), res.headers.get('Content-Type'));
  assert.equal(head.headers.get('Cache-Control'), res.headers.get('Cache-Control'));
  assert.equal(await head.text(), '');
  assert.equal((await fetch(base + '/api/announcements', { method: 'POST' })).status, 405);
});

const VOID_TAGS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
  'link', 'meta', 'param', 'source', 'track', 'wbr',
]);

function stripOnlyPost(html) {
  const tagRe = /<(\/?)([a-z][a-z0-9]*)(\b[^>]*?)(\/?)>/gi;
  let out = '';
  let last = 0;
  let skipTag = null;
  let depth = 0;
  for (const m of html.matchAll(tagRe)) {
    const [full, closing, rawName, attrs, selfClose] = m;
    const name = rawName.toLowerCase();
    if (skipTag) {
      if (!closing && name === skipTag && !selfClose && !VOID_TAGS.has(name)) {
        depth += 1;
      } else if (closing && name === skipTag) {
        depth -= 1;
        if (depth === 0) {
          skipTag = null;
          last = m.index + full.length;
        }
      }
      continue;
    }
    if (!closing) {
      const clsMatch = /\bclass\s*=\s*"([^"]*)"/i.exec(attrs);
      const classes = clsMatch ? clsMatch[1].split(/\s+/) : [];
      if (classes.includes('only-post')) {
        out += html.slice(last, m.index);
        if (selfClose || VOID_TAGS.has(name)) {
          last = m.index + full.length;
        } else {
          skipTag = name;
          depth = 1;
        }
      }
    }
  }
  if (!skipTag) out += html.slice(last);
  return out;
}

for (const page of pagesToCheck()) {
  test(`${page} as the real worker sends it: no comment, pre-launch .only-post stripped, nothing else changed`, async () => {
    const source = readFileSync(new URL(page, SITE), 'utf8');
    // The asset layer serves /x/index.html at /x/ and /x.html at /x (it
    // redirects the .html name), so fetch the URL a visitor ends up on.
    const path = '/' + page.replace(/index\.html$/, '').replace(/\.html$/, '');
    const res = await fetch(base + path, { headers: { Accept: 'text/html' }, redirect: 'manual',
      signal: AbortSignal.timeout(15000) });
    assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
    const sent = await res.text();
    for (const mark of ['<!--', '-->']) {
      const i = sent.indexOf(mark);
      assert.equal(i, -1, `${path}: '${mark}' is served: ${JSON.stringify(sent.slice(Math.max(0, i - 40), i + 60))}`);
    }
    const [head, ...rest] = source.split('<!--');
    let expected = head + rest.map((piece) => {
      const end = piece.indexOf('-->');
      assert.notEqual(end, -1, `${page}: a '<!--' is never closed`);
      return piece.slice(end + 3);
    }).join('');
    const stamped = /^(<!doctype html>\s*<html\b[^>]*?) data-launch="(pre|out)" data-now="\d+"(>)/i;
    const m = stamped.exec(sent);
    assert.ok(m, `${path}: <html> not stamped by the worker`);
    if (m[2] === 'pre') {
      expected = stripOnlyPost(expected);
      assert.equal(sent.includes('id6841887632'), false, `${path}: App Store ID leaked before launch`);
      assert.equal(sent.includes('com.emptycupmedia.sorting_geography'), false, `${path}: Google Play ID leaked before launch`);
    }
    assert.equal(sent.replace(stamped, '$1$3'), expected, `${path}: the served page differs from expected`);
    assert.ok(sent.includes('<h1'), `${path}: no <h1> left`);
    assert.ok(sent.includes('</main>') && sent.includes('</html>'), `${path}: page cut short`);
  });
}

// Story 20.3c: a page dir in .assetsignore (the tester page until both of its
// links exist) is not served by the real worker: 404, not the page.
const UNSERVED_PAGES = readdirSync(SITE, { withFileTypes: true })
  .filter((e) => e.isDirectory() && IGNORED.has(e.name) && !NOT_SERVED.has(e.name))
  .map((e) => e.name);
for (const dir of UNSERVED_PAGES) {
  test(`/${dir}/ is listed in .assetsignore, so the real worker does not serve it`, async () => {
    for (const path of [`/${dir}/`, `/${dir}/index.html`, `/${dir}`]) {
      const res = await fetch(base + path, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
      const body = await res.text();
      assert.notEqual(res.status, 200, `${path}: HTTP ${res.status}`);
      assert.equal(body.includes('Become a tester'), false, `${path}: the page itself came back`);
    }
  });
}

// Held subpath entries in .assetsignore (e.g. /de/countries/) must not be served by the real worker.
const UNSERVED_SUBPATHS = [...IGNORED].filter((entry) => {
  if (!entry.includes('/') || NOT_SERVED.has(entry.split('/')[0])) return false;
  try {
    return statSync(new URL(entry, SITE)).isDirectory();
  } catch {
    return false;
  }
});
for (const subpath of UNSERVED_SUBPATHS) {
  test(`/${subpath}/ is listed in .assetsignore, so the real worker does not serve it`, async () => {
    const entries = readdirSync(new URL(subpath, SITE), { withFileTypes: true }).filter((e) => e.isDirectory());
    const sample = entries.length > 0 ? `/${subpath}/${entries[0].name}/` : `/${subpath}/`;
    const res = await fetch(base + sample, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
    await res.text();
    assert.notEqual(res.status, 200, `${sample}: HTTP ${res.status}`);
  });
}

// Story 18.5: the signup guards in the real runtime (local KV and the real
// rate-limit binding; no RESEND_API_KEY or UNSUBSCRIBE_SECRET here, so
// nothing is sent and no unsubscribe can verify).
async function post(path, body, headers = {}) {
  return fetch(base + path, { method: 'POST', body, headers, signal: AbortSignal.timeout(15000) });
}
function form(fields) {
  const f = new FormData();
  for (const [k, v] of Object.entries(fields)) f.set(k, v);
  return f;
}

test('signup: stored by the real worker; cross-site refused; the rate limit bites; unsigned unsubscribe refused', async () => {
  const first = await post('/api/subscribe', form({ email: 'served-test@example.com', lang: 'en' }), { Origin: 'https://sortinggeography.com' });
  assert.equal(first.status, 200);
  assert.equal((await first.json()).success, true);
  assert.equal(first.headers.get('Access-Control-Allow-Origin'), null);
  assert.equal((await post('/api/subscribe', form({ email: 'x@example.com' }), { Origin: 'https://evil.example' })).status, 403);
  const un = await post('/api/unsubscribe?email=served-test%40example.com', 'List-Unsubscribe=One-Click',
    { 'Content-Type': 'application/x-www-form-urlencoded' });
  assert.equal(un.status, 403, 'no valid token: nothing deleted');
  const codes = [];
  for (let i = 0; i < 8; i += 1) codes.push((await post('/api/subscribe', form({ email: `burst${i}@example.com` }), { Origin: 'https://sortinggeography.com' })).status);
  assert.ok(codes.includes(429), `the SUBSCRIBE_LIMIT binding refuses a burst: ${codes}`);
  assert.equal((await post('/api/send-welcome-backlog', new FormData())).status, 401, 'no EXPORT_SECRET in dev');
});

// Story 18.10: the security headers in the real runtime, on a page, a file,
// an API answer and a redirect.
test('the real worker sends every security header on pages, files, APIs and redirects', async () => {
  for (const [path, init] of [['/', {}], ['/style.css', {}], ['/api/subscribe', {}], ['/index.html', { redirect: 'manual' }],
    ['/api/csp-report', { method: 'POST', body: '{}', headers: { 'Content-Type': 'application/csp-report' } }]]) {
    const res = await fetch(base + path, { ...init, signal: AbortSignal.timeout(15000) });
    await res.arrayBuffer();
    for (const [k, v] of Object.entries(SECURITY_HEADERS)) assert.equal(res.headers.get(k), v, `${path}: ${k}`);
  }
});

// 18.10 review H1 in the real runtime: a streamed report with no length is
// refused. Just over the limit (two 5 KB chunks, no Content-Length), so the
// client has finished uploading before the worker answers and the 413 is not
// racing a half-sent body (a 1 MB upload could be cut short and surface as a
// reset or a 503 from the local proxy instead). The 1 MB case is in
// scripts/test_security.mjs, where nothing races.
test('the real worker refuses a CSP report over 8 KB sent with no Content-Length', async () => {
  const chunk = new TextEncoder().encode('x'.repeat(5000));
  const body = new ReadableStream({ start(c) { c.enqueue(chunk); c.enqueue(chunk); c.close(); } });
  const res = await fetch(base + '/api/csp-report', { method: 'POST', body, duplex: 'half', signal: AbortSignal.timeout(15000) });
  await res.arrayBuffer();
  assert.equal(res.status, 413);
});

// Country pages opened from the app (?from=app): hide the .fromgame bar, keep
// from=app on inner country links, never cache as plain pages; plain pages and
// non-country pages stay byte-identical to today.
function stripComments(source) {
  const [head, ...rest] = source.split('<!--');
  return head + rest.map((piece) => {
    const end = piece.indexOf('-->');
    assert.notEqual(end, -1, 'a comment is never closed');
    return piece.slice(end + 3);
  }).join('');
}

const STAMPED = /^(<!doctype html>\s*<html\b[^>]*?) data-launch="(pre|out)" data-now="\d+"(>)/i;

test('country pages with ?from=app hide the .fromgame bar', async () => {
  for (const path of ['/countries/fr/?from=app', '/countries/fr/all/?from=app']) {
    const res = await fetch(base + path, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
    assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
    const body = await res.text();
    assert.equal(body.includes('class="fromgame"'), false, `${path}: .fromgame bar still present`);
    assert.equal(body.includes('Back to the game'), false, `${path}: "Back to the game" still present`);
    assert.equal(body.includes('Opened from the game'), false, `${path}: "Opened from the game" still present`);
    assert.ok(body.includes('<h1') && body.includes('</main>') && body.includes('</html>'), `${path}: page cut short`);
  }
});

test('country pages with ?from=app keep from=app on inner country links and redirects', async () => {
  for (const [path, wantLink, absentLink, wantPrivacy, wantCanonical] of [
    [
      '/countries/fr/?from=app',
      'href="/countries/fr/all/?from=app"',
      'href="./all/"',
      'href="../../privacy/"',
      '<link rel="canonical" href="https://sortinggeography.com/countries/fr/">',
    ],
    [
      '/countries/fr/all/?from=app',
      'href="/countries/fr/?from=app"',
      'href="../"',
      'href="../../../privacy/"',
      '<link rel="canonical" href="https://sortinggeography.com/countries/fr/all/">',
    ],
  ]) {
    const res = await fetch(base + path, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
    assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
    const body = await res.text();
    assert.ok(body.includes(wantLink), `${path}: missing inner link ${wantLink}`);
    assert.equal(body.includes(absentLink), false, `${path}: unrewritten link ${absentLink} still present`);
    assert.ok(body.includes('href="https://data.worldbank.org/indicator/AG.LND.TOTL.K2"'), `${path}: external World Bank link changed`);
    assert.ok(body.includes(wantPrivacy), `${path}: privacy link ${wantPrivacy} changed`);
    assert.ok(body.includes(wantCanonical), `${path}: canonical link changed`);
  }

  // Trailing-slash redirect on a country page preserves ?from=app and sets private, no-store.
  const redir = await fetch(base + '/countries/fr?from=app', { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
  await redir.arrayBuffer();
  assert.ok(redir.status >= 300 && redir.status < 400, `/countries/fr?from=app: expected redirect, got ${redir.status}`);
  const loc = new URL(redir.headers.get('Location'), base);
  assert.equal(loc.pathname, '/countries/fr/');
  assert.equal(loc.searchParams.get('from'), 'app', `redirect dropped from=app: ${redir.headers.get('Location')}`);
  assert.equal(redir.headers.get('Cache-Control'), 'private, no-store', '/countries/fr?from=app: redirect Cache-Control');
});

test('country pages with ?from=app use private, no-store caching', async () => {
  for (const path of ['/countries/fr/?from=app', '/countries/fr/all/?from=app']) {
    const res = await fetch(base + path, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
    await res.arrayBuffer();
    assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
    assert.equal(res.headers.get('Cache-Control'), 'private, no-store', `${path}: Cache-Control`);
    assert.equal(res.headers.get('ETag'), null, `${path}: ETag`);
    assert.equal(res.headers.get('Last-Modified'), null, `${path}: Last-Modified`);
  }
});

test('HEAD on country pages with ?from=app matches GET headers and redirect handling without a body', async () => {
  const res = await fetch(base + '/countries/fr/?from=app', {
    method: 'HEAD',
    headers: { Accept: 'text/html' },
    redirect: 'manual',
    signal: AbortSignal.timeout(15000),
  });
  assert.equal(res.status, 200, `HEAD /countries/fr/?from=app: HTTP ${res.status}`);
  assert.equal(res.headers.get('Cache-Control'), 'private, no-store', 'HEAD Cache-Control');
  assert.equal(res.headers.get('ETag'), null, 'HEAD ETag');
  assert.equal(res.headers.get('Last-Modified'), null, 'HEAD Last-Modified');
  assert.equal(res.headers.get('Content-Length'), null, 'HEAD Content-Length');
  assert.equal(await res.text(), '', 'HEAD must have empty body');

  const redir = await fetch(base + '/countries/fr?from=app', {
    method: 'HEAD',
    headers: { Accept: 'text/html' },
    redirect: 'manual',
    signal: AbortSignal.timeout(15000),
  });
  assert.ok(redir.status >= 300 && redir.status < 400, `HEAD /countries/fr?from=app: expected redirect, got ${redir.status}`);
  const loc = new URL(redir.headers.get('Location'), base);
  assert.equal(loc.pathname, '/countries/fr/');
  assert.equal(loc.searchParams.get('from'), 'app', `HEAD redirect dropped from=app: ${redir.headers.get('Location')}`);
  assert.equal(redir.headers.get('Cache-Control'), 'private, no-store', 'HEAD redirect Cache-Control');
  assert.equal(await redir.text(), '', 'HEAD redirect must have empty body');
});

test('country pages without from=app (and non-country pages with from=app) are byte-identical to today', async () => {
  for (const [path, file] of [
    ['/countries/fr/', 'countries/fr/index.html'],
    ['/countries/fr/all/', 'countries/fr/all/index.html'],
    ['/countries/fr/?from=other', 'countries/fr/index.html'],
    ['/?from=app', 'index.html'],
    ['/privacy/?from=app', 'privacy/index.html'],
  ]) {
    const res = await fetch(base + path, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
    assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
    assert.equal(res.headers.get('Cache-Control'), 'no-cache', `${path}: Cache-Control`);
    const sent = await res.text();
    let expected = stripComments(readFileSync(new URL(file, SITE), 'utf8'));
    const m = STAMPED.exec(sent);
    assert.ok(m, `${path}: <html> not stamped`);
    if (m[2] === 'pre') expected = stripOnlyPost(expected);
    assert.equal(sent.replace(STAMPED, '$1$3'), expected, `${path}: page differs from expected`);
    if (path.startsWith('/countries/')) {
      assert.ok(sent.includes('class="fromgame"') && sent.includes('Back to the game'), `${path}: .fromgame bar missing`);
    }
  }
});

// If any translated country sheet is served, verify ?from=app works on it in the real worker too.
const FIRST_SERVED_TRANSLATED = servedPages().find((p) => TRANSLATED_SHEET_RE.test(p) && !p.endsWith('/all/index.html'));
if (FIRST_SERVED_TRANSLATED) {
  const m = TRANSLATED_SHEET_RE.exec(FIRST_SERVED_TRANSLATED);
  const tLang = m[1];
  const tIso = m[2];
  test(`translated country page /${tLang}/countries/${tIso}/ with ?from=app strips .fromgame, rewrites links, and sets private no-store`, async () => {
    const shortPath = `/${tLang}/countries/${tIso}/?from=app`;
    const allPath = `/${tLang}/countries/${tIso}/all/?from=app`;
    const resShort = await fetch(base + shortPath, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
    assert.equal(resShort.status, 200);
    assert.equal(resShort.headers.get('Cache-Control'), 'private, no-store');
    const bodyShort = await resShort.text();
    assert.equal(bodyShort.includes('class="fromgame"'), false);
    assert.ok(bodyShort.includes(`href="/${tLang}/countries/${tIso}/all/?from=app"`));
    assert.equal(bodyShort.includes('href="./all/"'), false);

    const resAll = await fetch(base + allPath, { headers: { Accept: 'text/html' }, redirect: 'manual', signal: AbortSignal.timeout(15000) });
    assert.equal(resAll.status, 200);
    assert.equal(resAll.headers.get('Cache-Control'), 'private, no-store');
    const bodyAll = await resAll.text();
    assert.equal(bodyAll.includes('class="fromgame"'), false);
    assert.ok(bodyAll.includes(`href="/${tLang}/countries/${tIso}/?from=app"`));
    assert.equal(bodyAll.includes('href="../"'), false);
  });
}
