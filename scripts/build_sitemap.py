#!/usr/bin/env python3
"""Generate and check sitemap.xml from the site's served, indexable pages.

Includes only served HTML pages (excluding .assetsignore entries, held site
languages, non-canonical language privacy copies, and any page with a robots
noindex meta tag). Each <url> carries <lastmod> equal to the file's last git
commit date (`git log -1 --format=%cs -- <file>`).

    python3 scripts/build_sitemap.py          # write sitemap.xml
    python3 scripts/build_sitemap.py --check  # CI: sitemap matches served pages & dates
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import site_i18n  # noqa: E402

SITE = "https://sortinggeography.com"
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
IGNORED_DIRS = {"docs", "src", "scripts", "node_modules", ".git", ".github", ".wrangler", "functions"}
ENGLISH_ORDER = (
    "index.html",
    "support/index.html",
    "privacy/index.html",
    "terms/index.html",
    "press/index.html",
    "credits.html",
)
ENGLISH_PRIVACY_COPY = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,4})?/privacy/index\.html$")
NOINDEX_META = re.compile(
    r'<meta\b(?=[^>]*\bname\s*=\s*["\']robots["\'])(?=[^>]*\bcontent\s*=\s*["\'][^"\']*\bnoindex\b)[^>]*>',
    re.I,
)
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def assetsignore_entries(root: pathlib.Path = ROOT) -> set[str]:
    p = root / ".assetsignore"
    if not p.is_file():
        return set()
    return {
        ln.strip().strip("/")
        for ln in p.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }


def url_of(rel: str) -> str:
    if rel == "index.html":
        return SITE + "/"
    if rel.endswith("/index.html"):
        return f"{SITE}/{rel[:-len('index.html')]}"
    return f"{SITE}/{rel}"


def is_noindex(html_text: str) -> bool:
    return bool(NOINDEX_META.search(html_text))


def held_language_folders(root: pathlib.Path = ROOT) -> set[str]:
    served = set(site_i18n.served(root))
    return {site_i18n.folder(lg).rstrip("/") for lg in site_i18n.GAME_LOCALES if lg not in served}


def indexable_pages(root: pathlib.Path = ROOT) -> list[str]:
    """Return repo-relative paths of all served, indexable HTML pages in stable order."""
    ignored_top = assetsignore_entries(root)
    held_langs = held_language_folders(root)
    found: list[str] = []
    for p in sorted(root.rglob("*.html")):
        rel_path = p.relative_to(root)
        parts = rel_path.parts
        if set(parts) & IGNORED_DIRS:
            continue
        if parts[0].startswith(".") or parts[0] in ignored_top:
            continue
        if len(parts) > 1 and parts[0] in held_langs:
            continue
        rel = rel_path.as_posix()
        if ENGLISH_PRIVACY_COPY.fullmatch(rel):
            continue
        if is_noindex(p.read_text(encoding="utf-8")):
            continue
        found.append(rel)

    rank = {rel: i for i, rel in enumerate(ENGLISH_ORDER)}
    served_lang_rank = {site_i18n.folder(lg).rstrip("/"): i for i, lg in enumerate(site_i18n.served(root))}

    def sort_key(rel: str) -> tuple[int, int, str]:
        if rel in rank:
            return (0, rank[rel], rel)
        top = rel.split("/", 1)[0]
        if top in served_lang_rank:
            return (2, served_lang_rank[top], rel)
        return (1, 0, rel)

    return sorted(found, key=sort_key)


def lastmod_of(rel: str, git_root: pathlib.Path) -> str:
    r = subprocess.run(
        ["git", "-C", str(git_root), "log", "-1", "--format=%cs", "--", rel],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise SystemExit(f"git log failed for {rel}: {r.stderr.strip()}")
    date = r.stdout.strip()
    if not ISO_DATE.fullmatch(date):
        raise SystemExit(f"git log returned no commit date for {rel} (commit the file first)")
    return date


def render(root: pathlib.Path = ROOT, git_root: pathlib.Path | None = None) -> str:
    groot = git_root if git_root is not None else root
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<urlset xmlns="{SITEMAP_NS}">',
    ]
    for rel in indexable_pages(root):
        loc = url_of(rel)
        lastmod = lastmod_of(rel, groot)
        lines.append(f"  <url><loc>{loc}</loc><lastmod>{lastmod}</lastmod></url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


def check(root: pathlib.Path = ROOT, git_root: pathlib.Path | None = None) -> list[str]:
    bad: list[str] = []
    sm_path = root / "sitemap.xml"
    if not sm_path.is_file():
        return ["sitemap.xml is missing; run scripts/build_sitemap.py"]
    raw = sm_path.read_text(encoding="utf-8")

    # XML structure + per-entry validation
    try:
        tree = ET.fromstring(raw)
    except ET.ParseError as e:
        return [f"sitemap.xml: invalid XML ({e})"]

    ns = {"s": SITEMAP_NS}
    held_langs = held_language_folders(root)
    for url_el in tree.findall("s:url", ns):
        loc_el = url_el.find("s:loc", ns)
        lm_el = url_el.find("s:lastmod", ns)
        loc = (loc_el.text or "").strip() if loc_el is not None else ""
        lm = (lm_el.text or "").strip() if lm_el is not None else ""
        if not loc.startswith(SITE + "/"):
            bad.append(f"sitemap.xml: invalid <loc> {loc!r}")
            continue
        path_part = loc[len(SITE) + 1:]
        first_seg = path_part.split("/", 1)[0] if path_part else ""
        if first_seg in held_langs:
            bad.append(f"sitemap.xml: lists held language URL {loc}")
        if not ISO_DATE.fullmatch(lm):
            bad.append(f"sitemap.xml: {loc} missing valid YYYY-MM-DD <lastmod> (got {lm!r})")

    # Robots.txt consistency
    robots_path = root / "robots.txt"
    want_sitemap_line = f"Sitemap: {SITE}/sitemap.xml"
    if not robots_path.is_file() or want_sitemap_line not in robots_path.read_text(encoding="utf-8").splitlines():
        bad.append(f"robots.txt: missing {want_sitemap_line!r}")

    # Exact match against generated sitemap
    groot = git_root if git_root is not None else (root if (root / ".git").exists() else ROOT)
    expected = render(root, git_root=groot)
    if raw != expected:
        bad.append("sitemap.xml is stale or differs from served indexable pages; run scripts/build_sitemap.py")
    return bad


def build(root: pathlib.Path = ROOT, git_root: pathlib.Path | None = None) -> None:
    content = render(root, git_root=git_root)
    sm_path = root / "sitemap.xml"
    if not sm_path.exists() or sm_path.read_text(encoding="utf-8") != content:
        sm_path.write_text(content, encoding="utf-8")
        print("wrote sitemap.xml")


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        problems = check()
        if problems:
            print("sitemap check FAILED:")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        print(f"ok   sitemap.xml current ({len(indexable_pages())} URLs with git lastmod)")
    else:
        build()
