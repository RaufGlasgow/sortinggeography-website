// The release flip, with the clock set before, at and after the moment
// (Story 18.8). Runs in plain Node (`node --test scripts/test_launch.mjs`):
// the worker's page path and countdown.js are driven with fakes, no network,
// no Cloudflare account.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

import { RELEASE_UTC_MS, RELEASE_DATE_KNOWN, launchState } from '../src/launch.js';
import { serveAsset, stampLaunch, isCountryFromApp, rewriteCountryHref, serveMarkdown } from '../src/pages.js';

const BEFORE = RELEASE_UTC_MS - 1;
const AT = RELEASE_UTC_MS;
const AFTER = RELEASE_UTC_MS + 60_000;

test('the constant: 10 Dec 2026 09:00 UTC missed (stores not approved); parked at 31 Dec 2027 while the date is not known', () => {
  // Ra'uf 2026-12-10: "coming any day". When the date is known again, set the
  // real moment and RELEASE_DATE_KNOWN = true, and update this test.
  assert.equal(RELEASE_DATE_KNOWN, false);
  assert.equal(new Date(RELEASE_UTC_MS).toISOString(), '2027-12-31T00:00:00.000Z');
});

test('launchState: pre before, out at and after', () => {
  assert.equal(launchState(BEFORE), 'pre');
  assert.equal(launchState(AT), 'out');
  assert.equal(launchState(AFTER), 'out');
});

// A fake HTMLRewriter that records handlers and what the worker sets on <html>.
function fakeRewriter(sink) {
  return class {
    constructor() { this.handlers = new Map(); }
    onDocument(handler) { sink.document = handler; return this; }
    on(selector, handler) { this.handlers.set(selector, handler); return this; }
    transform(response) {
      sink.selectors = [...this.handlers.keys()];
      assert.ok(this.handlers.has('html'), 'missing html handler');
      const attrs = {};
      this.handlers.get('html').element({ setAttribute: (k, v) => { attrs[k] = v; } });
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
  const timeouts = [];
  const reloads = [];
  const context = {
    document: { documentElement: root, querySelector: () => cd },
    Date: { now: () => clientNow },
    Number, Math, String, isFinite,
    setInterval: (fn) => { intervals.push(fn); return 1; },
    clearInterval: () => {},
    setTimeout: (fn, ms) => { timeouts.push({ fn, ms }); return 2; },
    location: { reload: () => reloads.push(1) },
  };
  vm.runInNewContext(readFileSync(new URL('../countdown.js', import.meta.url), 'utf8'), context);
  return { rootAttrs, cd, cells, intervals, timeouts, reloads, setNow: (n) => { context.Date.now = () => n; } };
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

test('a page counting down live reloads once at zero to get the store links', () => {
  const t = runCountdown({ clientNow: BEFORE, stamped: 'pre' });
  assert.equal(t.intervals.length, 1);
  t.setNow(AT);
  t.intervals[0]();
  assert.equal(t.rootAttrs['data-launch'], 'out');
  assert.equal(t.timeouts.length, 1);
  assert.equal(t.timeouts[0].ms, 2000);
  t.timeouts[0].fn();
  assert.equal(t.reloads.length, 1);
});

test('a page loaded at or after the moment never reloads (no reload loop)', () => {
  for (const stamped of ['pre', 'out']) {
    const t = runCountdown({ clientNow: AFTER, stamped });
    assert.equal(t.timeouts.length, 0);
    assert.equal(t.reloads.length, 0);
  }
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
test('isCountryFromApp matches /countries/* and /<lang>/countries/* with from=app', () => {
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/?from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/all/?from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/?x=1&from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/de/countries/fr/?from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/es-419/countries/fr/all/?from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/pt-pt/countries/fr/?from=app')), true);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/de/countries/fr/')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/countries/fr/?from=web')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/?from=app')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/privacy/?from=app')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com//countries/fr/?from=app')), false);
  assert.equal(isCountryFromApp(new URL('https://sortinggeography.com/DE/countries/fr/?from=app')), false);
});

test('rewriteCountryHref keeps from=app on country links and leaves others untouched', () => {
  const shortUrl = new URL('https://sortinggeography.com/countries/fr/?from=app');
  const allUrl = new URL('https://sortinggeography.com/countries/fr/all/?from=app');
  const deUrl = new URL('https://sortinggeography.com/de/countries/fr/?from=app');
  const es419AllUrl = new URL('https://sortinggeography.com/es-419/countries/fr/all/?from=app');
  assert.equal(rewriteCountryHref('./all/', shortUrl), '/countries/fr/all/?from=app');
  assert.equal(rewriteCountryHref('../', allUrl), '/countries/fr/?from=app');
  assert.equal(rewriteCountryHref('../de/', shortUrl), '/countries/de/?from=app');
  assert.equal(rewriteCountryHref('../../de/', allUrl), '/countries/de/?from=app');
  assert.equal(rewriteCountryHref('/countries/jp/#sec-size', shortUrl), '/countries/jp/?from=app#sec-size');
  assert.equal(rewriteCountryHref('./all/?x=1#top', shortUrl), '/countries/fr/all/?x=1&from=app#top');
  assert.equal(rewriteCountryHref('./all/?from=app', shortUrl), '/countries/fr/all/?from=app');
  assert.equal(rewriteCountryHref('./all/', deUrl), '/de/countries/fr/all/?from=app');
  assert.equal(rewriteCountryHref('../', es419AllUrl), '/es-419/countries/fr/?from=app');
  assert.equal(rewriteCountryHref('/de/countries/fr/', shortUrl), '/de/countries/fr/?from=app');
  assert.equal(rewriteCountryHref('/es-419/countries/fr/all/', shortUrl), '/es-419/countries/fr/all/?from=app');
  // Non-country, external, anchor (including leading whitespace), protocol-relative, empty: untouched (null).
  for (const href of ['', '   ', '#sec-size', ' #x', '../../', '../../#faq', '../../privacy/',
    'https://data.worldbank.org/indicator/AG.LND.TOTL.K2', 'mailto:support@sortinggeography.com',
    '//evil.example/countries/fr/', '//countries/fr/']) {
    assert.equal(rewriteCountryHref(href, shortUrl), null, `should not rewrite ${JSON.stringify(href)}`);
  }
});

test('serveAsset with ?from=app on a country page removes .fromgame, rewrites country links, decodes &amp;, and sets private no-store', async () => {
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
    let ampSetTo = null;
    handlers.get('a[href]').element({
      getAttribute: () => './all/?a=1&amp;b=2',
      setAttribute: (k, v) => { if (k === 'href') ampSetTo = v; },
    });
    assert.equal(ampSetTo, '/countries/fr/all/?a=1&b=2&from=app');
    let anchorSetTo = null;
    handlers.get('a[href]').element({
      getAttribute: () => ' #x',
      setAttribute: (k, v) => { if (k === 'href') anchorSetTo = v; },
    });
    assert.equal(anchorSetTo, null);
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

test('serveAsset handles ?from=app on translated country pages (/de/countries/* and /es-419/countries/*/all/)', async () => {
  for (const [pageUrl, relHref, wantHref, untouchedHref] of [
    ['https://sortinggeography.com/de/countries/fr/?from=app', './all/', '/de/countries/fr/all/?from=app', '../../privacy/'],
    ['https://sortinggeography.com/es-419/countries/fr/all/?from=app', '../', '/es-419/countries/fr/?from=app', '../../../privacy/'],
  ]) {
    const handlers = new Map();
    globalThis.HTMLRewriter = class {
      onDocument() { return this; }
      on(selector, handler) { handlers.set(selector, handler); return this; }
      transform(res) { return res; }
    };
    try {
      const env = { ASSETS: { fetch: async () => htmlResponse() } };
      const req = new Request(pageUrl, { headers: { Accept: 'text/html' } });
      const res = await serveAsset(req, env, AFTER);
      assert.equal(res.headers.get('Cache-Control'), 'private, no-store', pageUrl);
      assert.equal(res.headers.get('ETag'), null, pageUrl);
      assert.equal(res.headers.get('Last-Modified'), null, pageUrl);
      assert.ok(handlers.has('.fromgame'), `${pageUrl}: missing .fromgame handler`);
      assert.ok(handlers.has('a[href]'), `${pageUrl}: missing a[href] handler`);
      let removed = false;
      handlers.get('.fromgame').element({ remove: () => { removed = true; } });
      assert.equal(removed, true, `${pageUrl}: .fromgame not removed`);
      let rewritten = null;
      handlers.get('a[href]').element({
        getAttribute: () => relHref,
        setAttribute: (k, v) => { if (k === 'href') rewritten = v; },
      });
      assert.equal(rewritten, wantHref, `${pageUrl}: inner country link`);
      let untouched = null;
      handlers.get('a[href]').element({
        getAttribute: () => untouchedHref,
        setAttribute: (k, v) => { if (k === 'href') untouched = v; },
      });
      assert.equal(untouched, null, `${pageUrl}: non-country link must stay untouched`);
    } finally {
      delete globalThis.HTMLRewriter;
    }
  }

  // Trailing-slash redirect on a translated country sheet preserves ?from=app and sets private, no-store.
  const redirEnv = {
    ASSETS: {
      fetch: async () => new Response(null, { status: 307, headers: { Location: '/pt-pt/countries/fr/' } }),
    },
  };
  const redirRes = await serveAsset(
    new Request('https://sortinggeography.com/pt-pt/countries/fr?from=app', { headers: { Accept: 'text/html' } }),
    redirEnv,
    AFTER,
  );
  assert.equal(redirRes.status, 307);
  assert.equal(redirRes.headers.get('Location'), '/pt-pt/countries/fr/?from=app');
  assert.equal(redirRes.headers.get('Cache-Control'), 'private, no-store');

  // HEAD on translated country sheet with ?from=app sets private, no-store without body.
  const headEnv = { ASSETS: { fetch: async () => htmlResponse() } };
  const headRes = await serveAsset(
    new Request('https://sortinggeography.com/de/countries/fr/?from=app', { method: 'HEAD', headers: { Accept: 'text/html' } }),
    headEnv,
    AFTER,
  );
  assert.equal(headRes.status, 200);
  assert.equal(headRes.headers.get('Cache-Control'), 'private, no-store');
  assert.equal(await headRes.text(), '');
});

test('serveAsset handles HEAD on country pages with ?from=app and redirects without running HTMLRewriter', async () => {
  let rewriterUsed = false;
  globalThis.HTMLRewriter = class {
    constructor() { rewriterUsed = true; }
  };
  try {
    const pageEnv = {
      ASSETS: {
        fetch: async () => new Response('<html><body>x</body></html>', {
          headers: {
            'Content-Type': 'text/html; charset=utf-8',
            ETag: '"abc"',
            'Last-Modified': 'Wed, 02 Dec 2026 00:00:00 GMT',
            'Content-Length': '27',
          },
        }),
      },
    };
    const headReq = new Request('https://sortinggeography.com/countries/fr/?from=app', {
      method: 'HEAD',
      headers: { Accept: 'text/html' },
    });
    const headRes = await serveAsset(headReq, pageEnv, AFTER);
    assert.equal(headRes.status, 200);
    assert.equal(headRes.headers.get('Cache-Control'), 'private, no-store');
    assert.equal(headRes.headers.get('ETag'), null);
    assert.equal(headRes.headers.get('Last-Modified'), null);
    assert.equal(headRes.headers.get('Content-Length'), null);
    assert.equal(await headRes.text(), '');
    assert.equal(rewriterUsed, false, 'HEAD must not run HTMLRewriter');

    const plainHeadRes = await serveAsset(
      new Request('https://sortinggeography.com/countries/fr/', { method: 'HEAD', headers: { Accept: 'text/html' } }),
      pageEnv,
      AFTER,
    );
    assert.equal(plainHeadRes.headers.get('Cache-Control'), 'no-cache');
    assert.equal(plainHeadRes.headers.get('ETag'), null);
    assert.equal(plainHeadRes.headers.get('Last-Modified'), null);
    assert.equal(plainHeadRes.headers.get('Content-Length'), null);
    assert.equal(await plainHeadRes.text(), '');
    assert.equal(rewriterUsed, false, 'plain HEAD must not run HTMLRewriter');

    const redirEnv = {
      ASSETS: {
        fetch: async () => new Response(null, { status: 307, headers: { Location: '/countries/fr/' } }),
      },
    };
    const headRedir = await serveAsset(
      new Request('https://sortinggeography.com/countries/fr?from=app', { method: 'HEAD', headers: { Accept: 'text/html' } }),
      redirEnv,
      AFTER,
    );
    assert.equal(headRedir.status, 307);
    assert.equal(headRedir.headers.get('Location'), '/countries/fr/?from=app');
    assert.equal(headRedir.headers.get('Cache-Control'), 'private, no-store');
    assert.equal(await headRedir.text(), '');
    assert.equal(rewriterUsed, false);
  } finally {
    delete globalThis.HTMLRewriter;
  }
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

// ---- Pre-launch .only-post strip & post-launch store links on / ------------
const VOID_TAGS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
  'link', 'meta', 'param', 'source', 'track', 'wbr',
]);

function stripByClass(html, className) {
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
      if (classes.includes(className)) {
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

function realBodyRewriter() {
  return class {
    constructor() {
      this.docHandlers = [];
      this.elHandlers = [];
    }
    onDocument(h) { this.docHandlers.push(h); return this; }
    on(selector, h) { this.elHandlers.push([selector, h]); return this; }
    transform(response) {
      const { docHandlers, elHandlers } = this;
      const bodyPromise = response.text().then((text) => {
        let out = text;
        for (const dh of docHandlers) {
          if (typeof dh.comments === 'function') {
            let removed = false;
            dh.comments({ remove: () => { removed = true; } });
            if (removed) out = out.replace(/<!--[\s\S]*?-->/g, '');
          }
        }
        for (const [selector, handler] of elHandlers) {
          const parts = selector.split(',').map((s) => s.trim());
          for (const sel of parts) {
            if (sel === 'html') {
              const added = [];
              handler.element({ setAttribute: (k, v) => added.push(`${k}="${v}"`) });
              if (added.length) out = out.replace(/<html\b([^>]*)>/i, `<html$1 ${added.join(' ')}>`);
            } else if (sel === '.only-post' || sel === '.only-pre') {
              let removed = false;
              handler.element({ remove: () => { removed = true; } });
              if (removed) out = stripByClass(out, sel.slice(1));
            } else if (sel === 'img') {
              out = out.replace(/<img\b([^>]*)>/gi, (full, attrs) => {
                const altM = /\balt\s*=\s*"([^"]*)"/i.exec(attrs);
                let action = null;
                let replacement = '';
                handler.element({
                  getAttribute: (k) => (k === 'alt' && altM ? altM[1] : null),
                  replace: (val) => { action = 'replace'; replacement = val; },
                  remove: () => { action = 'remove'; },
                });
                if (action === 'replace') return replacement;
                if (action === 'remove') return '';
                return full;
              });
            }
          }
        }
        return out;
      });
      const stream = new ReadableStream({
        async start(controller) {
          controller.enqueue(new TextEncoder().encode(await bodyPromise));
          controller.close();
        },
      });
      return new Response(stream, { status: response.status, statusText: response.statusText, headers: response.headers });
    }
  };
}

const HOME_HTML = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const GOOGLE_ID = 'com.emptycupmedia.sorting_geography';
const APPLE_ID = 'id6841887632';

test('pre-launch fetch of / removes .only-post and has no store ID in the body', async () => {
  globalThis.HTMLRewriter = realBodyRewriter();
  try {
    const env = {
      ASSETS: { fetch: async () => new Response(HOME_HTML, { headers: { 'Content-Type': 'text/html; charset=utf-8' } }) },
    };
    const res = await serveAsset(new Request('https://sortinggeography.com/', { headers: { Accept: 'text/html' } }), env, BEFORE);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get('Vary'), 'Accept');
    const body = await res.text();
    assert.match(body, /<html\b[^>]*\bdata-launch="pre"/i);
    assert.equal(body.includes(GOOGLE_ID), false, 'Google Play package ID leaked before launch');
    assert.equal(body.includes(APPLE_ID), false, 'App Store ID leaked before launch');
    assert.equal(body.includes('only-post'), false, '.only-post element remained before launch');
  } finally {
    delete globalThis.HTMLRewriter;
  }
});

test('post-launch fetch of / keeps both stores equally (Google Play then App Store)', async () => {
  globalThis.HTMLRewriter = realBodyRewriter();
  try {
    const env = {
      ASSETS: { fetch: async () => new Response(HOME_HTML, { headers: { 'Content-Type': 'text/html; charset=utf-8' } }) },
    };
    const res = await serveAsset(new Request('https://sortinggeography.com/', { headers: { Accept: 'text/html' } }), env, AFTER);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get('Vary'), 'Accept');
    const body = await res.text();
    assert.match(body, /<html\b[^>]*\bdata-launch="out"/i);
    const gi = body.indexOf(GOOGLE_ID);
    const ai = body.indexOf(APPLE_ID);
    assert.ok(gi !== -1, 'Google Play link missing after launch');
    assert.ok(ai !== -1, 'App Store link missing after launch');
    assert.ok(gi < ai, 'Google Play must appear before App Store');
  } finally {
    delete globalThis.HTMLRewriter;
  }
});

test('markdown for /: pre-launch has no store ID; post-launch preserves both store badge links via img alt text', async () => {
  globalThis.HTMLRewriter = realBodyRewriter();
  try {
    const env = {
      ASSETS: { fetch: async () => new Response(HOME_HTML, { headers: { 'Content-Type': 'text/html; charset=utf-8' } }) },
    };
    const preRes = await serveMarkdown(
      new Request('https://sortinggeography.com/', { headers: { Accept: 'text/markdown' } }),
      env,
      BEFORE,
    );
    assert.equal(preRes.status, 200);
    assert.equal(preRes.headers.get('Vary'), 'Accept');
    const preMd = await preRes.text();
    assert.equal(preMd.includes(GOOGLE_ID), false, 'Google Play ID leaked in pre-launch markdown');
    assert.equal(preMd.includes(APPLE_ID), false, 'App Store ID leaked in pre-launch markdown');

    const postRes = await serveMarkdown(
      new Request('https://sortinggeography.com/', { headers: { Accept: 'text/markdown' } }),
      env,
      AFTER,
    );
    assert.equal(postRes.status, 200);
    const postMd = await postRes.text();
    assert.ok(
      postMd.includes('[Get it on Google Play](https://play.google.com/store/apps/details?id=com.emptycupmedia.sorting_geography)'),
      `post-launch markdown missing Google Play badge link:\n${postMd.slice(0, 600)}`,
    );
    assert.ok(
      postMd.includes('[Download on the App Store](https://apps.apple.com/app/id6841887632)'),
      `post-launch markdown missing App Store badge link:\n${postMd.slice(0, 600)}`,
    );
  } finally {
    delete globalThis.HTMLRewriter;
  }
});

test('missing HTMLRewriter fails closed before launch on both HTML and markdown paths', async () => {
  delete globalThis.HTMLRewriter;
  const env = {
    ASSETS: { fetch: async () => new Response(HOME_HTML, { headers: { 'Content-Type': 'text/html; charset=utf-8' } }) },
  };
  await assert.rejects(
    () => serveAsset(new Request('https://sortinggeography.com/', { headers: { Accept: 'text/html' } }), env, BEFORE),
    /HTMLRewriter unavailable/,
  );
  const mdRes = await serveMarkdown(
    new Request('https://sortinggeography.com/', { headers: { Accept: 'text/markdown' } }),
    env,
    BEFORE,
  );
  assert.equal(mdRes.status, 503);
  const mdBody = await mdRes.text();
  assert.equal(mdBody.includes(GOOGLE_ID), false);
  assert.equal(mdBody.includes(APPLE_ID), false);
});
