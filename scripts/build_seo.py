#!/usr/bin/env python3
"""Search, entity and link-preview tags on every served page, from one place (Story 18.3).

Each page's <head> carries one generated region:

    <!-- seo:head --> ...generated... <!-- /seo:head -->

holding:
  - the canonical URL (from the page's path);
  - Open Graph (og:type, og:site_name, og:url = canonical, og:title = the page's
    <title>, og:description = its meta description, og:locale, og:image +
    width/height/alt) and Twitter card (summary_large_image);
  - JSON-LD:
      * on each language's home page: an @graph with Organization (linked via
        @id, logo; no sameAs), WebSite, and ["MobileApplication", "VideoGame"]
        (inLanguage from src/facts.json "languages", installUrl from
        build_launch.STORES only at or after release, no ratings/reviews);
      * on every other page: a BreadcrumbList (Home > page).

Nothing is typed by hand per page.

    python3 scripts/build_seo.py           # fill the regions
    python3 scripts/build_seo.py --check   # CI: every page has exactly one current region

--check fails when a page has no region or a stale or hand-edited one, a
second canonical/og:/twitter: tag outside it, no <title> or description,
JSON-LD that does not parse or fails entity/breadcrumb rules, missing or
wrong-sized og:image, or hreflang links without x-default and the page itself.
Design-independent: Ra'uf's chosen look (18.3) changes the markup around it,
not these tags.
"""
from __future__ import annotations

import html
import json
import pathlib
import re
import struct
import sys
import time

_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import build_launch  # noqa: E402
import site_i18n  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE = "https://sortinggeography.com"
IGNORED = {"docs", "src", "scripts", "node_modules", ".git", ".github", ".wrangler", "functions"}
REGION = re.compile(r"(<!-- seo:head -->)(.*?)(<!-- /seo:head -->)", re.S)
PUBLISHER = "Empty Cup Media LLC"        # terms/index.html (Ra'uf 2026-11-19)

APP_NAME = "Sorting Geography"
APP_ALT_NAME = "Sorting Geography: Trivia Game"
APP_ICON_REL = "images/app-icon-1024.png"
APP_ICON_URL = f"{SITE}/{APP_ICON_REL}"
APP_ICON_SIZE = 1024

OG_IMAGE_REL = "images/og/og-1200x630.png"
OG_IMAGE_URL = f"{SITE}/{OG_IMAGE_REL}"
OG_IMAGE_WIDTH = 1200
OG_IMAGE_HEIGHT = 630
OG_IMAGE_ALT = "Sorting Geography — Daily Quiz: Rank the Countries, on Android and iOS"

ORG_ID = f"{SITE}/#organization"
APP_ID = f"{SITE}/#app"

LOCALE_FOLDERS = frozenset(lg.lower() for lg in site_i18n.GAME_LOCALES)

OG_LOCALES = {
    "en": "en_US",
    "de": "de_DE",
    "pt-PT": "pt_PT",
    "nl": "nl_NL",
    "es-419": "es_LA",
    "fr": "fr_FR",
    "ja": "ja_JP",
    "it": "it_IT",
    "ru": "ru_RU",
}

FORBIDDEN_RATING_KEYS = frozenset({
    "aggregateRating",
    "review",
    "reviews",
    "ratingValue",
    "ratingCount",
    "reviewCount",
})


def pages(root: pathlib.Path = ROOT) -> list[pathlib.Path]:
    return sorted(p for p in root.rglob("*.html") if not (set(p.relative_to(root).parts) & IGNORED))


# review-share L1: a language's copy of the English privacy policy is not its own page: its canonical (and
# og:url) is the English /privacy/.
ENGLISH_COPIES = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,4})?/(privacy/index\.html)")


def canonical_of(rel: str) -> str:
    m = ENGLISH_COPIES.fullmatch(rel)
    return url_of(m.group(1)) if m else url_of(rel)


def url_of(rel: str) -> str:
    if rel == "index.html":
        return SITE + "/"
    if rel.endswith("/index.html"):
        return f"{SITE}/{rel[:-len('index.html')]}"
    return f"{SITE}/{rel}"


def is_home(rel: str) -> bool:
    if rel == "index.html":
        return True
    m = re.fullmatch(r"([a-z]{2,3}(?:-[a-z0-9]{2,4})?)/index\.html", rel)
    return bool(m and m.group(1) in LOCALE_FOLDERS)


def home_url_for(rel: str) -> str:
    if not ENGLISH_COPIES.fullmatch(rel):
        m = re.match(r"([a-z]{2,3}(?:-[a-z0-9]{2,4})?)/", rel)
        if m and m.group(1) in LOCALE_FOLDERS:
            return f"{SITE}/{m.group(1)}/"
    return SITE + "/"


STORE_LEAK_RE = re.compile(
    r"id6841887632|com\.emptycupmedia\.sorting_geography"
    r"|play\.google\.com/store/apps|(?:apps|itunes)\.apple\.com/",
    re.I,
)


def store_urls() -> list[str]:
    """Store listing URLs from build_launch.STORES (non-None only)."""
    return [url for _k, _n, url in build_launch.STORES if url]


def is_post_launch(root: pathlib.Path = ROOT, now_ms: int | None = None) -> bool:
    """True at or after RELEASE_UTC_MS from src/launch.js (same rule as launchState)."""
    ms = build_launch.release_ms(root)
    now = int(time.time() * 1000) if now_ms is None else now_ms
    return now >= ms


def app_languages(root: pathlib.Path = ROOT) -> list[str]:
    """App languages from src/facts.json (the single source for #app inLanguage)."""
    facts = json.loads((root / "src" / "facts.json").read_text(encoding="utf-8"))
    langs = facts.get("languages")
    if not isinstance(langs, list) or not langs or not all(isinstance(x, str) for x in langs):
        raise SystemExit("src/facts.json: 'languages' must be a non-empty list of strings")
    return list(langs)


def og_locale_of(lang: str) -> str:
    if lang in OG_LOCALES:
        return OG_LOCALES[lang]
    for k, v in OG_LOCALES.items():
        if k.lower() == lang.lower():
            return v
    if "-" in lang:
        a, b = lang.split("-", 1)
        return f"{a.lower()}_{b.upper()}"
    return f"{lang.lower()}_{lang.upper()}"


def _attr(text: str, pattern: str) -> str | None:
    m = re.search(pattern, text, re.S)
    return html.unescape(m.group(1)).strip() if m else None


def title_of(text: str) -> str | None:
    return _attr(text, r"<title>(.*?)</title>")


def description_of(text: str) -> str | None:
    return _attr(text, r'<meta name="description" content="([^"]*)">')


def lang_of(text: str) -> str:
    return _attr(text, r'<html\b[^>]*\blang="([^"]+)"') or "en"


def page_label(title: str) -> str:
    return title.split(" — ", 1)[0].strip() or title


def home_json_ld(
    url: str,
    lang: str,
    desc: str,
    *,
    languages: list[str],
    install_urls: list[str] | None = None,
) -> dict:
    org = {
        "@id": ORG_ID,
        "@type": "Organization",
        "name": PUBLISHER,
        "url": SITE,
        "logo": {
            "@type": "ImageObject",
            "url": APP_ICON_URL,
            "width": APP_ICON_SIZE,
            "height": APP_ICON_SIZE,
        },
    }
    website = {
        "@id": f"{url}#website",
        "@type": "WebSite",
        "name": APP_NAME,
        "url": url,
        "inLanguage": lang,
        "description": desc,
        "publisher": {"@id": ORG_ID},
        "about": {"@id": APP_ID},
    }
    app = {
        "@id": APP_ID,
        "@type": ["MobileApplication", "VideoGame"],
        "name": APP_NAME,
        "alternateName": APP_ALT_NAME,
        "description": desc,
        "url": url,
        "operatingSystem": "Android, iOS",
        "applicationCategory": "GameApplication",
        "genre": ["Trivia", "Educational", "Puzzle"],
        "gamePlatform": ["Android", "iOS"],
        "inLanguage": languages,
        "offers": {
            "@type": "Offer",
            "price": "0",
            "priceCurrency": "USD",
        },
        "image": APP_ICON_URL,
        "publisher": {"@id": ORG_ID},
    }
    if install_urls:
        app["installUrl"] = list(install_urls)
    return {
        "@context": "https://schema.org",
        "@graph": [org, website, app],
    }


def breadcrumb_json_ld(rel: str, title: str) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Home",
                "item": home_url_for(rel),
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": page_label(title),
                "item": canonical_of(rel),
            },
        ],
    }


def _dump_ld(data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    return f'<script type="application/ld+json">{raw}</script>'


def region(rel: str, text: str, root: pathlib.Path = ROOT, now_ms: int | None = None) -> str:
    e = lambda s: html.escape(s, quote=True)
    url = canonical_of(rel)
    lang = lang_of(text)
    title, desc = title_of(text) or "", description_of(text) or ""
    out = [
        f'<link rel="canonical" href="{url}">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="Sorting Geography">',
        f'<meta property="og:url" content="{url}">',
        f'<meta property="og:title" content="{e(title)}">',
        f'<meta property="og:description" content="{e(desc)}">',
        f'<meta property="og:locale" content="{e(og_locale_of(lang))}">',
        f'<meta property="og:image" content="{OG_IMAGE_URL}">',
        f'<meta property="og:image:width" content="{OG_IMAGE_WIDTH}">',
        f'<meta property="og:image:height" content="{OG_IMAGE_HEIGHT}">',
        f'<meta property="og:image:alt" content="{e(OG_IMAGE_ALT)}">',
        '<meta name="twitter:card" content="summary_large_image">',
    ]
    if is_home(rel):
        langs = app_languages(root)
        install = store_urls() if is_post_launch(root, now_ms) else None
        out.append(_dump_ld(home_json_ld(url, lang, desc, languages=langs, install_urls=install)))
    else:
        out.append(_dump_ld(breadcrumb_json_ld(rel, title)))
    return "\n" + "\n".join(out) + "\n"


def render(rel: str, text: str, root: pathlib.Path = ROOT, now_ms: int | None = None) -> str:
    return REGION.sub(lambda m: m.group(1) + region(rel, text, root=root, now_ms=now_ms) + m.group(3), text)


def png_dimensions(path: pathlib.Path) -> tuple[int, int] | None:
    """Read (width, height) from a PNG IHDR chunk without external packages."""
    try:
        head = path.read_bytes()[:24]
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", head[16:24])


def _extract_ld_blocks(text: str) -> tuple[list[dict], list[str]]:
    blocks: list[dict] = []
    errs: list[str] = []
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', text, re.S):
        try:
            ld = json.loads(m.group(1))
        except ValueError as err:
            errs.append(f"JSON-LD does not parse ({err})")
            continue
        if not isinstance(ld, dict):
            errs.append("JSON-LD top-level value is not an object")
            continue
        blocks.append(ld)
    return blocks, errs


def _nodes_in(blocks: list[dict]) -> list[dict]:
    nodes: list[dict] = []
    for ld in blocks:
        graph = ld.get("@graph")
        if isinstance(graph, list):
            nodes.extend(n for n in graph if isinstance(n, dict))
        else:
            nodes.append(ld)
    return nodes


def _types_of(node: dict) -> set[str]:
    t = node.get("@type")
    if isinstance(t, str):
        return {t}
    if isinstance(t, list):
        return {x for x in t if isinstance(x, str)}
    return set()


def _find_forbidden_keys(obj: object, found: set[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in FORBIDDEN_RATING_KEYS:
                found.add(k)
            _find_forbidden_keys(v, found)
    elif isinstance(obj, list):
        for item in obj:
            _find_forbidden_keys(item, found)


def _site_file_exists(root: pathlib.Path, url: str) -> pathlib.Path | None:
    prefix = SITE + "/"
    if not isinstance(url, str) or not url.startswith(prefix):
        return None
    rel = url[len(prefix):]
    if not rel or ".." in pathlib.PurePosixPath(rel).parts:
        return None
    p = root / rel
    return p if p.is_file() else None


def _find_store_refs(obj: object, known_urls: list[str], found: list[str]) -> None:
    if isinstance(obj, str):
        if STORE_LEAK_RE.search(obj) or any(u in obj for u in known_urls):
            found.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _find_store_refs(v, known_urls, found)
    elif isinstance(obj, list):
        for item in obj:
            _find_store_refs(item, known_urls, found)


def check_entity(root: pathlib.Path = ROOT, now_ms: int | None = None) -> list[str]:
    """Semantic validation of entity JSON-LD, BreadcrumbList, and OG/Twitter tags."""
    bad: list[str] = []
    post = is_post_launch(root, now_ms)
    want_langs = app_languages(root)
    want_install = store_urls()
    dim_cache: dict[pathlib.Path, tuple[int, int] | None] = {}

    for p in pages(root):
        rel = str(p.relative_to(root))
        text = p.read_text(encoding="utf-8")

        # Open Graph + Twitter card tags on every page.
        og_img = _attr(text, r'<meta property="og:image" content="([^"]*)">')
        if not og_img:
            bad.append(f"{rel}: missing og:image")
        else:
            img_path = _site_file_exists(root, og_img)
            if img_path is None:
                bad.append(f"{rel}: og:image points to missing file ({og_img})")
            else:
                if img_path not in dim_cache:
                    dim_cache[img_path] = png_dimensions(img_path)
                dims = dim_cache[img_path]
                if dims != (OG_IMAGE_WIDTH, OG_IMAGE_HEIGHT):
                    bad.append(f"{rel}: og:image {og_img} is {dims}, expected {OG_IMAGE_WIDTH}x{OG_IMAGE_HEIGHT}")

        if _attr(text, r'<meta property="og:image:width" content="([^"]*)">') != str(OG_IMAGE_WIDTH):
            bad.append(f"{rel}: og:image:width must be {OG_IMAGE_WIDTH}")
        if _attr(text, r'<meta property="og:image:height" content="([^"]*)">') != str(OG_IMAGE_HEIGHT):
            bad.append(f"{rel}: og:image:height must be {OG_IMAGE_HEIGHT}")
        if not _attr(text, r'<meta property="og:image:alt" content="([^"]*)">'):
            bad.append(f"{rel}: missing og:image:alt")
        if not _attr(text, r'<meta property="og:locale" content="([^"]*)">'):
            bad.append(f"{rel}: missing og:locale")
        if _attr(text, r'<meta name="twitter:card" content="([^"]*)">') != "summary_large_image":
            bad.append(f"{rel}: twitter:card must be summary_large_image")

        blocks, parse_errs = _extract_ld_blocks(text)
        for err in parse_errs:
            bad.append(f"{rel}: {err}")
        if parse_errs:
            continue

        forbidden: set[str] = set()
        for blk in blocks:
            _find_forbidden_keys(blk, forbidden)
        if forbidden:
            bad.append(f"{rel}: JSON-LD contains forbidden rating/review field(s): {sorted(forbidden)}")

        if not post:
            leaks: list[str] = []
            for blk in blocks:
                _find_store_refs(blk, want_install, leaks)
            if leaks:
                bad.append(f"{rel}: JSON-LD contains store URL/ID before release: {leaks[0]!r}")

        nodes = _nodes_in(blocks)
        if is_home(rel):
            by_id = {n["@id"]: n for n in nodes if isinstance(n.get("@id"), str)}

            orgs = [n for n in nodes if "Organization" in _types_of(n)]
            if not orgs:
                bad.append(f"{rel}: home JSON-LD missing Organization node")
            else:
                org = orgs[0]
                if org.get("name") != PUBLISHER:
                    bad.append(f"{rel}: Organization.name is {org.get('name')!r}, expected {PUBLISHER!r}")
                if org.get("url") != SITE:
                    bad.append(f"{rel}: Organization.url is {org.get('url')!r}, expected {SITE!r}")
                logo = org.get("logo")
                logo_url = logo.get("url") if isinstance(logo, dict) else logo
                if _site_file_exists(root, logo_url or "") is None:
                    bad.append(f"{rel}: Organization.logo does not point to a served image ({logo_url!r})")
                if "sameAs" in org:
                    bad.append(f"{rel}: Organization must not have sameAs (got {org.get('sameAs')!r})")
                if not org.get("@id"):
                    bad.append(f"{rel}: Organization missing @id")

            websites = [n for n in nodes if "WebSite" in _types_of(n)]
            if not websites:
                bad.append(f"{rel}: home JSON-LD missing WebSite node")
            else:
                ws = websites[0]
                if ws.get("name") != APP_NAME:
                    bad.append(f"{rel}: WebSite.name is {ws.get('name')!r}")
                if ws.get("url") != canonical_of(rel):
                    bad.append(f"{rel}: WebSite.url is {ws.get('url')!r}, expected {canonical_of(rel)!r}")
                if ws.get("inLanguage") != lang_of(text):
                    bad.append(f"{rel}: WebSite.inLanguage is {ws.get('inLanguage')!r}, expected {lang_of(text)!r}")
                pub = ws.get("publisher")
                if not (isinstance(pub, dict) and pub.get("@id") in by_id and "Organization" in _types_of(by_id[pub["@id"]])):
                    bad.append(f"{rel}: WebSite.publisher must reference Organization by @id")

            apps = [n for n in nodes if {"MobileApplication", "VideoGame"}.issubset(_types_of(n))]
            if not apps:
                bad.append(f"{rel}: home JSON-LD missing ['MobileApplication', 'VideoGame'] node")
            else:
                app = apps[0]
                want_desc = description_of(text) or ""
                checks = [
                    ("name", APP_NAME),
                    ("alternateName", APP_ALT_NAME),
                    ("description", want_desc),
                    ("url", canonical_of(rel)),
                    ("operatingSystem", "Android, iOS"),
                    ("applicationCategory", "GameApplication"),
                    ("genre", ["Trivia", "Educational", "Puzzle"]),
                    ("gamePlatform", ["Android", "iOS"]),
                    ("inLanguage", want_langs),
                ]
                for field, expected in checks:
                    if app.get(field) != expected:
                        bad.append(f"{rel}: app.{field} is {app.get(field)!r}, expected {expected!r}")
                if post:
                    if want_install and app.get("installUrl") != want_install:
                        bad.append(f"{rel}: app.installUrl is {app.get('installUrl')!r}, expected {want_install!r}")
                else:
                    if "installUrl" in app or "sameAs" in app:
                        bad.append(f"{rel}: app must not carry installUrl or sameAs before release")
                offers = app.get("offers")
                if not (isinstance(offers, dict) and offers.get("price") == "0" and offers.get("priceCurrency") == "USD"):
                    bad.append(f"{rel}: app.offers must have price '0' and priceCurrency 'USD' (got {offers!r})")
                if _site_file_exists(root, app.get("image") or "") is None:
                    bad.append(f"{rel}: app.image does not point to a served image ({app.get('image')!r})")
                pub = app.get("publisher")
                if not (isinstance(pub, dict) and pub.get("@id") in by_id and "Organization" in _types_of(by_id[pub["@id"]])):
                    bad.append(f"{rel}: app.publisher must reference Organization by @id")
        else:
            crumbs = [n for n in nodes if "BreadcrumbList" in _types_of(n)]
            if not crumbs:
                bad.append(f"{rel}: sub-page JSON-LD missing BreadcrumbList")
            else:
                items = crumbs[0].get("itemListElement")
                if not isinstance(items, list) or len(items) < 2:
                    bad.append(f"{rel}: BreadcrumbList needs at least 2 itemListElement entries")
                else:
                    first, last = items[0], items[-1]
                    if not (isinstance(first, dict) and first.get("position") == 1 and first.get("name") == "Home"
                            and first.get("item") == home_url_for(rel)):
                        bad.append(f"{rel}: BreadcrumbList position 1 must be Home -> {home_url_for(rel)}")
                    if not (isinstance(last, dict) and last.get("position") == len(items)
                            and isinstance(last.get("name"), str) and last.get("name").strip()
                            and last.get("item") == canonical_of(rel)):
                        bad.append(f"{rel}: BreadcrumbList final item must point to {canonical_of(rel)}")
    return bad


def check(root: pathlib.Path = ROOT, now_ms: int | None = None) -> list[str]:
    bad = []
    for p in pages(root):
        rel = str(p.relative_to(root))
        text = p.read_text(encoding="utf-8")
        regions = REGION.findall(text)
        if len(regions) != 1:
            bad.append(f"{rel}: {len(regions)} seo:head regions (needs exactly one in <head>)")
            continue
        if not title_of(text) or not description_of(text):
            bad.append(f"{rel}: no <title> or meta description")
        if render(rel, text, root=root, now_ms=now_ms) != text:
            bad.append(f"{rel}: the seo:head region is stale or hand-edited; run scripts/build_seo.py")
        rest = REGION.sub(" ", text)
        if re.search(r'rel="canonical"|property="og:|name="twitter:', rest):
            bad.append(f"{rel}: a canonical, og:, or twitter: tag outside the generated region")
        for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', text, re.S):
            try:
                ld = json.loads(m.group(1))
                if not isinstance(ld, dict) or not ld.get("@context"):
                    bad.append(f"{rel}: JSON-LD without @context/@type")
                elif "@graph" in ld:
                    graph = ld["@graph"]
                    if not isinstance(graph, list) or not graph or not all(
                        isinstance(n, dict) and n.get("@type") for n in graph
                    ):
                        bad.append(f"{rel}: JSON-LD @graph without typed nodes")
                elif not ld.get("@type"):
                    bad.append(f"{rel}: JSON-LD without @context/@type")
            except ValueError as err:
                bad.append(f"{rel}: JSON-LD does not parse ({err})")
        hl = re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">', text)
        if hl:
            langs = {h for h, _ in hl}
            if "x-default" not in langs:
                bad.append(f"{rel}: hreflang links without x-default")
            if url_of(rel) not in {u for _, u in hl}:
                bad.append(f"{rel}: hreflang links that do not include the page itself")
    return bad + check_entity(root, now_ms=now_ms) + reciprocity(root)


def reciprocity(root: pathlib.Path = ROOT) -> list[str]:
    """review-share L1: hreflang sets must be complete and reciprocal ACROSS pages. Every page an alternate link
    names must exist here and carry exactly the same set back; a page with none must not be named by any."""
    by_url = {}
    for p in pages(root):
        rel = str(p.relative_to(root))
        text = p.read_text(encoding="utf-8")
        by_url[url_of(rel)] = (rel, frozenset(re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">', text)))
    bad = []
    for url, (rel, alts) in sorted(by_url.items()):
        for _lang, href in sorted(alts):
            if href not in by_url:
                bad.append(f"{rel}: hreflang names {href}, which is not a page here")
            elif by_url[href][1] != alts:
                bad.append(f"{rel}: hreflang set differs on {by_url[href][0]} (not reciprocal)")
    return bad


def build(root: pathlib.Path = ROOT, now_ms: int | None = None) -> None:
    for p in pages(root):
        rel = str(p.relative_to(root))
        text = p.read_text(encoding="utf-8")
        new = render(rel, text, root=root, now_ms=now_ms)
        if new != text:
            p.write_text(new, encoding="utf-8")
            print(f"wrote {rel}")


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        problems = check()
        if problems:
            print("seo check FAILED (Story 18.3):")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        print(f"ok   seo: canonical, Open Graph and structured data on {len(pages())} pages")
    else:
        build()
