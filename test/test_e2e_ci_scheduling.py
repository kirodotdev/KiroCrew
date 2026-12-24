"""Exercise the Linux E2E scheduler with processes, not fake E2E proof.

These tests also run via unittest without installing a gateway or browser.
Only the workflow wiring check needs PyYAML. Pytest collects the same cases.
"""

from __future__ import annotations

import json
import os
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from spawn_test_helpers import unblocked_signals

from kiro_crew.testing.wait import wait_until

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "ci_e2e_parallel.py"
# Load only the CI helper: no application import or private-MCP test stand-in.
DRIVE = """
import json, runpy, sys
m = runpy.run_path(sys.argv[1])
raise SystemExit(m['_supervise'](json.loads(sys.argv[2]), **json.loads(sys.argv[3])))
"""
PROBE = """
import os, pathlib, signal, subprocess, sys, time
root, name, rc, gated, descendant = sys.argv[1:]
root = pathlib.Path(root)
if descendant == 'yes':
    child = subprocess.Popen([
        sys.executable, '-c',
        'import os, pathlib, signal, sys, time; '
        'signal.signal(signal.SIGTERM, signal.SIG_IGN); '
        'pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)',
        str(root / (name + '.child')),
    ], start_new_session=True)
    deadline = time.monotonic() + 10
    while not (root / (name + '.child')).exists():
        assert time.monotonic() < deadline, 'detached child never became ready'
        time.sleep(.01)
(root / (name + '.started')).write_text(str(os.getpid()))
deadline = time.monotonic() + 15
while not all((root / (n + '.started')).exists() for n in ('a', 'b')):
    assert time.monotonic() < deadline, 'sibling never started: execution is serial'
    time.sleep(.01)
while gated == 'yes' and not (root / 'release').exists():
    assert time.monotonic() < deadline, 'test never released lane'
    time.sleep(.01)
(root / (name + '.done')).write_text(rc)
raise SystemExit(int(rc))
"""


@unittest.skipUnless(sys.platform == "linux", "scheduler belongs to the Ubuntu-only E2E job")
class TestE2eScheduling(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="e2e-scheduling-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def wait_file(self, name):
        path = self.root / name
        wait_until(
            lambda: path.exists() and path.stat().st_size > 0,
            describe=lambda: f"missing {name}",
        )
        return path

    def command(self, name, rc=0, gated=False, descendant=False):
        return [
            sys.executable,
            "-c",
            PROBE,
            str(self.root),
            name,
            str(rc),
            "yes" if gated else "no",
            "yes" if descendant else "no",
        ]

    def drive(self, commands, **kwargs):
        return [sys.executable, "-c", DRIVE, str(HELPER), json.dumps(commands), json.dumps(kwargs)]

    def start(self, commands, **kwargs):
        env = dict(os.environ)
        env.pop("PYTEST_ADDOPTS", None)
        with unblocked_signals():
            proc = subprocess.Popen(
                self.drive(commands, **kwargs),
                cwd=self.root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                start_new_session=True,
            )

        def cleanup():
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=15)

        self.addCleanup(cleanup)
        return proc

    def test_overlap_and_both_awaited_with_either_failure_order(self):
        for early, first_rc, last_rc in (
            ("a", 0, 0),
            ("b", 0, 0),
            ("a", 7, 0),
            ("b", 9, 0),
            ("a", 0, 11),
            ("b", 0, 13),
            ("a", 7, 11),
            ("b", 9, 13),
        ):
            with self.subTest(early=early, first_rc=first_rc, last_rc=last_rc):
                # Unique directories prevent an earlier case's barrier from
                # satisfying the next one, including on a slow test host.
                case = self.root / f"{early}-{first_rc}-{last_rc}"
                case.mkdir()
                original = self.root
                self.root = case
                late = "b" if early == "a" else "a"
                proc = self.start(
                    {
                        early: self.command(early, first_rc),
                        late: self.command(late, last_rc, gated=True),
                    }
                )
                self.wait_file(early + ".done")
                # The early process cannot finish unless BOTH have started.
                # The late process cannot finish until we explicitly release it.
                self.assertIsNone(proc.poll())
                (self.root / "release").touch()
                output, _ = proc.communicate(timeout=10)
                failures = {rc for rc in (first_rc, last_rc) if rc}
                self.assertIn(proc.returncode, failures or {0}, output)
                self.assertTrue((self.root / (late + ".done")).exists())
                self.assertIn(f"[e2e:{early}] exit={first_rc}", output)
                self.assertIn(f"[e2e:{late}] exit={last_rc}", output)
                self.root = original

    def test_cancel_drains_both_lanes_and_detached_grandchildren(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=int(sig)):
                case = self.root / str(sig)
                case.mkdir()
                original = self.root
                self.root = case
                # Match CI: two lane supervisors, each owning its pytest-like
                # command, which itself spawns a setsid gateway-like child.
                commands = {
                    name: self.drive({name: self.command(name, gated=True, descendant=True)})
                    for name in ("a", "b")
                }
                proc = self.start(commands, grace=5)
                pids = [
                    int(self.wait_file(name + suffix).read_text())
                    for name in ("a", "b")
                    for suffix in (".started", ".child")
                ]
                proc.send_signal(sig)
                output, _ = proc.communicate(timeout=12)
                self.assertEqual(proc.returncode, 128 + sig, output)
                for pid in pids:
                    # Linux only, and absence (not zombie state) proves reaping.
                    self.assertFalse(Path(f"/proc/{pid}").exists(), f"unreaped child {pid}")
                self.root = original

    def test_lane_timeout_is_failure_and_sibling_still_finishes(self):
        proc = self.start(
            {
                "a": self.drive(
                    {"a": self.command("a", gated=True, descendant=True)}, timeout=3, grace=0.5
                ),
                "b": self.command("b", gated=True),
            }
        )
        child = int(self.wait_file("a.child").read_text())
        self.wait_file("b.started")
        # Release the healthy sibling only after the timed-out tree is reaped.
        # Bounded well under the child's own 60 s sleep, so its natural exit can
        # never stand in for the reap.
        wait_until(
            lambda: not Path(f"/proc/{child}").exists(),
            timeout=10,
            describe=lambda: f"pid {child} of the timed-out tree is still present",
        )
        self.assertIsNone(proc.poll())
        (self.root / "release").touch()
        output, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 124, output)
        self.assertTrue((self.root / "b.done").exists())

    def test_successful_parent_cannot_leave_detached_child_and_pass(self):
        proc = self.start(
            {
                "a": self.command("a", descendant=True),
                "b": self.command("b"),
            }
        )
        child = int(self.wait_file("a.child").read_text())
        output, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 1, output)
        self.assertFalse(Path(f"/proc/{child}").exists())

    def test_adopted_dead_children_do_not_fail_clean_lane_or_hide_sibling_failure(self):
        orphan = """
import os, pathlib, sys, time
root, detached = pathlib.Path(sys.argv[1]), int(sys.argv[2])
pid = os.fork()
if pid == 0:
    if detached:
        os.setsid()
    os._exit(0)
# Observe exit WITHOUT reaping: the supervisor must adopt this exact zombie.
os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
(root / 'zombie').write_text(str(pid))
(root / 'a.started').write_text(str(os.getpid()))
deadline = time.monotonic() + 10
while not (root / 'release').exists():
    assert time.monotonic() < deadline, 'test never released zombie parent'
    time.sleep(.01)
os._exit(0)
"""
        for detached in (0, 1):
            for sibling_rc in (0, 17):
                with self.subTest(detached=detached, sibling_rc=sibling_rc):
                    original = self.root
                    self.root = original / f"zombie-{detached}-{sibling_rc}"
                    self.root.mkdir()
                    try:
                        proc = self.start(
                            {
                                "a": [sys.executable, "-c", orphan, str(self.root), str(detached)],
                                "b": self.command("b", sibling_rc),
                            }
                        )
                        pid = int(self.wait_file("zombie").read_text())
                        # A zombie still appears in /proc, but cannot execute.
                        stat = Path(f"/proc/{pid}/stat").read_text()
                        self.assertEqual(stat.rsplit(")", 1)[1].split()[0], "Z")
                        self.wait_file("b.done")
                        (self.root / "release").touch()
                        output, _ = proc.communicate(timeout=10)
                        self.assertEqual(proc.returncode, sibling_rc, output)
                        self.assertIn("[e2e:a] exit=0", output)
                        self.assertIn(f"[e2e:b] exit={sibling_rc}", output)
                        self.assertNotIn("left children alive", output)
                        self.assertFalse(Path(f"/proc/{pid}").exists())
                    finally:
                        self.root = original

    def test_reaps_adopted_zombie_while_its_lane_is_still_running(self):
        probe = """
import os, pathlib, sys, time
root = pathlib.Path(sys.argv[1])
parent = os.fork()
if parent == 0:
    child = os.fork()
    if child == 0:
        os.setsid()
        os._exit(0)
    os.waitid(os.P_PID, child, os.WEXITED | os.WNOWAIT)
    (root / 'zombie').write_text(str(child))
    os._exit(0)
os.waitpid(parent, 0)
# Like harness teardown, await disappearance before allowing the lane to exit.
pid = int((root / 'zombie').read_text())
deadline = time.monotonic() + 3
while pathlib.Path(f'/proc/{pid}').exists():
    assert time.monotonic() < deadline, 'adopted zombie blocks teardown'
    time.sleep(.01)
print('adopted zombie reaped before lane exit', flush=True)
"""
        proc = self.start({"probe": [sys.executable, "-c", probe, str(self.root)]})
        output, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("adopted zombie reaped before lane exit", output)
        pid = int(self.wait_file("zombie").read_text())
        self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_final_drain_reaps_dead_child_without_live_residue(self):
        probe = """
import os, pathlib, runpy, sys
m = runpy.run_path(sys.argv[1])
pid = os.fork()
if pid == 0:
    os._exit(0)
try:
    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
    assert not m['_drain'](.1, {}), 'dead child counted as live residue'
    assert not pathlib.Path(f'/proc/{pid}').exists(), 'zombie was not reaped'
finally:
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass
"""
        proc = self.start({"probe": [sys.executable, "-c", probe, str(HELPER)]})
        output, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, output)

    def test_drain_preserves_direct_popen_exit_status(self):
        # The child's shutdown outlasts the drain's rescan interval with its
        # handler already gone, as interpreter finalization does on a slow
        # runner, so a repeated SIGTERM would replace status 23 with -15.
        probe = """
import pathlib, runpy, subprocess, sys, time
m = runpy.run_path(sys.argv[1])
ready = pathlib.Path('ready')
code = '''import pathlib, signal, sys, time
def stop(*_):
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    time.sleep(.3)
    sys.exit(23)
signal.signal(signal.SIGTERM, stop)
pathlib.Path('ready').touch()
time.sleep(60)
'''
popen = subprocess.Popen
children = []
def spawn(*args, **kwargs):
    child = popen(*args, **kwargs)
    children.append(child)
    deadline = time.monotonic() + 10
    while not ready.exists():
        assert time.monotonic() < deadline
        time.sleep(.01)
    return child
subprocess.Popen = spawn
try:
    result = m['_supervise']({'child': [sys.executable, '-c', code]}, timeout=.1, grace=5)
    print('result=', result, 'status=', children[0].returncode, flush=True)
finally:
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)
"""
        proc = self.start({"probe": [sys.executable, "-c", probe, str(HELPER)]})
        output, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("result= 124 status= 23", output)

    def test_spawn_failure_drains_the_already_started_lane(self):
        proc = self.start(
            {
                "a": [sys.executable, "-c", "import time; time.sleep(60)"],
                "b": [str(self.root / "missing-executable")],
            }
        )
        output, _ = proc.communicate(timeout=10)
        self.assertNotEqual(proc.returncode, 0, output)
        self.assertIn("FileNotFoundError", output)

    def test_lane_entrypoints_keep_environment_and_temp_roots_separate(self):
        boot = """
import os, runpy, sys
m = runpy.run_path(sys.argv[1])
lane, root = sys.argv[2:]
os.environ['RUNNER_TEMP'] = root
os.environ.pop('KIROCREW_E2E', None)
os.environ['KIROCREW_E2E_REQUIRE'] = '1'
os.environ['KIROCREW_STRICT_ON_LOOP_PERSIST'] = '1'
probe = '''import json, os, pathlib, sys
pathlib.Path(sys.argv[1]).write_text(json.dumps({k: os.environ.get(k) for k in
('TMPDIR', 'KIROCREW_E2E', 'KIROCREW_E2E_REQUIRE', 'KIROCREW_STRICT_ON_LOOP_PERSIST')}))'''
m['COMMANDS'][lane] = [sys.executable, '-c', probe, root + '/' + lane + '.json']
sys.argv = [sys.argv[1], lane]
raise SystemExit(m['main']())
"""
        proc = self.start(
            {
                lane: [sys.executable, "-c", boot, str(HELPER), lane, str(self.root)]
                for lane in ("smoke", "memory-ui")
            }
        )
        output, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, output)
        smoke = json.loads((self.root / "smoke.json").read_text())
        ui = json.loads((self.root / "memory-ui.json").read_text())
        self.assertEqual(smoke["TMPDIR"], str(self.root / "e2e-s"))
        self.assertEqual(ui["TMPDIR"], str(self.root / "e2e-u"))
        self.assertIsNone(smoke["KIROCREW_E2E"])
        self.assertEqual(ui["KIROCREW_E2E"], "1")
        for env in (smoke, ui):
            self.assertEqual(env["KIROCREW_E2E_REQUIRE"], "1")
            self.assertEqual(env["KIROCREW_STRICT_ON_LOOP_PERSIST"], "1")

    def test_a_gated_lane_failure_is_not_hidden_by_lanes_that_finished_first(self):
        proc = self.start(
            {
                "a": self.command("a"),
                "b": self.command("b"),
                "c": self.command("c", rc=7, gated=True),
            }
        )
        self.wait_file("a.done")
        self.wait_file("b.done")
        self.wait_file("c.started")
        self.assertIsNone(proc.poll(), "c was not awaited")
        (self.root / "release").touch()
        output, _ = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 7, output)
        self.assertTrue((self.root / "c.done").exists())

    def test_workflow_keeps_private_gate_and_original_commands(self):
        import yaml

        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        job = jobs["e2e"]
        # 30 on CodeBuild, the smallest budget whose derived Playwright ceiling
        # reaches the 1500 s cap; 40 on a non-fleet runner, where the slowest
        # observed fork run took 23.9 of 25 minutes and a green run was one slow
        # dependency install from a cancellation with no failing test.
        self.assertEqual(
            job["timeout-minutes"],
            "${{ startsWith(needs.changes.outputs.linux_runner_large, "
            "'codebuild-') && 30 || 40 }}",
        )
        steps = job["steps"]
        parallel = next(
            s for s in steps if s.get("run") == "exec python scripts/ci_e2e_parallel.py"
        )
        # The real private workflow MCP run needs a user namespace the fleet
        # cannot give, so it is its own hosted job; the command is unchanged.
        private = next(
            s
            for s in jobs["e2e-private-namespace"]["steps"]
            if "test_private_workflow_memory.py" in s.get("run", "")
        )
        self.assertEqual(
            private["run"].splitlines()[-1],
            "python -m pytest -q -n0 --no-cov --timeout=600 "
            "test/e2e/test_private_workflow_memory.py",
        )
        self.assertNotIn("if", parallel)
        self.assertNotIn("continue-on-error", parallel)
        self.assertNotIn("continue-on-error", private)
        self.assertEqual(private["env"]["KIROCREW_E2E_REQUIRE"], "1")
        self.assertEqual(parallel["env"]["KIROCREW_E2E_REQUIRE"], "1")
        self.assertEqual(parallel["env"]["KIROCREW_STRICT_ON_LOOP_PERSIST"], "1")
        module = runpy.run_path(str(HELPER))
        self.assertEqual(module["COMMANDS"]["smoke"], [sys.executable, "setup.py", "test_e2e"])
        self.assertEqual(
            module["COMMANDS"]["memory-ui"],
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-n0",
                "--no-cov",
                "-p",
                "no:cacheprovider",
                "--timeout=600",
                "test/e2e/test_memory_ui_evidence.py",
                "test/e2e/test_kirocrew_server_ui.py",
            ],
        )
        # The render gate is not a lane of this step. Alongside the suite it
        # starves it past its 1020 s ceiling on the hosted 4-vCPU runner a fork
        # PR gets; the helper holds the two gateway-backed lanes only.
        self.assertEqual(set(module["COMMANDS"]), {"smoke", "memory-ui"})
        self.assertNotIn("i18n", "\n".join(str(s) for s in steps))
        self.assertEqual(module["MEMORY_UI_TIMEOUT"], 900)

    def test_the_suite_is_sharded_and_what_runs_once_stays_on_one_leg(self):
        import re

        import test_playwright_e2e as harness
        import yaml

        job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["e2e"]
        legs = job["strategy"]["matrix"]["shard"]
        # Leg numbers are Playwright's 1-based shard indices, so the list must be
        # 1..K: a gap or a repeat would leave part of the suite to no leg.
        self.assertEqual(legs, list(range(1, len(legs) + 1)))
        self.assertGreaterEqual(len(legs), 2)
        # One red leg must not cancel the other: each reports its own part.
        self.assertIs(job["strategy"]["fail-fast"], False)

        def on_leg(text, leg):
            """*text* as leg *leg* of the matrix sees it."""
            values = {"matrix.shard": str(leg), "strategy.job-total": str(len(legs))}
            return re.sub(r"\$\{\{\s*([\w.-]+)\s*\}\}", lambda m: values.get(m[1], m[0]), str(text))

        def runs_on(step, leg):
            """Whether a step limited by leg runs on *leg*; None when it is not limited."""
            cond = re.fullmatch(r"\$\{\{\s*matrix\.shard\s*==\s*(\d+)\s*\}\}", str(step.get("if")))
            return None if cond is None else int(cond[1]) == leg

        steps = job["steps"]
        self.assertEqual(len({on_leg(job["name"], leg) for leg in legs}), len(legs))
        (suite,) = [s for s in steps if harness._SHARD_ENV in (s.get("env") or {})]
        # The suite step runs on every leg, and what it hands the harness is that
        # leg's own index out of the number of legs the matrix has.
        self.assertNotIn("if", suite)
        for leg in legs:
            self.assertEqual(
                harness._parse_shard(on_leg(suite["env"][harness._SHARD_ENV], leg)),
                (leg, len(legs)),
            )
        # A step that names the leg in its condition runs on exactly one leg, and
        # all of them on the same one, so each still runs once per pull request.
        limited = [s for s in steps if "matrix.shard" in str(s.get("if", ""))]
        self.assertTrue(limited)
        homes = set()
        for step in limited:
            on = [leg for leg in legs if runs_on(step, leg)]
            self.assertEqual(len(on), 1, step.get("name"))
            homes.add(on[0])
        self.assertEqual(len(homes), 1)
        (home,) = homes
        # The helper's lanes follow the same rule: a lane runs on every leg or on
        # that one leg only, every lane runs somewhere, and unsharded all run.
        module = runpy.run_path(str(HELPER))
        lanes = {leg: module["_lanes"](f"{leg}/{len(legs)}") for leg in legs}
        everywhere = set.intersection(*(set(v) for v in lanes.values()))
        self.assertTrue(everywhere)
        for leg, names in lanes.items():
            expected = set(module["COMMANDS"]) if leg == home else everywhere
            self.assertEqual(set(names), expected, leg)
        for unsharded in (None, ""):
            self.assertEqual(module["_lanes"](unsharded), list(module["COMMANDS"]))
        # Two legs upload in one run, where an artifact name can be used once.
        uploads = [
            s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")
        ]
        self.assertTrue(uploads)
        names = [on_leg(u["with"]["name"], leg) for u in uploads for leg in legs]
        self.assertEqual(len(set(names)), len(names), names)
        # The report the harness keeps is uploaded from where the harness is told
        # to put it, whatever the outcome of the suite step.
        kept = suite["env"][harness._REPORT_DIR_ENV].rstrip("/")
        (report,) = [u for u in uploads if u["with"]["path"].rstrip("/") == kept]
        self.assertIn("always()", report["if"])

    def test_render_gate_is_its_own_job_with_the_base_resolved_before_it(self):
        import yaml

        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        job = jobs["i18n-render"]
        # A fork PR cannot be routed to the fleet, so this job must fit a hosted
        # runner on its own: default size, its own timeout, no gateway boundary.
        self.assertEqual(job["needs"], ["changes", "await-fast-gate", "lint-gate"])
        self.assertEqual(
            job["if"],
            "${{ !cancelled() && needs.lint-gate.result == 'success'"
            " && needs.changes.outputs.only_backend != 'true' }}",
        )
        self.assertNotIn("defaults", job)
        self.assertLessEqual(job["timeout-minutes"], 20)
        steps = job["steps"]
        render = next(s for s in steps if s.get("run") == "npm run i18n:render")
        self.assertEqual(render["working-directory"], "website")
        self.assertNotIn("if", render)
        self.assertNotIn("continue-on-error", render)
        base = next(
            s for s in steps if s.get("name") == "Resolve base for the i18n render-time gate"
        )
        self.assertLess(steps.index(base), steps.index(render))
        self.assertIn("resolve-i18n-base.sh", base["run"])
        self.assertIn('"$GITHUB_ENV"', base["run"])
        self.assertIn("I18N_BASE_REF", base["env"])
        self.assertNotIn("continue-on-error", base)
        self.assertNotIn("--no-vs-base", render["run"])
        # The render needs the browser the E2E job provisions the same way: the
        # exact revision @playwright/test pins, downloaded before the render.
        # The install ends on `npx playwright install chromium`; a host guard for
        # images Playwright has no entry for (ubuntu 26.04) may precede it.
        install = next(
            s
            for s in steps
            if str(s.get("run", "")).rstrip().splitlines()[-1:]
            == ["npx playwright install chromium"]
        )
        self.assertLess(steps.index(install), steps.index(render))
        self.assertEqual(install["timeout-minutes"], 6)
        # The gate runs nowhere else in the workflow: one job owns it.
        owners = [
            name
            for name, spec in jobs.items()
            if "i18n:render" in "\n".join(str(s) for s in spec.get("steps", []))
        ]
        self.assertEqual(owners, ["i18n-render"])
        for step in steps:
            if step.get("name") in (
                "Upload member memory UI evidence",
                "Upload read-aloud recovery evidence",
            ):
                self.assertEqual(step["if"], "${{ always() }}")


if __name__ == "__main__":
    unittest.main()
