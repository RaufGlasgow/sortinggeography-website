#!/usr/bin/env python3
"""Privacy and support text that depends on what the game does TODAY (18.9, F3).

The pages describe the game repo's main as it is, never a feature still being
built (team-lead ruling on review-share's F3, 2026-11-19). Three switches, in
src/features.json:

    analytics         the PostHog sink ships (posthog_flutter is a dependency;
                      Story 20.10)
    analytics_switch  Settings has "Share anonymous usage numbers" (Story 6.12)
    unlock            the paid unlock is on (kPaidUnlockEnabled = true; 6.3)
    bug_report        "Report a problem" (1.0.4): the app can send a problem
                      report to sortinggeography.com/api/bug (src/bug.js)

Each feature-dependent passage lives in a region of the page:

    <!-- feature:NAME -->  ...generated from FRAGMENTS below...  <!-- /feature:NAME -->

and its text for BOTH states is kept here, so a block taken out is ready to
put back: flip the switch in the same release as the feature, run this script,
commit both.

    python3 scripts/build_features.py                # rewrite the regions
    python3 scripts/build_features.py --check        # CI: regions current, no stray claim
    python3 scripts/build_features.py --game PATH    # BEFORE A DEPLOY: features.json
                                                      # matches the game repo's main

--check (CI, offline) fails when a region is stale or hand-edited, or when a
served page names a switched-off feature outside a region ("PostHog",
"Restore purchases", "subscription" ...).

Facts (src/facts.json, Story 18.9 press kit): the question count, the country
count, the data version, the shipped languages and one worked example. The
press and terms text reads them; a number typed by hand outside a region
("190 questions") fails --check; --game compares each with the game's main.

Placeholders: <span class="todo">...</span> marks something only Ra'uf can
supply (the legal entity). --game fails while any served page carries one, so
a page with a placeholder can be built and reviewed but never deployed.

--game reads the game repo's origin/main (git show, nothing checked out) and
fails when features.json says a feature is on that main does not have, or off
when main has it: either way the privacy page would be false. It cannot run in
this public repo's CI (the game repo is private), so it is a deploy step
(docs/DEPLOY-RUNBOOK.md), never skipped: no path, no deploy.
"""
from __future__ import annotations

import html
import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import site_i18n  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
FEATURES = ("analytics", "analytics_switch", "unlock", "age_screen", "reminders", "bug_report")
SWITCH_LABEL = "Share anonymous usage numbers"
SWITCH_NO_SINK = (f"Settings has a switch, <strong>{SWITCH_LABEL}</strong>. "
                  "This version of the game does not send any usage numbers yet, whatever the switch is set to.")
AGE_RECORD_KEY = r"""['"]age\.record['"]"""         # Story 6.17's kAgeRecordKey, the stored answer
IP_LINE = "discarded on arrival, never stored"          # F4: the one wording


def load_flags(root: pathlib.Path = ROOT) -> dict[str, bool]:
    data = json.loads((root / "src" / "features.json").read_text(encoding="utf-8"))
    flags = {k: data.get(k) for k in FEATURES}
    bad = [k for k, v in flags.items() if not isinstance(v, bool)]
    if bad:
        raise SystemExit(f"src/features.json: {', '.join(bad)} must be true or false")
    return flags


EXAMPLE_COUNTRIES = ("CA", "ID", "JP", "NO", "CL")
FACT_KEYS = ("dataset_version", "axes", "countries", "languages", "pt_highest_point_m",
             "coastline_example_order", "coastline_example_leader")
LANG_NAMES = {"en": "English", "de": "German", "pt-PT": "Portuguese (Portugal)", "nl": "Dutch",
              "es-419": "Spanish (Latin America)", "fr": "French", "ja": "Japanese",
              "it": "Italian", "ru": "Russian"}


def load_facts(root: pathlib.Path = ROOT) -> dict:
    facts = json.loads((root / "src" / "facts.json").read_text(encoding="utf-8"))
    missing = [k for k in FACT_KEYS if k not in facts]
    if missing:
        raise SystemExit(f"src/facts.json: missing {', '.join(missing)}")
    unknown = [t for t in facts["languages"] if t not in LANG_NAMES]
    if unknown:
        raise SystemExit(f"src/facts.json: no display name for {unknown}; add it to LANG_NAMES")
    order = facts["coastline_example_order"]
    if not (isinstance(order, list) and len(order) == 5
            and all(isinstance(c, str) and re.fullmatch(r"[A-Z]{2}", c) for c in order)
            and len(set(order)) == 5):
        raise SystemExit("src/facts.json: coastline_example_order must be 5 distinct ISO-2 codes")
    leader = facts["coastline_example_leader"]
    if not (isinstance(leader, str) and re.fullmatch(r"[A-Z]{2}", leader) and leader in order):
        raise SystemExit("src/facts.json: coastline_example_leader must be one of coastline_example_order")
    return facts


# The Google Play closed test (Story 20.3b): src/testers.json holds the two
# links Ra'uf gets when he makes the testers' group and the closed test, and
# Google's own numbers. A null link renders as a todo span, so the page can be
# built and reviewed now but --game refuses the deploy until both are real.
PACKAGE = "com.emptycupmedia.sorting_geography"     # --game checks it against main
GROUP_PREFIX = "https://groups.google.com/g/"
# A group name is letters, digits, dot, dash, underscore; nothing that could
# leave the href attribute (review-share T1).
GROUP_URL = re.compile(r"https://groups\.google\.com/g/[A-Za-z0-9._-]+")
OPTIN_URL = f"https://play.google.com/apps/testing/{PACKAGE}"


def load_testers(root: pathlib.Path = ROOT) -> dict:
    t = json.loads((root / "src" / "testers.json").read_text(encoding="utf-8"))
    for k in ("group_url", "optin_url", "days"):
        if k not in t:
            raise SystemExit(f"src/testers.json: missing {k}")
    # bool is an int in Python: refuse it explicitly (review-share T2).
    if type(t["days"]) is not int or t["days"] < 1:
        raise SystemExit("src/testers.json: days must be a whole number above 0")
    g, o = t["group_url"], t["optin_url"]
    if g is not None and not (isinstance(g, str) and GROUP_URL.fullmatch(g)):
        raise SystemExit(f"src/testers.json: group_url must be null or {GROUP_PREFIX}<name> "
                         "(letters, digits, '.', '-', '_')")
    if o is not None and o != OPTIN_URL:
        raise SystemExit(f"src/testers.json: optin_url must be null or exactly {OPTIN_URL}")
    return t


# Story 20.3c (team-lead 2026-11-20): until BOTH tester links are real, the
# tester page is not served at all. build() lists it in .assetsignore (Cloudflare
# then never uploads it: /testers/ is a 404), check() fails if that line and
# testers.json disagree or if any served page links to /testers/, and todos()
# looks only at served pages, so --game passes with its placeholders present.
# Once both links are set, build() drops the line and the page is checked as any.
TESTERS_IGNORE = "testers"
ASSETSIGNORE = ".assetsignore"


def testers_served(t: dict) -> bool:
    return t["group_url"] is not None and t["optin_url"] is not None


def ignored(root: pathlib.Path = ROOT) -> set[str]:
    """Top-level names Cloudflare does not serve (.assetsignore, one per line)."""
    f = root / ASSETSIGNORE
    if not f.exists():
        return set()
    return {ln.strip().strip("/") for ln in f.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")}


def is_served(p: pathlib.Path, root: pathlib.Path = ROOT) -> bool:
    rel = p.relative_to(root).as_posix()
    return not site_i18n.is_assetsignored(rel, ignored(root))


def assetsignore_text(root: pathlib.Path, served: bool) -> str:
    f = root / ASSETSIGNORE
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    lines = [ln for ln in lines if ln.strip().strip("/") != TESTERS_IGNORE]
    if not served:
        lines.append(TESTERS_IGNORE)
    return "\n".join(lines) + "\n"


def context(root: pathlib.Path = ROOT, flags: dict | None = None) -> dict:
    ctx = dict(load_flags(root) if flags is None else flags)
    ctx.setdefault("root", root)
    ctx.setdefault("facts", load_facts(root))
    ctx.setdefault("testers", load_testers(root))
    return ctx


def languages_text(tags) -> str:
    names = [LANG_NAMES[t] for t in tags]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# ---------------------------------------------------------------------------
# The text. Each fragment takes the flags and returns the region's HTML.
# ---------------------------------------------------------------------------

# Story 6.17 (pm-release draft 2026-11-20, privacy-age-screen-draft-2026-11-20.md; Ra'uf approves the wording):
# the app asks a date of birth once and keeps only whether the player is under 16. Off = today's page.
AGE_BULLET = ("When you first open this version of the game, it asks for your date of birth. It keeps only whether you are "
              "under 16, on your phone or tablet, and never sends it anywhere.")

# Story 12.7 (Ra'uf approved 2026-11-24): local play reminders, off until 12.7 ships.
REMINDERS_SENTENCE = (
    "If you turn on play reminders, they are scheduled on your phone or tablet and nothing is sent to us or anyone "
    "else; you can turn them off at any time in Settings."
)


def privacy_reminders(f):
    if not f["reminders"]:
        return ""
    return f"\n  <p>\n    {REMINDERS_SENTENCE}\n  </p>"


def privacy_ads_age(f):
    if not f["age_screen"]:
        return ("<p>\n    <strong>Every player is treated as possibly a child.</strong> The app does not ask\n"
                "    your age. Instead, every ad request tells Google to treat the player as a child,\n"
                "    and to show only ads suitable for all ages. That means:\n  </p>")
    # review-share A2: existing installs are asked on their first launch after the update, and an unreadable
    # record is asked again, so neither "the first time you open the game" nor "once" is true for everyone.
    return ("<p>\n    <strong>Every player is treated as possibly a child.</strong> When you first open this\n"
            "    version of the game, it asks for your date of birth. It uses the date only to work out whether you\n"
            "    are under 16 or 16 and over, keeps just that answer on your phone or tablet, and forgets\n"
            "    the date itself. The answer is never sent to us, to Google or to anyone else. Whatever you\n"
            "    answer, every ad request tells Google to treat the player as a child, and to show only ads\n"
            "    suitable for all ages. That means:\n  </p>")


def privacy_summary(f):
    out = [f"<li>{AGE_BULLET}</li>"] if f["age_screen"] else []
    if f["analytics"]:
        line = (("If you are 16 or over, the app" if f["age_screen"] else "The app") +
                " sends anonymous usage numbers so we can see which questions are too hard. "
                f"Your IP address is {IP_LINE}; no advertising ID, nothing that identifies you.")
        if f["analytics_switch"]:
            line += " You can switch them off in Settings."
        out.append(f"<li>{line}</li>")
    else:
        line = "The app sends no usage statistics of its own."
        if f["analytics_switch"]:
            line += " " + SWITCH_NO_SINK
        out.append(f"<li>{line}</li>")
    if f["unlock"]:
        out.append("<li>If you buy the unlock that removes ads, Google Play or the App Store "
                   "takes the payment. We never see your payment details.</li>")
    return "\n    ".join(out)


def privacy_connection(f):
    uses = ["to show ads"]
    if f["analytics"]:
        uses.append("to send the anonymous usage numbers described below")
    if f["unlock"]:
        uses.append("to check a purchase with the store")
    if f["bug_report"]:
        uses.append("to send a problem report when you choose to send one")
    if len(uses) == 1:
        tail = uses[0]
    else:
        tail = ", ".join(uses[:-1]) + " and " + uses[-1]
    # F5: true in every state. No puzzle waits on a connection; what does go
    # out is listed right here.
    return ("<p>\n    All the country data ships inside the app, so playing needs no connection and "
            f"nothing you do waits on one.\n    The app uses the internet only {tail}.\n  </p>")


def privacy_children(f):
    if not f["age_screen"]:
        return ("<p>\n    The game is suitable for children and is built for them as well as for adults: no\n"
                "    chat, no content from other players, no social features, nothing that asks for\n"
                f"    personal information{BUG_CHILDREN_EXCEPT if f['bug_report'] else ''}, and the ad settings described above for every player.\n  </p>")
    return ("<p>\n    The game is suitable for children and is built for them as well as for adults: no\n"
            "    chat, no content from other players, no social features, and the ad settings described\n"
            "    above for every player. The app asks for a date of birth, keeps only whether the\n"
            "    player is under 16 or 16 and over on the device, forgets the date itself, and sends\n"
            "    neither anywhere; " + ("apart from the optional email address in a problem report, " if f["bug_report"] else "")
            + "nothing else in the game asks for personal information.\n  </p>")


def privacy_analytics(f):
    if not f["analytics"]:
        switch = f"\n  <p>\n    {SWITCH_NO_SINK}\n  </p>" if f["analytics_switch"] else ""
        return ("<h2>Usage statistics</h2>\n  <p>\n    The app sends no usage statistics of its own: "
                "nothing about how you play is sent to us.\n    Apart from a result you choose to share"
                + (" and a problem report you choose to send" if f["bug_report"] else "") + ", "
                "the only data that leaves the device is what\n    Google's ad software receives, "
                f"described above.\n  </p>{switch}")
    switch = ""
    if f["analytics_switch"]:
        switch = ("\n  <p>\n    They are on unless you switch them off: in Settings, turn off\n    "
                  f"<strong>{SWITCH_LABEL}</strong>. Switching off stops the app recording usage numbers;\n    "
                  "any recorded just before that and not yet sent (for example while offline) may still be sent.\n  </p>")
    age = ""
    if f["age_screen"]:
        age = ("\n  <p>\n    If you are under 16, or the app does not know your age, it sends no usage statistics\n"
               "    at all. If you are 16 or over, it sends the anonymous usage numbers described here.\n  </p>")
    # review-share A1 / pm-release: with the age question on, "no question when you start the app" would
    # contradict it; the point it makes is that the app does not ask permission to send.
    no_question = ("The app does not ask whether it may send them." if f["age_screen"] else
                   "There is no question about this when\n    you start the app.")
    never_parts = []
    if f["age_screen"]:
        never_parts.append("for under-16 players")
    if f["analytics_switch"]:
        never_parts.append("if switched off")
    never = f" (never {' or '.join(never_parts)})" if never_parts else ""
    return f"""<h2>Anonymous usage statistics</h2>{age}
  <p>
    To understand which questions are too hard and where people give up, the app
    sends anonymous usage numbers: for example that a puzzle was finished, which
    question it was, the score, how many moves it took, whether it was the Daily,
    and whether an ad was shown.
    Each one also carries the app's version, the version of its country data, and
    whether the device runs Android or iOS.
  </p>
  <p>
    They go to PostHog, an analytics service, in its United States region. They are
    anonymous: they carry no name, no email, no advertising ID, no location and no
    other personal data. Your IP address is {IP_LINE}, and every event also asks
    PostHog not to work out a location from it. {no_question} The only link between one event and the next is a random
    number the app makes up the first time it sends usage numbers{never}, which is not tied to you,
    your device's advertising ID or anything outside this app. We look at them only
    as totals, never at one player.
  </p>{switch}"""


def privacy_unlock(f):
    if not f["unlock"]:
        return ""
    return """<h2>Buying the unlock</h2>
  <p>
    Every question, every country and the Daily are free. A purchase removes the ads,
    and does nothing else. The payment is handled entirely by Google Play or the App
    Store, under your account there; we never see your card, your name or your store
    account. The app keeps only a note on your device that the unlock is owned, and
    asks the store to confirm it.
  </p>"""


# 1.0.4 "Report a problem" (owner, 1 Jan 2027). Facts, read 2027-01-01 on feat/bug-report-104 and this repo:
#   what is sent   packages/sort_platform/lib/src/bug_report/bug_report.dart (description, timestamp, optional
#                  screenshot and email, device_info: platform, model, os_version, app_version, build_number,
#                  dataset_version, network_status, game_language); app_en.arb bugReport* (Send report, the
#                  queued "Saved on your device" state, "Email (optional, only to reply to you)")
#   website        src/bug.js: stored in KV for at most 90 days (BUG_TTL_SECONDS), deleted on the Mac's ack,
#                  the IP only keys the rate limit and is not stored with the report
#   Mac            scripts/bug/bug_pull.sh: screenshot and the email stay on the Mac; the issue gets neither
# Off = today's page, word for word.
BUG_CHILDREN_EXCEPT = " except the optional email address in a problem report"
PRIVACY_UPDATED = {False: "25 November 2026", True: "1 January 2027"}


def privacy_updated(f):
    return f'<p class="muted">Last updated {PRIVACY_UPDATED[f["bug_report"]]}.</p>'


def privacy_account_summary(f):
    if not f["bug_report"]:
        return "<li>No account, no sign-in, and the game never asks for your name, email or phone number.</li>"
    return ("<li>No account, no sign-in, and the game never asks for your name or phone number. It asks for an "
            "email address only if you choose to add one to a problem report, so we can reply.</li>")


def privacy_account(f):
    if not f["bug_report"]:
        return ("<p>\n    There is no account to create and no way to sign in. The game does not ask for your\n"
                "    name, your email address or your phone number, because it has no use for any of them.\n  </p>")
    return ("<p>\n    There is no account to create and no way to sign in. The game does not ask for your\n"
            "    name or your phone number, because it has no use for them. The one place it offers to take\n"
            "    an email address is a problem report, and only if you choose to give one so we can reply\n"
            '    (see <a href="#problem-reports">Problem reports</a>).\n  </p>')


def privacy_bug_report(f):
    if not f["bug_report"]:
        return ""
    return """<h2 id="problem-reports">Problem reports</h2>
  <p>
    If something goes wrong, you can tell us from inside the game: tap <strong>Report a problem</strong>
    at the top of Settings, or shake your phone or tablet. Nothing is sent unless you tap
    <strong>Send report</strong>. If you are offline at that moment, the report waits on your device
    and is sent the next time the game can reach the internet.
  </p>
  <p>
    A report holds what you wrote, when you sent it, and a few facts about your device and the game:
    Android or iOS, the device model, the system version, the app's version and build number, the
    version of its country data, the language the game is in, and the kind of network connection.
    If you choose, it also holds a screenshot of the screen you were on and an email address. The
    email is optional, and we use it only to reply to you about that report.
  </p>
  <p>
    The report is kept on this website's server at Cloudflare until our own computer collects it,
    and for 90 days at most; once collected, it is deleted from the website. Cloudflare sees your IP
    address, as it does for any visit to this site, but it is not saved with the report. The email
    and the screenshot then stay on our computer only. What you wrote and the device facts become an
    entry in our bug tracker on GitHub, without the email. Please do not write anything personal in
    the report itself. To have a report you sent deleted, write to
    <a href="mailto:support@sortinggeography.com">support@sortinggeography.com</a>.
  </p>"""


def support_collect(f):
    s = _s(f)
    key = "supportCollectReportText" if f["bug_report"] else "supportCollectText"
    # the privacy link is relative to the support page: ../privacy/ is the page's own language
    text = s[key].replace('href="privacy/"', 'href="../privacy/"')
    return f"<p>\n    {_w(text)}\n  </p>"


def support_delete(f):
    s = _s(f)
    text = s["supportDeleteText"] + (" " + s["supportDeleteReportText"] if f["bug_report"] else "")
    return f"<p>\n    {_w(text)}\n  </p>"


# Story 18.4: the support answers in the page's own language, from
# src/i18n/site_<lang>.arb (every state of every switch is a key there).
def _s(f) -> dict:
    return f.get("s") or site_i18n.strings("en", f.get("root", ROOT))


def _w(text: str) -> str:
    """A site string into a region: escaped, except its own inline tags (<a>, <strong>)."""
    parts = re.split(r"(</?(?:em|a|strong)\b[^>]*>)", text)
    return "".join(p if re.fullmatch(r"</?(?:em|a|strong)\b[^>]*>", p or "") else html.escape(p, quote=False)
                   for p in parts)


def support_free(f):
    s = _s(f)
    text = s["supportFreeText"] + (" " + s["supportFreeUnlock"] if f["unlock"] else "")
    return f"<p>\n    {_w(text)}\n  </p>"


def support_unlock(f):
    if not f["unlock"]:
        return ""
    s = _s(f)
    return (f"<h3>{_w(s['supportUnlockAdsTitle'])}</h3>\n  <p>\n    {_w(s['supportUnlockAdsText'])}\n  </p>\n\n"
            f"  <h3>{_w(s['supportUnlockCancelTitle'])}</h3>\n  <p>\n    {_w(s['supportUnlockCancelText'])}\n  </p>")


def _switch_sentence(f, s: dict, key: str) -> str:
    lang = f.get("lang", "en")
    if lang == "en":
        label = SWITCH_LABEL
    else:
        # Story 18.4: the label must come from the game's packages/sort_platform/l10n/app_<tag>.arb
        # (settingsShareUsage), pulled into src/site_languages.json by build_i18n.py --pull; refuse rather than guess.
        label = site_i18n.switch_label(lang, f.get("root", ROOT))
        if not label:
            raise SystemExit(
                f"support-analytics: missing {lang} Settings switch label ({site_i18n.SWITCH_ARB_KEY}) "
                f"from the game's packages/sort_platform/l10n/{site_i18n.app_arb_name(lang)}; "
                "run scripts/build_i18n.py --pull"
            )
    return site_i18n.fill(s[key], switch=html.escape(label))


def support_analytics(f):
    s = _s(f)
    if not f["analytics"]:
        # the privacy link is relative to the support page: ../privacy/ is the page's own language
        off = s["supportAnalyticsOffText"].replace('href="privacy/"', 'href="../privacy/"')
        if f["analytics_switch"]:
            switch = _switch_sentence(f, s, "supportAnalyticsOffSwitchText")
            return f"<h3>{_w(s['supportAnalyticsTitle'])}</h3>\n  <p>\n    {_w(off)}\n    {switch}\n  </p>"
        return f"<h3>{_w(s['supportAnalyticsTitle'])}</h3>\n  <p>\n    {_w(off)}\n  </p>"
    if f["age_screen"]:
        if f.get("lang", "en") == "en":
            body = (f"{s['supportAnalyticsYes']} If you are 16 or over, the app sends anonymous usage numbers so we can "
                    f"see which questions are too hard; if you are under 16, or the app does not know your age, it sends "
                    f"none. Your IP address is {IP_LINE}; no advertising ID, nothing that identifies you.")
        elif "supportAnalyticsOnAgeGatedText" in s:
            body = s["supportAnalyticsYes"] + " " + s["supportAnalyticsOnAgeGatedText"]
        else:
            raise SystemExit(
                f"support-analytics: missing supportAnalyticsOnAgeGatedText for {f['lang']} while age_screen is on"
            )
    else:
        body = s["supportAnalyticsYes"] + " " + s["supportAnalyticsOnText"]
    if f["analytics_switch"]:
        switch = _switch_sentence(f, s, "supportAnalyticsSwitchText")
        return f"<h3>{_w(s['supportAnalyticsSwitchTitle'])}</h3>\n  <p>\n    {_w(body)}\n    {switch}\n  </p>"
    return f"<h3>{_w(s['supportAnalyticsTitle'])}</h3>\n  <p>\n    {_w(body)}\n  </p>"


def press_facts(f):
    x = f["facts"]
    price = ("Free to play. Occasional ads between puzzles in Endless play only; "
             "the Daily never shows an ad. Ads are not personalised.")
    if f["unlock"]:
        price += " A purchase removes the ads and changes nothing else."
    rows = [
        ("Questions", f'{x["axes"]}'),
        ("Countries", f'{x["countries"]}: the 193 UN members and 2 observer states'),
        ("Data", f'One named primary source per value; the full list is on the data sources page. '
                 f'Data version {x["dataset_version"]}'),
        ("Languages", languages_text(x["languages"])),
        ("Price", price),
    ]
    return "\n      ".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)


def press_description(f):
    x = f["facts"]
    ads = ("Endless play is supported by occasional ads between games, never during a puzzle "
           "and never in the Daily. Ads are not personalised.")
    if f["unlock"]:
        ads += " You can remove them with a purchase."
    return f"""<p>
    Sorting Geography is a geography game for phones and tablets. Each round shows five
    countries and one question, such as coastline length, population or highest point.
    Drag them into order, confirm, and see how close you were.
  </p>
  <p>
    Confirm your order and the answer fills in on the same screen: the real values, where
    each country belongs, and your score. The score is honest and countable, and you choose
    how it is counted: Simple (countries in the right place) or Pairs (how many pairs you
    put the right way round). The first game walks you through both.
  </p>
  <p>
    There are {x["axes"]} questions across {x["countries"]} countries. Every value comes
    from one named primary source, such as the World Bank, the United Nations, FAO, Natural
    Earth or the CIA World Factbook archive. Where a source has no figure for
    a country, the country is left out of that question rather than given a guess.
  </p>
  <p>
    Once you have played a while, the Daily opens: one new puzzle a day, the same five
    countries and the same question for every player, shared without giving the answer away.
    The Daily never shows an ad. Players start
    with countries most people know and unlock the rest as they play, across five levels from
    Beginner to Expert: the game moves a new player from Beginner to Easy once, and after
    that they choose when to move up.
  </p>
  <p>
    No account and no sign-in. It plays offline: the countries, flags and numbers are all in
    the app. Abbreviations such as GDP are spelled out the first time a player meets them.
    Light and dark themes. {ads}
  </p>"""


def press_honesty(f):
    m = f["facts"]["pt_highest_point_m"]
    return f"""<p>
    Every value in the game comes from one named primary source. The data sources page lists each one.
    Countries are counted whole: Portugal's highest point, {m:,} m, is
    Mount Pico in the Azores, not on the mainland, so that is the number the game uses.
    Where a source has no figure for a country, the country is left out of that question
    rather than given a guess. A figure whose licence does not allow it to be used does
    not ship, even when that costs a good question.
  </p>"""


def terms_purchases(f):
    if not f["unlock"]:
        return ""
    return """<h2>Buying the unlock</h2>
  <p>
    A purchase removes the ads and changes nothing else. It is sold and paid for through
    Google Play or the App Store, under their terms, and refunds are handled by the store
    you bought it from. If a purchase is refunded or a subscription ends, the ads come
    back; your progress is never touched.
  </p>"""


def _link_or_todo(url: str | None, what: str) -> str:
    if url is None:
        return f'<span class="todo">{what}: link to come</span>'
    u = html.escape(url, quote=True)
    return f'<a href="{u}">{u}</a>'


def testers_why(f):
    # No tester count or "before it can go public" rule: whether Google's
    # 12-tester rule applies depends on the account type (team-lead 2026-11-20).
    return """<p>
    Before Sorting Geography goes public, we are testing it with real players. This test runs on
    Google Play, so it is for Android only.
  </p>"""


def testers_join(f):
    t = f["testers"]
    return f"""<ol>
    <li>Join the testers' group, signed in with your Google account:
      {_link_or_todo(t["group_url"], "testers' group")}.</li>
    <li>On your phone or tablet, open the test link and tap "Become a tester":
      {_link_or_todo(t["optin_url"], "Google Play test")}.</li>
    <li>From that page, install Sorting Geography from Google Play. Updates arrive through
      Google Play like any other app's.</li>
  </ol>"""


def testers_do(f):
    t = f["testers"]
    return f"""<ul>
    <li>Keep the game installed and stay in the test for at least {t["days"]} days in a row.</li>
    <li>Play a few games every day.</li>
    <li>After you have played for a while, a Daily appears at the bottom of the screen. From
      then on, play it once a day too.</li>
    <li>Tell us anything that seems wrong, however small.</li>
  </ul>"""


def home_example(f):
    x = f["facts"]
    order = x["coastline_example_order"]
    leader = x["coastline_example_leader"]
    lang = f.get("lang", "en")
    isos = tuple(sorted(set(order) | {leader}))
    names = site_i18n.cldr(lang, 0, isos)["countries"]
    items = "\n".join(f"            <li>{html.escape(names[iso])}</li>" for iso in order)
    note = site_i18n.fill(_w(_s(f)["exampleText"]), leader=html.escape(names[leader]))
    return (f'<ol class="a-board-list">\n{items}\n          </ol>\n'
            f'          <p class="a-board-note">{note}</p>')


def answers_facts(f):
    x = f["facts"]
    s = _s(f)
    en = site_i18n.strings("en", f.get("root", ROOT))
    tpl = s.get("answersHowItPlaysFacts") or en["answersHowItPlaysFacts"]
    rp = f.get("rp", "")
    tpl = tpl.replace('href="credits.html"', f'href="{rp}credits.html"')
    text = site_i18n.fill(
        _w(tpl),
        axes=str(x["axes"]),
        countries=str(x["countries"]),
        datasetVersion=str(x["dataset_version"]),
        languages=str(len(x["languages"])),
    )
    return f"<p>\n    {text}\n  </p>"


FRAGMENTS = {
    "home-example": home_example,
    "answers-facts": answers_facts,
    "privacy-ads-age": privacy_ads_age,
    "privacy-reminders": privacy_reminders,
    "testers-why": testers_why,
    "testers-join": testers_join,
    "testers-do": testers_do,
    "press-facts": press_facts,
    "press-description": press_description,
    "press-honesty": press_honesty,
    "terms-purchases": terms_purchases,
    "privacy-summary": privacy_summary,
    "privacy-connection": privacy_connection,
    "privacy-analytics": privacy_analytics,
    "privacy-children": privacy_children,
    "privacy-unlock": privacy_unlock,
    "privacy-updated": privacy_updated,
    "privacy-account-summary": privacy_account_summary,
    "privacy-account": privacy_account,
    "privacy-bug-report": privacy_bug_report,
    "support-collect": support_collect,
    "support-delete": support_delete,
    "support-free": support_free,
    "support-unlock": support_unlock,
    "support-analytics": support_analytics,
}

# Words that may appear in a served page ONLY inside a generated region, and
# only while their feature is on. Outside a region they are a hand-typed claim.
CLAIMS = {
    # Ra'uf 2026-11-19: no streaks at launch ("only if customers request it").
    # The site makes no streak claim either way, so the word is banned on
    # every served page, generated or not: no region may produce it.
    "no-streaks": [r"\bstreaks?\b"],
    "analytics": [r"\bPostHog\b", r"\busage numbers\b", r"\bdiscard(?:ed|s)?\b[^.]{0,40}\bIP\b"],
    "analytics_switch": [re.escape(SWITCH_LABEL)],
    "unlock": [r"\bRestore purchases\b", r"\bsubscription\b", r"\bthe unlock\b",
               r"\bremoves? (?:the )?ads\b"],
    # Counts come from src/facts.json, checked against the game by --game.
    # credits.html is exempt: scripts/build_credits.py generates it from the
    # dataset itself.
    # Story 6.17: the age question is named only by its generated passages.
    "age_screen": [r"\bdate of birth\b", r"\bunder 16\b", r"\bdoes not ask\s+your age\b"],
    # Story 12.7: play reminders are named only by their generated passage.
    "reminders": [r"\bplay\s+reminders?\b"],
    # 1.0.4: problem reports are named only by their generated passages.
    "bug_report": [r"\bproblem reports?\b"],
    # Google's closed-test numbers come from src/testers.json.
    "testers": [r"\b\d+\s+days in a row\b", r"\b\d+\s+testers\b"],
    "facts": [r"\b\d{2,3}\s+(?:questions|axes)\b", r"\b\d{3}\s+countries\b",
              r"\bdata(?:set)? version\s+v?\d+"],
}
CLAIMS_EXEMPT = {"credits.html"}

REGION = re.compile(r"(<!-- feature:([a-z0-9-]+) -->)(.*?)(<!-- /feature:\2 -->)", re.S)


def served_pages(root: pathlib.Path) -> list[pathlib.Path]:
    ignored = {"docs", "src", "scripts", "node_modules", ".git", ".github", ".wrangler"}
    return sorted(p for p in root.rglob("*.html") if not (set(p.relative_to(root).parts) & ignored))


def render(text: str, flags: dict, where: str) -> str:
    if "facts" not in flags:
        raise SystemExit("render needs the context (flags + facts); use context()")
    def sub(m):
        name = m.group(2)
        if name not in FRAGMENTS:
            raise SystemExit(f"{where}: unknown feature region '{name}'")
        return m.group(1) + FRAGMENTS[name](page_flags) + m.group(4)
    lang = site_i18n.page_lang(text)       # 18.4: each page's regions in its own language
    rp = "../" * (len(pathlib.PurePosixPath(where.replace("\\", "/")).parts) - 1)
    page_flags = {**flags, "lang": lang, "rp": rp, "s": site_i18n.strings(lang, flags.get("root", ROOT))}
    return REGION.sub(sub, text)


def check(root: pathlib.Path = ROOT, flags: dict | None = None) -> list[str]:
    flags = context(root, flags)
    bad = []
    served = testers_served(flags["testers"])
    if (TESTERS_IGNORE in ignored(root)) == served:
        bad.append(f"{ASSETSIGNORE}: the tester page is {'listed' if served else 'not listed'} but "
                   f"src/testers.json says it is {'' if served else 'not '}ready; run scripts/build_features.py")
    if not served:
        for p in served_pages(root):
            if is_served(p, root) and re.search(r'href="[^"]*testers/?(?:index\.html)?"', p.read_text(encoding="utf-8")):
                bad.append(f"{p.relative_to(root)}: links to /testers/, which is not served yet")
    seen = set()
    for p in served_pages(root):
        rel = p.relative_to(root)
        text = p.read_text(encoding="utf-8")
        if render(text, flags, str(rel)) != text:
            bad.append(f"{rel}: a feature region is stale or hand-edited; run scripts/build_features.py")
        seen.update(m.group(2) for m in REGION.finditer(text))
        for m in re.finditer(r"\bstreaks?\b", re.sub(r"<!--.*?-->", " ", text, flags=re.S), re.I):
            if REGION.search(text) and any(r.start() <= m.start() < r.end() for r in REGION.finditer(text)):
                bad.append(f"{rel}: '{m.group(0)}' inside a generated region (no streak claims, Ra'uf 2026-11-19)")
        rest = REGION.sub(" ", text)
        rest = re.sub(r"<!--.*?-->", " ", rest, flags=re.S)
        for feature, pats in CLAIMS.items():
            if str(rel) in CLAIMS_EXEMPT:
                break
            # Country sheets (Story 18.6) are generated from dataset.json by
            # scripts/build_sheets.py and checked there; no-streaks still applies.
            is_country_sheet = (
                rel.parts[0] == "countries"
                or (len(rel.parts) >= 2 and rel.parts[1] == "countries")
            )
            if is_country_sheet and feature != "no-streaks":
                continue
            for pat in pats:
                for m in re.finditer(pat, rest, re.I):
                    bad.append(f"{rel}: '{m.group(0)}' outside a feature region "
                               f"(a {feature} claim must come from scripts/build_features.py)")
    fj = root / FACTS_JS
    if not fj.exists() or fj.read_text(encoding="utf-8") != facts_module(root):
        bad.append(f"{FACTS_JS} is stale or hand-edited; run scripts/build_features.py")
    missing = set(FRAGMENTS) - seen
    if missing:
        bad.append(f"feature regions missing from the pages: {', '.join(sorted(missing))}")
    return bad


# ---------------------------------------------------------------------------
# --game: what main actually has
# ---------------------------------------------------------------------------

def game_show(game: pathlib.Path, ref: str, path: str) -> str | None:
    r = subprocess.run(["git", "-C", str(game), "show", f"{ref}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def game_features(game: pathlib.Path, ref: str = "origin/main") -> dict[str, bool]:
    seam = game_show(game, ref, "app/lib/shell/paid_unlock_seam.dart")
    if seam is None:
        raise SystemExit(f"{game}: cannot read app/lib/shell/paid_unlock_seam.dart at {ref}")
    m = re.search(r"\bkPaidUnlockEnabled\s*=\s*(true|false)\s*;", seam)
    if not m:
        raise SystemExit("paid_unlock_seam.dart: no `kPaidUnlockEnabled = true|false;` line")
    pubspecs = [game_show(game, ref, p) or "" for p in
                ("app/pubspec.yaml", "packages/sort_platform/pubspec.yaml", "packages/sort_core/pubspec.yaml")]
    if not pubspecs[0]:
        raise SystemExit(f"{game}: cannot read app/pubspec.yaml at {ref}")
    posthog = any(re.search(r"^\s+posthog_flutter\s*:", s, re.M) for s in pubspecs)
    r = subprocess.run(["git", "-C", str(game), "grep", "-l", "-F", SWITCH_LABEL, ref, "--",
                        "app/lib", "packages"], capture_output=True, text=True)
    if r.returncode not in (0, 1):
        raise SystemExit(f"git grep failed: {r.stderr.strip()}")
    # Story 6.17: the age screen is on main when the screen exists AND main.dart routes to it. One without the
    # other is a half-merged state the page cannot describe truthfully, so it fails rather than guesses.
    # review-share A3: the stable marker is the key the answer is STORED under ('age.record', 6.17's
    # kAgeRecordKey): renaming it would orphan every install's answer, so it outlives any file or route rename.
    # All three signals agree -> on or off; any mix (a half merge, or a rename of the screen and its route)
    # refuses to guess, so a rename can never read as "off".
    has_screen = game_show(game, ref, "app/lib/shell/age_screen.dart") is not None
    main_dart = game_show(game, ref, "app/lib/main.dart")
    if main_dart is None:
        raise SystemExit(f"{game}: cannot read app/lib/main.dart at {ref}")
    routed = bool(re.search(r"^\s*case\s+AgeScreen\.routeName(?:\s+when\s+[^;:\s][^;:]*)?\s*:", main_dart, re.M))
    k = subprocess.run(["git", "-C", str(game), "grep", "-l", "-E", AGE_RECORD_KEY, ref, "--", "app/lib", "packages"],
                       capture_output=True, text=True)
    if k.returncode not in (0, 1):
        raise SystemExit(f"git grep failed: {k.stderr.strip()}")
    stored = bool(k.stdout.strip())
    signals = {"the stored age record ('age.record')": stored, "shell/age_screen.dart": has_screen,
               "main.dart routing to AgeScreen": routed}
    if len(set(signals.values())) != 1:
        raise SystemExit(f"{ref}: 6.17's signals disagree ({', '.join(f'{n}: {v}' for n, v in signals.items())}): "
                         "cannot tell whether the age screen is on")
    # Story 12.7: play reminders are on main when shell/reminder_service.dart exists AND main.dart references it.
    # One without the other is a half-merged state, so refuse to guess (same as age_screen).
    has_reminder_service = game_show(game, ref, "app/lib/shell/reminder_service.dart") is not None
    main_refs_reminder = bool(re.search(r"\bReminderService\b|shell/reminder_service\.dart", main_dart))
    reminder_signals = {"shell/reminder_service.dart": has_reminder_service,
                        "main.dart referencing ReminderService": main_refs_reminder}
    if len(set(reminder_signals.values())) != 1:
        raise SystemExit(f"{ref}: 12.7's signals disagree ({', '.join(f'{n}: {v}' for n, v in reminder_signals.items())}): "
                         "cannot tell whether play reminders are on")
    # 1.0.4 "Report a problem": on main when shell/bug_report_seam.dart exists AND main.dart wires a
    # BugReportService. One without the other is a half merge: refuse to guess (same as reminders).
    has_bug_seam = game_show(game, ref, "app/lib/shell/bug_report_seam.dart") is not None
    main_refs_bug = bool(re.search(r"\bBugReportService\s*\(", main_dart))
    bug_signals = {"shell/bug_report_seam.dart": has_bug_seam, "main.dart creating a BugReportService": main_refs_bug}
    if len(set(bug_signals.values())) != 1:
        raise SystemExit(f"{ref}: 1.0.4's problem-report signals disagree "
                         f"({', '.join(f'{n}: {v}' for n, v in bug_signals.items())}): "
                         "cannot tell whether problem reports are on")
    return {"analytics": posthog, "analytics_switch": bool(r.stdout.strip()), "unlock": m.group(1) == "true",
            "age_screen": stored, "reminders": has_reminder_service, "bug_report": has_bug_seam}


def _example_axis(axes: dict, axis: str) -> dict[str, float] | None:
    """Numeric values for every country in EXAMPLE_COUNTRIES on `axis`, or None if any is missing."""
    vals = axes.get(axis)
    if not isinstance(vals, dict):
        return None
    out = {}
    for iso in EXAMPLE_COUNTRIES:
        v = vals.get(iso)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        out[iso] = float(v)
    return out


def game_facts(game: pathlib.Path, ref: str = "origin/main") -> dict:
    raw = game_show(game, ref, "app/assets/data/dataset_runtime.json")
    if raw is None:
        raise SystemExit(f"{game}: cannot read app/assets/data/dataset_runtime.json at {ref}")
    d = json.loads(raw)
    m = re.match(r"dataset-(v\d+)", d.get("version", ""))
    if not m:
        raise SystemExit(f"dataset_runtime.json: unreadable version {d.get('version')!r}")
    gen = game_show(game, ref, "packages/sort_platform/lib/src/l10n/shipped_locales.gen.dart")
    if gen is None:
        raise SystemExit(f"{game}: cannot read shipped_locales.gen.dart at {ref}")
    body = re.search(r"kShippedLocaleTags\s*=\s*<String>\[(.*?)\]", gen, re.S)
    if not body:
        raise SystemExit("shipped_locales.gen.dart: no kShippedLocaleTags list")
    langs = re.findall(r"'([^']+)'", body.group(1))
    pt = d["axes"].get("highest_point_m", {}).get("PT")
    km = _example_axis(d["axes"], "coastline_km")
    order = (sorted(EXAMPLE_COUNTRIES, key=lambda c: km[c], reverse=True)
             if km is not None and len(set(km.values())) == len(EXAMPLE_COUNTRIES) else None)
    per_area = _example_axis(d["axes"], "coastline_per_land_area")
    leader = None
    if per_area is not None:
        top = max(per_area.values())
        tops = [c for c in EXAMPLE_COUNTRIES if per_area[c] == top]
        if len(tops) == 1:
            leader = tops[0]
    return {"dataset_version": m.group(1), "axes": len(d["axes"]),
            "countries": len(d["facets"]["continent"]), "languages": langs,
            "pt_highest_point_m": int(pt) if isinstance(pt, (int, float)) and pt == int(pt) else pt,
            "coastline_example_order": order,
            "coastline_example_leader": leader}


def compare_package(game: pathlib.Path, ref: str = "origin/main") -> list[str]:
    """The tester page's Play link names PACKAGE; it must be the game's applicationId."""
    gradle = game_show(game, ref, "app/android/app/build.gradle.kts")
    if gradle is None:
        return [f"{game}: cannot read app/android/app/build.gradle.kts at {ref}"]
    m = re.search(r'\bapplicationId\s*=\s*"([^"]+)"', gradle)
    if not m:
        return ["build.gradle.kts: no applicationId line"]
    if m.group(1) != PACKAGE:
        return [f"the tester page's Play package is {PACKAGE}, but the game's main has {m.group(1)}"]
    return []


def compare_facts(facts: dict, real: dict) -> list[str]:
    return [f"src/facts.json {k} = {facts[k]!r}, but the game's main has {real[k]!r}"
            for k in FACT_KEYS if facts[k] != real[k]]


def compare_switch_labels(game: pathlib.Path, ref: str = "origin/main", root: pathlib.Path = ROOT) -> list[str]:
    """Every published language's Settings switch label matches the game's app_<tag>.arb (Story 18.4)."""
    bad = []
    labels = site_i18n.switch_labels(root)
    for lg in site_i18n.published(root):
        found = site_i18n.game_app_arb(game, ref, lg)
        if found is None:
            name = site_i18n.app_arb_name(lg)
            bad.append(f"{game}: cannot read {site_i18n.GAME_APP_L10N}/{name} "
                       f"(or {site_i18n.GAME_APP_STAGING}/{name}) at {ref} "
                       f"(needed for {lg} Settings switch label)")
            continue
        path, raw = found
        try:
            val = json.loads(raw).get(site_i18n.SWITCH_ARB_KEY)
        except json.JSONDecodeError as e:
            bad.append(f"{path} at {ref}: invalid JSON ({e})")
            continue
        if not isinstance(val, str) or not val.strip():
            bad.append(f"{path} at {ref}: missing {site_i18n.SWITCH_ARB_KEY!r}")
            continue
        if labels.get(lg) != val:
            bad.append(f"{site_i18n.LANGS_FILE}: switch_labels[{lg!r}] = {labels.get(lg)!r}, "
                       f"but the game's {path} has {val!r}; run scripts/build_i18n.py --pull")
    return bad


# A placeholder is refused in every form review-share found getting through
# (18.9b B2, B3): the class token `todo` in any quotes or next to any other
# class, and the placeholder words themselves in case the tags are stripped.
# HTML comments are skipped: the worker strips every comment before a page is
# sent (src/pages.js stripComments, 18.9b B5), so a comment never reaches a
# visitor (review-share + team-lead 2026-11-19).
TODO_CLASS = re.compile(
    r"""<[A-Za-z][^>]*?\bclass\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.S | re.I)
TODO_TOKEN = re.compile(r"(?<![\w-])todo(?![\w-])", re.I)
TODO_WORDS = re.compile(r"to be confirmed|\[todo", re.I)


def todos(root: pathlib.Path = ROOT) -> list[str]:
    bad = []
    for p in served_pages(root):
        if not is_served(p, root):
            continue    # never uploaded, never seen (20.3c)
        text = re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m.group(0)),
                      p.read_text(encoding="utf-8"), flags=re.S)
        rel = p.relative_to(root)
        for m in TODO_CLASS.finditer(text):
            attr = m.group(0)[m.group(0).lower().rindex("class"):]  # case-insensitive, like HTML
            if TODO_TOKEN.search(attr.split("=", 1)[1]):
                line = text.count("\n", 0, m.start()) + 1
                bad.append(f"{rel}:{line}: placeholder still open: {text[m.start():m.start() + 80]!r}")
        for m in TODO_WORDS.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            bad.append(f"{rel}:{line}: placeholder words still served: {m.group(0)!r}")
    return bad


def compare(flags: dict, real: dict) -> list[str]:
    bad = []
    what = {"analytics": "the PostHog sink (posthog_flutter dependency)",
            "analytics_switch": f"the Settings switch \"{SWITCH_LABEL}\"",
            "unlock": "the paid unlock (kPaidUnlockEnabled)",
            "age_screen": "the age screen (Story 6.17: shell/age_screen.dart routed from main.dart)",
            "reminders": "play reminders (Story 12.7: shell/reminder_service.dart wired in main.dart)",
            "bug_report": "problem reports (1.0.4: shell/bug_report_seam.dart, BugReportService in main.dart)"}
    for k in FEATURES:
        if flags[k] and not real[k]:
            bad.append(f"the pages claim {what[k]}, which the game's main does not have")
        elif real[k] and not flags[k]:
            bad.append(f"the game's main has {what[k]}, which the pages do not describe")
    return bad


# The worker cannot read src/facts.json at run time, so the welcome email
# (src/email.js) imports this generated copy; --check fails when it is stale.
FACTS_JS = "src/facts.gen.js"


def facts_module(root: pathlib.Path = ROOT) -> str:
    facts = load_facts(root)
    return ("// GENERATED by scripts/build_features.py from src/facts.json. Do not edit.\n"
            f"export const FACTS = {json.dumps(facts, sort_keys=True)};\n")


def build(root: pathlib.Path = ROOT) -> None:
    mod = facts_module(root)
    if not (root / FACTS_JS).exists() or (root / FACTS_JS).read_text(encoding="utf-8") != mod:
        (root / FACTS_JS).write_text(mod, encoding="utf-8")
        print(f"wrote {FACTS_JS}")
    flags = context(root)
    want = assetsignore_text(root, testers_served(flags["testers"]))
    f = root / ASSETSIGNORE
    if not f.exists() or f.read_text(encoding="utf-8") != want:
        f.write_text(want, encoding="utf-8")
        print(f"wrote {ASSETSIGNORE} (tester page {'served' if testers_served(flags['testers']) else 'NOT served'})")
    for p in served_pages(root):
        text = p.read_text(encoding="utf-8")
        new = render(text, flags, str(p.relative_to(root)))
        if new != text:
            p.write_text(new, encoding="utf-8")
            print(f"wrote {p.relative_to(root)}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--game" in args:
        i = args.index("--game")
        if i + 1 >= len(args):
            raise SystemExit("--game needs the game repo's path")
        game = pathlib.Path(args[i + 1])
        ref = args[args.index("--ref") + 1] if "--ref" in args else "origin/main"
        real = game_features(game, ref)
        problems = (compare(load_flags(), real) + compare_facts(load_facts(), game_facts(game, ref))
                    + compare_package(game, ref) + compare_switch_labels(game, ref) + check() + todos())
        if problems:
            print(f"feature check FAILED against {ref}:")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        print(f"ok   pages match the game at {ref}: {real}")
    elif "--check" in args:
        problems = check()
        if problems:
            print("feature check FAILED (Story 18.9 F3: the pages describe main as it is):")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        print(f"ok   feature regions current: {load_flags()}")
    else:
        build()
