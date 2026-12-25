#!/usr/bin/env python3
"""Checks and mutation tests for AI-crawler and agent readiness.

Proves every new check goes GREEN on the real site and RED when broken on
purpose:
  - robots.txt: Content-Signal in every User-agent group + explicit allow
    stanzas for AI/search/AdMob crawlers
  - sitemap.xml: generated from served indexable pages (no <lastmod>),
    excluding held languages and noindex pages
  - llms.txt: generated from src/facts.json, src/launch.js and src/features.json
    with no launch-dependent phrases
  - IndexNow: single 32-hex key file at root matching its contents, valid
    offline dry-run payload (never sends network requests in tests or CI)
  - 404.html: styled page with noindex and core navigation links

    python3 scripts/test_agent_ready.py
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.robotparser

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import build_i18n  # noqa: E402
import build_llms  # noqa: E402
import build_sitemap  # noqa: E402
import indexnow_submit  # noqa: E402

CONTENT_SIGNAL_LINE = "Content-Signal: search=yes, ai-input=yes, ai-train=yes"
REQUIRED_BOTS = (
    "OAI-SearchBot",
    "ChatGPT-User",
    "GPTBot",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "PerplexityBot",
    "Perplexity-User",
    "Google-Extended",
    "Applebot",
    "Applebot-Extended",
    "Bingbot",
    "Google-adstxt",
    "Mediapartners-Google",
)

failures: list[str] = []
passed = 0


def copy_site() -> pathlib.Path:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sg-agent-ready-"))
    for item in ROOT.iterdir():
        if item.name in {".git", ".wrangler", ".scratch", "node_modules", ".site-ci.sh", ".neon-test.sh"}:
            continue
        if item.name in {"images", "fonts", "countries"} and item.is_dir():
            (tmp / item.name).symlink_to(item)
            continue
        if item.is_dir():
            shutil.copytree(item, tmp / item.name)
        else:
            shutil.copy2(item, tmp / item.name)
    return tmp


def parse_robot_groups(text: str) -> list[tuple[list[str], list[str]]]:
    """Parse robots.txt into (user_agents, directive_lines) groups."""
    groups: list[tuple[list[str], list[str]]] = []
    agents: list[str] = []
    directives: list[str] = []

    def flush() -> None:
        nonlocal agents, directives
        if agents:
            groups.append((agents, directives))
        agents = []
        directives = []

    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            flush()
            continue
        low = line.lower()
        if low.startswith("user-agent:"):
            if directives:
                flush()
            agents.append(line.split(":", 1)[1].strip())
        elif low.startswith("sitemap:"):
            flush()
        elif agents:
            directives.append(line)
    flush()
    return groups


def check_robots(root: pathlib.Path = ROOT) -> list[str]:
    bad: list[str] = []
    robots_path = root / "robots.txt"
    if not robots_path.is_file():
        return ["robots.txt is missing"]
    text = robots_path.read_text(encoding="utf-8")
    lines = [ln.strip() for ln in text.splitlines()]
    if "Sitemap: https://sortinggeography.com/sitemap.xml" not in lines:
        bad.append("robots.txt: missing Sitemap line")

    groups = parse_robot_groups(text)
    if not groups:
        bad.append("robots.txt: no User-agent groups found")
    seen_agents: set[str] = set()
    for agents, directives in groups:
        seen_agents.update(agents)
        if CONTENT_SIGNAL_LINE not in directives:
            bad.append(f"robots.txt: User-agent group {agents!r} missing {CONTENT_SIGNAL_LINE!r}")
    if "*" not in seen_agents:
        bad.append("robots.txt: missing User-agent: * group")

    rp = urllib.robotparser.RobotFileParser()
    rp.parse(text.splitlines())
    for bot in REQUIRED_BOTS:
        if bot not in seen_agents:
            bad.append(f"robots.txt: missing explicit User-agent stanza for {bot}")
        for path in ("/", "/app-ads.txt", "/llms.txt"):
            if not rp.can_fetch(bot, f"https://sortinggeography.com{path}"):
                bad.append(f"robots.txt: blocks {bot} from {path}")
    return bad


def check_indexnow(root: pathlib.Path = ROOT) -> list[str]:
    bad: list[str] = []
    try:
        key, key_file = indexnow_submit.find_key(root)
        payload = indexnow_submit.build_payload(root)
    except indexnow_submit.IndexNowError as e:
        return [f"indexnow: {e}"]
    if payload["host"] != "sortinggeography.com":
        bad.append(f"indexnow: unexpected host {payload['host']!r}")
    if payload["key"] != key:
        bad.append("indexnow: payload key mismatch")
    if payload["keyLocation"] != f"https://sortinggeography.com/{key_file.name}":
        bad.append(f"indexnow: unexpected keyLocation {payload['keyLocation']!r}")
    if not payload["urlList"]:
        bad.append("indexnow: empty urlList")
    return bad


def check_404(root: pathlib.Path = ROOT) -> list[str]:
    bad: list[str] = []
    p = root / "404.html"
    if not p.is_file():
        return ["404.html is missing"]
    text = p.read_text(encoding="utf-8")
    if not build_sitemap.is_noindex(text):
        bad.append("404.html: missing robots noindex meta tag")
    if 'href="style.css"' not in text:
        bad.append("404.html: does not load style.css")
    for required in ('href="./"', 'href="support/"', 'href="press/"', 'href="credits.html"', "<header", "<main", "<h1>", "<footer"):
        if required not in text:
            bad.append(f"404.html: missing {required}")
    return bad


def run_case(group: str, name: str, expect_red: bool, fn, mutate=None) -> None:
    global passed
    root = copy_site()
    try:
        if mutate:
            mutate(root)
        problems = fn(root)
        red = bool(problems)
    finally:
        shutil.rmtree(root)
    ok = red == expect_red
    status = "ok  " if ok else "FAIL"
    color = "red  " if red else "green"
    print(f"{status} {group:<9} {color} {name}")
    if ok:
        passed += 1
    else:
        failures.append(f"{group}: {name} (problems={problems!r})")


def edit(root: pathlib.Path, rel: str, old: str, new: str) -> None:
    p = root / rel
    text = p.read_text(encoding="utf-8")
    if old not in text:
        raise SystemExit(f"test setup: {old!r} not found in {rel}")
    p.write_text(text.replace(old, new, 1), encoding="utf-8")


def home_sitemap_line(root: pathlib.Path) -> str:
    text = (root / "sitemap.xml").read_text(encoding="utf-8")
    for line in text.splitlines():
        if "<loc>https://sortinggeography.com/</loc>" in line:
            return line
    raise SystemExit("test setup: home <url> line not found in sitemap.xml")


# ---- 1. Real site checks (direct against ROOT) ------------------------------
for label, fn in (
    ("robots", check_robots),
    ("sitemap", build_sitemap.check),
    ("llms", build_llms.check),
    ("indexnow", check_indexnow),
    ("404", check_404),
):
    probs = fn(ROOT)
    if probs:
        print(f"FAIL {label:<9} red   real site: {probs}")
        failures.append(f"{label}: real site: {probs}")
    else:
        print(f"ok   {label:<9} green real site")
        passed += 1

# Verify indexnow_submit.py --dry-run runs cleanly offline and prints valid JSON payload
dry = subprocess.run(
    [sys.executable, str(HERE / "indexnow_submit.py"), "--dry-run"],
    capture_output=True,
    text=True,
)
dry_json_text = dry.stdout.split("DRY RUN", 1)[0].strip()
dry_ok = False
if dry.returncode == 0:
    try:
        dry_payload = json.loads(dry_json_text)
        dry_ok = (
            dry_payload.get("host") == "sortinggeography.com"
            and bool(re.fullmatch(r"[0-9a-f]{32}", dry_payload.get("key", "")))
            and dry_payload.get("keyLocation") == f"https://sortinggeography.com/{dry_payload['key']}.txt"
            and "https://sortinggeography.com/" in dry_payload.get("urlList", [])
            and "DRY RUN" in dry.stdout
        )
    except json.JSONDecodeError:
        dry_ok = False
if dry_ok:
    print("ok   indexnow  green --dry-run prints valid JSON payload without sending")
    passed += 1
else:
    print(f"FAIL indexnow  red   --dry-run failed (rc={dry.returncode}, out={dry.stdout!r}, err={dry.stderr!r})")
    failures.append("indexnow: --dry-run")

# ---- 2. Mutation cases (every guard must go RED when broken on purpose) -----
# robots.txt mutations
run_case("robots", "untouched copy", False, check_robots)
run_case("robots", "robots without any Content-Signal", True, check_robots,
         lambda r: (r / "robots.txt").write_text(
             (r / "robots.txt").read_text(encoding="utf-8").replace(CONTENT_SIGNAL_LINE + "\n", ""),
             encoding="utf-8"))
run_case("robots", "one group (GPTBot) without Content-Signal", True, check_robots,
         lambda r: edit(r, "robots.txt",
                        f"User-agent: GPTBot\nAllow: /\n{CONTENT_SIGNAL_LINE}\n",
                        "User-agent: GPTBot\nAllow: /\n"))
run_case("robots", "AdMob group (Google-adstxt) without Content-Signal", True, check_robots,
         lambda r: edit(r, "robots.txt",
                        f"User-agent: Google-adstxt\nAllow: /\n{CONTENT_SIGNAL_LINE}\n",
                        "User-agent: Google-adstxt\nAllow: /\n"))
run_case("robots", "robots blocks OAI-SearchBot", True, check_robots,
         lambda r: edit(r, "robots.txt", "User-agent: OAI-SearchBot\nAllow: /",
                        "User-agent: OAI-SearchBot\nDisallow: /"))
run_case("robots", "robots drops PerplexityBot stanza", True, check_robots,
         lambda r: edit(r, "robots.txt",
                        f"User-agent: PerplexityBot\nAllow: /\n{CONTENT_SIGNAL_LINE}\n", ""))

# sitemap.xml mutations (lines derived from current sitemap.xml; no hard-coded dates)
run_case("sitemap", "untouched copy", False, build_sitemap.check)
run_case("sitemap", "sitemap containing a held-language URL (/de/)", True, build_sitemap.check,
         lambda r: edit(r, "sitemap.xml", "</urlset>",
                        "  <url><loc>https://sortinggeography.com/de/</loc></url>\n</urlset>"))
run_case("sitemap", "sitemap containing held-language URL with <lastmod> (caught by build_i18n)", True, build_i18n.gates,
         lambda r: edit(r, "sitemap.xml", "</urlset>",
                        "  <url><loc>https://sortinggeography.com/de/</loc><lastmod>2026-12-01</lastmod></url>\n</urlset>"))
run_case("sitemap", "sitemap containing noindex 404.html", True, build_sitemap.check,
         lambda r: edit(r, "sitemap.xml", "</urlset>",
                        "  <url><loc>https://sortinggeography.com/404.html</loc></url>\n</urlset>"))
run_case("sitemap", "sitemap drops the home URL", True, build_sitemap.check,
         lambda r: edit(r, "sitemap.xml", home_sitemap_line(r) + "\n", ""))
run_case("sitemap", "sitemap carries unwanted <lastmod>", True, build_sitemap.check,
         lambda r: edit(r, "sitemap.xml", home_sitemap_line(r),
                        home_sitemap_line(r).replace("</url>", "<lastmod>2026-01-01</lastmod></url>")))

# llms.txt mutations
def _release_ms() -> int:
    """The constant as committed, so this test survives a moved release."""
    return int(re.search(r"export const RELEASE_UTC_MS = (\d+);", (ROOT / "src/launch.js").read_text(encoding="utf-8")).group(1))


run_case("llms", "untouched copy", False, build_llms.check)
_AXES = json.loads((ROOT / "src/facts.json").read_text(encoding="utf-8"))["axes"]
run_case("llms", "llms.txt with a stale count", True, build_llms.check,
         lambda r: edit(r, "llms.txt", f"{_AXES} questions", "999 questions"))
run_case("llms", "llms.txt with launch-dependent phrase (launch notification signup)", True, build_llms.check,
         lambda r: edit(r, "llms.txt", "and FAQ.", "FAQ, and launch notification signup."))
run_case("llms", "src/facts.json count changed without rebuilding llms.txt", True, build_llms.check,
         lambda r: edit(r, "src/facts.json", f'"axes": {_AXES}', f'"axes": {_AXES + 1}'))
run_case("llms", "src/launch.js date moved without rebuilding llms.txt", True, build_llms.check,
         lambda r: edit(r, "src/launch.js", f"RELEASE_UTC_MS = {_release_ms()};",
                        f"RELEASE_UTC_MS = {_release_ms() + 86_400_000};")
         # While the date is not known llms.txt carries no date, so the
         # mutation that must turn it red is the date becoming known.
         if "RELEASE_DATE_KNOWN = true;" in (ROOT / "src/launch.js").read_text(encoding="utf-8")
         else edit(r, "src/launch.js", "RELEASE_DATE_KNOWN = false;", "RELEASE_DATE_KNOWN = true;"))

# IndexNow mutations
run_case("indexnow", "untouched copy", False, check_indexnow)
run_case("indexnow", "key file content tampered", True, check_indexnow,
         lambda r: indexnow_submit.find_key(r)[1].write_text("0" * 32, encoding="utf-8"))
run_case("indexnow", "key file deleted", True, check_indexnow,
         lambda r: indexnow_submit.find_key(r)[1].unlink())

# 404.html mutations
run_case("404", "untouched copy", False, check_404)
run_case("404", "404.html loses noindex", True, check_404,
         lambda r: edit(r, "404.html", '<meta name="robots" content="noindex,follow">\n', ""))

if failures:
    print(f"agent-ready tests FAILED ({len(failures)} failures):")
    for f in failures:
        print("  " + f)
    sys.exit(1)

print(f"ok   agent-ready: {passed} checks and mutation cases passed")
