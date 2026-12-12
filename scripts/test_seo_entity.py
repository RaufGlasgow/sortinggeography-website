#!/usr/bin/env python3
"""Entity JSON-LD, BreadcrumbList, and OG share-image tests (with mutation proof).

Verifies:
  1. On the real site (ROOT):
     - JSON-LD parses on every home page and carries WebSite, Organization (with
       NO sameAs), and ["MobileApplication", "VideoGame"] linked via @id, with
       inLanguage equal to src/facts.json "languages", no rating/review fields,
       and store URLs on app.installUrl only at or after release.
     - Every non-home page carries a BreadcrumbList (Home > page).
     - Every served page carries og:image pointing at an existing 1200x630 PNG,
       og:image:width/height/alt, og:locale, and twitter:card=summary_large_image.
  2. Mutation cases (on isolated temp copies using the committed OG PNG, so no
     Pillow dependency is needed in CI):
     - baseline rebuilt copy -> GREEN
     - drop operatingSystem -> RED
     - add aggregateRating -> RED
     - add review -> RED
     - og image missing -> RED
     - og image wrong dimensions -> RED
     - Organization carries sameAs -> RED
     - store URL in JSON-LD before release (app.installUrl / Organization.sameAs) -> RED
     - app.inLanguage set to page language string instead of facts.json languages -> RED
     - post-launch build includes app.installUrl and passes checks -> GREEN
     - BreadcrumbList removed from sub-page -> RED
     - stale seo:head region -> RED
  3. Separate build_og_image generator test: runs only when Pillow is importable;
     otherwise skips with a printed reason and does NOT count as a pass.

    python3 scripts/test_seo_entity.py
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import struct
import sys
import tempfile
import zlib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import build_launch  # noqa: E402
import build_og_image  # noqa: E402
import build_seo  # noqa: E402
import check_platform  # noqa: E402

failures: list[str] = []
passed = 0
skipped = 0

SAMPLE_PAGES = (
    "index.html",
    "de/index.html",
    "support/index.html",
    "privacy/index.html",
    "terms/index.html",
    "press/index.html",
    "credits.html",
    "testers/index.html",
    "de/support/index.html",
    "de/privacy/index.html",
    "answers/daily-geography-game-like-worldle/index.html",
    "de/answers/daily-geography-game-like-worldle/index.html",
    "countries/fr/index.html",
    "countries/fr/all/index.html",
)


def record(tag: str, ok: bool, detail: str) -> None:
    global passed
    print(f"{'ok  ' if ok else 'FAIL'} {tag:8s} {detail}")
    if ok:
        passed += 1
    else:
        failures.append(f"{tag}: {detail}")


def record_skip(tag: str, detail: str) -> None:
    global skipped
    skipped += 1
    print(f"skip {tag:8s} {detail}")


def make_tiny_png(width: int, height: int) -> bytes:
    """Minimal valid PNG with the requested IHDR dimensions (stdlib only)."""
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_rows = b"".join(b"\x00" + b"\x10\x3a\x22" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw_rows))
        + chunk(b"IEND", b"")
    )


HREFLANG_RE = re.compile(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">')


def _rel_from_url(href: str) -> str | None:
    prefix = build_seo.SITE + "/"
    if not href.startswith(prefix):
        return None
    path = href[len(prefix):]
    if not path or path.endswith("/"):
        return path + "index.html"
    return path


def fixture_pages() -> list[str]:
    """SAMPLE_PAGES closed under every hreflang target they reference."""
    seen: list[str] = []
    seen_set: set[str] = set()
    queue = list(SAMPLE_PAGES)
    while queue:
        rel = queue.pop(0)
        if rel in seen_set:
            continue
        seen_set.add(rel)
        seen.append(rel)
        src = ROOT / rel
        if not src.is_file():
            continue
        text = src.read_text(encoding="utf-8")
        for _lang, href in HREFLANG_RE.findall(text):
            target = _rel_from_url(href)
            if target and target not in seen_set:
                queue.append(target)
    return seen


def make_fixture(now_ms: int | None = None) -> pathlib.Path:
    """Copy a representative slice of the site (and the committed OG PNG) into a temp dir."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-seo-entity-"))
    shutil.copy2(ROOT / "style.css", tmp / "style.css")

    (tmp / "images/og").mkdir(parents=True)
    shutil.copy2(ROOT / "images/app-icon-1024.png", tmp / "images/app-icon-1024.png")
    shutil.copy2(ROOT / build_seo.OG_IMAGE_REL, tmp / build_seo.OG_IMAGE_REL)

    (tmp / "src").mkdir(parents=True)
    shutil.copy2(ROOT / "src/facts.json", tmp / "src/facts.json")
    shutil.copy2(ROOT / "src/launch.js", tmp / "src/launch.js")

    for rel in fixture_pages():
        src = ROOT / rel
        if src.is_file():
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    build_seo.build(tmp, now_ms=now_ms)
    return tmp


def mutate_ld(root: pathlib.Path, rel: str, transform) -> None:
    p = root / rel
    text = p.read_text(encoding="utf-8")
    m = re.search(r'(<script type="application/ld\+json">)(.*?)(</script>)', text, re.S)
    if not m:
        raise RuntimeError(f"no JSON-LD script found in {rel}")
    data = json.loads(m.group(2))
    transform(data)
    new_json = json.dumps(data, ensure_ascii=False, sort_keys=True)
    p.write_text(text[:m.start(2)] + new_json + text[m.end(2):], encoding="utf-8")


def find_node(ld: dict, wanted_type: str) -> dict:
    nodes = ld.get("@graph", [ld])
    for n in nodes:
        t = n.get("@type")
        if t == wanted_type or (isinstance(t, list) and wanted_type in t):
            return n
    raise RuntimeError(f"node of type {wanted_type!r} not found")


# ---- 1. Optional build_og_image check (runs only if Pillow is importable) ---
def test_build_og_image() -> None:
    try:
        import PIL  # noqa: F401
    except ImportError:
        record_skip("gen", "build_og_image skipped (Pillow not installed)")
        return

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-og-test-"))
    try:
        shutil.copy2(ROOT / "style.css", tmp / "style.css")
        (tmp / "images").mkdir(parents=True)
        shutil.copy2(ROOT / "images/app-icon-1024.png", tmp / "images/app-icon-1024.png")
        shutil.copytree(ROOT / "fonts", tmp / "fonts")
        build_og_image.build(tmp)
        dims = build_seo.png_dimensions(tmp / build_seo.OG_IMAGE_REL)
        record("gen", dims == (1200, 630), f"build_og_image produces 1200x630 PNG (got {dims})")
    finally:
        shutil.rmtree(tmp)


# ---- 2. Real site checks ----------------------------------------------------
def check_real_site() -> None:
    want_langs = build_seo.app_languages(ROOT)
    post = build_seo.is_post_launch(ROOT)
    all_pages = build_seo.pages(ROOT)
    home_pages = [p for p in all_pages if build_seo.is_home(str(p.relative_to(ROOT)))]
    sub_pages = [p for p in all_pages if not build_seo.is_home(str(p.relative_to(ROOT)))]

    record("site", len(home_pages) >= 1 and len(sub_pages) >= 5,
           f"discovered {len(home_pages)} home pages and {len(sub_pages)} sub-pages")

    entity_errs = build_seo.check_entity(ROOT)
    record("site", not entity_errs,
           "real site entity JSON-LD, BreadcrumbList, and 1200x630 og:image"
           + ("" if not entity_errs else f" ({len(entity_errs)} errors; first: {entity_errs[0]})"))

    stale_errs = build_seo.check(ROOT)
    record("site", not stale_errs,
           "real site build_seo.check(ROOT) clean"
           + ("" if not stale_errs else f" ({len(stale_errs)} errors; first: {stale_errs[0]})"))

    # Explicit assertion on every home page: Organization has NO sameAs,
    # app.inLanguage == facts.json languages, and pre-launch has no store URLs.
    home_bad: list[str] = []
    for p in home_pages:
        rel = str(p.relative_to(ROOT))
        blocks, errs = build_seo._extract_ld_blocks(p.read_text(encoding="utf-8"))
        if errs:
            home_bad.append(f"{rel}: {errs[0]}")
            continue
        nodes = build_seo._nodes_in(blocks)
        orgs = [n for n in nodes if "Organization" in build_seo._types_of(n)]
        apps = [n for n in nodes if {"MobileApplication", "VideoGame"}.issubset(build_seo._types_of(n))]
        if not orgs or "sameAs" in orgs[0]:
            home_bad.append(f"{rel}: Organization must have no sameAs")
        if not apps or apps[0].get("inLanguage") != want_langs:
            home_bad.append(f"{rel}: app.inLanguage != {want_langs!r}")
        if not post and apps and ("installUrl" in apps[0] or "sameAs" in apps[0]):
            home_bad.append(f"{rel}: app has store URL before release")
    record("site", not home_bad,
           f"all {len(home_pages)} home pages: no Organization.sameAs, app.inLanguage={want_langs}, release-gated store URLs"
           + ("" if not home_bad else f" ({home_bad[0]})"))


# ---- 3. Isolated fixture + mutation proof (RED / GREEN) ---------------------
def run_mutations() -> None:
    release_ms = build_launch.release_ms(ROOT)
    pre_ms = release_ms - 60_000
    post_ms = release_ms

    # Baseline pre-launch fixture passes check_entity, check, and check_platform.
    base = make_fixture(now_ms=pre_ms)
    try:
        ent = build_seo.check_entity(base, now_ms=pre_ms)
        full = build_seo.check(base, now_ms=pre_ms)
        plat = check_platform.check(check_platform.targets(base), base)
        record("fixture", not ent and not full and not plat,
               "rebuilt pre-launch fixture passes check_entity, check, and check_platform"
               + ("" if not (ent or full or plat) else f" (first: {(ent + full + plat)[0]})"))
    finally:
        shutil.rmtree(base)

    # Post-launch fixture includes app.installUrl (both stores) and passes checks.
    post_fix = make_fixture(now_ms=post_ms)
    try:
        blocks, _ = build_seo._extract_ld_blocks((post_fix / "index.html").read_text(encoding="utf-8"))
        app = find_node(blocks[0], "MobileApplication")
        org = find_node(blocks[0], "Organization")
        ent = build_seo.check_entity(post_fix, now_ms=post_ms)
        full = build_seo.check(post_fix, now_ms=post_ms)
        ok_post = (
            not ent
            and not full
            and "sameAs" not in org
            and app.get("installUrl") == build_seo.store_urls()
        )
        record("fixture", ok_post,
               "post-launch fixture puts store URLs on app.installUrl (no Organization.sameAs) and passes checks"
               + ("" if ok_post else f" (ent={ent}, full={full}, app.installUrl={app.get('installUrl')!r})"))
    finally:
        shutil.rmtree(post_fix)

    def mut_case(name: str, mutate, expect_red: bool = True, use_full_check: bool = False,
                 now_ms: int = pre_ms) -> None:
        tmp = make_fixture(now_ms=now_ms)
        try:
            mutate(tmp)
            errs = build_seo.check(tmp, now_ms=now_ms) if use_full_check else build_seo.check_entity(tmp, now_ms=now_ms)
            red = bool(errs)
        finally:
            shutil.rmtree(tmp)
        ok = red == expect_red
        record("mutate", ok, f"{'red  ' if red else 'green'} {name}")

    # Required mutation 1: drop operatingSystem -> red
    def drop_os(r: pathlib.Path) -> None:
        mutate_ld(r, "index.html", lambda ld: find_node(ld, "MobileApplication").pop("operatingSystem"))

    mut_case("drop operatingSystem from home JSON-LD", drop_os, expect_red=True)

    # Required mutation 2: add aggregateRating -> red
    def add_rating(r: pathlib.Path) -> None:
        def fn(ld: dict) -> None:
            find_node(ld, "MobileApplication")["aggregateRating"] = {
                "@type": "AggregateRating",
                "ratingValue": "4.9",
                "ratingCount": "12",
            }
        mutate_ld(r, "index.html", fn)

    mut_case("add aggregateRating to home JSON-LD", add_rating, expect_red=True)

    # Extra mutation: add review -> red
    def add_review(r: pathlib.Path) -> None:
        mutate_ld(r, "index.html", lambda ld: find_node(ld, "MobileApplication").__setitem__("review", []))

    mut_case("add review to home JSON-LD", add_review, expect_red=True)

    # Required mutation 3: og image missing -> red
    mut_case("delete images/og/og-1200x630.png", lambda r: (r / build_seo.OG_IMAGE_REL).unlink(), expect_red=True)

    # Extra mutation: og image wrong dimensions -> red
    mut_case(
        "replace og image with 100x100 PNG",
        lambda r: (r / build_seo.OG_IMAGE_REL).write_bytes(make_tiny_png(100, 100)),
        expect_red=True,
    )

    # Finding 4: Organization carries sameAs -> red
    def add_org_same_as(r: pathlib.Path) -> None:
        mutate_ld(r, "index.html", lambda ld: find_node(ld, "Organization").__setitem__("sameAs", ["https://sortinghistory.com"]))

    mut_case("add sameAs to Organization node", add_org_same_as, expect_red=True)

    # Finding 4: store URL in JSON-LD before release -> red
    def add_store_url_pre(r: pathlib.Path) -> None:
        mutate_ld(
            r, "index.html",
            lambda ld: find_node(ld, "MobileApplication").__setitem__("installUrl", build_seo.store_urls()),
        )

    mut_case("store URL in app.installUrl JSON-LD before release", add_store_url_pre, expect_red=True)

    def add_store_url_org_pre(r: pathlib.Path) -> None:
        mutate_ld(
            r, "index.html",
            lambda ld: find_node(ld, "Organization").__setitem__("sameAs", build_seo.store_urls()),
        )

    mut_case("store URL in Organization.sameAs JSON-LD before release", add_store_url_org_pre, expect_red=True)

    # Finding 8: app.inLanguage set to page language string instead of facts.json languages -> red
    def wrong_app_lang(r: pathlib.Path) -> None:
        mutate_ld(r, "de/index.html", lambda ld: find_node(ld, "MobileApplication").__setitem__("inLanguage", "de"))

    mut_case("app.inLanguage set to page language ('de') instead of facts.json languages", wrong_app_lang, expect_red=True)

    # Extra mutation: remove BreadcrumbList on sub-page -> red
    def drop_breadcrumb(r: pathlib.Path) -> None:
        p = r / "support/index.html"
        p.write_text(
            re.sub(r'<script type="application/ld\+json">.*?</script>', "", p.read_text(encoding="utf-8"), flags=re.S),
            encoding="utf-8",
        )

    mut_case("remove BreadcrumbList from support/index.html", drop_breadcrumb, expect_red=True)

    # Extra mutation: stale seo:head region caught by build_seo.check -> red
    def stale_region(r: pathlib.Path) -> None:
        p = r / "press/index.html"
        p.write_text(
            p.read_text(encoding="utf-8").replace('content="en_US"', 'content="en_GB"', 1),
            encoding="utf-8",
        )

    mut_case("hand-edit og:locale in press/index.html (stale region)", stale_region, expect_red=True, use_full_check=True)

    # Translated country sheets: reciprocal hreflang (served), og:locale=de_DE, BreadcrumbList -> /de/,
    # held translated sheet carries no hreflang, and broken reciprocity goes red.
    def test_translated_sheet_seo() -> None:
        tmp = make_fixture(now_ms=pre_ms)
        try:
            en_short = (tmp / "countries/fr/index.html").read_text(encoding="utf-8")
            en_full = (tmp / "countries/fr/all/index.html").read_text(encoding="utf-8")
            # The built pages already carry their real hreflang alternates (8 languages served):
            # strip them so the fixture holds exactly the alternates it adds below, and the
            # mutation's single removal really breaks reciprocity.
            _alt = re.compile(r'\n?<link rel="alternate" hreflang="[^"]+" href="[^"]+">')
            en_short, en_full = _alt.sub("", en_short), _alt.sub("", en_full)
            # This fixture models one served (de) and one held (ja, short page only) translation,
            # written below: drop every copied translated fr page first so only those take part.
            for lang_dir in tmp.iterdir():
                if lang_dir.is_dir() and (lang_dir / "countries/fr").is_dir():
                    shutil.rmtree(lang_dir / "countries/fr")
            short_alts = (
                '\n<link rel="alternate" hreflang="en" href="https://sortinggeography.com/countries/fr/">'
                '\n<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/countries/fr/">'
                '\n<link rel="alternate" hreflang="x-default" href="https://sortinggeography.com/countries/fr/">'
            )
            full_alts = (
                '\n<link rel="alternate" hreflang="en" href="https://sortinggeography.com/countries/fr/all/">'
                '\n<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/countries/fr/all/">'
                '\n<link rel="alternate" hreflang="x-default" href="https://sortinggeography.com/countries/fr/all/">'
            )
            (tmp / "countries/fr/index.html").write_text(
                en_short.replace('<link rel="stylesheet" href="../../style.css">', '<link rel="stylesheet" href="../../style.css">' + short_alts, 1),
                encoding="utf-8",
            )
            (tmp / "countries/fr/all/index.html").write_text(
                en_full.replace('<link rel="stylesheet" href="../../../style.css">', '<link rel="stylesheet" href="../../../style.css">' + full_alts, 1),
                encoding="utf-8",
            )
            de_short_p = tmp / "de/countries/fr/index.html"
            de_full_p = tmp / "de/countries/fr/all/index.html"
            de_short_p.parent.mkdir(parents=True, exist_ok=True)
            de_full_p.parent.mkdir(parents=True, exist_ok=True)
            de_short_p.write_text(
                en_short.replace('<html lang="en">', '<html lang="de">', 1)
                .replace('<link rel="stylesheet" href="../../style.css">', '<link rel="stylesheet" href="../../../style.css">' + short_alts, 1),
                encoding="utf-8",
            )
            de_full_p.write_text(
                en_full.replace('<html lang="en">', '<html lang="de">', 1)
                .replace('<link rel="stylesheet" href="../../../style.css">', '<link rel="stylesheet" href="../../../../style.css">' + full_alts, 1),
                encoding="utf-8",
            )
            # Held translated sheet (ja) carries NO hreflang alternates.
            ja_short_p = tmp / "ja/countries/fr/index.html"
            ja_short_p.parent.mkdir(parents=True, exist_ok=True)
            ja_short_p.write_text(
                en_short.replace('<html lang="en">', '<html lang="ja">', 1)
                .replace('<link rel="stylesheet" href="../../style.css">', '<link rel="stylesheet" href="../../../style.css">', 1),
                encoding="utf-8",
            )
            build_seo.build(tmp, now_ms=pre_ms)
            errs = build_seo.check(tmp, now_ms=pre_ms)
            de_text = de_short_p.read_text(encoding="utf-8")
            de_blocks, _ = build_seo._extract_ld_blocks(de_text)
            crumb = find_node(de_blocks[0], "BreadcrumbList")
            ok_served = (
                not errs
                and '<meta property="og:locale" content="de_DE">' in de_text
                and crumb["itemListElement"][0]["item"] == "https://sortinggeography.com/de/"
            )
            record(
                "fixture",
                ok_served,
                "served translated country sheets pass hreflang reciprocity, og:locale=de_DE, /de/ breadcrumb; held sheet has no hreflang"
                + ("" if ok_served else f" (errs={errs[:2]})"),
            )

            # Mutate: drop hreflang="de" from English short sheet -> reciprocity check goes RED.
            (tmp / "countries/fr/index.html").write_text(
                (tmp / "countries/fr/index.html").read_text(encoding="utf-8").replace(
                    '<link rel="alternate" hreflang="de" href="https://sortinggeography.com/de/countries/fr/">', "", 1
                ),
                encoding="utf-8",
            )
            broken = build_seo.reciprocity(tmp)
            record("mutate", bool(broken), f"{'red  ' if broken else 'green'} non-reciprocal hreflang between /countries/fr/ and /de/countries/fr/")
        finally:
            shutil.rmtree(tmp)

    test_translated_sheet_seo()


if __name__ == "__main__":
    test_build_og_image()
    run_mutations()
    check_real_site()
    if failures:
        print(f"FAIL seo_entity: {len(failures)} failure(s): {failures[0]}")
        sys.exit(1)
    skip_note = f", {skipped} skipped" if skipped else ""
    print(f"ok   seo_entity: {passed} checks passed{skip_note}")
