#!/usr/bin/env python3
"""Mutation tests for the site's guards (Stories 18.8 and 18.9).

A check that cannot fail is not a check. Each case copies the site to a temp
directory, breaks one thing on purpose, and asserts the guard goes RED; the
untouched copy must be GREEN, and a few look-alikes that are fine must stay
green too (so the guard is not just red at everything).

    python3 scripts/test_checks.py
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Collection
import functools
import html
import os
import pathlib
import re
import shutil
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import build_launch  # noqa: E402
import check_platform  # noqa: E402
import check_store_pages  # noqa: E402
import check_sheet_links  # noqa: E402
import build_i18n  # noqa: E402
import build_seo  # noqa: E402
import build_sheets  # noqa: E402
import build_credits  # noqa: E402
import site_i18n  # noqa: E402
import build_features  # noqa: E402
import game_accuracy  # noqa: E402
import check_comments  # noqa: E402
import check_wrangler_pin  # noqa: E402
import json  # noqa: E402
import subprocess  # noqa: E402

RELEASE = build_launch.release_ms(ROOT)
EARLY = RELEASE - 30 * build_launch.DAY_MS        # a month before: store-link rule asleep
# Every date payload below comes FROM the constant, so moving the release (or
# parking it while the date is not known, Ra'uf 2026-12-10) never breaks a test.
_LIS = build_launch.moment(RELEASE).astimezone(build_launch.ZoneInfo("Europe/Lisbon"))
DATE = build_launch.date_text(RELEASE)                       # e.g. 10 December 2026
DATE_US_TH = f"{_LIS.strftime('%B')} {_LIS.day}th"           # e.g. December 10th
DATE_ISO = _LIS.strftime("%Y-%m-%d")                         # e.g. 2026-12-10
failures: list[str] = []
CASES: list[tuple[str, Callable[[], None]]] = []
DEFAULT_FAILED_FILE = ROOT / ".scratch/site-tests/last-failed.txt"


def _add_case(case_name: str, fn: Callable[[], None]) -> None:
    CASES.append((case_name, fn))


def _named_case(prefix: str):
    """Defer `*_case(name, ...)` calls into CASES without changing case definitions."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(name, *args, **kwargs):
            _add_case(f"{prefix}: {name}", lambda: fn(name, *args, **kwargs))
        wrapper._impl = fn
        return wrapper
    return deco


def _solo_case(case_name: str):
    """Defer 0-arg case function calls into CASES using the existing function or label."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper():
            _add_case(case_name, fn)
        wrapper._impl = fn
        return wrapper
    return deco


def write_safe(p: pathlib.Path, text: str) -> None:
    """Write text to p, breaking any symlink first so ROOT is never mutated."""
    if p.is_symlink():
        p.unlink()
    p.write_text(text, encoding="utf-8")


FOLDER_TO_LANG = {site_i18n.folder(lg).rstrip("/"): lg for lg in site_i18n.GAME_LOCALES}
LANG_FOLDERS = frozenset(FOLDER_TO_LANG)
LANG_ARBS = frozenset(site_i18n.arb_name(lg) for lg in site_i18n.GAME_LOCALES)


def _copy_countries(src: pathlib.Path, dst: pathlib.Path, mode: str) -> None:
    """Share a countries/ tree in a site copy: one symlink, or per-file links ("links")."""
    if mode == "symlink":
        dst.symlink_to(src)
        return
    if mode != "links":
        raise ValueError(mode)
    dst.mkdir()
    for sub in src.iterdir():
        if not sub.is_dir():
            continue
        dst_sub = dst / sub.name
        dst_sub.mkdir()
        for child in sub.iterdir():
            if child.is_dir():
                dst_child = dst_sub / child.name
                dst_child.mkdir()
                for f in child.iterdir():
                    (dst_child / f.name).symlink_to(f)
            else:
                (dst_sub / child.name).symlink_to(child)


def copy_site(
    copy_assets: bool = False,
    copy_countries: str = "symlink",
    strip_langs: bool = False,
    link_langs: Collection[str] | None = None,
) -> pathlib.Path:
    if isinstance(link_langs, str):
        raise TypeError("link_langs must be a collection of language codes, not str")
    link_set = None if link_langs is None else set(link_langs)

    def _countries_mode(lang: str) -> str:
        if copy_countries == "links" and link_set is not None and lang not in link_set:
            return "symlink"
        return copy_countries

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-site-"))
    for item in ROOT.iterdir():
        if item.name in {".git", ".wrangler", "node_modules", ".scratch"}:
            continue
        if strip_langs and item.name in LANG_FOLDERS:
            continue
        if not copy_assets and item.name in {"images", "fonts"} and item.is_dir():
            (tmp / item.name).symlink_to(item)
            continue
        if item.name == "countries" and item.is_dir():
            if copy_countries != "skip":
                _copy_countries(item, tmp / "countries", _countries_mode("en"))
            continue
        if item.name in LANG_FOLDERS and item.is_dir() and (item / "countries").is_dir():
            # A language folder holds its own 195 country pages (feat/sheets-i18n): copying
            # them for every test made test_checks.py run over an hour. Same rule as the
            # English countries/ tree: shared, not copied, unless a test asks for "links"
            # (and includes this language in link_langs, if given).
            shutil.copytree(item, tmp / item.name, ignore=lambda d, names: ["countries"] if pathlib.Path(d) == item else [])
            if copy_countries != "skip":
                _copy_countries(
                    item / "countries",
                    tmp / item.name / "countries",
                    _countries_mode(FOLDER_TO_LANG[item.name]),
                )
            continue
        if item.name == "src" and item.is_dir():
            src_dst = tmp / "src"
            src_dst.mkdir()
            for child in item.iterdir():
                if child.name == "sheets_manifest.json" or (
                        child.name.startswith("sheets_manifest_") and child.suffix == ".json"):
                    # each language's manifest goes with its countries/ tree: omitted on "skip"
                    # (or strip_langs for non-en), otherwise symlinked (write_safe breaks symlinks).
                    if copy_countries == "skip":
                        continue
                    if strip_langs and child.name != "sheets_manifest.json":
                        continue
                    (src_dst / child.name).symlink_to(child)
                    continue
                if child.is_dir():
                    shutil.copytree(child, src_dst / child.name)
                else:
                    shutil.copy2(child, src_dst / child.name)
            continue
        if item.is_dir():
            shutil.copytree(item, tmp / item.name)
        else:
            shutil.copy2(item, tmp / item.name)
    if strip_langs:
        for arb in LANG_ARBS:
            p = tmp / site_i18n.I18N / arb
            if p.exists():
                p.unlink()
        (tmp / site_i18n.LANGS_FILE).write_text(json.dumps({"published": [], "served": []}) + "\n", encoding="utf-8")
        (tmp / build_i18n.ALLOW).write_text("{}\n", encoding="utf-8")
        (tmp / build_i18n.ASSETSIGNORE).write_text(build_i18n.assetsignore_text(tmp), encoding="utf-8")
        (tmp / "sitemap.xml").write_text(build_i18n.sitemap_text(tmp), encoding="utf-8")
        if site_i18n.served(ROOT):
            build_i18n.build(tmp)
    return tmp


def fill_tester_links(root: pathlib.Path) -> None:
    """Both closed-test links set to valid values, pages rebuilt (as Ra'uf's fill will be)."""
    p = root / "src/testers.json"
    t = json.loads(p.read_text())
    t["group_url"] = build_features.GROUP_PREFIX + "sorting-geography-testers"
    t["optin_url"] = build_features.OPTIN_URL
    p.write_text(json.dumps(t))
    build_features.build(root)


def set_one_link(root: pathlib.Path) -> None:
    p = root / "src/testers.json"
    t = json.loads(p.read_text())
    t["group_url"] = build_features.GROUP_PREFIX + "sorting-geography-testers"
    p.write_text(json.dumps(t))
    build_features.build(root)


def edit(root: pathlib.Path, rel: str, old: str, new: str) -> None:
    p = root / rel
    text = p.read_text(encoding="utf-8")
    if old not in text:
        raise SystemExit(f"test setup: {old!r} not found in {rel}")
    write_safe(p, text.replace(old, new, 1))


def drop_sitemap_url(root: pathlib.Path, loc: str) -> None:
    p = root / "sitemap.xml"
    text = p.read_text(encoding="utf-8")
    new, count = re.subn(
        rf"[ \t]*<url>(?:(?!</url>).)*?<loc>{re.escape(loc)}</loc>(?:(?!</url>).)*?</url>\n?",
        "",
        text,
        count=1,
        flags=re.S,
    )
    if count != 1:
        raise SystemExit(f"test setup: <loc>{loc}</loc> not found in sitemap.xml")
    write_safe(p, new)


@_named_case("launch")
def launch_case(name: str, expect_red: bool, mutate=None, now_ms: int = EARLY, stores=None,
                copy_countries: str | None = None, match: str | None = None) -> None:
    cc = ("skip" if stores is not None else "symlink") if copy_countries is None else copy_countries
    root = copy_site(copy_countries=cc)
    try:
        if stores is not None:
            build_launch.build(root, stores=stores, quiet=True)
        if mutate:
            mutate(root)
        bad = build_launch.check(root, now_ms=now_ms, stores=stores)
        red = any(match in b for b in bad) if match else bool(bad)
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} launch   {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"launch: {name}")


@_named_case("platform")
def platform_case(name: str, expect_red: bool, mutate=None) -> None:
    root = copy_site()
    try:
        if mutate:
            mutate(root)
        red = bool(check_platform.check(check_platform.targets(root), root))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} platform {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"platform: {name}")


HERO = "<h1>Put the world in order</h1>"
PRIV_H1 = "<h1>Privacy</h1>"


def add_para(text: str, page: str = "privacy/index.html", anchor: str = PRIV_H1):
    return lambda r: edit(r, page, anchor, anchor + f"\n  <p>{text}</p>")


# ---- the launch guard -------------------------------------------------------
BOTH_LINKED = list(build_launch.STORES)
ONE_UNLINKED = [build_launch.STORES[0], ("apple", "App Store", None)]

launch_case("the site as committed", False)
launch_case("hand-typed date in a paragraph", True, add_para(f"Out on {DATE}."))
launch_case("hand-typed 'December 10th'", True, add_para(f"Arrives {DATE_US_TH}."))
launch_case("ISO date in JSON-LD", True, lambda r: edit(
    r, "index.html", "</head>",
    '<script type="application/ld+json">{"datePublished":"' + DATE_ISO + '"}</script>\n</head>'))
launch_case("'Out now' in an Open Graph tag", True, lambda r: edit(
    r, "index.html", '<meta property="og:type"',
    '<meta property="og:title" content="Sorting Geography: out now">\n<meta property="og:type"'))
launch_case("'coming soon' wrapped across two lines", True, add_para("The game is coming\n    soon."))
launch_case("'In development' tag put back", True, lambda r: edit(
    r, "index.html", HERO, '<span class="tag">In development</span>\n  ' + HERO))
launch_case("a generated region edited by hand", True, lambda r: edit(
    r, "index.html", '<p class="launch-date">Out now on Android and iOS.</p>',
    '<p class="launch-date">Out now on Android and iOS!</p>'),
    stores=BOTH_LINKED, match="stale or hand-edited")
launch_case("the constant moved, pages not rebuilt", True, lambda r: edit(
    r, "src/launch.js", f"RELEASE_UTC_MS = {RELEASE};",
    f"RELEASE_UTC_MS = {RELEASE + build_launch.DAY_MS};"))
launch_case("the countdown region removed from the home page", True, lambda r: edit(
    r, "index.html", "<!-- launch:hero-countdown -->", "<!-- gone -->"))
launch_case("store link missing a month before release stays green", False,
            now_ms=EARLY, stores=ONE_UNLINKED)
launch_case("store link missing 6 days before release", True,
            now_ms=RELEASE - 6 * build_launch.DAY_MS, stores=ONE_UNLINKED, match="no store link")
launch_case("store link missing at the moment itself", True,
            now_ms=RELEASE, stores=ONE_UNLINKED, match="no store link")
launch_case("both store links set 6 days before release", False,
            now_ms=RELEASE - 6 * build_launch.DAY_MS, stores=BOTH_LINKED)
launch_case("both store links set at the moment itself", False,
            now_ms=RELEASE, stores=BOTH_LINKED)
launch_case("look-alike: '10 decimals' is not the date", False, add_para("Shown to 10 decimals."))
launch_case("look-alike: a date in a comment", False, lambda r: edit(
    r, "privacy/index.html", PRIV_H1, PRIV_H1 + "\n  <!-- out now on 10 December -->"))

# ---- the platform guard -----------------------------------------------------
platform_case("the site as committed", False)
platform_case("'iPhone' in copy", True, add_para("Play it on your iPhone or Android phone."))
platform_case("'iPad' in copy", True, add_para("Looks great on an iPad and on Android tablets."))
platform_case("App Store alone", True, add_para("Download it from the App Store."))
platform_case("Google Play alone", True, add_para("Download it from Google Play."))
platform_case("Android alone", True, add_para("Made for Android."))
platform_case("iOS alone", True, add_para("Made for iOS."))
# Japanese writes platform names right against its own letters (no spaces): the names
# must still be seen there (ja /answers/ pages, 2026-12-12).
platform_case("ja: Android and iOS together", False, add_para("Webに加え、Android・iOSアプリがあります。"))
platform_case("ja: Android alone", True, add_para("Androidアプリがあります。"))
platform_case("ja: iOS alone", True, add_para("iOSアプリがあります。"))
platform_case("ja: iOS before Android", True, add_para("iOS・Androidアプリがあります。"))
platform_case("ja: 'iPhone' in copy", True, add_para("iPhoneとAndroidのアプリ。"))
platform_case("Apple first: 'iOS and Android'", True, add_para("For iOS and Android."))
platform_case("Apple first: 'Apple or Google'", True, add_para("Between you and Apple or Google."))
platform_case("App Store badge alone, alt text only", True, lambda r: edit(
    r, "index.html", HERO, '<div><img src="x.svg" alt="Download on the App Store"></div>\n  ' + HERO))
platform_case("meta description names iOS alone", True, lambda r: edit(
    r, "index.html", "</head>", '<meta name="twitter:description" content="A game for iOS.">\n</head>'))
platform_case("README says iPhone", True, lambda r: edit(
    r, "README.md", "for Android\nand iOS.", "for iPhone\nand Android."))
platform_case("robots.txt comment names Apple alone", True, lambda r: edit(
    r, "robots.txt", "User-agent: *", "# Applebot welcome\n\nApple crawlers too\n\nUser-agent: *"))
platform_case("look-alike: '-apple-system' font in a style attribute", False, add_para(
    '<span style="font-family:-apple-system">Plain text</span>'))
platform_case("look-alike: 'Android and iOS' in order", False, add_para("For Android and iOS."))


# ---- the store-pages guard (18.9) -------------------------------------------
@_named_case("store")
def store_case(name: str, expect_red: bool, mutate=None) -> None:
    root = copy_site()
    try:
        if mutate:
            mutate(root)
        red = bool(check_store_pages.check(root))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} store    {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"store: {name}")


def write(rel: str, text: str):
    return lambda r: (r / rel).write_text(text, encoding="utf-8")


store_case("the site as committed", False)
store_case("support page deleted", True, lambda r: (r / "support/index.html").unlink())
store_case("privacy page deleted", True, lambda r: (r / "privacy/index.html").unlink())
store_case("support page loses its contact address", True, lambda r: edit(
    r, "support/index.html", 'href="mailto:support@sortinggeography.com"', 'href="mailto:someone@example.com"'))
store_case("privacy.html put back at the root", True, write("privacy.html", "<html></html>"))
store_case("worker loses the /privacy.html redirect", True, lambda r: edit(
    r, "src/worker.js", "if (url.pathname === '/privacy.html') {", "if (url.pathname === '/old.html') {"))
store_case("app-ads.txt deleted", True, lambda r: (r / "app-ads.txt").unlink())
store_case("app-ads.txt with a wrong publisher id", True, write(
    "app-ads.txt", "google.com, pub-0000000000000000, DIRECT, f08c47fec0942fa0\n"))
store_case("app-ads.txt with a malformed extra line", True, lambda r: (r / "app-ads.txt").write_text(
    (r / "app-ads.txt").read_text() + "google.com pub-8713191393304948 DIRECT\n"))
store_case("robots.txt blocks everyone", True, write("robots.txt", "User-agent: *\nDisallow: /\n"))
store_case("robots.txt blocks only the AdMob crawler", True, lambda r: (r / "robots.txt").write_text(
    (r / "robots.txt").read_text().replace("User-agent: Google-adstxt\nAllow: /", "User-agent: Google-adstxt\nDisallow: /")))
store_case("robots.txt blocks app-ads.txt by path", True, lambda r: (r / "robots.txt").write_text(
    "User-agent: *\nDisallow: /app-ads.txt\n"))
store_case("sitemap drops the support page", True, lambda r: drop_sitemap_url(
    r, "https://sortinggeography.com/support/"))
store_case("look-alike: a comment line in app-ads.txt", False, lambda r: (r / "app-ads.txt").write_text(
    "# Sorting Geography\n" + (r / "app-ads.txt").read_text()))

# ---- review round 1 ----------------------------------------------------------
# F2: the worker wiring that makes the flip happen at all.
launch_case("W6: worker falls through to env.ASSETS.fetch", True, lambda r: edit(
    r, "src/worker.js", "return serveAsset(request, env, Date.now());", "return env.ASSETS.fetch(request);"))
launch_case("W7: run_worker_first = false", True, lambda r: edit(
    r, "wrangler.toml", "run_worker_first = true", "run_worker_first = false"))
launch_case("W7b: run_worker_first line deleted", True, lambda r: edit(
    r, "wrangler.toml", "run_worker_first = true", ""))
launch_case("W6b: serveAsset import dropped", True, lambda r: edit(
    r, "src/worker.js", "import { serveAsset } from './pages.js';", ""))
# 18.10: every response leaves through withSecurityHeaders.
launch_case("W8: fetch() returns route() unwrapped (no security headers)", True, lambda r: edit(
    r, "src/worker.js", "return withSecurityHeaders(await route(request, env, ctx));", "return route(request, env, ctx);"))
launch_case("W8b: route() answers before the serveAsset fall-through", True, lambda r: edit(
    r, "src/worker.js", "    return serveAsset(request, env, Date.now());\n}", "    return serveAsset(request, env, Date.now());\n    return null;\n}"))


# F1: the out sentence never names a store that has no link.
@_named_case("out")
def out_case(name, stores, must_name):
    gen = build_launch.regions(RELEASE, stores)
    names = "on Android and iOS" in gen["hero-countdown"].split('class="only-post"')[1]
    ok = names == must_name
    print(f"{'ok  ' if ok else 'FAIL'} out      {name}")
    if not ok:
        failures.append(f"out: {name}")


G = ("google", "Google Play", "https://play.google.com/x")
A = ("apple", "App Store", "https://apps.apple.com/x")
out_case("both links: 'Out now on Android and iOS'", [G, A], True)
out_case("App Store link missing: just 'Out now'", [G, ("apple", "App Store", None)], False)
out_case("Google Play link missing: just 'Out now'", [("google", "Google Play", None), A], False)
launch_case("out sentence hand-edited to name both stores", True, lambda r: edit(
    r, "index.html", '<p class="launch-date">Out now.</p>', '<p class="launch-date">Out now on Android and iOS.</p>'),
    stores=ONE_UNLINKED, match="stale or hand-edited")

# Pre-launch state: store badges must never link to 404 store URLs before launch.
PRE_SIGNUP = '<div class="only-pre a-signup-wrap">'
launch_case(
    "pre-state page whose store badge links to a store URL -> red",
    True,
    lambda r: edit(
        r, "index.html", PRE_SIGNUP,
        PRE_SIGNUP + '\n          <div class="badges">'
        '<a class="badge" href="https://play.google.com/store/apps/details?id=com.emptycupmedia.sorting_geography">'
        '<span class="badge-art badge-google"><img src="images/google-play-badge.png" alt="Get it on Google Play"></span></a>'
        '<a class="badge" href="https://apps.apple.com/app/id6841887632">'
        '<span class="badge-art badge-apple"><img src="images/app-store-badge.svg" alt="Download on the App Store"></span></a></div>',
    ),
    copy_countries="skip",
    match="store link visible in pre-launch state",
)
launch_case(
    "pre-state page with App Store link outside .only-post -> red",
    True,
    lambda r: edit(
        r, "index.html", HERO,
        HERO + '\n        <a class="badge" href="https://apps.apple.com/app/id6841887632">App Store</a>',
    ),
    copy_countries="skip",
    match="store link visible in pre-launch state",
)
launch_case(
    "pre-state page with store ID in itms-apps:// href outside .only-post -> red",
    True,
    lambda r: edit(
        r, "index.html", HERO,
        HERO + '\n        <a href="itms-apps://apps.apple.com/app/id6841887632">App</a>',
    ),
    copy_countries="skip",
    match="store link visible in pre-launch state",
)
launch_case(
    "pre-state page with store ID in <meta http-equiv=refresh> -> red",
    True,
    lambda r: edit(
        r, "index.html", "</head>",
        '<meta http-equiv="refresh" content="0;url=https://play.google.com/store/apps/details?id=com.emptycupmedia.sorting_geography">\n</head>',
    ),
    copy_countries="skip",
    match="store link visible in pre-launch state",
)
launch_case(
    "pre-state page with store ID in <script> outside .only-post -> red",
    True,
    lambda r: edit(
        r, "index.html", "</head>",
        '<script type="application/ld+json">{"installUrl":"https://apps.apple.com/app/id6841887632"}</script>\n</head>',
    ),
    copy_countries="skip",
    match="store link visible in pre-launch state",
)
launch_case(
    "pre-state page with store ID in text outside .only-post -> red",
    True,
    lambda r: edit(
        r, "index.html", HERO,
        HERO + '\n        <p>Package: com.emptycupmedia.sorting_geography</p>',
    ),
    copy_countries="skip",
    match="store link visible in pre-launch state",
)
launch_case(
    "style.css drops rule hiding .only-post before launch -> red",
    True,
    lambda r: edit(
        r, "style.css",
        'html:not([data-launch="out"]) .only-post { display: none !important; }',
        '/* removed */',
    ),
    copy_countries="skip",
    match="style.css: missing",
)
launch_case(
    "look-alike: pre-state badge linked to #notify (on-page signup) -> green",
    False,
    lambda r: edit(
        r, "index.html", PRE_SIGNUP,
        PRE_SIGNUP + '\n          <div class="badges"><a class="badge" href="#notify">Notify</a></div>',
    ),
    copy_countries="skip",
)
launch_case(
    "look-alike: store URL in HTML comment outside .only-post -> green",
    False,
    lambda r: edit(
        r, "index.html", HERO,
        HERO + '\n        <!-- <a href="https://apps.apple.com/app/id6841887632">x</a> -->',
    ),
    copy_countries="skip",
)


@_solo_case("launch: generator puts a linked store badge in .only-pre -> red")
def pre_store_generator_case():
    real = build_launch.regions

    def patched(ms, stores=build_launch.STORES, *a, **kw):
        out = real(ms, stores, *a, **kw)
        out["hero-countdown"] = out["hero-countdown"].replace(
            '<div class="only-pre">',
            '<div class="only-pre"><a class="badge" href="https://apps.apple.com/app/id6841887632">App Store</a>',
            1,
        )
        return out

    build_launch.regions = patched
    root = copy_site(copy_countries="skip")
    try:
        red = any("store link visible in pre-launch state" in b for b in build_launch.check(root, now_ms=EARLY))
    finally:
        build_launch.regions = real
        shutil.rmtree(root)
    print(f"{'ok  ' if red else 'FAIL'} launch   {'red  ' if red else 'green'} generator puts a linked store badge in .only-pre -> red")
    if not red:
        failures.append("launch: generator puts a linked store badge in .only-pre -> red")


@_solo_case("launch: real index.html badge invariants")
def real_badges_invariants_case():
    en = (ROOT / "index.html").read_text(encoding="utf-8")
    g_url = "https://play.google.com/store/apps/details?id=com.emptycupmedia.sorting_geography"
    a_url = "https://apps.apple.com/app/id6841887632"
    post = en.split('<!-- launch:hero-countdown -->')[1].split('<!-- /launch:hero-countdown -->')[0].split('class="only-post"')[1]
    ok = (
        not build_launch.pre_state_store_links(en)
        and g_url in post
        and a_url in post
        and post.index(g_url) < post.index(a_url)
        and "badge-late" not in post
        and "badge-google" in post
        and "badge-apple" in post
    )
    print(f"{'ok  ' if ok else 'FAIL'} launch   {'green' if ok else 'red  '} real index.html: no pre-state store links; out state links Google Play then App Store")
    if not ok:
        failures.append("launch: real index.html badge invariants")


pre_store_generator_case()
real_badges_invariants_case()


# F3: the pages describe main as it is.
@_named_case("feature")
def feature_case(name: str, expect_red: bool, mutate=None, flags=None) -> None:
    root = copy_site()
    try:
        if flags is not None:
            (root / "src/features.json").write_text(json.dumps(flags))
            build_features.build(root)
        if mutate:
            mutate(root)
        red = bool(build_features.check(root))
        if flags is not None:
            # Every state's text must also pass the platform and launch guards.
            red = red or bool(check_platform.check(check_platform.targets(root), root)) \
                or bool(build_launch.check(root, now_ms=EARLY))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} feature  {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"feature: {name}")


ALL_ON = {"analytics": True, "analytics_switch": True, "unlock": True, "age_screen": True, "reminders": True}
feature_case("the site as committed", False)
feature_case("all features on: built text passes every guard", False, flags=ALL_ON)
feature_case("analytics on, no switch: built text passes", False,
             flags={"analytics": True, "analytics_switch": False, "unlock": False, "age_screen": False, "reminders": False})
feature_case("features.json flipped, pages not rebuilt", True, lambda r: (r / "src/features.json").write_text(
    json.dumps({k: not v for k, v in build_features.load_flags(r).items()})))
feature_case("PostHog typed into the privacy page by hand", True, add_para("Usage numbers go to PostHog."))
feature_case("Restore purchases typed into support by hand", True, add_para(
    "Use Restore purchases in Settings.", page="support/index.html", anchor="<h1>Support</h1>"))
feature_case("the switch label typed by hand", True, add_para("Turn off Share anonymous usage numbers."))
feature_case("an analytics region deleted", True, lambda r: edit(
    r, "privacy/index.html", "<!-- feature:privacy-analytics -->", "<!-- gone -->"))


def built_text(flags) -> str:
    root = copy_site()
    try:
        (root / "src/features.json").write_text(json.dumps(flags))
        build_features.build(root)
        return (root / "privacy/index.html").read_text() + (root / "support/index.html").read_text()
    finally:
        shutil.rmtree(root)


def _wording_case(name: str, check_fn: Callable[[], bool]) -> None:
    def _run() -> None:
        cond = check_fn()
        print(f"{'ok  ' if cond else 'FAIL'} wording  {name}")
        if not cond:
            failures.append(f"wording: {name}")
    _add_case(f"wording: {name}", _run)


_wording_case(
    "F4: IP wording is 'discarded on arrival, never stored' wherever the IP is named",
    lambda: (lambda t: t.count("discarded on arrival, never stored") >= 3 and "Never your IP" not in t)(built_text(ALL_ON)),
)
_wording_case(
    "F5: no 'sends nothing anywhere' in any state",
    lambda: "sends nothing anywhere" not in built_text(ALL_ON) and "sends nothing anywhere" not in built_text(
        {"analytics": False, "analytics_switch": False, "unlock": False, "age_screen": False, "reminders": False}),
)


# F3 --game: features.json against a fake game repo's main.
def fake_game(unlock: bool, posthog: bool, switch: bool, age: str | bool = False,
              reminders: str | bool = False) -> pathlib.Path:
    """age: False, True (screen + route), "screen-only" or "route-only" (half-merged states).
    reminders: False, True (service + main ref), "service-only" or "main-only" (half-merged states)."""
    g = pathlib.Path(tempfile.mkdtemp(prefix="sg-game-"))
    (g / "app/lib/shell").mkdir(parents=True)
    (g / "packages/sort_platform").mkdir(parents=True)
    (g / "app/lib/shell/paid_unlock_seam.dart").write_text(
        f"const bool kPaidUnlockEnabled = {'true' if unlock else 'false'};\n")
    (g / "app/pubspec.yaml").write_text("dependencies:\n  flutter:\n    sdk: flutter\n"
                                        + ("  posthog_flutter: ^5.0.0\n" if posthog else ""))
    (g / "packages/sort_platform/pubspec.yaml").write_text("dependencies:\n  meta: any\n")
    (g / "app/lib/settings.dart").write_text(
        ("const label = 'Share anonymous usage numbers';\n" if switch else "const label = 'Sound';\n"))
    routed = age in (True, "route-only", "renamed-screen")
    guarded = age == "guarded"
    commented = age == "commented"
    main_refs_reminder = reminders in (True, "main-only")
    age_route_line = (
        "// router\n      case AgeScreen.routeName when !ageAnswered(widget.store):\n" if guarded else
        "// router\n      // case AgeScreen.routeName when !ageAnswered(widget.store):\n" if commented else
        "// router\n      case AgeScreen.routeName:\n" if routed else ""
    )
    (g / "app/lib/main.dart").write_text(
        ("import 'shell/reminder_service.dart';\n" if main_refs_reminder else "")
        + "void main() {"
        + ("\n  ReminderService.install(ReminderService.forApp());\n" if main_refs_reminder else "")
        + "}\n"
        + age_route_line
    )
    if age in (True, "screen-only", "guarded", "commented", "no-route"):
        (g / "app/lib/shell/age_screen.dart").write_text("class AgeScreen {}\n")
    if age in (True, "store-only", "renamed-screen", "guarded", "commented", "no-route"):
        (g / "app/lib/shell/player_age.dart").write_text("const String kAgeRecordKey = 'age.record';\n")
    if reminders in (True, "service-only"):
        (g / "app/lib/shell/reminder_service.dart").write_text("class ReminderService {}\n")
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(g), *cmd], check=True)
    return g


@_named_case("game")
def game_case(name, game_state, flags, expect_red):
    g = fake_game(*game_state)
    try:
        red = bool(build_features.compare(flags, build_features.game_features(g, "main")))
    finally:
        shutil.rmtree(g)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} game     {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"game: {name}")


OFF = {"analytics": False, "analytics_switch": False, "unlock": False, "age_screen": False, "reminders": False}
game_case("main has nothing, pages claim nothing", (False, False, False), OFF, False)
game_case("pages claim the unlock, main has it off", (False, False, False), {**OFF, "unlock": True}, True)
game_case("pages claim analytics, main has no posthog_flutter", (False, False, False),
          {**OFF, "analytics": True}, True)
game_case("pages claim the switch, main has no such row", (False, True, False),
          {"analytics": True, "analytics_switch": True, "unlock": False, "age_screen": False, "reminders": False}, True)
game_case("main turned the unlock on, pages say nothing", (True, False, False), OFF, True)
game_case("main ships PostHog, pages say no numbers are sent", (False, True, False), OFF, True)
game_case("everything on both sides", (True, True, True, True, True), ALL_ON, False)
# Story 6.17: the age screen.
game_case("main ships the age screen, the page still says it does not ask", (False, False, False, True), OFF, True)
game_case("the page describes the age screen, main does not have it", (False, False, False, False), {**OFF, "age_screen": True}, True)
game_case("the age screen on both sides", (False, False, False, True), {**OFF, "age_screen": True}, False)
game_case("the age screen with a Dart when-guard reads as routed", (False, False, False, "guarded"),
          {**OFF, "age_screen": True}, False)


@_named_case("game")
def half_age_case(name, age):
    g = fake_game(False, False, False, age)
    try:
        try:
            build_features.game_features(g, "main")
            red = False
        except SystemExit:
            red = True
    finally:
        shutil.rmtree(g)
    print(f"{'ok  ' if red else 'FAIL'} game     {'red  ' if red else 'green'} {name}")
    if not red:
        failures.append(f"game: {name}")


half_age_case("age_screen.dart on main but not routed: refuse to guess", "screen-only")
half_age_case("routed to AgeScreen but no age_screen.dart: refuse to guess", "route-only")
half_age_case("A3: screen AND route renamed, the stored age record still there: refuse, never 'off'", "store-only")
half_age_case("the stored record and the route, the screen file renamed: refuse", "renamed-screen")
half_age_case("missing AgeScreen case in main.dart reads as not routed: refuse to guess", "no-route")
half_age_case("commented-out AgeScreen case reads as not routed: refuse to guess", "commented")
feature_case("'date of birth' typed by hand outside a region", True, add_para("We ask your date of birth."))
feature_case("'does not ask your age' typed by hand", True, add_para("The app does not ask your age."))
feature_case("age screen on: built text passes every guard", False, flags={**OFF, "age_screen": True})

# Round 2 follow-up: the daily CI run is F1's whole fix.
launch_case("schedule trigger removed from ci.yml", True, lambda r: edit(
    r, ".github/workflows/ci.yml", "  schedule:\n    - cron: '17 6 * * 1,3,5'\n", ""))
launch_case("cron commented out", True, lambda r: edit(
    r, ".github/workflows/ci.yml", "    - cron: '17 6 * * 1,3,5'", "    # - cron: '17 6 * * 1,3,5'"))
launch_case("cron made weekly", True, lambda r: edit(
    r, ".github/workflows/ci.yml", "'17 6 * * 1,3,5'", "'17 6 * * 1'"))

# ---- 18.9 terms + press kit ---------------------------------------------------
feature_case("'185 questions' typed by hand outside a region", True, add_para(
    "There are 185 questions.", page="terms/index.html", anchor="<h1>Terms</h1>"))
feature_case("'195 countries' typed by hand", True, add_para(
    "All 195 countries.", page="press/index.html", anchor="<h1>Press kit</h1>"))
feature_case("data version typed by hand", True, add_para(
    "Data version v089.", page="press/index.html", anchor="<h1>Press kit</h1>"))
feature_case("facts.json moved, pages not rebuilt", True, lambda r: (r / "src/facts.json").write_text(
    re.sub(r'"axes":\s*(\d+)', lambda m: f'"axes": {int(m.group(1)) + 1}', (r / "src/facts.json").read_text(), count=1)))
feature_case("press facts region deleted", True, lambda r: edit(
    r, "press/index.html", "<!-- feature:press-facts -->", "<!-- gone -->"))
launch_case("press release line typed by hand", True, lambda r: edit(
    r, "press/index.html", "<!-- launch:press-release -->", f"{DATE} <!-- launch:press-release -->"))
store_case("press page loses its contact", True, lambda r: edit(
    r, "press/index.html", 'href="mailto:support@sortinggeography.com?subject=Press"', 'href="mailto:x@example.com"'))
store_case("terms page deleted", True, lambda r: (r / "terms/index.html").unlink())
store_case("sitemap drops the press page", True, lambda r: drop_sitemap_url(
    r, "https://sortinggeography.com/press/"))


@_named_case("todo")
def todo_case(name, mutate, expect_red, links=True):
    root = copy_site()
    try:
        if links:
            fill_tester_links(root)
        mutate(root)
        red = bool(build_features.todos(root))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} todo     {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"todo: {name}")


# Every placeholder is filled today (Empty Cup Media LLC, Nevada; Ra'uf 2026-11-19),
# so the clean tree must pass and a placeholder put back in ANY form must go red
# (review-share 18.9b B2, B3, and upper case). Comments are never served (the
# worker strips them, B5; test_launch.mjs proves it), so they are not scanned.
TODO = '<span class="todo">x</span>'
todo_case("all placeholders filled today: deploy allowed", lambda r: None, False)
todo_case("placeholder back in terms", lambda r: edit(
    r, "terms/index.html", "Empty Cup Media LLC", TODO), True)
todo_case("placeholder back in press", lambda r: edit(
    r, "press/index.html", "<td>Empty Cup Media LLC</td>", "<td>" + TODO + "</td>"), True)
todo_case("uppercase <SPAN CLASS=\"TODO\">", lambda r: edit(
    r, "terms/index.html", "Empty Cup Media LLC", '<SPAN CLASS="TODO">x</SPAN>'), True)
todo_case("single-quoted class='todo'", lambda r: edit(
    r, "terms/index.html", "Empty Cup Media LLC", "<span class='todo'>x</span>"), True)
todo_case("todo next to another class", lambda r: edit(
    r, "terms/index.html", "Empty Cup Media LLC", '<span class="todo note">x</span>'), True)
todo_case("todo as an unquoted class", lambda r: edit(
    r, "press/index.html", "<td>Empty Cup Media LLC</td>", "<td><span class=todo>x</span></td>"), True)
todo_case("todo class on a div, not a span", lambda r: edit(
    r, "terms/index.html", "<h1>Terms</h1>", '<h1>Terms</h1><div class="x todo">x</div>'), True)
todo_case("span tags stripped, 'to be confirmed' left as plain text", lambda r: edit(
    r, "terms/index.html", "Empty Cup Media LLC", "Empty Cup Media LLC or Inc., to be confirmed by Ra'uf"), True)
todo_case("'[todo' left as plain text", lambda r: edit(
    r, "press/index.html", "<td>Empty Cup Media LLC</td>", "<td>[todo: suffix]</td>"), True)
todo_case("a class merely containing 'todo' (todo-list) is not a placeholder", lambda r: edit(
    r, "terms/index.html", "<h1>Terms</h1>", '<h1>Terms</h1><div class="todo-list">x</div>'), False)


# B1: the REAL deploy path. Run the copied site's own `build_features.py --game`
# against a fake game that matches the site, so the only possible red is the
# placeholder. Deleting `+ todos()` from the --game list must turn the second
# case green and fail this suite.
EXAMPLE_COASTLINE_KM = {"CA": 202080, "ID": 54716, "JP": 29751, "NO": 25148, "CL": 6435}
EXAMPLE_COASTLINE_PER_AREA = {"CA": 22993.16, "ID": 28911.17, "JP": 81605.89, "NO": 69036.70, "CL": 8662.80}


def matching_game(package: str = build_features.PACKAGE, gate: str | None = "raise SystemExit(0)\n") -> pathlib.Path:
    flags = build_features.load_flags(ROOT)
    g = fake_game(flags["unlock"], flags["analytics"], flags["analytics_switch"], flags["age_screen"],
                  flags["reminders"])
    (g / "app/assets/data").mkdir(parents=True)
    (g / "packages/sort_platform/lib/src/l10n").mkdir(parents=True)
    facts = build_features.load_facts(ROOT)
    axes = {f"a{i}": {} for i in range(facts["axes"] - 3)}
    axes["highest_point_m"] = {"PT": float(facts["pt_highest_point_m"])}
    axes["coastline_km"] = dict(EXAMPLE_COASTLINE_KM)
    axes["coastline_per_land_area"] = dict(EXAMPLE_COASTLINE_PER_AREA)
    d = {"version": f"dataset-{facts['dataset_version']}-x", "axes": axes,
         "facets": {"continent": {f"C{i}": "x" for i in range(facts["countries"])}}}
    (g / "app/assets/data/dataset_runtime.json").write_text(json.dumps(d))
    (g / "packages/sort_platform/lib/src/l10n/shipped_locales.gen.dart").write_text(
        "const List<String> kShippedLocaleTags = <String>[\n"
        + "".join(f"  '{t}',\n" for t in facts["languages"]) + "];\n")
    if gate is not None:
        (g / "scripts").mkdir()
        (g / "scripts/accuracy_gate.py").write_text(gate)
    (g / "app/android/app").mkdir(parents=True)
    (g / "app/android/app/build.gradle.kts").write_text(
        f'android {{\n    defaultConfig {{\n        applicationId = "{package}"\n    }}\n}}\n')
    switches = site_i18n.switch_labels(ROOT)
    if switches:
        l10n_dir = g / site_i18n.GAME_APP_L10N
        l10n_dir.mkdir(parents=True, exist_ok=True)
        for lg, label in switches.items():
            (l10n_dir / site_i18n.app_arb_name(lg)).write_text(
                json.dumps({"@@locale": lg, site_i18n.SWITCH_ARB_KEY: label}, ensure_ascii=False), encoding="utf-8")
    for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "facts"]):
        subprocess.run(["git", "-C", str(g), *cmd], check=True)
    return g


@_named_case("deploy")
def deploy_case(name, mutate, expect_red, package=build_features.PACKAGE, links=True, **game):
    root, g = copy_site(), matching_game(package, **game)
    try:
        if links:
            fill_tester_links(root)
        mutate(root)
        r = subprocess.run([sys.executable, str(root / "scripts/build_features.py"),
                            "--game", str(g), "--ref", "main"], capture_output=True, text=True)
        red = r.returncode != 0
    finally:
        shutil.rmtree(root)
        shutil.rmtree(g)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} deploy   {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"deploy: {name}")
        print("     " + (r.stdout + r.stderr).strip().replace("\n", "\n     ")[:600])


def set_fact(root: pathlib.Path, **updates) -> None:
    p = root / "src/facts.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    data.update(updates)
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    build_features.build(root)


deploy_case("--game on today's site against a matching game", lambda r: None, False)
deploy_case("--game refuses facts.json with NO above JP", lambda r: set_fact(
    r, coastline_example_order=["CA", "ID", "NO", "JP", "CL"]), True)
deploy_case("--game refuses facts.json with a wrong coastline_per_land_area leader", lambda r: set_fact(
    r, coastline_example_leader="NO"), True)
deploy_case("--game with a placeholder open in terms", lambda r: edit(
    r, "terms/index.html", "Empty Cup Media LLC", TODO), True)
# 20.3b: the tester page's links are todo spans until Ra'uf has them.
# 20.3c: open tester links -> the page is not served -> --game passes; once the
# links are set the page is served and checked like any other.
deploy_case("--game with today's tester links still open (page not served)", lambda r: None, False, links=False)
deploy_case("--game with one tester link set, the other still open", lambda r: set_one_link(r), False, links=False)
deploy_case("--game with both links set and a placeholder put back in the page", lambda r: edit(
    r, "testers/index.html", "Become a tester</h1>", "Become a tester</h1><p><span class=\"todo\">x</span></p>"), True)
deploy_case("--game when the game's applicationId differs", lambda r: None, True, package="com.example.other")
deploy_case("--game when the game's accuracy check refuses", lambda r: None, True, gate="raise SystemExit('REFUSED')\n")
deploy_case("--game when the game has no accuracy check", lambda r: None, True, gate=None)


@_named_case("facts")
def facts_case(name, game_over, expect_red):
    g = pathlib.Path(tempfile.mkdtemp(prefix="sg-game-"))
    try:
        (g / "app/assets/data").mkdir(parents=True)
        (g / "packages/sort_platform/lib/src/l10n").mkdir(parents=True)
        facts = build_features.load_facts(ROOT)
        real = {"version": f"dataset-{facts['dataset_version']}-abc",
                "axes": {f"a{i}": {} for i in range(facts["axes"] - 3)},
                "facets": {"continent": {f"C{i}": "x" for i in range(facts["countries"])}}}
        real["axes"]["highest_point_m"] = {"PT": float(facts["pt_highest_point_m"])}
        real["axes"]["coastline_km"] = dict(EXAMPLE_COASTLINE_KM)
        real["axes"]["coastline_per_land_area"] = dict(EXAMPLE_COASTLINE_PER_AREA)
        langs = list(facts["languages"])
        real, langs = game_over(real, langs)
        (g / "app/assets/data/dataset_runtime.json").write_text(json.dumps(real))
        (g / "packages/sort_platform/lib/src/l10n/shipped_locales.gen.dart").write_text(
            "const List<String> kShippedLocaleTags = <String>[\n" + "".join(f"  '{t}',\n" for t in langs) + "];\n")
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
            subprocess.run(["git", "-C", str(g), *cmd], check=True)
        red = bool(build_features.compare_facts(build_features.load_facts(ROOT),
                                                build_features.game_facts(g, "main")))
    finally:
        shutil.rmtree(g)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} facts    {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"facts: {name}")


def axes_plus_one(d, l):
    d["axes"]["extra"] = {}
    return d, l


def new_version(d, l):
    d["version"] = "dataset-v090-x"
    return d, l


def german_ships(d, l):
    return d, l + ["de"]


def pt_changes(d, l):
    d["axes"]["highest_point_m"]["PT"] = 2350.0
    return d, l


def drop_coastline_country(d, l):
    del d["axes"]["coastline_km"]["CL"]
    return d, l


def drop_density_country(d, l):
    del d["axes"]["coastline_per_land_area"]["CL"]
    return d, l


facts_case("game matches facts.json", lambda d, l: (d, l), False)
facts_case("game gains an axis", axes_plus_one, True)
facts_case("game moves to v090", new_version, True)
facts_case("German ships", german_ships, True)
facts_case("Portugal's highest point changes", pt_changes, True)
facts_case("example country missing from coastline_km: refuse, never skip", drop_coastline_country, True)
facts_case("example country missing from coastline_per_land_area: refuse, never skip", drop_density_country, True)


@_solo_case("example: order and leader from facts.json render on the page")
def example_order_renders_case():
    """The home-page example list and {leader} render in the exact order from src/facts.json."""
    root = copy_site()
    try:
        def rendered_items(page: str) -> list[str]:
            m = re.search(r'<ol class="a-board-list">(.*?)</ol>', page, re.S)
            return re.findall(r"<li>([^<]+)</li>", m.group(1)) if m else []

        en = (root / "index.html").read_text(encoding="utf-8")
        ok_default = (rendered_items(en) == ["Canada", "Indonesia", "Japan", "Norway", "Chile"]
                      and "Among these five, Japan does." in en)
        # Mutate facts.json order & leader, rebuild: page must follow facts.json, not a hard-coded list.
        set_fact(root, coastline_example_order=["CL", "NO", "JP", "ID", "CA"], coastline_example_leader="NO")
        rebuilt = (root / "index.html").read_text(encoding="utf-8")
        ok_mutated = (rendered_items(rebuilt) == ["Chile", "Norway", "Japan", "Indonesia", "Canada"]
                      and "Among these five, Norway does." in rebuilt)
        ok = ok_default and ok_mutated
    finally:
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} example  {'green' if ok else 'red  '} the order and leader from facts.json render on the page")
    if not ok:
        failures.append("example: order and leader from facts.json render on the page")


example_order_renders_case()


@_named_case("facts")
def facts_json_case(name: str, updates: dict, expect_red: bool) -> None:
    root = copy_site()
    try:
        p = root / "src/facts.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data.update(updates)
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        try:
            build_features.load_facts(root)
            red = False
        except SystemExit:
            red = True
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} facts    {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"facts: {name}")


facts_json_case("load_facts accepts today's facts.json", {}, False)
facts_json_case("load_facts refuses coastline_example_order with 4 codes",
                {"coastline_example_order": ["CA", "ID", "JP", "NO"]}, True)
facts_json_case("load_facts refuses coastline_example_order with 6 codes",
                {"coastline_example_order": ["CA", "ID", "JP", "NO", "CL", "MV"]}, True)
facts_json_case("load_facts refuses coastline_example_order with duplicate codes",
                {"coastline_example_order": ["CA", "ID", "JP", "NO", "JP"]}, True)
facts_json_case("load_facts refuses coastline_example_leader not in coastline_example_order",
                {"coastline_example_leader": "MV"}, True)
feature_case("home-example region hand-edited", True, lambda r: edit(
    r, "index.html", "Among these five, Japan does.", "Among these five, Maldives does."))

# Ra'uf 2026-11-19: no streak claim either way.
feature_case("'no streak to lose' typed into the home page", True, lambda r: edit(
    r, "index.html", "<h1>Put the world in order</h1>", "<h1>Put the world in order</h1>\n  <p>No streak to lose.</p>"))
feature_case("'Daily streak' put back into privacy", True, lambda r: edit(
    r, "privacy/index.html", "your scores and your", "your scores, your Daily streak and your"))
feature_case("a streak line inside a generated region", True, lambda r: edit(
    r, "privacy/index.html", "<!-- feature:privacy-summary -->", "<!-- feature:privacy-summary --><li>Keep your streak.</li>"))

# 18.9c: '<!--' and '-->' only inside real comments, so the worker's
# HTMLRewriter strip and test_served.mjs's split agree on every page.
@_named_case("comment")
def comment_case(name: str, expect_red: bool, mutate=None) -> None:
    root = copy_site()
    try:
        if mutate:
            mutate(root)
        red = bool(check_comments.check(root))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} comment  {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"comment: {name}")


H1 = "<h1>Terms</h1>"
comment_case("today's pages", False)
comment_case("an ordinary comment added to the body", False, lambda r: edit(
    r, "terms/index.html", H1, H1 + "<!-- a note -->"))
comment_case("'<!--' inside an inline script", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + '<script>var a = "<!-- x";</script>'))
comment_case("'-->' inside an inline script", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + '<script>if (a-->0) {}</script>'))
comment_case("'<!--' inside a style", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + '<style>p::after { content: "<!--"; }</style>'))
comment_case("'-->' inside an attribute", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + '<p title="a-->b">x</p>'))
comment_case("'<!--' inside a single-quoted attribute", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + "<p data-x='<!--'>x</p>"))
comment_case("a stray '-->' in page text", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + "<p>a --> b</p>"))
comment_case("a comment never closed", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + "<!-- open"))
comment_case("a comment that opens another inside it", True, lambda r: edit(
    r, "terms/index.html", H1, H1 + "<!-- a <!-- b -->"))
comment_case("an escaped &lt;!-- in text is fine", False, lambda r: edit(
    r, "terms/index.html", H1, H1 + "<p>&lt;!-- shown as text</p>"))

# 18.9c: the wrangler CI tests is the wrangler that deploys.
@_named_case("pin")
def pin_case(name: str, expect_red: bool, mutate=None) -> None:
    root = copy_site()
    try:
        if mutate:
            mutate(root)
        red = bool(check_wrangler_pin.check(root))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} pin      {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"pin: {name}")


RB = "docs/DEPLOY-RUNBOOK.md"
pin_case("today: CI and deploy both 4.74.0", False)
pin_case("deploy step moved to another version", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "npx --yes wrangler@4.75.0 deploy\n"))
pin_case("CI moved to another version", True, lambda r: edit(
    r, ".github/workflows/ci.yml", "WRANGLER: npx --yes wrangler@4.74.0", "WRANGLER: npx --yes wrangler@4.75.0"))
pin_case("deploy step back to bare wrangler deploy", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "wrangler deploy\n"))
pin_case("deploy step back to wrangler@3", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "npx -y wrangler@3 deploy\n"))
pin_case("deploy command deleted from Step 4", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "\n"))
pin_case("an unpinned deploy line beside the pinned one", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "npx --yes wrangler@4.74.0 deploy\nwrangler deploy --env staging\n"))
pin_case("a second pinned deploy line on another version", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "npx --yes wrangler@4.74.0 deploy\nnpx --yes wrangler@4.75.0 deploy\n"))
pin_case("'npx wrangler deploy' added to Step 4 (no flag, no version)", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "npx --yes wrangler@4.74.0 deploy\nnpx wrangler deploy\n"))
pin_case("'cd . && wrangler deploy' added to Step 4", True, lambda r: edit(
    r, RB, "npx --yes wrangler@4.74.0 deploy\n", "npx --yes wrangler@4.74.0 deploy\ncd . && wrangler deploy\n"))
pin_case("README back to a bare wrangler deploy", True, lambda r: edit(
    r, "README.md", "npx --yes wrangler@4.74.0 deploy ", "wrangler deploy "))
pin_case("README on another version", True, lambda r: edit(
    r, "README.md", "npx --yes wrangler@4.74.0 deploy ", "npx --yes wrangler@4.75.0 deploy "))
pin_case("a bare deploy in prose elsewhere in the runbook", True, lambda r: edit(
    r, RB, "`npx --yes wrangler@4.74.0 deploy --dry-run`", "`wrangler deploy --dry-run`"))
pin_case("a new doc in docs/ with 'npx -y wrangler@3 deploy'", True, lambda r: (r / "docs/NOTE.md").write_text("Run `npx -y wrangler@3 deploy`.\n"))
pin_case("CI loose to a major (wrangler@4)", True, lambda r: edit(
    r, ".github/workflows/ci.yml", "WRANGLER: npx --yes wrangler@4.74.0", "WRANGLER: npx --yes wrangler@4"))

# 18.5: the welcome email reads the facts through a generated module.
feature_case("src/facts.gen.js hand-edited", True, lambda r: (r / "src/facts.gen.js").write_text(
    re.sub(r'"axes":\s*(\d+)', lambda m: f'"axes": {int(m.group(1)) + 10}', (r / "src/facts.gen.js").read_text(), count=1)))
feature_case("src/facts.gen.js deleted", True, lambda r: (r / "src/facts.gen.js").unlink())

# ---- 20.9: the game links only to sheets the site has ------------------------------
def sheet_game(files: dict[str, str]) -> pathlib.Path:
    g = pathlib.Path(tempfile.mkdtemp(prefix="sg-game-"))
    roster = {"_meta": {}, "countries": {iso: {} for iso in ("AD", "AE", "FR")}}
    files = {"pipeline/roster/countries.json": json.dumps(roster), "app/lib/main.dart": "void main() {}\n", **files}
    for rel, text in files.items():
        (g / rel).parent.mkdir(parents=True, exist_ok=True)
        (g / rel).write_text(text)
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(g), *cmd], check=True)
    return g


def sheets(root, langs, isos=("ad", "ae", "fr")):
    non_en = []
    for lang in langs:
        if lang != "en":
            canon = site_i18n.locale_from_folder(lang)
            if canon is not None and canon not in non_en:
                non_en.append(canon)
        for iso in isos:
            p = root / check_sheet_links.sheet_path(lang, iso)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('<!doctype html><html><body><h1>x</h1><a href="./all/">See all</a></body></html>')
            pa = root / check_sheet_links.full_sheet_path(lang, iso)
            pa.parent.mkdir(parents=True, exist_ok=True)
            pa.write_text('<!doctype html><html><body><h1>x</h1><a href="../">Back to the summary</a></body></html>')
    if non_en and (root / site_i18n.LANGS_FILE).is_file():
        lf = root / site_i18n.LANGS_FILE
        data = json.loads(lf.read_text(encoding="utf-8"))
        data["sheets_published"] = non_en
        data["sheets_served"] = non_en
        lf.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@_named_case("sheets")
def sheet_case(name, dart, expect_red, have=(), have_isos=("ad", "ae", "fr"), extra=None, mutate_site=None):
    files = {} if dart is None else {check_sheet_links.SHEET_URL_DART: dart}
    files.update(extra or {})
    g, root = sheet_game(files), copy_site(copy_countries="skip")
    try:
        sheets(root, have, have_isos)
        if mutate_site:
            mutate_site(root)
        red = bool(check_sheet_links.check(g, "main", root))
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} sheets   {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"sheets: {name}")


def const(body, countries="'ad', 'ae', 'fr'"):
    return (
        f"const Set<String> kCountrySheetLanguages = <String>{{{body}}};\n"
        f"const Set<String> kCountrySheetCountries = <String>{{{countries}}};\n"
    )


URL_LINE = "const kSheetBase = 'https://sortinggeography.com/countries/';\n"
sheet_case("no sheet file on main, nothing links: no link yet", None, False)
sheet_case("the set empty: no link", URL_LINE + const(""), False)
sheet_case("en linked, every listed en sheet on the site", URL_LINE + const("'en'"), False, have=["en"])
sheet_case("en linked, subset of roster in kCountrySheetCountries, only those sheets on site",
           URL_LINE + const("'en'", "'ad', 'fr'"), False, have=["en"], have_isos=("ad", "fr"))
sheet_case("en linked, no sheets on the site", URL_LINE + const("'en'"), True)
sheet_case("en linked, one listed country sheet missing", URL_LINE + const("'en'"), True, have=["en"],
           have_isos=("ad", "ae"))
sheet_case("en linked, one country's all/ page missing", URL_LINE + const("'en'"), True, have=["en"],
           mutate_site=lambda r: (r / "countries/fr/all/index.html").unlink())
sheet_case("en linked, summary page missing ./all/ link", URL_LINE + const("'en'"), True, have=["en"],
           mutate_site=lambda r: edit(r, "countries/fr/index.html", '<a href="./all/">See all</a>', ""))
sheet_case("en linked, full page missing ../ link", URL_LINE + const("'en'"), True, have=["en"],
           mutate_site=lambda r: edit(r, "countries/fr/all/index.html", '<a href="../">Back to the summary</a>', ""))
sheet_case("de linked, only en sheets on the site", URL_LINE + const("'en', 'de'"), True, have=["en"])
sheet_case("en and pt-pt linked, both on the site", URL_LINE + const("'en', 'pt-pt'"), False, have=["en", "pt-pt"])
sheet_case("de linked, de sheets built but held via /de/countries/ in .assetsignore", URL_LINE + const("'en', 'de'"), True,
           have=["en", "de"], mutate_site=lambda r: (r / ".assetsignore").write_text(
               (r / ".assetsignore").read_text(encoding="utf-8") + "/de/countries/\n", encoding="utf-8"))
sheet_case("de linked, de sheets built but held via /de/ in .assetsignore", URL_LINE + const("'en', 'de'"), True,
           have=["en", "de"], mutate_site=lambda r: (r / ".assetsignore").write_text(
               (r / ".assetsignore").read_text(encoding="utf-8") + "/de/\n", encoding="utf-8"))
sheet_case("de linked, de sheets in sheets_published but not sheets_served", URL_LINE + const("'en', 'de'"), True,
           have=["en", "de"], mutate_site=lambda r: (r / site_i18n.LANGS_FILE).write_text(
               json.dumps({**json.loads((r / site_i18n.LANGS_FILE).read_text(encoding="utf-8")), "sheets_served": []}, indent=2) + "\n",
               encoding="utf-8"))
sheet_case("a tag in upper case", URL_LINE + const("'pt-PT'"), True, have=["pt-PT"])
sheet_case("a double-quoted tag", URL_LINE + const('"en"'), True, have=["en"])
sheet_case("a tag twice", URL_LINE + const("'en', 'en'"), True, have=["en"])
sheet_case("the languages constant written another way",
           URL_LINE + "final kCountrySheetLanguages = {'en'};\nconst Set<String> kCountrySheetCountries = <String>{'ad'};\n",
           True, have=["en"])
sheet_case("the languages constant twice",
           URL_LINE + "const Set<String> kCountrySheetLanguages = <String>{};\n" + const("'en'"), True, have=["en"])
sheet_case("kCountrySheetCountries missing from dart file",
           URL_LINE + "const Set<String> kCountrySheetLanguages = <String>{'en'};\n", True, have=["en"])
sheet_case("kCountrySheetCountries has uppercase ISO", URL_LINE + const("'en'", "'AD'"), True, have=["en"])
sheet_case("kCountrySheetCountries has duplicate ISO", URL_LINE + const("'en'", "'ad', 'ad'"), True, have=["en"])
sheet_case("kCountrySheetCountries names unknown ISO not in roster", URL_LINE + const("'en'", "'ad', 'xx'"), True, have=["en"])
sheet_case("an interpolated $lang/countries link in another file", None, True,
           extra={"app/lib/play/other.dart": "String u(l, i) => 'https://sortinggeography.com/$l/countries/$i/';\n"})
sheet_case("Uri.https('sortinggeography.com', '/countries/...') in another file", None, True,
           extra={"app/lib/play/other.dart": "final u = Uri.https('sortinggeography.com', '/countries/$iso/');\n"})
sheet_case("countries before the host on the line", None, True,
           extra={"packages/x/lib/y.dart": "const p = '/countries/'; const h = 'SortingGeography.com';\n"})
sheet_case("host in a constant, '$kHost/countries/$iso/' on the next line", None, True,
           extra={"app/lib/play/other.dart": "const kHost = 'https://sortinggeography.com';\nString u(i) =>\n    '$kHost/countries/$i/';\n"})
sheet_case("host + '/countries/' concatenated across lines", None, True,
           extra={"app/lib/play/other.dart": "final u = kSiteOrigin +\n    '/countries/' + iso;\n"})
sheet_case("'countries/axes' in a comment is not a path", None, False,
           extra={"app/lib/shell/t.dart": "// draws only unlocked countries/axes\n"})
sheet_case("the privacy link alone is not a sheet link", None, False,
           extra={"app/lib/shell/seam.dart": "const u = 'https://sortinggeography.com/privacy.html';\n"})
sheet_case("a sheet link built in another file", None, True,
           extra={"app/lib/play/elsewhere.dart": "const u = 'https://sortinggeography.com/de/countries/';\n"})


@_named_case("sheets")
def sheet_git_case(name, game_for, ref, expect_red):
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-bad-"))
    root = copy_site()
    try:
        red = bool(check_sheet_links.check(game_for(tmp), ref, root))
    finally:
        shutil.rmtree(tmp)
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} sheets   {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"sheets: {name}")


def real_game(tmp):
    g = sheet_game({})
    shutil.rmtree(tmp)
    shutil.move(str(g), str(tmp))
    return tmp


def not_the_game(tmp):
    (tmp / "README").write_text("x")
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(tmp), *cmd], check=True)
    return tmp


# review S1: any git failure must fail, never read as "no sheet link yet".
sheet_git_case("the real game at a real ref", real_game, "main", False)
sheet_git_case("--game path that does not exist", lambda tmp: tmp / "nope", "main", True)
sheet_git_case("--game folder that is not a git repo", lambda tmp: tmp, "main", True)
sheet_git_case("--ref that does not exist (origin/mian)", real_game, "origin/mian", True)
sheet_git_case("a git repo that is not the game (no roster)", not_the_game, "main", True)


@_named_case("sheets")
def raises_case(name, fn):
    """Each git guard on its own: the two overlap in check(), so each needs its own red."""
    g = sheet_game({})
    try:
        try:
            fn(g)
            red = False
        except check_sheet_links.GitFailed:
            red = True
    finally:
        shutil.rmtree(g)
    print(f"{'ok  ' if red else 'FAIL'} sheets   {'red  ' if red else 'green'} {name}")
    if not red:
        failures.append(f"sheets: {name}")


raises_case("require_ref refuses a ref that does not exist", lambda g: check_sheet_links.require_ref(g, "origin/mian"))
raises_case("sheet_link_files refuses when git grep fails", lambda g: check_sheet_links.sheet_link_files(g, "origin/mian"))

# 18.8b: no same-day promise in launch copy (team-lead 2026-11-20, fallback A).
HERO_P = "<h1>Put the world in order</h1>"
for name, para in [
    ("'same day' typed into the home page", "<p>On both platforms the same day.</p>"),
    ("'on both on' typed into the home page", "<p>The same game on both on launch.</p>"),
    ("'together' typed into the home page", "<p>Android and iOS together.</p>"),
    ("a platform tied to another date", "<p>Coming to Android and iOS on 3 March 2027.</p>"),
    ("'at the same time' typed into the home page", "<p>On Android and iOS at the same time.</p>"),
    ("'simultaneously' typed into the home page", "<p>Android and iOS launch simultaneously.</p>"),
    ("'simultaneous' typed into the home page", "<p>A simultaneous launch on Android and iOS.</p>"),
]:
    launch_case(name, True, lambda r, para=para: edit(r, "index.html", HERO_P, HERO_P + "\n  " + para))
launch_case("'same day' only inside a comment", False, lambda r: edit(
    r, "index.html", HERO_P, HERO_P + "\n  <!-- never promise the same day -->"))
launch_case("'same day' inside a comment that holds a '>'", False, lambda r: edit(
    r, "index.html", HERO_P, HERO_P + "\n  <!-- launch copy -> never promise the same day -->"))
launch_case("the platforms named without a date", False, lambda r: edit(
    r, "index.html", HERO_P, HERO_P + "\n  <p>For Android and iOS.</p>"))


@_named_case("launch")
def generator_case(name, extra, region, expect_red):
    real = build_launch.regions
    def patched(ms, stores=build_launch.STORES, *a, **kw):
        out = real(ms, stores, *a, **kw)
        out[region] = out[region] + extra
        return out
    build_launch.regions = patched
    root = copy_site()
    try:
        # Pages NOT rebuilt: only the scan of the generated text itself can say 'no same-day promise'.
        red = any("no same-day promise" in b for b in build_launch.check(root, now_ms=EARLY))
    finally:
        build_launch.regions = real
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} launch   {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"launch: {name}")


generator_case("the generator itself writes 'same day'", "<p>Both on the same day.</p>", "when", True)
generator_case("the generator writes 'together' in the press line", " on Android and iOS together", "press-release", True)
generator_case("the generator adds a harmless sentence", "<p>Sort the world.</p>", "when", False)

# ---- 20.3b: the Google Play closed-test page ------------------------------------
TP = "testers/index.html"
WHY = "This test runs on Google Play, so it is for Android only."
todo_case("tester links still open today: the unserved page's placeholders do not count", lambda r: None, False, links=False)
todo_case("a placeholder on a SERVED page still counts while the tester page is unserved", lambda r: edit(
    r, "terms/index.html", "Empty Cup Media LLC", TODO), True, links=False)


@_named_case("served")
def served_case(name, mutate, expect_red, links=False):
    root = copy_site()
    try:
        if links:
            fill_tester_links(root)
        mutate(root)
        red = bool(build_features.check(root))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} served   {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"served: {name}")


AI = ".assetsignore"
served_case("links open, testers listed in .assetsignore (today)", lambda r: None, False)
served_case("links open, testers line removed from .assetsignore", lambda r: edit(r, AI, "testers\n", ""), True)
served_case("links set, page rebuilt: testers line gone", lambda r: None, False, links=True)
served_case("links set but the testers line left in .assetsignore", lambda r: (r / AI).write_text(
    (r / AI).read_text() + "testers\n"), True, links=True)
served_case("links open and the home page links to /testers/", lambda r: edit(
    r, "index.html", "<h1>Put the world in order</h1>", '<h1>Put the world in order</h1><p><a href="/testers/">Test it</a></p>'), True)
served_case("links set and the home page links to /testers/", lambda r: (fill_tester_links(r), edit(
    r, "index.html", "<h1>Put the world in order</h1>", '<h1>Put the world in order</h1><p><a href="/testers/">Test it</a></p>')), False)
platform_case("tester page names Android alone, with its reason", False)
platform_case("the reason sentence removed from the tester page", True, lambda r: edit(
    r, TP, "This test runs on", "This test is on"))
platform_case("another page copies the reason sentence and names Android alone", True, lambda r: edit(
    r, "support/index.html", "<h1>Support</h1>", "<h1>Support</h1><p>Install it from Google Play.</p><p>" + WHY + "</p>"))
platform_case("Android alone on another page is still red", True, lambda r: edit(
    r, "support/index.html", "<h1>Support</h1>", "<h1>Support</h1><p>Install it from Google Play.</p>"))
platform_case("tester page still may not say iPhone", True, lambda r: edit(
    r, TP, "<h1>Become a tester</h1>", "<h1>Become a tester</h1><p>Not on iPhone yet.</p>"))
platform_case("tester page still may not name the App Store alone", True, lambda r: edit(
    r, TP, "<h1>Become a tester</h1>", "<h1>Become a tester</h1><p>The App Store comes later.</p>"))
feature_case("'14 days in a row' typed by hand on the tester page", True, lambda r: edit(
    r, TP, "<h1>Become a tester</h1>", "<h1>Become a tester</h1><p>It lasts 14 days in a row.</p>"))
feature_case("'12 testers' typed by hand (Google's count stays off the page)", True, lambda r: edit(
    r, TP, "<h1>Become a tester</h1>", "<h1>Become a tester</h1><p>We need 12 testers.</p>"))
feature_case("testers.json days changed, page not rebuilt", True, lambda r: (r / "src/testers.json").write_text(
    (r / "src/testers.json").read_text().replace('"days": 14', '"days": 15')))
feature_case("a tester region deleted", True, lambda r: edit(
    r, TP, "<!-- feature:testers-join -->", "<!-- gone -->"))
store_case("tester page deleted", True, lambda r: (r / TP).unlink())
store_case("tester page loses noindex", True, lambda r: edit(r, TP, '<meta name="robots" content="noindex">\n', ""))
store_case("tester page loses its contact", True, lambda r: edit(
    r, TP, 'href="mailto:support@sortinggeography.com?subject=Tester"', 'href="mailto:x@example.com"'))
store_case("tester page added to the sitemap", True, lambda r: edit(
    r, "sitemap.xml", "</urlset>", "  <url><loc>https://sortinggeography.com/testers/</loc></url>\n</urlset>"))


@_named_case("testers")
def testers_json_case(name, value, expect_red):
    root = copy_site()
    try:
        p = root / "src/testers.json"
        t = json.loads(p.read_text())
        t.update(value)
        p.write_text(json.dumps(t))
        try:
            build_features.load_testers(root)
            red = False
        except SystemExit:
            red = True
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} testers  {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"testers: {name}")


testers_json_case("both links null (today)", {}, False)
testers_json_case("valid group and opt-in links", {"group_url": build_features.GROUP_PREFIX + "x",
                                                   "optin_url": build_features.OPTIN_URL}, False)
testers_json_case("group link on another site", {"group_url": "https://example.com/g/x"}, True)
testers_json_case("group link with no group name", {"group_url": build_features.GROUP_PREFIX}, True)
testers_json_case("opt-in link for another package", {"optin_url": "https://play.google.com/apps/testing/com.example"}, True)
testers_json_case("opt-in link is the store page, not the test", {"optin_url": "https://play.google.com/store/apps/details?id=" + build_features.PACKAGE}, True)
testers_json_case("days not a number", {"days": "14"}, True)
testers_json_case("days is true (bool is an int in Python)", {"days": True}, True)
testers_json_case("days zero", {"days": 0}, True)
testers_json_case("group link with a quote that leaves the href", {"group_url": build_features.GROUP_PREFIX + 'x" onmouseover="alert(1)'}, True)
testers_json_case("group link with an empty name and slash", {"group_url": build_features.GROUP_PREFIX + "/"}, True)
testers_json_case("group link with a path after the name", {"group_url": build_features.GROUP_PREFIX + "x/y"}, True)
testers_json_case("group name with dots, dashes, underscores", {"group_url": build_features.GROUP_PREFIX + "sorting-geo.testers_1"}, False)


@_named_case("link")
def built_link_case(name, url, must_not, expect_red=True):
    """The link as BUILT into the page: escaped even if a future validator slipped."""
    out = build_features._link_or_todo(url, "x")
    red = must_not in out
    ok = red == (not expect_red)
    print(f"{'ok  ' if ok else 'FAIL'} link     {'raw  ' if red else 'safe '} {name}")
    if not ok:
        failures.append(f"link: {name}")


built_link_case("a quote in a link is escaped when built", 'https://g/x" onmouseover="a', '" onmouseover="')
built_link_case("an angle bracket in a link is escaped when built", "https://g/<script>", "<script>")


# Ra'uf's pick 2026-11-20 ("Platforms first"), word for word in the When? line.
RAUF_WHEN = f"The same game for Android and iOS, on phones and tablets. It launches on {DATE}."


@_solo_case("launch: Ra'uf's platforms-first wording")
def _rauf_platforms_first_wording_case():
    when_text = build_launch.regions(RELEASE, known=True)["when"]
    ok = RAUF_WHEN in when_text and build_launch.regions(RELEASE, known=True)["hero-countdown"].find(
        f"The same game for Android and iOS. It launches on {DATE}.") != -1
    print(f"{'ok  ' if ok else 'FAIL'} launch   {'green' if ok else 'red  '} Ra'uf's platforms-first wording, word for word")
    if not ok:
        failures.append("launch: Ra'uf's platforms-first wording")


# Date not known (Ra'uf 2026-12-10: "coming any day"): no date, no time, no countdown.
@_solo_case("launch: date-not-known wording")
def _date_not_known_wording_case():
    _soon = build_launch.regions(RELEASE, known=False)
    ok = ("Coming any day now." in _soon["hero-countdown"] and "Coming any day now." in _soon["when"]
          and "data-release" not in _soon["hero-countdown"] and DATE not in _soon["hero-countdown"].split('only-post')[0]
          and "Coming any day" in _soon["hero-chip"].split('only-post')[0])
    print(f"{'ok  ' if ok else 'FAIL'} launch   {'green' if ok else 'red  '} date not known: 'Coming any day', no date or countdown")
    if not ok:
        failures.append("launch: date-not-known wording")


_rauf_platforms_first_wording_case()
_date_not_known_wording_case()


# ---- 18.4: every game language on the site ---------------------------------------
def _without_switch(root):
    """German switch label and age-gated analytics copy are not wired yet (Story 18.4), so generic non-English page tests run with both off."""
    p = root / "src/features.json"
    f = json.loads(p.read_text())
    changed = False
    for k in ("analytics_switch", "age_screen"):
        if f.get(k):
            f[k] = False
            changed = True
    if changed:
        p.write_text(json.dumps(f))


def publish(root, lang="de", change=None):
    """Publish a language with stand-in strings ("DE· " + English, placeholders and
    tags kept), as the translation pipeline's output will be, then rebuild."""
    _without_switch(root)
    en = json.loads((root / "src/i18n/site_en.arb").read_text())
    arb = {"@@locale": lang}
    for k, v in en.items():
        if not k.startswith("@"):
            arb[k] = f"{lang.upper()}· {v}"
    if change:
        change(arb)
    site_i18n.arb_path(lang, root).write_text(json.dumps(arb, ensure_ascii=False))
    langs = json.loads((root / "src/site_languages.json").read_text())
    langs["published"] = sorted(set(langs["published"]) | {lang})
    langs["served"] = sorted(set(langs.get("served", [])) | {lang})   # as if the game shipped it
    (root / "src/site_languages.json").write_text(json.dumps(langs))
    build_i18n.build(root)


def broken_links(root):
    """CI's 'no broken internal links' step, over every page, built language pages included."""
    from urllib.parse import urlparse
    bad = []
    for p in sorted(root.rglob("*.html")):
        if set(p.relative_to(root).parts) & {"docs", "src", "scripts", "node_modules", ".git", ".github", ".wrangler"}:
            continue
        for target in re.findall(r'(?:href|src)\s*=\s*"([^"]+)"', p.read_text(encoding="utf-8")):
            u = urlparse(target)
            if u.scheme or target.startswith(("#", "mailto:", "//")):
                continue
            if not (p.parent / u.path).resolve().exists():
                bad.append(f"{p.relative_to(root)} -> {target}")
    return bad


def i18n_problems(root):
    return (build_i18n.gates(root) + build_launch.check(root, now_ms=EARLY)
            + check_platform.check(check_platform.targets(root), root) + check_comments.check(root)
            + broken_links(root))


@_named_case("i18n")
def i18n_case(name, setup, expect_red, inspect=None, strip_langs=True):
    root = copy_site(strip_langs=strip_langs)
    try:
        setup(root)
        bad = i18n_problems(root)
        red = bool(bad)
        if inspect and not red:
            inspect(root)
    except AssertionError as e:
        red, bad = None, [f"inspection failed: {e}"]
    except SystemExit as e:     # a build that refuses is red too
        red, bad = True, [str(e)]
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} i18n     {'red  ' if red else 'green'} {name}" + ("" if ok else f"  <- {bad[:2]}"))
    if not ok:
        failures.append(f"i18n: {name}: {bad[:2]}")


def de_page_right(root):
    de = (root / "de/index.html").read_text()
    en = (root / "index.html").read_text()
    assert '<html lang="de">' in de
    if build_launch.date_known(root):
        assert site_i18n.cldr("de", RELEASE)["date"] in de, "the launch date in German, from CLDR"
    else:
        # publish() fills German with stand-ins ("DE· " + English).
        assert "DE· The same game for Android und iOS. Coming any day now." in de or "Coming any day now." in de, \
            "the 'coming any day' line on the German page"
        assert "data-release" not in de, "no countdown while the date is not known"
    assert "<li>Kanada</li>" in de, "country names from CLDR"
    assert 'href="../style.css"' in de and 'src="../countdown.js"' in de
    assert 'name="lang" value="de"' in de, "signups from /de/ are stored as de"
    for page in (de, en):
        for lg, href in (("en", "https://sortinggeography.com/"), ("de", "https://sortinggeography.com/de/"),
                         ("x-default", "https://sortinggeography.com/")):
            assert f'<link rel="alternate" hreflang="{lg}" href="{href}">' in page, (lg, "hreflang reciprocal")
    assert "<loc>https://sortinggeography.com/de/</loc>" in (root / "sitemap.xml").read_text()
    assert "<h1>DE· Put the world in order</h1>" in de, "the heading is the German string"
    assert "<h1>Put the world in order</h1>" not in de, "no English heading left"
    sup = (root / "de/support/index.html").read_text()
    assert '<html lang="de">' in sup and "<h1>DE· Support</h1>" in sup, "support translated"
    assert 'href="../../style.css"' in sup and 'href="../privacy/"' in sup, "privacy link stays in German"
    assert 'href="../../credits.html"' in sup and 'href="../../terms/"' in sup, "English-only pages from the site root"
    assert "DE· Yes. Every question" in sup, "the generated answers are in the page's language"
    assert re.search(r'DE· Very little[^<]*<a href="\.\./privacy/">', sup), "a link inside a translated string stays in the language"
    assert '<link rel="canonical" href="https://sortinggeography.com/de/support/">' in sup
    pr = (root / "de/privacy/index.html").read_text()
    assert '<html lang="de">' in pr and '<div lang="en">' in pr, "the English policy, marked English"
    assert "DE· This privacy policy is in English" in pr, "the one-line note in the page's language"
    assert "<h1>Privacy</h1>" in pr and 'href="../support/"' in pr, "the English text, links kept in the language"
    # hreflang across pages: build_seo's reciprocity gate (review-share L1), which runs in every case above


i18n_case("today's site as committed", lambda r: None, False, strip_langs=False)
i18n_case("English only, nothing published", lambda r: None, False)
i18n_case("German published and fully translated: built right", lambda r: publish(r), False, de_page_right)
i18n_case("the English policy links to the sources page: it still resolves on /de/privacy/", lambda r: (edit(
    r, "privacy/index.html", "<h1>Privacy</h1>", '<h1>Privacy</h1>\n  <p><a href="../credits.html">Sources</a></p>'),
    publish(r)), False, lambda r: None if 'href="../../credits.html">Sources' in (r / "de/privacy/index.html").read_text()
    else (_ for _ in ()).throw(AssertionError("the sources link was not re-rooted")))
i18n_case("a German value left in English", lambda r: publish(r, change=lambda a: a.update(heroTitle="Put the world in order")), True)
i18n_case("...unless allow_identical lists its exact English text", lambda r: ((r / "src/i18n/allow_identical.json").write_text(
    json.dumps({"de": {"heroTitle": "Put the world in order"}})), publish(r, change=lambda a: a.update(heroTitle="Put the world in order"))), False)
i18n_case("allow_identical text does not match current English", lambda r: ((r / "src/i18n/allow_identical.json").write_text(
    json.dumps({"de": {"heroTitle": "Old English title"}})), publish(r, change=lambda a: a.update(heroTitle="Put the world in order"))), True)
i18n_case("allow_identical bare list (no exact text) is refused", lambda r: ((r / "src/i18n/allow_identical.json").write_text(
    json.dumps({"de": ["heroTitle"]})), publish(r, change=lambda a: a.update(heroTitle="Put the world in order"))), True)
i18n_case("allow_identical names a key that does not exist", lambda r: ((r / "src/i18n/allow_identical.json").write_text(
    json.dumps({"de": {"noSuchKey": "x"}})), publish(r)), True)
i18n_case("an unknown tag added to a German value (review M5)", lambda r: publish(r, change=lambda a: a.update(
    heroLede=a["heroLede"] + "<script>alert(1)</script>")), True)
i18n_case("a stray > in a German value", lambda r: publish(r, change=lambda a: a.update(heroTitle="DE· Ordne > die Welt")), True)
i18n_case("a German key missing", lambda r: publish(r, change=lambda a: a.pop("card1Text")), True)
i18n_case("an unknown key in German", lambda r: publish(r, change=lambda a: a.update(extraKey="x")), True)
i18n_case("the link tag dropped from a German value", lambda r: publish(r, change=lambda a: a.update(
    honestyText="DE· keine Links hier")), True)
i18n_case("the German page hand-edited", lambda r: (publish(r), edit(r, "de/index.html", "<h1>", "<h1>x ")), True)
i18n_case("the English page loses its hreflang once German is published", lambda r: (publish(r), edit(
    r, "index.html", '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/">', "")), True)
i18n_case("the sitemap loses /de/", lambda r: (publish(r), drop_sitemap_url(
    r, "https://sortinggeography.com/de/")), True)
i18n_case("a French page on disk, French not published", lambda r: ((r / "fr").mkdir(), (r / "fr/index.html").write_text(
    '<!doctype html><html lang="fr"><body><h1>x</h1></body></html>')), True)
i18n_case("German published but its ARB missing", lambda r: (r / "src/site_languages.json").write_text(
    json.dumps({"published": ["de"]})), True)
i18n_case("a bad language tag", lambda r: (r / "src/site_languages.json").write_text(
    json.dumps({"published": ["German"]})), True)
i18n_case("a placeholder dropped from a German launch string", lambda r: publish(r, change=lambda a: a.update(
    launchDateLine="DE· es kommt bald")), True)
i18n_case("a placeholder renamed in a German string", lambda r: publish(r, change=lambda a: a.update(
    whenPre="DE· {plattformen}, {date}")), True)


@_named_case("i18n")
def i18n_unit(name, fn):
    """Each 18.4 guard on its own: in the full checks a missing ARB refuses first."""
    root = copy_site(strip_langs=True)
    try:
        try:
            red = bool(fn(root))
        except SystemExit:
            red = True
    finally:
        shutil.rmtree(root)
    print(f"{'ok  ' if red else 'FAIL'} i18n     {'red  ' if red else 'green'} {name}")
    if not red:
        failures.append(f"i18n: {name}")


def stray_fr(r):
    (r / "fr").mkdir()
    (r / "fr/index.html").write_text('<!doctype html><html lang="fr"><body><h1>x</h1></body></html>')
    return [b for b in build_i18n.gates(r) if "not published" in b]


def bad_tag(r):
    (r / "src/site_languages.json").write_text(json.dumps({"published": ["German"]}))
    site_i18n.published(r)      # must raise; returning at all means the tag got through
    return False


i18n_unit("gates() alone refuses a language page that is not published", stray_fr)
i18n_unit("published() alone refuses a bad language tag", bad_tag)


# ---- 18.4 pull-and-hold (pm-release 2026-11-20): a page is SERVED only once the game ships its language
def fake_site_game(root, de_status="in_progress", de_arb=True, en_override=None, drop_key=None, gate_record=True,
                   de_switch="DE· Share anonymous usage numbers", extra=None, de_change=None, allow_identical=None):
    g = pathlib.Path(tempfile.mkdtemp(prefix="sg-game-"))
    site = g / "pipeline/translation/site"
    site.mkdir(parents=True)
    en_text = (root / "src/i18n/site_en.arb").read_text()
    en = json.loads(en_text)
    (site / "site_en.arb").write_text(en_override if en_override is not None else en_text)
    if de_arb:
        de = {"@@locale": "de", **{k: f"DE· {v}" for k, v in en.items() if not k.startswith("@")}}
        if drop_key:
            de.pop(drop_key)
        if de_change:
            de_change(de)
        (site / "site_de.arb").write_text(json.dumps(de, ensure_ascii=False))
    if allow_identical is not None:
        (site / "allow_identical.json").write_text(json.dumps(allow_identical, ensure_ascii=False), encoding="utf-8")
    if de_switch is not None:
        l10n = g / "packages/sort_platform/l10n"
        l10n.mkdir(parents=True)
        app_de = {"@@locale": "de"}
        if isinstance(de_switch, str):
            app_de[site_i18n.SWITCH_ARB_KEY] = de_switch
        (l10n / "app_de.arb").write_text(json.dumps(app_de, ensure_ascii=False))
    extra = extra or {}
    for lg, cfg in extra.items():
        if cfg.get("arb", True):
            loc_arb = {"@@locale": lg, **{k: f"{lg}· {v}" for k, v in en.items() if not k.startswith("@")}}
            (site / site_i18n.arb_name(lg)).write_text(json.dumps(loc_arb, ensure_ascii=False))
        sw = cfg.get("switch", f"{lg}· Share anonymous usage numbers")
        if sw is not None:
            app_dir = g / ("pipeline/translation/staging" if cfg.get("app_dir") == "staging" else "packages/sort_platform/l10n")
            app_dir.mkdir(parents=True, exist_ok=True)
            app_arb = {"@@locale": lg}
            if isinstance(sw, str):
                app_arb[site_i18n.SWITCH_ARB_KEY] = sw
            (app_dir / site_i18n.app_arb_name(lg)).write_text(json.dumps(app_arb, ensure_ascii=False))
    if gate_record is not None:
        import hashlib
        rec = {}
        if gate_record:
            if (site / site_i18n.arb_name("de")).exists():
                rec["de"] = {"sha256": hashlib.sha256((site / site_i18n.arb_name("de")).read_bytes()).hexdigest()}
            if gate_record == "stale" and "de" in rec:
                rec["de"]["sha256"] = "0" * 64
        for lg, cfg in extra.items():
            g_flag = cfg.get("gate", True)
            p = site / site_i18n.arb_name(lg)
            if g_flag and p.exists():
                rec[lg] = {"sha256": "0" * 64 if g_flag == "stale" else hashlib.sha256(p.read_bytes()).hexdigest()}
        (site / "gates.json").write_text(json.dumps(rec))
    locales = {"de": {"status": de_status}, "fr": {"status": "in_progress"}}
    for lg, cfg in extra.items():
        locales[lg] = {"status": cfg.get("status", "in_progress")}
    (g / "pipeline/translation/locales.json").write_text(json.dumps(locales))
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(g), *cmd], check=True)
    return g


def regame(g, **change):
    """A new commit on the fake game's main (e.g. de flipped back to in_progress)."""
    lp = g / "pipeline/translation/locales.json"
    data = json.loads(lp.read_text())
    data.update(change)
    lp.write_text(json.dumps(data))
    subprocess.run(["git", "-C", str(g), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "flip"], check=True)


@_named_case("hold")
def hold_case(name, game_kw, steps, expect_red, inspect=None):
    root = copy_site(strip_langs=True)
    g = fake_site_game(root, **game_kw)
    try:
        bad = []
        try:
            for step in steps:
                step(g, root)
            bad = (build_i18n.check_game(g, "main", root)
                   + build_launch.check(root, now_ms=EARLY)
                   + build_seo.check(root)
                   + build_features.check(root)
                   + check_platform.check(check_platform.targets(root), root)
                   + check_comments.check(root)
                   + broken_links(root))
            if inspect and not bad:
                inspect(g, root)
        except SystemExit as e:
            bad = [str(e)]
        except build_i18n.GameError as e:
            bad = [str(e)]
        red = bool(bad)
    except AssertionError as e:
        red, bad = None, [f"inspection failed: {e}"]
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} hold     {'red  ' if red else 'green'} {name}" + ("" if ok else f"  <- {bad[:2]}"))
    if not ok:
        failures.append(f"hold: {name}")


PULL = lambda g, r: (_without_switch(r), build_i18n.pull(g, "main", r))


def held_de(g, r):
    lines = (r / ".assetsignore").read_text().split()
    assert "/de/" in lines, "/de/ must be root-anchored in .assetsignore"
    assert "de" not in lines, "unanchored 'de' in .assetsignore would also drop countries/de/"
    assert (r / "de/index.html").exists(), "built"
    assert "hreflang=\"de\"" not in (r / "index.html").read_text(), "no hreflang to a held page"
    assert 'rel="alternate" hreflang=' not in (r / "de/index.html").read_text(), "no hreflang on a held page"
    assert 'rel="alternate" hreflang=' not in (r / "de/support/index.html").read_text(), "no hreflang on a held support page"
    assert "/de/</loc>" not in (r / "sitemap.xml").read_text(), "a held page is not in the sitemap"


def served_de(g, r):
    lines = (r / ".assetsignore").read_text().split()
    assert "/de/" not in lines and "de" not in lines, "/de/ served"
    assert "hreflang=\"de\"" in (r / "index.html").read_text()
    assert "hreflang=\"de\"" in (r / "de/index.html").read_text()
    assert "/de/</loc>" in (r / "sitemap.xml").read_text()


hold_case("German translated, not shipped: built and HELD", {}, [PULL], False, held_de)
hold_case("German shipped: built and SERVED", {"de_status": "shipped"}, [PULL], False, served_de)
hold_case("MUTATION: German flipped back to in_progress after a served pull: --game red",
          {"de_status": "shipped"}, [PULL, lambda g, r: regame(g, de={"status": "in_progress"})], True)
hold_case("...and the next pull drops /de/ out of the served set",
          {"de_status": "shipped"}, [PULL, lambda g, r: regame(g, de={"status": "in_progress"}), PULL], False, held_de)
hold_case("served set hand-edited to include a held German", {}, [PULL, lambda g, r: (
    (r / "src/site_languages.json").write_text(json.dumps({"published": ["de"], "served": ["de"]})),
    build_i18n.build(r))], True)
hold_case("de removed from .assetsignore by hand while held", {}, [PULL, lambda g, r: edit(r, ".assetsignore", "\n/de/\n", "\n")], True)
hold_case("unanchored 'de' in .assetsignore while held (would also drop countries/de/): red",
          {}, [PULL, lambda g, r: edit(r, ".assetsignore", "\n/de/\n", "\nde\n")], True)
hold_case("the game's site_en.arb differs from the website's", {"en_override": "{}"}, [], True)
def game_en_edit(g, r):
    f = g / "pipeline/translation/site/site_en.arb"
    f.write_text(f.read_text() + "\n")
    subprocess.run(["git", "-C", str(g), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "en"], check=True)


hold_case("only the game's English changes after a clean pull", {}, [PULL, game_en_edit], True)
hold_case("the website's site_de.arb drifts from the game's", {}, [PULL, lambda g, r: site_i18n.arb_path("de", r).write_text(
    site_i18n.arb_path("de", r).read_text().replace("DE·", "XX·"))], True)
hold_case("a pull is needed (game has German, website never pulled)", {}, [], True)
hold_case("the game ships German with no site strings", {"de_status": "shipped", "de_arb": False}, [], True)
# 18.4a review M2: the website reads only a site file the game's CI gate passed.
hold_case("gates.json missing altogether: --game red", {"gate_record": None}, [], True)
hold_case("German translated (complete) with no gate record in gates.json: --game red", {"gate_record": False}, [], True)
hold_case("German's gate record is for another version of the file: --game red", {"gate_record": "stale"}, [], True)
def not_built(g, r):
    assert not (r / "de/index.html").exists(), "an ungated site file was built into a page"


hold_case("...and --pull will not build it", {"gate_record": "stale"}, [PULL, not_built], True)
hold_case("an incomplete German site ARB is not built", {"drop_key": "heroTitle", "gate_record": False}, [PULL], False,
          lambda g, r: (lambda: None)() if not (r / "de/index.html").exists() else (_ for _ in ()).throw(AssertionError("built")))
hold_case("an incomplete German site ARB still fails if the game ships German",
          {"drop_key": "heroTitle", "gate_record": False, "de_status": "shipped"}, [], True)
hold_case("German app_de.arb missing settingsShareUsage: --pull fails loudly",
          {"de_switch": False}, [PULL], True)
hold_case("German app_de.arb missing altogether: --pull fails loudly",
          {"de_switch": None}, [PULL], True)
hold_case("switch_labels drifts from game app_de.arb: --game red", {}, [PULL, lambda g, r: (
    (r / "src/site_languages.json").write_text(json.dumps({
        "published": ["de"], "served": [], "switch_labels": {"de": "Wrong label"},
    })))], True)


def held_pt(g, r):
    lines = (r / ".assetsignore").read_text().split()
    assert "/pt-pt/" in lines, "/pt-pt/ must be root-anchored in .assetsignore"
    assert "pt-pt" not in lines, "unanchored 'pt-pt' in .assetsignore"
    assert (r / "pt-pt/index.html").exists(), "pt-pt/index.html must be built"
    assert 'hreflang="pt-PT"' not in (r / "index.html").read_text(), "no hreflang to a held staged page"
    assert 'rel="alternate" hreflang=' not in (r / "pt-pt/index.html").read_text(), "no hreflang on a held staged page"
    assert 'rel="alternate" hreflang=' not in (r / "pt-pt/support/index.html").read_text(), "no hreflang on a held staged support page"
    assert "/pt-pt/</loc>" not in (r / "sitemap.xml").read_text(), "a held staged page is not in the sitemap"
    assert site_i18n.switch_label("pt-PT", r) == "Partilhar dados de utilização anónimos"


hold_case(
    "staged-only locale (app ARB in staging/, not l10n/): page built and HELD",
    {"de_arb": False, "de_switch": None,
     "extra": {"pt-PT": {"app_dir": "staging", "status": "in_progress",
                         "switch": "Partilhar dados de utilização anónimos"}}},
    [PULL], False, held_pt,
)
hold_case(
    "shipped locale SERVED while staged-only locale stays built and HELD",
    {"de_status": "shipped",
     "extra": {"pt-PT": {"app_dir": "staging", "status": "in_progress",
                         "switch": "Partilhar dados de utilização anónimos"}}},
    [PULL], False, lambda g, r: (served_de(g, r), held_pt(g, r)),
)


@_solo_case("hold: app ARB missing in both l10n/ and staging/")
def staged_app_arb_missing_in_both():
    root = copy_site(strip_langs=True)
    g = fake_site_game(root, de_arb=False, de_switch=None,
                       extra={"pt-PT": {"status": "in_progress", "switch": None}})
    try:
        _without_switch(root)
        try:
            build_i18n.pull(g, "main", root)
            ok, msg = False, "pull succeeded despite app_pt_PT.arb missing in both l10n/ and staging/"
        except build_i18n.GameError as e:
            msg = str(e)
            ok = ("packages/sort_platform/l10n/app_pt_PT.arb" in msg
                  and "pipeline/translation/staging/app_pt_PT.arb" in msg
                  and site_i18n.SWITCH_ARB_KEY in msg
                  and not (root / "pt-pt/index.html").exists())
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} hold     {'red  ' if ok else 'green'} app ARB missing in both l10n/ and staging/: --pull raises clear error"
          + ("" if ok else f"  <- {msg}"))
    if not ok:
        failures.append("hold: app ARB missing in both l10n/ and staging/")


staged_app_arb_missing_in_both()


def not_built_pt(g, r):
    assert not (r / "pt-pt/index.html").exists(), "an ungated staged site ARB was built into a page"


hold_case(
    "staged-only locale whose site ARB is not in gates.json: not built",
    {"de_arb": False, "de_switch": None,
     "extra": {"pt-PT": {"app_dir": "staging", "status": "in_progress", "gate": False}}},
    [PULL, not_built_pt], True,
)
hold_case(
    "game allow_identical.json exact-text exemption pulled for de: --game green",
    {"de_change": lambda d: d.update(navSupport="Support"),
     "allow_identical": {"values": [], "keys": [
         {"key": "navSupport", "en": "Support", "text": "Support", "locales": ["de"]}]}},
    [PULL], False,
    lambda g, r: None if json.loads((r / build_i18n.ALLOW).read_text()).get("de") == {"navSupport": "Support"}
    else (_ for _ in ()).throw(AssertionError("allow_identical not pulled")),
)
hold_case(
    "game allow_identical.json entry with text != en does not exempt English: --game red",
    {"de_change": lambda d: d.update(navSupport="Support"),
     "allow_identical": {"values": [], "keys": [
         {"key": "navSupport", "en": "Support", "text": "Hilfe", "locales": ["de"]}]}},
    [PULL], True,
)
hold_case(
    "game allow_identical.json entry with numbers_differ does not exempt English: --game red",
    {"de_change": lambda d: d.update(navSupport="Support"),
     "allow_identical": {"values": [], "keys": [
         {"key": "navSupport", "en": "Support", "text": "Support", "numbers_differ": True, "locales": ["de"]}]}},
    [PULL], True,
)
hold_case(
    "game allow_identical.json entry for another locale (fr) does not exempt de: --game red",
    {"de_change": lambda d: d.update(navSupport="Support"),
     "allow_identical": {"values": [], "keys": [
         {"key": "navSupport", "en": "Support", "text": "Support", "locales": ["fr"]}]}},
    [PULL], True,
)
hold_case(
    "website allow_identical.json drifts from game allow_identical.json: --game red",
    {"allow_identical": {"values": [], "keys": [
        {"key": "navSupport", "en": "Support", "text": "Support", "locales": ["de"]}]}},
    [PULL, lambda g, r: (r / build_i18n.ALLOW).write_text(json.dumps({"de": {"navSupport": "Support", "navFaq": "FAQ"}}))],
    True,
)


@_solo_case("hold: .assetsignore held languages are root-anchored")
def assetsignore_countries_anchor_case():
    """Held language entries in .assetsignore must be root-anchored (/de/, /fr/, ...)
    so Cloudflare .gitignore-style matching does not also drop countries/<same name>/."""
    ai_lines = [ln.strip() for ln in (ROOT / ".assetsignore").read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    country_dirs = {p.name for p in (ROOT / "countries").iterdir() if p.is_dir()}
    colliding = [ln for ln in ai_lines if not ln.startswith("/") and ln.rstrip("/") in country_dirs]
    held_entries = build_i18n.held(ROOT)
    all_anchored = all(h.startswith("/") and h.endswith("/") for h in held_entries)
    ok = not colliding and all_anchored
    print(f"{'ok  ' if ok else 'FAIL'} hold     {'green' if ok else 'red  '} .assetsignore held languages are root-anchored and cannot drop countries/<iso>/")
    if not ok:
        failures.append(f"hold: .assetsignore unanchored collision={colliding} held={held_entries}")


@_solo_case("i18n: ru {date} doubled period")
def ru_date_no_double_period_case():
    """Russian CLDR long date ends with 'г.'; substituting {date} before '.' must not produce 'г..'."""
    filled = site_i18n.fill("Выходит {date}.", date="10 декабря 2026 г.")
    gen = build_launch.regions(RELEASE, lang="ru", root=ROOT, known=True)
    ru_html = (ROOT / "ru/index.html").read_text(encoding="utf-8")
    ok = (
        filled == "Выходит 10 декабря 2026 г."
        and "г.." not in gen["hero-countdown"]
        and "г.." not in gen["when"]
        and "г.." not in gen["sheet-play"]
        and f"{_LIS.year} г." in gen["hero-countdown"]
        and "г.." not in ru_html
    )
    print(f"{'ok  ' if ok else 'FAIL'} i18n     {'green' if ok else 'red  '} ru {{date}} substitution avoids doubled period ('г..')")
    if not ok:
        failures.append("i18n: ru {date} doubled period")


@_solo_case("i18n: ja post-launch ASCII period")
def ja_out_now_no_ascii_period_case():
    """Japanese post-launch headline must not append an ASCII '.' after CJK text."""
    gen_one = build_launch.regions(RELEASE, [G, ("apple", "App Store", None)], lang="ja", root=ROOT)
    gen_both = build_launch.regions(RELEASE, [G, A], lang="ja", root=ROOT)
    ja_html = (ROOT / "ja/index.html").read_text(encoding="utf-8")
    ok = (
        "配信中." not in gen_one["hero-countdown"]
        and "配信中." not in gen_one["sheet-play"]
        and "配信中." not in gen_both["hero-countdown"]
        and "配信中." not in gen_both["sheet-play"]
        and "配信中." not in ja_html
    )
    print(f"{'ok  ' if ok else 'FAIL'} i18n     {'green' if ok else 'red  '} ja post-launch line has no ASCII '.' after CJK text")
    if not ok:
        failures.append("i18n: ja post-launch ASCII period")


assetsignore_countries_anchor_case()
ru_date_no_double_period_case()
ja_out_now_no_ascii_period_case()


@_solo_case("features_switch_staged_cases")
def features_switch_staged_cases():
    # 1. Staged-only locale: compare_switch_labels reads staging/ and stays green.
    root = copy_site(strip_langs=True)
    g = fake_site_game(root, de_arb=False, de_switch=None,
                       extra={"pt-PT": {"app_dir": "staging", "status": "in_progress",
                                        "switch": "Partilhar dados de utilização anónimos"}})
    try:
        PULL(g, root)
        bad = build_features.compare_switch_labels(g, "main", root)
        ok = not bad
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} features {'green' if ok else 'red  '} compare_switch_labels: staged-only locale in staging/ passes"
          + ("" if ok else f"  <- {bad[:2]}"))
    if not ok:
        failures.append("features: compare_switch_labels staged-only locale")

    # 2. Shipped (l10n/) + staged-only (staging/): both pass together.
    root = copy_site(strip_langs=True)
    g = fake_site_game(root, de_status="shipped",
                       extra={"pt-PT": {"app_dir": "staging", "status": "in_progress",
                                        "switch": "Partilhar dados de utilização anónimos"}})
    try:
        PULL(g, root)
        bad = build_features.compare_switch_labels(g, "main", root)
        ok = not bad
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} features {'green' if ok else 'red  '} compare_switch_labels: shipped in l10n/ + staged in staging/ pass"
          + ("" if ok else f"  <- {bad[:2]}"))
    if not ok:
        failures.append("features: compare_switch_labels l10n + staging")

    # 3. Staged-only locale whose switch_labels drifts: red and names staging/ path.
    root = copy_site(strip_langs=True)
    g = fake_site_game(root, de_arb=False, de_switch=None,
                       extra={"pt-PT": {"app_dir": "staging", "status": "in_progress",
                                        "switch": "Partilhar dados de utilização anónimos"}})
    try:
        PULL(g, root)
        (root / "src/site_languages.json").write_text(json.dumps({
            "published": ["pt-PT"], "served": [], "switch_labels": {"pt-PT": "Wrong label"},
        }), encoding="utf-8")
        bad = build_features.compare_switch_labels(g, "main", root)
        msg = " | ".join(bad)
        ok = (bool(bad)
              and "pipeline/translation/staging/app_pt_PT.arb" in msg
              and "Wrong label" in msg)
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} features {'red  ' if ok else 'green'} compare_switch_labels: staged-only drift goes red naming staging/"
          + ("" if ok else f"  <- {msg}"))
    if not ok:
        failures.append("features: compare_switch_labels staged drift")

    # 4. App ARB missing in both l10n/ and staging/: red and names both directories.
    root = copy_site(strip_langs=True)
    g = fake_site_game(root, de_arb=False, de_switch=None,
                       extra={"pt-PT": {"status": "in_progress", "switch": None}})
    try:
        (root / "src/site_languages.json").write_text(json.dumps({
            "published": ["pt-PT"], "served": [], "switch_labels": {"pt-PT": "Any label"},
        }), encoding="utf-8")
        bad = build_features.compare_switch_labels(g, "main", root)
        msg = " | ".join(bad)
        ok = (bool(bad)
              and "packages/sort_platform/l10n/app_pt_PT.arb" in msg
              and "pipeline/translation/staging/app_pt_PT.arb" in msg)
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} features {'red  ' if ok else 'green'} compare_switch_labels: app ARB missing in both goes red naming both"
          + ("" if ok else f"  <- {msg}"))
    if not ok:
        failures.append("features: compare_switch_labels missing in both")


features_switch_staged_cases()


@_named_case("hold")
def bad_game_case(name, game_for, ref):
    root = copy_site(strip_langs=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-bad-"))
    try:
        red = bool(build_i18n.check_game(game_for(tmp, root), ref, root))
    finally:
        shutil.rmtree(tmp)
        shutil.rmtree(root)
    print(f"{'ok  ' if red else 'FAIL'} hold     {'red  ' if red else 'green'} {name}")
    if not red:
        failures.append(f"hold: {name}")


bad_game_case("--game at a path that does not exist", lambda tmp, r: tmp / "nope", "main")
bad_game_case("--game at a folder that is not git", lambda tmp, r: tmp, "main")
bad_game_case("--game at a ref that does not exist", lambda tmp, r: fake_site_game(r), "origin/mian")


@_solo_case("hold: naming rule")
def name_rule():
    """team-lead + pm-release: site_pt_PT.arb, the game's config.site_arb_path rule."""
    want = {"de": "site_de.arb", "pt-PT": "site_pt_PT.arb", "es-419": "site_es_419.arb", "ja": "site_ja.arb"}
    ok = all(site_i18n.arb_name(k) == v for k, v in want.items()) and site_i18n.folder("pt-PT") == "pt-pt/"
    print(f"{'ok  ' if ok else 'FAIL'} hold     {'green' if ok else 'red  '} site ARB names (site_pt_PT.arb) and folders (/pt-pt/)")
    if not ok:
        failures.append("hold: naming rule")


name_rule()


# ---- 18.3: canonical, Open Graph and structured data on every page -----------------
@_named_case("seo")
def seo_case(name, mutate, expect_red, setup=None, strip_langs=False):
    root = copy_site(strip_langs=strip_langs)
    try:
        if setup:
            setup(root)
        mutate(root)
        red = bool(build_seo.check(root))
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} seo      {'red  ' if red else 'green'} {name}")
    if not ok:
        failures.append(f"seo: {name}")


seo_case("today's pages", lambda r: None, False)
seo_case("a page's seo region removed", lambda r: edit(r, "terms/index.html", "<!-- seo:head -->", "<!-- gone -->"), True)
seo_case("og:title hand-edited", lambda r: edit(r, "press/index.html",
    '<meta property="og:title" content="Press kit — Sorting Geography">', '<meta property="og:title" content="Other">'), True)
seo_case("the title changed, region not rebuilt", lambda r: edit(r, "support/index.html",
    "<title>Support — Sorting Geography</title>", "<title>Help — Sorting Geography</title>"), True)
seo_case("a second canonical outside the region", lambda r: edit(r, "privacy/index.html",
    "</head>", '<link rel="canonical" href="https://example.com/">\n</head>'), True)
seo_case("a page with no meta description", lambda r: (edit(r, "terms/index.html",
    '<meta name="description" content="', '<meta name="x" content="'), build_seo.build(r)), True)
seo_case("JSON-LD that does not parse", lambda r: edit(r, "index.html", '"@context": "https://schema.org"', '"@context": https://schema.org'), True)
seo_case("hand-added JSON-LD in the body that does not parse", lambda r: edit(r, "press/index.html",
    "</main>", '<script type="application/ld+json">{"@type": </script>\n</main>'), True)
seo_case("hand-added JSON-LD without @context", lambda r: edit(r, "press/index.html",
    "</main>", '<script type="application/ld+json">{"@type": "Thing"}</script>\n</main>'), True)
seo_case("hand-added valid JSON-LD", lambda r: edit(r, "press/index.html",
    "</main>", '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Thing"}</script>\n</main>'), False)
seo_case("a page added with no seo region", lambda r: ((r / "new").mkdir(), (r / "new/index.html").write_text(
    '<!doctype html><html lang="en"><head><title>x</title><meta name="description" content="y"></head><body></body></html>')), True)
seo_case("hreflang without x-default", lambda r: (publish(r), edit(r, "de/index.html",
    '<link rel="alternate" hreflang="x-default" href="https://sortinggeography.com/">', "")), True, strip_langs=True)
seo_case("German published: every page's tags current", lambda r: publish(r), False, strip_langs=True)


@_solo_case("seo: German home")
def ld_on_german_home():
    root = copy_site(strip_langs=True)
    try:
        publish(root)
        t = (root / "de/index.html").read_text()
        ok = '"inLanguage": "de"' in t and '<link rel="canonical" href="https://sortinggeography.com/de/">' in t
    finally:
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} seo      {'green' if ok else 'red  '} the German home page: its own canonical and inLanguage de")
    if not ok:
        failures.append("seo: German home")


ld_on_german_home()


# ---- review-share L1 / L2 (website 18.4 at faf73ab) -------------------------------------
@_named_case("L")
def l_case(name, setup, expect_red, inspect=None):
    root = copy_site(strip_langs=True)
    try:
        bad = []
        try:
            setup(root)
            bad = build_seo.check(root) + build_i18n.gates(root)
            if inspect and not bad:
                inspect(root)
        except SystemExit as e:
            bad = [str(e)]
        red = bool(bad)
    except AssertionError as e:
        red, bad = None, [f"inspection failed: {e}"]
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    print(f"{'ok  ' if ok else 'FAIL'} L        {'red  ' if red else 'green'} {name}" + ("" if ok else f"  <- {bad[:2]}"))
    if not ok:
        failures.append(f"L: {name}")


def privacy_copy_right(r):
    pr = (r / "de/privacy/index.html").read_text()
    assert '<link rel="canonical" href="https://sortinggeography.com/privacy/">' in pr, "canonical to the English policy"
    assert "hreflang" not in pr, "the English policy copy is nobody's alternate"
    assert "hreflang" not in (r / "privacy/index.html").read_text()


SITEMAP_DE = [
    "https://sortinggeography.com/", "https://sortinggeography.com/support/", "https://sortinggeography.com/privacy/",
    "https://sortinggeography.com/terms/", "https://sortinggeography.com/press/", "https://sortinggeography.com/credits.html",
    "https://sortinggeography.com/answers/daily-geography-game-like-worldle/",
    "https://sortinggeography.com/answers/game-put-countries-in-order/",
    "https://sortinggeography.com/answers/offline-geography-quiz-app/",
    "https://sortinggeography.com/de/", "https://sortinggeography.com/de/support/",
    "https://sortinggeography.com/de/answers/daily-geography-game-like-worldle/",
    "https://sortinggeography.com/de/answers/game-put-countries-in-order/",
    "https://sortinggeography.com/de/answers/offline-geography-quiz-app/",
]


def sitemap_exact(r):
    got = re.findall(r"<loc>([^<]+)</loc>", (r / "sitemap.xml").read_text())
    assert sorted(got) == sorted(SITEMAP_DE), got


l_case("L1: German served: /de/privacy/ canonicals to /privacy/, no hreflang either side", lambda r: publish(r), False, privacy_copy_right)
l_case("L1: an hreflang set changed on one page only (not reciprocal)", lambda r: (publish(r), edit(r, "de/support/index.html",
    '<link rel="alternate" hreflang="x-default" href="https://sortinggeography.com/support/">\n', "")), True)
l_case("L1: a one-sided hreflang added to /privacy/", lambda r: (publish(r), edit(r, "privacy/index.html", "</head>",
    '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/privacy/">\n</head>')), True)
l_case("L1: /privacy/ given a complete-looking set, but /de/privacy/ does not link back (only reciprocity can see it)",
       lambda r: (publish(r), edit(r, "privacy/index.html", "</head>",
    '<link rel="alternate" hreflang="en" href="https://sortinggeography.com/privacy/">\n'
    '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/privacy/">\n'
    '<link rel="alternate" hreflang="x-default" href="https://sortinggeography.com/privacy/">\n</head>')), True)
l_case("L1: hreflang to a page that does not exist here", lambda r: (publish(r), edit(r, "index.html",
    '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/">',
    '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/nope/">')), True)
l_case("L2: the sitemap lists exactly the served pages, /de/support/ included", lambda r: publish(r), False, sitemap_exact)
l_case("L2: /de/support/ dropped from the sitemap", lambda r: (publish(r), drop_sitemap_url(
    r, "https://sortinggeography.com/de/support/")), True)


# Story 6.17: what the privacy page says in each state (the drafted sentences, word for word).
@_named_case("age")
def age_text_case(name, flags, must, must_not):
    root = copy_site()
    try:
        (root / "src/features.json").write_text(json.dumps(flags))
        build_features.build(root)
        page = " ".join((root / "privacy/index.html").read_text().split())
        missing = [m for m in must if m not in page]
        present = [m for m in must_not if m in page]
    finally:
        shutil.rmtree(root)
    ok = not missing and not present
    print(f"{'ok  ' if ok else 'FAIL'} age      {'green' if ok else 'red  '} {name}" + ("" if ok else f"  <- missing {missing} present {present}"))
    if not ok:
        failures.append(f"age: {name}")


AGE_ON = {**OFF, "age_screen": True}
age_text_case("age screen on: the short-version bullet and the new Ads paragraph", AGE_ON,
    ["<li>When you first open this version of the game, it asks for your date of birth. It keeps only whether you "
     "are under 16, on your phone or tablet, and never sends it anywhere.</li>",
     "When you first open this version of the game, it asks for your date of birth. It uses the date only",
     "The answer is never sent to us, to Google or to anyone else."],
    ["The app does not ask your age.", "date of birth, once", "date of birth once", "The first time you open the game"])
age_text_case("age screen off: today's page, word for word", OFF,
    ["The app does not ask your age. Instead, every ad request tells Google"], ["date of birth"])
age_text_case("age screen + analytics on: under 16 sends nothing", {**ALL_ON, "analytics_switch": False, "unlock": False},
    ["If you are under 16, or the app does not know your age, it sends no usage statistics at all.",
     "If you are 16 or over, the app sends anonymous usage numbers",
     "The app does not ask whether it may send them."],
    ["There is no question about this when you start the app."])
age_text_case("analytics on, age screen off: the old sentence stays", {**ALL_ON, "analytics_switch": False, "unlock": False, "age_screen": False},
    ["There is no question about this when you start the app."], ["The app does not ask whether it may send them."])


# Story 6.12 without 20.10: Settings switch exists, no PostHog sink (analytics=false, analytics_switch=true).
SWITCH_ONLY = {**OFF, "analytics_switch": True}
SWITCH_SENTENCE = (
    "Settings has a switch, <strong>Share anonymous usage numbers</strong>. "
    "This version of the game does not send any usage numbers yet, whatever the switch is set to."
)

feature_case("switch without sink (analytics=false, analytics_switch=true): built text passes every guard", False,
             flags=SWITCH_ONLY)
game_case("main has the switch without PostHog, pages describe neither", (False, False, True), OFF, True)
game_case("pages describe the switch without PostHog, main has no switch", (False, False, False), SWITCH_ONLY, True)
game_case("switch without PostHog on both sides", (False, False, True), SWITCH_ONLY, False)


@_named_case("switch")
def analytics_text_case(name, flags, page_rel, must, must_not, regions=None):
    root = copy_site()
    try:
        (root / "src/features.json").write_text(json.dumps(flags))
        build_features.build(root)
        raw = (root / page_rel).read_text(encoding="utf-8")
        visible = " ".join(re.sub(r"<!--.*?-->", " ", raw, flags=re.S).split())
        missing = [m for m in must if m not in visible]
        present = [m for m in must_not if m.lower() in visible.lower()]
        for rname, want in (regions or {}).items():
            m = re.search(rf"<!-- feature:{re.escape(rname)} -->(.*?)<!-- /feature:{re.escape(rname)} -->", raw, re.S)
            rtext = " ".join(m.group(1).split()) if m else ""
            if want not in rtext:
                missing.append(f"[{rname}] {want}")
    finally:
        shutil.rmtree(root)
    ok = not missing and not present
    print(f"{'ok  ' if ok else 'FAIL'} switch   {'green' if ok else 'red  '} {name}"
          + ("" if ok else f"  <- missing {missing} present {present}"))
    if not ok:
        failures.append(f"switch: {name}")


analytics_text_case(
    "switch without sink: privacy renders exact sentence in both regions, no analytics claims",
    SWITCH_ONLY, "privacy/index.html",
    ["The app sends no usage statistics of its own.",
     "The app uses the internet only to show ads.",
     SWITCH_SENTENCE],
    ["sends anonymous usage numbers", "PostHog", "switch them off"],
    regions={"privacy-summary": SWITCH_SENTENCE, "privacy-analytics": SWITCH_SENTENCE},
)
analytics_text_case(
    "switch without sink: support renders exact sentence, no analytics claims",
    SWITCH_ONLY, "support/index.html",
    ["Does the app send usage numbers?",
     "No. It sends no usage statistics of its own.",
     SWITCH_SENTENCE],
    ["sends anonymous usage numbers", "PostHog", "switch them off"],
    regions={"support-analytics": SWITCH_SENTENCE},
)
analytics_text_case(
    "regression: analytics=true, switch=true on privacy",
    {**OFF, "analytics": True, "analytics_switch": True}, "privacy/index.html",
    ["sends anonymous usage numbers", "PostHog", "You can switch them off in Settings.",
     "They are on unless you switch them off: in Settings, turn off <strong>Share anonymous usage numbers</strong>. "
     "Switching off stops the app recording usage numbers; any recorded just before that and not yet sent "
     "(for example while offline) may still be sent."],
    ["does not send any usage numbers yet", "sends none from then on"],
)
analytics_text_case(
    "PostHog region: US cloud (owner 2026-11-25), never European Union",
    {**OFF, "analytics": True, "analytics_switch": True}, "privacy/index.html",
    ["They go to PostHog, an analytics service, in its United States region."],
    ["European Union"],
)
analytics_text_case(
    "regression: analytics=true, switch=true on support",
    {**OFF, "analytics": True, "analytics_switch": True}, "support/index.html",
    ["Can I stop the app sending usage numbers?", "Yes. The app sends anonymous usage numbers",
     "Open Settings and turn off <strong>Share anonymous usage numbers</strong>. Switching off stops the app "
     "recording usage numbers; any recorded just before that and not yet sent (for example while offline) may "
     "still be sent."],
    ["does not send any usage numbers yet"],
)
analytics_text_case(
    "regression: analytics=true, switch=false on privacy",
    {**OFF, "analytics": True, "analytics_switch": False}, "privacy/index.html",
    ["sends anonymous usage numbers", "PostHog"],
    ["Share anonymous usage numbers", "switch them off", "does not send any usage numbers yet"],
)
analytics_text_case(
    "regression: analytics=true, switch=false on support",
    {**OFF, "analytics": True, "analytics_switch": False}, "support/index.html",
    ["Does the app send usage numbers?", "Yes. The app sends anonymous usage numbers"],
    ["Share anonymous usage numbers", "Can I stop", "does not send any usage numbers yet"],
)
analytics_text_case(
    "baseline: analytics=false, switch=false on privacy",
    OFF, "privacy/index.html",
    ["The app sends no usage statistics of its own."],
    ["Share anonymous usage numbers", "does not send any usage numbers yet", "PostHog",
     "sends anonymous usage numbers", "switch them off"],
)
analytics_text_case(
    "baseline: analytics=false, switch=false on support",
    OFF, "support/index.html",
    ["Does the app send usage numbers?", "No. It sends no usage statistics of its own."],
    ["Share anonymous usage numbers", "does not send any usage numbers yet", "PostHog",
     "sends anonymous usage numbers", "switch them off"],
)


@_solo_case("switch: non-English support page refused")
def non_english_switch_refused():
    root = copy_site(strip_langs=True)
    try:
        (root / "src/features.json").write_text(json.dumps(SWITCH_ONLY))
        en = json.loads((root / "src/i18n/site_en.arb").read_text(encoding="utf-8"))
        arb = {"@@locale": "de", **{k: f"DE· {v}" for k, v in en.items() if not k.startswith("@")}}
        site_i18n.arb_path("de", root).write_text(json.dumps(arb, ensure_ascii=False), encoding="utf-8")
        langs = json.loads((root / "src/site_languages.json").read_text(encoding="utf-8"))
        langs["published"] = ["de"]
        langs["served"] = ["de"]
        (root / "src/site_languages.json").write_text(json.dumps(langs), encoding="utf-8")
        try:
            build_i18n.build(root)
            ok, msg = False, "build succeeded instead of refusing"
        except SystemExit as e:
            msg = str(e)
            ok = site_i18n.SWITCH_ARB_KEY in msg and "app_de.arb" in msg
    finally:
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} switch   {'red  ' if ok else 'green'} non-English support page refused when switch label is missing"
          + ("" if ok else f"  <- {msg}"))
    if not ok:
        failures.append("switch: non-English support page refused")


non_english_switch_refused()


@_solo_case("switch: non-English support page wired")
def non_english_switch_wired():
    root = copy_site(strip_langs=True)
    g = fake_site_game(root, de_switch="Anonyme Nutzungszahlen teilen")
    try:
        (root / "src/features.json").write_text(json.dumps({**OFF, "analytics": True, "analytics_switch": True}))
        build_i18n.pull(g, "main", root)
        sup = (root / "de/support/index.html").read_text(encoding="utf-8")
        ok = "<strong>Anonyme Nutzungszahlen teilen</strong>" in sup and not build_features.check(root)
        msg = "rendered switch label missing or build_features.check failed"
    except (SystemExit, build_i18n.GameError) as e:
        ok, msg = False, str(e)
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} switch   {'green' if ok else 'red  '} non-English support page renders switch label pulled from game app_de.arb"
          + ("" if ok else f"  <- {msg}"))
    if not ok:
        failures.append("switch: non-English support page wired")


non_english_switch_wired()


@_solo_case("age: non-English support page refused")
def non_english_age_analytics_refused():
    root = copy_site(strip_langs=True)
    try:
        (root / "src/features.json").write_text(json.dumps({**OFF, "analytics": True, "age_screen": True}))
        en = json.loads((root / "src/i18n/site_en.arb").read_text(encoding="utf-8"))
        arb = {"@@locale": "de", **{k: f"DE· {v}" for k, v in en.items() if not k.startswith("@")}}
        arb.pop("supportAnalyticsOnAgeGatedText", None)
        site_i18n.arb_path("de", root).write_text(json.dumps(arb, ensure_ascii=False), encoding="utf-8")
        langs = json.loads((root / "src/site_languages.json").read_text(encoding="utf-8"))
        langs["published"] = ["de"]
        langs["served"] = ["de"]
        (root / "src/site_languages.json").write_text(json.dumps(langs), encoding="utf-8")
        try:
            build_i18n.build(root)
            ok, msg = False, "build succeeded instead of refusing"
        except SystemExit as e:
            msg = str(e)
            ok = "supportAnalyticsOnAgeGatedText" in msg
    finally:
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} age      {'red  ' if ok else 'green'} non-English support page refused when age_screen + analytics on without translated gated key"
          + ("" if ok else f"  <- {msg}"))
    if not ok:
        failures.append("age: non-English support page refused")


non_english_age_analytics_refused()


@_solo_case("age: non-English support page wired")
def non_english_age_analytics_wired():
    root = copy_site(strip_langs=True)
    g = fake_site_game(root)
    try:
        (root / "src/features.json").write_text(json.dumps({**OFF, "analytics": True, "age_screen": True}))
        build_i18n.pull(g, "main", root)
        sup = (root / "de/support/index.html").read_text(encoding="utf-8")
        en = json.loads((root / "src/i18n/site_en.arb").read_text(encoding="utf-8"))
        ok = f"DE· {en['supportAnalyticsOnAgeGatedText']}" in sup and not build_features.check(root)
        msg = "rendered age-gated analytics text missing or build_features.check failed"
    except (SystemExit, build_i18n.GameError) as e:
        ok, msg = False, str(e)
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    print(f"{'ok  ' if ok else 'FAIL'} age      {'green' if ok else 'red  '} non-English support page renders age-gated analytics text when key is present"
          + ("" if ok else f"  <- {msg}"))
    if not ok:
        failures.append("age: non-English support page wired")


non_english_age_analytics_wired()

# Story 12.7: play reminders switch + approved sentence.
REMINDERS_ON = {**OFF, "reminders": True}
REMINDERS_EXACT = (
    "If you turn on play reminders, they are scheduled on your phone or tablet and nothing is sent to us or anyone "
    "else; you can turn them off at any time in Settings."
)


@_named_case("game")
def half_reminders_case(name, reminders):
    g = fake_game(False, False, False, False, reminders)
    try:
        try:
            build_features.game_features(g, "main")
            red = False
        except SystemExit:
            red = True
    finally:
        shutil.rmtree(g)
    print(f"{'ok  ' if red else 'FAIL'} game     {'red  ' if red else 'green'} {name}")
    if not red:
        failures.append(f"game: {name}")


feature_case("reminders on: built text passes every guard", False, flags=REMINDERS_ON)
feature_case("'play reminders' typed by hand outside a region", True, add_para(REMINDERS_EXACT))
feature_case("reminders flipped in features.json, pages not rebuilt", True,
             lambda r: (r / "src/features.json").write_text(
                 json.dumps({**build_features.load_flags(r),
                             "reminders": not build_features.load_flags(r)["reminders"]})))
feature_case("reminders region deleted", True, lambda r: edit(
    r, "privacy/index.html", "<!-- feature:privacy-reminders -->", "<!-- gone -->"))
age_text_case("reminders on: approved sentence appears on privacy page", REMINDERS_ON,
              [REMINDERS_EXACT], [])
age_text_case("reminders off: approved sentence absent from privacy page", OFF,
              ["Your progress stays on your device"], ["play reminders", REMINDERS_EXACT])
game_case("main ships play reminders, switch is off", (False, False, False, False, True), OFF, True)
game_case("switch is on for play reminders, main does not have them", (False, False, False, False, False),
          REMINDERS_ON, True)
game_case("play reminders on both sides", (False, False, False, False, True), REMINDERS_ON, False)
half_reminders_case("reminder_service.dart on main but main.dart does not reference it: refuse to guess", "service-only")
half_reminders_case("main.dart references ReminderService but no reminder_service.dart: refuse to guess", "main-only")

# ---- 18.6 / 18.6b: country sheets (all 195 roster countries) ----------------
@_named_case("sheet186")
def sheet_guard_case(
    name: str,
    expect_red: bool,
    mutate=None,
    must_match: str | None = None,
    copy_assets: bool = False,
    langs: Collection[str] | None = ("en",),
) -> None:
    root = copy_site(copy_assets=copy_assets, copy_countries="links", link_langs=langs)
    try:
        if mutate:
            mutate(root)
        problems = build_sheets.check(root, langs=langs)
        red = bool(problems)
    finally:
        shutil.rmtree(root)
    matched = True if (must_match is None or not expect_red) else any(must_match in p for p in problems)
    ok = (red == expect_red) and matched
    extra = "" if ok else f"  <- got {problems[:3]!r}, want match {must_match!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'red  ' if red else 'green'} {name}{extra}")
    if not ok:
        failures.append(f"sheet186: {name}")


def _edit_population_value(root: pathlib.Path) -> None:
    p = root / "countries/us/index.html"
    txt = p.read_text(encoding="utf-8")
    m = re.search(r'(<div class="band a-f" data-axis="population">.*?<div class="a-f-r"><b>)([0-9,]+)(<small>)', txt, re.S)
    if not m:
        raise SystemExit("test setup: population card not found in countries/us/index.html")
    bumped = f"{int(m.group(2).replace(',', '')) + 1:,}"
    write_safe(p, txt[:m.start(2)] + bumped + txt[m.end(2):])


def _edit_nodata_to_zero(root: pathlib.Path) -> None:
    p = root / "countries/ch/all/index.html"
    txt = p.read_text(encoding="utf-8")
    new, n = re.subn(
        r'(<div class="band a-f" data-axis="mangrove_area_km2">.*?<div class="a-f-r">)<b class="a-nd">No data</b><span class="a-rk a-rk-nd">Not ranked</span>',
        r'\g<1><b>0</b><span class="a-rk">97th of 96</span>',
        txt,
        count=1,
        flags=re.S,
    )
    if n != 1:
        raise SystemExit("test setup: mangrove_area_km2 no-data card not found in countries/ch/all/index.html")
    write_safe(p, new)


def _remove_consistency_note(root: pathlib.Path, rel: str, rule_id: str) -> None:
    p = root / rel
    txt = p.read_text(encoding="utf-8")
    new = re.sub(rf'<p class="a-cnote" data-consistency-rule="{re.escape(rule_id)}"[^>]*>.*?</p>', "", txt, count=1, flags=re.S)
    if new == txt:
        raise SystemExit(f"test setup: note {rule_id!r} not found in {rel}")
    write_safe(p, new)


def _edit_first_board_value(root: pathlib.Path) -> None:
    p = root / "countries/us/index.html"
    txt = p.read_text(encoding="utf-8")
    m = re.search(r'(<figure class="a-board"[^>]*>.*?<b class="a-mb-v">)([^<]+)(</b>)', txt, re.S)
    if not m:
        raise SystemExit("test setup: mini-board value not found in countries/us/index.html")
    write_safe(p, txt[:m.start(2)] + "999" + txt[m.end(2):])


def _inject_board_axis(root: pathlib.Path, ax: str) -> None:
    edit(
        root,
        "countries/us/index.html",
        '<div class="a-boards">',
        f'<div class="a-boards"><figure class="a-board" data-axis="{ax}">'
        '<figcaption><span class="a-bq">Extra</span><span class="a-bu">&nbsp;</span></figcaption>'
        '<div class="cap">&#9650; MOST</div>'
        '<div class="band a-mb a-me"><span class="a-mb-n">1st</span><span class="bname">United States</span><b class="a-mb-v">10</b></div>'
        '<p class="a-bsrc">1st of 10 &middot; Test, 2024</p></figure>',
    )


def _remove_assetsignore_line(root: pathlib.Path, entry: str) -> None:
    p = root / ".assetsignore"
    lines = p.read_text(encoding="utf-8").splitlines()
    kept = [ln for ln in lines if ln.strip().strip("/") != entry]
    if len(kept) == len(lines):
        raise SystemExit(f"test setup: {entry!r} not found in .assetsignore")
    p.write_text("\n".join(kept) + "\n", encoding="utf-8")


def _mutate_manifest(root: pathlib.Path, fn) -> None:
    p = root / build_sheets.MANIFEST_FILE
    data = json.loads(p.read_text(encoding="utf-8"))
    fn(data)
    write_safe(p, json.dumps(data, indent=2))


_SHEET_BASELINE = json.loads((ROOT / build_sheets.MANIFEST_FILE).read_text())
_US_FACT_COUNT = _SHEET_BASELINE["countries"]["us"]["full_fact_count"]
_JP_FACT_COUNT = _SHEET_BASELINE["countries"]["jp"]["full_fact_count"]
_FULL_FACT_COUNT = len(_SHEET_BASELINE["published_axes"])
_TZ_LABEL = _SHEET_BASELINE["tz_label"]
_FOREIGN_LABEL = _SHEET_BASELINE["countries"]["us"]["full"]["values"]["foreign_born_share_pct"]["name"]


def _duplicate_distinct_board_value(root):
    p = root / "countries/it/index.html"
    text = p.read_text()
    for figure in re.finditer(r'<figure class="a-board".*?</figure>', text, re.S):
        block = figure.group()
        values = list(re.finditer(r'(<b class="a-mb-v">)(.*?)(</b>)', block))
        ranks = re.findall(r'<span class="a-mb-n">(.*?)</span>', block)
        for i in range(len(values)):
            for j in range(i):
                if ranks[i] != ranks[j] and values[i][2] != values[j][2]:
                    value = values[i]
                    broken = block[:value.start(2)] + values[j][2] + block[value.end(2):]
                    write_safe(p, text[:figure.start()] + broken + text[figure.end():])
                    return
    raise SystemExit("test setup: no two distinct-ranked mini-board values")


def _edit_source_year(root):
    p = root / "countries/us/index.html"
    text = p.read_text()
    pat = r'(<div class="band a-f" data-axis="land_area_km2">.*?<a class="a-f-s"[^>]*>)(.*?)(</a>)'
    def change(m):
        source, n = re.subn(r'\b20\d{2}\b', '1999', m[2], count=1)
        if not n: source += ' 1999'
        return m[1]+source+m[3]
    text, n = re.subn(pat, change, text, count=1, flags=re.S)
    if n != 1: raise SystemExit("test setup: land area source link missing")
    write_safe(p, text)


def _break_first_source_link(root, span=False):
    p=root / "countries/va/index.html"
    text=p.read_text()
    pat=r'<a class="a-f-s" href="[^"]+"([^>]*)>(.*?)</a>'
    def change(m):
        return '<span class="a-f-s">'+m[2]+'</span>' if span else '<a class="a-f-s" href=""'+m[1]+'>'+m[2]+'</a>'
    text,n=re.subn(pat,change,text,count=1,flags=re.S)
    if n != 1: raise SystemExit("test setup: fact source link missing")
    write_safe(p,text)


# The question count on the built US page (185 until tea was parked, then 184): read it, never type it.
_US_Q = int(re.search(r"on all (\d+) questions", (ROOT / "countries/us/index.html").read_text(encoding="utf-8")).group(1))


@_solo_case("sheet186: langs filter guard")
def _check_langs_filter_guard() -> None:
    """Prove build_sheets.check(langs=('en',)) skips non-en faults and default check() still catches them."""
    root = copy_site(copy_countries="links", link_langs=None)
    try:
        edit(root, "fr/countries/us/index.html", '<meta name="robots" content="noindex,follow">\n', "")
        en_problems = build_sheets.check(root, langs=("en",))
        all_problems = build_sheets.check(root)
    finally:
        shutil.rmtree(root)
    want_match = 'fr/countries/us/index.html: missing <meta name="robots" content="noindex,follow">'
    en_green = not en_problems
    all_red = bool(all_problems) and any(want_match in p for p in all_problems)
    ok = en_green and all_red
    extra = "" if ok else f"  <- langs=('en',): {en_problems[:3]!r}; default: {all_problems[:3]!r}"
    print(
        f"{'ok  ' if ok else 'FAIL'} sheet186 {'green' if en_green else 'red  '}/{'red  ' if all_red else 'green'} "
        f"langs filter: broken fr page is green under langs=('en',) and red under default check(){extra}"
    )
    if not ok:
        failures.append("sheet186: langs filter guard")


sheet_guard_case("the 195 country sheets (short + all/) as built, every language", False, langs=None)
sheet_guard_case(
    "broken French country sheet (fr/countries/us/index.html) caught when checking all languages",
    True,
    lambda r: edit(r, "fr/countries/us/index.html", '<meta name="robots" content="noindex,follow">\n', ""),
    must_match='fr/countries/us/index.html: missing <meta name="robots" content="noindex,follow">',
    langs=None,
)
_check_langs_filter_guard()
sheet_guard_case(
    "assetsignore: .gitignore removed from .assetsignore goes red",
    True,
    lambda r: _remove_assetsignore_line(r, ".gitignore"),
    must_match="'.gitignore' is not ignored",
)
sheet_guard_case(
    "assetsignore: .neon-test.sh removed from .assetsignore goes red",
    True,
    lambda r: _remove_assetsignore_line(r, ".neon-test.sh"),
    must_match="'.neon-test.sh' is not ignored",
)
sheet_guard_case(
    "forbidden axis (homicide_rate) injected onto a page",
    True,
    lambda r: edit(
        r, "countries/us/index.html", '<div class="band a-f" data-axis="population">',
        '<div class="band a-f" data-axis="homicide_rate"><div class="a-f-l"><span class="a-f-n">Homicide rate</span></div>'
        '<div class="a-f-r"><b>10</b><span class="a-rk">1st of 10</span></div></div>'
        '<div class="band a-f" data-axis="population">',
    ),
    must_match="axis 'homicide_rate' has web_republish='forbidden'",
)
sheet_guard_case(
    "forbidden axis (homicide_rate) injected ONLY into a mini-board",
    True,
    lambda r: _inject_board_axis(r, "homicide_rate"),
    must_match="axis 'homicide_rate' has web_republish='forbidden'",
)
sheet_guard_case(
    "denied axis (latitude) injected ONLY into a mini-board",
    True,
    lambda r: _inject_board_axis(r, "latitude"),
    must_match="axis 'latitude' is on src/sheet_deny_axes.json",
)
sheet_guard_case(
    "published axis flipped to 'flag' in manifest",
    True,
    lambda r: edit(r, "src/sheets_manifest.json", '"population": "allowed"', '"population": "flag"'),
    must_match="axis 'population' has web_republish='flag'",
)
sheet_guard_case(
    "denied axis (latitude) injected onto a page",
    True,
    lambda r: edit(
        r, "countries/us/index.html", '<div class="band a-f" data-axis="population">',
        '<div class="band a-f" data-axis="latitude"><div class="a-f-l"><span class="a-f-n">Latitude</span></div>'
        '<div class="a-f-r"><b>39.0</b><span class="a-rk">1st of 195</span></div></div>'
        '<div class="band a-f" data-axis="population">',
    ),
    must_match="axis 'latitude' is on src/sheet_deny_axes.json",
)
sheet_guard_case(
    "value edited by hand differs from dataset",
    True,
    _edit_population_value,
    must_match="population value",
)
sheet_guard_case(
    "mini-board value edited by hand goes red",
    True,
    _edit_first_board_value,
    must_match="mini-board '" + json.loads((ROOT / build_sheets.MANIFEST_FILE).read_text())["countries"]["us"]["short"]["boards"][0]["ax"] + "' row 1 value",
)
sheet_guard_case(
    "mini-board distinct ranks showing identical rounded value goes red",
    True,
    _duplicate_distinct_board_value,
    must_match="shows identical value",

)
sheet_guard_case(
    "fact card unit edited by hand goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", "<small> thousand barrels a day</small>", "<small> barrels</small>"),
    must_match="crude_oil_production_kbd unit",
)
sheet_guard_case(
    "fact card source/year edited by hand goes red",
    True,
    _edit_source_year,
    must_match="land_area_km2 source/year",
)
sheet_guard_case(
    "no-data axis edited to 0 instead of 'No data' / 'Not ranked'",
    True,
    _edit_nodata_to_zero,
    must_match="must read 'No data' / 'Not ranked'",
)
sheet_guard_case(
    "FR-55 DEFINITION pair without its note (ZA land use vs land cover)",
    True,
    lambda r: _remove_consistency_note(r, "countries/za/all/index.html", "forest_plus_agri_plus_barren_gt_102"),
    must_match="FR-55 consistency rule 'forest_plus_agri_plus_barren_gt_102'",
)
sheet_guard_case(
    "FR-55 YEAR pair without its note (AU pop growth vs components)",
    True,
    lambda r: _remove_consistency_note(r, "countries/au/all/index.html", "pop_growth_vs_components"),
    must_match="FR-55 consistency rule 'pop_growth_vs_components'",
)
sheet_guard_case(
    "third-party script added to a country sheet",
    True,
    lambda r: edit(r, "countries/us/index.html", "</head>", '<script src="https://cdn.example.com/tracker.js"></script>\n</head>'),
    must_match="disallowed <script",
)
sheet_guard_case(
    "single-quoted external img src caught by HTMLParser guard",
    True,
    lambda r: edit(r, "countries/us/index.html", "</main>", "<img src='https://tracker.example/p.gif' alt=''>\n</main>"),
    must_match="loads external or data resource 'https://tracker.example/p.gif'",
)
sheet_guard_case(
    "unquoted external img src caught by HTMLParser guard",
    True,
    lambda r: edit(r, "countries/us/index.html", "</main>", "<img src=https://tracker.example/p.gif alt=''>\n</main>"),
    must_match="loads external or data resource 'https://tracker.example/p.gif'",
)
sheet_guard_case(
    "single-quoted external stylesheet link caught by HTMLParser guard",
    True,
    lambda r: edit(r, "countries/us/index.html", "</head>", "<link rel='stylesheet' href='https://evil.example/a.css'>\n</head>"),
    must_match="loads external or data resource 'https://evil.example/a.css'",
)
sheet_guard_case(
    "link rel='canonical stylesheet' with external href goes red",
    True,
    lambda r: edit(
        r, "countries/us/index.html", "</head>",
        '<link rel="canonical stylesheet" href="https://evil.example/a.css">\n</head>',
    ),
    must_match="loads external or data resource 'https://evil.example/a.css'",
)
sheet_guard_case(
    "manifest missing boards fails closed",
    True,
    lambda r: _mutate_manifest(r, lambda m: m["countries"]["us"]["short"].pop("boards")),
    must_match="is missing mini-boards ('boards')",
)
sheet_guard_case(
    "manifest missing rendered axis values entry fails closed",
    True,
    lambda r: _mutate_manifest(r, lambda m: m["countries"]["us"]["short"]["values"].pop("population")),
    must_match="is missing values entry for rendered axis 'population'",
)
sheet_guard_case(
    "manifest card entry missing 'unit' fails closed",
    True,
    lambda r: _mutate_manifest(r, lambda m: m["countries"]["us"]["short"]["values"]["population"].pop("unit")),
    must_match="population dataset entry is missing required field 'unit'",
)
sheet_guard_case(
    "manifest card entry missing 'src_text' fails closed",
    True,
    lambda r: _mutate_manifest(r, lambda m: m["countries"]["us"]["short"]["values"]["population"].pop("src_text")),
    must_match="population dataset entry is missing required field 'src_text'",
)
sheet_guard_case(
    "manifest card entry missing 'url' fails closed",
    True,
    lambda r: _mutate_manifest(r, lambda m: m["countries"]["us"]["short"]["values"]["population"].pop("url")),
    must_match="population dataset entry is missing required field 'url'",
)
sheet_guard_case(
    "Google Fonts stylesheet added to a country sheet",
    True,
    lambda r: edit(r, "countries/eg/index.html", "</head>", '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">\n</head>'),
    must_match="third-party font service",
)
sheet_guard_case(
    "inline script added to a country sheet",
    True,
    lambda r: edit(r, "countries/ch/index.html", "</body>", "<script>alert(1)</script>\n</body>"),
    must_match="disallowed <script>",
)
sheet_guard_case(
    "missing country sheet on disk (countries/eg deleted)",
    True,
    lambda r: (r / "countries/eg/index.html").unlink(),
    must_match="missing sheet(s) for ['eg']",
)
sheet_guard_case(
    "noindex,follow removed from a country sheet",
    True,
    lambda r: edit(r, "countries/us/index.html", '<meta name="robots" content="noindex,follow">\n', ""),
    must_match='missing <meta name="robots" content="noindex,follow">',
)
sheet_guard_case(
    "country sheet added to sitemap.xml",
    True,
    lambda r: edit(r, "sitemap.xml", "</urlset>", "  <url><loc>https://sortinggeography.com/countries/us/</loc></url>\n</urlset>"),
    must_match="sitemap.xml: lists /countries/",
)
sheet_guard_case(
    "Daily question/answer leaked onto a country sheet",
    True,
    lambda r: edit(r, "countries/us/index.html", "</main>", "<p>Today's Daily question is Population.</p>\n</main>"),
    must_match="no Daily question or answer",
)
sheet_guard_case(
    "abbreviation (GDP) appearing before its full form goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", '<h2 class="left">Where the United States stands out</h2>',
                   '<h2 class="left">Where the United States stands out (GDP)</h2>'),
    must_match="abbreviation 'GDP' appears before its full form 'gross domestic product'",
)
sheet_guard_case(
    "always-expanded abbreviation (ha) injected onto a page goes red",
    True,
    lambda r: edit(r, "countries/us/all/index.html", "<small> hectares</small>", "<small> ha</small>"),
    must_match="unexpanded abbreviation 'ha'",
)
sheet_guard_case(
    "abbreviation: bare 'km' after 'square kilometres (km²)' goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", "<small> kilometres (km)</small>", "<small> km</small>"),
    must_match="abbreviation 'km' appears before its full form 'kilometres' (expected 'kilometres (km)')",
)
sheet_guard_case(
    "abbreviation: bare 'UN' after 'United Nations Department ... (UN DESA)' goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", '<h1 class="left">United States</h1>', '<h1 class="left">United Nations Department of Economic and Social Affairs (UN DESA); UN United States</h1>'),
    must_match="abbreviation 'UN' appears before its full form 'United Nations' (expected 'United Nations (UN)')",
)
sheet_guard_case(
    "overflow: fixed width > 360px added to country-sheet CSS",
    True,
    lambda r: edit(r, "style.css", ".a-shw {\n  display: grid;", ".a-shw {\n  width: 420px;\n  display: grid;"),
    must_match="exceeds 360px",
)
sheet_guard_case(
    "overflow: grid columns without minmax(0, ...) in country-sheet CSS",
    True,
    lambda r: edit(r, "style.css", "grid-template-columns: repeat(2, minmax(0, 1fr));", "grid-template-columns: 1fr 1fr;"),
    must_match="without minmax(0, ...)",
)
sheet_guard_case(
    "overflow: display: grid without grid-template-columns in country-sheet CSS",
    True,
    lambda r: edit(r, "style.css", ".a-sh {\n  display: grid;\n  grid-template-columns: minmax(0, 1fr);", ".a-sh {\n  display: grid;"),
    must_match="without grid-template-columns",
)
sheet_guard_case(
    "overflow: white-space: nowrap added to fact values in country-sheet CSS",
    True,
    lambda r: edit(
        r, "style.css", ".a-f-r b {\n  font: 700 17px/1.2 var(--f-ui);",
        ".a-f-r b {\n  white-space: nowrap;\n  font: 700 17px/1.2 var(--f-ui);",
    ),
    must_match="white-space: nowrap",
)
sheet_guard_case(
    "overflow: inline fixed width > 360px injected into a country sheet",
    True,
    lambda r: edit(r, "countries/us/index.html", '<div class="card a-sh">', '<div class="card a-sh" style="width: 500px">'),
    must_match="inline style 'width: 500px' exceeds 360px",
)
sheet_guard_case(
    "overflow: non-breaking &nbsp; unit glue in fact value",
    True,
    lambda r: edit(r, "countries/us/index.html", "<small> thousand barrels a day</small>", "<small>&nbsp;thousand barrels a day</small>"),
    must_match="non-breaking &nbsp;",
)


def _add_six_extra_short_facts(root: pathlib.Path) -> None:
    """Copy 6 extra allowed fact cards from countries/us/all/index.html into countries/us/index.html (26 total)."""
    manifest = json.loads((root / build_sheets.MANIFEST_FILE).read_text(encoding="utf-8"))
    short_axes = set(manifest["countries"]["us"]["short"]["shown_axes"])
    full_page = (root / "countries/us/all/index.html").read_text(encoding="utf-8")
    card_re = re.compile(r'<div class="band a-f" data-axis="([^"]+)">.*?</div></div>', re.S)
    extras: list[tuple[str, str]] = []
    for m in card_re.finditer(full_page):
        ax = m.group(1)
        if ax not in short_axes:
            extras.append((ax, m.group(0)))
            if len(extras) == 6:
                break
    if len(extras) != 6:
        raise SystemExit("test setup: could not find 6 extra fact cards in countries/us/all/index.html")
    edit(
        root,
        "countries/us/index.html",
        '<div class="a-closing">',
        "".join(html_chunk for _, html_chunk in extras) + '<div class="a-closing">',
    )
    for ax, _ in extras:
        manifest["countries"]["us"]["short"]["shown_axes"].append(ax)
        manifest["countries"]["us"]["short"]["values"][ax] = manifest["countries"]["us"]["full"]["values"][ax]
    manifest["countries"]["us"]["short"]["shown_axes"].sort()
    write_safe(root / build_sheets.MANIFEST_FILE, json.dumps(manifest, indent=2))


@_solo_case("sheet186: missing manifest in --out dir fails closed")
def _out_dir_missing_manifest_case() -> None:
    root = copy_site()
    try:
        out = root / "_tmp_out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "countries").symlink_to(ROOT / "countries")
        problems = build_sheets.check(root, out_dir=out)
        red = bool(problems)
    finally:
        shutil.rmtree(root)
    must_match = "sheets_manifest.json is missing"
    ok = red and any(must_match in p for p in problems)
    extra = "" if ok else f"  <- got {problems[:3]!r}, want match {must_match!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'red  ' if red else 'green'} missing manifest in --out dir fails closed (no fallback to src/){extra}")
    if not ok:
        failures.append("sheet186: missing manifest in --out dir fails closed")


_out_dir_missing_manifest_case()
sheet_guard_case(
    "short page without the link to ./all/ goes red",
    True,
    lambda r: edit(
        r, "countries/us/index.html",
        f'<a class="a-more-link" href="./all/">See all {_US_FACT_COUNT} facts about the United States</a>',
        "",
    ),
    must_match="short page closing area is missing link to './all/'",
)
sheet_guard_case(
    "short page closing link pointing elsewhere (external URL) goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", 'href="./all/"', 'href="https://example.com/"'),
    must_match="short page closing link href 'https://example.com/' must be './all/'",
)
sheet_guard_case(
    "short page closing link pointing elsewhere (relative ../) goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", 'href="./all/"', 'href="../"'),
    must_match="short page closing link href '../' must be './all/'",
)
sheet_guard_case(
    "short page closing area with extra external link goes red",
    True,
    lambda r: edit(
        r, "countries/us/index.html",
        '<p class="a-how">',
        '<p class="a-how"><a href="https://example.com/">More</a> ',
    ),
    must_match="short page closing area must contain exactly one link to './all/'",
)
sheet_guard_case(
    "short page closing link with wrong fact count goes red",
    True,
    lambda r: edit(
        r, "countries/us/index.html",
        f"See all {_US_FACT_COUNT} facts about the United States",
        f"See all {_US_FACT_COUNT - 1} facts about the United States",
    ),
    must_match="short page closing link text",
)
sheet_guard_case(
    "missing all/ page on disk (countries/eg/all/index.html deleted) goes red",
    True,
    lambda r: (r / "countries/eg/all/index.html").unlink(),
    must_match="missing full sheet(s) (all/) for ['eg']",
)
sheet_guard_case(
    "full page without 'Back to the summary' link goes red",
    True,
    lambda r: edit(
        r, "countries/us/all/index.html",
        '<a class="a-back-summary" href="../"><svg viewBox="0 0 24 24" class="ic" aria-hidden="true">'
        '<path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round"></path></svg>Back to the summary</a>',
        "",
    ),
    must_match="full page is missing 'Back to the summary' link to '../'",
)
sheet_guard_case(
    "full page 'Back to the summary' link pointing elsewhere goes red",
    True,
    lambda r: edit(r, "countries/us/all/index.html", '<a class="a-back-summary" href="../">', '<a class="a-back-summary" href="../../">'),
    must_match="full page back-to-summary link href '../../' must be '../'",
)
sheet_guard_case(
    "full page wrong canonical (pointing to short URL) goes red",
    True,
    lambda r: edit(
        r, "countries/us/all/index.html",
        '<link rel="canonical" href="https://sortinggeography.com/countries/us/all/">',
        '<link rel="canonical" href="https://sortinggeography.com/countries/us/">',
    ),
    must_match="missing or wrong self-canonical https://sortinggeography.com/countries/us/all/",
)
sheet_guard_case(
    "full page noindex,follow removed goes red",
    True,
    lambda r: edit(r, "countries/us/all/index.html", '<meta name="robots" content="noindex,follow">\n', ""),
    must_match='missing <meta name="robots" content="noindex,follow">',
)
sheet_guard_case(
    "full page added to sitemap.xml goes red",
    True,
    lambda r: edit(r, "sitemap.xml", "</urlset>", "  <url><loc>https://sortinggeography.com/countries/us/all/</loc></url>\n</urlset>"),
    must_match="sitemap.xml: lists /countries/",
)
sheet_guard_case(
    "short page with more than 25 facts (26 allowed facts) goes red",
    True,
    _add_six_extra_short_facts,
    must_match="short page has 26 facts (max 25)",
)


def _inject_nodata_card_on_short(root: pathlib.Path) -> None:
    """Replace one short-page card on GB with a 'No data' card and mirror it in manifest so only the short-nodata guard catches it."""
    manifest = json.loads((root / build_sheets.MANIFEST_FILE).read_text(encoding="utf-8"))
    gb_full = manifest["countries"]["gb"]["full"]["values"]["football_matches_all_time"]
    gb_short = manifest["countries"]["gb"]["short"]
    drop_ax = gb_short["shown_axes"][-1]
    gb_short["shown_axes"].remove(drop_ax)
    gb_short["shown_axes"].append("football_matches_all_time")
    gb_short["shown_axes"].sort()
    gb_short["values"].pop(drop_ax)
    gb_short["values"]["football_matches_all_time"] = gb_full
    write_safe(root / build_sheets.MANIFEST_FILE, json.dumps(manifest, indent=2))

    p = root / "countries/gb/index.html"
    txt = p.read_text(encoding="utf-8")
    pat = re.compile(rf'<div class="band a-f" data-axis="{re.escape(drop_ax)}">.*?</div></div>', re.S)
    nodata_card = (
        '<div class="band a-f" data-axis="football_matches_all_time">'
        '<div class="a-f-l"><span class="a-f-n">Football internationals played, all time</span>'
        f'<a class="a-f-s" href="{gb_full["url"]}" rel="noopener noreferrer">{gb_full["src_text"]}</a></div>'
        '<div class="a-f-r"><b class="a-nd">No data</b><span class="a-rk a-rk-nd">Not ranked</span></div></div>'
    )
    new, n = pat.subn(nodata_card, txt, count=1)
    if n != 1:
        raise SystemExit(f"test setup: could not replace {drop_ax!r} in countries/gb/index.html")
    write_safe(p, new)


def _count_nodata_in_see_all(root: pathlib.Path) -> None:
    """Bump Japan's See all link AND manifest full_fact_count to 141 (counting No data rows as facts)."""
    edit(root, "countries/jp/index.html", f"See all {_JP_FACT_COUNT} facts about Japan", f"See all {_FULL_FACT_COUNT} facts about Japan")
    _mutate_manifest(root, lambda m: m["countries"]["jp"].__setitem__("full_fact_count", _FULL_FACT_COUNT))


def _remove_fromgame_bar(root: pathlib.Path, rel: str) -> None:
    p = root / rel
    txt = p.read_text(encoding="utf-8")
    new, n = re.subn(r'<div class="fromgame">.*?</div>\s*</div>', "", txt, count=1, flags=re.S)
    if n != 1:
        raise SystemExit(f"test setup: .fromgame bar not found in {rel}")
    write_safe(p, new)


# Round 3 findings + "the" before country names: break-on-purpose cases (1, 2, 3, 4, 5, 6, 7, 8)
sheet_guard_case(
    "r3-1: short page showing a 'No data' fact card goes red",
    True,
    _inject_nodata_card_on_short,
    must_match="short page must not show a 'No data' fact card ('football_matches_all_time')",
)
sheet_guard_case(
    "r3-2: short page 'See all N facts' counting 'No data' rows (Japan 141 instead of 124) goes red",
    True,
    lambda r: edit(r, "countries/jp/index.html", f"See all {_JP_FACT_COUNT} facts about Japan", f"See all {_FULL_FACT_COUNT} facts about Japan"),
    must_match="short page closing link text",
)
sheet_guard_case(
    "r3-2b: manifest + short page both counting 'No data' rows (Japan 141) still goes red",
    True,
    _count_nodata_in_see_all,
    must_match="facts with data != manifest full_fact_count",
)
sheet_guard_case(
    "r3-3: play card saying 'N of its N questions' instead of 'all N questions' goes red",
    True,
    lambda r: edit(
        r, "countries/us/index.html",
        f"The game has figures for the United States on all {_US_Q} questions.",
        f"The game has figures for the United States on {_US_Q} of its {_US_Q} questions.",
    ),
    must_match=f"awkward 'on {_US_Q} of its {_US_Q} questions.'",
)
sheet_guard_case(
    "r3-4: full page repeating 'Where ... stands out' section goes red",
    True,
    lambda r: edit(
        r, "countries/us/all/index.html",
        '<div class="a-fcols">',
        '<section class="a-fs"><h2 class="left">Where the United States stands out</h2><div class="a-boards"></div></section><div class="a-fcols">',
    ),
    must_match="full page must not include 'Where ... stands out' section or mini-boards",
)
sheet_guard_case(
    "r3-5: hero card using 'Time zones' instead of 'Time-zone regions' goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", f"<span>{_TZ_LABEL}</span>", "<span>Time zones</span>"),
    must_match="hero card is missing game time-zone label",
)
sheet_guard_case(
    "r3-6: foreign_born_share_pct reverted to duplicate 'People born abroad' label goes red",
    True,
    lambda r: edit(
        r, "countries/us/all/index.html",
        f'data-axis="foreign_born_share_pct"><div class="a-f-l"><span class="a-f-n">{_FOREIGN_LABEL}</span>',
        'data-axis="foreign_born_share_pct"><div class="a-f-l"><span class="a-f-n">People born abroad</span>',
    ),
    must_match="foreign_born_share_pct name",
)
sheet_guard_case(
    "r3-7a: short page missing .fromgame bar goes red",
    True,
    lambda r: _remove_fromgame_bar(r, "countries/us/index.html"),
    must_match="missing 'Back to the game' bar (.fromgame)",
)
sheet_guard_case(
    "r3-7b: short page .fromgame 'Back to the game' link href broken goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", '<div class="fromgame-in">\n    <a href="../../">', '<div class="fromgame-in">\n    <a href="../../../">'),
    must_match="'Back to the game' link href '../../../' must be '../../'",
)
sheet_guard_case(
    "r3-7c: full page missing .fromgame bar goes red",
    True,
    lambda r: _remove_fromgame_bar(r, "countries/us/all/index.html"),
    must_match="missing 'Back to the game' bar (.fromgame)",
)
sheet_guard_case(
    "r3-7d: full page .fromgame 'Back to the game' link href broken goes red",
    True,
    lambda r: edit(r, "countries/us/all/index.html", '<div class="fromgame-in">\n    <a href="../../../">', '<div class="fromgame-in">\n    <a href="../../">'),
    must_match="'Back to the game' link href '../../' must be '../../../'",
)
sheet_guard_case(
    "r3-7e: full page .fromgame 'Back to the game' link text changed goes red",
    True,
    lambda r: edit(r, "countries/us/all/index.html", "Back to the game</a>", "Back home</a>"),
    must_match="'Back to the game' link text 'Back home' != 'Back to the game'",
)
sheet_guard_case(
    "r3-8a: dropping 'the' in 'See all N facts about the United States' goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", f"See all {_US_FACT_COUNT} facts about the United States", f"See all {_US_FACT_COUNT} facts about United States"),
    must_match="short page closing link text",
)
sheet_guard_case(
    "r3-8b: dropping 'the' in 'Where the United Kingdom stands out' goes red",
    True,
    lambda r: edit(r, "countries/gb/index.html", "Where the United Kingdom stands out", "Where United Kingdom stands out"),
    must_match="short page standout heading ['Where United Kingdom stands out'] != ['Where the United Kingdom stands out']",
)
sheet_guard_case(
    "r3-8c: dropping 'the' in 'Showing 20 highlights for the Netherlands.' goes red",
    True,
    lambda r: edit(r, "countries/nl/index.html", "Showing 20 highlights for the Netherlands.", "Showing 20 highlights for Netherlands."),
    must_match="short page .a-how text must start with 'Showing 20 highlights for the Netherlands.'",
)
sheet_guard_case(
    "r3-8d: dropping 'the' in 'Sort the United States against four others' goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", "Sort the United States against four others", "Sort United States against four others"),
    must_match="play card heading 'Sort United States against four others' != 'Sort the United States against four others'",
)
sheet_guard_case(
    "r3-8e: dropping 'the' in 'The game has figures for the United Kingdom on' goes red",
    True,
    lambda r: edit(r, "countries/gb/all/index.html", "The game has figures for the United Kingdom on", "The game has figures for United Kingdom on"),
    must_match="play card missing sentence starting with 'The game has figures for the United Kingdom on '",
)
sheet_guard_case(
    "r3-8f: dropping capitalised 'The' at sentence start in UK map caption goes red",
    True,
    lambda r: edit(r, "countries/gb/index.html", "The United Kingdom as the game counts it.", "United Kingdom as the game counts it."),
    must_match="map caption starts with bare 'United Kingdom' instead of 'The United Kingdom'",
)
sheet_guard_case(
    "r3-8g: adding 'the' to bare <h1> title goes red",
    True,
    lambda r: edit(r, "countries/us/index.html", '<h1 class="left">United States</h1>', '<h1 class="left">the United States</h1>'),
    must_match="<h1> 'the United States' != bare country name 'United States'",
)


# ---- 18.6b: all 195 countries (COUNTRIES_WITH_THE, missing roster, data gaps)
@_solo_case("sheet186: 18.6b COUNTRIES_WITH_THE list")
def _check_countries_with_the_list() -> None:
    expected_the: dict[str, str] = {
        "AE": "United Arab Emirates",
        "BS": "Bahamas",
        "CF": "Central African Republic",
        "DO": "Dominican Republic",
        "GB": "United Kingdom",
        "GM": "Gambia",
        "KM": "Comoros",
        "MH": "Marshall Islands",
        "MV": "Maldives",
        "NL": "Netherlands",
        "PH": "Philippines",
        "PS": "State of Palestine",
        "SB": "Solomon Islands",
        "SC": "Seychelles",
        "US": "United States",
    }
    expected_without_the: dict[str, str] = {
        "CD": "Congo (DRC)",
        "CG": "Congo",
        "CZ": "Czechia",
        "FM": "Micronesia",
        "VA": "Vatican City",
    }
    errs: list[str] = []
    if set(build_sheets.COUNTRIES_WITH_THE) != set(expected_the):
        errs.append(
            f"COUNTRIES_WITH_THE {sorted(build_sheets.COUNTRIES_WITH_THE)} != {sorted(expected_the)}"
        )
    manifest = json.loads((ROOT / build_sheets.MANIFEST_FILE).read_text(encoding="utf-8"))
    for iso_u, want_name in expected_the.items():
        iso = iso_u.lower()
        got_name = (manifest.get("countries", {}).get(iso) or {}).get("name")
        if got_name != want_name:
            errs.append(f"{iso}: manifest name {got_name!r} != {want_name!r}")
            continue
        html_short = (ROOT / f"countries/{iso}/index.html").read_text(encoding="utf-8")
        if f'<h1 class="left">{want_name}</h1>' not in html_short:
            errs.append(f"{iso}: <h1> is not bare {want_name!r}")
        if f"about the {want_name}" not in html_short:
            errs.append(f"{iso}: missing 'about the {want_name}' in short sheet")
        if f"Sort the {want_name} against four others" not in html_short:
            errs.append(f"{iso}: missing 'Sort the {want_name} against four others' in short sheet")
    for iso_u, want_name in expected_without_the.items():
        iso = iso_u.lower()
        got_name = (manifest.get("countries", {}).get(iso) or {}).get("name")
        if got_name != want_name:
            errs.append(f"{iso}: manifest name {got_name!r} != {want_name!r}")
            continue
        html_short = (ROOT / f"countries/{iso}/index.html").read_text(encoding="utf-8")
        if f"about the {want_name}" in html_short or f"Sort the {want_name} " in html_short:
            errs.append(f"{iso}: roster name {want_name!r} should not take 'the'")
    va_short = (ROOT / "countries/va/index.html").read_text(encoding="utf-8")
    if '<h1 class="left">Vatican City</h1>' not in va_short:
        errs.append("va: <h1> is not 'Vatican City'")
    it_short = (ROOT / "countries/it/index.html").read_text(encoding="utf-8")
    if "Vatican City" not in it_short or "Holy See" in it_short:
        errs.append("it: borders should list 'Vatican City' rather than 'Holy See'")
    ok = not errs
    extra = "" if ok else f"  <- {errs[:3]!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'green' if ok else 'red  '} 18.6b: COUNTRIES_WITH_THE lists all 15 roster 'the' countries and skips CD/CG/CZ/FM/VA{extra}")
    if not ok:
        failures.append("sheet186: 18.6b COUNTRIES_WITH_THE list")


_check_countries_with_the_list()


def _drop_roster_country_from_site(root: pathlib.Path, iso: str, drop_roster: bool = False) -> None:
    def _mut(d: dict) -> None:
        d["countries_list"] = [c for c in d["countries_list"] if c != iso]
        if drop_roster:
            d["roster_countries"] = [c for c in d["roster_countries"] if c != iso]
        d["countries"].pop(iso, None)

    _mutate_manifest(root, _mut)
    shutil.rmtree(root / f"countries/{iso}")


sheet_guard_case(
    "18.6b: roster country missing from website set in manifest goes red",
    True,
    lambda r: _drop_roster_country_from_site(r, "va", drop_roster=False),
    must_match="roster country/countries missing from website set: ['va']",
)
sheet_guard_case(
    "18.6b: roster country dropped from both manifest lists vs facts.json (195) goes red",
    True,
    lambda r: _drop_roster_country_from_site(r, "va", drop_roster=True),
    must_match="website set has 194 countries != src/facts.json countries (195)",
)
sheet_guard_case(
    "18.6b: missing flag SVG for a roster country goes red",
    True,
    lambda r: (r / "images/flags/va.svg").unlink(),
    must_match="images/flags/: missing flag SVG(s) for ['va']",
    copy_assets=True,
)
sheet_guard_case(
    "18.6b: empty section heading injected onto country sheet goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        '<div class="a-fcols">',
        '<div class="a-fcols"><section class="a-fs" id="sec-empty"><h2 class="left">Empty</h2></section>',
    ),
    must_match="empty section heading 'Empty'",
)
sheet_guard_case(
    "18.6b: 'null' literal injected into visible text goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        "<span>Region</span><b>Europe</b>",
        "<span>Region</span><b>null</b>",
    ),
    must_match="contains forbidden literal 'null'",
)
sheet_guard_case(
    "18.6b: 'NaN' literal injected into visible text goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        "<span>Region</span><b>Europe</b>",
        "<span>Region</span><b>NaN</b>",
    ),
    must_match="contains forbidden literal 'NaN'",
)
sheet_guard_case(
    "18.6b: 'undefined' literal injected into visible text goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        "<span>Region</span><b>Europe</b>",
        "<span>Region</span><b>undefined</b>",
    ),
    must_match="contains forbidden literal 'undefined'",
)


sheet_guard_case(
    "18.6b: stray 'None' literal injected into visible text goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        "<span>Region</span><b>Europe</b>",
        "<span>Region</span><b>None</b>",
    ),
    must_match="contains stray 'None' literal",
)


def _break_fact_url_to_span(root: pathlib.Path) -> None:
    """Replace one fact link with unlinked <span class='a-f-s'> and empty its manifest url."""
    _break_first_source_link(root, span=True)



sheet_guard_case(
    "18.6b: empty fact URL rendered as unlinked <span class='a-f-s'> goes red",
    True,
    _break_fact_url_to_span,
    must_match="source link has empty URL",
)
sheet_guard_case(
    "18.6b: empty href='' on fact source link goes red",
    True,
    _break_first_source_link,
    must_match="source link has empty URL",
)
sheet_guard_case(
    "a1: Congo (DRC) on CD page without full form first goes red",
    True,
    lambda r: edit(
        r,
        "countries/cd/index.html",
        '<h1 class="left">Democratic Republic of the Congo (DRC)</h1>',
        '<h1 class="left">Congo (DRC)</h1>',
    ),
    must_match="abbreviation 'DRC' appears before its full form 'Democratic Republic of the Congo'",
)
sheet_guard_case(
    "a1: Congo (DRC) in ML mini-board without full form first goes red",
    True,
    lambda r: edit(
        r,
        "countries/ml/index.html",
        '<span class="bname">Democratic Republic of the Congo (DRC)</span>',
        '<span class="bname">Congo (DRC)</span>',
    ),
    must_match="abbreviation 'DRC' appears before its full form 'Democratic Republic of the Congo'",
)
sheet_guard_case(
    "a1: Congo (DRC) in AO borders without full form first goes red",
    True,
    lambda r: edit(
        r,
        "countries/ao/index.html",
        "Democratic Republic of the Congo (DRC), Congo",
        "Congo (DRC), Congo",
    ),
    must_match="abbreviation 'DRC' appears before its full form 'Democratic Republic of the Congo'",
)
sheet_guard_case(
    "a2: mini-board value with float noise (> 2 decimals) goes red",
    True,
    lambda r: edit(
        r,
        "countries/am/index.html",
        '<b class="a-mb-v">65.8%</b>',
        '<b class="a-mb-v">65.833490%</b>',
    ),
    must_match="!= dataset value",
)
sheet_guard_case(
    "c: removing map toggle checkbox goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        '<input type="checkbox" class="map-in" id="map-view" aria-label="Switch between close-up map and world map of Vatican City">',
        "",
    ),
    must_match="expected 1 map view toggle checkbox (.map-in), found 0",
)
sheet_guard_case(
    "c: removing map toggle aria-label goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        ' aria-label="Switch between close-up map and world map of Vatican City"',
        "",
    ),
    must_match="map view toggle checkbox (.map-in) is missing aria-label",
)
sheet_guard_case(
    "c: removing world map SVG goes red",
    True,
    lambda r: write_safe(
        r / "countries/va/index.html",
        re.sub(
            r'<span class="map-frame map-world">.*?</span>',
            '<span class="map-frame map-world"></span>',
            (r / "countries/va/index.html").read_text(encoding="utf-8"),
            count=1,
            flags=re.S,
        ),
    ),
    must_match="map view is missing world SVG (.map-world)",
)
sheet_guard_case(
    "c: changing close-up map hint goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        build_sheets.MAP_HINT_LOCAL,
        "Click to zoom out",
    ),
    must_match="close-up map hint 'Click to zoom out'",
)
sheet_guard_case(
    "c: changing world map hint goes red",
    True,
    lambda r: edit(
        r,
        "countries/va/index.html",
        build_sheets.MAP_HINT_WORLD,
        "Click to zoom in",
    ),
    must_match="world map hint 'Click to zoom in'",
)


def _make_edge_bundle() -> dict:
    """Minimal in-memory game bundle for build-time edge-case tests (never reads pre-built HTML)."""
    def _ver(src: str = "World Bank WDI", url: str = "https://data.worldbank.org/indicator/TEST") -> dict:
        return {"declared_source": src, "vintage": "2023", "source_url": url}

    return {
        "dataset": {
            "version": "dataset-v1-edge",
            "axes": {
                "time_zone_count": {i: {"sort_value": 1, "verification": _ver("IANA Time Zone Database 2026a")} for i in ("XX", "YY")},
                "land_area_km2": {
                    "XX": {"sort_value": 100.0, "verification": _ver()},
                    "YY": {"sort_value": 200.0, "verification": _ver()},
                },
                "population": {
                    "XX": {"sort_value": 50000.0, "verification": _ver()},
                    "YY": {"sort_value": 90000.0, "verification": _ver()},
                },
                "highest_point_m": {
                    "YY": {"sort_value": 1500.0, "verification": _ver("CIA World Factbook 2024", "https://example.org/elev")},
                },
                "gdp_growth_pct": {
                    "YY": {"sort_value": 4.2, "verification": _ver()},
                },
                "football_matches_all_time": {
                    "YY": {"sort_value": 120.0, "verification": _ver("Men's international football results", "https://github.com/martj42/international_results")},
                },
            },
            "facets": {"continent": {"XX": "Oceania", "YY": "Europe"}},
            "attributes": {
                "capital_lat": {"YY": 48.0},
                "capital_lon": {"YY": 11.0},
            },
            "field_sets": {
                "land_neighbours": {"XX": [], "YY": ["CD"]},
                "time_zones": {"XX": ["UTC+12"], "YY": ["UTC+1"]},
            },
        },
        "version": "dataset-v1-edge",
        "vnum": 1,
        "vdate": "22 November 2026",
        "roster": {
            "XX": {"name": "Islandia"},
            "YY": {"name": "Mainlandia"},
            "CD": {"name": "Congo (DRC)"},
        },
        "policy": {
            "land_area_km2": "allowed",
            "population": "allowed",
            "highest_point_m": "allowed",
            "gdp_growth_pct": "allowed",
            "football_matches_all_time": "allowed",
        },
        "allowlist": [],
        "geo": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"ISO_A2_EH": "XX", "NAME": "Islandia", "TYPE": "Sovereign country"},
                    "geometry": {"type": "Polygon", "coordinates": [[[10.0, 10.0], [14.0, 10.0], [14.0, 14.0], [10.0, 14.0], [10.0, 10.0]]]},
                },
                {
                    "type": "Feature",
                    "properties": {"ISO_A2_EH": "YY", "NAME": "Mainlandia", "TYPE": "Sovereign country"},
                    "geometry": {"type": "Polygon", "coordinates": [[[8.0, 46.0], [14.0, 46.0], [14.0, 50.0], [8.0, 50.0], [8.0, 46.0]]]},
                },
            ],
        },
        "capitals": {"XX": "", "YY": "Maincity"},
        "arb": {
            "axLand": "Land area (km²)",
            "axPop": "Population (people)",
            "axHigh": "Highest point (m)",
            "axGdp": "GDP growth (annual %)",
            "axFoot": "Football matches ()",
        },
        "axis_keys": {
            "land_area_km2": "axLand",
            "population": "axPop",
            "highest_point_m": "axHigh",
            "gdp_growth_pct": "axGdp",
            "football_matches_all_time": "axFoot",
        },
        "published_axes": [
            "football_matches_all_time", "gdp_growth_pct", "highest_point_m", "land_area_km2", "population",
        ],
        "deny_list": {},
    }


@_solo_case("sheet186: 18.6b build-time data-gap edge cases")
def _check_build_time_data_gap_edge_cases() -> None:
    """Build-time tests (not on-disk) for empty-section omission, missing capital, and 'None (island)'."""
    bundle = _make_edge_bundle()
    errs: list[str] = []

    short_html, _entry, _flags, _cname = build_sheets.render_sheet(
        bundle, "xx", ROOT, layout="short", full_fact_count=2,
    )
    parsed = build_sheets._parse_sheet_html(short_html)

    # 1. Empty sections omitted at build time (work, play, land have no data for XX)
    for empty_heading in ("Land and height", "Food, power and travel", "Football and chess"):
        if empty_heading in short_html:
            errs.append(f"short_html did not omit empty section {empty_heading!r}")
    lit_errs = build_sheets._check_no_empty_sections_or_bad_literals("xx/index.html", parsed)
    if lit_errs:
        errs.append(f"short_html failed literal/section guard: {lit_errs!r}")

    # Direct guard on compute_sheet_expectation's `if not axs: continue`
    orig_ssf = build_sheets.short_sections_for
    try:
        build_sheets.short_sections_for = lambda sel: orig_ssf(sel) + [("empty_sec", "Empty Section", [])]
        spec_empty = build_sheets.compute_sheet_expectation(bundle, "xx", layout="short")
        if any(s["key"] == "empty_sec" for s in spec_empty["sections"]):
            errs.append("compute_sheet_expectation failed to skip section with empty axs")
    finally:
        build_sheets.short_sections_for = orig_ssf

    # Direct guard on render_sheet's `if not sec["cards"]: continue`
    orig_cse = build_sheets.compute_sheet_expectation
    try:
        def _cse_with_empty(*args, **kwargs):
            sp = orig_cse(*args, **kwargs)
            sp["sections"] = list(sp["sections"]) + [{"key": "empty_render", "title": "Empty Render", "notes": [], "cards": []}]
            return sp
        build_sheets.compute_sheet_expectation = _cse_with_empty
        html_empty_card, _, _, _ = build_sheets.render_sheet(bundle, "xx", ROOT, layout="short", full_fact_count=2)
        if "Empty Render" in html_empty_card:
            errs.append("render_sheet failed to skip section with empty cards")
    finally:
        build_sheets.compute_sheet_expectation = orig_cse

    # 2. Missing capital omitted cleanly (no Capital row, no capital dot, no stray None)
    if "<span>Capital</span>" in short_html:
        errs.append("missing capital still rendered Capital metadata row")
    if 'r="4"' in short_html:
        errs.append("missing capital still rendered capital dot on map")
    if "showing None" in short_html:
        errs.append("missing capital leaked 'None' into map aria-label")

    # 3. Island border fallback renders "None (island)" and passes stray-None guard
    if "<span>Borders</span><b>None (island)</b>" not in short_html:
        errs.append("island country missing 'None (island)' borders fallback")

    ok = not errs
    extra = "" if ok else f"  <- {errs!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'green' if ok else 'red  '} 18.6b build-time: empty-section omission, missing capital, None (island){extra}")
    if not ok:
        failures.append("sheet186: 18.6b build-time data-gap edge cases")


_check_build_time_data_gap_edge_cases()


@_solo_case("sheet186: 18.6b antimeridian & microstate map tests")
def _check_antimeridian_and_microstate_maps() -> None:
    """Build-time tests for FJ/KI antimeridian frames, microstate tol_in=0.0 fallback + r='7' ring, and world map pin."""
    errs: list[str] = []

    def _local_and_world_svgs(map_html: str) -> tuple[str, str]:
        m_loc = re.search(r'<span class="map-frame map-local">(<svg.*?</svg>)</span>', map_html, re.S)
        m_wld = re.search(r'<span class="map-frame map-world">(<svg.*?</svg>)</span>', map_html, re.S)
        return (m_loc.group(1) if m_loc else "", m_wld.group(1) if m_wld else "")

    def _target_path_d(svg: str) -> str:
        m = re.search(r'<path d="([^"]*)" style="fill:var\(--map-pt\);stroke:var\(--map-pt\)', svg)
        return m.group(1) if m else ""

    # 1. Antimeridian frames: FJ and KI with polygons on BOTH sides of 180°
    for iso, name, cap, clat, clon, polys in (
        (
            "FJ", "Fiji", "Suva", -18.14, 178.44,
            [
                [[[177.5, -18.5], [179.0, -18.5], [179.0, -17.0], [177.5, -17.0], [177.5, -18.5]]],
                [[[-179.5, -17.0], [-178.5, -17.0], [-178.5, -16.0], [-179.5, -16.0], [-179.5, -17.0]]],
            ],
        ),
        (
            "KI", "Kiribati", "Tarawa", 1.33, 173.0,
            [
                [[[172.5, 1.0], [174.0, 1.0], [174.0, 2.0], [172.5, 2.0], [172.5, 1.0]]],
                [[[-157.8, 1.5], [-156.8, 1.5], [-156.8, 2.4], [-157.8, 2.4], [-157.8, 1.5]]],
            ],
        ),
    ):
        geo = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"ISO_A2_EH": iso, "NAME": name, "TYPE": "Sovereign country"},
                "geometry": {"type": "MultiPolygon", "coordinates": polys},
            }],
        }
        mhtml = build_sheets.render_locator_map(iso, name, cap, clat, clon, geo)
        loc_svg, wld_svg = _local_and_world_svgs(mhtml)
        td = _target_path_d(loc_svg)
        subpaths = [p for p in td.split("Z") if p.strip()]
        if len(subpaths) != 2:
            errs.append(f"{iso}: expected 2 antimeridian target subpaths in close-up SVG, got {len(subpaths)} (d={td[:80]!r})")
        else:
            for sp in subpaths:
                xs = [float(x) for x, _y in re.findall(r"[ML](-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)", sp)]
                if not xs or min(xs) < 0.0 or max(xs) > 560.0:
                    errs.append(f"{iso}: antimeridian subpath out of frame [0, 560]: {xs[:4]!r}")
                for a, b in zip(xs, xs[1:]):
                    if abs(b - a) > 250.0:
                        errs.append(f"{iso}: antimeridian wrap jump {a} -> {b}")
        if 'r="9"' not in wld_svg or 'r="3"' not in wld_svg:
            errs.append(f"{iso}: world SVG missing locator ring/pin")

    # 2. Microstate tol_in=0.0 fallback and r="7" locator ring
    micro_geo = {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {"ISO_A2_EH": "VA", "NAME": "Vatican City", "TYPE": "Sovereign country"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[12.450, 41.900], [12.458, 41.900], [12.458, 41.906], [12.450, 41.906], [12.450, 41.900]]],
            },
        }],
    }
    va_html = build_sheets.render_locator_map("VA", "Vatican City", "Vatican City", 41.9029, 12.4534, micro_geo)
    va_loc, va_wld = _local_and_world_svgs(va_html)
    va_td = _target_path_d(va_loc)
    if not (va_td.startswith("M") and va_td.endswith("Z")):
        errs.append(f"VA microstate: tol_in=0.0 fallback did not emit target path (got {va_td!r})")
    if 'r="7"' not in va_loc:
        errs.append("VA microstate: close-up SVG missing r='7' locator ring")
    if 'r="9"' not in va_wld or 'r="3"' not in va_wld:
        errs.append("VA microstate: world SVG missing locator ring/pin")

    # Normal-sized country must NOT get the close-up microstate r="7" ring
    normal_geo = {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {"ISO_A2_EH": "ZZ", "NAME": "Bigland", "TYPE": "Sovereign country"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[10.0, 40.0], [16.0, 40.0], [16.0, 45.0], [10.0, 45.0], [10.0, 40.0]]],
            },
        }],
    }
    zz_loc, _ = _local_and_world_svgs(build_sheets.render_locator_map("ZZ", "Bigland", "Bigcity", 42.5, 13.0, normal_geo))
    if 'r="7"' in zz_loc:
        errs.append("normal-sized country unexpectedly rendered close-up r='7' microstate ring")

    # 3. Minor 1: world-map locator ring must not be clipped at any map edge (date line or poles)
    def _check_world_ring_in_bounds(tag: str, wld_svg: str) -> None:
        m_vb = re.search(r'viewBox="0 0 (\d+(?:\.\d+)?) (\d+(?:\.\d+)?)"', wld_svg)
        if not m_vb:
            errs.append(f"{tag}: world SVG missing viewBox")
            return
        vw, vh = float(m_vb.group(1)), float(m_vb.group(2))
        m_ring = re.search(
            r'<circle cx="(-?\d+(?:\.\d+)?)" cy="(-?\d+(?:\.\d+)?)" r="(\d+(?:\.\d+)?)"[^>]*stroke-width:(\d+(?:\.\d+)?)',
            wld_svg,
        )
        if not m_ring:
            errs.append(f"{tag}: world SVG missing locator ring circle")
            return
        cx, cy, r, sw = (float(m_ring.group(i)) for i in range(1, 5))
        outer = r + sw / 2.0
        if cx - outer < 0.0 or cx + outer > vw or cy - outer < 0.0 or cy + outer > vh:
            errs.append(
                f"{tag}: world locator ring clipped (cx={cx}, cy={cy}, outer={outer:.1f}, viewBox=0 0 {vw:.0f} {vh:.0f})"
            )

    for iso_e, name_e, lon_e, lat_e in (
        ("TV", "Tuvalu", 179.2, -8.5),
        ("WS", "EdgeWest", -179.5, -13.8),
        ("NO", "EdgeNorth", 20.0, 84.5),
        ("CL", "EdgeSouth", -70.0, -59.5),
    ):
        edge_geo = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"ISO_A2_EH": iso_e, "NAME": name_e, "TYPE": "Sovereign country"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[lon_e - 0.1, lat_e - 0.1], [lon_e + 0.1, lat_e - 0.1], [lon_e + 0.1, lat_e + 0.1], [lon_e - 0.1, lat_e + 0.1], [lon_e - 0.1, lat_e - 0.1]]],
                },
            }],
        }
        _, e_wld = _local_and_world_svgs(build_sheets.render_locator_map(iso_e, name_e, None, None, None, edge_geo))
        _check_world_ring_in_bounds(f"{iso_e} ({lon_e},{lat_e})", e_wld)

    tv_short = (ROOT / "countries/tv/index.html").read_text(encoding="utf-8")
    _, tv_wld_built = _local_and_world_svgs(tv_short)
    _check_world_ring_in_bounds("built tv/index.html", tv_wld_built)

    ok = not errs
    extra = "" if ok else f"  <- {errs!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'green' if ok else 'red  '} 18.6b build-time: antimeridian frames (FJ, KI), microstate tol_in=0.0 + r=7 ring, world pin & edge bounds{extra}")
    if not ok:
        failures.append("sheet186: 18.6b antimeridian & microstate map tests")


_check_antimeridian_and_microstate_maps()


def _map_svgs(text: str) -> dict[str, str]:
    return {view: re.search(
        rf'<span class="map-frame map-{view}">(<svg.*?</svg>)</span>', text, re.S,
    ).group(1) for view in ("local", "world")}


def _map_path(svg: str, layer: str) -> str:
    return re.search(
        rf'<path d="([^"]*)" style="fill:var\(--map-{layer}\);', svg,
    ).group(1)


def _svg_land_contains(d: str, x: float, y: float) -> bool:
    """Independent ray casting of the emitted absolute/relative SVG rings."""
    for subpath in re.findall(r'M[^Mm]*?[zZ]', d):
        tokens = re.findall(r'[MLlZz]|-?\d+(?:\.\d+)?', subpath)
        ring, mode, i = [], "M", 0
        while i < len(tokens):
            if tokens[i] in {"M", "L", "l", "Z", "z"}:
                mode = tokens[i]
                i += 1
                continue
            px, py = float(tokens[i]), float(tokens[i + 1])
            if mode == "l":
                px, py = px + ring[-1][0], py + ring[-1][1]
            ring.append((px, py))
            i += 2
        inside = False
        for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
        if inside:
            return True
    return False


# Geographic frames from the game's corrected 50m inputs at 4134dbb6.
# These are test expectations, not an alternative implementation of its rule.
UN_MAP_FRAMES = {
    "UA": (12.103823631900573, 50.15633236809943, 41.5995099, 55.1416521),
    "RU": (14.0, 196.0, 38.0, 80.5),
    "CY": (28.758966669913995, 38.09806533008601, 33.06958, 37.162061),
    "SO": (24.38555263302518, 67.96913436697481, -6.48296305, 16.77134205),
    "MA": (-22.545045483050764, 8.311579310786971, 24.768800923573, 38.81875729478988),
}
UN_MAP_POINTS = (
    ("Simferopol", 34.1024, 44.9521, "UA"),
    ("Sevastopol", 33.5224, 44.6167, "UA"),
    ("Kyrenia", 33.3167, 35.34, "CY"),
    ("Hargeisa", 44.065, 9.56, "SO"),
    ("Laayoune", -13.2033, 27.1536, None),
    ("Dakhla", -15.958, 23.714, None),
)


def _map_point(svg: str, view: str, iso: str, lon: float, lat: float) -> tuple[float, float]:
    if view == "world":
        return 12 + (lon + 180) * 536 / 360, 12 + (85 - lat) * 256 / 145
    _, _, width, height = map(float, re.search(r'viewBox="([^"]+)"', svg).group(1).split())
    lon0, lon1, lat0, lat1 = UN_MAP_FRAMES[iso]
    return (lon - lon0) * width / (lon1 - lon0), (lat1 - lat) * height / (lat1 - lat0)


@_solo_case("sheet186: UN built map points and Western Sahara base land")
def _check_un_built_map_points() -> None:
    errors = []
    for lang in ["en", *site_i18n.published(ROOT)]:
        for iso in UN_MAP_FRAMES:
            for layout in ("", "all/"):
                rel = f"{site_i18n.folder(lang)}countries/{iso.lower()}/{layout}index.html"
                for view, svg in _map_svgs((ROOT / rel).read_text()).items():
                    target, land = _map_path(svg, "pt"), _map_path(svg, "land")
                    for name, lon, lat, owner in UN_MAP_POINTS:
                        point = _map_point(svg, view, iso, lon, lat)
                        expected = owner == iso
                        if _svg_land_contains(target, *point) != expected:
                            errors.append(f"{rel} {view}: {name} {'outside' if expected else 'inside'} {iso}")
                        # The removed Moroccan land must remain visible as base land
                        # in its local frame as well as on every world map.
                        if owner is None and (iso == "MA" or view == "world"):
                            if not _svg_land_contains(land, *point):
                                errors.append(f"{rel} {view}: {name} missing from base land")
    if errors:
        raise AssertionError("; ".join(errors))
    print("ok   UN map points: all languages, both layouts and views; Western Sahara remains base land")


_check_un_built_map_points()


@_solo_case("sheet186: UN preserves other 190 countries including IL and SY")
def _check_un_unchanged_country_outlines() -> None:
    import hashlib
    expected = json.loads((HERE / "fixtures/un_unchanged_outlines.json").read_text())
    roster = set(json.loads((ROOT / build_sheets.MANIFEST_FILE).read_text())["countries"])
    assert set(expected) == {iso.upper() for iso in roster} - set(UN_MAP_FRAMES)
    for lang in ["en", *site_i18n.published(ROOT)]:
        for iso, digest in expected.items():
            for layout in ("", "all/"):
                rel = f"{site_i18n.folder(lang)}countries/{iso.lower()}/{layout}index.html"
                parts = []
                for svg in _map_svgs((ROOT / rel).read_text()).values():
                    parts.append([
                        re.search(r'viewBox="([^"]+)"', svg).group(1),
                        _map_path(svg, "pt"), re.findall(r'<circle[^>]*>', svg),
                    ])
                actual = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
                assert actual == digest, f"{rel}: own outline, frame or marker changed"
    print("ok   190 unchanged own outlines, frames and markers, including IL/SY; all languages/layouts")


_check_un_unchanged_country_outlines()


@_solo_case("sheet186: UN shared map loader uses one ref and refuses missing API or changed input")
def _check_un_map_loader() -> None:
    from unittest.mock import patch
    tools = "pipeline/sources/_tools/"
    geometry = "pipeline/sources/geometry/"
    rule_path = tools + "western_sahara.py"
    paths = {
        rule_path: (
            "import json, polyclip\nfrom pathlib import Path\n"
            "def load_corrected():\n"
            "    root = Path(__file__).resolve().parent.parent / 'geometry'\n"
            "    raw = json.loads((root / 'ne_50m_admin_0_countries.geojson').read_text())\n"
            "    assert raw == {'raw': True}, 'changed input'\n"
            "    assert (root / 'ne_10m_admin_0_countries_deu.morocco_western_sahara.geojson').read_text() == 'extract'\n"
            "    return {'corrected': polyclip.SENTINEL, 'territory': True}\n"
        ),
        tools + "polyclip.py": "SENTINEL = 'same-ref-helper'\n",
        geometry + "ne_50m_admin_0_countries.geojson": '{"raw": true}',
        geometry + "ne_10m_admin_0_countries_deu.morocco_western_sahara.geojson": "extract",
    }
    game, ref = pathlib.Path("unused-fixture"), "pinned-map-ref"
    original_path, original_helper = sys.path[:], sys.modules.get("polyclip")
    calls = []

    def show(g, r, path):
        assert (g, r) == (game, ref), "map input read from another ref"
        calls.append(path)
        return paths.get(path)

    with patch.object(build_sheets, "game_show", show):
        assert build_sheets.load_game_geometry(game, ref) == {
            "corrected": "same-ref-helper", "territory": True,
        }
        assert set(calls) == set(paths)
        assert sys.path == original_path and sys.modules.get("polyclip") is original_helper
        for path, replacement, message in (
            (rule_path, None, "cannot read shared map rule/input"),
            (rule_path, "def substitute(features): return features, []\n", "lacks load_corrected()"),
            (geometry + "ne_50m_admin_0_countries.geojson", '{}', "changed input"),
            (geometry + "ne_10m_admin_0_countries_deu.morocco_western_sahara.geojson", None,
             "cannot read shared map rule/input"),
        ):
            old = paths[path]
            paths[path] = replacement
            try:
                try:
                    build_sheets.load_game_geometry(game, ref)
                except build_sheets.SheetError as exc:
                    assert message in str(exc), str(exc)
                else:
                    raise AssertionError(f"shared map loader accepted {message}")
            finally:
                paths[path] = old
            assert sys.path == original_path and sys.modules.get("polyclip") is original_helper
    print("ok   shared map API, same-ref inputs/helper, territory output, refusals and import isolation")


_check_un_map_loader()


@_solo_case("sheet186: r2-major2 map toggle stable height")
def _check_map_toggle_stable_height() -> None:
    """Major 2: tapping the map must reserve the same height for both views in CSS (no display:none jump)."""
    errs: list[str] = []
    css = (ROOT / "style.css").read_text(encoding="utf-8")
    rules = build_sheets._iter_css_rules(re.sub(r"/\*.*?\*/", "", css, flags=re.S))
    by_sel: dict[str, dict[str, str]] = {}
    for sel, body in rules:
        decls = by_sel.setdefault(sel, {})
        for part in body.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                decls[k.strip().lower()] = v.strip().lower()

    map_btn = by_sel.get(".map-btn", {})
    if map_btn.get("display") != "grid":
        errs.append(f".map-btn must use display: grid to stack both map views in one box (got {map_btn.get('display')!r})")
    if ".map-frame" not in by_sel or by_sel[".map-frame"].get("grid-area") != "1 / 1":
        errs.append(".map-frame must share grid-area: 1 / 1 so both map views reserve the same height")
    if ".map-hint" not in by_sel or by_sel[".map-hint"].get("grid-area") != "2 / 1":
        errs.append(".map-hint must share grid-area: 2 / 1 so toggling hints cannot shift captions")
    for sel, decls in by_sel.items():
        if any(tok in sel for tok in (".map-world", ".map-local", ".map-hint-world", ".map-hint-local")):
            if decls.get("display") == "none":
                errs.append(f"{sel} uses display: none (collapses height and causes layout shift on tap)")

    ok = not errs
    extra = "" if ok else f"  <- {errs!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'green' if ok else 'red  '} r2-major2: CSS reserves stable height across both map views (no display:none shift){extra}")
    if not ok:
        failures.append("sheet186: r2-major2 map toggle stable height")


_check_map_toggle_stable_height()


@_solo_case("sheet186: a1/a2 build-time checks")
def _check_board_float_noise_and_drc_build() -> None:
    """The game ranks full stored values; localization must never invent ties."""
    errs: list[str] = []
    exp = build_sheets.AbbrevExpander()
    if exp.expand("Congo (DRC)") != "Democratic Republic of the Congo (DRC)" or exp.expand("Congo (DRC)") != "Congo (DRC)":
        errs.append("first-sight DRC expansion differs")
    values, ranks = build_sheets.format_board_values(
        [(8, "CD", 8.533490), (9, "AM", 8.300000), (10, "TJ", 8.299999)], "% a year")
    if values != ["8.533490%", "8.300000%", "8.299999%"] or ranks != [8, 9, 10]:
        errs.append(f"distinct source values collapsed: {values!r}, {ranks!r}")
    values, ranks = build_sheets.format_board_values(
        [(1, "CF", 105.178), (2, "NE", 98.164), (3, "MC", 98.159)], "")
    if values != ["105.178", "98.164", "98.159"] or ranks != [1, 2, 3]:
        errs.append(f"source precision/ranks differ: {values!r}, {ranks!r}")
    values, ranks = build_sheets.format_board_values(
        [(1, "LV", 53.68), (1, "AM", 53.68), (3, "RU", 53.57)], "%")
    if ranks != [1, 1, 3] or values[0] != values[1]:
        errs.append(f"equal stored values did not tie: {values!r}, {ranks!r}")
    verification = {"declared_source": "World Bank WDI", "vintage": "2023", "source_url": "https://data.worldbank.org/indicator/SP.POP.DPND"}
    bundle = {"dataset": {"axes": {"age_dependency_ratio": {
        i: {"sort_value": v, "verification": verification}
        for i,v in [("CF",105.178),("NE",98.164),("MC",98.159)]}}},
        "policy": {"age_dependency_ratio":"allowed"}, "deny_list": {},
        "arb": {"label":"Dependants per 100 people 15-64 ()"},
        "axis_keys": {"age_dependency_ratio":"label"}, "published_axes":["age_dependency_ratio"]}
    if build_sheets.compute_axis_facts(bundle,"NE")["age_dependency_ratio"]["rank_txt"] != "2nd of 3":
        errs.append("NE fact rank differs from raw source order")
    if build_sheets.compute_axis_facts(bundle,"MC")["age_dependency_ratio"]["rank_txt"] != "3rd of 3":
        errs.append("MC fact rank differs from raw source order")
    print(f"{'FAIL' if errs else 'ok  '} sheet186 source values keep exact ranks and sufficient board precision {errs or ''}")
    if errs: failures.extend(errs)


_check_board_float_noise_and_drc_build()

FIXTURE_COUNTRIES: tuple[str, ...] = (
    "au", "br", "ca", "ch", "cn", "de", "eg", "fr", "gb", "il",
    "in", "it", "jp", "mx", "nl", "ru", "tr", "ua", "us", "za",
)


def _write_fixture_map_api(write) -> None:
    """Minimal API for synthetic square-country fixtures; no real map policy."""
    write("pipeline/sources/_tools/western_sahara.py", (
        "import json\nfrom pathlib import Path\n"
        "def load_corrected():\n"
        "    return json.loads((Path(__file__).resolve().parent.parent / 'geometry' / "
        "'ne_50m_admin_0_countries.geojson').read_text())\n"
    ))
    write("pipeline/sources/_tools/polyclip.py", "# synthetic fixture helper\n")
    write("pipeline/sources/geometry/ne_10m_admin_0_countries_deu.morocco_western_sahara.geojson", "{}")


def _make_fixture_game_repo(
    game_countries: list[str] | None,
    pop_policy: str | None = "allowed",
    roster_list: tuple[str, ...] = FIXTURE_COUNTRIES,
    empty_url_iso: str | None = None,
    parked_axes: tuple[str, ...] = (),
    gate: str | None = "raise SystemExit(0)\n",
) -> pathlib.Path:
    """Create a minimal git game repo that exercises real build_sheets.build() and check_game()."""
    g = pathlib.Path(tempfile.mkdtemp(prefix="sg-s186-game-"))
    isos_u = [c.upper() for c in roster_list]
    roster = {
        "countries": {
            iso: {"name": f"Testland {i + 1}"}
            for i, iso in enumerate(isos_u)
        }
    }

    axes_spec = [
        ("land_area_km2", "Land area (km²)", "axisLandArea", 10000.0, "World Bank WDI"),
        ("population", "Population (people)", "axisPopulation", 5000000.0, "World Bank WDI"),
        ("median_age", "Median age (years)", "axisMedianAge", 30.0, "UN World Population Prospects 2024"),
        ("life_expectancy", "Life expectancy (years)", "axisLifeExp", 75.0, "UN World Population Prospects 2024"),
        ("wine_lpc", "Wine (litres)", "axisWine", 5.0, "World Bank WDI"),
        ("time_zone_count", _TZ_LABEL, "sortAxisTimeZonesUnits", 1, "IANA Time Zone Database 2026a"),
    ]
    ds_axes: dict[str, dict] = {}
    for ax_idx, (ax, _lbl, _key, base, src_decl) in enumerate(axes_spec):
        ds_axes[ax] = {
            iso: {
                "sort_value": 1 if ax == "time_zone_count" else round(base + (i + 1) * (10.0 if ax_idx < 2 else 0.5), 2),
                "verification": {
                    "declared_source": src_decl,
                    "vintage": "2023",
                    "source_url": "" if (empty_url_iso is not None and iso == empty_url_iso and ax == "population") else "https://data.worldbank.org/indicator/TEST",
                },
            }
            for i, iso in enumerate(isos_u)
        }
    dataset = {
        "version": "dataset-v1-fixture",
        "axes": ds_axes,
        "facets": {"continent": {iso: "Europe" for iso in isos_u}},
        "attributes": {
            "capital_lat": {iso: 10.0 for iso in isos_u},
            "capital_lon": {iso: 10.0 for iso in isos_u},
        },
        "field_sets": {
            "land_neighbours": {iso: [] for iso in isos_u},
            "time_zones": {iso: ["UTC"] for iso in isos_u},
        },
    }
    geo = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"ISO_A2_EH": iso, "NAME": f"Testland {i + 1}", "TYPE": "Sovereign country"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[8.0, 8.0], [12.0, 8.0], [12.0, 12.0], [8.0, 12.0], [8.0, 8.0]]],
                },
            }
            for i, iso in enumerate(isos_u)
        ],
    }

    def _write(rel: str, content: str) -> None:
        fp = g / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")

    _write("pipeline/content/dataset.json", json.dumps(dataset))
    if gate is not None:
        _write("scripts/accuracy_gate.py", gate)
    for ax in ds_axes:
        _write(f"pipeline/accuracy/specs/{ax}.json", json.dumps({"publisher": {}}))
    _write("pipeline/content/version-log.json", json.dumps([{"version": "dataset-v1-fixture", "at": "2026-11-22"}]))
    _write("pipeline/roster/countries.json", json.dumps(roster))
    axes_yaml_lines = ["axes:"]
    for ax, _lbl, _key, _base, _src in axes_spec:
        axes_yaml_lines.append(f"  {ax}:")
        if ax == "wine_lpc":
            axes_yaml_lines.append("    web_republish: forbidden")
        elif ax == "population":
            if pop_policy is not None:
                axes_yaml_lines.append(f"    web_republish: {pop_policy}")
        else:
            axes_yaml_lines.append("    web_republish: allowed")
    for pax in parked_axes:
        axes_yaml_lines.append(f"  {pax}:")
        axes_yaml_lines.append("    parked: true")
        axes_yaml_lines.append("    web_republish: allowed")
    _write("pipeline/axes.yaml", "\n".join(axes_yaml_lines) + "\n")
    _write("pipeline/fields.yaml", "fields:\n")
    _write("pipeline/fact_consistency_allowlist.yaml", "entries:\n")
    _write("pipeline/sources/geometry/ne_50m_admin_0_countries.geojson", json.dumps(geo))
    _write_fixture_map_api(_write)
    cap_rows = ["iso_alpha2,value"] + [f"{iso},Capital {i + 1}" for i, iso in enumerate(isos_u)]
    _write("pipeline/sources/geonames/capital_name.csv", "\n".join(cap_rows) + "\n")
    _write("pipeline/capitals/capital_details.json", "{}")
    _write("app/assets/data/dataset_runtime.json", '{"capital_details": {}}')
    puzzle_entries = "\n".join(
        f"  '{ax}': PuzzleAxis(nameUnitsKey: '{key}')," for ax, _lbl, key, _b, _s in axes_spec
    )
    _write("app/lib/play/puzzle.dart", f"final axes = {{\n{puzzle_entries}\n}};\n")
    _write("packages/sort_platform/l10n/app_en.arb", json.dumps({key: lbl for _ax, lbl, key, _b, _s in axes_spec}))
    for iso in roster_list:
        _write(f"app/assets/flags/{iso}.svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 3"></svg>')
    if game_countries is not None:
        body = ", ".join(f"'{c}'" for c in game_countries)
        _write(
            build_sheets.SHEET_URL_DART,
            "const Set<String> kCountrySheetLanguages = <String>{'en'};\n"
            f"const Set<String> kCountrySheetCountries = <String>{{{body}}};\n",
        )

    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "fixture"]):
        subprocess.run(["git", "-C", str(g), *cmd], check=True)
    return g


@_named_case("sheet186")
def sheet_game_fixture_case(
    name: str,
    game_countries: list[str] | None,
    expect_red: bool,
    pop_policy: str | None = "allowed",
    must_match: str | None = None,
    check_built_with_mutated_game: bool = False,
    mutate_built=None,
    countries_ref: str | None = None,
    parked_axes: tuple[str, ...] = (),
    gate: str | None = "raise SystemExit(0)\n",
) -> None:
    """Exercise real build_sheets.build() and check_game() against a minimal fixture game repo."""
    # The fixture game has English only, so the site copy publishes no translated sheets
    # (the real site serves 8 languages' sheets, which would ask the fixture for app_<lang>.arb).
    root = copy_site(copy_assets=True, copy_countries="skip", strip_langs=True)
    facts_p = root / build_sheets.FACTS_FILE
    facts = json.loads(facts_p.read_text(encoding="utf-8"))
    facts["countries"] = len(FIXTURE_COUNTRIES)
    facts_p.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")

    g = _make_fixture_game_repo(game_countries, pop_policy=pop_policy, parked_axes=parked_axes, gate=gate)
    g_clean = None
    all_problems: list[str] = []
    try:
        if check_built_with_mutated_game:
            # First build clean sheets from a clean fixture, then run check_game() against the mutated game repo.
            g_clean = _make_fixture_game_repo(list(FIXTURE_COUNTRIES), pop_policy="allowed")
            build_sheets.build(g_clean, ref="main", root=root)
            if mutate_built is not None:
                mutate_built(root)
            all_problems = build_sheets.check_game(g, ref="main", root=root)
            red = bool(all_problems)
            detail = all_problems[:3]
        else:
            try:
                build_sheets.build(g, ref="main", root=root, countries_ref=countries_ref)
                build_err: str | None = None
            except build_sheets.SheetError as e:
                build_err = str(e)
            if build_err is not None:
                red = True
                all_problems = [build_err]
                detail = [build_err]
            else:
                if mutate_built is not None:
                    mutate_built(root)
                all_problems = build_sheets.check_game(g, ref="main", root=root)
                red = bool(all_problems)
                detail = all_problems[:3]
    finally:
        shutil.rmtree(g)
        if g_clean is not None:
            shutil.rmtree(g_clean)
        shutil.rmtree(root)
    matched = True if (must_match is None or not expect_red) else any(must_match in d for d in all_problems)
    ok = (red == expect_red) and matched
    extra = "" if ok else f"  <- got {detail!r}, want match {must_match!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'red  ' if red else 'green'} {name}{extra}")
    if not ok:
        failures.append(f"sheet186: {name}")


sheet_game_fixture_case(
    "fixture build() + check_game(): matching kCountrySheetCountries passes",
    list(FIXTURE_COUNTRIES),
    False,
)
# The game's own accuracy check decides whether the website may use a game version (19 Dec 2026).
for _gate, _what, _says in (
    ("raise SystemExit('REFUSED: Testland 1 was never compared')\n", "refuses", "Testland 1 was never compared"),
    ("raise SystemExit(3)\n", "ends with another code", "ended with code 3"),
    ("import a_module_that_is_not_there\n", "cannot run", "a_module_that_is_not_there"),
    (None, "is missing", "has no accuracy check"),
    ("import json; raise SystemExit(json.load(open('pipeline/content/dataset.json'))['version'])\n",
     "reads that version's own files", "dataset-v1-fixture"),
):
    for _built in (False, True):
        sheet_game_fixture_case(
            f"fixture {'check_game()' if _built else 'build()'}: the game's accuracy check {_what}",
            list(FIXTURE_COUNTRIES),
            True,
            must_match=_says,
            check_built_with_mutated_game=_built,
            gate=_gate,
        )


@_solo_case("accuracy: the commit that was checked is the commit that is read")
def accuracy_moved_ref_case():
    g = _make_fixture_game_repo(list(FIXTURE_COUNTRIES))
    old = subprocess.run(["git", "-C", str(g), "rev-parse", "main"], capture_output=True, text=True, check=True).stdout.strip()
    real = game_accuracy._refusal

    def moves_main(game, commit):
        csv_file = g / "pipeline/sources/geonames/capital_name.csv"
        csv_file.write_text(csv_file.read_text().replace("Capital 1", "Wrong 1"))
        subprocess.run(["git", "-C", str(g), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "-am", "moved"], check=True)
        return None

    game_accuracy._refusal = moves_main
    try:
        bundle = build_sheets.load_game_bundle(g, "main", {})
    finally:
        game_accuracy._refusal = real
        shutil.rmtree(g)
    ok = bundle["ref"] == old and "Wrong 1" not in bundle["capitals"].values()
    print(f"{'ok  ' if ok else 'FAIL'} accuracy the commit that was checked is the commit that is read")
    if not ok:
        failures.append("accuracy: moved ref")


accuracy_moved_ref_case()


@_solo_case("accuracy: credits page and options without a value")
def accuracy_command_lines_case():
    bad = []
    for gate, want in (("raise SystemExit(0)\n", 0), ("raise SystemExit('REFUSED')\n", 1), (None, 1)):
        g = _make_fixture_game_repo(list(FIXTURE_COUNTRIES), gate=gate)
        out, build_credits.OUT = build_credits.OUT, g / "credits.html"
        langs, build_credits.site_i18n.published = build_credits.site_i18n.published, lambda *a: []  # the made-up game has English only
        try:
            got = build_credits.main(["build_credits.py", "--game", str(g), "--ref", "main"])
            if got != want or build_credits.OUT.exists() != (want == 0):
                bad.append(f"credits with gate {gate!r}: {got}")
        finally:
            build_credits.OUT = out
            build_credits.site_i18n.published = langs
            shutil.rmtree(g)
    if build_credits.main(["build_credits.py", "dataset.json"]) != 2:
        bad.append("credits from a loose file")
    for argv in (["--check", "--game"], ["--check", "--game", ""], ["--check", "--game", "--ref", "main"], ["--check", "--ref"],
                 ["--check", "--game=somewhere"], ["--check", "--ref=main"], ["--check", "somewhere"]):
        if build_sheets.main(argv) != 2:
            bad.append(f"build_sheets {argv}")
    for argv in (["--game=/nowhere"], ["--check", "--game"], ["--check", "--ref", "main"], ["--chek"],
                 ["--game", str(ROOT), "--ref", ""]):
        run = subprocess.run([sys.executable, str(ROOT / "scripts/build_features.py"), *argv], capture_output=True, text=True)
        if run.returncode == 0:
            bad.append(f"build_features {argv}")
    print(f"{'FAIL' if bad else 'ok  '} accuracy credits page and options without a value {bad or ''}")
    if bad:
        failures.append(f"accuracy: {bad}")


accuracy_command_lines_case()


@_solo_case("accuracy: English pages show the checked region for open-ocean countries")
def accuracy_open_ocean_region_case():
    ds = {"facets": {"continent": {"MU": build_sheets.OPEN_OCEAN_CONTINENT, "FR": "Europe"}, "un_region": {"MU": "Africa"}}}
    ok = [build_sheets._localized_continent(ds, i, "en", {}) for i in ("MU", "FR")] == ["Africa", "Europe"]
    ds["facets"]["un_region"] = {}
    try:
        build_sheets._localized_continent(ds, "MU", "en", {})
        ok = False
    except build_sheets.SheetError:
        pass
    print(f"{'ok  ' if ok else 'FAIL'} accuracy English pages show the checked region for open-ocean countries")
    if not ok:
        failures.append("accuracy: open-ocean region")


accuracy_open_ocean_region_case()


# Built pages that are not what the checked game gives, one case per fact a reader sees at the top.
for _what, _old, _new in (
    ("capital", "<b>Capital 1</b>", "<b>Wrong 1</b>"),
    ("region", "<span>Region</span><b>Europe</b>", "<span>Region</span><b>Asia</b>"),
    ("time zones", f"<span>{_TZ_LABEL}</span><b>1</b>", f"<span>{_TZ_LABEL}</span><b>0</b>"),
    ("borders", "<b>None (island)</b>", "<b>Testland 2</b>"),
    ("breadcrumb", "&rsaquo; Europe</p>", "&rsaquo; Asia</p>"),
    ("map", "<svg ", "<svg data-old "),
):
    for _page in ("countries/au/index.html", "countries/au/all/index.html"):
        def _stale(root, page=_page, old=_old, new=_new):
            p = root / page
            text = p.read_text(encoding="utf-8")
            assert old in text, (page, old)
            p.write_text(text.replace(old, new, 1), encoding="utf-8")

        sheet_game_fixture_case(
            f"accuracy: an old {_what} on {_page} stops the deploy",
            list(FIXTURE_COUNTRIES),
            True,
            mutate_built=_stale,
            must_match=f"{_page}: not what a build from",
        )


@_solo_case("accuracy: a country without time zones is refused, never shown as 0")
def accuracy_no_time_zones_case():
    bad = []
    for zones in (None, 0, {"no_data": True}):
        bundle = _make_edge_bundle()
        bundle["dataset"]["axes"]["time_zone_count"]["XX"]["sort_value"] = zones
        try:
            build_sheets.compute_sheet_expectation(bundle, "xx")
            bad.append(repr(zones))
        except build_sheets.SheetError as e:
            if "no time zones" not in str(e):
                bad.append(str(e))
    print(f"{'FAIL' if bad else 'ok  '} accuracy a country without time zones is refused, never shown as 0 {bad or ''}")
    if bad:
        failures.append(f"accuracy: no time zones {bad}")


accuracy_no_time_zones_case()
sheet_game_fixture_case(
    "fixture build(--countries-ref): extra country in kCountrySheetCountries raises SheetError",
    [*FIXTURE_COUNTRIES, "pt"],
    True,
    must_match="COUNTRIES differs from app/lib/play/country_sheet_url.dart",
    countries_ref="main",
)
sheet_game_fixture_case(
    "fixture check_game(): extra country in kCountrySheetCountries goes red",
    [*FIXTURE_COUNTRIES, "pt"],
    True,
    must_match="COUNTRIES differs from app/lib/play/country_sheet_url.dart",
    check_built_with_mutated_game=True,
)
sheet_game_fixture_case(
    "fixture build(--countries-ref): dropped country in kCountrySheetCountries raises SheetError",
    [c for c in FIXTURE_COUNTRIES if c != "za"],
    True,
    must_match="COUNTRIES differs from app/lib/play/country_sheet_url.dart",
    countries_ref="main",
)
sheet_game_fixture_case(
    "fixture build(--countries-ref): missing country_sheet_url.dart fails closed with SheetError",
    None,
    True,
    must_match="cannot read app/lib/play/country_sheet_url.dart",
    countries_ref="main",
)
sheet_game_fixture_case(
    "fixture check_game(): missing country_sheet_url.dart goes red",
    None,
    True,
    must_match="cannot read app/lib/play/country_sheet_url.dart",
    check_built_with_mutated_game=True,
)
sheet_game_fixture_case(
    "fixture check_game(): roster country missing from website set goes red",
    list(FIXTURE_COUNTRIES),
    True,
    mutate_built=lambda r: _drop_roster_country_from_site(r, "za", drop_roster=True),
    must_match="website set is missing roster country/countries from ",  # then the exact commit
)
sheet_game_fixture_case(
    "fixture build(): published axis (population) flipped to 'flag' raises SheetError",
    list(FIXTURE_COUNTRIES),
    True,
    pop_policy="flag",
    must_match="web_republish='flag'",
)
sheet_game_fixture_case(
    "fixture check_game(): published axis (population) flipped to 'flag' goes red",
    list(FIXTURE_COUNTRIES),
    True,
    pop_policy="flag",
    must_match="web_republish='flag'",
    check_built_with_mutated_game=True,
)
sheet_game_fixture_case(
    "fixture build(): axis missing web_republish policy raises SheetError",
    list(FIXTURE_COUNTRIES),
    True,
    pop_policy=None,
    must_match="missing or invalid web_republish",
)
sheet_game_fixture_case(
    "fixture check_game(): injected non-SECTIONS forbidden axis (wine_lpc) caught by per-page policy guard",
    list(FIXTURE_COUNTRIES),
    True,
    pop_policy="allowed",
    mutate_built=lambda r: edit(
        r, "countries/us/index.html", '<div class="band a-f" data-axis="population">',
        '<div class="band a-f" data-axis="wine_lpc"><div class="a-f-l"><span class="a-f-n">Wine</span></div>'
        '<div class="a-f-r"><b>10</b><span class="a-rk">1st of 10</span></div></div>'
        '<div class="band a-f" data-axis="population">',
    ),
    must_match="axis 'wine_lpc' is web_republish='forbidden' at ",
)
sheet_game_fixture_case(
    "fixture check_game(): missing all/ page goes red",
    list(FIXTURE_COUNTRIES),
    True,
    pop_policy="allowed",
    mutate_built=lambda r: (r / "countries/eg/all/index.html").unlink(),
    must_match="countries/eg/all/index.html: missing",
)
sheet_game_fixture_case(
    "fixture check_game(): short page link pointing elsewhere goes red",
    list(FIXTURE_COUNTRIES),
    True,
    pop_policy="allowed",
    mutate_built=lambda r: edit(r, "countries/us/index.html", 'href="./all/"', 'href="https://example.com/"'),
    must_match="short page closing link href 'https://example.com/' must be './all/'",
)
sheet_game_fixture_case(
    "fixture build() + check_game(): parked axis (beer_supply_kg, web_republish=allowed) is neither required nor rendered",
    list(FIXTURE_COUNTRIES),
    False,
    parked_axes=("beer_supply_kg",),
)
sheet_game_fixture_case(
    "fixture check_game(): injected parked axis (beer_supply_kg, web_republish=allowed) is refused",
    list(FIXTURE_COUNTRIES),
    True,
    parked_axes=("beer_supply_kg",),
    mutate_built=lambda r: edit(
        r, "countries/us/index.html", '<div class="band a-f" data-axis="population">',
        '<div class="band a-f" data-axis="beer_supply_kg"><div class="a-f-l"><span class="a-f-n">Beer</span></div>'
        '<div class="a-f-r"><b>10</b><span class="a-rk">1st of 10</span></div></div>'
        '<div class="band a-f" data-axis="population">',
    ),
    must_match="axis 'beer_supply_kg' is web_republish=None at ",
)


@_solo_case("sheet186: r2-major3 build() empty source_url guard")
def _check_build_enforces_same_checks_as_check() -> None:
    """Major 3: build() must fail closed on empty source_url (and refuse to write pages) without waiting for --check."""
    root = copy_site(copy_assets=True, copy_countries="skip", strip_langs=True)  # English-only fixture game
    g = _make_fixture_game_repo(list(FIXTURE_COUNTRIES), pop_policy="allowed", empty_url_iso="US")
    errs: list[str] = []
    try:
        try:
            build_sheets.build(g, ref="main", root=root)
            errs.append("build() succeeded despite empty source_url on US population")
        except build_sheets.SheetError as e:
            if "empty URL" not in str(e) and "empty 'url'" not in str(e):
                errs.append(f"build() raised unexpected SheetError: {e!s}")
        if (root / "countries/us/index.html").exists():
            errs.append("build() wrote countries/us/index.html to disk despite empty source_url")
    finally:
        shutil.rmtree(g)
        shutil.rmtree(root)
    ok = not errs
    extra = "" if ok else f"  <- {errs!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'red  ' if ok else 'green'} r2-major3: build() fails closed on empty source_url before writing pages{extra}")
    if not ok:
        failures.append("sheet186: r2-major3 build() empty source_url guard")


_check_build_enforces_same_checks_as_check()


# ---- How to play section (2026-11-29) ----------------------------------------
@_solo_case("_check_how_to_play")
def _check_how_to_play() -> None:
    import contextlib
    import html
    import io

    HTP_FILES = (
        "01-board.jpg", "02-reveal.jpg", "03-earned.jpg", "04-collection.jpg",
        "05-daily.jpg", "06-levels.jpg", "07-card.jpg",
    )

    def _run_case(name: str, expect_red: bool, fn) -> None:
        try:
            res = fn()
            red = bool(res)
            detail = res
        except AssertionError as e:
            red, detail = None, [f"assertion failed: {e}"]
        except (AttributeError, KeyError, SystemExit) as e:
            red, detail = True, [str(e)]
        ok = red == expect_red
        extra = "" if ok else f"  <- {detail!r}"
        print(f"{'ok  ' if ok else 'FAIL'} howto    {'red  ' if red else 'green'} {name}{extra}")
        if not ok:
            failures.append(f"howto: {name}")

    # 1. Committed English page has #how-to-play after hero and before FAQ, with all 7 pictures and alt text;
    #    committed non-English pages lacking the new keys omit #how-to-play with zero English leaked.
    def en_present():
        en_html = (ROOT / "index.html").read_text(encoding="utf-8")
        en_arb = site_i18n.strings("en", ROOT)
        htp_keys = getattr(site_i18n, "HOW_TO_PLAY_KEYS", ())
        assert htp_keys, "site_i18n.HOW_TO_PLAY_KEYS not defined"
        m = re.search(r'<section class="a-sec" id="how-to-play">(.*?)</section>', en_html, re.S)
        assert m, "index.html missing #how-to-play section"
        assert en_html.index('id="launch"') < m.start() < en_html.index('id="faq"'), (
            "#how-to-play must sit after hero and before FAQ"
        )
        sec = m.group(1)
        rendered_alts = []
        for fname in HTP_FILES:
            img_m = re.search(rf'<img\b[^>]*src="images/how-to-play/en/{re.escape(fname)}"[^>]*>', sec)
            assert img_m, f"missing picture {fname} in #how-to-play"
            tag = img_m.group(0)
            assert 'width="414"' in tag and 'height="900"' in tag, f"{fname}: missing width/height"
            assert 'loading="lazy"' in tag, f"{fname}: missing loading=lazy"
            alt_m = re.search(r'\balt="([^"]+)"', tag)
            assert alt_m and html.unescape(alt_m.group(1)).strip(), f"{fname}: missing or empty alt text"
            rendered_alts.append(html.unescape(alt_m.group(1)))
        alt_keys = [k for k in htp_keys if "Alt" in k]
        assert len(alt_keys) == len(HTP_FILES), f"expected {len(HTP_FILES)} alt keys, got {len(alt_keys)}"
        assert rendered_alts == [en_arb[k] for k in alt_keys], "rendered alt texts do not match site_en.arb"
        assert '<ol class="a-htp" role="list">' in sec, 'index.html #how-to-play must use <ol class="a-htp" role="list">'
        steps = re.findall(r'<span class="a-st-n" aria-hidden="true">(\d+)</span>', sec)
        assert steps == ["1", "2", "3", "4", "5", "6"], f"expected 6 numbered steps, got {steps}"
        for lang in site_i18n.published(ROOT):
            if not site_i18n.has_how_to_play(site_i18n.strings(lang, ROOT)):
                pg = (ROOT / build_i18n.page_path(lang, "index")).read_text(encoding="utf-8")
                assert 'id="how-to-play"' not in pg, f"{lang}: #how-to-play must be omitted while keys are missing"
                for k in htp_keys:
                    assert en_arb[k] not in pg, f"{lang}: English {k} leaked"
        return []

    _run_case("English page has #how-to-play with all 7 pictures, dimensions, lazy-load and alt text", False, en_present)

    # 2. Red-first: breaking English page (dropping picture / emptying alt) goes red.
    def en_missing_pic():
        root = copy_site()
        try:
            edit(root, "index.html", 'src="images/how-to-play/en/01-board.jpg"', 'src="images/how-to-play/en/gone.jpg"')
            return build_i18n.gates(root)
        finally:
            shutil.rmtree(root)

    _run_case("English page picture path tampered -> gates() red", True, en_missing_pic)

    def en_empty_alt():
        root = copy_site()
        try:
            en_arb = site_i18n.strings("en", root)
            first_alt = html.escape(next(en_arb[k] for k in site_i18n.HOW_TO_PLAY_KEYS if "Alt" in k), quote=True)
            edit(root, "index.html", f'alt="{first_alt}"', 'alt=""')
            return build_i18n.gates(root)
        finally:
            shutil.rmtree(root)

    _run_case("English page alt text emptied -> gates() red", True, en_empty_alt)

    # 3. Red-first: missing English how-to-play key in site_en.arb goes red.
    def en_key_dropped():
        root = copy_site()
        try:
            p = root / "src/i18n/site_en.arb"
            data = json.loads(p.read_text(encoding="utf-8"))
            first_key = site_i18n.HOW_TO_PLAY_KEYS[0]
            data.pop(first_key, None)
            data.pop("@" + first_key, None)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            site_i18n._load.cache_clear()
            return build_i18n.gates(root)
        finally:
            shutil.rmtree(root)

    _run_case("English site_en.arb drops a how-to-play key -> gates() red", True, en_key_dropped)

    # 4. Red-first: English picture deleted from disk -> gates() red.
    def en_file_deleted():
        root = copy_site(copy_assets=True)
        try:
            (root / "images/how-to-play/en/01-board.jpg").unlink()
            return build_i18n.gates(root)
        finally:
            shutil.rmtree(root)

    _run_case("English how-to-play picture missing from disk -> gates() red", True, en_file_deleted)

    # 5. Missing keys on another language -> section omitted, NO English text, build reports missing lang.
    def missing_keys_omitted(drop_all: bool = True):
        root = copy_site(strip_langs=True)
        try:
            htp_keys = site_i18n.HOW_TO_PLAY_KEYS
            en_arb = site_i18n.strings("en", root)
            drop = set(htp_keys) if drop_all else set(htp_keys[1:])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                publish(root, "de", change=lambda a: [a.pop(k, None) for k in drop])
            out = buf.getvalue()
            bad = i18n_problems(root)
            if bad:
                return bad
            de_html = (root / "de/index.html").read_text(encoding="utf-8")
            assert 'id="how-to-play"' not in de_html, "de/index.html must omit #how-to-play when keys are missing"
            assert "images/how-to-play/" not in de_html, "de/index.html must not embed how-to-play pictures when omitted"
            for k in htp_keys:
                assert en_arb[k] not in de_html, f"English text for {k} leaked onto de/index.html"
            assert "de" in out and "missing" in out.lower(), f"build did not report de missing how-to-play keys: {out!r}"
            assert "WARNING" not in out, f"omitted language should not emit picture fallback warning: {out!r}"
            return []
        finally:
            shutil.rmtree(root)

    _run_case("language missing all how-to-play keys -> section omitted, no English, build reports it", False, lambda: missing_keys_omitted(True))

    def partial_keys_rejected():
        root = copy_site(strip_langs=True)
        try:
            htp_keys = site_i18n.HOW_TO_PLAY_KEYS
            drop = set(htp_keys[1:])
            en = site_i18n.strings("en", root)
            partial_arb = {"@@locale": "de", **{k: f"DE· {v}" for k, v in en.items() if k not in drop}}
            if build_i18n._complete(json.dumps(partial_arb), set(en)):
                return []
            with contextlib.redirect_stdout(io.StringIO()):
                publish(root, "de", change=lambda a: [a.pop(k, None) for k in drop])
            return i18n_problems(root)
        finally:
            shutil.rmtree(root)

    _run_case("language with partial how-to-play keys -> rejected (red)", True, partial_keys_rejected)

    def empty_htp_value_rejected():
        root = copy_site(strip_langs=True)
        try:
            htp_key = site_i18n.HOW_TO_PLAY_KEYS[-1]
            en = site_i18n.strings("en", root)
            empty_arb = {"@@locale": "de", **{k: ("   " if k == htp_key else f"DE· {v}") for k, v in en.items()}}
            if build_i18n._complete(json.dumps(empty_arb), set(en)):
                return []
            with contextlib.redirect_stdout(io.StringIO()):
                publish(root, "de", change=lambda a: a.__setitem__(htp_key, "   "))
            return i18n_problems(root)
        finally:
            shutil.rmtree(root)

    _run_case("language with empty/whitespace how-to-play value -> rejected (red)", True, empty_htp_value_rejected)

    def missing_keys_hand_inserted():
        root = copy_site(strip_langs=True)
        try:
            htp_keys = site_i18n.HOW_TO_PLAY_KEYS
            with contextlib.redirect_stdout(io.StringIO()):
                publish(root, "de", change=lambda a: [a.pop(k, None) for k in htp_keys])
            edit(root, "de/index.html", '<section class="a-sec" id="daily">',
                 '<section class="a-sec" id="how-to-play"><h2>How to play</h2></section>\n    <section class="a-sec" id="daily">')
            return build_i18n.gates(root)
        finally:
            shutil.rmtree(root)

    _run_case("hand-inserting #how-to-play onto a language lacking keys -> gates() red", True, missing_keys_hand_inserted)

    # 6. Picture fallback warning: translated language without images/how-to-play/<lang>/ falls back to en + WARNING;
    #    with images/how-to-play/<lang>/ uses local pictures + NO WARNING; partial folder falls back + WARNING.
    def picture_fallback_and_localized():
        root = copy_site(copy_assets=True, strip_langs=True)
        try:
            # 6a. Translated de, no images/how-to-play/de/ -> fallback to en + WARNING
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                publish(root, "de")
            out1 = buf.getvalue()
            bad = i18n_problems(root)
            if bad:
                return bad
            de_html = (root / "de/index.html").read_text(encoding="utf-8")
            assert 'id="how-to-play"' in de_html, "translated de must include #how-to-play"
            for fname in HTP_FILES:
                assert f'src="../images/how-to-play/en/{fname}"' in de_html, f"expected English fallback for {fname}"
            assert re.search(r"WARNING.*\bde\b.*English", out1), f"expected WARNING line for de fallback, got: {out1!r}"

            # 6b. Add images/how-to-play/de/ with all 7 pictures -> uses de/ + NO WARNING
            shutil.copytree(root / "images/how-to-play/en", root / "images/how-to-play/de")
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                build_i18n.build(root)
            out2 = buf2.getvalue()
            bad2 = i18n_problems(root)
            if bad2:
                return bad2
            de_html2 = (root / "de/index.html").read_text(encoding="utf-8")
            for fname in HTP_FILES:
                assert f'src="../images/how-to-play/de/{fname}"' in de_html2, f"expected de picture for {fname}"
            assert "images/how-to-play/en/" not in de_html2, "localized de should not reference en pictures"
            assert "WARNING" not in out2, f"localized de should not emit WARNING, got: {out2!r}"

            # 6c. Remove one picture from images/how-to-play/de/ -> falls back to en + WARNING
            (root / "images/how-to-play/de/07-card.jpg").unlink()
            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                build_i18n.build(root)
            out3 = buf3.getvalue()
            bad3 = i18n_problems(root)
            if bad3:
                return bad3
            de_html3 = (root / "de/index.html").read_text(encoding="utf-8")
            assert 'src="../images/how-to-play/en/07-card.jpg"' in de_html3, "incomplete de folder must fall back to en"
            assert re.search(r"WARNING.*\bde\b.*English", out3), f"expected WARNING for incomplete de folder, got: {out3!r}"
            return []
        finally:
            shutil.rmtree(root)

    _run_case("translated language uses en pictures + WARNING when folder absent, local pictures + no WARNING when present", False, picture_fallback_and_localized)


_check_how_to_play()


# ---- WGI attribution, credits labels, and Government section (2026-12-02) ----
@_solo_case("_check_wgi_credits_and_sections")
def _check_wgi_credits_and_sections() -> None:
    def _run(name: str, expect_red: bool, fn) -> None:
        try:
            res = fn()
            red = bool(res)
            detail = res
        except AssertionError as e:
            red, detail = True, [f"assertion failed: {e}"]
        ok = red == expect_red
        extra = "" if ok else f"  <- {detail!r}"
        print(f"{'ok  ' if ok else 'FAIL'} sync185  {'red  ' if red else 'green'} {name}{extra}")
        if not ok:
            failures.append(f"sync185: {name}")

    def wgi_source_and_abbr():
        cc = "World Bank Worldwide Governance Indicators 2025 — Control of Corruption, Governance score (0-100) (indicator GOV_WGI_CC.SC)"
        va = "World Bank Worldwide Governance Indicators 2025 — Voice and Accountability, Governance score (0-100) (indicator GOV_WGI_VA.SC)"
        assert build_sheets.short_source(cc) == "World Bank, WGI", f"got {build_sheets.short_source(cc)!r}"
        assert build_sheets.short_source(va) == "World Bank, WGI", f"got {build_sheets.short_source(va)!r}"
        exp = build_sheets.AbbrevExpander()
        first = exp.expand("World Bank, WGI, 2025")
        second = exp.expand("World Bank, WGI, 2025")
        assert first == "World Bank, Worldwide Governance Indicators (WGI), 2025", f"first={first!r}"
        assert second == "World Bank, WGI, 2025", f"second={second!r}"
        for rel in ("countries/dk/index.html", "countries/us/all/index.html"):
            page = (ROOT / rel).read_text(encoding="utf-8")
            parsed = build_sheets._parse_sheet_html(page)
            sources = [f["src_text"] for f in parsed.facts if f["ax"] in {"corruption_cpi", "press_freedom"}]
            assert sources and all("World Bank" in source and "WDI" not in source for source in sources), f"{rel}: WGI publisher mislabeled"
            assert not re.search(r'worldwide-governance-indicators"[^>]*>[^<]*WDI', page), (
                f"{rel}: WGI link still labelled WDI"
            )
        return []

    _run("WGI SOURCE_RULES maps to World Bank, WGI and expands at first use", False, wgi_source_and_abbr)

    def number_without_a_year():
        import inspect
        for lang in ("en", *site_i18n.GAME_LOCALES):
            strings = site_i18n.strings(lang)
            text = build_sheets.vintage_text("undated, edition 2024", strings)
            assert text == site_i18n.fill(strings["sheetUndatedEdition"], edition="2024"), f"{lang}: {text!r}"
            assert "2024" in text and "undated" not in text, f"{lang}: {text!r}"
            assert build_sheets.vintage_text("2023", strings) == "2023"
            assert build_sheets.vintage_text(None, strings) == ""
            if lang != "en":
                assert text != "2024 edition, no year given", f"{lang}: still English"
        try:
            build_sheets.vintage_text("undated, June", site_i18n.strings("en"))
        except SystemExit:
            pass
        else:
            raise AssertionError("an unknown wording for a number without a year was printed")
        # Every number's year goes through it: the raw year is never put on a page.
        src = inspect.getsource(build_sheets)
        assert src.count('vintage_text(ver.get("vintage"), s)') == 2 and 'str(ver.get("vintage")' not in src
        return []

    _run("a number without a year prints its edition in the page's language", False, number_without_a_year)

    def credits_clean():
        bad = build_credits.check(ROOT)
        if bad:
            return bad
        page = (ROOT / "credits.html").read_text(encoding="utf-8")
        assert re.search(r'data-axis="corruption_cpi">Clean government', page), "credits.html missing 'clean government'"
        assert re.search(r'data-axis="press_freedom">'+re.escape(_SHEET_BASELINE["countries"]["us"]["full"]["values"]["press_freedom"]["name"]), page), "credits.html missing 'free speech and media'"
        rendered = build_credits.render({
            "corruption_cpi": {"source": "WGI CC", "url": "https://example.com/cc", "vintage": "2025"},
            "press_freedom": {"source": "WGI VA", "url": "https://example.com/va", "vintage": "2025"},
            "population": {"source": "WDI Pop", "url": "https://example.com/pop", "vintage": "2023"},
        }, "v-test")
        assert "corruption cpi" not in rendered.lower(), "render() leaked 'corruption cpi'"
        assert "press freedom" not in rendered.lower(), "render() leaked 'press freedom'"
        assert '<span data-axis="corruption_cpi">clean government</span>' in rendered
        assert '<span data-axis="press_freedom">free speech and media</span>' in rendered
        assert '<span data-axis="population">population</span>' in rendered
        return []

    _run("credits.html has no retired WGI names and renders clean government / free speech and media", False, credits_clean)

    def credits_mutated(old: str, new: str):
        root = copy_site()
        try:
            axis = "corruption_cpi" if "corruption cpi" in new else "press_freedom"
            p=root / "credits.html"
            text,n=re.subn(r'(<span data-axis="'+axis+r'">)[^<]*(</span>)', lambda m:m[1]+("corruption cpi" if axis=="corruption_cpi" else "press freedom")+m[2],p.read_text(),count=1)
            if not n: raise SystemExit("test setup: credit axis missing")
            write_safe(p,text)
            return build_credits.check(root)
        finally:
            shutil.rmtree(root)

    _run(
        "credits.html containing 'corruption cpi' goes red",
        True,
        lambda: credits_mutated('<td class="axes">clean government</td>', '<td class="axes">corruption cpi</td>'),
    )
    _run(
        "credits.html containing 'press freedom' goes red",
        True,
        lambda: credits_mutated('<td class="axes">free speech and media</td>', '<td class="axes">press freedom</td>'),
    )

    def government_section_and_no_other():
        keys = [k for k, _t, _a in build_sheets.SECTIONS]
        assert "government" in keys, "SECTIONS missing 'government'"
        assert keys.index("government") == keys.index("economy") + 1, "government must follow economy"
        gov_axes = dict((k, a) for k, _t, a in build_sheets.SECTIONS)["government"]
        assert gov_axes == ["corruption_cpi", "press_freedom"], f"unexpected government axes: {gov_axes!r}"
        all_sec_axes = {ax for _, _, axs in build_sheets.SECTIONS for ax in axs}
        assert "beer_supply_kg" not in all_sec_axes, "parked beer_supply_kg still in SECTIONS"
        short_full_keys = {fk for _, _, fks in build_sheets.SHORT_SECTIONS for fk in fks}
        assert "government" in short_full_keys, "SHORT_SECTIONS missing 'government'"
        for rel in ("countries/dk/index.html", "countries/us/all/index.html"):
            page = (ROOT / rel).read_text(encoding="utf-8")
            assert 'id="sec-government"' in page, f"{rel}: missing sec-government"
            assert 'id="sec-other"' not in page, f"{rel}: stray sec-other"
        return []

    _run("Government section holds WGI axes, no sec-other, beer_supply_kg removed", False, government_section_and_no_other)


_check_wgi_credits_and_sections()


# ---- Home-page example board label & non-interactive guard (2026-12-02) -----
@_solo_case("_check_home_example_board")
def _check_home_example_board() -> None:
    def _run(name: str, expect_red: bool, fn) -> None:
        try:
            res = fn()
            red = bool(res)
            detail = res
        except AssertionError as e:
            red, detail = True, [f"assertion failed: {e}"]
        ok = red == expect_red
        extra = "" if ok else f"  <- {detail!r}"
        print(f"{'ok  ' if ok else 'FAIL'} example  {'red  ' if red else 'green'} {name}{extra}")
        if not ok:
            failures.append(f"example-board: {name}")

    def clean_site():
        bad = build_i18n.check_home_example_board(ROOT)
        if bad:
            return bad
        en_html = (ROOT / "index.html").read_text(encoding="utf-8")
        cap = re.search(r'<div class="a-sample">\s*<figure class="a-board">\s*<figcaption>(.*?)</figcaption>', en_html, re.S)
        assert cap, "index.html missing <figcaption> in .a-sample .a-board"
        assert '<span class="a-board-label">Example from the game</span>' in cap.group(1)
        assert cap.group(1).index("a-board-label") < cap.group(1).index("a-bq"), "label must precede question"
        for lang in site_i18n.published(ROOT):
            if not site_i18n.has_example_label(site_i18n.strings(lang, ROOT)):
                pg = (ROOT / build_i18n.page_path(lang, "index")).read_text(encoding="utf-8")
                assert "a-board-label" not in pg, f"{lang}: must omit .a-board-label while key is missing"
                assert "Example from the game" not in pg, f"{lang}: English exampleLabel leaked"
        return []

    _run("home example board carries label in figcaption with no interactive affordances", False, clean_site)

    def mutated_html(old: str, new: str):
        root = copy_site()
        try:
            edit(root, "index.html", old, new)
            return build_i18n.check_home_example_board(root)
        finally:
            shutil.rmtree(root)

    _run(
        "removing the label from index.html -> red",
        True,
        lambda: mutated_html('<span class="a-board-label">Example from the game</span> ', ""),
    )
    _run(
        "adding tabindex to an example board item -> red",
        True,
        lambda: mutated_html("<li>Canada</li>", '<li tabindex="0">Canada</li>'),
    )
    _run(
        "adding draggable to an example board item -> red",
        True,
        lambda: mutated_html("<li>Canada</li>", '<li draggable="true">Canada</li>'),
    )
    _run(
        "adding role=button to an example board item -> red",
        True,
        lambda: mutated_html("<li>Canada</li>", '<li role="button">Canada</li>'),
    )
    _run(
        "adding role=listbox to the example board list -> red",
        True,
        lambda: mutated_html('<ol class="a-board-list">', '<ol class="a-board-list" role="listbox">'),
    )

    def mutated_css(old: str, new: str):
        root = copy_site()
        try:
            edit(root, "style.css", old, new)
            return build_i18n.check_home_example_board(root)
        finally:
            shutil.rmtree(root)

    _run(
        "adding cursor: grab to .a-board-list li -> red",
        True,
        lambda: mutated_css("  cursor: default;\n}\n.a-board-list li::before", "  cursor: grab;\n}\n.a-board-list li::before"),
    )
    _run(
        "adding :hover rule to .a-board-list li -> red",
        True,
        lambda: mutated_css(
            ".a-board-list li::before {",
            ".a-board-list li:hover { background: var(--tint); }\n.a-board-list li::before {",
        ),
    )

    def dropped_en_key():
        root = copy_site()
        try:
            p = root / "src/i18n/site_en.arb"
            data = json.loads(p.read_text(encoding="utf-8"))
            data.pop(site_i18n.EXAMPLE_LABEL_KEY, None)
            data.pop("@" + site_i18n.EXAMPLE_LABEL_KEY, None)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            site_i18n._load.cache_clear()
            return build_i18n.gates(root)
        finally:
            site_i18n._load.cache_clear()
            shutil.rmtree(root)

    _run("dropping exampleLabel from site_en.arb -> gates() red", True, dropped_en_key)

    def en_key_missing_fails_render(empty: bool = False):
        root = copy_site()
        try:
            p = root / "src/i18n/site_en.arb"
            data = json.loads(p.read_text(encoding="utf-8"))
            if empty:
                data[site_i18n.EXAMPLE_LABEL_KEY] = "   "
            else:
                data.pop(site_i18n.EXAMPLE_LABEL_KEY, None)
                data.pop("@" + site_i18n.EXAMPLE_LABEL_KEY, None)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            site_i18n._load.cache_clear()
            try:
                build_i18n.render("en", root, "index")
            except SystemExit as e:
                return [str(e)]
            return []
        finally:
            site_i18n._load.cache_clear()
            shutil.rmtree(root)

    _run(
        "missing exampleLabel in site_en.arb -> render() raises SystemExit",
        True,
        lambda: en_key_missing_fails_render(empty=False),
    )
    _run(
        "empty exampleLabel in site_en.arb -> render() raises SystemExit",
        True,
        lambda: en_key_missing_fails_render(empty=True),
    )

    pub_langs = site_i18n.published(ROOT)
    assert pub_langs, "expected at least one published non-English language"
    sample_lang = pub_langs[0]
    sample_page = build_i18n.page_path(sample_lang, "index")
    sample_label = "Beispiel aus dem Spiel"

    def translated_lang_missing_label():
        root = copy_site()
        try:
            p = root / site_i18n.I18N / site_i18n.arb_name(sample_lang)
            data = json.loads(p.read_text(encoding="utf-8"))
            data[site_i18n.EXAMPLE_LABEL_KEY] = sample_label
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            site_i18n._load.cache_clear()
            (root / sample_page).write_text(
                build_i18n.render(sample_lang, root, "index"),
                encoding="utf-8",
            )
            edit(root, sample_page, f'<span class="a-board-label">{sample_label}</span> ', "")
            bad = build_i18n.check_home_example_board(root)
            expected = f"{sample_page}: example board <figcaption> must carry label {sample_label!r}"
            return [m for m in bad if m == expected]
        finally:
            site_i18n._load.cache_clear()
            shutil.rmtree(root)

    _run(
        f"{sample_lang} has exampleLabel in ARB but {sample_page} lacks label -> red",
        True,
        translated_lang_missing_label,
    )

    def translated_lang_with_label_green():
        root = copy_site()
        try:
            p = root / site_i18n.I18N / site_i18n.arb_name(sample_lang)
            data = json.loads(p.read_text(encoding="utf-8"))
            data[site_i18n.EXAMPLE_LABEL_KEY] = sample_label
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            site_i18n._load.cache_clear()
            (root / sample_page).write_text(
                build_i18n.render(sample_lang, root, "index"),
                encoding="utf-8",
            )
            return build_i18n.check_home_example_board(root)
        finally:
            site_i18n._load.cache_clear()
            shutil.rmtree(root)

    _run(
        f"{sample_lang} with exampleLabel in ARB and rebuilt {sample_page} -> green",
        False,
        translated_lang_with_label_green,
    )

    def non_en_leaked_label():
        root = copy_site()
        try:
            p = root / site_i18n.I18N / site_i18n.arb_name(sample_lang)
            data = json.loads(p.read_text(encoding="utf-8"))
            data.pop(site_i18n.EXAMPLE_LABEL_KEY, None)
            data.pop("@" + site_i18n.EXAMPLE_LABEL_KEY, None)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            site_i18n._load.cache_clear()
            (root / sample_page).write_text(
                build_i18n.render(sample_lang, root, "index"),
                encoding="utf-8",
            )
            edit(
                root,
                sample_page,
                '<figcaption><span class="a-bq">',
                '<figcaption><span class="a-board-label">Example from the game</span> <span class="a-bq">',
            )
            bad = build_i18n.check_home_example_board(root)
            omit_msg = f"{sample_page}: must omit .a-board-label while {site_i18n.EXAMPLE_LABEL_KEY} is untranslated"
            leak_msg = f"{sample_page}: English {site_i18n.EXAMPLE_LABEL_KEY} ('Example from the game') leaked onto {sample_lang} page"
            return bad if (omit_msg in bad and leak_msg in bad) else []
        finally:
            site_i18n._load.cache_clear()
            shutil.rmtree(root)

    _run(
        f"untranslated {sample_lang} page carrying English label -> red",
        True,
        non_en_leaked_label,
    )

    def translated_lang_showing_english_label():
        root = copy_site()
        try:
            p = root / site_i18n.I18N / site_i18n.arb_name(sample_lang)
            data = json.loads(p.read_text(encoding="utf-8"))
            data[site_i18n.EXAMPLE_LABEL_KEY] = sample_label
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            site_i18n._load.cache_clear()
            (root / sample_page).write_text(
                build_i18n.render(sample_lang, root, "index"),
                encoding="utf-8",
            )
            edit(
                root,
                sample_page,
                f'<span class="a-board-label">{sample_label}</span>',
                '<span class="a-board-label">Example from the game</span>',
            )
            bad = build_i18n.check_home_example_board(root)
            expected = f"{sample_page}: example board <figcaption> must carry label {sample_label!r}"
            return [m for m in bad if m == expected]
        finally:
            site_i18n._load.cache_clear()
            shutil.rmtree(root)

    _run(
        f"translated {sample_lang} page showing English label instead of its own -> red",
        True,
        translated_lang_showing_english_label,
    )

    def non_en_interactive_affordance():
        root = copy_site()
        try:
            edit(root, sample_page, '<ol class="a-board-list">', '<ol class="a-board-list" role="listbox">')
            return build_i18n.check_home_example_board(root)
        finally:
            shutil.rmtree(root)

    _run(
        f"adding role=listbox on non-English {sample_page} -> red",
        True,
        non_en_interactive_affordance,
    )


_check_home_example_board()


@_solo_case("_check_answers_pages")
def _check_answers_pages() -> None:
    """Verify the 3 /answers/ question pages across all served languages (green + mutations)."""
    def _run(name: str, expect_red: bool, fn) -> None:
        bad = fn()
        red = bool(bad)
        ok = red == expect_red
        print(f"{'ok  ' if ok else 'FAIL'} answers  {'red  ' if red else 'green'} {name}" + ("" if ok else f"  <- {bad[:2]}"))
        if not ok:
            failures.append(f"answers: {name}: {bad[:2]}")

    def real_site_answers():
        bad = build_i18n.check_answers_pages(ROOT)
        if bad:
            return bad
        served_langs = ["en", *site_i18n.served(ROOT)]
        for lang in served_langs:
            for page_name, _tpl, _path in build_i18n.ANSWERS_PAGES:
                p = ROOT / build_i18n.page_path(lang, page_name)
                if not p.is_file():
                    return [f"missing {p}"]
        return []

    _run("real site: all 3 /answers/ pages built for every served language and pass checks", False, real_site_answers)

    def deleted_served_page():
        root = copy_site(copy_countries="skip")
        try:
            sample = build_i18n.page_path(site_i18n.served(root)[0], "answers-worldle")
            (root / sample).unlink()
            return build_i18n.check_answers_pages(root)
        finally:
            shutil.rmtree(root)

    _run("deleting a served language's /answers/ page -> red", True, deleted_served_page)

    def missing_h1():
        root = copy_site(copy_countries="skip")
        try:
            rel = "answers/daily-geography-game-like-worldle/index.html"
            edit(root, rel, "<h1>Is there a daily geography game like Worldle for iPhone and Android?</h1>", "")
            return build_i18n.check_answers_pages(root)
        finally:
            shutil.rmtree(root)

    _run("removing <h1> from an /answers/ page -> red", True, missing_h1)

    def missing_disclosure():
        root = copy_site(copy_countries="skip")
        try:
            rel = "answers/game-put-countries-in-order/index.html"
            edit(root, rel, "Updated 2026-12-12. Disclosure: we make Sorting Geography, so this page also says where another option fits better.", "Updated.")
            return build_i18n.check_answers_pages(root)
        finally:
            shutil.rmtree(root)

    _run("removing disclosure line from an /answers/ page -> red", True, missing_disclosure)

    # 12-12: French puts a narrow no-break space before ':'; the check folded the page's whitespace but not the
    # expected line's, so a correct French page was reported missing its disclosure. Green is covered by the
    # real-site case above (fr served); this keeps the French check able to go red.
    def missing_disclosure_fr():
        root = copy_site(copy_countries="skip")
        try:
            fr = site_i18n.strings("fr", root)["answersDisclosure"]
            rel = build_i18n.page_path("fr", "answers-worldle")
            p = root / rel
            text = p.read_text(encoding="utf-8")
            line = html.escape(fr, quote=False)
            assert line in text or fr in text, "French disclosure not found as written"
            p.write_text(text.replace(line, "").replace(fr, ""), encoding="utf-8")
            return build_i18n.check_answers_pages(root)
        finally:
            shutil.rmtree(root)

    _run("removing the French disclosure line (narrow no-break space) -> red", True, missing_disclosure_fr)

    # 12-12: the search question "...for iPhone and Android?" is exempt from the device-name rule on /answers/
    # pages in every language (its translation in site_<lang>.arb), never elsewhere and never anything beside it.
    def platform(root):
        return check_platform.check(check_platform.targets(root), root)

    de_q = site_i18n.strings("de", ROOT)["answersWorldleTitle"]

    def de_question_on_answers_page():
        root = copy_site(copy_countries="skip")
        try:
            return [b for b in platform(root) if "/answers/" in b]
        finally:
            shutil.rmtree(root)

    _run("German search question on a /de/answers/ page -> green", False, de_question_on_answers_page)

    def de_question_on_home_page():
        root = copy_site(copy_countries="skip")
        try:
            edit(root, "de/index.html", "</h1>", f"</h1><p>{de_q}</p>")
            return platform(root)
        finally:
            shutil.rmtree(root)

    _run("German search question on /de/ home page -> red", True, de_question_on_home_page)

    def de_question_plus_ipad():
        root = copy_site(copy_countries="skip")
        try:
            rel = build_i18n.page_path("de", "answers-worldle")
            text = (root / rel).read_text(encoding="utf-8")
            assert "</h1>" in text
            (root / rel).write_text(text.replace("</h1>", " Auch auf dem iPad.</h1>", 1), encoding="utf-8")
            return platform(root)
        finally:
            shutil.rmtree(root)

    _run("iPad beside the exempt German question on /de/answers/ -> red", True, de_question_plus_ipad)

    def store_link_outside_post():
        root = copy_site(copy_countries="skip")
        try:
            rel = "answers/offline-geography-quiz-app/index.html"
            edit(root, rel, "</h1>", '</h1><p><a href="https://apps.apple.com/app/id6841887632">Get it</a></p>')
            return build_i18n.check_answers_pages(root)
        finally:
            shutil.rmtree(root)

    _run("store link outside .only-post on an /answers/ page -> red", True, store_link_outside_post)

    def unverified_external_link():
        root = copy_site(copy_countries="skip")
        try:
            rel = "answers/daily-geography-game-like-worldle/index.html"
            edit(root, rel, "https://globle-game.com/", "https://unverified.example.com/")
            return build_i18n.check_answers_pages(root)
        finally:
            shutil.rmtree(root)

    _run("external link not in verified-facts URLs -> red", True, unverified_external_link)

    def partial_answers_keys():
        root = copy_site(strip_langs=True, copy_countries="skip")
        try:
            drop = set(site_i18n.ANSWERS_KEYS[1:])
            en = site_i18n.strings("en", root)
            partial_arb = {"@@locale": "de", **{k: f"DE· {v}" for k, v in en.items() if k not in drop}}
            if build_i18n._complete(json.dumps(partial_arb), set(en)):
                return []
            return ["partial answers keys rejected"]
        finally:
            shutil.rmtree(root)

    _run("language with partial answers* keys -> rejected (red)", True, partial_answers_keys)


_check_answers_pages()


# ---- Multi-language country sheets (Job 3: ordinals, CLDR, hold, hreflang, checks) ----
@_solo_case("_check_sheets_i18n")
def _check_sheets_i18n() -> None:
    import build_sitemap

    def _rec(ok: bool, name: str, detail: str = "") -> None:
        extra = "" if ok else f"  <- {detail}"
        print(f"{'ok  ' if ok else 'FAIL'} sheeti18n {'green' if ok else 'red  '} {name}{extra}")
        if not ok:
            failures.append(f"sheeti18n: {name}")

    # 1. Ordinal function across every language (including en 11/12/13/21/22/111)
    ord_cases = [
        ("en", 1, "1st"), ("en", 2, "2nd"), ("en", 3, "3rd"), ("en", 4, "4th"),
        ("en", 11, "11th"), ("en", 12, "12th"), ("en", 13, "13th"),
        ("en", 21, "21st"), ("en", 22, "22nd"), ("en", 23, "23rd"),
        ("en", 111, "111th"), ("en", 112, "112th"), ("en", 113, "113th"), ("en", 121, "121st"),
        ("de", 1, "1."), ("de", 2, "2."), ("de", 21, "21."),
        ("pt-PT", 1, "1.\u00ba"), ("pt-PT", 2, "2.\u00ba"),
        ("nl", 1, "1e"), ("nl", 2, "2e"), ("nl", 11, "11e"),
        ("es-419", 1, "1.\u00ba"), ("es-419", 2, "2.\u00ba"),
        ("fr", 1, "1er"), ("fr", 2, "2e"), ("fr", 21, "21e"),
        ("ja", 1, "1\u4f4d"), ("ja", 2, "2\u4f4d"),
        ("it", 1, "1\u00ba"), ("it", 2, "2\u00ba"),
        ("ru", 1, "\u2116 1"), ("ru", 2, "\u2116 2"),
    ]
    bad_ord = [
        f"ordinal({n}, {lg!r})={build_sheets.ordinal(n, lg)!r} != {want!r}"
        for lg, n, want in ord_cases
        if build_sheets.ordinal(n, lg) != want
    ]
    _rec(not bad_ord, "ordinal() matches every language including en 11/12/13/21/22/111", "; ".join(bad_ord[:3]))

    # 2. Japanese full-width parentheses in split_name() and trailing % stripping
    ja_split_ok = (
        build_sheets.split_name("砂糖の供給量（kg/人/年）") == ("砂糖の供給量", "kg/人/年")
        and build_sheets.split_name("森林面積率 (国土に占める%)") == ("森林面積率", "国土に占める%")
        and build_sheets._strip_pct_from_unit("国土に占める%", "% of land", "ja") == "国土に占める"
        and build_sheets._strip_pct_from_unit("年率 %", "% a year", "ja") == "年率"
        and build_sheets._strip_pct_from_unit("%", "%", "ja") == ""
        and build_sheets.split_name("Population (people)") == ("Population", "people")
        and build_sheets.split_name("Time-zone regions") == ("Time-zone regions", "")
    )
    _rec(ja_split_ok, "split_name() handles Japanese full-width parentheses （...） and trailing % units")

    # 3. English site_en.arb sheet keys match committed English pages (except deliberate sheetMapAttribution wording)
    en_s = site_i18n.strings("en", ROOT)
    en_fr_short = (ROOT / "countries/fr/index.html").read_text(encoding="utf-8")
    en_fr_full = (ROOT / "countries/fr/all/index.html").read_text(encoding="utf-8")
    en_unchanged_checks = [
        en_s["sheetFromGameBack"] in en_fr_short,
        en_s["sheetFromGameStatus"] in en_fr_short,
        en_s["sheetBackToSummary"] in en_fr_full,
        en_s["sheetSubnavAria"] in en_fr_full,
        en_s["sheetMapHintLocal"] in en_fr_short,
        en_s["sheetMapHintWorld"] in en_fr_short,
        en_s["sheetMapCaptionFr"] in en_fr_short,
        en_s["sheetMapAttribution"] == "Map: Natural Earth 1:50m, public domain.",
        site_i18n.fill(en_s["sheetStandoutHeading"], country="France") in en_fr_short,
        site_i18n.fill(en_s["sheetPlayCardHeading"], country="France") in en_fr_short,
        en_s["sheetSectionSize"] in en_fr_short,
        en_s["sheetSectionPeopleCities"] in en_fr_full,
    ]
    _rec(all(en_unchanged_checks), "English sheet* keys match committed English country sheets (with sheetMapAttribution='Map: Natural Earth 1:50m, public domain.')")

    # Fixture German sheet* translations (small self-contained fixture, not real pipeline output)
    de_sheet_fixture = {
        "sheetTitleShort": "{country} — Sorting Geography",
        "sheetTitleFull": "Alle Fakten über {country} — Sorting Geography",
        "sheetMetaDescription": "Echte Fakten und weltweite Ranglisten für {country} aus Sorting Geography: Fläche, Grenzen, Menschen, Wirtschaft, Ernährung und Energie.",
        "sheetFromGameBack": "Zurück zum Spiel",
        "sheetFromGameStatus": "Aus dem Spiel geöffnet",
        "sheetSubnavAria": "Ansicht des Länderblatts",
        "sheetBackToSummary": "Zurück zur Übersicht",
        "sheetBreadcrumbCountries": "Länder",
        "sheetMetaRegion": "Region",
        "sheetMetaBorders": "Grenzen",
        "sheetBordersNoneIsland": "Keine (Insel)",
        "sheetMapToggleAria": "Zwischen Nahansicht und Weltkarte von {country} wechseln",
        "sheetMapLocalAriaWithCapital": "Lagekarte von {country} mit {capital}.",
        "sheetMapLocalAria": "Lagekarte von {country}.",
        "sheetMapWorldAria": "Weltkarte mit der Lage von {country}.",
        "sheetMapHintLocal": "Karte antippen für Weltansicht",
        "sheetMapHintWorld": "Karte antippen zum Heranzoomen",
        "sheetMapCaptionDefault": "{country}, wie das Spiel es zählt.",
        "sheetMapCaptionAu": "Australisches Festland und Tasmanien gezeigt.",
        "sheetMapCaptionFr": "Kontinentales Frankreich und Korsika gezeigt; Zahlen gelten für das ganze Land.",
        "sheetMapCaptionNl": "Europäische Niederlande gezeigt.",
        "sheetMapCaptionUs": "Die 50 Bundesstaaten gezeigt.",
        "sheetMapCaptionZa": "Südafrikanisches Festland gezeigt.",
        "sheetMapAttribution": "Karte: Natural Earth 1:50m, gemeinfrei.",
        "sheetStandoutHeading": "Worin {country} herausragt",
        "sheetRankBadge": "{rank}",
        "sheetRankOfTotal": "{rank} von {total}",
        "sheetRankOfTotalTied": "{rank} von {total}, geteilt mit {tied}",
        "sheetNoData": "Keine Daten",
        "sheetNotRanked": "Nicht eingestuft",
        "sheetAxisOverrideForeignBornShare": "Anteil im Ausland Geborener",
        "sheetSeeAllFacts": "Alle {count} Fakten über {country} ansehen",
        "sheetShowingHighlights": "Zeigt {shown} Höhepunkte für {country}.",
        "sheetHowRankFootnote": "Der Rang zählt vom höchsten Wert unter den Ländern mit Daten: 1. ist am höchsten. Gleichstände teilen sich einen Rang. Datenversion {version}, {date}.",
        "sheetPlayCardHeading": "Sortiere {country} gegen vier andere",
        "sheetPlayCardCountAll": "Das Spiel hat Zahlen für {country} zu allen {total} Fragen.",
        "sheetPlayCardCountPartial": "Das Spiel hat Zahlen für {country} zu {have} von {total} Fragen.",
        "sheetSectionSize": "Größe, Meer und Grenzen",
        "sheetSectionHeightWater": "Höhe und Wasser",
        "sheetSectionLand": "Land, Wald und Äcker",
        "sheetSectionPeopleCities": "Menschen und Städte",
        "sheetSectionEconomy": "Wirtschaft und Arbeit",
        "sheetSectionGovernment": "Regierung",
        "sheetSectionFarming": "Landwirtschaft und Fischerei",
        "sheetSectionFood": "Lebensmittelversorgung",
        "sheetSectionEnergy": "Energie und Emissionen",
        "sheetSectionTransport": "Verkehr",
        "sheetSectionPlay": "Fußball und Schach",
        "sheetSectionShortLand": "Land und Höhe",
        "sheetSectionShortPeople": "Menschen",
        "sheetSectionShortWork": "Essen, Energie und Verkehr",
        "sheetSectionOther": "Weitere Messwerte",
        "sheetNoteLabelDifferentDefinitions": "Unterschiedliche Definitionen",
        "sheetNoteLabelDifferentYears": "Unterschiedliche Jahre",
        "sheetNoteLabelDifferentSourcesYears": "Unterschiedliche Quellen und Jahre",
        "sheetNoteLabelWhyExceed100Pct": "Warum der Wert über 100 % liegen kann",
        "sheetNoteLabelWhyExceeds100": "Warum der Wert über 100 liegt",
        "sheetNoteLabelWhyBelow40Pct": "Warum der Anteil unter 40 % liegt",
        "sheetNoteForestAgriBarren": "Waldfläche und landwirtschaftliche Fläche überlappen sich mit Wüste und blankem Fels.",
        "sheetNoteAgriBarren": "Landwirtschaftliche Fläche überlappt sich mit Wüste und blankem Fels.",
        "sheetNotePastureBarren": "Weideland überlappt sich mit Wüste und blankem Fels.",
        "sheetNoteWaterStressGt100": "Süßwasserverbrauch kann 100 % übersteigen, wenn Entsalzung genutzt wird.",
        "sheetNoteEnergySelfSufficiencyGt100": "Energie-Selbstversorgung übersteigt 100 bei Nettoexporteuren.",
        "sheetNoteForeignBornShareVsPop": "Anteil im Ausland Geborener nutzt 2020er Zahlen, Bevölkerung 2023.",
        "sheetNoteEmigrantsPctVsPop": "Anteil im Ausland Lebender nutzt 2020er Zahlen, Bevölkerung 2023.",
        "sheetNotePopGrowthVsComponents": "Geburten und Sterbefälle stammen aus unterschiedlichen Quellen und Jahren.",
        "sheetNoteLargestCityGtUrban": "Größte Stadt und Stadtbevölkerung nutzen unterschiedliche Stadtgrenzen.",
        "sheetNoteCapitalGtUrban": "Hauptstadtbevölkerung und Stadtbevölkerung nutzen unterschiedliche Definitionen.",
        "sheetNoteLandNeighboursZeroBoundary": "Landgrenzen in km zählen auch nicht-souveräne Gebiete.",
        "sheetNoteForestPctVsArea": "Waldanteil stammt aus 2020, Landfläche aus 2023.",
        "sheetNoteMaizeWheatGtCereal": "Weizen stammt aus 2022, Mais und Getreide aus 2023.",
        "sheetNoteWheatGtCereal": "Weizen stammt aus 2022, Getreide aus 2023.",
        "sheetNoteFemaleShareBelow40": "Ein hoher Anteil männlicher Arbeitsmigranten senkt den Frauenanteil unter 40 %.",
        "sheetUndatedEdition": "Ausgabe {edition}, ohne Jahresangabe",
    }
    assert set(de_sheet_fixture) == set(site_i18n.SHEET_KEYS)

    def _make_i18n_fixture_game() -> pathlib.Path:
        g = pathlib.Path(tempfile.mkdtemp(prefix="sg-i18n-sheets-game-"))
        isos_u = ["DE", "FR", "IL", "JP"]
        roster = {
            "countries": {
                "DE": {"name": "Germany"},
                "FR": {"name": "France"},
                "IL": {"name": "Israel"},
                "JP": {"name": "Japan"},
            }
        }
        axes_spec = [
            ("land_area_km2", "Land area (km²)", "sortAxisLandAreaUnits", "axisTopLandArea",
             {"DE": 349390.0, "FR": 547557.0, "IL": 21640.0, "JP": 364500.0}, "World Bank WDI"),
            ("population", "Population (people)", "sortAxisPopulationUnits", "axisTopPopulation",
             {"DE": 84482267.0, "FR": 68170228.0, "IL": 9756700.0, "JP": 124516650.0}, "World Bank WDI"),
            ("gdp_total_usd", "Total GDP (US$)", "sortAxisGdpTotalUnits", "axisTopGdpTotal",
             {"DE": 4525703903628.0, "FR": 3051831611385.0, "IL": 513611000000.0, "JP": 4204494805569.0}, "World Bank WDI"),
            ("forest_pct", "Forest cover (% of land)", "sortAxisForestUnits", "axisTopForest",
             {"DE": 32.7, "FR": 31.5, "IL": None, "JP": 68.4}, "World Bank WDI"),
            ("foreign_born_share_pct", "People born abroad (%)", "sortAxisForeignBornShareUnits", "axisTopForeignBornShare",
             {"DE": 18.8, "FR": 13.1, "IL": 22.6, "JP": 2.2}, "UN DESA International Migrant Stock 2024"),
        ]
        axes_spec.append(("time_zone_count", _TZ_LABEL, "sortAxisTimeZonesUnits", "axisTopLandArea", {i: 1 for i in isos_u}, "IANA Time Zone Database 2026a"))
        ds_axes: dict[str, dict] = {}
        for ax, _lbl, _k, _tk, vals, src_decl in axes_spec:
            ds_axes[ax] = {}
            for iso in isos_u:
                if vals[iso] is None:
                    continue
                ds_axes[ax][iso] = {
                    "sort_value": vals[iso],
                    "verification": {
                        "declared_source": src_decl,
                        "vintage": "2023",
                        "source_url": "https://data.worldbank.org/indicator/TEST",
                    },
                }
        dataset = {
            "version": "dataset-v14-fixture",
            "axes": ds_axes,
            "facets": {
                "continent": {"DE": "Europe", "FR": "Europe", "IL": "Asia", "JP": "Asia"},
                "un_region": {"DE": "Europe", "FR": "Europe", "IL": "Asia", "JP": "Asia"},
            },
            "attributes": {
                "capital_lat": {"DE": 52.52, "FR": 48.85, "IL": None, "JP": 35.68},
                "capital_lon": {"DE": 13.40, "FR": 2.35, "IL": None, "JP": 139.69},
            },
            "field_sets": {
                "land_neighbours": {"DE": ["FR"], "FR": ["DE", "GF"], "IL": [], "JP": []},
                "time_zones": {"DE": ["Europe/Berlin"], "FR": ["Europe/Paris"], "IL": ["Asia/Jerusalem"], "JP": ["Asia/Tokyo"]},
            },
        }
        geo = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"ISO_A2_EH": iso, "NAME": roster["countries"][iso]["name"], "TYPE": "Sovereign country"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[8.0, 8.0], [12.0, 8.0], [12.0, 12.0], [8.0, 12.0], [8.0, 8.0]]],
                    },
                }
                for iso in isos_u
            ],
        }

        def _w(rel: str, content: str) -> None:
            fp = g / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")

        _w("pipeline/content/dataset.json", json.dumps(dataset))
        _w("pipeline/content/version-log.json", json.dumps([{"version": "dataset-v14-fixture", "at": "2026-12-02"}]))
        _w("pipeline/roster/countries.json", json.dumps(roster))
        _w("pipeline/axes.yaml", "axes:\n" + "".join(f"  {ax}:\n    web_republish: allowed\n" for ax, *_ in axes_spec))
        _w("pipeline/fields.yaml", "fields:\n")
        _w("pipeline/fact_consistency_allowlist.yaml", "entries:\n")
        _w("pipeline/sources/geometry/ne_50m_admin_0_countries.geojson", json.dumps(geo))
        _write_fixture_map_api(_w)
        _w("pipeline/sources/geonames/capital_name.csv", "iso_alpha2,value\nDE,Berlin\nFR,Paris\nJP,Tokyo\n")
        _w("pipeline/capitals/capital_details.json", "{}")
        _w("app/assets/data/dataset_runtime.json", '{"capital_details": {}}')
        _w(build_sheets.CAPITALS_I18N_JSON, json.dumps({
            "capitals": {
                "DE": {"en": "Berlin", "de": "Berlin"},
                "FR": {"en": "Paris", "de": "Paris"},
                "JP": {"en": "Tokyo", "de": "Tokio"},
            }
        }))
        _w(build_sheets.COUNTRY_NAMES_DART, (
            "const Map<String, Map<String, String>> kCountryNames = {\n"
            "  'de': {'DE': 'Deutschland', 'FR': 'Frankreich', 'IL': 'Israel', 'JP': 'Japan'},\n"
            "};\n"
        ))
        puzzle_entries = "\n".join(
            f"  '{ax}': PuzzleAxis(nameUnitsKey: '{k}', topKey: '{tk}'),"
            for ax, _lbl, k, tk, _v, _s in axes_spec
        )
        _w("app/lib/play/puzzle.dart", f"const Map<String, PuzzleAxis> kAxisRegistry = {{\n{puzzle_entries}\n}};\n")
        _w("packages/sort_platform/l10n/app_en.arb", json.dumps({
            "appTitle": "Sorting Geography",
            "countryCardCapital": "Capital",
            "sortAxisTimeZonesUnits": "Time-zone regions",
            "boardCapTop": "▲ {word}",
            "axisTopPopulation": "MOST",
            **{k: lbl for _ax, lbl, k, _tk, _v, _s in axes_spec},
        }))
        _w("packages/sort_platform/l10n/app_de.arb", json.dumps({
            "appTitle": "Sorting Geography",
            "countryCardCapital": "Hauptstadt",
            "countryCardRegionEurope": "Europa",
            "countryCardRegionAsia": "Asien",
            "sortAxisTimeZonesUnits": "Zeitzonen-Regionen",
            "boardCapTop": "▲ {word}",
            "axisTopLandArea": "AM GRÖSSTEN",
            "axisTopPopulation": "AM MEISTEN",
            "axisTopGdpTotal": "AM HÖCHSTEN",
            "axisTopForest": "AM HÖCHSTEN",
            "axisTopForeignBornShare": "AM HÖCHSTEN",
            "sortAxisLandAreaUnits": "Landfläche (km²)",
            "sortAxisPopulationUnits": "Bevölkerung (Einwohner)",
            "sortAxisGdpTotalUnits": "BIP gesamt (US$)",
            "sortAxisGdpTotalUnitsFull": "Bruttoinlandsprodukt (BIP), gesamt (US$)",
            "sortAxisForestUnits": "Waldfläche (% der Landfläche)",
            "sortAxisForeignBornShareUnits": "Im Ausland Geborene (%)",
        }))
        for iso in ("de", "fr", "il", "jp"):
            _w(f"app/assets/flags/{iso}.svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 3"></svg>')
        _w(
            build_sheets.SHEET_URL_DART,
            "const Set<String> kCountrySheetLanguages = <String>{'en'};\n"
            "const Set<String> kCountrySheetCountries = <String>{'de', 'fr', 'il', 'jp'};\n",
        )
        _w("scripts/accuracy_gate.py", "raise SystemExit(0)\n")
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "fixture"]):
            subprocess.run(["git", "-C", str(g), *cmd], check=True)
        return g

    g = _make_i18n_fixture_game()
    root = copy_site(copy_assets=True, copy_countries="skip")
    try:
        # Match fixture country count in src/facts.json
        fp = root / build_sheets.FACTS_FILE
        facts = json.loads(fp.read_text(encoding="utf-8"))
        facts["countries"] = 4
        fp.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")

        # Add complete fixture sheet* keys to site_de.arb, and partial (1 key missing) to site_fr.arb
        de_arb_p = site_i18n.arb_path("de", root)
        de_arb = json.loads(de_arb_p.read_text(encoding="utf-8"))
        de_arb.update(de_sheet_fixture)
        de_arb_p.write_text(json.dumps(de_arb, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        fr_arb_p = site_i18n.arb_path("fr", root)
        fr_arb_orig = fr_arb_p.read_text(encoding="utf-8")
        fr_arb = json.loads(fr_arb_orig)
        fr_partial = {k: v for k, v in de_sheet_fixture.items() if k != "sheetMapAttribution"}
        fr_arb.update(fr_partial)
        # The real site_fr.arb now carries every sheet* key (12-12): drop one so fr really is partial.
        fr_arb.pop("sheetMapAttribution", None)
        fr_arb_p.write_text(json.dumps(fr_arb, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        site_i18n._load.cache_clear()

        # Verify site_i18n.strings() rejects partial sheet* keys (OPTIONAL_GROUPS all-or-nothing)
        partial_rejected = False
        try:
            site_i18n.strings("fr", root)
        except SystemExit:
            partial_rejected = True
        _rec(partial_rejected, "site_i18n.strings() rejects language with 1 missing sheet* key")

        # 4. Held language ('de') + incomplete language ('fr'): build() builds de (held in .assetsignore, no hreflang) and skips fr
        lf = root / site_i18n.LANGS_FILE
        ldata = json.loads(lf.read_text(encoding="utf-8"))
        ldata["sheets_published"] = ["de", "fr"]
        ldata["sheets_served"] = []
        lf.write_text(json.dumps(ldata, indent=2) + "\n", encoding="utf-8")

        build_sheets.build(g, ref="main", root=root)

        # fr (missing 1 sheet key) must NOT be built
        fr_not_built = not (root / "fr/countries").exists() and not (root / "src/sheets_manifest_fr.json").exists()
        _rec(fr_not_built, "language with 1 missing sheet key ('fr') is not built")

        # Restore site_fr.arb before running whole-site build_launch.check() below
        fr_arb_p.write_text(fr_arb_orig, encoding="utf-8")
        site_i18n._load.cache_clear()
        # The real site_fr.arb is complete, so fr would now count as publishable: list only the built de.
        ldata["sheets_published"] = ["de"]
        lf.write_text(json.dumps(ldata, indent=2) + "\n", encoding="utf-8")

        # de IS built and held via /de/countries/ in .assetsignore
        ai_lines = set((root / ".assetsignore").read_text(encoding="utf-8").split())
        de_short_html = (root / "de/countries/fr/index.html").read_text(encoding="utf-8")
        de_full_html = (root / "de/countries/fr/all/index.html").read_text(encoding="utf-8")
        de_il_short = (root / "de/countries/il/index.html").read_text(encoding="utf-8")
        de_il_full = (root / "de/countries/il/all/index.html").read_text(encoding="utf-8")
        en_short_html = (root / "countries/fr/index.html").read_text(encoding="utf-8")

        held_parts = {
            "/de/countries/ in .assetsignore": "/de/countries/" in ai_lines,
            "/de/ not in .assetsignore": "/de/" not in ai_lines,
            "no hreflang on de short": "hreflang=" not in de_short_html,
            "no hreflang on de full": "hreflang=" not in de_full_html,
            "no hreflang on en short": "hreflang=" not in en_short_html,
            "de manifest written": (root / "src/sheets_manifest_de.json").is_file(),
        }
        held_check = build_sheets.check(root)
        held_check_game = build_sheets.check_game(g, ref="main", root=root)
        held_parts["check() clean"] = not held_check
        held_parts["check_game() clean"] = not held_check_game
        held_ok = all(held_parts.values())
        if not held_ok:
            print("   held-de detail:", [k for k, v in held_parts.items() if not v], held_check[:3], held_check_game[:3])
        _rec(held_ok, "held language ('de') is in .assetsignore (/de/countries/), absent from hreflang, and passes checks")

        # Subpath .assetsignore honoured by build_i18n, build_sitemap, build_features
        subpath_ok = (
            "/de/countries/" in build_i18n.assetsignore_text(root).splitlines()
            and "de/index.html" in build_sitemap.indexable_pages(root)
            and not any("/countries/" in p for p in build_sitemap.indexable_pages(root))
            and not build_features.is_served(root / "de/countries/fr/index.html", root)
            and build_features.is_served(root / "de/index.html", root)
        )
        _rec(subpath_ok, "subpath /de/countries/ in .assetsignore kept by build_i18n and honoured by build_sitemap & build_features")

        # No English sheet word left on built German page; CLDR numbers, German date, German ordinals, *UnitsFull, missing capital (IL), links right
        forbidden_en_sheet_words = [
            "Back to the game", "Opened from the game", "Back to the summary", "Country sheet view",
            "Where ", " stands out", "See all ", "Showing ", "Rank counts from",
            "Sort ", "against four others", "The game has figures", "Tap the map",
            "No data", "Not ranked", "None (island)", "Time-zone regions", "▲ MOST",
            "<span>Capital</span>", "<span>Borders</span>", "Size, sea and borders",
            "People and cities", "Land area", "Population", "Total GDP", "Forest cover",
            "Share of people born abroad", "Map: Natural Earth",
        ]
        leaked = [w for w in forbidden_en_sheet_words if w in de_short_html or w in de_full_html or w in de_il_full]
        de_features_ok = (
            not leaked
            and '<html lang="de">' in de_short_html
            and 'href="../../../style.css"' in de_short_html
            and 'href="../../#notify"' in de_short_html
            and 'href="../../support/"' in de_short_html
            and 'href="../../../credits.html"' in de_short_html
            and 'href="../../../../style.css"' in de_full_html
            and 'href="../../../#notify"' in de_full_html
            and "2. Dezember 2026" in de_short_html
            and "547.557" in de_short_html
            and "Bruttoinlandsprodukt (BIP), gesamt" in de_short_html
            and "1. von 4" in de_short_html
            and "Französisch-Guayana" in de_short_html
            and "<span>Hauptstadt</span>" not in de_il_short
            and "Keine Daten" in de_il_full
            and "Nicht eingestuft" in de_il_full
            and "Tokio" in (root / "de/countries/jp/index.html").read_text(encoding="utf-8")
        )
        _rec(de_features_ok, "built German pages have no English sheet words, right links/CLDR/ordinals/*UnitsFull/no-capital(IL)",
             f"leaked={leaked}")

        # Per-language page check still catches faults on a German page
        saved_de = de_short_html
        (root / "de/countries/fr/index.html").write_text(
            de_short_html.replace("Zurück zum Spiel", "Wrong text", 1), encoding="utf-8"
        )
        fault_caught = bool(build_sheets.check(root))
        (root / "de/countries/fr/index.html").write_text(saved_de, encoding="utf-8")
        _rec(fault_caught, "per-language sheet checks catch mutated German back-to-game text")

        # 5. Served language ('de'): present in hreflang both ways (short<->short, full<->full), removed from .assetsignore, passes reciprocity
        ldata["sheets_published"] = ["de"]
        ldata["sheets_served"] = ["de"]
        lf.write_text(json.dumps(ldata, indent=2) + "\n", encoding="utf-8")

        build_sheets.build(g, ref="main", root=root)
        ai_served = set((root / ".assetsignore").read_text(encoding="utf-8").split())
        en_s_html = (root / "countries/fr/index.html").read_text(encoding="utf-8")
        de_s_html = (root / "de/countries/fr/index.html").read_text(encoding="utf-8")
        en_f_html = (root / "countries/fr/all/index.html").read_text(encoding="utf-8")
        de_f_html = (root / "de/countries/fr/all/index.html").read_text(encoding="utf-8")
        want_short_en = '<link rel="alternate" hreflang="en" href="https://sortinggeography.com/countries/fr/">'
        want_short_de = '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/countries/fr/">'
        want_short_xd = '<link rel="alternate" hreflang="x-default" href="https://sortinggeography.com/countries/fr/">'
        want_full_en = '<link rel="alternate" hreflang="en" href="https://sortinggeography.com/countries/fr/all/">'
        want_full_de = '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/countries/fr/all/">'
        want_full_xd = '<link rel="alternate" hreflang="x-default" href="https://sortinggeography.com/countries/fr/all/">'
        served_ok = (
            "/de/countries/" not in ai_served
            and all(x in en_s_html and x in de_s_html for x in (want_short_en, want_short_de, want_short_xd))
            and all(x in en_f_html and x in de_f_html for x in (want_full_en, want_full_de, want_full_xd))
            and not build_sheets.check(root)
            and not build_seo.reciprocity(root)
            and not build_launch.check(root)
        )
        _rec(served_ok, "served language ('de') removed from .assetsignore, present in reciprocal hreflang both ways, passes sheets/seo/launch checks")
    finally:
        site_i18n._load.cache_clear()
        shutil.rmtree(g)
        shutil.rmtree(root)


_check_sheets_i18n()


# ---- the country-sheet caches follow the rules, not only the page text -------------
# build_sheets keeps parsed pages and abbreviation answers between checks (the same
# 3,120 pages are checked again in many cases). Each answer depends on the page text
# AND on module values: a rule changed between two checks of the same text must give
# the fresh answer, never the one kept from before. Added after the 504 cases above,
# so their order (and the CI shard each one runs in) is unchanged.
@_solo_case("sheet186: cache: abbreviation rule changed between two checks of the same page")
def _check_abbreviation_cache_follows_rules() -> None:
    text = (ROOT / "countries/us/index.html").read_text(encoding="utf-8")
    rel = "countries/us/index.html"
    i = next(n for n, (short, _f, _m) in enumerate(build_sheets.ABBREVIATIONS) if short == "GDP")
    saved = build_sheets.ABBREVIATIONS[i]
    try:
        before = build_sheets._check_page_abbreviations(rel, build_sheets._parse_sheet_html(text))
        build_sheets.ABBREVIATIONS[i] = (saved[0], saved[1], "always")   # GDP must now always be spelled out
        after = build_sheets._check_page_abbreviations(rel, build_sheets._parse_sheet_html(text))
    finally:
        build_sheets.ABBREVIATIONS[i] = saved
    restored = build_sheets._check_page_abbreviations(rel, build_sheets._parse_sheet_html(text))
    want = f"{rel}: unexpanded abbreviation 'GDP' (spell out as 'gross domestic product')"
    ok = not before and want in after and not restored
    extra = "" if ok else f"  <- before={before!r} after={after!r} restored={restored!r}"
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'red  ' if want in after else 'green'} "
          f"cache: GDP made 'always' between two checks of the same US page goes red, green again once restored{extra}")
    if not ok:
        failures.append("sheet186: cache: abbreviation rule changed between two checks of the same page")


@_solo_case("sheet186: cache: parser value (SITE) changed between two parses of the same page")
def _check_parse_cache_follows_parser_values() -> None:
    text = (ROOT / "countries/us/index.html").read_text(encoding="utf-8")

    def fresh() -> dict:
        # The same parse with no cache at all.
        p = build_sheets._SheetHTMLParser()
        p.feed(text)
        p.close()
        return p.__dict__

    saved = build_sheets.SITE
    try:
        before = build_sheets._parse_sheet_html(text).external_resources
        build_sheets.SITE = "https://example.invalid"   # every hreflang link is now off-site
        after = build_sheets._parse_sheet_html(text).__dict__
        want = fresh()
    finally:
        build_sheets.SITE = saved
    restored = build_sheets._parse_sheet_html(text).external_resources
    ok = (not before and after == want and bool(want["external_resources"])
          and restored == before)
    extra = "" if ok else (f"  <- before={before[:2]!r} after={after['external_resources'][:2]!r} "
                           f"fresh={want['external_resources'][:2]!r} restored={restored[:2]!r}")
    print(f"{'ok  ' if ok else 'FAIL'} sheet186 {'red  ' if after['external_resources'] else 'green'} "
          f"cache: SITE changed between two parses of the same US page gives the fresh parse "
          f"(hreflang links off-site), the old one once restored{extra}")
    if not ok:
        failures.append("sheet186: cache: parser value (SITE) changed between two parses of the same page")


_check_abbreviation_cache_follows_rules()
_check_parse_cache_follows_parser_values()

def read_failed(failed_file: pathlib.Path) -> list[str]:
    if not failed_file.is_file():
        return []
    seen: list[str] = []
    seen_set: set[str] = set()
    for line in failed_file.read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if name and name not in seen_set:
            seen.append(name)
            seen_set.add(name)
    return seen


def write_failed(failed_file: pathlib.Path, names: list[str]) -> None:
    if not names:
        if failed_file.exists():
            failed_file.unlink()
        return
    failed_file.parent.mkdir(parents=True, exist_ok=True)
    failed_file.write_text("\n".join(names) + "\n", encoding="utf-8")


def _default_failed_file() -> pathlib.Path:
    env_path = os.environ.get("SITE_TESTS_FAILED_FILE")
    return pathlib.Path(env_path) if env_path else DEFAULT_FAILED_FILE


def parse_shard(text: str) -> tuple[int, int]:
    """'2/4' -> (2, 4): the second of four shards."""
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", text)
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        raise ValueError(f"--shard wants K/N with 1 <= K <= N, got {text!r}")
    return int(m.group(1)), int(m.group(2))


def shard_cases(
    cases: list[tuple[str, Callable[[], None]]], shard: tuple[int, int]
) -> list[tuple[str, Callable[[], None]]]:
    """Every Nth case, starting at the Kth: the N shards together run every case exactly once."""
    k, n = shard
    return [c for i, c in enumerate(cases) if i % n == k - 1]


def run_cases(
    cases: list[tuple[str, Callable[[], None]]] | None = None,
    *,
    only: str | None = None,
    failed_only: bool = False,
    failed_file: pathlib.Path | None = None,
    shard: tuple[int, int] | None = None,
) -> int:
    every_case = CASES if cases is None else list(cases)
    all_cases = every_case if shard is None else shard_cases(every_case, shard)
    rec_path = _default_failed_file() if failed_file is None else failed_file
    known = {n for n, _ in all_cases}
    recorded = read_failed(rec_path)
    prev_failed = [n for n in recorded if n in known]
    # A recorded failure in another shard is kept for that shard, not dropped.
    elsewhere = [] if shard is None else [n for n in recorded if n not in known and n in {m for m, _ in every_case}]
    for gone in (n for n in recorded if n not in known and n not in elsewhere):
        print(f"note dropped a recorded failure whose case no longer exists: {gone}")
    if shard is not None:
        print(f"shard {shard[0]}/{shard[1]}: {len(all_cases)} of {len(every_case)} cases")
    failures.clear()

    timings: list[tuple[str, float]] = []
    ran_names: list[str] = []
    failed_now: list[str] = []

    def _exec(name: str, fn: Callable[[], None]) -> bool:
        before = len(failures)
        t0 = time.monotonic()
        try:
            fn()
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt):
                raise
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
        dt = time.monotonic() - t0
        timings.append((name, dt))
        ran_names.append(name)
        is_bad = len(failures) > before
        if is_bad and name not in failed_now:
            failed_now.append(name)
        return not is_bad

    def _order_by_prev(
        case_list: list[tuple[str, Callable[[], None]]],
        names: list[str],
    ) -> list[tuple[str, Callable[[], None]]]:
        by_name: dict[str, list[tuple[str, Callable[[], None]]]] = {}
        for item in case_list:
            by_name.setdefault(item[0], []).append(item)
        ordered: list[tuple[str, Callable[[], None]]] = []
        for n in names:
            ordered.extend(by_name.get(n, ()))
        return ordered

    stopped_early: str | None = None

    if only is not None or failed_only:
        if failed_only:
            if not prev_failed:
                write_failed(rec_path, [])
                print("ok   no previously failed cases recorded")
                return 0
            selected = _order_by_prev(all_cases, prev_failed)
            if only is not None:
                selected = [(n, fn) for n, fn in selected if only in n]
        else:
            selected = [(n, fn) for n, fn in all_cases if only in n]
        if not selected:
            print(f"FAIL --only {only!r} matched 0 cases")
            return 1
        for name, fn in selected:
            _exec(name, fn)
    else:
        prev_set = set(prev_failed)
        rerun_first = _order_by_prev(all_cases, prev_failed)
        remaining = [(n, fn) for n, fn in all_cases if n not in prev_set]
        for name, fn in rerun_first:
            if not _exec(name, fn):
                stopped_early = name
                print(f"STOP previously failed case failed again: {name}")
                break
        if stopped_early is None:
            for name, fn in remaining:
                _exec(name, fn)

    ran_set = set(ran_names)
    failed_set = set(failed_now)
    new_recorded = list(dict.fromkeys(
        failed_now + [n for n in prev_failed if n not in ran_set and n not in failed_set] + elsewhere
    ))
    write_failed(rec_path, new_recorded)

    if timings:
        top = sorted(timings, key=lambda item: item[1], reverse=True)[:10]
        print("\nSlowest cases (top 10):")
        for cname, sec in top:
            print(f"  {sec:6.2f}s  {cname}")

    print(f"\nran {len(ran_names)} case(s)" + ("" if shard is None else f" (shard {shard[0]}/{shard[1]} of {len(every_case)})"))
    if failures:
        print(f"\n{len(failures)} mutation case(s) wrong:")
        for f in failures:
            print("  " + f)
        return 1
    print("\nok   every break went red, every clean case stayed green")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Run website guard mutation checks.")
    ap.add_argument("--only", default=None, help="Run only cases whose name contains TEXT (fails if none match).")
    ap.add_argument("--failed", action="store_true", help="Run only cases that failed in the last run.")
    ap.add_argument("--shard", default=None, type=_shard_arg, metavar="K/N",
                    help="Run only every Nth case, starting at the Kth (CI runs shards 1/N..N/N side by side).")
    ap.add_argument("--count", action="store_true",
                    help="Print how many cases there are (and per shard, with --shard-count N), run none.")
    ap.add_argument("--shard-count", default=None, type=int, metavar="N",
                    help="With --count: also print each of N shards' case count and check they add up.")
    return ap.parse_args(argv)


def _shard_arg(text: str) -> tuple[int, int]:
    try:
        return parse_shard(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def count_cases(shards: int | None) -> int:
    """Case counts, for CI to prove its shards cover every case exactly once."""
    names = [n for n, _ in CASES]
    print(f"cases: {len(names)}")
    if not shards:
        return 0
    seen: list[str] = []
    for k in range(1, shards + 1):
        part = [n for n, _ in shard_cases(CASES, (k, shards))]
        print(f"shard {k}/{shards}: {len(part)}")
        seen += part
    if sorted(seen) != sorted(names):
        print(f"FAIL the {shards} shards do not cover every case exactly once")
        return 1
    print(f"ok   {shards} shards cover all {len(names)} cases exactly once")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.count:
        return count_cases(args.shard_count)
    return run_cases(only=args.only, failed_only=args.failed, shard=args.shard)


if __name__ == "__main__":
    sys.exit(main())
