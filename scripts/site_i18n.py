#!/usr/bin/env python3
"""Site languages (Story 18.4): the strings, the language of a page, CLDR text.

Every word of the home page and of the launch regions is a key in
src/i18n/site_<lang>.arb (ARB, the format the game's translation pipeline
reads; English is the source). Dates, times and country names come from CLDR
through Node (scripts/cldr.mjs), never from a translator.

A language's pages are built only when it is listed in src/site_languages.json
"published" (empty until the game ships a language) and its ARB has every key.
The folder is the locale tag lowercased (de, pt-pt): what the game's 8.16
readiness gate looks for.
"""
from __future__ import annotations

import functools
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
I18N = "src/i18n"
LANGS_FILE = "src/site_languages.json"
SWITCH_ARB_KEY = "settingsShareUsage"
GAME_APP_L10N = "packages/sort_platform/l10n"
GAME_APP_STAGING = "pipeline/translation/staging"
GAME_APP_DIRS = (GAME_APP_L10N, GAME_APP_STAGING)

# Illustrated How to play section keys: required in site_en.arb; all-or-nothing
# in non-English site_<lang>.arb until the game's translation pipeline supplies
# them (0 keys present omits the section; partial presence or empty values fail).
HOW_TO_PLAY_KEYS = (
    "howToPlayStep1Title",
    "howToPlayStep1Body",
    "howToPlayStep1Alt",
    "howToPlayStep2Title",
    "howToPlayStep2Body",
    "howToPlayStep2Alt",
    "howToPlayStep3Title",
    "howToPlayStep3Body",
    "howToPlayStep3AltEarned",
    "howToPlayStep3AltMap",
    "howToPlayStep4Title",
    "howToPlayStep4Body",
    "howToPlayStep4Alt",
    "howToPlayStep5Title",
    "howToPlayStep5Body",
    "howToPlayStep5Alt",
    "howToPlayStep6Title",
    "howToPlayStep6Body",
    "howToPlayStep6Alt",
)
# Home-page example board label: required in site_en.arb; optional in
# non-English site_<lang>.arb until the game's translation pipeline supplies it.
EXAMPLE_LABEL_KEY = "exampleLabel"
# /answers/ question-page keys: required in site_en.arb; all-or-nothing in
# non-English site_<lang>.arb (pages fall back to English body until translated).
ANSWERS_KEYS = (
    "answersDisclosure",
    "answersHowItPlaysTitle",
    "answersHowItPlaysFacts",
    "answersHowItPlaysAccess",
    "answersOtherOptionsTitle",
    "answersColGame",
    "answersColWhatItDoes",
    "answersColWhereAndAccess",
    "answersWhenToChooseTitle",
    "answersOtherGamesNote",
    "answersRelatedTitle",
    "answersLinkHome",
    "answersLinkSupport",
    "answersLinkDataSources",
    "answersGameWorldleWhat",
    "answersGameWorldleAccess",
    "answersGameGlobleWhat",
    "answersGameGlobleAccess",
    "answersGameSeterraWhat",
    "answersGameSeterraAccess",
    "answersGameGeoGuessrWhat",
    "answersGameGeoGuessrAccess",
    "answersGameTravleWhat",
    "answersGameTravleAccess",
    "answersGameCountryleWhat",
    "answersGameCountryleAccess",
    "answersGameTradleWhat",
    "answersGameTradleAccess",
    "answersGameGeoGridWhat",
    "answersGameGeoGridAccess",
    "answersWorldleTitle",
    "answersWorldleMeta",
    "answersWorldleAnswer",
    "answersWorldleHowExtra",
    "answersWorldleChooseWorldle",
    "answersWorldleChooseTravle",
    "answersWorldleChooseCountryle",
    "answersWorldleChooseGeoGrid",
    "answersWorldleChooseGloble",
    "answersOrderTitle",
    "answersOrderMeta",
    "answersOrderAnswer",
    "answersOrderHowExtra",
    "answersOrderChooseTradle",
    "answersOrderChooseGeoGrid",
    "answersOrderChooseSeterra",
    "answersOrderChooseWorldle",
    "answersOfflineTitle",
    "answersOfflineMeta",
    "answersOfflineAnswer",
    "answersOfflineHowExtra",
    "answersOfflineChooseSeterra",
    "answersOfflineChooseGeoGuessr",
    "answersOfflineChooseWorldle",
    "answersOfflineChooseGloble",
)
# Country-sheet template keys: required in site_en.arb; all-or-nothing in
# non-English site_<lang>.arb (a language's sheets are built only when it is in
# sheets_published AND its ARB has every key here).
SHEET_KEYS = (
    "sheetTitleShort",
    "sheetTitleFull",
    "sheetMetaDescription",
    "sheetFromGameBack",
    "sheetFromGameStatus",
    "sheetSubnavAria",
    "sheetBackToSummary",
    "sheetBreadcrumbCountries",
    "sheetMetaRegion",
    "sheetMetaBorders",
    "sheetBordersNoneIsland",
    "sheetMapToggleAria",
    "sheetMapLocalAriaWithCapital",
    "sheetMapLocalAria",
    "sheetMapWorldAria",
    "sheetMapHintLocal",
    "sheetMapHintWorld",
    "sheetMapCaptionDefault",
    "sheetMapCaptionAu",
    "sheetMapCaptionFr",
    "sheetMapCaptionNl",
    "sheetMapCaptionUs",
    "sheetMapCaptionZa",
    "sheetMapAttribution",
    "sheetStandoutHeading",
    "sheetRankBadge",
    "sheetRankOfTotal",
    "sheetRankOfTotalTied",
    "sheetNoData",
    "sheetNotRanked",
    "sheetAxisOverrideForeignBornShare",
    "sheetSeeAllFacts",
    "sheetShowingHighlights",
    "sheetHowRankFootnote",
    "sheetPlayCardHeading",
    "sheetPlayCardCountAll",
    "sheetPlayCardCountPartial",
    "sheetSectionSize",
    "sheetSectionHeightWater",
    "sheetSectionLand",
    "sheetSectionPeopleCities",
    "sheetSectionEconomy",
    "sheetSectionGovernment",
    "sheetSectionFarming",
    "sheetSectionFood",
    "sheetSectionEnergy",
    "sheetSectionTransport",
    "sheetSectionPlay",
    "sheetSectionShortLand",
    "sheetSectionShortPeople",
    "sheetSectionShortWork",
    "sheetSectionOther",
    "sheetNoteLabelDifferentDefinitions",
    "sheetNoteLabelDifferentYears",
    "sheetNoteLabelDifferentSourcesYears",
    "sheetNoteLabelWhyExceed100Pct",
    "sheetNoteLabelWhyExceeds100",
    "sheetNoteLabelWhyBelow40Pct",
    "sheetNoteForestAgriBarren",
    "sheetNoteAgriBarren",
    "sheetNotePastureBarren",
    "sheetNoteWaterStressGt100",
    "sheetNoteEnergySelfSufficiencyGt100",
    "sheetNoteForeignBornShareVsPop",
    "sheetNoteEmigrantsPctVsPop",
    "sheetNotePopGrowthVsComponents",
    "sheetNoteLargestCityGtUrban",
    "sheetNoteCapitalGtUrban",
    "sheetNoteLandNeighboursZeroBoundary",
    "sheetNoteForestPctVsArea",
    "sheetNoteMaizeWheatGtCereal",
    "sheetNoteWheatGtCereal",
    "sheetNoteFemaleShareBelow40",
)
# Playable web rounds (/play/<slug>/): required in site_en.arb; all-or-nothing in
# non-English site_<lang>.arb. English only for now: no language page is built or
# served (scripts/build_play.py), so a language may lack the whole group.
PLAY_KEYS = (
    "webPlayHome",
    "webPlayCueLongest",
    "webPlayCueHighest",
    "webPlayCueMost",
    "webPlayTopLongest",
    "webPlayBottomShortest",
    "webPlayTopHighest",
    "webPlayBottomLowest",
    "webPlayTopMost",
    "webPlayBottomFewest",
    "webPlayCueSelected",
    "webPlayCueMoved",
    "webPlayCheckButton",
    "webPlaySource",
    "webPlaySourceRiver",
    "webPlayScoreLine",
    "webPlayShareButton",
    "webPlayShareCopied",
    "webPlayShareScore",
    "webPlayCtaTitle",
    "webPlayFooterNav",
    "webPlayPlacedNote",
    "webPlayValueKm",
    "webPlayValueM",
    "webPlaySrScore",
    "webPlaySrCopied",
    "webPlaySrMoved",
    "webPlaySrSelected",
    "webPlaySrCancelled",
    "webPlayRowIdle",
    "webPlayRowSelected",
    "webPlayRowTarget",
    "webPlayRowRight",
    "webPlayRowWrong",
    "webPlayCoastlineTitle",
    "webPlayCoastlinePageTitle",
    "webPlayCoastlineDescription",
    "webPlayCoastlineCueRevealed",
    "webPlayCoastlineListLabel",
    "webPlayCoastlineListLabelRevealed",
    "webPlayCoastlineShareQuestion",
    "webPlayHighestPointTitle",
    "webPlayHighestPointPageTitle",
    "webPlayHighestPointDescription",
    "webPlayHighestPointCueRevealed",
    "webPlayHighestPointListLabel",
    "webPlayHighestPointListLabelRevealed",
    "webPlayHighestPointShareQuestion",
    "webPlayLongestRiverTitle",
    "webPlayLongestRiverPageTitle",
    "webPlayLongestRiverDescription",
    "webPlayLongestRiverCueRevealed",
    "webPlayLongestRiverListLabel",
    "webPlayLongestRiverListLabelRevealed",
    "webPlayLongestRiverShareQuestion",
    "webPlayPopulationTitle",
    "webPlayPopulationPageTitle",
    "webPlayPopulationDescription",
    "webPlayPopulationCueRevealed",
    "webPlayPopulationListLabel",
    "webPlayPopulationListLabelRevealed",
    "webPlayPopulationShareQuestion",
)
OPTIONAL_GROUPS = (
    frozenset(HOW_TO_PLAY_KEYS),
    frozenset((EXAMPLE_LABEL_KEY,)),
    frozenset(ANSWERS_KEYS),
    frozenset(SHEET_KEYS),
    frozenset(PLAY_KEYS),
)
OPTIONAL_KEYS = frozenset().union(*OPTIONAL_GROUPS)


def has_how_to_play(s: dict[str, str]) -> bool:
    """True when every illustrated How to play key is present and non-empty."""
    return all(isinstance(s.get(k), str) and s[k].strip() for k in HOW_TO_PLAY_KEYS)


def has_example_label(s: dict[str, str]) -> bool:
    """True when exampleLabel is present and non-empty."""
    v = s.get(EXAMPLE_LABEL_KEY)
    return isinstance(v, str) and bool(v.strip())


def has_answers(s: dict[str, str]) -> bool:
    """True when every /answers/ question-page key is present and non-empty."""
    return all(isinstance(s.get(k), str) and s[k].strip() for k in ANSWERS_KEYS)


def has_sheets(s: dict[str, str]) -> bool:
    """True when every country-sheet template key is present and non-empty."""
    return all(isinstance(s.get(k), str) and s[k].strip() for k in SHEET_KEYS)


def arb_name(lang: str) -> str:
    """site_pt_PT.arb: the app's underscore form, the same rule as the game's config.site_arb_path
    (team-lead + pm-release 2026-11-20)."""
    return f"site_{lang.replace('-', '_')}.arb"


def app_arb_name(lang: str) -> str:
    """app_pt_PT.arb: the game's app ARB name in packages/sort_platform/l10n/ or pipeline/translation/staging/ (Story 18.4)."""
    return f"app_{lang.replace('-', '_')}.arb"


def game_app_arb(game: pathlib.Path, ref: str, lang: str) -> tuple[str, str] | None:
    """Read a locale's app_<tag>.arb from the game repo at ref: l10n/ first, then staging/.

    Returns (repo_relative_path, text) for the first directory that contains the file,
    or None if absent in both.
    """
    name = app_arb_name(lang)
    for directory in GAME_APP_DIRS:
        path = f"{directory}/{name}"
        r = subprocess.run(["git", "-C", str(game), "show", f"{ref}:{path}"], capture_output=True, text=True)
        if r.returncode == 0:
            return path, r.stdout
    return None


def arb_path(lang: str, root: pathlib.Path = ROOT) -> pathlib.Path:
    return root / I18N / arb_name(lang)


@functools.lru_cache(maxsize=None)
def _load(path: str) -> dict:
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def strings(lang: str, root: pathlib.Path = ROOT) -> dict[str, str]:
    """The ARB's messages (no @-metadata). Every required English key must be present."""
    en = {k: v for k, v in _load(str(arb_path("en", root))).items() if not k.startswith("@")}
    if lang == "en":
        return en
    p = arb_path(lang, root)
    if not p.exists():
        raise SystemExit(f"{p.relative_to(root)}: missing (language {lang} is published)")
    got = {k: v for k, v in _load(str(p)).items() if not k.startswith("@")}
    en_keys = set(en)
    got_keys = set(got)
    required = en_keys - OPTIONAL_KEYS
    empty_opt_list: list[str] = []
    for group in OPTIONAL_GROUPS:
        present = got_keys & group
        if present:
            required |= (group & en_keys)
            empty_opt_list.extend(
                k for k in present
                if not isinstance(got[k], str) or not got[k].strip()
            )
    missing = sorted(required - got_keys)
    extra = sorted(got_keys - en_keys)
    empty_opt = sorted(empty_opt_list)
    if missing or extra or empty_opt:
        parts = []
        if missing or extra:
            parts.append(f"missing {missing}, unknown {extra}")
        if empty_opt:
            parts.append(f"empty {empty_opt}")
        raise SystemExit(f"{p.relative_to(root)}: {'; '.join(parts)}")
    return got


# The game's locales (pipeline/translation/config.py DEFAULT_LOCALES). Only these
# may have site pages, and only their folders are managed in .assetsignore.
GAME_LOCALES = ("de", "pt-PT", "nl", "es-419", "fr", "ja", "it", "ru")


def _langs(root: pathlib.Path, field: str) -> list[str]:
    f = root / LANGS_FILE
    langs = json.loads(f.read_text(encoding="utf-8")).get(field, []) if f.exists() else []
    for lang in langs:
        if lang not in GAME_LOCALES:
            raise SystemExit(f"{LANGS_FILE}: {field} has {lang!r}, not one of the game's locales {GAME_LOCALES}")
    return langs


def published(root: pathlib.Path = ROOT) -> list[str]:
    """Languages whose pages are BUILT: their verified site_<x>.arb was pulled from game main."""
    return _langs(root, "published")


def served(root: pathlib.Path = ROOT) -> list[str]:
    """Languages whose pages are SERVED: the game's locales.json says "shipped" (pulled by build_i18n.py --pull,
    checked by --game). Every other built language page stays in .assetsignore, a 404, until then."""
    s = _langs(root, "served")
    not_built = sorted(set(s) - set(published(root)))
    if not_built:
        raise SystemExit(f"{LANGS_FILE}: served {not_built} but not published (no pages built)")
    return s


def sheets_published(root: pathlib.Path = ROOT) -> list[str]:
    """Languages whose country sheets are BUILT (must also have every SHEET_KEYS key in site_<lang>.arb)."""
    return _langs(root, "sheets_published")


def sheets_served(root: pathlib.Path = ROOT) -> list[str]:
    """Languages whose country sheets are SERVED (in sheets_published and not held in .assetsignore)."""
    s = _langs(root, "sheets_served")
    not_built = sorted(set(s) - set(sheets_published(root)))
    if not_built:
        raise SystemExit(f"{LANGS_FILE}: sheets_served {not_built} but not sheets_published (no sheets built)")
    return s


def held_sheet_paths(root: pathlib.Path = ROOT) -> list[str]:
    """Root-anchored .assetsignore subpath lines for languages in sheets_published but not sheets_served."""
    s_served = set(sheets_served(root))
    return [f"/{folder(lg)}countries/" for lg in sheets_published(root) if lg not in s_served]


def assetsignore_entries(root: pathlib.Path = ROOT) -> set[str]:
    """Normalized entries from .assetsignore (leading/trailing slashes stripped, comments skipped)."""
    f = root / ".assetsignore"
    if not f.exists():
        return set()
    return {
        ln.strip().strip("/")
        for ln in f.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }


def is_assetsignored(
    rel: str | pathlib.Path,
    entries: set[str] | None = None,
    root: pathlib.Path = ROOT,
) -> bool:
    """True when repo-relative path `rel` matches any top-level or subpath entry in .assetsignore."""
    if entries is None:
        entries = assetsignore_entries(root)
    posix = pathlib.PurePosixPath(str(rel).replace("\\", "/")).as_posix().lstrip("/")
    parts = [p for p in posix.split("/") if p]
    for i in range(1, len(parts) + 1):
        if "/".join(parts[:i]) in entries:
            return True
    return False


def locale_from_folder(tag: str) -> str | None:
    """Map a lowercase URL folder tag ('pt-pt', 'es-419', 'de') to its canonical GAME_LOCALES tag."""
    low = tag.lower().strip("/")
    for lg in GAME_LOCALES:
        if lg.lower() == low:
            return lg
    return None


def switch_labels(root: pathlib.Path = ROOT) -> dict[str, str]:
    """Localized Settings switch labels pulled from the game's packages/sort_platform/l10n/app_<tag>.arb
    (key settingsShareUsage, Story 18.4)."""
    f = root / LANGS_FILE
    raw = json.loads(f.read_text(encoding="utf-8")).get("switch_labels", {}) if f.exists() else {}
    if not isinstance(raw, dict):
        raise SystemExit(f"{LANGS_FILE}: switch_labels must be an object")
    out = {}
    for lang, val in raw.items():
        if lang not in GAME_LOCALES:
            raise SystemExit(f"{LANGS_FILE}: switch_labels has {lang!r}, not one of the game's locales {GAME_LOCALES}")
        if not isinstance(val, str) or not val.strip():
            raise SystemExit(f"{LANGS_FILE}: switch_labels[{lang!r}] must be a non-empty string")
        out[lang] = val
    return out


def switch_label(lang: str, root: pathlib.Path = ROOT) -> str | None:
    return switch_labels(root).get(lang)


def folder(lang: str) -> str:
    return "" if lang == "en" else lang.lower() + "/"


def page_lang(text: str) -> str:
    m = re.search(r'<html\b[^>]*\blang="([^"]+)"', text)
    return m.group(1) if m else "en"


@functools.lru_cache(maxsize=None)
def cldr(lang: str, ms: int, isos: tuple[str, ...] = ()) -> dict:
    out = subprocess.run(["node", str(ROOT / "scripts" / "cldr.mjs"), lang, str(ms), *isos],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def cldr_batch(payload: dict) -> dict:
    """Batch CLDR formatting for country sheets via scripts/cldr.mjs --batch (one Node call per language)."""
    out = subprocess.run(
        ["node", str(ROOT / "scripts" / "cldr.mjs"), "--batch"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


def fill(template: str, **values: str) -> str:
    """ICU-style {name} placeholders, all of which must be supplied."""
    def sub(m):
        name, dot = m.group(1), m.group(2) or ""
        if name not in values:
            raise SystemExit(f"string {template!r}: no value for {{{name}}}")
        val = values[name]
        # Avoid a doubled period when a localized value (e.g. Russian CLDR date
        # "10 декабря 2026 г.") already ends with "." before a template ".".
        return val + ("" if dot and val.endswith(".") else dot)
    return re.sub(r"\{([A-Za-z]+)\}(\.(?!\.))?", sub, template)
