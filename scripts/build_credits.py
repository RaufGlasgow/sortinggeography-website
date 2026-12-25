#!/usr/bin/env python3
"""Generate credits.html from the SHIPPED dataset's own verification receipts.

Every value in Sorting Geography carries its source, that source's URL and its
publication year. This page is that record, rendered — not a hand-written list
that drifts from what the app actually ships.

Attribution is not optional politeness here: World Bank WDI, Our World in Data
and GeoNames all ship under CC BY, which REQUIRES credit. An app-store release
without this page is a licence breach.

    python3 scripts/build_credits.py --game ../Sorting-Geography [--ref origin/main]

Only a game version whose own accuracy check passes may be read (scripts/game_accuracy.py).
"""
from __future__ import annotations

import html
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit, unquote, parse_qsl, urlencode, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import game_accuracy  # noqa: E402
import site_i18n  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "credits.html"

AXIS_LABELS: dict[str, str] = {
    "corruption_cpi": "clean government",
    "press_freedom": "free speech and media",
}

FORBIDDEN_LABELS: tuple[str, ...] = (
    "corruption cpi",
    "press freedom",
)


def check(root: Path | None = None) -> list[str]:
    """Verify credits.html does not expose forbidden retired axis names."""
    p = (root / "credits.html") if root is not None else OUT
    if not p.is_file():
        return [f"{p}: missing"]
    low = p.read_text(encoding="utf-8").lower()
    bad: list[str] = []
    for label in FORBIDDEN_LABELS:
        if label in low:
            bad.append(f"credits.html: forbidden retired label {label!r} appears in public credits")
    return bad


def credit_url(url: str) -> str:
    """One indicator credit covers its country filters; preserve every other URL."""
    parts = urlsplit(url)
    if parts.hostname != "data.worldbank.org":
        return url
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "locations"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def collect(dataset: dict, specs: dict | None = None) -> dict[str, dict]:
    """Every cell's named publisher, plus every selected source's operands."""
    out: dict[str, dict] = {}
    def sources(source):
        if not isinstance(source, dict):
            return
        if source.get("producer") and source.get("url"):
            yield source["producer"], source["url"]
        if isinstance(source.get("divide_by"), dict):
            yield from sources(source["divide_by"])
        for operand in source.get("derived_by", {}).get("inputs", []):
            if isinstance(operand, str) and operand.startswith("https://"):
                parts = urlsplit(operand)
                # A derived input can have a different publisher from the output
                # (e.g. geoBoundaries vs GSHHG). Do not assign the output's name
                # to somebody else's file. Its host and filename identify it.
                yield parts.netloc + "/" + unquote(parts.path.rsplit("/", 1)[-1]), operand
    for axis_id, countries in sorted(dataset.get("axes", {}).items()):
        citations = set()
        for iso, rec in countries.items():
            v = rec.get("verification") or {}
            for receipt in v.get("sources", []):
                if receipt.get("result") == "confirmed":
                    citations.add((receipt["source_id"], credit_url(receipt["source_url"])))
            if not v.get("sources") and v.get("declared_source"):
                citations.add((v["declared_source"], credit_url(v.get("source_url", ""))))
            publisher = (specs or {}).get(axis_id, {}).get("publisher", {})
            selected = publisher.get("country_sources", {}).get(iso, publisher)
            citations.update((name, credit_url(url)) for name, url in sources(selected))
        if citations:
            first = sorted(citations)[0]
            out[axis_id] = {"source": first[0], "url": first[1], "citations": sorted(citations)}
    return out


def render(axis_sources: dict[str, dict], version: str, labels: dict | None = None) -> str:
    by_source: dict[tuple[str, str], list[str]] = defaultdict(list)
    for axis_id, info in axis_sources.items():
        for source, url in info.get("citations", [(info["source"], info["url"])]):
            by_source[(source, url)].append(axis_id)
    rows = []
    for (source, url), axes in sorted(by_source.items()):
        pretty = ", ".join(
            f'<span data-axis="{html.escape(a)}">{html.escape((labels or {}).get(a, AXIS_LABELS.get(a, a.replace("_", " "))))}</span>'
            for a in sorted(set(axes)))
        link = (f'<a href="{html.escape(url)}" rel="noopener noreferrer nofollow">'
                f'{html.escape(source)}</a>') if url else html.escape(source)
        rows.append(f'    <tr><td>{link}</td><td class="axes">{pretty}</td></tr>')
    return TEMPLATE.format(rows="\n".join(rows), n_axes=len(axis_sources),
                           n_sources=len(by_source), version=html.escape(version))


def translated(page: str, lang: str) -> str:
    """Use game-supplied headings; explicitly identify untranslated licence prose."""
    s = site_i18n.strings(lang)
    page = page.replace('<html lang="en">', f'<html lang="{lang}">')
    page = page.replace('<title>Data sources —', f'<title>{html.escape(s["navDataSources"])} —')
    page = page.replace('<main class="prose">', '<main class="prose" lang="en">')
    page = page.replace('<h1>Where the numbers come from</h1>',
                        f'<h1 lang="{lang}">{html.escape(s["navDataSources"])}</h1>')
    page = page.replace('href="style.css"', 'href="../style.css"')
    for route in ("terms/", "press/"):
        page = page.replace(f'href="{route}"', f'href="../{route}"')
    # Every available navigation/description string comes from the game ARBs.
    page = page.replace('<a href="./">Home</a>', f'<a href="./">{html.escape(s["answersLinkHome"])}</a>')
    for route, key in (("support/", "navSupport"), ("privacy/", "navPrivacy"),
                       ("press/", "navPress"), ("terms/", "navTerms")):
        pattern = r'(<a href="(?:\.\./)?' + re.escape(route) + r'">)[^<]*(</a>)'
        page = re.sub(pattern, lambda m: m[1] + html.escape(s[key]) + m[2], page)
    description = re.sub(r'<[^>]+>', '', s["supportSourcesText"])
    page = page.replace('content="Every figure in Sorting Geography, and where it came from."',
                        f'content="{html.escape(description, quote=True)}"')
    page = page.replace('<th>Source</th>', f'<th>{html.escape(s["navDataSources"])}</th>')
    page = page.replace('<th>Used for</th>', '<th lang="en">Used for</th>')
    return page


TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Data sources — Sorting Geography</title>
<meta name="description" content="Every figure in Sorting Geography, and where it came from.">
<!-- seo:head --><!-- /seo:head -->
<link rel="stylesheet" href="style.css">
</head>
<body>
<header class="bar">
  <a class="wordmark" href="./">Sorting&nbsp;Geography</a>
  <nav><a href="./">Home</a> <a href="support/">Support</a> <a href="privacy/">Privacy</a></nav>
</header>

<main class="prose">
  <h1>Where the numbers come from</h1>
  <p class="lede">
    Sorting Geography is a game about real figures, so every value in the game comes
    from a published source. This page lists each one: the organisation that published
    it and a link to that publication.
  </p>
  <p>
    It is generated from the dataset the app actually ships — currently
    <strong>{n_axes} measures</strong> drawn from <strong>{n_sources} sources</strong>
    (dataset <code>{version}</code>) — not maintained by hand, so it cannot drift
    from what you see in the game.
  </p>
  <p>
    Where a figure is redistributed by an intermediary, both are named: "FAO (via
    World Bank WDI)" means the World Bank republished the FAO's number, and both
    deserve the credit.
  </p>

  <table class="sources">
    <thead><tr><th>Source</th><th>Used for</th></tr></thead>
    <tbody>
{rows}
    </tbody>
  </table>

  <h2>Licences</h2>
  <p>
    Most of this data is published under
    <a href="https://creativecommons.org/licenses/by/4.0/" rel="noopener noreferrer">CC BY 4.0</a>,
    which permits reuse with attribution — this page is that attribution. Some sources
    carry their own terms, and a few restrict commercial use; where that is so we either
    hold permission or the measure does not ship. We would rather lose a question than
    use a figure we have no right to.
  </p>
  <p>
    Country outlines come from <a href="https://www.naturalearthdata.com/" rel="noopener noreferrer">Natural Earth</a>
    (public domain). Place names and capitals come from
    <a href="https://www.geonames.org/" rel="noopener noreferrer">GeoNames</a> (CC BY 4.0).
    Time-zone data comes from the <a href="https://www.iana.org/time-zones" rel="noopener noreferrer">IANA Time Zone Database</a> (public domain).
  </p>

  <h2>Found something wrong?</h2>
  <p>
    Data goes stale and sources revise their figures. If a number looks wrong, say so
    and we will check it against the source and correct it — every value is traceable
    to exactly one publication, which is what makes that possible.
  </p>
</main>

<footer class="bar foot">
  <span>Sorting Geography</span>
  <nav><a href="support/">Support</a> <a href="privacy/">Privacy</a> <a href="terms/">Terms</a> <a href="press/">Press</a> <a href="credits.html">Data sources</a></nav>
</footer>
</body>
</html>
"""


def main(argv: list[str]) -> int:
    args = dict(zip(argv[1::2], argv[2::2]))
    if len(argv) % 2 == 0 or "--game" not in args or set(args) - {"--game", "--ref"}:
        print("usage: build_credits.py --game PATH [--ref REF]", file=sys.stderr)
        return 2
    try:
        commit = game_accuracy.proven(Path(args["--game"]), args.get("--ref", "origin/main"))
    except game_accuracy.NotProven as e:
        print(f"build_credits FAILED: {e}", file=sys.stderr)
        return 1
    data = json.loads(subprocess.run(
        ["git", "-C", args["--game"], "show", f"{commit}:pipeline/content/dataset.json"],
        capture_output=True, check=True).stdout)
    specs = {}
    for axis in data["axes"]:
        raw = subprocess.run(["git", "-C", args["--game"], "show",
                              f"{commit}:pipeline/accuracy/specs/{axis}.json"],
                             capture_output=True, check=True).stdout
        specs[axis] = json.loads(raw)
    axis_sources = collect(data, specs)
    if not axis_sources:
        print("no verification receipts found — refusing to write a page "
              "that claims sources it cannot show", file=sys.stderr)
        return 1
    puzzle = subprocess.run(["git", "-C", args["--game"], "show",
                             f"{commit}:app/lib/play/puzzle.dart"], capture_output=True, check=True, text=True).stdout
    axis_keys = dict(re.findall(r"'([a-z0-9_]+)':\s*PuzzleAxis\(\s*nameUnitsKey:\s*'([A-Za-z0-9]+)'", puzzle))
    def localized_labels(lang):
        raw = site_i18n.game_app_arb(Path(args["--game"]), commit, lang)
        if raw is None:
            raise SystemExit(f"missing game question labels for {lang}")
        arb = json.loads(raw[1])
        return {q: arb[axis_keys[q]] for q in axis_sources}
    page = render(axis_sources, data.get("version", "unknown"), localized_labels("en"))
    OUT.write_text(page, encoding="utf-8")
    for lang in site_i18n.published():
        dest = OUT.parent / site_i18n.folder(lang) / "credits.html"
        dest.parent.mkdir(parents=True, exist_ok=True)
        local = render(axis_sources, data.get("version", "unknown"), localized_labels(lang))
        local = translated(local, lang).replace('<table class="sources">', f'<table class="sources" lang="{lang}">')
        dest.write_text(local, encoding="utf-8")
    print(f"credits.html: {len(axis_sources)} axes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
