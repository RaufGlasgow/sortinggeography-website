#!/usr/bin/env python3
"""Build the home page in every published site language (Story 18.4).

src/templates/index.html.tmpl + src/i18n/site_<lang>.arb -> index.html (en) and
<lang lowercased>/index.html for each language in src/site_languages.json
"published". Markers in the template:

    {{key}}            the ARB message (HTML-escaped, except the inline tags the
                       English value itself carries: <em>, <a href="...">)
    {{@lang}}          the language tag (de, pt-PT)
    {{@root}}          "" on the English page, "../" on a language page
    {{@country:XX}}    the CLDR name of country XX in that language
    {{@alternates}}    hreflang links for every published language + x-default
                       (empty while English is the only language)

Launch regions (<!-- launch:NAME -->) stay empty here; scripts/build_launch.py
fills them in each page's language.

    python3 scripts/build_i18n.py           # write the pages
    python3 scripts/build_i18n.py --check   # CI: pages current, every gate green

Gates (--check): a published language has every key and no unknown one; no
value is left identical to English unless src/i18n/allow_identical.json lists
it for that language; each value keeps exactly the English inline tags; every
page is what the template builds (outside its launch regions).
"""
from __future__ import annotations

import html
from html.parser import HTMLParser
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import build_launch  # noqa: E402
import build_sitemap  # noqa: E402
import site_i18n  # noqa: E402

ROOT = site_i18n.ROOT
TEMPLATE = "src/templates/index.html.tmpl"
ALLOW = "src/i18n/allow_identical.json"
SITE = "https://sortinggeography.com/"
INLINE_TAG = re.compile(r"</?(?:em|a|strong)\b[^>]*>")
MARKER = re.compile(r"\{\{(@?[A-Za-z][A-Za-z0-9]*)(?::([A-Z]{2}))?\}\}")
REGION = build_launch.REGION


ANY_TAG = re.compile(r"<[^<>]*>")


def tags(value: str) -> list[str]:
    """EVERY tag with its attributes, plus any stray < or > (the same rule as the game's site.tag_problems,
    18.4a review M5): an unknown tag must never pass because the check did not know its name."""
    stray = ["stray " + c for c in ANY_TAG.sub("", value) if c in "<>"]
    return sorted(ANY_TAG.findall(value)) + sorted(stray)


def placeholders(value: str) -> list[str]:
    return sorted(re.findall(r"\{([A-Za-z]+)\}", value))


# The pages each language gets (pm-release 2026-11-20): home, support and
# answers pages (English fallback until translated); privacy is the English
# policy under a one-line translated note.
# name -> (template, path under the language folder, depth below it, also built for English?)
ANSWERS_PAGES = (
    ("answers-worldle", "src/templates/answers_worldle.html.tmpl", "answers/daily-geography-game-like-worldle/"),
    ("answers-order", "src/templates/answers_order.html.tmpl", "answers/game-put-countries-in-order/"),
    ("answers-offline", "src/templates/answers_offline.html.tmpl", "answers/offline-geography-quiz-app/"),
)
VERIFIED_EXTERNAL_URLS = frozenset({
    "https://worldle.teuteuf.fr/",
    "https://apps.apple.com/app/id6505002321",
    "https://play.google.com/store/apps/details?id=fr.teuteuf.worldle.twa",
    "https://globle-game.com/",
    "https://www.seterra.com/",
    "https://play.google.com/store/apps/details?id=com.seterra",
    "https://www.geoguessr.com/",
    "https://play.google.com/store/apps/details?id=com.geoguessr.app",
    "https://travle.earth/",
    "https://countryle.com/",
    "https://games.oec.world/en/tradle",
    "https://www.geogridgame.com/",
})
PAGES = {
    "index": ("src/templates/index.html.tmpl", "", 0, True),
    "support": ("src/templates/support.html.tmpl", "support/", 1, True),
    "privacy": ("src/templates/privacy.html.tmpl", "privacy/", 1, False),   # /privacy/ itself stays hand-written
    **{name: (tpl, path, 2, True) for name, tpl, path in ANSWERS_PAGES},
}
LANG_TARGETS = ("", "support/", "privacy/", *(path for _n, _t, path in ANSWERS_PAGES))   # links that stay inside the visitor's language
FEATURE_REGION = re.compile(r"(<!-- feature:([a-z0-9-]+) -->)(.*?)(<!-- /feature:\2 -->)", re.S)

HOW_TO_PLAY_DIR = "images/how-to-play"
HOW_TO_PLAY_W, HOW_TO_PLAY_H = 414, 900
HOW_TO_PLAY_STEPS = (
    ("howToPlayStep1Title", "howToPlayStep1Body", (("01-board.jpg", "howToPlayStep1Alt"),)),
    ("howToPlayStep2Title", "howToPlayStep2Body", (("02-reveal.jpg", "howToPlayStep2Alt"),)),
    ("howToPlayStep3Title", "howToPlayStep3Body", (("03-earned.jpg", "howToPlayStep3AltEarned"),
                                                   ("04-collection.jpg", "howToPlayStep3AltMap"))),
    ("howToPlayStep4Title", "howToPlayStep4Body", (("05-daily.jpg", "howToPlayStep4Alt"),)),
    ("howToPlayStep5Title", "howToPlayStep5Body", (("06-levels.jpg", "howToPlayStep5Alt"),)),
    ("howToPlayStep6Title", "howToPlayStep6Body", (("07-card.jpg", "howToPlayStep6Alt"),)),
)
HOW_TO_PLAY_FILES = tuple(fname for _t, _b, imgs in HOW_TO_PLAY_STEPS for fname, _alt in imgs)


def how_to_play_img_folder(lang: str, root: pathlib.Path = ROOT) -> tuple[str, bool]:
    """Return (folder_name, fell_back_to_en) for a language's How to play pictures.

    Uses images/how-to-play/<lang-folder>/ when that folder exists and holds every
    step picture; otherwise falls back to images/how-to-play/en/.
    """
    if lang == "en":
        return "en", False
    lang_folder = site_i18n.folder(lang).rstrip("/")
    d = root / HOW_TO_PLAY_DIR / lang_folder
    if d.is_dir() and all((d / fname).is_file() for fname in HOW_TO_PLAY_FILES):
        return lang_folder, False
    return "en", True


def how_to_play_html(lang: str, s: dict[str, str], rp: str, lp: str, root: pathlib.Path) -> str:
    """Render the illustrated How to play section, or '' when the language lacks its keys."""
    if not site_i18n.has_how_to_play(s):
        return ""
    img_folder, _fell_back = how_to_play_img_folder(lang, root)
    items = []
    for n, (title_k, body_k, imgs) in enumerate(HOW_TO_PLAY_STEPS, 1):
        media_cls = "a-htp-media a-htp-pair" if len(imgs) > 1 else "a-htp-media"
        img_lines = "\n".join(
            f'            <img src="{rp}{HOW_TO_PLAY_DIR}/{img_folder}/{fname}" '
            f'alt="{html.escape(s[alt_k], quote=True)}" '
            f'width="{HOW_TO_PLAY_W}" height="{HOW_TO_PLAY_H}" loading="lazy" decoding="async">'
            for fname, alt_k in imgs
        )
        items.append(
            f'        <li class="a-htp-step">\n'
            f'          <div class="a-htp-copy">\n'
            f'            <div class="a-htp-head">\n'
            f'              <span class="a-st-n" aria-hidden="true">{n}</span>\n'
            f'              <h3>{safe(s[title_k], rp, lp)}</h3>\n'
            f'            </div>\n'
            f'            <p>{safe(s[body_k], rp, lp)}</p>\n'
            f'          </div>\n'
            f'          <div class="{media_cls}">\n'
            f'{img_lines}\n'
            f'          </div>\n'
            f'        </li>'
        )
    steps_html = "\n".join(items)
    return (
        f'\n\n    <section class="a-sec" id="how-to-play">\n'
        f'      <h2>{safe(s["howToPlayTitle"], rp, lp)}</h2>\n'
        f'      <ol class="a-htp" role="list">\n'
        f'{steps_html}\n'
        f'      </ol>\n'
        f'    </section>'
    )


def how_to_play_report(root: pathlib.Path = ROOT) -> tuple[list[str], list[str]]:
    """Return (missing_langs, fallback_warnings) across published languages."""
    missing_langs: list[str] = []
    warnings: list[str] = []
    for lang in site_i18n.published(root):
        s = site_i18n.strings(lang, root)
        if not site_i18n.has_how_to_play(s):
            missing_langs.append(lang)
            continue
        lang_folder = site_i18n.folder(lang).rstrip("/")
        _folder, fell_back = how_to_play_img_folder(lang, root)
        if fell_back:
            warnings.append(
                f"WARNING: {lang}: using English how-to-play pictures "
                f"({HOW_TO_PLAY_DIR}/{lang_folder}/ missing or incomplete)"
            )
    return missing_langs, warnings


def prefixes(lang: str, page: str) -> tuple[str, str]:
    """(site root, language root) as relative prefixes from this page."""
    depth = PAGES[page][2]
    return "../" * (depth + (lang != "en")), "../" * depth


def _href(target: str, root: str, langroot: str) -> str:
    return (langroot if target.split("#")[0] in LANG_TARGETS else root) + target


def safe(value: str, root: str, langroot: str) -> str:
    """Escape everything except the inline tags; site-root-relative links get the right prefix."""
    parts = re.split(f"({INLINE_TAG.pattern})", value)
    out = []
    for part in parts:
        if INLINE_TAG.fullmatch(part or ""):
            out.append(re.sub(r'href="(?![a-z]+:|/|#)([^"]*)"', lambda m: f'href="{_href(m.group(1), root, langroot)}"', part))
        else:
            out.append(html.escape(part, quote=False))
    return "".join(out)


def page_url(lang: str, page: str) -> str:
    return SITE + site_i18n.folder(lang) + PAGES[page][1]


# review-share L1: a language's privacy page is the English policy under a translated note, so it is not a
# German (or any) alternate of /privacy/: no hreflang on it, and build_seo canonicals it to /privacy/.
NOT_ALTERNATES = ("privacy",)


def alternates(page: str, langs: list[str]) -> str:
    if not langs or page in NOT_ALTERNATES:
        return ""
    links = [f'<link rel="alternate" hreflang="{lg}" href="{page_url(lg, page)}">' for lg in ["en", *langs]]
    links.append(f'<link rel="alternate" hreflang="x-default" href="{page_url("en", page)}">')
    return "\n" + "\n".join(links)


def english_privacy(root: pathlib.Path, lang_root: str) -> str:
    """The English policy's <main> body for a language's privacy page: comments out, links re-rooted one folder
    deeper (support and privacy stay in the visitor's language), feature regions kept so build_features
    renders and checks them as on /privacy/."""
    text = (root / "privacy/index.html").read_text(encoding="utf-8")
    body = re.search(r"<main[^>]*>(.*)</main>", text, re.S).group(1)
    body = re.sub(r"<!--(?!\s*/?feature:).*?-->", "", body, flags=re.S)
    body = re.sub(r'href="\.\./([^"]*)"', lambda m: "href=\"" + ("../" + m.group(1) if m.group(1).split("#")[0] in LANG_TARGETS else "../../" + m.group(1)) + "\"", body)
    return body.strip("\n")


def render(lang: str, root: pathlib.Path = ROOT, page: str = "index") -> str:
    tpl_path = PAGES[page][0]
    tpl = (root / tpl_path).read_text(encoding="utf-8")
    en = site_i18n.strings("en", root)
    s = site_i18n.strings(lang, root)
    rp, lp = prefixes(lang, page)
    isos = tuple(sorted(set(re.findall(r"\{\{@country:([A-Z]{2})\}\}", tpl))))
    c = site_i18n.cldr(lang, build_launch.release_ms(root), isos)
    langs = site_i18n.served(root)          # hreflang only to pages a visitor can open

    def sub(m):
        name, arg = m.group(1), m.group(2)
        if name == "@lang":
            return lang
        if name == "@root":
            return rp
        if name == "@langroot":
            return lp
        if name == "@canonical":
            return page_url(lang, page)
        if name == "@country":
            return html.escape(c["countries"][arg])
        if name == "@alternates":
            if lang != "en" and lang not in langs:
                return ""
            return alternates(page, langs)
        if name == "@englishPrivacy":
            return english_privacy(root, rp)
        if name == "@answersLangAttr":
            return "" if (lang == "en" or site_i18n.has_answers(s)) else ' lang="en"'
        if name == "@howToPlayNav":
            if not site_i18n.has_how_to_play(s):
                return ""
            return f'\n      <a href="#how-to-play">{safe(s["navHowToPlay"], rp, lp)}</a>'
        if name == "@howToPlay":
            return how_to_play_html(lang, s, rp, lp, root)
        if name == "@exampleLabel":
            if not site_i18n.has_example_label(en):
                raise SystemExit(f"{tpl_path}: site_en.arb is missing or has empty {site_i18n.EXAMPLE_LABEL_KEY}")
            if not site_i18n.has_example_label(s):
                return ""
            return f'<span class="a-board-label">{safe(s[site_i18n.EXAMPLE_LABEL_KEY], rp, lp)}</span> '
        if name.startswith("@"):
            raise SystemExit(f"{tpl_path}: unknown marker {m.group(0)}")
        if name in s:
            return safe(s[name], rp, lp)
        if name in site_i18n.ANSWERS_KEYS and name in en:
            return safe(en[name], rp, lp)
        raise SystemExit(f"{tpl_path}: {{{{{name}}}}} is not in site_en.arb")
    return MARKER.sub(sub, tpl)


def pages_for(lang: str) -> list[str]:
    return [pg for pg, (_t, _p, _d, en_too) in PAGES.items() if lang != "en" or en_too]


def page_path(lang: str, page: str = "index") -> str:
    return f"{site_i18n.folder(lang)}{PAGES[page][1]}index.html"


def empty_regions(text: str) -> str:
    """Launch and feature regions emptied: what the template alone builds."""
    text = REGION.sub(lambda m: m.group(1) + m.group(4), text)
    text = re.sub(r"(<!-- seo:head -->).*?(<!-- /seo:head -->)", r"\1\2", text, flags=re.S)   # build_seo fills it
    return FEATURE_REGION.sub(lambda m: m.group(1) + m.group(4), text)


def _load_allow(root: pathlib.Path) -> dict:
    p = root / ALLOW
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


EXAMPLE_INTERACTIVE_ATTR = re.compile(
    r'\b(?:tabindex\s*=|draggable\s*=|role\s*=\s*["\']?(?:button|listbox|option)\b)',
    re.I,
)
EXAMPLE_INTERACTIVE_CSS = re.compile(
    r'cursor\s*:\s*(?:grab|grabbing|pointer|move)\b',
    re.I,
)


def check_home_example_board(root: pathlib.Path = ROOT) -> list[str]:
    """Check every published language's home-page example board label and non-interactive guard."""
    bad: list[str] = []
    en = site_i18n.strings("en", root)
    en_label = en.get(site_i18n.EXAMPLE_LABEL_KEY, "").strip()
    if not en_label:
        bad.append(f"site_en.arb: missing or empty {site_i18n.EXAMPLE_LABEL_KEY}")
        return bad
    for lang in ["en", *site_i18n.published(root)]:
        rel = page_path(lang, "index")
        if lang == "en":
            s = en
        else:
            try:
                s = site_i18n.strings(lang, root)
            except SystemExit as e:
                bad.append(str(e))
                continue
        p = root / rel
        if not p.is_file():
            bad.append(f"{rel} is missing")
            continue
        text = p.read_text(encoding="utf-8")
        m = re.search(
            r'<div class="a-sample">\s*(<figure\b[^>]*class="[^"]*\ba-board\b[^"]*"[^>]*>.*?</figure>)',
            text,
            re.S,
        )
        if not m:
            bad.append(f'{rel}: missing <figure class="a-board"> inside .a-sample')
            continue
        fig = m.group(1)
        cap_m = re.search(r"<figcaption\b[^>]*>(.*?)</figcaption>", fig, re.S)
        if not cap_m:
            bad.append(f"{rel}: example board <figure> is missing <figcaption>")
        else:
            cap = cap_m.group(1)
            label_m = re.search(r'<span\b[^>]*class="[^"]*\ba-board-label\b[^"]*"[^>]*>(.*?)</span>', cap, re.S)
            if site_i18n.has_example_label(s):
                expected = s[site_i18n.EXAMPLE_LABEL_KEY].strip()
                if not label_m or html.unescape(label_m.group(1)).strip() != expected:
                    bad.append(f"{rel}: example board <figcaption> must carry label {expected!r}")
            else:
                if label_m or "a-board-label" in text:
                    bad.append(f"{rel}: must omit .a-board-label while {site_i18n.EXAMPLE_LABEL_KEY} is untranslated")
                if en_label in text or en_label in html.unescape(text):
                    bad.append(f"{rel}: English {site_i18n.EXAMPLE_LABEL_KEY} ({en_label!r}) leaked onto {lang} page")
        for im in EXAMPLE_INTERACTIVE_ATTR.finditer(fig):
            bad.append(f"{rel}: example board has interactive affordance {im.group(0)!r}")
    css_path = root / "style.css"
    if css_path.is_file():
        css = re.sub(r"/\*.*?\*/", " ", css_path.read_text(encoding="utf-8"), flags=re.S)
        for rule_m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
            selector, body = rule_m.group(1), rule_m.group(2)
            if ".a-board" in selector or ".a-sample" in selector:
                if ":hover" in selector:
                    bad.append(f"style.css: example board selector {selector.strip()!r} must not have :hover")
                cm = EXAMPLE_INTERACTIVE_CSS.search(body)
                if cm:
                    bad.append(f"style.css: example board selector {selector.strip()!r} has {cm.group(0)!r}")
    return bad


class _AnswersExternalLinkParser(HTMLParser):
    """Collect external http(s) <a href> targets outside .only-post containers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, frozenset[str]]] = []
        self.external_links: list[str] = []

    def _in_only_post(self, extra: frozenset[str] = frozenset()) -> bool:
        all_cls = [cls for _t, cls in self._stack] + [extra]
        return any("only-post" in cls for cls in all_cls) and not any("only-pre" in cls for cls in all_cls)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        cls_tokens: set[str] = set()
        href: str | None = None
        for k, v in attrs:
            kl = k.lower()
            if kl == "class" and v:
                cls_tokens.update(v.split())
            elif kl == "href" and v:
                href = v.strip()
        classes = frozenset(cls_tokens)
        if tag_l == "a" and href and re.match(r"^https?://", href, re.I) and not self._in_only_post(classes):
            self.external_links.append(href)
        if tag_l not in build_launch.VOID_TAGS:
            self._stack.append((tag_l, classes))

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag_l:
                del self._stack[i:]
                break


def check_answers_pages(root: pathlib.Path = ROOT) -> list[str]:
    """Verify the /answers/ question pages exist for every served language and satisfy content/link rules."""
    bad: list[str] = []
    en = site_i18n.strings("en", root)
    missing_en = [k for k in site_i18n.ANSWERS_KEYS if k not in en or not en[k].strip()]
    if missing_en:
        bad.append(f"site_en.arb: missing answers keys {missing_en}")
        return bad
    unlisted = sorted(k for k in en if k.startswith("answers") and k not in site_i18n.ANSWERS_KEYS)
    if unlisted:
        bad.append(f"site_i18n.ANSWERS_KEYS: missing answers* keys from site_en.arb: {unlisted}")

    for lang in ["en", *site_i18n.served(root)]:
        try:
            s = en if lang == "en" else site_i18n.strings(lang, root)
        except SystemExit as e:
            bad.append(str(e))
            continue
        if lang != "en" and not site_i18n.has_answers(s):
            # Fail closed: an English page under /<lang>/ with hreflang=<lang> must never ship. The answers
            # strings come translated from the game's site pipeline (--pull) before this branch can deploy.
            missing = [k for k in site_i18n.ANSWERS_KEYS if not (s.get(k) or "").strip()]
            bad.append(f"{lang}: answers pages not translated yet ({len(missing)} keys missing); pull them from the game first")
        # Same whitespace folding as the page text below (str.split() also splits on the narrow no-break
        # space French puts before ':'), so a correct French line is not reported missing.
        expected_disclosure = " ".join((s.get("answersDisclosure") or en["answersDisclosure"]).split())
        for page_name, _tpl, _path in ANSWERS_PAGES:
            rel = page_path(lang, page_name)
            p = root / rel
            if not p.is_file():
                bad.append(f"{rel} is missing; run scripts/build_i18n.py")
                continue
            text = p.read_text(encoding="utf-8")
            h1 = re.search(r"<h1\b[^>]*>(.*?)</h1>", text, re.S)
            if not h1 or not html.unescape(re.sub(r"<[^>]+>", "", h1.group(1))).strip():
                bad.append(f"{rel}: missing non-empty <h1>")
            plain = html.unescape(re.sub(r"<[^>]+>", " ", text))
            if expected_disclosure not in " ".join(plain.split()):
                bad.append(f"{rel}: missing disclosure line {expected_disclosure!r}")
            for hit in build_launch.pre_state_store_links(text):
                bad.append(f"{rel}: store link outside .only-post: {hit}")
            parser = _AnswersExternalLinkParser()
            parser.feed(text)
            parser.close()
            for href in parser.external_links:
                if href.startswith(SITE):
                    continue
                if href not in VERIFIED_EXTERNAL_URLS:
                    bad.append(f"{rel}: external link not in verified-facts URLs: {href}")
    return bad


def gates(root: pathlib.Path = ROOT) -> list[str]:
    bad = []
    en = site_i18n.strings("en", root)
    missing_en_htp = [k for k in site_i18n.HOW_TO_PLAY_KEYS if k not in en or not en[k].strip()]
    if missing_en_htp:
        bad.append(f"site_en.arb: missing how-to-play keys {missing_en_htp}")
    missing_en_sheets = [k for k in site_i18n.SHEET_KEYS if k not in en or not en[k].strip()]
    if missing_en_sheets:
        bad.append(f"site_en.arb: missing sheet keys {missing_en_sheets}")
    unlisted_sheets = sorted(k for k in en if k.startswith("sheet") and k not in site_i18n.SHEET_KEYS)
    if unlisted_sheets:
        bad.append(f"site_i18n.SHEET_KEYS: missing sheet* keys from site_en.arb: {unlisted_sheets}")
    bad.extend(check_home_example_board(root))
    bad.extend(check_answers_pages(root))
    for fname in HOW_TO_PLAY_FILES:
        if not (root / HOW_TO_PLAY_DIR / "en" / fname).is_file():
            bad.append(f"{HOW_TO_PLAY_DIR}/en/{fname} is missing")
    allow = _load_allow(root)
    for lang in site_i18n.published(root):
        try:
            s = site_i18n.strings(lang, root)
        except SystemExit as e:
            bad.append(str(e))
            continue
        raw_ok = allow.get(lang, {})
        if not isinstance(raw_ok, dict):
            bad.append(f"{ALLOW} {lang}: expected an object mapping key to exact English text")
            ok_same: dict[str, str] = {}
        else:
            ok_same = raw_ok
        for k, v in s.items():
            if not isinstance(v, str) or not v.strip():
                bad.append(f"site_{lang}.arb {k}: empty value")
                continue
            if v == en[k] and ok_same.get(k) != en[k]:
                bad.append(f"site_{lang}.arb {k}: still the English text ({v[:60]!r}); translate it or list it "
                           f"in {ALLOW} for {lang}")
            if tags(v) != tags(en[k]):
                bad.append(f"site_{lang}.arb {k}: inline tags {tags(v)} differ from English {tags(en[k])}")
            if placeholders(v) != placeholders(en[k]):
                bad.append(f"site_{lang}.arb {k}: placeholders {placeholders(v)} differ from English "
                           f"{placeholders(en[k])} (a date or platform would go missing)")
        for k in sorted(set(ok_same) - set(en)):
            bad.append(f"{ALLOW} {lang}: {k} is not a key")
    for lang in ["en", *site_i18n.published(root)]:
        for page in pages_for(lang):
            p = root / page_path(lang, page)
            if not p.exists():
                bad.append(f"{page_path(lang, page)} is missing; run scripts/build_i18n.py")
                continue
            try:
                rendered = render(lang, root, page)
            except SystemExit as e:
                bad.append(str(e))
                continue
            if empty_regions(p.read_text(encoding="utf-8")) != empty_regions(rendered):
                bad.append(f"{page_path(lang, page)} is stale or hand-edited; run scripts/build_i18n.py")
    # pm-release 2026-11-20: the hold is a gate. A built language page the game has not shipped must be in
    # .assetsignore (never uploaded, a 404); a served one must not be.
    try:
        want_ai = assetsignore_text(root)
    except SystemExit as e:
        want_ai = None
        bad.append(str(e))
    if want_ai is not None and _lines(root / ASSETSIGNORE) != set(want_ai.split()):
        bad.append(f"{ASSETSIGNORE} does not hold exactly the unshipped language pages {held(root)}; "
                   "run scripts/build_i18n.py")
    if (root / "sitemap.xml").read_text(encoding="utf-8") != sitemap_text(root):
        bad.append("sitemap.xml does not list exactly the published language pages; run scripts/build_i18n.py")
    known = {page_path(lg, pg) for lg in ["en", *site_i18n.published(root)] for pg in pages_for(lg)}
    for p in root.glob("*/index.html"):
        rel = str(p.relative_to(root))
        lang_dir = re.fullmatch(r"([a-z]{2,3}(?:-[a-z0-9]{2,4})?)/index\.html", rel)
        if lang_dir and rel not in known and site_i18n.page_lang(p.read_text(encoding="utf-8")) != "en":
            bad.append(f"{rel}: a language page whose language is not published")
    return bad


def sitemap_text(root: pathlib.Path = ROOT) -> str:
    """Delegate sitemap rendering to the single writer (scripts/build_sitemap.py)."""
    return build_sitemap.render(root)


ASSETSIGNORE = ".assetsignore"


def held(root: pathlib.Path = ROOT) -> list[str]:
    """Built language folders that are not served yet: each must be root-anchored in .assetsignore (e.g. /de/)
    so Cloudflare Workers Static Assets does not also drop countries/<iso>/."""
    s = set(site_i18n.served(root))
    return ["/" + site_i18n.folder(lg) for lg in site_i18n.published(root) if lg not in s]


def _lines(f: pathlib.Path) -> set[str]:
    return set(f.read_text(encoding="utf-8").split()) if f.exists() else set()


def assetsignore_text(root: pathlib.Path = ROOT) -> str:
    """.assetsignore with exactly the held language folders; every other line (including subpath holds like
    /<lang>/countries/ managed by build_sheets.py) is kept as it is."""
    f = root / ASSETSIGNORE
    managed = {site_i18n.folder(lg).rstrip("/") for lg in site_i18n.GAME_LOCALES}
    lines = [ln for ln in (f.read_text(encoding="utf-8").splitlines() if f.exists() else [])
             if ln.strip().strip("/") not in managed]
    return "\n".join(lines + held(root)) + "\n"


def build(root: pathlib.Path = ROOT) -> None:
    ai = root / ASSETSIGNORE
    want_ai = assetsignore_text(root)
    if not ai.exists() or _lines(ai) != set(want_ai.split()):   # the order of lines does not matter
        ai.write_text(want_ai, encoding="utf-8")
        print(f"wrote {ASSETSIGNORE} (held: {held(root) or 'none'})")
    for lang in ["en", *site_i18n.published(root)]:
        for page in pages_for(lang):
            p = root / page_path(lang, page)
            new = render(lang, root, page)
            old = p.read_text(encoding="utf-8") if p.exists() else ""
            if empty_regions(old) != empty_regions(new):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(new, encoding="utf-8")
                print(f"wrote {page_path(lang, page)}")
    missing_htp, htp_warnings = how_to_play_report(root)
    if missing_htp:
        print(f"how-to-play omitted (missing keys): {', '.join(missing_htp)}")
    for w in htp_warnings:
        print(w)
    import build_play
    build_play.build(root)
    build_launch.build(root)
    import build_features
    import build_seo
    build_features.build(root)
    build_seo.build(root)
    build_sitemap.build(root)


# ---------------------------------------------------------------------------
# Pull-and-hold (pm-release 2026-11-20): the verified site strings live on the
# game's main (pipeline/translation/site/site_<x>.arb, Story 8.33). --pull copies
# them here and records which languages are built and which are served; --game
# (a deploy step) fails if anything here differs from the game's main.
# ---------------------------------------------------------------------------
import subprocess  # noqa: E402

GAME_SITE = "pipeline/translation/site"
GAME_ALLOW = f"{GAME_SITE}/allow_identical.json"
ALLOW_NOTE = (
    "Site ARB keys whose exact text in a language is legitimately identical to English (Story 18.4). "
    "Pulled from the game's pipeline/translation/site/allow_identical.json by scripts/build_i18n.py --pull."
)
GAME_APP_L10N = site_i18n.GAME_APP_L10N
GAME_APP_STAGING = site_i18n.GAME_APP_STAGING
GAME_LOCALES_JSON = "pipeline/translation/locales.json"


def parse_game_allow(
    raw_text: str | None,
    en: dict[str, str],
    locales: list[str] | tuple[str, ...],
) -> dict[str, dict[str, str]]:
    """Derive per-locale {key: exact_text} exemptions from the game's site allow_identical.json.

    Mirrors the game's site._parse_site_allow + gates.allow_identical: only entries with
    text == en (and not numbers_differ) that match the current English text count.
    """
    if raw_text is None:
        return {}
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as e:
        raise GameError(f"{GAME_ALLOW}: invalid JSON: {e}")
    if not isinstance(raw, dict):
        raise GameError(f"{GAME_ALLOW}: expected a JSON object")
    out: dict[str, dict[str, str]] = {}
    for ent in raw.get("keys", []):
        if not isinstance(ent, dict) or not ent.get("key") or "en" not in ent or "text" not in ent:
            raise GameError(f"{GAME_ALLOW}: entry {ent!r} needs key, en and text")
        if ent.get("numbers_differ"):
            continue
        if ent["text"] != ent["en"]:
            continue
        key = ent["key"]
        if key not in en or ent["en"] != en[key]:
            continue
        ent_locs = ent.get("locales", [])
        targets = list(locales) if "*" in ent_locs else [lg for lg in locales if lg in ent_locs]
        for lg in targets:
            out.setdefault(lg, {})[key] = ent["en"]
    for ent in raw.get("values", []):
        if not isinstance(ent, dict) or not isinstance(ent.get("value"), str):
            continue
        val = ent["value"]
        ent_locs = ent.get("locales", [])
        targets = list(locales) if (not ent_locs or "*" in ent_locs) else [lg for lg in locales if lg in ent_locs]
        for k, en_val in en.items():
            if en_val == val:
                for lg in targets:
                    out.setdefault(lg, {})[k] = en_val
    return {lg: dict(sorted(out[lg].items())) for lg in locales if lg in out}


class GameError(Exception):
    pass


def _git(game: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(game), *args], capture_output=True, text=True)


def game_show(game: pathlib.Path, ref: str, path: str) -> str | None:
    r = _git(game, "show", f"{ref}:{path}")
    return r.stdout if r.returncode == 0 else None


def game_state(game: pathlib.Path, ref: str) -> dict:
    """What the game's main says, or GameError: any git problem fails, never reads as 'nothing yet'."""
    if _git(game, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
        raise GameError(f"{game}: not a git repo with a commit at {ref!r}")
    en = game_show(game, ref, f"{GAME_SITE}/site_en.arb")
    if en is None:
        raise GameError(f"{game}: no {GAME_SITE}/site_en.arb at {ref} (Story 18.4a not on the game's main?)")
    loc = game_show(game, ref, GAME_LOCALES_JSON)
    if loc is None:
        raise GameError(f"{game}: no {GAME_LOCALES_JSON} at {ref}")
    locales = json.loads(loc)
    arbs = {}
    switch_labels = {}
    for lg in site_i18n.GAME_LOCALES:
        text = game_show(game, ref, f"{GAME_SITE}/{site_i18n.arb_name(lg)}")
        if text is not None:
            arbs[lg] = text
        found = site_i18n.game_app_arb(game, ref, lg)
        if found is not None:
            app_path, app_text = found
            try:
                val = json.loads(app_text).get(site_i18n.SWITCH_ARB_KEY)
            except json.JSONDecodeError as e:
                raise GameError(f"{game}: invalid JSON in {app_path} at {ref}: {e}")
            if isinstance(val, str) and val.strip():
                switch_labels[lg] = val
    shipped = [lg for lg in site_i18n.GAME_LOCALES if locales.get(lg, {}).get("status") == "shipped"]
    # 18.4a review M2: only a site file the game's CI gate passed may be read: its sha256 must be in
    # pipeline/translation/site/gates.json (python -m translation site-gates).
    rec_text = game_show(game, ref, f"{GAME_SITE}/gates.json")
    if rec_text is None:
        raise GameError(f"{game}: no {GAME_SITE}/gates.json at {ref} (the site gate record, Story 18.4a)")
    record = json.loads(rec_text)
    allow_text = game_show(game, ref, GAME_ALLOW)
    return {
        "en": en,
        "arbs": arbs,
        "shipped": shipped,
        "record": record,
        "switch_labels": switch_labels,
        "allow": allow_text,
    }


def passed(state: dict, lang: str) -> bool:
    import hashlib
    text = state["arbs"].get(lang)
    if text is None:
        return False
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return state["record"].get(lang, {}).get("sha256") == sha


def _complete(text: str, en_keys: set[str]) -> bool:
    got = {k: v for k, v in json.loads(text).items() if not k.startswith("@")}
    got_keys = set(got)
    required = en_keys - site_i18n.OPTIONAL_KEYS
    for group in site_i18n.OPTIONAL_GROUPS:
        present = got_keys & group
        if present:
            if not ((group & en_keys) <= got_keys):
                return False
            if any(not isinstance(got[k], str) or not got[k].strip() for k in present):
                return False
            required |= (group & en_keys)
    return required <= got_keys


def plan(state: dict, root: pathlib.Path = ROOT) -> tuple[list[str], list[str]]:
    en_keys = set(site_i18n.strings("en", root))
    published = [lg for lg in site_i18n.GAME_LOCALES
                 if lg in state["arbs"] and _complete(state["arbs"][lg], en_keys) and passed(state, lg)]
    served = [lg for lg in published if lg in state["shipped"]]
    return published, served


def pull(game: pathlib.Path, ref: str, root: pathlib.Path = ROOT) -> None:
    state = game_state(game, ref)
    if state["en"] != (root / site_i18n.I18N / "site_en.arb").read_text(encoding="utf-8"):
        raise GameError("the game's site_en.arb differs from src/i18n/site_en.arb: copy the website's English "
                        "into the game (pipeline/translation/site/site_en.arb) first; the website is its author")
    published, served_ = plan(state, root)
    en = site_i18n.strings("en", root)
    pulled_allow = parse_game_allow(state["allow"], en, published)
    pulled_switches = {}
    for lg in published:
        label = state["switch_labels"].get(lg)
        if not label:
            raise GameError(
                f"the game's {GAME_APP_L10N}/{site_i18n.app_arb_name(lg)} "
                f"(and {GAME_APP_STAGING}/{site_i18n.app_arb_name(lg)}) at {ref} is missing "
                f"{site_i18n.SWITCH_ARB_KEY!r} (required for {lg} Settings switch label, Story 18.4)"
            )
        pulled_switches[lg] = label
    for lg in published:
        p = site_i18n.arb_path(lg, root)
        if not p.exists() or p.read_text(encoding="utf-8") != state["arbs"][lg]:
            p.write_text(state["arbs"][lg], encoding="utf-8")
            print(f"pulled {p.relative_to(root)}")
    allow_doc = {"_note": ALLOW_NOTE, **pulled_allow}
    allow_text = json.dumps(allow_doc, ensure_ascii=False, indent=2) + "\n"
    allow_path = root / ALLOW
    if not allow_path.exists() or allow_path.read_text(encoding="utf-8") != allow_text:
        allow_path.write_text(allow_text, encoding="utf-8")
        print(f"pulled {ALLOW}")
    f = root / site_i18n.LANGS_FILE
    data = json.loads(f.read_text(encoding="utf-8"))
    data["published"], data["served"] = published, served_
    if pulled_switches:
        data["switch_labels"] = pulled_switches
    else:
        data.pop("switch_labels", None)
    f.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    site_i18n._load.cache_clear()
    build(root)


def check_game(game: pathlib.Path, ref: str, root: pathlib.Path = ROOT) -> list[str]:
    try:
        state = game_state(game, ref)
    except GameError as e:
        return [str(e)]
    bad = []
    if state["en"] != (root / site_i18n.I18N / "site_en.arb").read_text(encoding="utf-8"):
        bad.append("src/i18n/site_en.arb is not byte-identical to the game's pipeline/translation/site/site_en.arb")
    published, served_ = plan(state, root)
    if site_i18n.published(root) != published:
        bad.append(f"built languages {site_i18n.published(root)} != the game's complete site ARBs {published}; "
                   "run scripts/build_i18n.py --pull")
    if site_i18n.served(root) != served_:
        bad.append(f"served languages {site_i18n.served(root)} != built and shipped on the game's main {served_}; "
                   "run scripts/build_i18n.py --pull")
    for lg in published:
        p = site_i18n.arb_path(lg, root)
        if not p.exists() or p.read_text(encoding="utf-8") != state["arbs"][lg]:
            bad.append(f"{p.relative_to(root)} differs from the game's {GAME_SITE}/{site_i18n.arb_name(lg)}")
    site_switches = site_i18n.switch_labels(root)
    for lg in published:
        game_label = state["switch_labels"].get(lg)
        if not game_label:
            bad.append(
                f"the game's {GAME_APP_L10N}/{site_i18n.app_arb_name(lg)} "
                f"(and {GAME_APP_STAGING}/{site_i18n.app_arb_name(lg)}) is missing {site_i18n.SWITCH_ARB_KEY!r} "
                f"(required for {lg} Settings switch label, Story 18.4)"
            )
        elif site_switches.get(lg) != game_label:
            bad.append(
                f"{site_i18n.LANGS_FILE}: switch_labels[{lg!r}] ({site_switches.get(lg)!r}) differs from "
                f"the game's {site_i18n.app_arb_name(lg)} ({game_label!r}); "
                "run scripts/build_i18n.py --pull"
            )
    extra_switches = sorted(set(site_switches) - set(published))
    if extra_switches:
        bad.append(f"{site_i18n.LANGS_FILE}: switch_labels has unpublished language(s) {extra_switches}")
    en = site_i18n.strings("en", root)
    try:
        want_allow = parse_game_allow(state["allow"], en, published)
    except GameError as e:
        bad.append(str(e))
    else:
        site_allow = {k: v for k, v in _load_allow(root).items() if k != "_note"}
        if site_allow != want_allow:
            bad.append(f"{ALLOW} differs from the game's {GAME_ALLOW}; run scripts/build_i18n.py --pull")
    en_keys = set(en)
    for lg in state["arbs"]:
        if _complete(state["arbs"][lg], en_keys) and not passed(state, lg):
            bad.append(f"the game's {GAME_SITE}/{site_i18n.arb_name(lg)} has no passing record in gates.json "
                       "(run `python -m translation site-gates` on the game side); the website will not read it")
    for lg in state["shipped"]:
        if lg not in published:
            bad.append(f"the game ships {lg} but has no complete site strings for it: /{site_i18n.folder(lg)} cannot be built")
    return bad + gates(root)


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--pull" in args or "--game" in args:
        flag = "--pull" if "--pull" in args else "--game"
        i = args.index(flag)
        if i + 1 >= len(args):
            raise SystemExit(f"{flag} needs the game repo's path")
        game = pathlib.Path(args[i + 1])
        ref = args[args.index("--ref") + 1] if "--ref" in args else "origin/main"
        if flag == "--pull":
            try:
                pull(game, ref)
            except GameError as e:
                raise SystemExit(f"pull FAILED: {e}")
            sys.exit(0)
        problems = check_game(game, ref)
        if problems:
            print(f"site language check FAILED against the game at {ref}:")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        s = site_i18n.served()
        held_ = [lg for lg in site_i18n.published() if lg not in s]
        print(f"ok   site languages match the game at {ref}. Serving: "
              f"{', '.join('/' + site_i18n.folder(lg) for lg in s) or 'English only'}"
              f"{'; held until shipped: ' + ', '.join('/' + site_i18n.folder(lg) for lg in held_) if held_ else ''}")
        sys.exit(0)

    if "--check" in args:
        problems = gates()
        if problems:
            print("site language check FAILED (Story 18.4):")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        print(f"ok   site languages: en + {site_i18n.published() or 'none published'}; pages current")
    else:
        build()
