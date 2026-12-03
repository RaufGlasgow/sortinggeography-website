// How the worker serves pages (Story 18.8): stamps the launch state from the
// one constant in src/launch.js, strips .only-post elements before launch, and
// serves Markdown for agents on core pages. Kept apart from worker.js so tests
// can drive it with a fake asset store and a fake HTMLRewriter without adding
// named exports to src/worker.js (workerd treats named exports as entrypoints).

import { launchState } from './launch.js';

// Core pages that support Accept: text/markdown negotiation (and emit Vary: Accept).
export const MARKDOWN_PATHS = new Set(['/', '/support/', '/press/', '/privacy/', '/terms/']);

// Pages: stamp the launch state. Everything else passes straight through.
//
// Conditional headers are dropped for pages and the validators removed from the
// answer: otherwise a browser holding the pre-launch copy sends If-None-Match,
// the asset layer answers 304 (the FILE has not changed), and the visitor keeps
// seeing the countdown after the moment. Pages are a few kilobytes; always
// sending them whole is the honest trade.
// Matches /countries/... and /<lang>/countries/... (mirroring scripts/check_sheet_links.py).
const COUNTRY_PATH = /^\/(?:[a-z]{2,3}(?:-[a-z0-9]{2,4})?\/)?countries\//;

export function isCountryFromApp(url) {
  return COUNTRY_PATH.test(url.pathname) && url.searchParams.get('from') === 'app';
}

// Preserve from=app on same-origin links to country pages (all/, summary, other
// countries); leave anchors, external links and non-country site links alone.
export function rewriteCountryHref(href, pageUrl) {
  if (!href) return null;
  const trimmed = href.trim();
  if (!trimmed || trimmed.startsWith('#')) return null;
  let target;
  try {
    target = new URL(trimmed, pageUrl);
  } catch {
    return null;
  }
  if (target.origin !== pageUrl.origin) return null;
  if (!COUNTRY_PATH.test(target.pathname)) return null;
  target.searchParams.set('from', 'app');
  return target.pathname + target.search + target.hash;
}

export async function serveAsset(request, env, nowMs) {
  const url = new URL(request.url);
  const accept = request.headers.get('Accept') || '';
  const isHead = request.method === 'HEAD';
  const looksLikePage = (request.method === 'GET' || isHead) &&
    (accept.includes('text/html') || !/\.[a-z0-9]+$/i.test(url.pathname) ||
     url.pathname.endsWith('.html'));
  if (!looksLikePage) return env.ASSETS.fetch(request);

  const fromApp = isCountryFromApp(url);
  const varyAccept = MARKDOWN_PATHS.has(url.pathname);
  const headers = new Headers(request.headers);
  headers.delete('If-None-Match');
  headers.delete('If-Modified-Since');
  const response = await env.ASSETS.fetch(new Request(request, { headers }));
  if (fromApp && response.status >= 300 && response.status < 400) {
    const loc = response.headers.get('Location');
    const rewritten = loc ? rewriteCountryHref(loc, url) : null;
    if (rewritten) {
      const out = new Response(isHead ? null : response.body, response);
      out.headers.set('Location', rewritten);
      out.headers.set('Cache-Control', 'private, no-store');
      return out;
    }
  }
  if (!(response.headers.get('Content-Type') || '').includes('text/html')) return response;
  if (isHead) {
    const out = new Headers(response.headers);
    out.delete('ETag');
    out.delete('Last-Modified');
    out.delete('Content-Length');
    out.set('Cache-Control', fromApp ? 'private, no-store' : 'no-cache');
    if (varyAccept) out.set('Vary', 'Accept');
    return new Response(null, { status: response.status, statusText: response.statusText, headers: out });
  }
  return stampLaunch(response, nowMs, globalThis.HTMLRewriter, fromApp ? url : null, varyAccept);
}

export function stampLaunch(
  response,
  nowMs,
  Rewriter = globalThis.HTMLRewriter,
  fromAppUrl = null,
  varyAccept = false,
) {
  if (typeof Rewriter !== 'function') {
    throw new Error('HTMLRewriter unavailable');
  }
  const out = new Response(response.body, response);
  out.headers.delete('ETag');
  out.headers.delete('Last-Modified');
  out.headers.set('Cache-Control', fromAppUrl ? 'private, no-store' : 'no-cache');
  if (varyAccept) out.headers.set('Vary', 'Accept');
  // The body changes length (attributes added, comments / .only-post removed).
  out.headers.delete('Content-Length');
  const state = launchState(nowMs);
  let rewriter = new Rewriter()
    // No served page carries an HTML comment (18.9b B5, 18.9c). The source
    // pages keep theirs: build markers (`<!-- launch:NAME -->`,
    // `<!-- feature:NAME -->`) and notes for whoever edits the page, none of
    // it for a visitor. HTMLRewriter's own parser finds the comments, so a
    // '<!--' inside a script or an attribute is never mistaken for one.
    // scripts/check_comments.py refuses such text in the source anyway, and
    // scripts/test_served.mjs fetches every page from the real worker.
    .onDocument({
      comments(comment) {
        comment.remove();
      },
    })
    .on('html', {
      element(el) {
        el.setAttribute('data-launch', state);
        // The server's clock, so the page's own countdown is not fooled by a
        // visitor whose clock is wrong.
        el.setAttribute('data-now', String(nowMs));
      },
    });
  if (state === 'pre') {
    // Before release, remove every .only-post element from HTML responses so
    // crawlers and no-CSS readers never see pre-release store links (404).
    rewriter = rewriter.on('.only-post', {
      element(el) {
        el.remove();
      },
    });
  }
  if (fromAppUrl) {
    // Country pages opened in the app's in-app browser (?from=app): hide the
    // "Back to the game" bar (players return via the in-app browser's Done
    // button) and keep from=app on links to other country pages (all/, summary,
    // other countries) so the bar stays hidden while browsing.
    rewriter = rewriter
      .on('.fromgame', {
        element(el) {
          el.remove();
        },
      })
      .on('a[href]', {
        element(el) {
          const raw = el.getAttribute('href');
          const decoded = raw ? raw.replace(/&amp;/g, '&') : raw;
          const rewritten = rewriteCountryHref(decoded, fromAppUrl);
          if (rewritten !== null) el.setAttribute('href', rewritten);
        },
      });
  }
  return rewriter.transform(out);
}

// ---- Markdown negotiation for agents ---------------------------------------
function parseAcceptQ(accept, targetType, targetSub) {
  let bestSpec = -1;
  let bestQ = 0;
  let explicit = false;
  for (const raw of accept.split(',')) {
    const parts = raw.trim().split(';').map((s) => s.trim()).filter(Boolean);
    if (!parts.length) continue;
    const [type, sub] = parts[0].toLowerCase().split('/');
    if (!type || !sub) continue;
    let spec = -1;
    if (type === targetType && sub === targetSub) spec = 2;
    else if (type === targetType && sub === '*') spec = 1;
    else if (type === '*' && sub === '*') spec = 0;
    else continue;
    let q = 1;
    for (const p of parts.slice(1)) {
      const m = /^q\s*=\s*([0-9.]+)$/i.exec(p);
      if (m) {
        const n = Number(m[1]);
        if (!Number.isNaN(n)) q = Math.max(0, Math.min(1, n));
      }
    }
    if (spec === 2) explicit = true;
    if (spec > bestSpec || (spec === bestSpec && q > bestQ)) {
      bestSpec = spec;
      bestQ = q;
    }
  }
  return { q: bestSpec >= 0 ? bestQ : 0, explicit };
}

export function prefersMarkdown(accept) {
  if (!accept) return false;
  const md = parseAcceptQ(accept, 'text', 'markdown');
  if (!md.explicit || md.q <= 0) return false;
  const html = parseAcceptQ(accept, 'text', 'html');
  return md.q > html.q;
}

function decodeEntities(text) {
  const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', mdash: '\u2014', ndash: '\u2013', minus: '-' };
  return text.replace(/&(?:#x([0-9a-f]+)|#(\d+)|([a-z]+));/gi, (m, hex, dec, name) => {
    if (hex) return String.fromCodePoint(parseInt(hex, 16));
    if (dec) return String.fromCodePoint(parseInt(dec, 10));
    return named[name.toLowerCase()] ?? m;
  });
}

function inlineToMarkdown(fragment, pageUrl) {
  let s = fragment;
  s = s.replace(/<a\b[^>]*\bhref\s*=\s*"([^"]*)"[^>]*>([\s\S]*?)<\/a>/gi, (_m, href, inner) => {
    const label = decodeEntities(inner.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim();
    if (!label) return '';
    const cleanHref = decodeEntities(href).trim();
    let dest = cleanHref;
    if (cleanHref && !/^(?:mailto:|#|https?:\/\/)/i.test(cleanHref)) {
      try { dest = new URL(cleanHref, pageUrl).href; } catch { dest = cleanHref; }
    }
    return `[${label}](${dest})`;
  });
  s = s.replace(/<(?:strong|b)\b[^>]*>([\s\S]*?)<\/(?:strong|b)>/gi, (_m, inner) => `**${inlineToMarkdown(inner, pageUrl).trim()}**`);
  s = s.replace(/<(?:em|i)\b[^>]*>([\s\S]*?)<\/(?:em|i)>/gi, (_m, inner) => `*${inlineToMarkdown(inner, pageUrl).trim()}*`);
  s = s.replace(/<code\b[^>]*>([\s\S]*?)<\/code>/gi, (_m, inner) => `\`${decodeEntities(inner.replace(/<[^>]+>/g, '')).trim()}\``);
  s = s.replace(/<[^>]+>/g, ' ');
  return decodeEntities(s).replace(/[ \t\r\n]+/g, ' ').trim();
}

function tableToMarkdown(tableHtml, pageUrl) {
  const rows = [];
  for (const trMatch of tableHtml.matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)) {
    const cells = [];
    for (const cellMatch of trMatch[1].matchAll(/<(?:th|td)\b[^>]*>([\s\S]*?)<\/(?:th|td)>/gi)) {
      cells.push(inlineToMarkdown(cellMatch[1], pageUrl).replace(/\|/g, '\\|'));
    }
    if (cells.length) rows.push(cells);
  }
  if (!rows.length) return '';
  const width = Math.max(...rows.map((r) => r.length));
  const pad = (r) => Array.from({ length: width }, (_, i) => r[i] || '');
  const hasThead = /<thead\b/i.test(tableHtml);
  const out = [];
  if (hasThead) {
    out.push(`| ${pad(rows[0]).join(' | ')} |`);
    out.push(`| ${Array(width).fill('---').join(' | ')} |`);
    for (const r of rows.slice(1)) out.push(`| ${pad(r).join(' | ')} |`);
  } else {
    out.push('| Field | Value |');
    out.push('| --- | --- |');
    for (const r of rows) out.push(`| ${pad(r).join(' | ')} |`);
  }
  return `\n\n${out.join('\n')}\n\n`;
}

export function htmlToMarkdown(html, pageUrl) {
  const mainMatch = /<main\b[^>]*>([\s\S]*?)<\/main>/i.exec(html);
  let body = mainMatch ? mainMatch[1] : html;
  body = body.replace(/<!--[\s\S]*?-->/g, '');
  body = body.replace(/<(?:script|style|svg|form)\b[^>]*>[\s\S]*?<\/(?:script|style|svg|form)>/gi, '');
  body = body.replace(/<table\b[^>]*>[\s\S]*?<\/table>/gi, (m) => tableToMarkdown(m, pageUrl));
  body = body.replace(/<h([1-3])\b[^>]*>([\s\S]*?)<\/h\1>/gi, (_m, lvl, inner) => {
    const text = inlineToMarkdown(inner, pageUrl);
    return text ? `\n\n${'#'.repeat(Number(lvl))} ${text}\n\n` : '';
  });
  body = body.replace(/<figcaption\b[^>]*>([\s\S]*?)<\/figcaption>/gi, (_m, inner) => {
    const text = inlineToMarkdown(inner, pageUrl);
    return text ? `\n\n**${text}**\n\n` : '';
  });
  body = body.replace(/<ol\b[^>]*class="[^"]*\ba-htp\b[^"]*"[^>]*>([\s\S]*?)<\/ol>/gi, (_m, inner) => inner);
  body = body.replace(/<(ul|ol)\b[^>]*>([\s\S]*?)<\/\1>/gi, (_m, tag, inner) => {
    let idx = 0;
    const items = [];
    for (const li of inner.matchAll(/<li\b[^>]*>([\s\S]*?)<\/li>/gi)) {
      idx += 1;
      const text = inlineToMarkdown(li[1], pageUrl);
      if (text) items.push(tag.toLowerCase() === 'ol' ? `${idx}. ${text}` : `- ${text}`);
    }
    return items.length ? `\n\n${items.join('\n')}\n\n` : '';
  });
  body = body.replace(/<div\b[^>]*class="[^"]*\bbadges\b[^"]*"[^>]*>([\s\S]*?)<\/div>/gi, (_m, inner) => {
    const links = [];
    for (const a of inner.matchAll(/<a\b[^>]*>[\s\S]*?<\/a>/gi)) {
      const md = inlineToMarkdown(a[0], pageUrl);
      if (md) links.push(`- ${md}`);
    }
    return links.length ? `\n\n${links.join('\n')}\n\n` : '';
  });
  body = body.replace(/<p\b[^>]*>([\s\S]*?)<\/p>/gi, (_m, inner) => {
    const text = inlineToMarkdown(inner, pageUrl);
    return text ? `\n\n${text}\n\n` : '';
  });
  body = body.replace(/<a\b[^>]*\bhref\s*=\s*"[^"]*"[^>]*>[\s\S]*?<\/a>/gi, (m) => {
    const md = inlineToMarkdown(m, pageUrl);
    return md ? ` ${md} ` : '';
  });
  body = body.replace(/<[^>]+>/g, '');
  body = decodeEntities(body);
  const lines = body.split('\n').map((l) => l.replace(/[ \t]+/g, ' ').trim());
  return lines.join('\n').replace(/\n{3,}/g, '\n\n').trim() + '\n';
}

export async function serveMarkdown(request, env, nowMs, Rewriter = globalThis.HTMLRewriter) {
  if (typeof Rewriter !== 'function') {
    return new Response('Service unavailable', { status: 503 });
  }
  const htmlReq = new Request(request.url, { method: 'GET', headers: { Accept: 'text/html' } });
  let res = await serveAsset(htmlReq, env, nowMs);
  if (!res.ok || !(res.headers.get('Content-Type') || '').includes('text/html')) {
    return res;
  }
  const hideClass = launchState(nowMs) === 'out' ? '.only-pre' : '.only-post';
  res = new Rewriter()
    .on(`${hideClass}, form, script, style, svg, .countdown, .a-st-n, .tag, a.btn`, {
      element(el) {
        el.remove();
      },
    })
    .on('img', {
      element(el) {
        const alt = decodeEntities(el.getAttribute('alt') || '').trim();
        if (alt) {
          el.replace(alt);
        } else {
          el.remove();
        }
      },
    })
    .transform(res);
  const html = await res.text();
  const canonicalUrl = `https://sortinggeography.com${new URL(request.url).pathname}`;
  const md = htmlToMarkdown(html, canonicalUrl);
  return new Response(request.method === 'HEAD' ? null : md, {
    status: res.status,
    headers: {
      'Content-Type': 'text/markdown; charset=utf-8',
      Vary: 'Accept',
      'Cache-Control': 'no-cache',
    },
  });
}
