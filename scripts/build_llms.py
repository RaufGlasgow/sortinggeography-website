#!/usr/bin/env python3
"""Generate and check llms.txt from src/facts.json, src/launch.js and src/features.json.

Follows the llms.txt convention: H1 title, one-line blockquote summary, concise
facts derived from the single-source files (no hand-typed counts or dates), and
links to the site's main pages.

    python3 scripts/build_llms.py          # write llms.txt
    python3 scripts/build_llms.py --check  # CI: fail if llms.txt drifts from facts or launch date
"""
from __future__ import annotations

import pathlib
import re
import sys
from zoneinfo import ZoneInfo

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import build_features  # noqa: E402
import build_launch  # noqa: E402

SITE = "https://sortinggeography.com"
PUBLISHER = "Empty Cup Media LLC"
LAUNCH_DEPENDENT_PHRASES = (
    re.compile(r"\blaunch notification\b", re.I),
    re.compile(r"\bnotification signup\b", re.I),
    re.compile(r"\bcoming soon\b", re.I),
    re.compile(r"\bout now\b", re.I),
    re.compile(r"\bget notified\b", re.I),
)


def render(root: pathlib.Path = ROOT) -> str:
    facts = build_features.load_facts(root)
    flags = build_features.load_flags(root)
    ms = build_launch.release_ms(root)
    dt_utc = build_launch.moment(ms)
    dt_lisbon = dt_utc.astimezone(ZoneInfo("Europe/Lisbon"))
    date_str = build_launch.date_text(ms)
    utc_time = dt_utc.strftime("%H:%M")
    lisbon_time = dt_lisbon.strftime("%H:%M")
    langs = build_features.languages_text(facts["languages"])

    price_line = (
        "Free on Android and iOS, works offline, no account or sign-in required. "
        "Endless play shows occasional non-personalised ads between puzzles; the Daily never shows ads."
    )
    if flags["unlock"]:
        price_line += " A purchase removes the ads."

    lines = [
        "# Sorting Geography",
        "",
        "> A geography quiz game for Android and iOS where you rank five countries on one real measure, backed by named primary sources.",
        "",
        f"Sorting Geography is a free geography game for phones and tablets on Android and iOS, published by {PUBLISHER}. "
        "Each round gives five countries and one measure, such as coastline, population, or highest point. "
        "Players rank the five countries from highest to lowest, confirm their order, and see the real values and score on the same board.",
        "",
        f"- Scope: {facts['axes']} questions across {facts['countries']} countries (dataset {facts['dataset_version']}), in {langs}.",
        "- Modes: Endless play across five difficulty levels (Beginner to Expert) and a Daily quiz (one shared puzzle per day for everyone, ad-free).",
        f"- Price and access: {price_line}",
        (f"- Launch: {date_str}, {lisbon_time} in Lisbon ({utc_time} UTC)." if build_launch.date_known(root)
         else "- Launch: any day now, once the app stores approve it (no date set yet)."),
        "",
        "## Pages",
        "",
        f"- [Home]({SITE}/): Overview, example puzzle, and FAQ.",
        f"- [How to play]({SITE}/#how-to-play): Step-by-step illustrated guide to sorting, scoring, unlocking countries, difficulty levels, and the Daily puzzle.",
        f"- [Support]({SITE}/support/): Contact email (support@sortinggeography.com) and answers to common questions.",
        f"- [Privacy]({SITE}/privacy/): Plain-language details on on-device progress, non-personalised ads, anonymous usage statistics, and zero website trackers.",
        f"- [Press kit]({SITE}/press/): Fact sheet, game description, data methodology, app icon, and press contact.",
        f"- [Data sources]({SITE}/credits.html): Full attribution and links for all {facts['axes']} measures (World Bank, United Nations, FAO, Natural Earth, CIA World Factbook archive, and more).",
        f"- [Terms]({SITE}/terms/): Plain-language rules for playing Sorting Geography.",
        "",
        "## Questions",
        "",
        f"- [Is there a daily geography game like Worldle for iPhone and Android?]({SITE}/answers/daily-geography-game-like-worldle/): Compares Sorting Geography with Worldle, Travle, Countryle, GeoGrid, and Globle.",
        f"- [Is there a game where you put countries in order by size or population?]({SITE}/answers/game-put-countries-in-order/): Explains how Sorting Geography ranks five countries by one real measured fact, alongside Tradle, GeoGrid, Seterra, and Worldle.",
        f"- [Is there a geography quiz app that works offline?]({SITE}/answers/offline-geography-quiz-app/): Covers offline geography quiz apps including Sorting Geography and Seterra, alongside GeoGuessr, Worldle, and Globle.",
    ]
    return "\n".join(lines) + "\n"


def render_lang(lang: str, root: pathlib.Path = ROOT) -> str:
    if lang == "en":
        return render(root)
    i18n = build_features.site_i18n
    s = i18n.strings(lang, root)
    facts = build_features.load_facts(root)
    scope = i18n.fill(s["answersHowItPlaysFacts"], axes=str(facts["axes"]), countries=str(facts["countries"]), datasetVersion=facts["dataset_version"], languages=str(len(facts["languages"])))
    prefix = SITE + "/" + i18n.folder(lang)
    return (f"# Sorting Geography\n\n> {s['metaDescription']}\n\n"
            f"{scope}\n\n`{facts['dataset_version']}`\n\n"
            f"- [{s['navDataSources']}]({prefix}credits.html)\n"
            f"- [{s['navSupport']}]({prefix}support/)\n"
            f"- [{s['answersRelatedTitle']}]({prefix}answers/offline-geography-quiz-app/)\n")


def languages(root: pathlib.Path) -> list[str]:
    return ["en", *build_features.site_i18n.published(root)]


def check(root: pathlib.Path = ROOT) -> list[str]:
    bad: list[str] = []
    for lang in languages(root):
        llms_path = root / build_features.site_i18n.folder(lang) / "llms.txt"
        if not llms_path.is_file():
            bad.append(f"{llms_path.relative_to(root)} is missing; run scripts/build_llms.py")
            continue
        actual = llms_path.read_text(encoding="utf-8")
        for pat in LAUNCH_DEPENDENT_PHRASES:
            if pat.search(actual):
                bad.append(f"{llms_path.relative_to(root)} contains launch-dependent phrase matching {pat.pattern!r}")
        if actual != render_lang(lang, root):
            bad.append(f"{llms_path.relative_to(root)} is stale or hand-edited (counts, date or text differ from sources); run scripts/build_llms.py")
    return bad


def build(root: pathlib.Path = ROOT) -> None:
    for lang in languages(root):
        content = render_lang(lang, root)
        llms_path = root / build_features.site_i18n.folder(lang) / "llms.txt"
        llms_path.parent.mkdir(parents=True, exist_ok=True)
        if not llms_path.exists() or llms_path.read_text(encoding="utf-8") != content:
            llms_path.write_text(content, encoding="utf-8")
            print(f"wrote {llms_path.relative_to(root)}")


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        problems = check()
        if problems:
            print("llms.txt check FAILED:")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        print("ok   llms.txt matches src/facts.json, src/launch.js and src/features.json")
    else:
        build()
