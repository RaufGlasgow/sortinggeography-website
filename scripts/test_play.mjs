// The playable web rounds in play/ (pages from scripts/build_play.py): shuffle,
// score, share text, and what the pages may load or keep. Each rule is a
// function that lists problems; it must find none in the real files and some in
// a copy with that rule broken. Run: node --test scripts/test_play.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';

const PLAY = new URL('../play/', import.meta.url);
const read = (rel) => readFileSync(new URL(rel, PLAY), 'utf8');
const SLUGS = readdirSync(PLAY, { withFileTypes: true }).filter((e) => e.isDirectory()).map((e) => e.name);
const PAGES = Object.fromEntries(SLUGS.map((s) => [s, read(`${s}/index.html`)]));
const ROUNDS = Object.fromEntries(SLUGS.map((s) => [s,
  JSON.parse(/<script type="application\/json" id="round">(.*?)<\/script>/s.exec(PAGES[s])[1])]));
const SCRIPTS = Object.fromEntries(readdirSync(PLAY).filter((f) => f.endsWith('.js')).map((f) => [f, read(f)]));

const rules = await import('../play/round.js');
// round.js with one line changed on purpose.
async function broken(from, to) {
  const src = SCRIPTS['round.js'];
  assert.equal(src.split(from).length, 2, `test setup: ${from} must be in round.js once`);
  return import('data:text/javascript,' + encodeURIComponent(src.replace(from, to)));
}
function bites(check, real, bad) {
  assert.deepEqual(check(real), []);
  assert.notEqual(check(bad).length, 0, 'the rule was broken and nothing noticed');
}

test('there are rounds, each with five countries in order', () => {
  assert.ok(SLUGS.length >= 4, SLUGS.join(', '));
  for (const [slug, r] of Object.entries(ROUNDS)) {
    const values = r.countries.map((c) => Number(c.label.replace(/[^\d.]/g, '')));
    assert.equal(values.length, 5, slug);
    assert.deepEqual(values, [...values].sort((a, b) => b - a), `${slug}: highest first`);
    assert.equal(new Set(values).size, 5, `${slug}: no ties`);
  }
});

test('the start is shuffled and never already solved', async () => {
  const ids = ['a', 'b', 'c', 'd', 'e'];
  const problems = (m) => {
    const bad = [];
    const seen = new Set();
    // The first pass draws "leave everything where it is"; the next one does not.
    let draws = 0;
    const solvedFirst = () => (draws++ < 4 ? 0.999999 : 0);
    if (m.shuffleNotCanonical(ids, solvedFirst).join() === ids.join()) bad.push('started solved');
    for (let i = 0; i < 5000; i += 1) {
      const got = m.shuffleNotCanonical(ids);
      if (got.join() === ids.join()) bad.push('started solved');
      if ([...got].sort().join() !== ids.join()) bad.push(`lost a country: ${got}`);
      seen.add(got.join());
    }
    // All 120 orders but the right one. Missing one by chance in 5000: under 1 in 10^16.
    if (seen.size !== 119) bad.push(`only ${seen.size} different starts`);
    return bad;
  };
  bites(problems, rules, await broken('} while (arr.every(function (id, idx) { return id === ids[idx]; }));', '} while (false);'));
  // Not solved, but the same start every time.
  bites(problems, rules, await broken('Math.floor(random() * (i + 1))', '0'));
  assert.deepEqual(ids, ['a', 'b', 'c', 'd', 'e'], 'the right order itself is untouched');
});

const SCORES = [ // what the player did -> places right, percent
  ['bcdea', 0, 0], ['acdeb', 1, 20], ['abdec', 2, 40], ['abced', 3, 60], ['abcde', 5, 100],
];
test('the score for 0, 1, 2, 3 and 5 right', async () => {
  const problems = (m) => SCORES.flatMap(([order, right, percent]) => {
    const got = m.scorePositional([...order], [...'abcde']);
    return got.correctSlots === right && got.percent === percent && got.totalSlots === 5 ? [] : [`${order}: ${JSON.stringify(got)}`];
  });
  bites(problems, rules, await broken('playerOrder[i] === canonicalOrder[i]', 'playerOrder[i] >= canonicalOrder[i]'));
});

test('the shared text has the question, score and link, and gives nothing away', async () => {
  const problems = (m) => Object.entries(ROUNDS).flatMap(([slug, round]) => SCORES.flatMap(([, right, percent]) => {
    const text = m.buildShareText(round, { percent, correctSlots: right, totalSlots: 5 });
    const bad = [];
    const want = ['Sorting Geography', round.shareQuestion, `Score ${percent}% (${right} of 5 in the right place)`,
      `https://sortinggeography.com/play/${slug}/`].join('\n');
    if (text !== want) bad.push(`${slug}: ${text}`);
    for (const c of round.countries) {
      const digits = c.label.replace(/[^\d]/g, '');
      if (text.includes(c.name)) bad.push(`${slug}: names ${c.name}`);
      if (text.includes(c.label) || text.replace(/,/g, '').includes(digits)) bad.push(`${slug}: gives ${c.label}`);
    }
    return bad;
  }));
  bites(problems, rules, await broken('    round.url,', '    round.countries[0].name, round.url,'));
  bites(problems, rules, await broken('    round.url,', '    round.countries[0].label, round.url,'));
});

// The page announces exactly what createBoard() answers, so the answer must be what happened.
test('picking up, moving, keeping and cancelling: the answer is what happened to the order', async () => {
  const ids = ['a', 'b', 'c', 'd', 'e'];
  const problems = (m) => {
    const bad = [];
    const b = m.createBoard(ids);
    let atPickup = null;
    let seed = 7;
    const pick = (n) => { seed = (seed * 48271) % 2147483647; return seed % n; };
    for (let i = 0; i < 4000; i += 1) {
      const before = b.order().join();
      const held = b.picked();
      const what = ['activate', 'same', 'nudge', 'nudge', 'cancel', 'drop'][pick(6)];
      const id = what === 'same' && held ? held : ids[pick(5)];
      const at = pick(5);
      const got = { activate: () => b.activate(id), same: () => b.activate(id), nudge: () => b.nudge(pick(2) ? 1 : -1),
        cancel: () => b.cancel(), drop: () => b.drop(id, at) }[what]();
      const after = b.order().join();
      const say = (why) => bad.push(`${what} ${id}: ${before} -> ${after}, ${JSON.stringify(got)}: ${why}`);
      if ([...b.order()].sort().join() !== ids.join()) say('lost a country');
      if (got === null && after !== before) say('moved without a word');
      if (got && b.order()[got.position - 1] !== got.id) say('wrong position');
      if (got?.did === 'picked') { atPickup = before; if (after !== before) say('picking up moved something'); }
      if (got?.did === 'cancelled' && after !== atPickup) say('cancelled, yet not where it was picked up');
      if (got?.did === 'moved' && after === before && after === atPickup) say('nothing has moved');
      if (what === 'cancel' && held && got?.did !== 'cancelled') say('Escape did not cancel');
      if (what === 'same' && held && after !== before) say('keeping it moved it');
    }
    return bad.slice(0, 5);
  };
  bites(problems, rules, await broken('      order = before;\n', ''));                                  // Escape keeps the move
  bites(problems, rules, await broken('moving !== id || kept ?', 'moving !== id ?'));                   // Enter says "cancelled"
  bites(problems, rules, await broken('moving !== id || kept ?', 'true ?'));                            // always says "moved"
  bites(problems, rules, await broken('      return result(\'moved\', picked);', '      return null;')); // silent arrow keys
});

test('a missing value in a sentence throws instead of showing {name}', () => {
  assert.equal(rules.fill('{a} of {b}', { a: 1, b: 2 }), '1 of 2');
  assert.throws(() => rules.fill('{a} of {b}', { a: 1 }));
});

// ---- nothing kept, nobody told ------------------------------------------------------
const KEEPS_OR_CALLS = /\b(cookie|cookieStore|localStorage|sessionStorage|indexedDB|caches|serviceWorker|fetch|XMLHttpRequest|sendBeacon|WebSocket|EventSource|Worker|eval|Function)\b|\bimport\s*\(|https?:\/\/|["'`]\/\/|\.src\s*=(?!\s*c\.flag;)/;
const code = (src) => src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');

test('the scripts use no cookies, storage, tracking or network calls', () => {
  const problems = (files) => Object.entries(files).flatMap(([f, src]) => KEEPS_OR_CALLS.exec(code(src)) ? [`${f}: ${KEEPS_OR_CALLS.exec(code(src))[0]}`] : []);
  for (const line of ["document.cookie = 'a=1';", "localStorage.setItem('a', 1);", "sessionStorage.a = 1;",
    "navigator.sendBeacon('/x');", "fetch('/x');", "import('https://evil.example/x.js');", "new Image().src = 'https://evil.example/p.gif';", "new Image().src = '//evil.example/p.gif';", "const u = `//evil.example`;",
    'new Image().src = where;']) {
    bites(problems, SCRIPTS, { ...SCRIPTS, 'play.js': `${SCRIPTS['play.js']}\n${line}\n` });
  }
});

// ---- the pages against the site's own security rules (src/security.js) -----------------
// Every tag with its attributes, quoted either way or not at all, in any order.
function tags(html) {
  return [...html.matchAll(/<([a-z][a-z0-9]*)((?:"[^"]*"|'[^']*'|[^'">])*)>/gi)].map(([, name, rest]) => ({
    name: name.toLowerCase(),
    attrs: Object.fromEntries([...rest.matchAll(/([^\s"'>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g)]
      .map(([, key, dq, sq, bare]) => [key.toLowerCase(), dq ?? sq ?? bare ?? ''])),
  }));
}

test('the pages load only our own files and carry no inline script or style', () => {
  const problems = (html) => {
    const bad = [];
    for (const { name, attrs } of tags(html.replace(/<!--[\s\S]*?-->/g, ''))) {
      if (name === 'script' && !attrs.src && !/^application\/(?:ld\+)?json$/.test(attrs.type ?? '')) bad.push('inline script');
      if (name === 'style' || 'style' in attrs) bad.push('inline style');
      if (Object.keys(attrs).some((k) => k.startsWith('on'))) bad.push('inline handler');
      if (['iframe', 'object', 'embed', 'form', 'base'].includes(name)) bad.push(`<${name}>`);
      if (name === 'meta' && attrs['http-equiv']) bad.push('meta http-equiv');
      if (/^\s*javascript:/i.test(attrs.href ?? '')) bad.push('javascript: link');
      const loads = ['src', 'srcset', 'poster', 'data'].filter((k) => k in attrs).map((k) => attrs[k]);
      // A <link> loads its file, whatever its rel, except the two that only name a page.
      if (name === 'link' && !['canonical', 'alternate'].includes(attrs.rel)) loads.push(attrs.href ?? '');
      for (const url of loads) if (!/^(?:\.\.\/)+[\w./-]+$/.test(url)) bad.push(`<${name}> loads ${url}`);
    }
    return bad;
  };
  for (const html of Object.values(PAGES)) {
    const add = (extra) => html.replace('</body>', `${extra}</body>`);
    for (const extra of ['<script>1</script>', '<p style="color:red">x</p>', '<p onclick="x()">x</p>',
      '<script src="https://evil.example/x.js"></script>', '<img src="//evil.example/p.gif" alt="">',
      '<link rel="stylesheet" href="https://fonts.example/x.css">', '<iframe src="../"></iframe>',
      "<script src='https://evil.example/x.js'></script>", '<script src=https://evil.example/x.js></script>',
      '<link href="https://fonts.example/x.css" rel="stylesheet">', "<link href='//fonts.example/x.css' rel='stylesheet'>",
      '<link rel="preload" href="https://evil.example/x.js" as="script">', '<link rel=icon href=//evil.example/i.png>',
      '<img alt="" src=//evil.example/p.gif>', '<img alt="" src="../x.png" srcset="https://evil.example/p.gif 2x">',
      "<p onclick='x()'>x</p>", '<p style=color:red>x</p>', "<a href='javascript:x()'>x</a>"]) {
      bites(problems, html, add(extra));
    }
  }
  for (const r of Object.values(ROUNDS)) for (const c of r.countries) assert.match(c.flag, /^\.\.\/\.\.\/images\/flags\/[a-z]{2}\.svg$/);
});

test('no emoji, gold, orange or gradient in play/', () => {
  const problems = (texts) => texts.flatMap((t) => /\p{Extended_Pictographic}|gradient|\b(?:gold(?:enrod)?|orange)\b|#ff[a-f0-9]{2}00\b|#f[a-e]0\b/iu.exec(code(t)) ?? []);
  const all = [...Object.values(PAGES), ...Object.values(SCRIPTS), read('play.css')];
  for (const bad of ['\u{1F30D}', 'a { color: #ffa500; }', 'a { background: linear-gradient(red, blue); }']) bites(problems, all, [...all, bad]);
});
