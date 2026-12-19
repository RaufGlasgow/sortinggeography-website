#!/usr/bin/env python3
"""No page is built from game data that was not compared with a second source.

    python3 scripts/game_accuracy.py --game ../Sorting-Geography [--ref origin/main]

Runs the game repo's own accuracy check (scripts/accuracy_gate.py) on exactly the
version the website reads: the files of `ref` are unpacked into a temporary folder,
nothing is checked out. Exit 0 only if every fact is confirmed. No skip, no override;
a version without the check, or a check that cannot run, is a refusal.
"""
from __future__ import annotations

import functools
import io
import os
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
    venv = game / "pipeline/.venv/bin/python"  # has the packages the check needs
    python = str(venv) if venv.exists() else sys.executable
    with tempfile.TemporaryDirectory(prefix="sg-accuracy-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(tar)) as t:
            t.extractall(tmp, filter="data")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        try:
            r = subprocess.run([python, GATE], cwd=tmp, env=env, capture_output=True, text=True, timeout=MAX_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"the accuracy check could not run ({type(e).__name__})"
    if r.returncode == 0:
        return None
    return (r.stderr or r.stdout).strip().removeprefix("REFUSED: ") or f"the accuracy check ended with code {r.returncode}"


def refusal(game: pathlib.Path, ref: str) -> str | None:
    """None if the website may use this game version, else the reason in plain words."""
    commit = _git(game, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if commit is None:
        return f"{game}: not a git repo with a commit at {ref!r}"
    return _refusal(game.resolve(), commit.decode().strip())


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    if len(argv) % 2 or "--game" not in args or set(args) - {"--game", "--ref"}:
        print(__doc__, file=sys.stderr)
        return 2
    why = refusal(pathlib.Path(args["--game"]), args.get("--ref", "origin/main"))
    print(f"REFUSED: {why}" if why else "ok: every game fact is confirmed by a second source",
          file=sys.stderr if why else sys.stdout)
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
