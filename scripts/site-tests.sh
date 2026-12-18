#!/bin/bash
# All website CI checks in one go with per-run logs, early gating, and slow-stop.
# Run from anywhere: resolves the repository root automatically.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="${SITE_TESTS_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"

exec python3 - "$ROOT_DIR" <<'PY'
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import pathlib
import re
import signal
import statistics
import subprocess
import sys
import time

ROOT = pathlib.Path(sys.argv[1]).resolve()
DEFAULT_TIMES_FILE = pathlib.Path.home() / "Library/Caches/sorting-family/site-step-times.tsv"

# Same checks in the same order as site-tests-old.sh, with slow test_checks.py last.
DEFAULT_STEPS: list[dict] = [
    {"name": "build_i18n.py --check", "cmd": ["python3", "scripts/build_i18n.py", "--check"], "slow": False},
    {"name": "build_seo.py --check", "cmd": ["python3", "scripts/build_seo.py", "--check"], "slow": False},
    {"name": "build_launch.py --check", "cmd": ["python3", "scripts/build_launch.py", "--check"], "slow": False},
    {"name": "check_platform.py", "cmd": ["python3", "scripts/check_platform.py"], "slow": False},
    {"name": "build_features.py --check", "cmd": ["python3", "scripts/build_features.py", "--check"], "slow": False},
    {"name": "build_sheets.py --check", "cmd": ["python3", "scripts/build_sheets.py", "--check"], "slow": False},
    {"name": "build_play.py --check", "cmd": ["python3", "scripts/build_play.py", "--check"], "slow": False},
    {"name": "test_play.py", "cmd": ["python3", "scripts/test_play.py"], "slow": False},
    {"name": "test_play.mjs", "cmd": ["node", "--test", "scripts/test_play.mjs"], "slow": False},
    {"name": "check_store_pages.py", "cmd": ["python3", "scripts/check_store_pages.py"], "slow": False},
    {"name": "check_comments.py", "cmd": ["python3", "scripts/check_comments.py"], "slow": False},
    {"name": "build_sitemap.py --check", "cmd": ["python3", "scripts/build_sitemap.py", "--check"], "slow": False},
    {"name": "build_llms.py --check", "cmd": ["python3", "scripts/build_llms.py", "--check"], "slow": False},
    {"name": "test_agent_ready.py", "cmd": ["python3", "scripts/test_agent_ready.py"], "slow": False},
    {"name": "test_seo_entity.py", "cmd": ["python3", "scripts/test_seo_entity.py"], "slow": False},
    {"name": "test_launch.mjs", "cmd": ["node", "--test", "scripts/test_launch.mjs"], "slow": False},
    {"name": "test_email.mjs", "cmd": ["node", "--test", "scripts/test_email.mjs"], "slow": False},
    {"name": "test_security.mjs", "cmd": ["node", "--test", "scripts/test_security.mjs"], "slow": False},
    {"name": "test_served.mjs", "cmd": ["node", "--test", "scripts/test_served.mjs"], "slow": False},
    {"name": "test_agent_ready.mjs", "cmd": ["node", "--test", "scripts/test_agent_ready.mjs"], "slow": False},
    {"name": "test_checks.py", "cmd": ["python3", "scripts/test_checks.py"], "slow": True},
]


def fmt_sec(val: float) -> str:
    if val >= 10 or abs(val - round(val)) < 0.05:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def safe_log_name(index: int, step_name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", step_name).strip("_")
    return f"{index:02d}-{slug}.log"


def read_times(times_file: pathlib.Path) -> dict[str, list[float]]:
    history: dict[str, list[float]] = {}
    if not times_file.is_file():
        return history
    for line in times_file.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        step = parts[0].strip()
        try:
            sec = float(parts[1].strip())
        except ValueError:
            continue
        if sec >= 0:
            history.setdefault(step, []).append(sec)
    return history


def record_time(times_file: pathlib.Path, step: str, seconds: float, day: str) -> None:
    times_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = times_file.with_name(times_file.name + ".lock")
    with lock_path.open("a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            need_header = (not times_file.exists()) or times_file.stat().st_size == 0
            with times_file.open("a", encoding="utf-8") as f:
                if need_header:
                    f.write("step\tseconds\tdate\n")
                f.write(f"{step}\t{seconds:.2f}\t{day}\n")
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def compute_limit(
    step: str,
    is_slow: bool,
    history: dict[str, list[float]],
    min_limit: float,
    slow_default: float,
    multiplier: float,
) -> tuple[float, float | None]:
    prev = history.get(step)
    if prev:
        usual = float(statistics.median(prev))
        return max(min_limit, multiplier * usual), usual
    return (slow_default if is_slow else min_limit), None


def kill_process_tree(proc: subprocess.Popen) -> None:
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def tail_lines(path: pathlib.Path, count: int = 15) -> list[str]:
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-count:]


def run_step(
    cmd: list[str],
    log_path: pathlib.Path,
    cwd: pathlib.Path,
    limit: float,
) -> tuple[int, float, bool]:
    t0 = time.monotonic()
    with log_path.open("w", encoding="utf-8") as log_f:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdout=log_f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            rc = proc.wait(timeout=limit)
            return rc, time.monotonic() - t0, False
        except subprocess.TimeoutExpired:
            elapsed = time.monotonic() - t0
            kill_process_tree(proc)
            return 124, elapsed, True


def load_steps() -> list[dict]:
    steps_file = os.environ.get("SITE_TESTS_STEPS_FILE")
    if steps_file:
        return json.loads(pathlib.Path(steps_file).read_text(encoding="utf-8"))
    return DEFAULT_STEPS


def main() -> int:
    times_file = pathlib.Path(
        os.environ.get("SITE_TESTS_TIMES_FILE", str(DEFAULT_TIMES_FILE))
    ).expanduser()
    out_base = pathlib.Path(
        os.environ.get("SITE_TESTS_OUT_BASE", str(ROOT / ".scratch/site-tests"))
    )
    min_limit = float(os.environ.get("SITE_TESTS_MIN_LIMIT", "120"))
    slow_default = float(os.environ.get("SITE_TESTS_SLOW_DEFAULT", "900"))
    multiplier = float(os.environ.get("SITE_TESTS_MULTIPLIER", "3"))

    now = dt.datetime.now()
    run_dir = out_base / f"{now.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    run_dir.mkdir(parents=True, exist_ok=True)
    today = now.strftime("%Y-%m-%d")

    steps = load_steps()
    early_steps = [s for s in steps if not s.get("slow")]
    slow_steps = [s for s in steps if s.get("slow")]
    history = read_times(times_file)

    print(f"Logs: {run_dir}", flush=True)
    overall_rc = 0
    step_idx = 0

    def execute(step_cfg: dict) -> int:
        nonlocal step_idx
        step_idx += 1
        name = step_cfg["name"]
        cmd = step_cfg["cmd"]
        is_slow = bool(step_cfg.get("slow"))
        limit, usual = compute_limit(name, is_slow, history, min_limit, slow_default, multiplier)
        log_path = run_dir / safe_log_name(step_idx, name)
        rc, elapsed, timed_out = run_step(cmd, log_path, ROOT, limit)
        if timed_out:
            usual_str = f"{fmt_sec(usual)} s" if usual is not None else f"unknown (limit {fmt_sec(limit)} s)"
            print(f"SLOW STOP: {name}, usual {usual_str}  (ran {elapsed:.1f}s)", flush=True)
            for line in tail_lines(log_path, 15):
                print(line, flush=True)
            return 1
        print(f"{rc}  {name}  {elapsed:.1f}s", flush=True)
        if rc == 0:
            record_time(times_file, name, elapsed, today)
            history.setdefault(name, []).append(elapsed)
            return 0
        for line in tail_lines(log_path, 15):
            print(line, flush=True)
        return 1

    for step_cfg in early_steps:
        if execute(step_cfg) != 0:
            overall_rc = 1

    for step_cfg in slow_steps:
        name = step_cfg["name"]
        if overall_rc != 0:
            print(f"SKIP {name}: not started because an earlier step failed", flush=True)
            continue
        if execute(step_cfg) != 0:
            overall_rc = 1

    return overall_rc


if __name__ == "__main__":
    sys.exit(main())
PY
