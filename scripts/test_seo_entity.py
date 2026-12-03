#!/usr/bin/env python3
"""Entity JSON-LD, BreadcrumbList, and OG share-image tests (with mutation proof).

Verifies:
  1. On the real site (ROOT):
     - JSON-LD parses on every home page and carries WebSite, Organization,
       and ["MobileApplication", "VideoGame"] linked via @id, with all
       required fields and no rating/review fields.
     - Organization.sameAs equals non-None build_launch.STORES URLs +
       https://sortinghistory.com.
     - Every non-home page carries a BreadcrumbList (Home > page).
     - Every served page carries og:image pointing at an existing 1200x630 PNG,
       og:image:width/height/alt, og:locale, and twitter:card=summary_large_image.
  2. Mutation cases (on isolated temp copies, never touching ROOT):
     - baseline rebuilt copy -> GREEN (and build_og_image produces 1200x630 PNG)
     - drop operatingSystem -> RED
     - add aggregateRating -> RED
     - add review -> RED
     - og image missing -> RED
     - og image wrong dimensions -> RED
     - Organization.sameAs missing sortinghistory.com -> RED
     - BreadcrumbList removed from sub-page -> RED
     - stale seo:head region -> RED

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
    "countries/fr/index.html",
    "countries/fr/all/index.html",
)


def record(tag: str, ok: bool, detail: str) -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {tag:8s} {detail}")
    if not ok:
        failures.append(f"{tag}: {detail}")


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


def make_fixture() -> pathlib.Path:
    """Copy a representative slice of the site into a temp dir and build OG + SEO."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-seo-entity-"))
    shutil.copy2(ROOT / "style.css", tmp / "style.css")

    # Copy images/app-icon-1024.png and fonts/ so build_og_image runs cleanly in tmp.
    (tmp / "images").mkdir(parents=True)
    shutil.copy2(ROOT / "images/app-icon-1024.png", tmp / "images/app-icon-1024.png")
    shutil.copytree(ROOT / "fonts", tmp / "fonts")

    for rel in SAMPLE_PAGES:
        src = ROOT / rel
        if src.is_file():
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    build_og_image.build(tmp)
    build_seo.build(tmp)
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


# ---- 1. Real site checks ----------------------------------------------------
def check_real_site() -> None:
    expected_same_as = [u for _k, _n, u in build_launch.STORES if u] + ["https://sortinghistory.com"]
    all_pages = build_seo.pages(ROOT)
    home_pages = [p for p in all_pages if build_seo.is_home(str(p.relative_to(ROOT)))]
    sub_pages = [p for p in all_pages if not build_seo.is_home(str(p.relative_to(ROOT)))]

    record("site", len(home_pages) >= 1 and len(sub_pages) >= 5,
           f"discovered {len(home_pages)} home pages and {len(sub_pages)} sub-pages")

    # Direct check of build_seo.check_entity(ROOT) and build_seo.check(ROOT).
    entity_errs = build_seo.check_entity(ROOT)
    record("site", not entity_errs,
           "real site entity JSON-LD, BreadcrumbList, and 1200x630 og:image"
           + ("" if not entity_errs else f" ({len(entity_errs)} errors; first: {entity_errs[0]})"))

    stale_errs = build_seo.check(ROOT)
    record("site", not stale_errs,
           "real site build_seo.check(ROOT) clean"
           + ("" if not stale_errs else f" ({len(stale_errs)} errors; first: {stale_errs[0]})"))

    # Explicit assertion on every home page's sameAs matching build_launch.STORES.
    same_as_bad: list[str] = []
    for p in home_pages:
        rel = str(p.relative_to(ROOT))
        blocks, errs = build_seo._extract_ld_blocks(p.read_text(encoding="utf-8"))
        if errs:
            same_as_bad.append(f"{rel}: {errs[0]}")
            continue
        nodes = build_seo._nodes_in(blocks)
        orgs = [n for n in nodes if "Organization" in build_seo._types_of(n)]
        if not orgs or orgs[0].get("sameAs") != expected_same_as:
            same_as_bad.append(f"{rel}: sameAs mismatch")
    record("site", not same_as_bad,
           f"sameAs on all {len(home_pages)} home pages equals non-None STORES + sortinghistory.com"
           + ("" if not same_as_bad else f" ({same_as_bad[0]})"))


# ---- 2. Isolated fixture + mutation proof (RED / GREEN) ---------------------
def run_mutations() -> None:
    # Baseline: generator builds OG PNG + SEO regions cleanly and passes all checks.
    base = make_fixture()
    try:
        og_path = base / build_seo.OG_IMAGE_REL
        dims = build_seo.png_dimensions(og_path)
        record("gen", dims == (1200, 630), f"build_og_image produces 1200x630 PNG (got {dims})")

        ent = build_seo.check_entity(base)
        full = build_seo.check(base)
        plat = check_platform.check(check_platform.targets(base), base)
        record("fixture", not ent and not full and not plat,
               "rebuilt fixture passes check_entity, check, and check_platform"
               + ("" if not (ent or full or plat) else f" (first: {(ent + full + plat)[0]})"))
    finally:
        shutil.rmtree(base)

    def mut_case(name: str, mutate, expect_red: bool = True, use_full_check: bool = False) -> None:
        tmp = make_fixture()
        try:
            mutate(tmp)
            errs = build_seo.check(tmp) if use_full_check else build_seo.check_entity(tmp)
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

    # Extra mutation: sameAs drops sortinghistory.com -> red
    def drop_sister(r: pathlib.Path) -> None:
        def fn(ld: dict) -> None:
            org = find_node(ld, "Organization")
            org["sameAs"] = [u for u in org["sameAs"] if "sortinghistory.com" not in u]
        mutate_ld(r, "index.html", fn)

    mut_case("drop sortinghistory.com from Organization.sameAs", drop_sister, expect_red=True)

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


if __name__ == "__main__":
    run_mutations()
    check_real_site()
    if failures:
        print(f"FAIL seo_entity: {len(failures)} failure(s): {failures[0]}")
        sys.exit(1)
    print("ok   seo_entity: entity JSON-LD, BreadcrumbList, 1200x630 og:image, and mutation cases passed")
