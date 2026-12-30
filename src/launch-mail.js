// The one launch email to everyone who left an address on the website. Each
// person gets their own message with their own unsubscribe link; nobody sees
// another address. Nobody gets it twice: every address has its own idempotency
// key, so Resend sends it once however often it is asked within 24 hours (two
// calls at once, an answer that got lost). launchMailTriedAt is written before
// the first try, launchMailAt only after Resend said yes. A try without a yes
// is repeated for 23 hours; after that it is "unsure" and never sent again by
// itself: look it up in Resend's own list.
import { FROM, esc, unsubscribeUrl } from './email.js';
import { isSignupKey, sendViaResend } from './mail.js';
import { unsubscribeToken } from './token.js';

export const SUBJECT = 'Sorting Geography is here!';
const IOS = 'https://apps.apple.com/app/id6841887632';
const ANDROID = 'https://play.google.com/store/apps/details?id=com.emptycupmedia.sorting_geography';

// Ra'uf's own words (his Gmail draft, 30 December 2026). A line is plain text;
// a link stands on its own line under its label.
const LINES = [
  ['Hi!'],
  ['You asked us to let you know when Sorting Geography was ready. It is!'],
  ["I made this game for my son, who loves geography. You get five countries and one question, like which is biggest, hottest, or has the most people, and you put them in order. A round takes a minute or two, and you'll meet all 195 countries along the way."],
  ['Get it for iPhone and iPad:', IOS],
  ['Get it for Android:', ANDROID],
  ["It's free to play. If you enjoy it, we'd love for you to share it with a friend!"],
  ['Have fun,', 'Sorting Geography'],
];
const NOTE = "You're getting this because you left your email address at sortinggeography.com. We'll only write again when new ways to sort arrive.";
const UNSUBSCRIBE = 'Unsubscribe and delete my address';

export function launchEmail(email, token) {
  const unsub = unsubscribeUrl(email, token);
  const line = (l) => (l.startsWith('https://') ? `<a href="${esc(l)}" style="color:#1c4f6b;">${esc(l)}</a>` : esc(l));
  const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>${esc(SUBJECT)}</title></head>
<body style="margin:0;padding:1.5rem;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;font-size:16px;line-height:1.5;color:#1f1d17;">
  <div style="max-width:560px;margin:0 auto;">
${LINES.map((p) => `    <p>${p.map(line).join('<br>')}</p>`).join('\n')}
    <hr style="border:none;border-top:1px solid #d9d2bf;margin:1.5rem 0;">
    <p style="font-size:.85rem;color:#4a473c;">${esc(NOTE)}<br><a href="${esc(unsub)}" style="color:#1c4f6b;">${esc(UNSUBSCRIBE)}</a></p>
  </div>
</body></html>`;
  const text = [...LINES.map((p) => `${p.join('\n')}\n`), NOTE, `${UNSUBSCRIBE}: ${unsub}`, ''].join('\n');
  return {
    from: FROM,
    to: [email],
    subject: SUBJECT,
    html,
    text,
    headers: {
      'List-Unsubscribe': `<${unsub}>`,
      'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click',
    },
  };
}

const RETRY_MS = 23 * 3600 * 1000; // inside Resend's 24 hours
// KV takes one write a second for one key, and Resend a few messages a second.
const DEFAULT_PAUSE_MS = 1100;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function launchKey(email) {
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(email));
  return `sg-launch-${[...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, '0')).join('')}`;
}

function stateOf(record, now) {
  if (record.launchMailAt) return 'done';
  if (!record.launchMailTriedAt) return 'waiting';
  return now - Date.parse(record.launchMailTriedAt) < RETRY_MS ? 'waiting' : 'unsure';
}

// POST key=<EXPORT_SECRET>: counts who is waiting, sends nothing.
// + send=1&expect=<that count>: sends. Another count than expected: nothing goes.
export async function handleLaunchMail(request, env) {
  const form = await request.formData().catch(() => null);
  const key = form?.get('key');
  if (!env.EXPORT_SECRET || !key || key !== env.EXPORT_SECRET) {
    return new Response('Unauthorized', { status: 401 });
  }
  const waiting = [];
  let done = 0;
  let unsure = 0;
  let cursor = null;
  do {
    const list = await env.LAUNCH_EMAILS.list(cursor ? { cursor } : {});
    for (const entry of list.keys) {
      if (!isSignupKey(entry.name)) continue;
      const value = await env.LAUNCH_EMAILS.get(entry.name);
      if (!value) continue;
      let record;
      try { record = JSON.parse(value); } catch { continue; }
      const state = stateOf(record, Date.now());
      if (state === 'done') done += 1;
      else if (state === 'unsure') unsure += 1;
      else waiting.push(entry.name);
    }
    cursor = list.list_complete ? null : list.cursor;
  } while (cursor);
  if (form.get('send') !== '1') return Response.json({ dryRun: true, waiting: waiting.length, done, unsure });
  if (!env.RESEND_API_KEY || !env.UNSUBSCRIBE_SECRET) {
    return Response.json({ error: 'mail is not set up; nothing sent' }, { status: 409 });
  }
  if (form.get('expect') !== String(waiting.length)) {
    return Response.json({ error: 'another number of people than expected; nothing sent', waiting: waiting.length },
      { status: 409 });
  }

  let sent = 0;
  let failed = 0;
  const pause = env.LAUNCH_PAUSE_MS == null ? DEFAULT_PAUSE_MS : Number(env.LAUNCH_PAUSE_MS);
  for (const email of waiting) {
    try {
      const stored = await env.LAUNCH_EMAILS.get(email);
      if (!stored) continue; // unsubscribed meanwhile
      const record = JSON.parse(stored);
      if (stateOf(record, Date.now()) !== 'waiting') continue;
      if (!record.launchMailTriedAt) {
        await env.LAUNCH_EMAILS.put(email, JSON.stringify({ ...record, launchMailTriedAt: new Date().toISOString() }));
      }
      const message = launchEmail(email, await unsubscribeToken(email, env.UNSUBSCRIBE_SECRET));
      const result = await sendViaResend(env, message, await launchKey(email));
      await sleep(pause);
      if (result === 'sent') {
        sent += 1;
        const latest = await env.LAUNCH_EMAILS.get(email);
        if (latest) {
          await env.LAUNCH_EMAILS.put(email, JSON.stringify({ ...JSON.parse(latest), launchMailAt: new Date().toISOString() }));
        }
        continue;
      }
      failed += 1;
      if (result === 'capped') {
        // Certainly not sent: back to what it was, so tomorrow is a first try.
        if (await env.LAUNCH_EMAILS.get(email)) await env.LAUNCH_EMAILS.put(email, stored);
        break;
      }
    } catch (e) {
      failed += 1; // the next call asks again with the same key
    }
  }
  return Response.json({ dryRun: false, sent, failed, waiting: waiting.length - sent, unsure });
}
