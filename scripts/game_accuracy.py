#!/usr/bin/env python3
"""No page is built from game data not confirmed against its named source.

    python3 scripts/game_accuracy.py --game ../Sorting-Geography [--ref origin/main]

Runs the game repo's own accuracy check (scripts/accuracy_gate.py) on exactly the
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

GATE = "scripts/accuracy_gate.py"
# What the check reads: its own code and records, the data, and the words players see.
NEEDED = ("pipeline", "scripts", "tool", "app/assets/data", "packages/sort_platform/l10n")
MAX_SECONDS = 600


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
        try:  # -I: only explicitly added unpacked packages and Python's isolated environment
            # The pinned readers also import sources._tools (under pipeline),
            # alongside sorting_geography_content (added by the gate itself).
            bootstrap = ("import runpy, sys; sys.path.insert(0, 'pipeline'); "
                         f"runpy.run_path({GATE!r}, run_name='__main__')")
            r = subprocess.run([sys.executable, "-I", "-c", bootstrap], cwd=tmp,
                               capture_output=True, text=True, timeout=MAX_SECONDS)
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
    print(f"ok: every game fact is confirmed against its named source at {commit}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
