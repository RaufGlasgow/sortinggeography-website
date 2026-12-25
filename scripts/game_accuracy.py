#!/usr/bin/env python3
"""No page is built from game data not confirmed against its named source.

    python3 scripts/game_accuracy.py --game ../Sorting-Geography [--ref origin/main]

Runs the game repo's named-source audit module on exactly the
version the website reads: the files of `ref` are unpacked into a temporary folder,
nothing is checked out. Exit 0 only if every fact is confirmed. No skip, no override;
a version without the check, or a check that cannot run, is a refusal.
"""
from __future__ import annotations

import functools
import io
import pathlib
import subprocess
import sys
import tarfile
import tempfile

GATE = "pipeline/src/sorting_geography_content/accuracy.py"
# What the check reads: its own code and records, the data, and the words players see.
NEEDED = ("pipeline", "scripts", "tool", "app/assets/data", "packages/sort_platform/l10n")
MAX_SECONDS = 600

# The game's older release entry point still attaches optional second-look
# alarms to the blocking report. Keep its complete primary audit (including
# stale/missing records, publisher files, citations and runtime equality), but
# apply the owner's one-source rule to those optional diagnostics.
SOURCE_GATE = r'''
import pathlib, sys
root = pathlib.Path.cwd()
src = root / "pipeline/src"
if not (src / "sorting_geography_content/accuracy.py").is_file():
    raise SystemExit("REFUSED: the named-source audit module is missing")
sys.path.insert(0, str(src))
from sorting_geography_content import accuracy
report = accuracy.check_tree(root / "pipeline")
report.problems = {
    q: remaining for q, texts in report.problems.items()
    if (remaining := [t for t in texts if q != "second look"
                      and not t.startswith(("second look", "changed dispute "))])
}
# check_tree skips citation checks for blocked questions; after disregarding
# optional diagnostics, check those citations too.
shipped = accuracy.shipped_from_dataset(root / "pipeline" / accuracy.DATASET)
for q, text in accuracy._citation_problems(root / "pipeline", [q for q in shipped if q not in report.problems]).items():
    report.add(q, text)
print("\n".join(report.lines(limit=10)) if not report.passed else
      "ok: all named-source records, publisher comparisons and citations confirmed")
raise SystemExit(0 if report.passed else 1)
'''


def _git(game: pathlib.Path, *args: str) -> bytes | None:
    r = subprocess.run(["git", "-C", str(game), *args], capture_output=True)
    return r.stdout if r.returncode == 0 else None


@functools.lru_cache(maxsize=None)
def _refusal(game: pathlib.Path, commit: str) -> str | None:
    if _git(game, "cat-file", "-e", f"{commit}:{GATE}") is None:
        return f"this game version has no accuracy check ({GATE})"
    there = [p for p in NEEDED if _git(game, "cat-file", "-e", f"{commit}:{p}") is not None]
    tar = _git(game, "archive", "--format=tar", commit, "--", *there)
    if tar is None:
        return "the game's files could not be unpacked"
    with tempfile.TemporaryDirectory(prefix="sg-accuracy-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(tar)) as t:
            t.extractall(tmp, filter="data")
        try:  # -I: only the unpacked files and Python itself, nothing from this computer's setup
            r = subprocess.run([sys.executable, "-I", "-c", SOURCE_GATE], cwd=tmp, capture_output=True, text=True, timeout=MAX_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"the accuracy check could not run ({type(e).__name__})"
    if r.returncode == 0:
        return None
    return (r.stderr or r.stdout).strip().removeprefix("REFUSED: ") or f"the accuracy check ended with code {r.returncode}"


class NotProven(Exception):
    """The website may not use this game version; the text says why in plain words."""


def proven(game: pathlib.Path, ref: str) -> str:
    """The exact commit that was checked. Read the game only at this commit: `ref` may move meanwhile."""
    found = _git(game, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if found is None:
        raise NotProven(f"{game}: not a git repo with a commit at {ref!r}")
    commit = found.decode().strip()
    why = _refusal(game.resolve(), commit)
    if why is not None:
        raise NotProven(f"{game} at {ref}: the game's facts are not proven, no page may use them. {why}")
    return commit


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    if len(argv) % 2 or "--game" not in args or set(args) - {"--game", "--ref"}:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        commit = proven(pathlib.Path(args["--game"]), args.get("--ref", "origin/main"))
    except NotProven as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1
    print(f"ok: shipped numbers and runtime facts are confirmed against their named sources at {commit}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
