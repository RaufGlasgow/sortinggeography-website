#!/usr/bin/env python3
"""Build the playable web rounds, /play/<slug>/index.html.

    src/play_rounds.json       which question and which five countries (chosen by hand)
    src/play_manifest.json     their values, sources and permissions (written here, from the game)
    src/templates/play.html.tmpl + src/i18n/site_en.arb (webPlay* keys)
    play/play.css, play/play.js, play/round.js   the look and the game, shared by every round

    python3 scripts/build_play.py --game ../Sorting-Geography [--ref origin/main]
                                            # read the values from the game, write manifest and pages
    python3 scripts/build_play.py           # rewrite the pages from the saved manifest
    python3 scripts/build_play.py --check   # CI: pages current, every round still allowed
    python3 scripts/build_play.py --check --game ../Sorting-Geography [--ref origin/main]
                                            # before a deploy: the manifest is what the game says

A round is refused when its measure is not `web_republish: allowed` in
pipeline/axes.yaml or fields.yaml, is parked, is on src/sheet_deny_axes.json
(open data defect), has no verified value for one of its countries, or when two
countries tie. The same rules run on the saved manifest, so CI (which cannot see
the game) refuses a hand-edited one too.

The pages are English only. They are noindex, and so left out of sitemap.xml,
until the release moment in src/launch.js; after it --check asks for a rebuild.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_launch  # noqa: E402
import build_seo  # noqa: E402
import site_i18n  # noqa: E402

ROOT = HERE.parent
SITE = "https://sortinggeography.com"
ROUNDS = "src/play_rounds.json"
MANIFEST = "src/play_manifest.json"
DENY = "src/sheet_deny_axes.json"
TEMPLATE = "src/templates/play.html.tmpl"
ROOT_PREFIX = "../../"
COUNTRIES_PER_ROUND = 5
MARKER = re.compile(r"\{\{(@?[A-Za-z][A-Za-z0-9]*)\}\}")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# direction -> the cue, the label above the board, the label below it. The
# highest value is always at the top.
DIRECTIONS = {
    "longest": ("webPlayCueLongest", "webPlayTopLongest", "webPlayBottomShortest"),
    "highest": ("webPlayCueHighest", "webPlayTopHighest", "webPlayBottomLowest"),
    "most": ("webPlayCueMost", "webPlayTopMost", "webPlayBottomFewest"),
}
# The strings play/play.js needs while playing.
JS_STRINGS = (
    "cueSelected", "cueMoved", "scoreLine", "shareButton", "shareCopied", "shareScore", "placedNote",
    "srScore", "srCopied", "srMoved", "srSelected", "srCancelled",
    "rowIdle", "rowSelected", "rowTarget", "rowRight", "rowWrong",
)


class PlayError(Exception):
    pass


def read_json(root: pathlib.Path, rel: str) -> dict:
    try:
        return json.loads((root / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PlayError(f"{rel}: {e}")


def load_rounds(root: pathlib.Path = ROOT) -> list[dict]:
    rounds = read_json(root, ROUNDS)["rounds"]
    seen: set[str] = set()
    for r in rounds:
        slug = r["slug"]
        if not SLUG.fullmatch(slug) or slug in seen:
            raise PlayError(f"{ROUNDS}: bad or repeated slug {slug!r}")
        seen.add(slug)
        if len(r["countries"]) != COUNTRIES_PER_ROUND or len(set(r["countries"])) != COUNTRIES_PER_ROUND:
            raise PlayError(f"{slug}: needs {COUNTRIES_PER_ROUND} different countries, has {r['countries']}")
        if r["direction"] not in DIRECTIONS:
            raise PlayError(f"{slug}: unknown direction {r['direction']!r}")
    return rounds


def denied_axes(root: pathlib.Path = ROOT) -> set[str]:
    return {d["axis"] for d in read_json(root, DENY)["denied"]}


# ---- the facts of a round -----------------------------------------------------

def entry_from_game(r: dict, dataset: dict, measures: dict[str, dict[str, str]]) -> dict:
    """What the game says about one round. Nothing is judged here: validate() does."""
    axis = r["axis"]
    cfg = measures.get(axis, {})
    cells = dataset["axes"].get(axis, {})
    values, verified, sources = {}, {}, set()
    for iso in sorted(r["countries"]):
        cell = cells.get(iso) or {}
        check = cell.get("verification") or {}
        values[iso] = cell.get("sort_value")
        verified[iso] = check.get("result")
        sources.add(check.get("declared_source") or "")
    return {
        "axis": axis,
        "web_republish": cfg.get("web_republish", ""),
        "parked": cfg.get("parked", "") or "false",
        "licence": cfg.get("licence", ""),
        "sources": sorted(sources),
        "values": values,
        "verified": verified,
    }


def is_value(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate(r: dict, e: dict, denied: set[str]) -> list[str]:
    """Every reason this round may not be published."""
    slug, axis = r["slug"], r["axis"]
    if e.get("axis") != axis:
        return [f"{slug}: the manifest is for {e.get('axis')!r}, the round asks {axis!r}; rebuild with --game"]
    bad = []
    if e.get("web_republish") != "allowed":
        bad.append(f"{slug}: {axis} is web_republish={e.get('web_republish')!r}, not 'allowed'")
    if e.get("parked") != "false":
        bad.append(f"{slug}: {axis} is parked")
    if axis in denied:
        bad.append(f"{slug}: {axis} is on {DENY}")
    if not e.get("licence"):
        bad.append(f"{slug}: {axis} has no licence")
    if len(e.get("sources") or []) != 1 or not e["sources"][0]:
        bad.append(f"{slug}: needs one source for all its values, has {e.get('sources')}")
    values = e.get("values") or {}
    if set(values) != set(r["countries"]):
        bad.append(f"{slug}: values for {sorted(values)}, countries are {sorted(r['countries'])}; rebuild with --game")
    for iso, v in sorted(values.items()):
        if not is_value(v):
            bad.append(f"{slug}: {iso} has no value for {axis}")
        elif (e.get("verified") or {}).get(iso) != "verified":
            bad.append(f"{slug}: {iso}'s value for {axis} is not verified")
    return bad + [f"{slug}: {a} and {b} tie at {text}" for a, b, text in ties(values)]


def decimals_for(values: dict) -> int:
    """One decimal for the whole round when any value has a fraction, else none."""
    return int(any(is_value(v) and v != int(v) for v in values.values()))


def number(v: float, decimals: int) -> str:
    """The number a player sees. `+ 0` turns a rounded -0.0 into 0.0."""
    return f"{round(v, decimals) + 0:,.{decimals}f}"


def ties(values: dict) -> list[tuple[str, str, str]]:
    """The one place a tie is decided: equal as numbers, whatever their type
    (10 and 10.0), or equal as shown (10 and 10.04 both read "10.0")."""
    decimals = decimals_for(values)
    found = [(iso, v, number(v, decimals)) for iso, v in sorted(values.items()) if is_value(v)]
    return [(a, b, shown) for i, (a, v, shown) in enumerate(found)
            for b, w, other in found[i + 1:] if v == w or shown == other]


# The only licences that ask for no credit. "X: " or "(X)" may say which source.
NO_CREDIT_ASKED = re.compile(r"(?:[^:/]+:\s*)?(?:public domain|CC0)(?:\s*\([^)]*\))?", re.I)


def asks_for_credit(licence: str) -> bool:
    """True unless every part of "A / B" is public domain or CC0: an unknown wording counts as asking."""
    return not all(NO_CREDIT_ASKED.fullmatch(part.strip()) for part in re.split(r"\s/\s", licence))


def credit(e: dict) -> str:
    """'CIA World Factbook', 'World Bank WDI 2023 (CC BY 4.0)': who, and the licence when it asks to be named."""
    who = re.split(r"\s+\d{4} edition\b|,\s*field\b", e["sources"][0])[0].strip()
    return f"{who} ({e['licence']})" if asks_for_credit(e["licence"]) else who


def game_show(game: pathlib.Path, ref: str, path: str) -> str:
    r = subprocess.run(["git", "-C", str(game), "show", f"{ref}:{path}"], capture_output=True, text=True)
    if r.returncode != 0:
        raise PlayError(f"{game}: cannot read {path} at {ref}: {r.stderr.strip()}")
    return r.stdout


def measures_from(axes_yaml: str, fields_yaml: str) -> dict[str, dict[str, str]]:
    from build_sheets import parse_yaml_top_entries   # the country pages' reader, so both judge the same way
    axes = parse_yaml_top_entries(axes_yaml, "axes")
    fields = {k: v for k, v in parse_yaml_top_entries(fields_yaml, "fields").items() if v.get("role") == "sort_axis"}
    both = set(axes) & set(fields)
    if both or not axes or not fields:
        raise PlayError(f"axes.yaml / fields.yaml: unreadable, or the same measure in both: {sorted(both)}")
    return {**axes, **fields}


def manifest_from_game(game: pathlib.Path, ref: str, root: pathlib.Path = ROOT) -> dict:
    dataset = json.loads(game_show(game, ref, "pipeline/content/dataset.json"))
    measures = measures_from(game_show(game, ref, "pipeline/axes.yaml"), game_show(game, ref, "pipeline/fields.yaml"))
    return {
        "_note": "Written by scripts/build_play.py --game from the game's dataset. Never edit by hand.",
        "dataset_version": dataset["version"],
        "rounds": {r["slug"]: entry_from_game(r, dataset, measures) for r in load_rounds(root)},
    }


def problems_with(manifest: dict, root: pathlib.Path = ROOT) -> list[str]:
    denied = denied_axes(root)
    rounds = load_rounds(root)
    bad = []
    for r in rounds:
        e = manifest["rounds"].get(r["slug"])
        bad += validate(r, e, denied) if e else [f"{r['slug']}: not in {MANIFEST}; rebuild with --game"]
    for slug in sorted(set(manifest["rounds"]) - {r["slug"] for r in rounds}):
        bad.append(f"{MANIFEST}: {slug} is not in {ROUNDS}; rebuild with --game")
    return bad


# ---- the page -------------------------------------------------------------------

def round_data(r: dict, e: dict, s: dict[str, str], names: dict[str, str]) -> dict:
    """What play/play.js reads. Countries are in the right order, highest value first."""
    group = "webPlay" + r["strings"]
    label = s[r["value"]] if r["value"] else "{value}"
    decimals = decimals_for(e["values"])
    strings = {k: s["webPlay" + k[0].upper() + k[1:]] for k in JS_STRINGS}
    strings["cue"] = s[DIRECTIONS[r["direction"]][0]]
    strings["cueRevealed"] = s[group + "CueRevealed"]
    strings["listLabelRevealed"] = s[group + "ListLabelRevealed"]
    return {
        "url": f"{SITE}/play/{r['slug']}/",
        "shareQuestion": s[group + "ShareQuestion"],
        "countries": [
            {"id": iso, "name": names[iso], "label": label.replace("{value}", number(v, decimals)),
             "flag": f"{ROOT_PREFIX}images/flags/{iso.lower()}.svg"}
            for iso, v in sorted(e["values"].items(), key=lambda kv: -kv[1])
        ],
        "strings": strings,
    }


def script_json(data: dict) -> str:
    """JSON that cannot close its <script> or look like an HTML comment."""
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def page(r: dict, e: dict, root: pathlib.Path = ROOT, now_ms: int | None = None) -> str:
    s = site_i18n.strings("en", root)
    ms = build_launch.release_ms(root)
    names = site_i18n.cldr("en", ms, tuple(sorted(r["countries"])))["countries"]
    group = "webPlay" + r["strings"]
    cue, top, bottom = DIRECTIONS[r["direction"]]
    text = {
        "@lang": "en",
        "@root": ROOT_PREFIX,
        "@pageTitle": s[group + "PageTitle"],
        "@description": s[group + "Description"],
        "@title": s[group + "Title"],
        "@cue": s[cue],
        "@top": s[top],
        "@bottom": s[bottom],
        "@listLabel": s[group + "ListLabel"],
        "@credit": site_i18n.fill(s[r["source"]], source=credit(e)),
    }
    raw = {
        "@robots": "" if build_seo.is_post_launch(root, now_ms) else '\n<meta name="robots" content="noindex,follow">',
        "@round": script_json(round_data(r, e, s, names)),
    }

    def sub(m: re.Match) -> str:
        key = m.group(1)
        return raw[key] if key in raw else html.escape(text[key] if key in text else s[key], quote=True)

    rel = f"play/{r['slug']}/index.html"
    out = MARKER.sub(sub, (root / TEMPLATE).read_text(encoding="utf-8"))
    out = build_launch.render(out, build_launch.regions(ms, root=root, root_prefix=ROOT_PREFIX), rel)
    return build_seo.render(rel, out, root=root, now_ms=now_ms)


def pages(root: pathlib.Path = ROOT, now_ms: int | None = None) -> dict[str, str]:
    """repo path -> page text. Refuses the whole build when any round may not be published."""
    manifest = read_json(root, MANIFEST)
    bad = problems_with(manifest, root)
    for r in load_rounds(root):
        for iso in r["countries"]:
            if not (root / f"images/flags/{iso.lower()}.svg").is_file():
                bad.append(f"{r['slug']}: no flag for {iso}")
    if bad:
        raise PlayError("\n  ".join(bad))
    return {f"play/{r['slug']}/index.html": page(r, manifest["rounds"][r["slug"]], root, now_ms)
            for r in load_rounds(root)}


def check(root: pathlib.Path = ROOT, now_ms: int | None = None) -> list[str]:
    en = site_i18n.strings("en", root)
    bad = [f"site_en.arb: missing {k}" for k in site_i18n.PLAY_KEYS if not (en.get(k) or "").strip()]
    bad += [f"site_i18n.PLAY_KEYS: missing {k} from site_en.arb"
            for k in en if k.startswith("webPlay") and k not in site_i18n.PLAY_KEYS]
    if bad:
        return bad
    try:
        want = pages(root, now_ms)
    except PlayError as e:
        return str(e).split("\n  ")
    for rel, text in want.items():
        p = root / rel
        if not p.is_file() or p.read_text(encoding="utf-8") != text:
            bad.append(f"{rel} is missing, stale or hand-edited; run scripts/build_play.py")
    for p in sorted((root / "play").rglob("*.html")):
        if p.relative_to(root).as_posix() not in want:
            bad.append(f"{p.relative_to(root)}: not a round in {ROUNDS}; delete it")
    return bad


def build(root: pathlib.Path = ROOT, now_ms: int | None = None) -> None:
    for rel, text in pages(root, now_ms).items():
        p = root / rel
        if not p.is_file() or p.read_text(encoding="utf-8") != text:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
            print(f"wrote {rel}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build or check the playable web rounds.")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--game", type=pathlib.Path)
    ap.add_argument("--ref", default="origin/main")
    a = ap.parse_args()
    try:
        bad: list[str] = []
        if a.game:
            live = manifest_from_game(a.game, a.ref)
            bad = problems_with(live)
            if a.check:
                saved = read_json(ROOT, MANIFEST)
                # A new dataset version that leaves these rounds alone is fine.
                if saved["rounds"] != live["rounds"]:
                    bad.append(f"{MANIFEST} is not what the game says at {a.ref}; run scripts/build_play.py --game")
            elif not bad:
                (ROOT / MANIFEST).write_text(json.dumps(live, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if a.check:
            bad += check()
        elif not bad:
            build()
    except PlayError as e:
        bad = [str(e)]
    if bad:
        print("play round check FAILED:" if a.check else "play rounds REFUSED, nothing written:")
        for b in bad:
            print("  " + b)
        return 1
    if a.check:
        print(f"ok   play rounds: {len(load_rounds())} current, every measure allowed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
