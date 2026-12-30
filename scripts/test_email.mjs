// The welcome email (Story 18.5), ready for the Resend key. Plain Node:
// `node --test scripts/test_email.mjs`. The real worker is driven with a fake
// KV store, a fake rate limiter and a fake Resend (global fetch); nothing is
// sent anywhere.
import { test, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import worker from '../src/worker.js';
import { sendWelcomeEmail, sendViaResend, sentToday, BACKLOG_BATCH, MAX_FAILURES, DEFAULT_DAILY_SEND_CAP, dailyCap,
  DEFAULT_BACKLOG_PAUSE_MS, backlogPause } from '../src/mail.js';
import { readdirSync } from 'node:fs';
import { welcomeEmail, LANGS, pickLang, unsubscribeUrl, esc } from '../src/email.js';
import { unsubscribeToken, tokenValid } from '../src/token.js';

const FACTS = JSON.parse(readFileSync(new URL('../src/facts.json', import.meta.url), 'utf8'));
const SITE = 'https://sortinggeography.com';
const SECRET = 'test-secret';

function fakeKV(seed = {}) {
  const m = new Map(Object.entries(seed).map(([k, v]) => [k, JSON.stringify(v)]));
  return {
    m,
    async get(k) { return m.has(k) ? m.get(k) : null; },
    puts: [],
    async put(k, v, opts) { m.set(k, v); this.puts.push([k, opts]); },
    async delete(k) { m.delete(k); },
    async list() { return { keys: [...m.keys()].map((name) => ({ name })), list_complete: true }; },
  };
}

function fakeLimit(max = 1000) {
  const seen = new Map();
  return { seen, async limit({ key }) { const n = (seen.get(key) || 0) + 1; seen.set(key, n); return { success: n <= max }; } };
}

function envWith(extra = {}) {
  // BACKLOG_PAUSE_MS 0 keeps these tests fast; the pause has its own tests.
  return { LAUNCH_EMAILS: fakeKV(), SUBSCRIBE_LIMIT: fakeLimit(), UNSUBSCRIBE_SECRET: SECRET, BACKLOG_PAUSE_MS: '0', ...extra };
}

let sent;
let resendStatus;
const realFetch = globalThis.fetch;
beforeEach(() => {
  sent = [];
  resendStatus = 200;
  globalThis.fetch = async (url, init) => {
    assert.equal(url, 'https://api.resend.com/emails');
    const body = JSON.parse(init.body);
    sent.push(body);
    return new Response('{}', { status: typeof resendStatus === 'function' ? resendStatus(body) : resendStatus });
  };
});
afterEach(() => { globalThis.fetch = realFetch; });

function ctx() {
  const jobs = [];
  return { jobs, waitUntil: (p) => jobs.push(p) };
}

async function subscribe(env, fields, headers = {}) {
  const body = new FormData();
  for (const [k, v] of Object.entries(fields)) body.set(k, v);
  const h = { Origin: SITE, ...headers };
  if (h.Origin === null) delete h.Origin;
  const c = ctx();
  const res = await worker.fetch(new Request(`${SITE}/api/subscribe`, { method: 'POST', body, headers: h }), env, c);
  await Promise.all(c.jobs);
  return res;
}

// ---- the template -------------------------------------------------------------
for (const lang of LANGS) {
  test(`template ${lang}: subject, both parts, signed unsubscribe link and header`, async () => {
    const email = 'a+b@example.com';
    const token = await unsubscribeToken(email, SECRET);
    const { message } = welcomeEmail(email, lang, token);
    const unsub = unsubscribeUrl(email, token);
    assert.ok(unsub.includes('a%2Bb%40example.com') && unsub.includes(`&t=${encodeURIComponent(token)}`));
    assert.ok(message.subject.length > 0);
    assert.deepEqual(message.to, [email]);
    assert.ok(message.html.includes(`href="${esc(unsub)}"`), 'html carries the unsubscribe link');
    assert.ok(message.text.includes(unsub), 'text part carries the unsubscribe link');
    assert.equal(message.headers['List-Unsubscribe'], `<${unsub}>`);
    assert.equal(message.headers['List-Unsubscribe-Post'], 'List-Unsubscribe=One-Click');
    assert.match(message.html, new RegExp(`<html lang="${lang}">`));
  });

  test(`template ${lang}: question count from facts.json, no streak, no comment, no device names`, () => {
    const { message } = welcomeEmail('x@example.com', lang, 'tok');
    for (const part of [message.html, message.text]) {
      assert.ok(part.includes(String(FACTS.axes)), `count ${FACTS.axes} from facts.json`);
      assert.doesNotMatch(part, /\bstreaks?\b/i, 'no streak claims (Ra\'uf 2026-11-19)');
      assert.doesNotMatch(part, /nearly two hundred|hundreds of/i, 'a count in words cannot be checked');
      assert.doesNotMatch(part, /iPhone|iPad/, 'phone and tablet, never the device names');
      assert.doesNotMatch(part, /one click/i, 'unsubscribing is a link and a button now');
    }
    assert.equal(message.html.includes('<!--'), false);
  });
}

test("the English template carries Ra'uf's own sentence, word for word", () => {
  // sortinghistory-website-deploy/src/worker.js:266 (his commit 9dade19).
  const { message } = welcomeEmail('x@example.com', 'en', 'tok');
  assert.ok(message.text.includes("I developed this game for my wife and family, and I hope you'll enjoy it as much as we do."));
});

test('a welcome cannot be built without a token', () => {
  assert.throws(() => welcomeEmail('x@example.com', 'en'));
});

test('pickLang: a language with no template gets English', () => {
  assert.equal(pickLang('en'), 'en');
  assert.equal(pickLang('de'), LANGS.includes('de') ? 'de' : 'en');
  assert.equal(pickLang('xx'), 'en');
  assert.equal(pickLang(undefined), 'en');
});

test('the address cannot inject html: it only appears URL-encoded', () => {
  const { message } = welcomeEmail('"><script>@example.com', 'en', 'tok');
  assert.equal(message.html.includes('<script>'), false);
});

test('esc() makes translated words safe in the html', () => {
  assert.equal(esc('Fish & <chips> "x"'), 'Fish &amp; &lt;chips&gt; &quot;x&quot;');
});

test('tokens: right address and secret only', async () => {
  const t = await unsubscribeToken('x@example.com', SECRET);
  assert.equal(await tokenValid('x@example.com', t, SECRET), true);
  assert.equal(await tokenValid('y@example.com', t, SECRET), false);
  assert.equal(await tokenValid('x@example.com', t, 'other'), false);
  assert.equal(await tokenValid('x@example.com', t.slice(0, -1) + (t.endsWith('A') ? 'B' : 'A'), SECRET), false);
  assert.equal(await tokenValid('x@example.com', '', SECRET), false);
  assert.equal(await tokenValid('x@example.com', t, undefined), false);
});

// ---- the signup (E1, E3) ----------------------------------------------------------
test('signup without a key: stored with its language, nothing sent, no user agent kept', async () => {
  const env = envWith();
  const res = await subscribe(env, { email: 'One@Example.com', lang: 'de' }, { 'User-Agent': 'UA/1' });
  assert.equal(res.status, 200);
  const rec = JSON.parse(env.LAUNCH_EMAILS.m.get('one@example.com'));
  assert.deepEqual(Object.keys(rec).sort(), ['email', 'lang', 'source', 'timestamp'], 'exactly what the privacy page says');
  assert.equal(rec.lang, 'de');
  assert.equal(sent.length, 0);
});

test('a junk lang field is stored as en', async () => {
  const env = envWith();
  await subscribe(env, { email: 'x@example.com', lang: '<b>' });
  assert.equal(JSON.parse(env.LAUNCH_EMAILS.m.get('x@example.com')).lang, 'en');
});

test('the same address five times: one record, one welcome (E1)', async () => {
  const env = envWith({ RESEND_API_KEY: 'k' });
  for (let i = 0; i < 5; i += 1) assert.equal((await subscribe(env, { email: 'victim@example.com' })).status, 200);
  assert.equal(sent.length, 1);
});

test('a repeat signup keeps the first record untouched', async () => {
  const env = envWith();
  await subscribe(env, { email: 'x@example.com', lang: 'en' });
  const first = env.LAUNCH_EMAILS.m.get('x@example.com');
  await subscribe(env, { email: 'x@example.com', lang: 'de' });
  assert.equal(env.LAUNCH_EMAILS.m.get('x@example.com'), first);
});

test('a cross-site Origin is refused; our own origins pass (E1)', async () => {
  const env = envWith({ RESEND_API_KEY: 'k' });
  assert.equal((await subscribe(env, { email: 'a@example.com' }, { Origin: 'https://evil.example' })).status, 403);
  assert.equal(env.LAUNCH_EMAILS.m.size, 0);
  assert.equal((await subscribe(env, { email: 'b@example.com' }, { Origin: 'https://sortinggeography.com' })).status, 200);
  assert.equal((await subscribe(env, { email: 'c@example.com' }, { Origin: 'https://www.sortinggeography.com' })).status, 200);
});

test('the rate limit stops a burst from one IP, per IP (E1)', async () => {
  const env = envWith({ RESEND_API_KEY: 'k', SUBSCRIBE_LIMIT: fakeLimit(5) });
  const codes = [];
  for (let i = 0; i < 7; i += 1) {
    codes.push((await subscribe(env, { email: `p${i}@example.com` }, { 'CF-Connecting-IP': '1.2.3.4' })).status);
  }
  assert.deepEqual(codes, [200, 200, 200, 200, 200, 429, 429]);
  assert.equal(sent.length, 5);
  assert.equal((await subscribe(env, { email: 'q@example.com' }, { 'CF-Connecting-IP': '5.6.7.8' })).status, 200);
});

test('no rate-limit binding: signups are refused, not run unguarded', async () => {
  const env = envWith({ SUBSCRIBE_LIMIT: undefined, RESEND_API_KEY: 'k' });
  assert.equal((await subscribe(env, { email: 'x@example.com' })).status, 503);
  assert.equal(env.LAUNCH_EMAILS.m.size, 0);
  assert.equal(sent.length, 0);
});

test('the signup answer carries no open CORS header', async () => {
  const res = await subscribe(envWith(), { email: 'x@example.com' });
  assert.equal(res.headers.get('Access-Control-Allow-Origin'), null);
});

// ---- sending --------------------------------------------------------------------
test('signup with a key: welcome sent and the signup marked welcomed', async () => {
  const env = envWith({ RESEND_API_KEY: 'k' });
  await subscribe(env, { email: 'x@example.com', lang: 'en' });
  assert.equal(sent.length, 1);
  assert.deepEqual(sent[0].to, ['x@example.com']);
  assert.ok(sent[0].text && sent[0].html && sent[0].headers['List-Unsubscribe']);
  assert.ok(JSON.parse(env.LAUNCH_EMAILS.m.get('x@example.com')).welcomedAt);
});

test('no UNSUBSCRIBE_SECRET: nothing is sent (no honest unsubscribe link)', async () => {
  const env = envWith({ RESEND_API_KEY: 'k', UNSUBSCRIBE_SECRET: undefined });
  await subscribe(env, { email: 'x@example.com' });
  assert.equal(sent.length, 0);
});

test('Resend refuses: the signup stays, not welcomed, the failure counted', async () => {
  resendStatus = 403;
  const env = envWith({ RESEND_API_KEY: 'k' });
  const res = await subscribe(env, { email: 'x@example.com' });
  assert.equal(res.status, 200);
  const rec = JSON.parse(env.LAUNCH_EMAILS.m.get('x@example.com'));
  assert.equal(rec.welcomedAt, undefined);
  assert.equal(rec.failures, 1);
  assert.ok(rec.lastFailedAt);
});

test('unsubscribed while the welcome was in flight: the address is not brought back', async () => {
  const env = envWith({ RESEND_API_KEY: 'k' });
  globalThis.fetch = async () => { env.LAUNCH_EMAILS.m.delete('x@example.com'); return new Response('{}'); };
  assert.equal(await sendWelcomeEmail('x@example.com', 'en', env), 'sent');
  assert.equal(env.LAUNCH_EMAILS.m.has('x@example.com'), false);
});

// ---- unsubscribe (E2) -------------------------------------------------------------
async function unsub(env, email, token, method) {
  const url = `${SITE}/api/unsubscribe?email=${encodeURIComponent(email)}${token === null ? '' : `&t=${encodeURIComponent(token)}`}`;
  const init = method === 'POST'
    ? { method, body: 'List-Unsubscribe=One-Click', headers: { 'Content-Type': 'application/x-www-form-urlencoded' } }
    : {};
  return worker.fetch(new Request(url, init), env, ctx());
}

function onList(email) {
  return envWith({ LAUNCH_EMAILS: fakeKV({ [email]: { email } }) });
}

test('GET with a valid token only shows the confirm button; nothing is deleted', async () => {
  const env = onList('x@example.com');
  const res = await unsub(env, 'x@example.com', await unsubscribeToken('x@example.com', SECRET), 'GET');
  assert.equal(res.status, 200);
  const page = await res.text();
  assert.match(page, /<form method="post" action="\/api\/unsubscribe\?email=x%40example\.com&amp;t=/);
  assert.equal(env.LAUNCH_EMAILS.m.has('x@example.com'), true, 'a link scanner opening the URL deletes nothing');
});

test('POST with a valid token deletes (the button, and the one-click)', async () => {
  const env = onList('x@example.com');
  const res = await unsub(env, 'x@example.com', await unsubscribeToken('x@example.com', SECRET), 'POST');
  assert.equal(res.status, 200);
  assert.equal(env.LAUNCH_EMAILS.m.has('x@example.com'), false);
});

for (const [name, token] of [['no token', null], ['an empty token', ''], ['a wrong token', 'abc'],
  ["another address's token", 'OTHER']]) {
  test(`POST with ${name} is refused and deletes nothing (anyone could unsubscribe anyone)`, async () => {
    const env = onList('x@example.com');
    const t = token === 'OTHER' ? await unsubscribeToken('y@example.com', SECRET) : token;
    const res = await unsub(env, 'x@example.com', t, 'POST');
    assert.equal(res.status, 403);
    assert.equal(env.LAUNCH_EMAILS.m.has('x@example.com'), true);
    assert.match(await res.text(), /support@sortinggeography\.com/);
  });
}

test('no UNSUBSCRIBE_SECRET on the server: every unsubscribe is refused, none deletes', async () => {
  const env = { ...onList('x@example.com'), UNSUBSCRIBE_SECRET: undefined };
  const res = await unsub(env, 'x@example.com', await unsubscribeToken('x@example.com', SECRET), 'POST');
  assert.equal(res.status, 403);
  assert.equal(env.LAUNCH_EMAILS.m.has('x@example.com'), true);
});

// ---- the backlog (E4) -------------------------------------------------------------
async function backlog(env, fields) {
  const body = new FormData();
  for (const [k, v] of Object.entries(fields)) body.set(k, v);
  return worker.fetch(new Request(`${SITE}/api/send-welcome-backlog`, { method: 'POST', body }), env, ctx());
}

function seeded(n, welcomed = 0, extra = () => ({})) {
  const seed = {};
  for (let i = 0; i < n; i += 1) {
    seed[`p${i}@example.com`] = { email: `p${i}@example.com`, lang: 'en', ...(i < welcomed ? { welcomedAt: 'x' } : {}), ...extra(i) };
  }
  return fakeKV(seed);
}

test('backlog refuses without the secret, with a wrong one, and when the secret is unset', async () => {
  const env = envWith({ LAUNCH_EMAILS: seeded(2), EXPORT_SECRET: 's', RESEND_API_KEY: 'k' });
  assert.equal((await backlog(env, {})).status, 401);
  assert.equal((await backlog(env, { key: 'wrong' })).status, 401);
  assert.equal((await backlog({ ...env, EXPORT_SECRET: undefined }, { key: '' })).status, 401);
  assert.equal((await worker.fetch(new Request(`${SITE}/api/send-welcome-backlog?key=s`), env, ctx())).status, 405,
    'GET (key in the URL, into logs) is refused');
  assert.equal(sent.length, 0);
});

test('backlog dry run counts who is waiting and sends nothing', async () => {
  const env = envWith({ LAUNCH_EMAILS: seeded(5, 2), EXPORT_SECRET: 's', RESEND_API_KEY: 'k' });
  assert.deepEqual(await (await backlog(env, { key: 's' })).json(),
    { dryRun: true, waiting: 3, givenUp: 0, dailyCap: DEFAULT_DAILY_SEND_CAP });
  assert.equal(sent.length, 0);
});

test('backlog send without a Resend key or the unsubscribe secret is refused', async () => {
  assert.equal((await backlog(envWith({ LAUNCH_EMAILS: seeded(2), EXPORT_SECRET: 's' }), { key: 's', send: '1' })).status, 409);
  assert.equal((await backlog(envWith({ LAUNCH_EMAILS: seeded(2), EXPORT_SECRET: 's', RESEND_API_KEY: 'k', UNSUBSCRIBE_SECRET: undefined }),
    { key: 's', send: '1' })).status, 409);
});

test('backlog sends once to each waiting signup, in batches, never twice', async () => {
  const env = envWith({ LAUNCH_EMAILS: seeded(BACKLOG_BATCH + 5, 3), EXPORT_SECRET: 's', RESEND_API_KEY: 'k' });
  const first = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.equal(first.sent, BACKLOG_BATCH);
  assert.equal(first.remaining, 2);
  const second = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.equal(second.sent, 2);
  assert.equal(second.remaining, 0);
  assert.equal((await (await backlog(env, { key: 's', send: '1' })).json()).sent, 0);
  const to = sent.map((m) => m.to[0]);
  assert.equal(new Set(to).size, to.length, 'nobody got it twice');
  assert.equal(to.length, BACKLOG_BATCH + 2);
  assert.ok(!to.includes('p0@example.com'), 'already-welcomed signups are skipped');
});

test('backlog: refused addresses go last and are given up after MAX_FAILURES (E4)', async () => {
  // 45 addresses Resend always refuses, listed first, plus one good one.
  const kv = seeded(45);
  kv.m.set('good@example.com', JSON.stringify({ email: 'good@example.com', lang: 'en' }));
  resendStatus = (body) => (body.to[0] === 'good@example.com' ? 200 : 422);
  const env = envWith({ LAUNCH_EMAILS: kv, EXPORT_SECRET: 's', RESEND_API_KEY: 'k' });
  const outs = [];
  for (let i = 0; i < 2 * MAX_FAILURES + 2; i += 1) {
    outs.push(await (await backlog(env, { key: 's', send: '1' })).json());
    if (i === 1) {
      assert.ok(JSON.parse(kv.m.get('good@example.com')).welcomedAt,
        'by the second call the never-tried address goes ahead of the 40 that were refused');
    }
  }
  const last = outs.at(-1);
  assert.deepEqual([last.sent, last.failed, last.remaining, last.givenUp], [0, 0, 0, 45]);
  for (const [k, v] of kv.m) if (k.includes('@') && k !== 'good@example.com') assert.equal(JSON.parse(v).failures, MAX_FAILURES);
});

test('src/worker.js exports only its handler (workerd treats named exports as entrypoints)', () => {
  const src = readFileSync(new URL('../src/worker.js', import.meta.url), 'utf8');
  assert.deepEqual(src.match(/^export\b.*$/gm), ['export default {']);
});

test('the template words carry no number typed by hand (counts come from facts)', () => {
  const src = readFileSync(new URL('../src/email.js', import.meta.url), 'utf8');
  const words = src.slice(src.indexOf('const TEXT = {'), src.indexOf('export const LANGS'));
  assert.ok(words.length > 100, 'found the TEXT block');
  assert.doesNotMatch(words.replace(/\/\/.*$/gm, ''), /\b\d{2,}\b/, 'a count in the words must be ${f.<fact>}');
});

// ---- the daily cap (E6) -----------------------------------------------------------
test('past DAILY_SEND_CAP a signup is stored but not sent, and not counted a failure', async () => {
  const env = envWith({ RESEND_API_KEY: 'k', DAILY_SEND_CAP: '2' });
  for (const e of ['a@example.com', 'b@example.com', 'c@example.com']) {
    assert.equal((await subscribe(env, { email: e })).status, 200);
  }
  assert.equal(sent.length, 2);
  const c = JSON.parse(env.LAUNCH_EMAILS.m.get('c@example.com'));
  assert.equal(c.welcomedAt, undefined);
  assert.equal(c.failures, undefined, 'a capped welcome is deferred, not failed');
});

test('a refused send does not use up the cap', async () => {
  resendStatus = 500;
  const env = envWith({ RESEND_API_KEY: 'k', DAILY_SEND_CAP: '1' });
  await subscribe(env, { email: 'a@example.com' });
  resendStatus = 200;
  await subscribe(env, { email: 'b@example.com' });
  assert.ok(JSON.parse(env.LAUNCH_EMAILS.m.get('b@example.com')).welcomedAt);
});

test('the backlog stops at the cap and says so; the next day it sends the rest', async () => {
  const env = envWith({ LAUNCH_EMAILS: seeded(5), EXPORT_SECRET: 's', RESEND_API_KEY: 'k', DAILY_SEND_CAP: '3' });
  const day1 = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.deepEqual([day1.sent, day1.failed, day1.remaining, day1.capReached], [3, 0, 2, true]);
  const again = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.deepEqual([again.sent, again.failed, again.capReached], [0, 0, true], 'no failures recorded while capped');
  for (const k of [...env.LAUNCH_EMAILS.m.keys()]) if (!k.includes('@')) env.LAUNCH_EMAILS.m.delete(k); // a new UTC day
  const day2 = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.deepEqual([day2.sent, day2.remaining, day2.capReached], [2, 0, false]);
  assert.equal(sent.length, 5);
});

test('the counter is dated, expires, and is never a signup (export and backlog skip it)', async () => {
  const env = envWith({ RESEND_API_KEY: 'k', EXPORT_SECRET: 's' });
  await subscribe(env, { email: 'a@example.com' });
  const today = `sends:${new Date().toISOString().slice(0, 10)}`;
  assert.equal(env.LAUNCH_EMAILS.m.get(today), '1');
  const [, opts] = env.LAUNCH_EMAILS.puts.find(([k]) => k === today);
  assert.ok(opts && opts.expirationTtl > 0 && opts.expirationTtl <= 3 * 86400);
  const csv = await (await worker.fetch(new Request(`${SITE}/api/export-emails`, { headers: { Authorization: 'Bearer s' } }), env, ctx())).text();
  assert.equal(csv.trim().split('\n').length, 2, 'header + the one signup, no counter row');
  assert.deepEqual(await (await backlog(env, { key: 's' })).json(),
    { dryRun: true, waiting: 0, givenUp: 0, dailyCap: DEFAULT_DAILY_SEND_CAP });
});

for (const v of [undefined, '', '0', '-1', '1.5', 'lots']) {
  test(`DAILY_SEND_CAP=${JSON.stringify(v)} means the default cap, never no cap`, () => {
    assert.equal(dailyCap({ DAILY_SEND_CAP: v }), DEFAULT_DAILY_SEND_CAP);
  });
}

test('wrangler.toml sets DAILY_SEND_CAP to a positive whole number', () => {
  const toml = readFileSync(new URL('../wrangler.toml', import.meta.url), 'utf8');
  const m = toml.match(/^DAILY_SEND_CAP = "(\d+)"$/m);
  assert.ok(m && Number(m[1]) > 0 && dailyCap({ DAILY_SEND_CAP: m[1] }) === Number(m[1]));
});

// ---- one total for everything sent (team-lead 2026-11-20: Resend free = 100/day) --
test('every sender shares ONE daily total: a later launch-day send and the welcomes', async () => {
  const env = envWith({ RESEND_API_KEY: 'k', DAILY_SEND_CAP: '3', EXPORT_SECRET: 's' });
  const launch = { from: 'x', to: ['l@example.com'], subject: 's', html: 'h', text: 't' };
  assert.equal(await sendViaResend(env, launch), 'sent');          // a launch-day message
  await subscribe(env, { email: 'a@example.com' });                // a welcome
  assert.equal(await sentToday(env), 2);
  for (const e of ['b@example.com', 'c@example.com']) await subscribe(env, { email: e });
  assert.equal(await sendViaResend(env, launch), 'capped', 'the launch send stops at the shared cap too');
  assert.equal(sent.length, 3, 'never more than DAILY_SEND_CAP in a day, all senders together');
  const bl = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.deepEqual([bl.sent, bl.capReached], [0, true]);
  for (const k of [...env.LAUNCH_EMAILS.m.keys()]) if (!k.includes('@')) env.LAUNCH_EMAILS.m.delete(k); // next UTC day
  const next = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.deepEqual([next.sent, next.remaining], [1, 0], 'carries on where it stopped');
});

test('Resend answering 429 is "capped": no failure counted, the backlog stops for today', async () => {
  resendStatus = 429;
  const env = envWith({ LAUNCH_EMAILS: seeded(4), EXPORT_SECRET: 's', RESEND_API_KEY: 'k' });
  const out = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.deepEqual([out.sent, out.failed, out.capReached], [0, 0, true]);
  assert.equal(sent.length, 1, 'one try, then it stops for the day');
  for (const [k, v] of env.LAUNCH_EMAILS.m) if (k.includes('@')) assert.equal(JSON.parse(v).failures, undefined);
});

test('only src/mail.js sendViaResend talks to Resend (no sender can bypass the cap)', () => {
  const dir = new URL('../src/', import.meta.url);
  const hits = [];
  for (const f of readdirSync(dir)) {
    if (!f.endsWith('.js')) continue;
    // Code only: comments may name Resend; a call cannot hide in one.
    const src = readFileSync(new URL(f, dir), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|\s)\/\/.*$/gm, '$1'); // not the // in https://
    for (const m of src.matchAll(/resend\.com/gi)) hits.push(f);
  }
  assert.deepEqual(hits, ['mail.js']);
  const mail = readFileSync(new URL('mail.js', dir), 'utf8');
  const door = mail.slice(mail.indexOf('export async function sendViaResend'), mail.indexOf('export async function sendWelcomeEmail'));
  assert.ok(door.includes('api.resend.com/emails'), 'the one call is inside sendViaResend');
});

test('the cap in wrangler.toml stays at or under 90 a day (Resend free: 100 a day, 3,000 a month)', () => {
  // Raise this only with a paid Resend plan, and change this test with it.
  const toml = readFileSync(new URL('../wrangler.toml', import.meta.url), 'utf8');
  const cap = Number(toml.match(/^DAILY_SEND_CAP = "(\d+)"$/m)[1]);
  assert.ok(cap <= 90, `DAILY_SEND_CAP ${cap} leaves no margin under 100`);
  assert.ok(cap * 31 <= 3000, 'a full month at the cap stays under 3,000');
  assert.ok(DEFAULT_DAILY_SEND_CAP <= 90);
});

// ---- the pause between backlog sends (team-lead 2026-11-20) --------------------
test('the backlog pauses between sends, not before the first', async () => {
  const env = envWith({ LAUNCH_EMAILS: seeded(4), EXPORT_SECRET: 's', RESEND_API_KEY: 'k', BACKLOG_PAUSE_MS: '40' });
  const times = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url, init) => { times.push(Date.now()); return real(url, init); };
  const t0 = Date.now();
  const out = await (await backlog(env, { key: 's', send: '1' })).json();
  assert.equal(out.sent, 4);
  assert.ok(times[0] - t0 < 30, `no pause before the first send (${times[0] - t0} ms)`);
  for (let i = 1; i < times.length; i += 1) {
    assert.ok(times[i] - times[i - 1] >= 35, `send ${i} came ${times[i] - times[i - 1]} ms after the last`);
  }
});

test('the default pause is about 0.6 s, and a bad setting means the default', () => {
  assert.equal(DEFAULT_BACKLOG_PAUSE_MS, 600);
  assert.equal(backlogPause({}), 600);
  for (const v of ['', '-1', '1.5', 'x', null]) assert.equal(backlogPause({ BACKLOG_PAUSE_MS: v }), 600, String(v));
  assert.equal(backlogPause({ BACKLOG_PAUSE_MS: '0' }), 0);
  assert.equal(backlogPause({ BACKLOG_PAUSE_MS: '250' }), 250);
});

test('wrangler.toml does not turn the pause off', () => {
  const toml = readFileSync(new URL('../wrangler.toml', import.meta.url), 'utf8');
  assert.doesNotMatch(toml, /^BACKLOG_PAUSE_MS\s*=/m, 'the deployed worker uses the default pause');
});

// ---- security fixes B1-B3 (2026-11-23 audit) ----------------------------------
test('export neutralises CSV formula cells (=, +, -, @, tab, CR) with a leading quote (B1)', async () => {
  const kv = fakeKV({
    '=1+1@a.bc': { email: '=1+1@a.bc', timestamp: '2026-12-10T00:00:00.000Z', source: '=CMD("x"),y' },
    '+a@b.cd': { email: '+a@b.cd', timestamp: '2026-12-10T00:00:00.000Z', source: '-2+3' },
    '@a@b.cd': { email: '@a@b.cd', timestamp: '2026-12-10T00:00:00.000Z', source: '\t=1' },
    'ok@b.cd': { email: 'ok@b.cd', timestamp: '2026-12-10T00:00:00.000Z', source: '\r=1' },
  });
  const env = envWith({ LAUNCH_EMAILS: kv, EXPORT_SECRET: 's' });
  const res = await worker.fetch(new Request(`${SITE}/api/export-emails`, {
    headers: { Authorization: 'Bearer s' },
  }), env, ctx());
  assert.equal(res.status, 200);
  const csv = await res.text();
  assert.ok(csv.includes("'=1+1@a.bc,2026-12-10T00:00:00.000Z,\"'=CMD(\"\"x\"\"),y\""), `unexpected CSV:\n${csv}`);
  assert.ok(csv.includes("'+a@b.cd,2026-12-10T00:00:00.000Z,'-2+3"), `unexpected CSV:\n${csv}`);
  assert.ok(csv.includes("'@a@b.cd,2026-12-10T00:00:00.000Z,'\t=1"), `unexpected CSV:\n${csv}`);
  assert.ok(csv.includes("ok@b.cd,2026-12-10T00:00:00.000Z,\"'\r=1\""), `unexpected CSV:\n${csv}`);
});

test('signup keeps Referer only from our own origins; anything else is stored as direct (B1)', async () => {
  const env = envWith();
  const cases = [
    ['own1@example.com', 'https://sortinggeography.com/countries/de/', 'https://sortinggeography.com/countries/de/'],
    ['own2@example.com', 'https://www.sortinggeography.com/', 'https://www.sortinggeography.com/'],
    ['evil1@example.com', 'https://evil.example/page', 'direct'],
    ['evil2@example.com', '=HYPERLINK("https://evil.example")', 'direct'],
    ['evil3@example.com', 'https://sortinggeography.com.evil.example/', 'direct'],
    ['none@example.com', null, 'direct'],
  ];
  for (const [email, referer, expected] of cases) {
    const headers = { Origin: SITE };
    if (referer !== null) headers.Referer = referer;
    const res = await subscribe(env, { email }, headers);
    assert.equal(res.status, 200);
    assert.equal(JSON.parse(env.LAUNCH_EMAILS.m.get(email)).source, expected, `referer=${referer}`);
  }
});

test('export accepts Authorization: Bearer secret only; refuses ?key=, missing/wrong header, and unset secret (B2)', async () => {
  const kv = fakeKV({ 'a@example.com': { email: 'a@example.com', timestamp: '2026-12-10T00:00:00.000Z', source: 'direct' } });
  const env = envWith({ LAUNCH_EMAILS: kv, EXPORT_SECRET: 'top-secret' });
  assert.equal((await worker.fetch(new Request(`${SITE}/api/export-emails?key=top-secret`), env, ctx())).status, 401);
  assert.equal((await worker.fetch(new Request(`${SITE}/api/export-emails`), env, ctx())).status, 401);
  assert.equal((await worker.fetch(new Request(`${SITE}/api/export-emails`, { headers: { Authorization: 'top-secret' } }), env, ctx())).status, 401);
  assert.equal((await worker.fetch(new Request(`${SITE}/api/export-emails`, { headers: { Authorization: 'Bearer wrong' } }), env, ctx())).status, 401);
  assert.equal((await worker.fetch(new Request(`${SITE}/api/export-emails`, { headers: { Authorization: 'Bearer top-secreX' } }), env, ctx())).status, 401);
  assert.equal((await worker.fetch(new Request(`${SITE}/api/export-emails`, { headers: { Authorization: 'Bearer top-secret' } }),
    { ...env, EXPORT_SECRET: undefined }, ctx())).status, 401);
  const ok = await worker.fetch(new Request(`${SITE}/api/export-emails`, { headers: { Authorization: 'Bearer top-secret' } }), env, ctx());
  assert.equal(ok.status, 200);
  assert.ok((await ok.text()).includes('a@example.com'));
});

test('a signup with NO Origin header is refused with 403 and stores nothing (B3)', async () => {
  const env = envWith({ RESEND_API_KEY: 'k' });
  const body = new FormData();
  body.set('email', 'scripted@example.com');
  const c = ctx();
  const res = await worker.fetch(new Request(`${SITE}/api/subscribe`, { method: 'POST', body }), env, c);
  await Promise.all(c.jobs);
  assert.equal(res.status, 403);
  assert.equal(env.LAUNCH_EMAILS.m.size, 0);
  assert.equal(sent.length, 0);
});

// ---- the launch email (30 Dec 2026) ------------------------------------------------
async function launchMail(env, fields) {
  const body = new FormData();
  for (const [k, v] of Object.entries(fields)) body.set(k, v);
  return worker.fetch(new Request(`${SITE}/api/send-launch-mail`, { method: 'POST', body }), env, ctx());
}
function launchEnv(n, extra = {}) {
  const sentTo = [];
  globalThis.fetch = async (url, init) => { sentTo.push(JSON.parse(init.body)); return new Response('{}'); };
  return { sentTo, env: envWith({ LAUNCH_EMAILS: seeded(n, n), EXPORT_SECRET: 's', RESEND_API_KEY: 'k', LAUNCH_PAUSE_MS: '0', ...extra }) };
}

test('launch email: only with the key, and only a count without send=1', async () => {
  const { env, sentTo } = launchEnv(4);
  assert.equal((await launchMail(env, {})).status, 401);
  assert.equal((await launchMail(env, { key: 'wrong', send: '1', expect: '4' })).status, 401);
  assert.deepEqual(await (await launchMail(env, { key: 's' })).json(), { dryRun: true, waiting: 4, done: 0, unsure: 0 });
  assert.equal(sentTo.length, 0);
});

test('launch email: another number of people than expected sends nothing', async () => {
  const { env, sentTo } = launchEnv(5);
  assert.equal((await launchMail(env, { key: 's', send: '1', expect: '4' })).status, 409);
  assert.equal((await launchMail(env, { key: 's', send: '1' })).status, 409);
  assert.equal(sentTo.length, 0);
});

test('launch email: one message each, own working unsubscribe link, never twice', async () => {
  const { env, sentTo } = launchEnv(4);
  assert.equal((await (await launchMail(env, { key: 's', send: '1', expect: '4' })).json()).sent, 4);
  assert.deepEqual(sentTo.map((m) => m.to).sort(), [0, 1, 2, 3].map((i) => [`p${i}@example.com`]));
  for (const m of sentTo) {
    const [to] = m.to;
    const link = unsubscribeUrl(to, await unsubscribeToken(to, SECRET));
    assert.ok(m.text.includes(link) && m.html.includes(esc(link)) && m.headers['List-Unsubscribe'] === `<${link}>`);
    assert.ok(m.text.includes('who loves geography'));
    for (const other of sentTo) if (other !== m) assert.ok(!JSON.stringify(m).includes(other.to[0]));
  }
  assert.deepEqual(await (await launchMail(env, { key: 's' })).json(), { dryRun: true, waiting: 0, done: 4, unsure: 0 });
  await launchMail(env, { key: 's', send: '1', expect: '0' });
  assert.equal(sentTo.length, 4);
});

test('launch email: a refused message is reported and can go later; one who left is not brought back', async () => {
  const { env } = launchEnv(2);
  globalThis.fetch = async (url, init) => {
    const [to] = JSON.parse(init.body).to;
    if (to === 'p0@example.com') { env.LAUNCH_EMAILS.m.delete(to); return new Response('no', { status: 500 }); }
    return new Response('no', { status: 500 });
  };
  const r = await (await launchMail(env, { key: 's', send: '1', expect: '2' })).json();
  assert.deepEqual([r.sent, r.failed], [0, 2]);
  assert.equal(env.LAUNCH_EMAILS.m.has('p0@example.com'), false);
  assert.deepEqual(await (await launchMail(env, { key: 's' })).json(), { dryRun: true, waiting: 1, done: 0, unsure: 0 });
});

// Resend as documented: the same key within 24 hours is one message.
function resendOnce(onFirst = () => new Response('{}')) {
  const delivered = new Map();
  globalThis.fetch = async (url, init) => {
    const key = init.headers['Idempotency-Key'];
    assert.ok(key && key.length <= 256 && !key.includes('@'), 'every launch message carries a key without the address');
    if (delivered.has(key)) {
      assert.equal(init.body, delivered.get(key), 'a repeat is the very same message');
      return new Response('{}');
    }
    delivered.set(key, init.body);
    return onFirst();
  };
  return delivered;
}

test('launch email: two calls at the same moment still send one message each', async () => {
  const { env } = launchEnv(4);
  const delivered = resendOnce();
  await Promise.all([1, 2].map(() => launchMail(env, { key: 's', send: '1', expect: '4' })));
  assert.equal(delivered.size, 4);
  assert.equal((await (await launchMail(env, { key: 's' })).json()).done, 4);
});

test('launch email: a lost answer is asked again with the same key, not sent twice', async () => {
  const { env } = launchEnv(2);
  const delivered = resendOnce(() => { throw new Error('connection lost'); });
  const first = await (await launchMail(env, { key: 's', send: '1', expect: '2' })).json();
  assert.deepEqual([first.sent, first.failed], [0, 2]);
  const again = await (await launchMail(env, { key: 's', send: '1', expect: '2' })).json();
  assert.equal(again.sent, 2);
  assert.equal(delivered.size, 2);
});

test('launch email: a fault before the send does not count as sent', async () => {
  const { env } = launchEnv(1);
  const delivered = resendOnce();
  const get = env.LAUNCH_EMAILS.get.bind(env.LAUNCH_EMAILS);
  env.LAUNCH_EMAILS.get = async (k) => { if (k.startsWith('sends:')) throw new Error('KV'); return get(k); };
  assert.equal((await (await launchMail(env, { key: 's', send: '1', expect: '1' })).json()).failed, 1);
  env.LAUNCH_EMAILS.get = get;
  assert.equal((await (await launchMail(env, { key: 's', send: '1', expect: '1' })).json()).sent, 1);
  assert.equal(delivered.size, 1);
});

test('launch email: an unclear try older than 23 hours is reported, never sent again', async () => {
  const { env, sentTo } = launchEnv(1);
  const [k] = env.LAUNCH_EMAILS.m.keys();
  const record = JSON.parse(await env.LAUNCH_EMAILS.get(k));
  await env.LAUNCH_EMAILS.put(k, JSON.stringify({ ...record, launchMailTriedAt: new Date(Date.now() - 24 * 3600e3).toISOString() }));
  assert.deepEqual(await (await launchMail(env, { key: 's' })).json(), { dryRun: true, waiting: 0, done: 0, unsure: 1 });
  await launchMail(env, { key: 's', send: '1', expect: '0' });
  assert.equal(sentTo.length, 0);
});
