#!/usr/bin/env python3
"""IndexNow submitter for sortinggeography.com (Bing, Yandex, Seznam, Naver).

Run after a website deploy (never in CI or automated tests):

    python3 scripts/indexnow_submit.py --dry-run                 # print JSON payload, send nothing
    python3 scripts/indexnow_submit.py                           # submit every URL in sitemap.xml
    python3 scripts/indexnow_submit.py --all                     # same as above
    python3 scripts/indexnow_submit.py <from_ref> [to_ref]       # submit only changed pages in git range

The key lives in a single 32-hex-char file <key>.txt at the site root, served at
https://sortinggeography.com/<key>.txt. Exit codes: 0 = accepted (HTTP 200/202)
or dry-run, 1 = rejected/network error, 2 = usage/config error.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOST = "sortinggeography.com"
ORIGIN = f"https://{HOST}"
ENDPOINT = "https://api.indexnow.org/indexnow"
KEY_FILE_RE = re.compile(r"^[0-9a-f]{32}\.txt$")
MAX_URLS = 10000

STATUS_MEANING = {
    200: "OK - URLs submitted",
    202: "Accepted - key validation pending",
    400: "Bad request - invalid format",
    403: "Forbidden - key not valid / key file not found",
    422: "Unprocessable - URLs do not belong to host or key mismatch",
    429: "Too many requests",
}


class IndexNowError(Exception):
    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def find_key(root: pathlib.Path = ROOT) -> tuple[str, pathlib.Path]:
    """Return (key, key_file_path) for the single 32-hex IndexNow key file at site root."""
    matches = sorted(p for p in root.iterdir() if p.is_file() and KEY_FILE_RE.fullmatch(p.name))
    if len(matches) != 1:
        raise IndexNowError(f"expected exactly one <32-hex>.txt key file at site root, found {len(matches)}")
    key_file = matches[0]
    key = key_file.stem
    content = key_file.read_text(encoding="utf-8").strip()
    if content != key:
        raise IndexNowError(f"{key_file.name} content does not match its own key")
    return key, key_file


def sitemap_urls(root: pathlib.Path = ROOT) -> list[str]:
    sm_path = root / "sitemap.xml"
    if not sm_path.is_file():
        raise IndexNowError("sitemap.xml is missing")
    text = sm_path.read_text(encoding="utf-8")
    seen: set[str] = set()
    urls: list[str] = []
    for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text):
        if u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def _norm(url: str) -> str:
    s = re.sub(r"^https?://[^/]+", "", url)
    s = re.sub(r"index\.html$", "", s)
    return re.sub(r"\.html$", "", s)


def changed_urls(from_ref: str, to_ref: str = "HEAD", root: pathlib.Path = ROOT) -> list[str]:
    all_urls = sitemap_urls(root)
    by_norm = {_norm(u): u for u in all_urls}
    r = subprocess.run(
        ["git", "-C", str(root), "diff", "--name-only", f"{from_ref}..{to_ref}"],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise IndexNowError(f"git diff {from_ref}..{to_ref} failed: {r.stderr.strip()}")
    out: list[str] = []
    seen: set[str] = set()
    for rel in (ln.strip() for ln in r.stdout.splitlines() if ln.strip()):
        if not rel.endswith(".html") or rel == "404.html":
            continue
        cand = f"{ORIGIN}/{rel}"
        matched = by_norm.get(_norm(cand))
        if matched and matched not in seen:
            seen.add(matched)
            out.append(matched)
    return out


def build_payload(root: pathlib.Path = ROOT, urls: list[str] | None = None) -> dict:
    key, _ = find_key(root)
    url_list = sitemap_urls(root) if urls is None else list(urls)
    if not url_list:
        raise IndexNowError("no URLs to submit", code=0)
    if len(url_list) > MAX_URLS:
        raise IndexNowError(f"IndexNow accepts at most {MAX_URLS} URLs per request; got {len(url_list)}")
    off_host = [u for u in url_list if not u.startswith(f"{ORIGIN}/")]
    if off_host:
        raise IndexNowError(f"URLs not on {HOST}: {', '.join(off_host[:5])}")
    return {
        "host": HOST,
        "key": key,
        "keyLocation": f"{ORIGIN}/{key}.txt",
        "urlList": url_list,
    }


def submit(payload: dict) -> tuple[int, str]:
    key_loc = payload["keyLocation"]
    key = payload["key"]
    try:
        req_k = urllib.request.Request(key_loc, headers={"User-Agent": "sortinggeography-indexnow/1.0"})
        with urllib.request.urlopen(req_k, timeout=20) as resp:
            live_key = resp.read().decode("utf-8", "replace").strip()
            if resp.status != 200 or live_key != key:
                raise IndexNowError(
                    f"key file not live yet ({key_loc} -> HTTP {resp.status}); deploy first",
                    code=1,
                )
    except urllib.error.URLError as e:
        raise IndexNowError(f"could not fetch {key_loc}: {e}", code=1) from e

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        ENDPOINT,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "sortinggeography-indexnow/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        raise IndexNowError(f"POST {ENDPOINT} failed: {e}", code=1) from e


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Submit sortinggeography.com URLs to IndexNow.")
    parser.add_argument("refs", nargs="*", help="Optional git range: <from_ref> [to_ref]")
    parser.add_argument("--all", action="store_true", help="Submit all URLs from sitemap.xml (default)")
    parser.add_argument("--dry-run", action="store_true", help="Print the JSON payload without sending")
    args = parser.parse_args(argv)

    if len(args.refs) > 2 or (args.all and args.refs):
        print("ERROR: pass either --all or <from_ref> [to_ref]", file=sys.stderr)
        return 2

    try:
        if args.refs:
            from_ref = args.refs[0]
            to_ref = args.refs[1] if len(args.refs) == 2 else "HEAD"
            urls = changed_urls(from_ref, to_ref, ROOT)
            if not urls:
                print("Nothing to submit.")
                return 0
        else:
            urls = sitemap_urls(ROOT)
        payload = build_payload(ROOT, urls)
    except IndexNowError as e:
        if e.code == 0:
            print(str(e))
            return 0
        print(f"ERROR: {e}", file=sys.stderr)
        return e.code

    if args.dry_run:
        print(json.dumps(payload, indent=2))
        print("DRY RUN - nothing sent.")
        return 0

    try:
        status, body = submit(payload)
    except IndexNowError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return e.code

    meaning = STATUS_MEANING.get(status, "")
    tail = f" | body: {body[:300]}" if body else ""
    print(f"IndexNow HTTP {status}: {meaning}{tail}")
    return 0 if status in (200, 202) else 1


if __name__ == "__main__":
    sys.exit(main())
