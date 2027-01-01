#!/usr/bin/env python3
"""Unit tests for scripts/site-tests.sh and scripts/test_checks.py runner options."""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SITE_TESTS = HERE / "site-tests.sh"

sys.path.insert(0, str(HERE))
import test_checks  # noqa: E402


class SiteTestsRunnerTests(unittest.TestCase):
    def _run_site_tests(
        self,
        steps: list[dict],
        *,
        times_file: pathlib.Path,
        out_base: pathlib.Path,
        min_limit: float = 10.0,
        slow_default: float = 10.0,
        multiplier: float = 3.0,
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(steps, tf)
            steps_path = pathlib.Path(tf.name)
        env = os.environ.copy()
        env.update({
            "SITE_TESTS_ROOT": str(ROOT),
            "SITE_TESTS_STEPS_FILE": str(steps_path),
            "SITE_TESTS_TIMES_FILE": str(times_file),
            "SITE_TESTS_OUT_BASE": str(out_base),
            "SITE_TESTS_MIN_LIMIT": str(min_limit),
            "SITE_TESTS_SLOW_DEFAULT": str(slow_default),
            "SITE_TESTS_MULTIPLIER": str(multiplier),
        })
        try:
            return subprocess.run(
                ["bash", str(SITE_TESTS)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            steps_path.unlink(missing_ok=True)

    def test_all_pass_records_times_and_writes_per_run_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            times_file = td / "times.tsv"
            out_base = td / "logs"
            steps = [
                {"name": "fast_one", "cmd": [sys.executable, "-c", "print('hello-one')"], "slow": False},
                {"name": "fast_two", "cmd": [sys.executable, "-c", "print('hello-two')"], "slow": False},
                {"name": "test_checks.py", "cmd": [sys.executable, "-c", "print('hello-slow')"], "slow": True},
            ]
            res = self._run_site_tests(steps, times_file=times_file, out_base=out_base)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            run_dirs = [p for p in out_base.iterdir() if p.is_dir()]
            self.assertEqual(len(run_dirs), 1)
            log_files = sorted(p.name for p in run_dirs[0].glob("*.log"))
            self.assertEqual(len(log_files), 3)
            self.assertIn("hello-one", (run_dirs[0] / log_files[0]).read_text(encoding="utf-8"))
            self.assertIn("hello-slow", (run_dirs[0] / log_files[2]).read_text(encoding="utf-8"))

            tsv_lines = times_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(tsv_lines[0], "step\tseconds\tdate")
            recorded = [ln.split("\t")[0] for ln in tsv_lines[1:]]
            self.assertEqual(recorded, ["fast_one", "fast_two", "test_checks.py"])
            for ln in tsv_lines[1:]:
                parts = ln.split("\t")
                self.assertEqual(len(parts), 3)
                self.assertGreaterEqual(float(parts[1]), 0.0)
                self.assertRegex(parts[2], r"^\d{4}-\d{2}-\d{2}$")

    def test_slow_step_is_stopped_with_process_tree_and_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            times_file = td / "times.tsv"
            out_base = td / "logs"
            pid_file = td / "grandchild.pid"
            sentinel = td / "test_checks_started"

            # Median for slow_step is 0.2 s -> 3x median = 0.6 s (min_limit overridden to 0.1 s).
            times_file.write_text(
                "step\tseconds\tdate\n"
                "slow_step\t0.10\t2026-12-10\n"
                "slow_step\t0.20\t2026-12-11\n"
                "slow_step\t0.50\t2026-12-12\n",
                encoding="utf-8",
            )
            spawn_code = (
                "import pathlib, subprocess, sys, time; "
                f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8'); "
                "time.sleep(30)"
            )
            steps = [
                {"name": "slow_step", "cmd": [sys.executable, "-c", spawn_code], "slow": False},
                {
                    "name": "test_checks.py",
                    "cmd": [sys.executable, "-c", f"import pathlib; pathlib.Path({str(sentinel)!r}).write_text('ran')"],
                    "slow": True,
                },
            ]
            t0 = time.monotonic()
            res = self._run_site_tests(
                steps,
                times_file=times_file,
                out_base=out_base,
                min_limit=0.1,
                slow_default=5.0,
            )
            elapsed = time.monotonic() - t0

            self.assertNotEqual(res.returncode, 0)
            self.assertLess(elapsed, 10.0, "slow step was not stopped promptly")
            self.assertIn("SLOW STOP: slow_step, usual 0.2 s", res.stdout)
            self.assertFalse(sentinel.exists(), "test_checks.py should not start after slow stop")
            self.assertIn("not started", res.stdout)

            # Grandchild must also have been killed with the process tree.
            self.assertTrue(pid_file.is_file(), "grandchild pid was not written")
            gpid = int(pid_file.read_text(encoding="utf-8").strip())
            alive = True
            for _ in range(20):
                try:
                    os.kill(gpid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"grandchild process {gpid} survived slow stop")

            # Failing slow step must not be appended to the times file.
            self.assertEqual(len(times_file.read_text(encoding="utf-8").splitlines()), 4)

    def test_slow_default_used_for_test_checks_when_no_time_known(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            times_file = td / "times.tsv"
            out_base = td / "logs"
            steps = [
                {"name": "fast_ok", "cmd": [sys.executable, "-c", "pass"], "slow": False},
                {"name": "test_checks.py", "cmd": [sys.executable, "-c", "import time; time.sleep(30)"], "slow": True},
            ]
            t0 = time.monotonic()
            res = self._run_site_tests(
                steps,
                times_file=times_file,
                out_base=out_base,
                min_limit=10.0,
                slow_default=0.4,
            )
            elapsed = time.monotonic() - t0
            self.assertNotEqual(res.returncode, 0)
            self.assertLess(elapsed, 8.0)
            self.assertIn("SLOW STOP: test_checks.py, usual unknown", res.stdout)

    def test_test_checks_not_started_after_earlier_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            times_file = td / "times.tsv"
            out_base = td / "logs"
            sentinel = td / "test_checks_started"
            steps = [
                {"name": "ok_step", "cmd": [sys.executable, "-c", "print('ok')"], "slow": False},
                {"name": "bad_step", "cmd": [sys.executable, "-c", "import sys; print('boom'); sys.exit(1)"], "slow": False},
                {
                    "name": "test_checks.py",
                    "cmd": [sys.executable, "-c", f"import pathlib; pathlib.Path({str(sentinel)!r}).write_text('ran')"],
                    "slow": True,
                },
            ]
            res = self._run_site_tests(steps, times_file=times_file, out_base=out_base)
            self.assertNotEqual(res.returncode, 0)
            self.assertFalse(sentinel.exists(), "test_checks.py must not be started after an earlier failure")
            self.assertIn("test_checks.py", res.stdout)
            self.assertIn("not started", res.stdout)
            self.assertIn("boom", res.stdout)

            # Only the passing step is recorded in the times file.
            recorded = [ln.split("\t")[0] for ln in times_file.read_text(encoding="utf-8").splitlines()[1:]]
            self.assertEqual(recorded, ["ok_step"])

    def test_default_steps_match_old_order_with_test_checks_last(self) -> None:
        text = SITE_TESTS.read_text(encoding="utf-8")
        names = re.findall(r'\{"name": "([^"]+)"', text)
        expected = [
            "build_i18n.py --check",
            "build_seo.py --check",
            "build_launch.py --check",
            "check_platform.py",
            "build_features.py --check",
            "build_sheets.py --check",
            "check_store_pages.py",
            "check_comments.py",
            "build_sitemap.py --check",
            "build_llms.py --check",
            "test_agent_ready.py",
            "test_seo_entity.py",
            "test_launch.mjs",
            "test_email.mjs",
            "test_security.mjs",
            "test_bug.mjs",
            "test_served.mjs",
            "test_agent_ready.mjs",
            "test_checks.py",
        ]
        self.assertEqual(names, expected)
        self.assertIn(".scratch/", (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines())
        self.assertIn(".scratch", (ROOT / ".assetsignore").read_text(encoding="utf-8").splitlines())


class TestChecksRunnerTests(unittest.TestCase):
    def test_cases_registered_on_import(self) -> None:
        self.assertGreater(len(test_checks.CASES), 200)
        for name, fn in test_checks.CASES:
            self.assertTrue(name.strip())
            self.assertTrue(callable(fn))

    def test_only_with_no_match_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failed_file = pathlib.Path(tmp) / "last-failed.txt"
            ran: list[str] = []
            cases = [
                ("alpha: one", lambda: ran.append("alpha")),
                ("beta: two", lambda: ran.append("beta")),
            ]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = test_checks.run_cases(cases, only="no-match-here", failed_file=failed_file)
            self.assertEqual(rc, 1)
            self.assertEqual(ran, [])
            self.assertIn("matched 0 cases", buf.getvalue())

    def test_only_cli_no_match_and_single_fast_case(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failed_file = pathlib.Path(tmp) / "last-failed.txt"
            env = os.environ.copy()
            env["SITE_TESTS_FAILED_FILE"] = str(failed_file)

            bad = subprocess.run(
                [sys.executable, str(HERE / "test_checks.py"), "--only", "__no_such_case_xyz__"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(bad.returncode, 1)
            self.assertIn("matched 0 cases", bad.stdout)

            good = subprocess.run(
                [sys.executable, str(HERE / "test_checks.py"), "--only", "naming rule"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            self.assertIn("Slowest cases (top 10):", good.stdout)
            self.assertIn("hold: naming rule", good.stdout)

    def test_previously_failed_case_runs_first_and_stops_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failed_file = pathlib.Path(tmp) / "last-failed.txt"
            state = {"fail_b": True}
            order: list[str] = []

            def case_a() -> None:
                order.append("A")

            def case_b() -> None:
                order.append("B")
                if state["fail_b"]:
                    test_checks.failures.append("case: B")

            def case_c() -> None:
                order.append("C")

            cases = [("case: A", case_a), ("case: B", case_b), ("case: C", case_c)]

            # 1. Full run with no prior failures runs A, B, C and records B as failed.
            with contextlib.redirect_stdout(io.StringIO()):
                rc1 = test_checks.run_cases(cases, failed_file=failed_file)
            self.assertEqual(rc1, 1)
            self.assertEqual(order, ["A", "B", "C"])
            self.assertEqual(test_checks.read_failed(failed_file), ["case: B"])

            # 2. Next full run runs B FIRST and stops at once when B fails again.
            order.clear()
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = test_checks.run_cases(cases, failed_file=failed_file)
            self.assertEqual(rc2, 1)
            self.assertEqual(order, ["B"], "must run previously failed case first and stop at once")
            self.assertIn("STOP previously failed case failed again: case: B", buf2.getvalue())
            self.assertEqual(test_checks.read_failed(failed_file), ["case: B"])

            # 3. --failed runs only B; once fixed it passes and clears last-failed.txt.
            state["fail_b"] = False
            order.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                rc3 = test_checks.run_cases(cases, failed_only=True, failed_file=failed_file)
            self.assertEqual(rc3, 0)
            self.assertEqual(order, ["B"])
            self.assertEqual(test_checks.read_failed(failed_file), [])

            # 4. Full run with no recorded failures runs original order A, B, C.
            order.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                rc4 = test_checks.run_cases(cases, failed_file=failed_file)
            self.assertEqual(rc4, 0)
            self.assertEqual(order, ["A", "B", "C"])

    def test_recorded_failures_that_no_longer_exist_are_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failed_file = pathlib.Path(tmp) / "last-failed.txt"
            ran: list[str] = []
            cases = [("case: A", lambda: ran.append("A")), ("case: B", lambda: ran.append("B"))]

            test_checks.write_failed(failed_file, ["case: renamed", "case: B"])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = test_checks.run_cases(cases, failed_only=True, failed_file=failed_file)
            self.assertEqual((rc, ran), (0, ["B"]))
            self.assertIn("no longer exists: case: renamed", out.getvalue())
            self.assertEqual(test_checks.read_failed(failed_file), [])

            test_checks.write_failed(failed_file, ["case: renamed"])
            with contextlib.redirect_stdout(io.StringIO()):
                rc = test_checks.run_cases(cases, failed_only=True, failed_file=failed_file)
            self.assertEqual((rc, ran), (0, ["B"]))
            self.assertEqual(test_checks.read_failed(failed_file), [])

    def test_previously_failed_passes_then_remaining_run_and_prints_ten_slowest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failed_file = pathlib.Path(tmp) / "last-failed.txt"
            test_checks.write_failed(failed_file, ["case: 11"])
            order: list[str] = []

            def make_case(i: int):
                def _fn() -> None:
                    order.append(i)
                    if i == 5:
                        time.sleep(0.03)
                    elif i == 11:
                        time.sleep(0.01)
                return _fn

            cases = [(f"case: {i:02d}", make_case(i)) for i in range(12)]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = test_checks.run_cases(cases, failed_file=failed_file)
            self.assertEqual(rc, 0)
            self.assertEqual(order[0], 11)
            self.assertEqual(order[1:], list(range(11)))
            self.assertEqual(test_checks.read_failed(failed_file), [])

            out = buf.getvalue()
            self.assertIn("Slowest cases (top 10):", out)
            slow_section = out.split("Slowest cases (top 10):\n", 1)[1].split("\n\n", 1)[0]
            slow_lines = [ln for ln in slow_section.splitlines() if ln.strip()]
            self.assertEqual(len(slow_lines), 10)
            self.assertIn("case: 05", slow_lines[0])


if __name__ == "__main__":
    unittest.main()
