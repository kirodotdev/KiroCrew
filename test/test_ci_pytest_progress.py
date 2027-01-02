"""Exercise the opt-in reporter with real pytest workers and fixture-owned children."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from spawn_test_helpers import unblocked_signals

from kiro_crew.testing.wait import wait_until

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ci_progress_test_helper", ROOT / "scripts/ci_pytest_progress.py"
)
PLUGIN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PLUGIN)
CANARY = "PARAMETER_PRIVATE_CANARY"


class TestCIProgress(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ci-progress-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        self.logs = self.root / "records"

    def command(self, *extra, enabled=True):
        args = [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-p",
            "xdist.plugin",
            "-p",
            "scripts.ci_pytest_progress",
            "--dist=loadgroup",
            "-q",
            "--tb=no",
        ]
        if enabled:
            args += ["--ci-progress-dir", str(self.logs)]
        return args + list(extra)

    def environment(self):
        env = dict(os.environ)
        # No inherited CLI options, plugins, application home, or checkout conftest.
        env.pop("PYTEST_ADDOPTS", None)
        env.pop("PYTEST_PLUGINS", None)
        # Synthetic child suites do not contribute to the outer coverage data.
        env.pop("COV_CORE_DATAFILE", None)
        env.pop("COVERAGE_PROCESS_START", None)
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT)
        env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(self.root)
        return env

    def run_pytest(self, *extra, enabled=True):
        return subprocess.run(
            self.command(*extra, enabled=enabled),
            cwd=self.root,
            env=self.environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=45,
        )

    def records(self):
        return {
            p.name: [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]
            for p in self.logs.glob("*.jsonl")
        }

    def assert_names_machine(self, record):
        self.assertEqual(record["event"], "machine")
        self.assertIsInstance(record["cpu_model"], str)
        self.assertTrue(record["cpu_model"])
        self.assertGreaterEqual(record["cpus"], 1)

    def test_disabled_registers_nothing_and_does_no_io(self):
        config = SimpleNamespace(getoption=lambda _: None)
        with (
            patch.object(Path, "mkdir", side_effect=AssertionError("unexpected mkdir")),
            patch.object(Path, "open", side_effect=AssertionError("unexpected open")),
        ):
            PLUGIN.pytest_configure(config)
        (self.root / "test_small.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
        result = self.run_pytest("-n0", enabled=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.logs.exists())
        self.assertNotIn("CI_PROGRESS", result.stdout)

    def test_two_workers_phases_privacy_and_failure_exit(self):
        (self.root / "test_small.py").write_text(
            "import pytest\n"
            "class TestCases:\n"
            f"    @pytest.mark.parametrize('value', [1, 2], ids=['{CANARY}', '{CANARY}_two'])\n"
            "    def test_case(self, value, record_property):\n"
            f"        record_property('kirocrew_ci_progress', {{'private': '{CANARY}'}})\n"
            f"        print('{CANARY}_captured')\n"
            "        assert value == 1\n",
            encoding="utf-8",
        )
        result = self.run_pytest("-n2")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        logs = self.records()
        self.assertEqual(len(logs), 2)
        self.assertTrue(any(name.startswith("gw0-") for name in logs))
        self.assertTrue(any(name.startswith("gw1-") for name in logs))
        rows = [row for records in logs.values() for row in records]
        starts = [r for r in rows if r["event"] == "test_start"]
        self.assertEqual(len(starts), 2)
        self.assertEqual({r["test"] for r in starts}, {"TestCases::test_case"})
        self.assertEqual({r["case"] for r in starts}, {0, 1})
        self.assertEqual({r["module"] for r in starts}, {"test_small.py"})
        phases = [r for r in rows if r["event"] == "phase_end"]
        self.assertEqual(len(phases), 6)
        self.assertEqual({r["phase"] for r in phases}, {"setup", "call", "teardown"})
        self.assertTrue(any(r["outcome"] == "failed" for r in phases))
        # Each test's end names the worker's footprint at that point.
        ends = [r for r in rows if r["event"] == "test_end"]
        self.assertEqual(len(ends), 2)
        self.assertTrue(all(r["py_threads"] >= 1 for r in ends))
        # Memory is recorded only where it could be read (/proc or K32GetProcessMemoryInfo).
        self.assertTrue(all(r["rss_mb"] > 0 for r in ends if "rss_mb" in r))
        for records in logs.values():
            self.assertEqual(records[1]["event"], "collection_start")
            self.assertEqual(
                next(r["selected"] for r in records if r["event"] == "collection_end"), 2
            )
            self.assertGreaterEqual(records[2]["elapsed"], 0)
            self.assertIs(records[-1]["channel_closed"], False)
        summaries = [
            line[line.index("CI_PROGRESS ") + 12 :]
            for line in result.stdout.splitlines()
            if "CI_PROGRESS " in line
        ]
        self.assertTrue(summaries)
        encoded = json.dumps(rows) + "".join(summaries) + "".join(logs)
        self.assertNotIn(CANARY, encoded)
        self.assertNotIn(str(self.root), encoded)
        self.assertLess(max(len(json.dumps(r)) for r in rows), 2048)
        # The controller logs one machine line, before any worker is ready.
        logged = [json.loads(summary) for summary in summaries]
        self.assertEqual([r["event"] for r in logged].count("machine"), 1, result.stdout)
        # Each worker's file starts with its own.
        for record in [logged[0], *(records[0] for records in logs.values())]:
            self.assert_names_machine(record)
        # Absent off Linux, and on a Linux host whose /proc has no readable stat file.
        self.assertEqual(logged[-1]["event"], "session_end", result.stdout)
        for record in [logged[-1], *(records[-1] for records in logs.values())]:
            if "steal_share" in record:
                self.assertEqual(sys.platform, "linux")
                self.assertGreaterEqual(record["steal_share"], 0)
                self.assertLessEqual(record["steal_share"], 1)

    def test_dynamic_node_names_never_supply_identity(self):
        (self.root / "conftest.py").write_text(
            "def pytest_collection_modifyitems(items):\n"
            "    for i, item in enumerate(items):\n"
            f"        item.name = item.originalname = '{CANARY}'\n"
            f"        item._nodeid = '{CANARY}/escape::' + str(i)\n",
            encoding="utf-8",
        )
        (self.root / "test_small.py").write_text("def test_original(): pass\n", encoding="utf-8")
        result = self.run_pytest("-n0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = next(iter(self.records().values()))
        self.assertNotIn(CANARY, json.dumps(rows))
        self.assertEqual(
            next(r for r in rows if r["event"] == "test_start")["test"], "test_original"
        )

    def test_cancel_preserves_flushed_events_without_session_finish(self):
        (self.root / "test_small.py").write_text(
            "import time\nfrom pathlib import Path\n"
            "def test_wait():\n"
            "    Path('ready').write_text('ready')\n"
            "    time.sleep(30)\n",
            encoding="utf-8",
        )
        with unblocked_signals():
            proc = subprocess.Popen(
                self.command("-n0"),
                cwd=self.root,
                env=self.environment(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
            )
        try:
            wait_until(
                lambda: (self.root / "ready").exists() or proc.poll() is not None,
                timeout=15,
                describe=lambda: "child never reached its fixture gate",
            )
            self.assertIsNone(proc.poll(), "child exited before reaching its fixture gate")
            rows = next(iter(self.records().values()))
            self.assertTrue(any(r["event"] == "test_start" for r in rows))
            self.assertTrue(any(r.get("phase") == "setup" for r in rows))
            proc.terminate()
            output, _ = proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            rows = next(iter(self.records().values()))
            self.assertFalse(any(r["event"] == "session_end" for r in rows))
            # A run cut off at its time limit has still named its machine, in both places.
            self.assert_names_machine(rows[0])
            logged = next(line for line in output.splitlines() if "CI_PROGRESS " in line)
            self.assert_names_machine(json.loads(logged[logged.index("CI_PROGRESS ") + 12 :]))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=10)

    def test_split_records_only_selected_cases(self):
        (self.root / "test_split.py").write_text(
            "import pytest\n@pytest.mark.parametrize('n', range(8))\n"
            "def test_case(n): assert n >= 0\n",
            encoding="utf-8",
        )
        result = self.run_pytest("-n2", "-p", "pytest_split.plugin", "--splits=4", "--group=3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        logs = self.records()
        # The child's output and every record file show which process wrote no collection_end.
        detail = result.stdout + result.stderr + json.dumps(logs, indent=1)
        for rows in logs.values():
            self.assertEqual(
                next((r["selected"] for r in rows if r["event"] == "collection_end"), None),
                2,
                detail,
            )
        starts = [r for rows in logs.values() for r in rows if r["event"] == "test_start"]
        self.assertEqual(len(starts), 2)
        self.assertEqual({r["case"] for r in starts}, {0, 1})

    def test_worker_exit_stays_failed(self):
        (self.root / "test_crash.py").write_text(
            "import os\ndef test_exit(): os._exit(7)\ndef test_ok(): pass\n",
            encoding="utf-8",
        )
        result = self.run_pytest("-n2", "--max-worker-restart=0")
        self.assertNotEqual(result.returncode, 0)
        logs = self.records()
        self.assertTrue(
            any(
                any(r["event"] == "test_start" for r in rows)
                and not any(r["event"] == "session_end" for r in rows)
                for rows in logs.values()
            )
        )

    def test_worker_whose_channel_closed_records_it_at_session_end(self):
        # Closing a worker's receive side mid-run is the transport event behind
        # xdist's clean-finish INTERNALERROR: the worker ends with exit status 0
        # while still assigned work, and its session_end says its channel closed.
        # The "cut" group reaches the worker as ONE runtests command, so when
        # test_close runs test_held[1] is in, or about to enter, its queue.
        # Swapping in a queue that starts with the shutdown mark right after the
        # close leaves test_held[1] assigned but never run, whatever the
        # controller sends later. The worker's own "shutdown" command handler
        # puts that mark, so the test names no xdist-private marker object; the
        # worker module runs as execnet's __channelexec__, so its marker cannot
        # be imported from xdist.remote either. Without the swap, a
        # controller that sent nothing after the close finds no assigned work
        # and raises "no active workers" instead.
        (self.root / "test_cut.py").write_text(
            "import pytest\n"
            "@pytest.mark.xdist_group('cut')\n"
            "def test_close(request):\n"
            "    worker = next(p for p in request.config.pluginmanager.get_plugins()\n"
            "                  if type(p).__name__ == 'WorkerInteractor')\n"
            "    worker.channel.gateway._channelfactory._local_close(\n"
            "        worker.channel.id, sendonly=True)\n"
            "    worker.torun = worker._make_queue()\n"
            "    worker.handle_command(('shutdown', {}))\n"
            "@pytest.mark.xdist_group('cut')\n"
            "@pytest.mark.parametrize('n', range(2))\n"
            "def test_held(n): pass\n"
            "@pytest.mark.parametrize('n', range(6))\n"
            "def test_rest(n): pass\n",
            encoding="utf-8",
        )
        result = self.run_pytest("-n1")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("assert not crashitem", result.stdout + result.stderr)
        (rows,) = self.records().values()
        self.assertEqual((rows[-1]["event"], rows[-1]["exitstatus"]), ("session_end", 0))
        self.assertIs(rows[-1]["channel_closed"], True)

    def test_nested_runs_share_directory_without_overwriting(self):
        child = self.root / "nested"
        child.mkdir()
        (child / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (child / "test_child.py").write_text("def test_child(): pass\n", encoding="utf-8")
        command = self.command("-n0", "test_child.py")
        (self.root / "test_outer.py").write_text(
            "import subprocess\n"
            "def test_nested():\n"
            f"    result = subprocess.run({command!r}, cwd={str(child)!r}, timeout=20, "
            "capture_output=True)\n"
            "    assert result.returncode == 0\n",
            encoding="utf-8",
        )
        result = self.run_pytest("-n0", "test_outer.py")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        logs = self.records()
        self.assertEqual(len(logs), 2)
        self.assertEqual(len({name.split("-")[1] for name in logs}), 2)
        self.assertTrue(all(rows[-1]["event"] == "session_end" for rows in logs.values()))

    def recorder(self, directory=None):
        writer = SimpleNamespace(write_line=lambda _: None, _tw=SimpleNamespace(flush=lambda: None))
        config = SimpleNamespace(
            rootpath=self.root,
            option=SimpleNamespace(numprocesses=0),
            pluginmanager=SimpleNamespace(getplugin=lambda _: writer),
        )
        recorder = PLUGIN.Progress(config, directory or self.logs)
        self.addCleanup(recorder.close)
        return recorder

    def test_same_process_runs_have_unique_files(self):
        first, second = self.recorder(), self.recorder()
        self.assertNotEqual(first.run, second.run)
        self.assertEqual(len(list(self.logs.glob("*.jsonl"))), 2)

    def test_event_loop_uses_open_stream_and_console_is_rate_limited(self):
        recorder = self.recorder()
        report = SimpleNamespace(
            when="call",
            duration=0.1,
            outcome="passed",
            kirocrew_ci_progress={"case": 0, "test": "test_ok"},
        )
        with (
            patch.object(Path, "mkdir", side_effect=AssertionError("per-event mkdir")),
            patch.object(Path, "open", side_effect=AssertionError("per-event open")),
            patch.object(Path, "stat", side_effect=AssertionError("per-event stat")),
            patch.object(os, "fsync", side_effect=AssertionError("per-event fsync")),
            patch.object(os, "chmod", side_effect=AssertionError("per-event chmod")),
            patch.object(os, "replace", side_effect=AssertionError("per-event replace")),
            patch.object(PLUGIN.time, "perf_counter", return_value=recorder.started),
            patch.object(recorder, "notice") as notice,
        ):
            for _ in range(1000):
                recorder.pytest_runtest_logreport(report)
            self.assertEqual(notice.call_count, 1)
        self.assertEqual(len(next(iter(self.records().values()))), 1000)

    def test_steal_share_is_the_stolen_part_of_cpu_time_since_start(self):
        recorder = self.recorder()
        recorder.cpu_ticks = (100, 10_000)
        with patch.object(PLUGIN, "_cpu_times", return_value=(150, 12_000)):
            self.assertEqual(recorder.steal_fields(), {"steal_share": 0.025})
        # An unreadable end, or no start off Linux, records no share rather than a guess.
        with patch.object(PLUGIN, "_cpu_times", return_value=None):
            self.assertEqual(recorder.steal_fields(), {})
        recorder.cpu_ticks = None
        with patch.object(PLUGIN, "_cpu_times", side_effect=AssertionError("read off Linux")):
            self.assertEqual(recorder.steal_fields(), {})

    def test_proc_stat_totals_eight_fields_and_rejects_short_lines(self):
        stat = self.root / "stat"
        # Guest time (7) is already inside user time, so it is not added again.
        stat.write_text(
            "cpu  10 1 5 100 2 0 1 3 7 0\ncpu0 10 1 5 100 2 0 1 3 7 0\n", encoding="ascii"
        )
        self.assertEqual(PLUGIN._cpu_times(stat), (3, 122))
        stat.write_text("cpu  10 1 5\n", encoding="ascii")
        self.assertIsNone(PLUGIN._cpu_times(stat))
        stat.write_text("", encoding="ascii")
        self.assertIsNone(PLUGIN._cpu_times(stat))
        self.assertIsNone(PLUGIN._cpu_times(self.root / "missing"))

    def test_footprint_names_threads_and_memory_and_skips_what_it_cannot_read(self):
        here = PLUGIN._footprint()
        self.assertGreaterEqual(here["py_threads"], 1)
        # A memory field is present only where it could be read; a live one is at least a MiB.
        for key in ("rss_mb", "commit_mb"):
            if key in here:
                self.assertGreater(here[key], 0)
        if sys.platform == "win32":
            return
        statm = self.root / "statm"
        statm.write_text("9000 2560 300 1 0 800 0\n", encoding="ascii")
        footprint = PLUGIN._footprint(statm)
        self.assertEqual(footprint["rss_mb"], (2560 * os.sysconf("SC_PAGE_SIZE")) >> 20)
        statm.write_text("9000\n", encoding="ascii")
        self.assertNotIn("rss_mb", PLUGIN._footprint(statm))
        self.assertEqual(set(PLUGIN._footprint(self.root / "missing")), {"py_threads"})

    @unittest.skipIf(sys.platform == "win32", "Windows names its CPU from the registry")
    def test_cpu_model_is_the_first_model_name_in_printable_ascii(self):
        info = self.root / "cpuinfo"
        info.write_text(
            "processor\t: 0\nvendor_id\t: GenuineIntel\n"
            "model name\t: Intel(R) Xeon(R)   Platinum 8375C\x07 CPU @ 2.90GHz\n"
            "processor\t: 1\nmodel name\t: other\n",
            encoding="utf-8",
        )
        self.assertEqual(PLUGIN._cpu_model(info), "Intel(R) Xeon(R) Platinum 8375C CPU @ 2.90GHz")
        info.write_text("model name\t: " + "x" * 300 + "\n", encoding="utf-8")
        self.assertEqual(PLUGIN._cpu_model(info), "x" * 100)
        # An Arm host's cpuinfo names no model; the architecture stands in for it.
        self.assertEqual(PLUGIN._cpu_model(self.root / "missing"), platform.machine() or "unknown")

    def test_io_failure_does_not_replace_test_outcome(self):
        blocked = self.root / "not_a_directory"
        blocked.write_text("occupied", encoding="utf-8")
        recorder = self.recorder(blocked)
        self.assertIsNone(recorder.stream)
        recorder.emit("session_end", exitstatus=1)
        # Real write errors are OSError; no exception body goes into diagnostics.
        with patch.object(recorder, "stream") as failing:
            failing.write.side_effect = OSError(CANARY)
            recorder.emit("phase_end", outcome="failed")
        self.assertIsNone(recorder.stream)

    def test_windows_wiring_keeps_acceptance_and_other_jobs_unchanged(self):
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        job = workflow["jobs"]["backend-test-windows"]
        self.assertEqual(
            job["timeout-minutes"],
            "${{ startsWith(needs.changes.outputs.windows_runner, 'codebuild-') && 60 || 70 }}",
        )
        count = job["env"]["SHARD_COUNT"]
        self.assertEqual(count, 8)
        self.assertEqual(job["strategy"]["matrix"]["group"], list(range(1, count + 1)))
        command = next(s["run"] for s in job["steps"] if s.get("name", "").startswith("Run tests"))
        for flag in [
            '-n "$WORKERS"',
            "--timeout=180",
            "--no-cov",
            "--max-worker-restart=0",
            '--file-shards "$SHARD_COUNT"',
            "-p scripts.ci_file_shards",
        ]:
            self.assertIn(flag, command)
        # The shard sizes its own workers rather than taking the xdist budget,
        # and logs both the count and the host's peak memory.
        self.assertNotIn("-n auto", command)
        self.assertIn('echo "pytest workers: $WORKERS"', command)
        # One worker per 1.75 GiB after 2 GiB for the host: 7 on the 16,095 MiB
        # fleet runner. Still capped by the core count and never below 1.
        self.assertIn("by_mem=$(( (mem_mib - 2048) / 1792 ))", command)
        self.assertIn("WORKERS=$(( $(nproc) < by_mem ? $(nproc) : by_mem ))", command)
        self.assertIn('[ "$WORKERS" -ge 1 ] || WORKERS=1', command)
        peak = next(s for s in job["steps"] if s.get("name") == "Report peak memory")
        self.assertEqual(peak["if"], "${{ always() }}")
        # A job cancel leaves a running always() step alone, so only the step's
        # own timeout bounds a hang there; it only reports, so it never fails the shard.
        self.assertEqual((peak["timeout-minutes"], peak["continue-on-error"]), (2, True))
        self.assertIn('"$RUNNER_TEMP/mem-peak-mib"', command)
        self.assertIn('"$RUNNER_TEMP/mem-peak-mib"', peak["run"])
        self.assertIn("-p scripts.ci_pytest_progress", command)
        self.assertTrue(
            all(
                "ci_pytest_progress" not in json.dumps(value)
                for name, value in workflow["jobs"].items()
                if name not in {"backend-test-windows", "backend-test", "new-test-stability"}
            )
        )

    def test_stability_wiring_records_progress_and_keeps_its_verdict(self):
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        job = workflow["jobs"]["new-test-stability"]
        step = next(s for s in job["steps"] if s.get("name", "").startswith("Run test files"))
        command = step["run"]
        # A lost runner leaves no result; the recorder leaves a trace.
        self.assertIn("-p scripts.ci_pytest_progress", command)
        self.assertIn('--ci-progress-dir="$RUNNER_TEMP/pytest-progress"', command)
        for flag in [
            "-p scripts.explicit_file_targets",
            "-n auto",
            "--timeout=${{ matrix.pytest_timeout }}",
            "--no-cov",
            "--max-worker-restart=0",
        ]:
            self.assertIn(flag, command)
        self.assertNotIn("continue-on-error", step)

    def test_linux_wiring_preserves_scope_and_failure_verdict(self):
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        job = workflow["jobs"]["backend-test"]
        # 65 on CodeBuild (5 of them for shard 1's measure step), 70 on a
        # non-fleet runner that shards four-wide and needs the longer per-shard budget.
        self.assertEqual(
            job["timeout-minutes"],
            "${{ startsWith(needs.changes.outputs.linux_runner_large, "
            "'codebuild-') && 65 || 70 }}",
        )
        self.assertEqual(job["env"]["SHARD_COUNT"], 8)
        step = next(s for s in job["steps"] if s.get("name", "").startswith("Run tests"))
        command = step["run"]
        self.assertNotIn("continue-on-error", step)
        self.assertNotIn("PYTEST_ADDOPTS", command)
        self.assertEqual(step["env"]["PYTHONPATH"], "${{ github.workspace }}")
        self.assertIn("-p scripts.ci_pytest_progress", command)
        self.assertIn('--ci-progress-dir="$RUNNER_TEMP/pytest-progress"', command)
        self.assertIn("--max-worker-restart=0", command)
        self.assertEqual(command.count('"${PROGRESS[@]}"'), 4)
        self.assertEqual(command.count("--timeout=120"), 4)
        # A hang SIGALRM cannot end still dumps every thread's stack, after
        # pytest-timeout had its chance; PROGRESS reaches all four invocations.
        dump_after = re.search(
            r"PROGRESS=\([^)]*-p scripts\.ci_faulthandler_budget --faulthandler-grace=(\d+)",
            command,
        )
        self.assertIsNotNone(dump_after, "the Linux shards carry no faulthandler dump")
        self.assertGreater(int(dump_after.group(1)), 0)
        self.assertEqual(command.count('-n "$WORKERS"'), 4)
        self.assertNotIn("-n auto", command)
        # One worker per 3 GiB after 2 GiB for the host: 4 on the 15,738 MiB
        # fleet runner. At 2.5 GiB (5 workers) shard 3 peaked at 15,219 MiB and
        # the host stalled or killed a worker.
        self.assertIn("by_mem=$(( (mem_mib - 2048) / 3072 ))", command)
        self.assertIn("WORKERS=$(( $(nproc) < by_mem ? $(nproc) : by_mem ))", command)
        self.assertEqual(command.count("-p scripts.ci_file_shards"), 3)
        self.assertIn("--cov=kiro_crew", command.split())
        self.assertIn("--cov=src/kiro_crew/crew_packaging", command)
        # The full-suite run writes its data file and prints no terminal table;
        # the reduced and leaf runs carry --no-cov, so the flag appears once.
        full = command.rsplit("exit 0", 1)[1]
        self.assertIn("--cov-report=", full.split())
        self.assertEqual(command.count("--cov-report"), 1)
        upload = next(s for s in job["steps"] if s.get("name") == "Upload Linux pytest progress")
        self.assertEqual(upload["if"], "${{ always() }}")
        self.assertEqual(upload["with"]["name"], "linux-pytest-progress-${{ matrix.group }}")
        self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/pytest-progress/*.jsonl")


if __name__ == "__main__":
    unittest.main()
