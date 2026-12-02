// How the worker serves pages (Story 18.8): stamps the launch state from the
// one constant in src/launch.js. Kept apart from worker.js so a test can drive
// it with a fake asset store and a fake HTMLRewriter (scripts/test_launch.mjs).

import { launchState } from './launch.js';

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
    return new Response(null, { status: response.status, statusText: response.statusText, headers: out });
  }
  return stampLaunch(response, nowMs, globalThis.HTMLRewriter, fromApp ? url : null);
}

export function stampLaunch(response, nowMs, Rewriter = globalThis.HTMLRewriter, fromAppUrl = null) {
  const out = new Response(response.body, response);
  out.headers.delete('ETag');
  out.headers.delete('Last-Modified');
  out.headers.set('Cache-Control', fromAppUrl ? 'private, no-store' : 'no-cache');
  // The body changes length (attributes added, comments removed).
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
