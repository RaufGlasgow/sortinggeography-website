#!/usr/bin/env python3
"""The playable web rounds' builder (scripts/build_play.py): what it must refuse.

Every rule is shown to bite twice: a round that breaks it is refused, and with the
rule taken out of a copy of build_play.py the same round gets through (so the case
is not red for some other reason).

    python3 scripts/test_play.py
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import sys
import tempfile
import types

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import build_launch  # noqa: E402
import build_play  # noqa: E402
import build_sitemap  # noqa: E402

failures: list[str] = []
count = 0
RELEASE = build_launch.release_ms(ROOT)
NEEDED = ("src/i18n/site_en.arb", "src/launch.js", "src/facts.json", "src/site_languages.json",
          build_play.ROUNDS, build_play.MANIFEST, build_play.DENY, build_play.TEMPLATE)


def ok(name: str, good: bool, detail: object = "") -> None:
    global count
    count += 1
    print(f"{'ok  ' if good else 'FAIL'} {name}")
    if not good:
        failures.append(f"{name}: {detail}")


def site() -> pathlib.Path:
    """Just the files the rounds are built from."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-play-"))
    shutil.copytree(ROOT / "play", tmp / "play")
    for rel in NEEDED:
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, tmp / rel)
    (tmp / "images").mkdir()
    (tmp / "images/flags").symlink_to(ROOT / "images/flags")
    return tmp


def mutant(old: str, new: str) -> types.ModuleType:
    """build_play.py with one rule broken."""
    src = (HERE / "build_play.py").read_text(encoding="utf-8")
    if src.count(old) != 1:
        raise SystemExit(f"test setup: {old!r} is in build_play.py {src.count(old)} times, not once")
    mod = types.ModuleType("build_play_mutant")
    mod.__file__ = str(HERE / "build_play.py")
    exec(compile(src.replace(old, new), "build_play_mutant.py", "exec"), mod.__dict__)
    return mod


def edit_json(root: pathlib.Path, rel: str, change) -> None:
    data = json.loads((root / rel).read_text(encoding="utf-8"))
    change(data)
    (root / rel).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---- the rules, on the game's own file formats -----------------------------------
ROUND = {"slug": "t-01", "axis": "m", "countries": ["AA", "BB", "CC", "DD", "EE"]}


def yaml(section: str, entries: dict[str, list[str]]) -> str:
    return f"{section}:\n" + "".join(f"  {k}:\n" + "".join(f"    {ln}\n" for ln in v) for k, v in entries.items())


def game(republish: str | None = "allowed", parked: bool = False, section: str = "axes", name: str = "m", **cells) -> tuple:
    """(dataset, axes.yaml, fields.yaml) with one measure and five countries worth 5, 4, 3, 2, 1."""
    entry = ['licence: "CC BY 4.0"']
    entry += [f"web_republish: {republish}"] if republish else []
    entry += ["parked: true"] if parked else []
    entry += ["role: sort_axis"] if section == "fields" else []
    texts = {"axes": {"other_a": ["web_republish: allowed"]},
             "fields": {"other_f": ["role: sort_axis", "web_republish: allowed"]}}
    texts[section][name] = entry
    data = {iso: {"sort_value": 5 - i, "verification": {"result": "verified", "declared_source": "S 2024"}}
            for i, iso in enumerate(ROUND["countries"])}
    for iso, change in cells.items():
        data[iso] = {**data[iso], **change}
    return {"axes": {"m": data}}, yaml("axes", texts["axes"]), yaml("fields", texts["fields"])


def refusals(mod, case: tuple, denied: frozenset = frozenset()) -> list[str]:
    dataset, axes, fields = case
    return mod.validate(ROUND, mod.entry_from_game(ROUND, dataset, mod.measures_from(axes, fields)), set(denied))


UNVERIFIED = {"verification": {"result": "NO_DATA", "declared_source": "S 2024"}}
OTHER_SOURCE = {"verification": {"result": "verified", "declared_source": "T 2023"}}
ALLOWED_RULE = ("""if e.get("web_republish") != "allowed":""", "if False:")
PARKED_RULE = ("""if e.get("parked") != "false":""", "if False:")
VALUE_RULE = ("        if not is_value(v):\n", "        if False:\n")
TIE_RULE = ("if v == w or shown == other]", "if False]")
SHOWN_RULE = ("if v == w or shown == other]", "if v == w]")

for label, case, denied, rule, says in [
    ("a forbidden measure", game("forbidden"), (), ALLOWED_RULE, "not 'allowed'"),
    ("a measure flagged for a licence question", game("flag"), (), ALLOWED_RULE, "not 'allowed'"),
    ("a measure with no web permission written down", game(None), (), ALLOWED_RULE, "not 'allowed'"),
    ("a forbidden measure in fields.yaml", game("forbidden", section="fields"), (), ALLOWED_RULE, "not 'allowed'"),
    ("a parked measure", game(parked=True), (), PARKED_RULE, "is parked"),
    ("a measure with an open data defect", game(), ("m",), ("    if axis in denied:", "    if False:"), build_play.DENY),
    ("a missing value (the game's no_data)", game(CC={"sort_value": {"no_data": True}}), (), VALUE_RULE, "CC has no value"),
    ("a country the measure does not have", game(CC={"sort_value": None}), (), VALUE_RULE, "CC has no value"),
    ("an unverified value", game(CC=UNVERIFIED), (),
     ("""elif (e.get("verified") or {}).get(iso) != "verified":""", "elif False:"), "not verified"),
    ("tied values", game(CC={"sort_value": 4}), (), TIE_RULE, "BB and CC tie"),
    ("values that tie as shown", game(BB={"sort_value": 3.01}, CC={"sort_value": 3.04}), (), SHOWN_RULE, "BB and CC tie"),
    ("a whole number and the same number with a decimal point", game(BB={"sort_value": 10}, CC={"sort_value": 10.0}), (), TIE_RULE, "BB and CC tie"),
    ("a whole number and one that reads the same", game(BB={"sort_value": 10}, CC={"sort_value": 10.04}), (), SHOWN_RULE, "BB and CC tie"),
    ("just above and just below zero", game(BB={"sort_value": -0.04}, CC={"sort_value": 0.04}), (), SHOWN_RULE, "BB and CC tie"),
    ("values from two sources (only one credit fits)", game(CC=OTHER_SOURCE), (),
     ("""if len(e.get("sources") or []) != 1 or not e["sources"][0]:""", "if False:"), "one source"),
]:
    got = refusals(build_play, case, denied)
    ok(f"refused: {label}", len(got) == 1 and says in got[0], got)
    without = refusals(mutant(*rule), case, denied)
    ok(f"   and only by its own rule: {label}", without == [], without)
ok("refused: a measure neither file knows", any("not 'allowed'" in g for g in refusals(build_play, game(name="n"))))
for label, case in [("an allowed measure from axes.yaml", game()), ("an allowed measure from fields.yaml", game(section="fields")),
                    ("a real 0", game(EE={"sort_value": 0}))]:
    ok(f"accepted: {label}", refusals(build_play, case) == [], refusals(build_play, case))

# ---- the licence is named whenever one part of it asks for that -----------------------
LICENCES = [("CC BY 4.0", True), ("CC BY 3.0 IGO (UN DESA) / CC BY 4.0 (WDI)", True),
            ("CIA World Factbook: public domain / World Bank WDI: CC BY 4.0", True),
            ("CC BY 4.0 (GeoNames) / public domain (Natural Earth)", True), ("CC0 (STORM) / CC BY 4.0 (JRC INFORM)", True),
            ("Copernicus C3S Licence / CC BY 4.0 (WB CCKP)", True), ("some licence nobody has read", True),
            ("CC0", False), ("public domain", False), ("CIA World Factbook: public domain", False)]


def credit_problems(mod) -> list[str]:
    return [lic for lic, named in LICENCES
            if mod.credit({"sources": ["Maker 2024 edition, field `x`"], "licence": lic}) != (f"Maker ({lic})" if named else "Maker")]


ok("the credit names the licence whenever any part asks for it", credit_problems(build_play) == [], credit_problems(build_play))
ok("   and the old rule (starts with CC) is caught",
   len(credit_problems(mutant('if asks_for_credit(e["licence"])', 'if e["licence"].startswith("CC ")'))) >= 3)
ok("numbers in one round share their decimals",
   [build_play.number(v, build_play.decimals_for({"A": 1177, "B": 252.8})) for v in (1177, 252.8)] == ["1,177.0", "252.8"]
   and build_play.number(1177.0, build_play.decimals_for({"A": 1177.0, "B": 3})) == "1,177")

# ---- the same rules on the saved manifest and pages (what CI sees) ------------------
FIRST = build_play.load_rounds(ROOT)[0]["slug"]


def saved(change):
    return lambda r: edit_json(r, build_play.MANIFEST, lambda m: change(m["rounds"][FIRST]))


def on_page(old: str, new: str):
    def change(r: pathlib.Path) -> None:
        p = r / "play" / FIRST / "index.html"
        text = p.read_text(encoding="utf-8")
        assert old in text, old
        p.write_text(text.replace(old, new, 1), encoding="utf-8")
    return change


def tie(e: dict) -> None:
    a, b = sorted(e["values"])[:2]
    e["values"][a] = e["values"][b]


def stray(r: pathlib.Path) -> None:
    shutil.copytree(r / "play" / FIRST, r / "play/old-01")


for label, change, says in [
    ("the site as it is", None, None),
    ("saved manifest: permission now forbidden", saved(lambda e: e.update(web_republish="forbidden")), "not 'allowed'"),
    ("saved manifest: measure now parked", saved(lambda e: e.update(parked="true")), "is parked"),
    ("saved manifest: a value removed", saved(lambda e: e["values"].update({sorted(e["values"])[0]: None})), "has no value"),
    ("saved manifest: a tie typed in", saved(tie), "tie at"),
    ("saved manifest: a value changed by hand", saved(lambda e: e["values"].update({sorted(e["values"])[0]: 1})), "stale"),
    ("round list: another country, manifest not rebuilt",
     lambda r: edit_json(r, build_play.ROUNDS, lambda d: d["rounds"][0]["countries"].__setitem__(0, "FR")), "rebuild with --game"),
    ("a page that lost its noindex", on_page('<meta name="robots" content="noindex,follow">\n', ""), "stale"),
    ("a page that lost its source credit", on_page("Source: ", ""), "stale"),
    ("a page that is not on the round list", stray, "not a round"),
]:
    root = site()
    try:
        if change:
            change(root)
        got = build_play.check(root, RELEASE - 1)
    finally:
        shutil.rmtree(root)
    ok(f"--check {'red' if says else 'green'}: {label}", any(says in g for g in got) if says else got == [], got)

# ---- the pages --------------------------------------------------------------------
pages = build_play.pages(ROOT, RELEASE - 1)


def one(pattern: str, text: str) -> str:
    found = re.findall(pattern, text)
    return found[0] if len(found) == 1 else f"{len(found)} matches"


for what, pattern in [("title", r"<title>([^<]+)</title>"), ("description", r'<meta name="description" content="([^"]+)">'),
                      ("share title", r'<meta property="og:title" content="([^"]+)">')]:
    got = [one(pattern, t) for t in pages.values()]
    ok(f"every round has its own {what}", len(set(got)) == len(pages) and not any("matches" in g for g in got), got)
for rel, text in pages.items():
    url = "https://sortinggeography.com/" + rel.removesuffix("index.html")
    ok(f"{rel}: canonical, share address and the link players share are this page",
       one(r'<link rel="canonical" href="([^"]+)">', text) == url == one(r'<meta property="og:url" content="([^"]+)">', text)
       and f'"url": "{url}"' in text, url)
    entry = json.loads((ROOT / build_play.MANIFEST).read_text())["rounds"][rel.split("/")[1]]
    ok(f"{rel}: the source is credited while playing and beside the answer",
       len(re.findall(r'<p class="(?:source-line|score-meta)"[^>]*>[^<]*Source: '
                      + re.escape(build_play.credit(entry)) + "</p>", text)) == 2, build_play.credit(entry))
    ok(f"{rel}: no store link before launch, both after it, Google Play first",
       build_launch.pre_state_store_links(text) == []
       and re.findall(r'href="(https://[^"]+)" rel="noopener"', text) == [u for _k, _n, u in build_launch.STORES], "")
shared = "".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "play").glob("*.js")))
ok("no second launch switch: the shared scripts know no store and no launch state",
   not re.search(r"apps\.apple|play\.google|data-launch|IS_LIVE", shared))
css = (ROOT / "play/play.css").read_text(encoding="utf-8")
ok("play.css hides what is for after launch, and what is for before it",
   'html:not([data-launch="out"]) .only-post { display: none !important; }' in css
   and 'html[data-launch="out"] .only-pre { display: none !important; }' in css)

# ---- search engines: not before the release moment ----------------------------------
root = site()
try:
    ok("before launch: every round is noindex and out of the sitemap",
       all(build_sitemap.is_noindex(t) for t in pages.values()) and build_sitemap.indexable_pages(root) == [])
    got = build_play.check(root, RELEASE)
    ok("from launch: --check asks for a rebuild", len(got) == len(pages) and all("stale" in g for g in got), got)
    build_play.build(root, RELEASE)
    ok("from launch, rebuilt: indexable and in the sitemap",
       build_play.check(root, RELEASE) == [] and build_sitemap.indexable_pages(root) == sorted(pages))
finally:
    shutil.rmtree(root)

if failures:
    print(f"\n{len(failures)} of {count} FAILED:")
    for f in failures:
        print("  " + f)
    sys.exit(1)
print(f"\nok   {count} checks")
