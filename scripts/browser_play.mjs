// The web rounds in real, hidden browser engines: every round at every size, by
// drag, tap and keyboard, with the site's security policy ENFORCED; then every
// way a drag can end, what is announced, and what a screen reader gets. Each of
// those last checks must also fail on a play.js broken on purpose.
// By hand before a release that touches play/ (not in CI, which has no Playwright):
//   PLAYWRIGHT_CORE=<.../node_modules/playwright-core> PLAY_CHROMIUM=<binary> PLAY_WEBKIT=<binary> \
//     node scripts/browser_play.mjs [folder for screenshots]
import { createRequire } from 'node:module';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { CSP_REPORT_ONLY } from '../src/security.js';

for (const k of ['PLAYWRIGHT_CORE', 'PLAY_CHROMIUM', 'PLAY_WEBKIT']) if (!process.env[k]) { console.error(`${k} is not set; see the top of this file`); process.exit(2); }
const playwright = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE);
const R = fileURLToPath(new URL('..', import.meta.url));
const SHOT_DIR = process.argv[2];
const TYPES = { html: 'text/html; charset=utf-8', css: 'text/css', js: 'text/javascript', svg: 'image/svg+xml', woff2: 'font/woff2', png: 'image/png' };
const VIEWS = [
  ['se-light', 375, 667, 'light', 'tap'], ['se-dark', 375, 667, 'dark', 'drag'],
  ['se-safari', 375, 553, 'light', 'tap', 'reduce'], ['safari-drag', 375, 553, 'dark', 'drag'],
  ['ipad', 768, 1024, 'light', 'key'], ['desk', 1280, 800, 'dark', 'drag'], ['p390', 390, 844, 'light', 'tap'],
];
const SHOTS = new Set(['se-safari', 'se-dark', 'ipad']);

// play.js broken on purpose: [the check that must notice, text, what replaces it]
const BROKEN = {
  capture: ['lost capture', 'btn.addEventListener("lostpointercapture", abandonDrag);', ''],
  blur: ['window loses focus', 'window.addEventListener("blur", abandonDrag);', ''],
  cancel: ['system cancels', 'window.addEventListener("pointercancel", onWindowPointerCancel);', ''],
  second: ['second finger', 'finishDrag(false); /* a second finger', '/* a second finger'],
  check: ['Check during a drag', 'finishDrag(false);\n  const beforeTops = captureTops();\n  board.release();', 'const beforeTops = captureTops();\n  board.release();'],
  escape: ['Escape during a drag', 'const wasDragging = dragState !== null && dragState.active;\n  finishDrag(false);', 'const wasDragging = false;'],
  words: ['announced words', 'if (result.did === "picked")', 'if (result.did !== "picked") announce(S.srCancelled);\n  else if (result.did === "picked")'],
  rows: ['screen reader after the reveal', 'el.appendChild(words);', 'el.setAttribute("aria-label", words.textContent);'],
  list: ['screen reader after the reveal', 'listEl.setAttribute("aria-label", S.listLabelRevealed);', ''],
};
const tidy = (p) => p.waitForFunction(() => [...document.querySelectorAll('.band')].every((b) => !b.style.transform && !b.style.transition) && !document.getAnimations().some((a) => a.playState === 'running'));
const names = (p) => p.$$eval('#band-list .country-name', (l) => l.map((e) => e.textContent));
const said = (p, text) => p.waitForFunction((t) => document.getElementById('sr-live').textContent === t, text, { timeout: 1500 }).then(() => '', () => p.textContent('#sr-live').then((got) => `said "${got}", not "${text}"`));

async function main() {
  const csp = CSP_REPORT_ONLY.split('; report-uri')[0];
  const srv = http.createServer((q, s) => {
    const url = new URL(q.url, 'http://x');
    let u = decodeURI(url.pathname);
    if (u.endsWith('/')) u += 'index.html';
    let body;
    try { body = fs.readFileSync(path.join(R, u)); } catch (e) { s.writeHead(404); s.end(); return; }
    const ext = u.split('.').pop();
    const breakIt = u === '/play/play.js' && BROKEN[(/[?&]broken=(\w+)/.exec(q.headers.referer || '') || [])[1]];
    if (breakIt) {
      if (String(body).split(breakIt[1]).length !== 2) throw new Error(`test setup: not once in play.js: ${breakIt[1]}`);
      body = String(body).replace(breakIt[1], () => breakIt[2]);
    }
    if (ext === 'html') body = String(body).replace('<html ', '<html data-launch="' + (url.searchParams.has('out') ? 'out' : 'pre') + '" ');
    s.writeHead(200, { 'content-type': TYPES[ext] || 'text/plain', 'content-security-policy': csp });
    s.end(body);
  });
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  const base = 'http://127.0.0.1:' + srv.address().port;
  const measure = (p) => p.evaluate(() => {
    const seen = (sel) => [...document.querySelectorAll(sel)].filter((e) => e.offsetParent);
    return {
      game: document.querySelector('.game-screen').getBoundingClientRect().height, inner: innerHeight,
      wide: document.documentElement.scrollWidth - innerWidth,
      last: Math.max(...seen('.stage > *:not(.sr-only)').map((e) => e.getBoundingClientRect().bottom)),
      cut: seen('.country-name,.source-line,.score-meta,.q-cue,.q-title,.store-btn').filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.textContent),
      over: seen('.band').filter((b) => {
        const v = b.querySelector('.value-txt');
        return v && v.getBoundingClientRect().left < b.querySelector('.trailing').getBoundingClientRect().left - 1;
      }).map((b) => b.textContent),
      wrap: seen('.source-line,.score-meta,.q-cue,.score-derivation').filter((e) => e.getBoundingClientRect().height > parseFloat(getComputedStyle(e).lineHeight) * 1.5).map((e) => e.textContent),
    };
  });
  let fails = 0;
  const engines = { chrome: process.env.PLAY_CHROMIUM, safari: process.env.PLAY_WEBKIT };

  async function one(engine, browser, slug, [view, w, h, colorScheme, mode, motion]) {
    const out = view === 'p390';
    const c = await browser.newContext({ viewport: { width: w, height: h }, colorScheme, hasTouch: mode === 'tap', reducedMotion: motion || 'no-preference' });
    const p = await c.newPage();
    const err = [];
    p.on('pageerror', (e) => err.push(e.message));
    p.on('console', (m) => { if (m.type() === 'error') err.push(m.text()); });
    p.on('request', (r) => { if (!r.url().startsWith(base)) err.push('NET ' + r.url()); });
    p.on('response', (r) => { if (r.status() >= 400) err.push(r.status() + ' ' + r.url()); });
    await p.goto(base + '/play/' + slug + '/' + (out ? '?out' : ''), { waitUntil: 'networkidle' });
    const want = await p.evaluate(() => JSON.parse(document.getElementById('round').textContent).countries.map((x) => x.name));
    const start = await names(p);
    const h1 = await measure(p);
    if (SHOT_DIR && SHOTS.has(view)) await p.screenshot({ path: path.join(SHOT_DIR, `${engine}-${slug}-${view}-1.png`) });
    const target = view === 'se-dark' ? [want[0], want[1], want[2], want[4], want[3]] : want;
    for (let i = 0; i < 5; i += 1) {
      const order = await names(p);
      const j = order.indexOf(target[i]);
      if (j === i) continue;
      const rows = await p.$$('#band-list .band');
      if (mode === 'tap') {
        await rows[j].tap();
        await p.waitForSelector('.band.is-selected');
        await (await p.$$('#band-list .band'))[i].tap();
      } else if (mode === 'drag') {
        const a = await rows[j].boundingBox(), b = await rows[i].boundingBox();
        const x = a.x + 55; // by the flag: the browser's own picture drag must not start
        await p.mouse.move(x, a.y + a.height / 2);
        await p.mouse.down();
        await p.mouse.move(x, b.y + b.height / 2 + 4, { steps: 8 });
        await p.mouse.move(x, b.y + b.height / 2, { steps: 3 });
        await p.mouse.up();
      } else {
        await rows[j].focus();
        await p.keyboard.press('Enter');
        for (let k = j; k > i; k -= 1) await p.keyboard.press('ArrowUp');
        await p.keyboard.press('Enter');
      }
      await tidy(p);
    }
    const end = await names(p);
    await p.click('#check-btn');
    await tidy(p);
    const h2 = await measure(p);
    if (SHOT_DIR && SHOTS.has(view)) await p.screenshot({ path: path.join(SHOT_DIR, `${engine}-${slug}-${view}-2.png`) });
    const score = (await p.textContent('#score-pct')) + ' ' + (await p.textContent('#score-derivation'));
    const flags = await p.$$eval('.flag-svg', (l) => l.length === 5 && l.every((i) => i.naturalWidth > 0));
    const stores = await p.$$eval('.store-btn', (l) => l.filter((e) => e.offsetParent).map((e) => e.textContent + ' ' + e.href));
    // Catch the shared text at the browser's share call.
    await p.evaluate(() => Object.defineProperty(navigator, 'share', { configurable: true, value: async (d) => { window.shared = d.text; } }));
    await p.click('#share-btn');
    const shared = await p.evaluate(() => window.shared || '');
    const stored = await p.evaluate(async () => document.cookie.length + localStorage.length + sessionStorage.length + (await indexedDB.databases()).length + (await caches.keys()).length);
    const font = await p.evaluate(() => [...document.fonts].some((f) => f.family.includes('Comfortaa') && f.status === 'loaded'));
    const leak = !shared.includes('/play/' + slug + '/') || want.some((x) => shared.includes(x)) || /\d,\d{3}/.test(shared);
    const bad = [];
    const need = (ok, what) => { if (!ok) bad.push(what); };
    need(end.join() === target.join(), 'moves ' + end);
    need(start.join() !== want.join(), 'started solved');
    need(score === (view === 'se-dark' ? '60% 3 of 5 in the right place' : '100% 5 of 5 in the right place'), 'score ' + score);
    need(flags, 'flags'); need(!leak, 'share ' + shared); need(!stored, 'stored'); need(font, 'font'); need(!err.length, err.join(' | '));
    for (const m of [h1, h2]) need(m.game <= m.inner + 0.5 && m.last <= m.inner && m.wide <= 0 && !m.cut.length && !m.over.length && !m.wrap.length, JSON.stringify(m));
    need(stores.length === 2 && (out ? /^Google Play https:\/\/play\.google/.test(stores[0]) && /^App Store https:\/\/apps\.apple/.test(stores[1])
      : stores[0] === 'Google Play ' + base + '/' && stores[1] === 'App Store ' + base + '/'), 'stores ' + stores);
    if (bad.length) fails += 1;
    console.log(`${bad.length ? 'FAIL' : 'ok  '} ${engine} ${slug} ${view} ${mode}: board ends ${Math.round(h1.last)}, result ends ${Math.round(h2.last)} of ${h}${bad.length ? '\n     ' + bad.join('\n     ') : ''}`);
    await c.close();
  }

  // ---- how a drag ends, what is said, what a screen reader gets ----------------------
  async function open(browser, broken) {
    const c = await browser.newContext({ viewport: { width: 375, height: 667 } });
    const p = await c.newPage();
    await p.goto(`${base}/play/population-01/?broken=${broken || 'no'}`, { waitUntil: 'networkidle' });
    const round = await p.evaluate(() => JSON.parse(document.getElementById('round').textContent));
    return { c, p, round, start: await names(p) };
  }
  // Hold the first row two places down, button still pressed.
  async function hold(p) {
    const box = await (await p.$('.band')).boundingBox();
    const x = box.x + box.width / 2, y = box.y + box.height / 2;
    await p.evaluate(() => window.addEventListener('pointerdown', (e) => { window.pid = e.pointerId; }, { capture: true, once: true }));
    await p.mouse.move(x, y);
    await p.mouse.down();
    await p.mouse.move(x, y + 118, { steps: 6 });
    await p.waitForSelector('.band.is-dragging');
    return { x, y: y + 118 };
  }
  // After a drag that was called off: rows at rest, in the old order, and letting go changes nothing.
  async function calledOff(p, start) {
    const bad = [];
    const look = async (when) => {
      const left = await p.evaluate(() => [...document.querySelectorAll('.band')].filter((b) => b.classList.contains('is-dragging') || b.style.transform).length);
      if (left) bad.push(`${left} rows still displaced ${when}`);
      const now = await names(p);
      if (now.join() !== start.join()) bad.push(`order changed ${when}: ${now}`);
    };
    await look('at once');
    await p.mouse.up();
    await look('after letting go');
    return bad;
  }
  const press = (p, type, opts, row) => p.evaluate(([t, o, n]) => (n === undefined ? window : document.querySelectorAll('.band')[n])
    .dispatchEvent(new PointerEvent(t, { bubbles: true, cancelable: true, ...o, pointerId: o.pointerId ?? window.pid })), [type, opts, row]);
  const fillIn = (t, v) => t.replace(/\{(\w+)\}/g, (_m, k) => v[k]);

  const CHECKS = {
    'lost capture': async ({ p, start }) => {
      const at = await hold(p);
      await p.evaluate(() => document.querySelector('.is-dragging').releasePointerCapture(window.pid));
      await p.mouse.move(at.x, at.y + 1);
      return calledOff(p, start);
    },
    'window loses focus': async ({ p, start }) => { await hold(p); await p.evaluate(() => window.dispatchEvent(new Event('blur'))); return calledOff(p, start); },
    'system cancels': async ({ p, start }) => { await hold(p); await press(p, 'pointercancel', {}); return calledOff(p, start); },
    'second finger': async ({ p, start }) => {
      await hold(p);
      await press(p, 'pointerdown', { pointerId: 98, pointerType: 'touch', isPrimary: false }, 4);
      const bad = await calledOff(p, start);
      // A second MAIN pointer (a finger while the mouse drags) also starts its own drag, on a live row.
      await hold(p);
      const y = await p.evaluate(() => document.querySelectorAll('.band')[4].getBoundingClientRect().top + 20);
      await press(p, 'pointerdown', { pointerId: 99, pointerType: 'touch', isPrimary: true, clientX: 100, clientY: y }, 4);
      await press(p, 'pointermove', { pointerId: 99, pointerType: 'touch', isPrimary: true, clientX: 100, clientY: y - 59 });
      const moving = await p.$$eval('.band.is-dragging .country-name', (l) => l.map((e) => e.textContent));
      if (moving.join() !== start[4]) bad.push(`the second finger drags ${moving}, not ${start[4]}`);
      await press(p, 'pointerup', { pointerId: 99, pointerType: 'touch', isPrimary: true, clientX: 100, clientY: y - 59 });
      const now = await names(p);
      if (now[3] !== start[4]) bad.push(`the second finger's drop was lost: ${now}`);
      await p.mouse.up();
      return bad;
    },
    'Escape during a drag': async ({ p, start, round }) => {
      await hold(p);
      await p.keyboard.press('Escape');
      const bad = await calledOff(p, start);
      bad.push(await said(p, round.strings.srCancelled));
      return bad;
    },
    'Check during a drag': async ({ p, start, round }) => {
      await hold(p);
      await p.evaluate(() => document.getElementById('check-btn').click());
      await p.mouse.up();
      await tidy(p);
      const right = round.countries.filter((x, i) => start[i] === x.name).length;
      const bad = [await said(p, fillIn(round.strings.srScore, { percent: right * 20, correct: right, total: 5 }))];
      if (await p.$('.is-dragging')) bad.push('a row is still being dragged');
      if ((await names(p)).join() !== round.countries.map((x) => x.name).join()) bad.push('the answer is not in the right order');
      return bad;
    },
    'announced words': async ({ p, start, round }) => {
      const S = round.strings, bad = [];
      const expect = async (text, order) => {
        bad.push(await said(p, text));
        const now = await names(p);
        if (now.join() !== order.join()) bad.push(`after "${text}" the order is ${now}`);
      };
      const picked = fillIn(S.srSelected, { name: start[0], position: 1 });
      const moved = fillIn(S.srMoved, { name: start[0], position: 2, total: 5 });
      const swapped = [start[1], start[0], ...start.slice(2)];
      await p.focus('.band');
      await p.keyboard.press('Enter'); await expect(picked, start);
      await p.keyboard.press('Enter'); await expect(S.srCancelled, start);
      await p.keyboard.press('Enter'); await expect(picked, start);
      await p.keyboard.press('ArrowDown'); await expect(moved, swapped);
      for (const name of round.countries.map((x) => x.name)) {          // the line under the question, for every name, on one phone line
        const lines = await p.evaluate((t) => { const e = document.getElementById('q-cue'), old = e.textContent; e.textContent = t;
          const n = e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight); e.textContent = old; return n; }, fillIn(S.cueMoved, { name }));
        if (lines > 1.5) bad.push(`"${fillIn(S.cueMoved, { name })}" wraps`);
      }
      if (await p.textContent('#q-cue') !== fillIn(S.cueMoved, { name: start[0] })) bad.push('cue: ' + await p.textContent('#q-cue'));
      await p.keyboard.press('Escape'); await expect(S.srCancelled, start);
      await p.keyboard.press('Enter'); await expect(picked, start);
      await p.keyboard.press('ArrowDown'); await expect(moved, swapped);
      await p.focus('#check-btn');
      await p.keyboard.press('Escape'); await expect(S.srCancelled, start);
      if (await p.evaluate(() => document.activeElement.id) !== 'check-btn') bad.push('Escape moved the focus');
      await p.focus('.band');
      await p.keyboard.press('Enter'); await expect(picked, start);
      await p.keyboard.press('ArrowDown'); await expect(moved, swapped);
      await p.evaluate(() => { document.getElementById('sr-live').textContent = ''; });
      await p.keyboard.press('Enter'); await expect(moved, swapped);     // Enter keeps the move, and says so
      return bad;
    },
    'screen reader after the reveal': async ({ p, start, round }) => {
      await p.click('#check-btn');
      await tidy(p);
      const S = round.strings;
      const tree = await p.locator('#band-list').ariaSnapshot();
      const want = [`- list "${S.listLabelRevealed}":`, ...round.countries.map((x, i) => {
        const placed = start.indexOf(x.name) + 1;
        return '  - listitem: ' + JSON.stringify(fillIn(placed === i + 1 ? S.rowRight : S.rowWrong, { position: i + 1, total: 5, name: x.name, value: x.label, placed }));
      })].join('\n');
      const plain = (t) => t.replace(/"/g, '');
      return plain(tree) === plain(want) ? [] : [`screen reader gets:\n${tree}\n     wanted:\n${want}`];
    },
  };
  async function behave(engine, browser, name, broken) {
    const page = await open(browser, broken);
    const bad = (await CHECKS[name](page)).filter(Boolean);
    await page.c.close();
    const ok = broken ? bad.length > 0 : bad.length === 0;
    if (!ok) fails += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${engine} ${name}${broken ? `, broken on purpose (${broken}): ${ok ? 'noticed' : 'NOT noticed'}` : ''}${ok ? '' : '\n     ' + bad.join('\n     ')}`);
  }

  const slugs = JSON.parse(fs.readFileSync(path.join(R, 'src/play_rounds.json'), 'utf8')).rounds.map((r) => r.slug);
  await Promise.all(Object.entries(engines).map(async ([engine, executablePath]) => {
    const browser = await playwright[engine === 'chrome' ? 'chromium' : 'webkit'].launch({ executablePath });
    try {
      for (const name of Object.keys(CHECKS)) await behave(engine, browser, name);
      for (const [broken, [name]] of Object.entries(BROKEN)) await behave(engine, browser, name, broken);
      await Promise.all(slugs.map(async (slug) => { for (const v of VIEWS) await one(engine, browser, slug, v); }));
    } finally { await browser.close(); }
  }));
  console.log(fails ? `${fails} FAILED` : 'ok   all browser checks');
  srv.close();
  process.exitCode = fails ? 1 : 0;
}
main().catch((e) => { console.error(e); process.exit(2); });
