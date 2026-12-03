// Agent-readiness integration tests against the REAL worker (wrangler dev / workerd).
// Tests:
//   - Markdown negotiation (Accept: text/markdown vs Accept: text/html) on /,
//     /support/, /press/, /privacy/, /terms/
//   - Normal browsers receive byte-identical HTML as before
//   - Permissions-Policy and Cross-Origin-Opener-Policy headers on every response
//   - 404.html served with status 404 for unknown paths
//   - robots.txt, llms.txt, and the IndexNow key file served cleanly
//
// Run: node --test scripts/test_agent_ready.mjs
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { fileURLToPath } from 'node:url';
import { SECURITY_HEADERS } from '../src/security.js';

const SITE = new URL('../', import.meta.url);

async function freePort() {
  return new Promise((resolve) => {
    const s = createServer().listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
  });
}

let dev;
let base;
let log = '';

before(async () => {
  const port = await freePort();
  base = `http://127.0.0.1:${port}`;
  const cmd = (process.env.WRANGLER || 'wrangler').split(' ');
  dev = spawn(
    cmd[0],
    [...cmd.slice(1), 'dev', '--ip', '127.0.0.1', '--port', String(port), '--log-level', 'warn'],
    {
      cwd: fileURLToPath(SITE),
      env: { ...process.env, WRANGLER_SEND_METRICS: 'false', CI: '1' },
      stdio: ['ignore', 'pipe', 'pipe'],
      detached: true,
    },
  );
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

function stripComments(source) {
  const [head, ...rest] = source.split('<!--');
  return head + rest.map((piece) => {
    const end = piece.indexOf('-->');
    assert.notEqual(end, -1, 'a comment is never closed');
    return piece.slice(end + 3);
  }).join('');
}

const STAMPED = /^(<!doctype html>\s*<html\b[^>]*?) data-launch="(?:pre|out)" data-now="\d+"(>)/i;

const MD_PAGES = [
  ['/', 'index.html', '# Put the world in order', 'How to play'],
  ['/support/', 'support/index.html', '# Support', 'support@sortinggeography.com'],
  ['/press/', 'press/index.html', '# Press kit', 'Empty Cup Media LLC'],
  ['/privacy/', 'privacy/index.html', '# Privacy', 'No account, no sign-in'],
  ['/terms/', 'terms/index.html', '# Terms', 'Empty Cup Media LLC'],
];

for (const [path, file, heading, snippet] of MD_PAGES) {
  test(`${path}: Accept: text/markdown returns clean Markdown with Vary: Accept and security headers`, async () => {
    const res = await fetch(base + path, {
      headers: { Accept: 'text/markdown' },
      redirect: 'manual',
      signal: AbortSignal.timeout(15000),
    });
    assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
    assert.equal(res.headers.get('Content-Type'), 'text/markdown; charset=utf-8');
    assert.equal(res.headers.get('Vary'), 'Accept');
    for (const [k, v] of Object.entries(SECURITY_HEADERS)) {
      assert.equal(res.headers.get(k), v, `${path} markdown: ${k}`);
    }
    const body = await res.text();
    assert.ok(body.startsWith(heading), `${path}: expected start ${JSON.stringify(heading)}, got ${JSON.stringify(body.slice(0, 80))}`);
    assert.ok(body.includes(snippet), `${path}: missing ${JSON.stringify(snippet)}`);
    assert.equal(body.includes('<!doctype'), false, `${path}: HTML doctype leaked into markdown`);
    assert.equal(body.includes('<!--'), false, `${path}: HTML comment leaked into markdown`);
  });

  test(`${path}: Accept: text/html stays byte-identical HTML`, async () => {
    const res = await fetch(base + path, {
      headers: { Accept: 'text/html' },
      redirect: 'manual',
      signal: AbortSignal.timeout(15000),
    });
    assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
    assert.match(res.headers.get('Content-Type') || '', /text\/html/i);
    const sent = await res.text();
    const expected = stripComments(readFileSync(new URL(file, SITE), 'utf8'));
    assert.match(sent, STAMPED, `${path}: <html> not stamped`);
    assert.equal(sent.replace(STAMPED, '$1$2'), expected, `${path}: HTML changed for browser`);
  });
}

test('Accept quality weights: text/markdown;q=0.9 > text/html;q=0.5 gets markdown; browser Accept & ties get HTML', async () => {
  const mdPref = await fetch(base + '/', {
    headers: { Accept: 'text/markdown;q=0.9, text/html;q=0.5' },
    signal: AbortSignal.timeout(15000),
  });
  assert.equal(mdPref.status, 200);
  assert.equal(mdPref.headers.get('Content-Type'), 'text/markdown; charset=utf-8');
  await mdPref.text();

  for (const accept of [
    'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'text/html, text/markdown',
    'text/markdown;q=0.5, text/html;q=0.9',
    '*/*',
  ]) {
    const res = await fetch(base + '/', { headers: { Accept: accept }, signal: AbortSignal.timeout(15000) });
    assert.equal(res.status, 200);
    assert.match(res.headers.get('Content-Type') || '', /text\/html/i, `Accept: ${accept} must get HTML`);
    await res.text();
  }
});

test('security headers include Permissions-Policy and Cross-Origin-Opener-Policy and keep report-only CSP', async () => {
  assert.equal(
    SECURITY_HEADERS['Permissions-Policy'],
    'camera=(), microphone=(), geolocation=(), interest-cohort=()',
  );
  assert.equal(SECURITY_HEADERS['Cross-Origin-Opener-Policy'], 'same-origin');
  assert.ok(SECURITY_HEADERS['Content-Security-Policy-Report-Only'].includes("default-src 'self'"));

  for (const path of ['/', '/style.css', '/llms.txt', '/does-not-exist-1203']) {
    const res = await fetch(base + path, { headers: { Accept: 'text/html' }, signal: AbortSignal.timeout(15000) });
    await res.arrayBuffer();
    assert.equal(
      res.headers.get('Permissions-Policy'),
      'camera=(), microphone=(), geolocation=(), interest-cohort=()',
      `${path}: Permissions-Policy`,
    );
    assert.equal(res.headers.get('Cross-Origin-Opener-Policy'), 'same-origin', `${path}: COOP`);
  }
});

test('unknown path serves styled 404.html with HTTP 404 and security headers', async () => {
  const res = await fetch(base + '/no-such-page-1203/nested', {
    headers: { Accept: 'text/html' },
    redirect: 'manual',
    signal: AbortSignal.timeout(15000),
  });
  assert.equal(res.status, 404, `expected 404, got ${res.status}`);
  for (const [k, v] of Object.entries(SECURITY_HEADERS)) {
    assert.equal(res.headers.get(k), v, `404: ${k}`);
  }
  const body = await res.text();
  assert.ok(body.includes('Page not found'), '404 body missing title/heading');
  assert.ok(body.includes('noindex'), '404 body missing noindex');
  assert.ok(body.includes('href="support/"'), '404 body missing support link');
  assert.ok(body.includes('href="press/"'), '404 body missing press link');
  assert.ok(body.includes('href="credits.html"'), '404 body missing credits link');
});

test('robots.txt, llms.txt and IndexNow key file are served at the site root', async () => {
  const robots = await fetch(base + '/robots.txt', { signal: AbortSignal.timeout(15000) });
  assert.equal(robots.status, 200);
  const robotsText = await robots.text();
  assert.ok(robotsText.includes('Content-Signal: search=yes, ai-input=yes, ai-train=yes'));

  const llms = await fetch(base + '/llms.txt', { signal: AbortSignal.timeout(15000) });
  assert.equal(llms.status, 200);
  const llmsText = await llms.text();
  assert.ok(llmsText.startsWith('# Sorting Geography\n'));

  const keyFiles = readdirSync(SITE).filter((f) => /^[0-9a-f]{32}\.txt$/.test(f));
  assert.equal(keyFiles.length, 1);
  const key = keyFiles[0].slice(0, -4);
  const keyRes = await fetch(base + '/' + keyFiles[0], { signal: AbortSignal.timeout(15000) });
  assert.equal(keyRes.status, 200);
  assert.match(keyRes.headers.get('Content-Type') || '', /text\/plain/i);
  assert.equal((await keyRes.text()).trim(), key);
});
