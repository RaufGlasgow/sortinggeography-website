// The release flip, with the clock set before, at and after the moment
// (Story 18.8). Runs in plain Node (`node --test scripts/test_launch.mjs`):
// the worker's page path and countdown.js are driven with fakes, no network,
// no Cloudflare account.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

import { RELEASE_UTC_MS, launchState } from '../src/launch.js';
import { serveAsset, stampLaunch, isCountryFromApp, rewriteCountryHref } from '../src/pages.js';

const BEFORE = RELEASE_UTC_MS - 1;
const AT = RELEASE_UTC_MS;
const AFTER = RELEASE_UTC_MS + 60_000;

test('the constant is 10 December 2026, 09:00 UTC', () => {
  assert.equal(new Date(RELEASE_UTC_MS).toISOString(), '2026-12-10T09:00:00.000Z');
});

test('launchState: pre before, out at and after', () => {
  assert.equal(launchState(BEFORE), 'pre');
  assert.equal(launchState(AT), 'out');
  assert.equal(launchState(AFTER), 'out');
});

// A fake HTMLRewriter that records what the worker would set on <html>.
function fakeRewriter(sink) {
  return class {
    onDocument(handler) { sink.document = handler; return this; }
    on(selector, handler) { this.selector = selector; this.handler = handler; return this; }
    transform(response) {
      assert.equal(this.selector, 'html');
      const attrs = {};
      this.handler.element({ setAttribute: (k, v) => { attrs[k] = v; } });
      sink.attrs = attrs;
      return response;
    }
  };
}

function htmlResponse() {
  return new Response('<html><body>x</body></html>', {
    headers: { 'Content-Type': 'text/html; charset=utf-8', ETag: '"abc"', 'Last-Modified': 'x' },
  });
}

for (const [label, now, want] of [['before', BEFORE, 'pre'], ['at', AT, 'out'], ['after', AFTER, 'out']]) {
  test(`stampLaunch ${label} the moment marks the page ${want}`, () => {
    const sink = {};
    const res = stampLaunch(htmlResponse(), now, fakeRewriter(sink));
    assert.equal(sink.attrs['data-launch'], want);
    assert.equal(sink.attrs['data-now'], String(now));
    // No validators: a browser must never be told its pre-launch copy is current.
    assert.equal(res.headers.get('ETag'), null);
    assert.equal(res.headers.get('Last-Modified'), null);
    assert.equal(res.headers.get('Cache-Control'), 'no-cache');
  });
}

test('serveAsset drops conditional headers for pages and stamps them', async () => {
  const seen = {};
  globalThis.HTMLRewriter = fakeRewriter(seen);
  let asked;
  const env = { ASSETS: { fetch: async (req) => { asked = req; return htmlResponse(); } } };
  const req = new Request('https://sortinggeography.com/', {
    headers: { Accept: 'text/html', 'If-None-Match': '"abc"', 'If-Modified-Since': 'x' },
  });
  await serveAsset(req, env, AFTER);
  assert.equal(asked.headers.get('If-None-Match'), null);
  assert.equal(asked.headers.get('If-Modified-Since'), null);
  assert.equal(seen.attrs['data-launch'], 'out');
  delete globalThis.HTMLRewriter;
});

test('serveAsset passes images and styles straight through', async () => {
  const original = new Response('png', { headers: { 'Content-Type': 'image/png', ETag: '"p"' } });
  const env = { ASSETS: { fetch: async () => original } };
  const req = new Request('https://sortinggeography.com/images/google-play-badge.png',
    { headers: { Accept: 'image/*' } });
  const res = await serveAsset(req, env, AFTER);
  assert.equal(res, original);
});

// ---- 18.9c: the worker removes every comment through HTMLRewriter ------------
// The real thing (workerd's HTMLRewriter on every real page) is
// scripts/test_served.mjs; this only proves the handler is registered and
// removes what it is handed.
test('stampLaunch registers a document comments handler that removes each comment', () => {
  const sink = {};
  stampLaunch(htmlResponse(), AFTER, fakeRewriter(sink));
  assert.equal(typeof sink.document?.comments, 'function');
  let removed = false;
  sink.document.comments({ remove: () => { removed = true; }, text: ' note ' });
  assert.equal(removed, true);
});

// ---- countdown.js, in a fake page -----------------------------------------
function runCountdown({ clientNow, serverNow, stamped }) {
  const rootAttrs = { 'data-launch': stamped };
  if (serverNow !== undefined) rootAttrs['data-now'] = String(serverNow);
  const cells = ['d', 'h', 'm', 's'].map((u) => ({ getAttribute: () => u, textContent: '0' }));
  const cd = {
    hidden: true,
    getAttribute: (k) => (k === 'data-release' ? String(RELEASE_UTC_MS) : null),
    querySelectorAll: () => cells,
  };
  const root = {
    getAttribute: (k) => (k in rootAttrs ? rootAttrs[k] : null),
    setAttribute: (k, v) => { rootAttrs[k] = v; },
  };
  const intervals = [];
  const context = {
    document: { documentElement: root, querySelector: () => cd },
    Date: { now: () => clientNow },
    Number, Math, String, isFinite,
    setInterval: (fn) => { intervals.push(fn); return 1; },
    clearInterval: () => {},
  };
  vm.runInNewContext(readFileSync(new URL('../countdown.js', import.meta.url), 'utf8'), context);
  return { rootAttrs, cd, cells, intervals };
}

test('countdown before the moment shows the timer and stays pre', () => {
  const t = runCountdown({ clientNow: RELEASE_UTC_MS - (2 * 86400 + 3 * 3600 + 4 * 60 + 5) * 1000, stamped: 'pre' });
  assert.equal(t.rootAttrs['data-launch'], 'pre');
  assert.equal(t.cd.hidden, false);
  assert.deepEqual(t.cells.map((c) => c.textContent), ['2', '03', '04', '05']);
  assert.equal(t.intervals.length, 1);
});

test('countdown at the moment flips the page to out', () => {
  const t = runCountdown({ clientNow: AT, stamped: 'pre' });
  assert.equal(t.rootAttrs['data-launch'], 'out');
});

test('countdown after the moment flips to out', () => {
  const t = runCountdown({ clientNow: AFTER, stamped: 'pre' });
  assert.equal(t.rootAttrs['data-launch'], 'out');
});

test('a visitor clock a day fast is not told "out" early: the server clock wins', () => {
  const t = runCountdown({ clientNow: AFTER + 86400_000, serverNow: BEFORE - 3600_000, stamped: 'pre' });
  // countdown.js read data-now and Date.now() at the same instant, so the
  // offset puts it back an hour before the moment.
  assert.equal(t.rootAttrs['data-launch'], 'pre');
  assert.deepEqual(t.cells.map((c) => c.textContent), ['0', '01', '00', '00']);
});

// ---- Country pages opened from the app (?from=app) -------------------------
test('isCountryFromApp matches only /countries/* with from=app', () => {
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/?from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/all/?from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/?x=1&from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/?from=web')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/?from=app')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/privacy/?from=app')), false);
});

test('rewriteCountryHref keeps from=app on country links and leaves others untouched', () => {
  const shortUrl = new URL('https://sortinggeography.com/countries/fr/?from=app');
  const allUrl = new URL('https://sortinggeography.com/countries/fr/all/?from=app');
  assert.equal(rewriteCountryHref('./all/', shortUrl), '/countries/fr/all/?from=app');
  assert.equal(rewriteCountryHref('../', allUrl), '/countries/fr/?from=app');
  assert.equal(rewriteCountryHref('../de/', shortUrl), '/countries/de/?from=app');
  assert.equal(rewriteCountryHref('../../de/', allUrl), '/countries/de/?from=app');
  assert.equal(rewriteCountryHref('/countries/jp/#sec-size', shortUrl), '/countries/jp/?from=app#sec-size');
  assert.equal(rewriteCountryHref('./all/?x=1#top', shortUrl), '/countries/fr/all/?x=1&from=app#top');
  assert.equal(rewriteCountryHref('./all/?from=app', shortUrl), '/countries/fr/all/?from=app');
  // Non-country, external, anchor, protocol-relative, empty: untouched (null).
  for (const href of ['', '#sec-size', '../../', '../../#faq', '../../privacy/',
    'https://data.worldbank.org/indicator/AG.LND.TOTL.K2', 'mailto:support@sortinggeography.com',
    '//evil.example/countries/fr/']) {
    assert.equal(rewriteCountryHref(href, shortUrl), null, `should not rewrite ${href}`);
  }
});

test('serveAsset with ?from=app on a country page removes .fromgame, rewrites country links, and sets private no-store', async () => {
  const handlers = new Map();
  globalThis.HTMLRewriter = class {
    onDocument() { return this; }
    on(selector, handler) { handlers.set(selector, handler); return this; }
    transform(res) { return res; }
  };
  try {
    const env = { ASSETS: { fetch: async () => htmlResponse() } };
    const req = new Request('https://sortinggeography.com/countries/fr/?from=app', { headers: { Accept: 'text/html' } });
    const res = await serveAsset(req, env, AFTER);
    assert.equal(res.headers.get('Cache-Control'), 'private, no-store');
    assert.equal(res.headers.get('ETag'), null);
    assert.equal(res.headers.get('Last-Modified'), null);
    assert.ok(handlers.has('.fromgame'), 'missing .fromgame handler');
    assert.ok(handlers.has('a[href]'), 'missing a[href] handler');
    let removed = false;
    handlers.get('.fromgame').element({ remove: () => { removed = true; } });
    assert.equal(removed, true);
    let setTo = null;
    handlers.get('a[href]').element({
      getAttribute: () => '../de/',
      setAttribute: (k, v) => { if (k === 'href') setTo = v; },
    });
    assert.equal(setTo, '/countries/de/?from=app');
  } finally {
    delete globalThis.HTMLRewriter;
  }
});

test('serveAsset preserves ?from=app across trailing-slash redirects on country pages', async () => {
  const env = {
    ASSETS: {
      fetch: async () => new Response(null, { status: 307, headers: { Location: '/countries/fr/' } }),
    },
  };
  const req = new Request('https://sortinggeography.com/countries/fr?from=app', { headers: { Accept: 'text/html' } });
  const res = await serveAsset(req, env, AFTER);
  assert.equal(res.status, 307);
  assert.equal(res.headers.get('Location'), '/countries/fr/?from=app');
  assert.equal(res.headers.get('Cache-Control'), 'private, no-store');
});

test('serveAsset without from=app (or on non-country pages) does not register .fromgame or link rewriters', async () => {
  for (const url of ['https://sortinggeography.com/countries/fr/', 'https://sortinggeography.com/?from=app']) {
    const selectors = [];
    globalThis.HTMLRewriter = class {
      onDocument() { return this; }
      on(selector) { selectors.push(selector); return this; }
      transform(res) { return res; }
    };
    try {
      const env = { ASSETS: { fetch: async () => htmlResponse() } };
      const res = await serveAsset(new Request(url, { headers: { Accept: 'text/html' } }), env, AFTER);
      assert.deepEqual(selectors, ['html'], `${url}: unexpected selectors ${selectors}`);
      assert.equal(res.headers.get('Cache-Control'), 'no-cache', `${url}: Cache-Control`);
    } finally {
      delete globalThis.HTMLRewriter;
    }
  }
});
