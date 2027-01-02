"""File shards cover the original suite once without importing sibling files."""

from __future__ import annotations

import hashlib
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
from ci_shards_helpers import full_run_shards
from yaml_helpers import load_yaml_file

from scripts import ci_file_shard_pins
from scripts.ci import coverage_core
from scripts.ci_file_shards import (
    DEFAULT_WEIGHTS,
    FileShards,
    balance,
    default_weights_path,
    file_shard,
    hash_shard,
    parse_skips,
    read_pins,
    read_weights,
    targets_digest,
)

ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_SUBPROCESS_TIMEOUT_SECONDS = 45
# Collects every scenario of a plan in ONE interpreter: {label: pytest arguments}
# in, {label: {"rc": exit code, "items": collected node ids}} out.
_COLLECT_DRIVER = r"""
import json
import sys

import pytest


class Recorder:
    def __init__(self):
        self.items = []

    def pytest_collection_finish(self, session):
        self.items = [item.nodeid for item in session.items]


results = {}
with open(sys.argv[1], encoding="utf-8") as stream:
    plan = json.load(stream)
for label, arguments in plan.items():
    recorder = Recorder()
    base = ["-p", "scripts.ci_file_shards", "-q", "--collect-only", "-p", "no:cacheprovider"]
    code = pytest.main([*base, *arguments], plugins=[recorder])
    results[label] = {"rc": int(code), "items": recorder.items}
with open(sys.argv[2], "w", encoding="utf-8") as stream:
    json.dump(results, stream)
"""
# Lost-run ceiling for the Windows `--surface backend` scan (testing-conventions
# class 6). The slowest passing call in a windows-pytest-progress-7 artifact took
# 42.251775s (run 39911553168); 10x is 422.5s, rounded up to 425s. Fifteen
# consecutive green main runs (41234261776..41278128347) measured 18.2s-25.2s.
_WINDOWS_BACKEND_SCOPE_TIMEOUT_SECONDS = 425
# The same ceiling off Windows. The slowest of 117 passing calls in
# linux-pytest-progress-8 artifacts (runs 42132423515..42955291680) took
# 45.704918s (run 42938841346); 10x is 457.0s, rounded up to 460s.
_LINUX_BACKEND_SCOPE_TIMEOUT_SECONDS = 460
# At most half the module timeout, so an expired scan fails by name instead of
# pytest-timeout killing the xdist worker (Windows has no SIGALRM).
pytestmark = pytest.mark.timeout(
    2 * max(_WINDOWS_BACKEND_SCOPE_TIMEOUT_SECONDS, _LINUX_BACKEND_SCOPE_TIMEOUT_SECONDS)
)


def _backend_scope_timeout_seconds(*, windows: bool) -> int:
    """Bound the scan from the shard time measured on Windows or Linux runners."""
    return (
        _WINDOWS_BACKEND_SCOPE_TIMEOUT_SECONDS if windows else _LINUX_BACKEND_SCOPE_TIMEOUT_SECONDS
    )


def _tail(output: str | bytes | None, limit: int = 2000) -> str:
    """Last ``limit`` characters a timed-out child wrote, for the failure message."""
    if output is None:
        return ""
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    return output[-limit:]


class TestFileShards(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="file-shards-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write("pytest.ini", "[pytest]\ntestpaths = test apps\n")
        (self.root / "test").mkdir()
        (self.root / "apps").mkdir()
        self.write(
            "conftest.py",
            "import json\n"
            "def pytest_collection_finish(session):\n"
            "    worker = getattr(session.config, 'workerinput', {}).get('workerid', 'main')\n"
            "    path = session.config.rootpath / ('items-' + worker + '.json')\n"
            "    path.write_text(json.dumps([i.nodeid for i in session.items]), encoding='utf-8')\n",
        )

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_python(self, *extra, timeout=_DEFAULT_SUBPROCESS_TIMEOUT_SECONDS):
        env = dict(os.environ)
        env.pop("PYTEST_ADDOPTS", None)
        env.pop("PYTEST_PLUGINS", None)
        # Nested coverage runs own their data, never the outer pytest's file.
        env.pop("COV_CORE_SOURCE", None)
        env.pop("COV_CORE_DATAFILE", None)
        env.pop("COVERAGE_PROCESS_START", None)
        # Nor the outer lane's core and branch setting: these runs ask for
        # branch arcs, which the sysmon core cannot record on CPython 3.12.
        for name in coverage_core.SWITCH_ENV:
            env.pop(name, None)
        env["COVERAGE_FILE"] = str(self.root / ".coverage")
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT)
        env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(self.root)
        try:
            return subprocess.run(
                [sys.executable, "-B", *extra],
                cwd=self.root,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            self.fail(
                f"{extra} still running when its {exc.timeout}s ceiling expired; "
                f"stdout tail: {_tail(exc.stdout)!r}; stderr tail: {_tail(exc.stderr)!r}"
            )

    def run_pytest(self, *extra):
        return self.run_python("-m", "pytest", "-p", "scripts.ci_file_shards", "-q", *extra)

    def items(self, worker="main"):
        return json.loads((self.root / f"items-{worker}.json").read_text(encoding="utf-8"))

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_covered_sources(self, data, filenames):
        recorded = {}
        for key in data.measured_files():
            normalized = key.replace("\\", "/")
            self.assertNotIn(normalized, recorded, "duplicate source identity")
            recorded[normalized] = key
        for filename in filenames:
            self.assertIn(filename, recorded)
            self.assertEqual(sorted(data.lines(recorded[filename])), [1, 2, 3, 4])

    def seed_suite(self):
        for index in range(18):
            self.write(
                f"{'test/nested' if index % 2 else 'apps/demo'}/test_case_{index}.py",
                "import pytest\n"
                "@pytest.mark.parametrize('value', [0, 1, 2])\n"
                "def test_case(value): assert value >= 0\n",
            )
        # Ignored files would fail at import if discovery or excludes were lost.
        self.write("test/conftest.py", "collect_ignore = ['test_ignored.py']\n")
        for name in ("test/test_ignored.py", "test/data/test_bad.py", "apps/helper.py"):
            self.write(name, "raise RuntimeError('must not import fixture data')\n")
        self.write("test/data/conftest.py", "collect_ignore_glob = ['test_*.py']\n")

    def test_union_matches_unsharded_items_including_parameters_and_ignores(self):
        self.seed_suite()
        self.assert_ok(self.run_pytest("--collect-only"))
        baseline = self.items()
        self.assertEqual(len(baseline), 54)
        all_items = []
        for index in range(1, 4):
            self.assert_ok(self.run_pytest("--file-shards=3", f"--file-shard={index}"))
            shard_items = self.items()
            self.assertTrue(shard_items)
            all_items.extend(shard_items)
        self.assertCountEqual(all_items, baseline)
        self.assertEqual(len(all_items), len(set(all_items)))

    def test_eight_shards_preserve_files_items_parameters_and_ignores(self):
        self.seed_suite()
        # Guarantee an executable file per bucket without relying on hash luck.
        for owner in range(1, 9):
            name = next(
                f"test/test_owner_{i}.py"
                for i in range(1000)
                if file_shard(self.root / f"test/test_owner_{i}.py", self.root, 8) == owner
            )
            self.write(name, "def test_owned(): pass\n")
        self.assert_ok(self.run_pytest("--collect-only"))
        baseline = self.items()
        self.assertEqual(len(baseline), 62)
        all_items = []
        all_files = []
        for shard in range(1, 9):
            self.assert_ok(self.run_pytest("--file-shards=8", f"--file-shard={shard}"))
            items = self.items()
            self.assertTrue(items)
            all_items.extend(items)
            all_files.extend({item.split("::")[0] for item in items})
        self.assertCountEqual(all_items, baseline)
        self.assertEqual(len(all_items), len(set(all_items)))
        self.assertCountEqual(all_files, {item.split("::")[0] for item in baseline})
        self.assertEqual(len(all_files), 26)

    def write_pins(self, name, count, pins):
        lines = [f"# shards: {count}"] + [f"{owner} {path}" for path, owner in pins.items()]
        return self.write(name, "\n".join(lines) + "\n")

    def test_pinned_union_matches_unsharded_items_and_moves_only_pinned_files(self):
        self.seed_suite()
        self.write("test/a space/test_spaced.py", "def test_one(): pass\n")
        self.assert_ok(self.run_pytest("--collect-only"))
        baseline = self.items()
        self.assertEqual(len(baseline), 55)
        files = sorted({item.split("::")[0] for item in baseline})
        hashed = {name: file_shard(self.root / name, self.root, 3) for name in files}
        # Move every other file off its hash shard, the spaced path included. A
        # stale pin (a deleted file) and the unpinned files must not matter.
        pins = {name: hashed[name] % 3 + 1 for name in files[::2]}
        pins["test/a space/test_spaced.py"] = hashed["test/a space/test_spaced.py"] % 3 + 1
        pins["test/test_deleted.py"] = 1
        pin_file = self.write_pins("pins.txt", 3, pins)
        all_items = []
        for index in range(1, 4):
            self.assert_ok(
                self.run_pytest(
                    "--file-shards=3", f"--file-shard={index}", f"--file-shard-pins={pin_file}"
                )
            )
            shard_items = self.items()
            for item in shard_items:
                name = item.split("::")[0]
                self.assertEqual(pins.get(name, hashed[name]), index, item)
            all_items.extend(shard_items)
        self.assertCountEqual(all_items, baseline)
        self.assertEqual(len(all_items), len(set(all_items)))

    def test_pinned_xdist_workers_collect_identical_shards(self):
        for index in range(6):
            self.write(f"test/test_x_{index}.py", "def test_a(): pass\ndef test_b(): pass\n")
        pins = {}
        for index in range(0, 6, 2):
            name = f"test/test_x_{index}.py"
            pins[name] = file_shard(self.root / name, self.root, 2) % 2 + 1
        pin_file = self.write_pins("pins.txt", 2, pins)
        collected = []
        for index in (1, 2):
            self.assert_ok(
                self.run_pytest(
                    "-p",
                    "xdist.plugin",
                    "-n2",
                    "--file-shards=2",
                    f"--file-shard={index}",
                    f"--file-shard-pins={pin_file}",
                )
            )
            self.assertEqual(self.items("gw0"), self.items("gw1"))
            collected.extend(self.items("gw0"))
        self.assertEqual(len(collected), 12)
        self.assertEqual(len(set(collected)), 12)

    def test_malformed_pin_files_fail_instead_of_guessing_an_owner(self):
        self.write("test/test_ok.py", "def test_ok(): pass\n")
        cases = {
            "count mismatch": self.write_pins("count.txt", 3, {"test/test_ok.py": 1}),
            "no header": self.write("no-header.txt", "1 test/test_ok.py\n"),
            "bad header": self.write("bad-header.txt", "# shards: eight\n"),
            "owner out of range": self.write("range.txt", "# shards: 2\n3 test/test_ok.py\n"),
            "owner zero": self.write("zero.txt", "# shards: 2\n0 test/test_ok.py\n"),
            "no path": self.write("nopath.txt", "# shards: 2\n1\n"),
            "pinned twice": self.write(
                "twice.txt", "# shards: 2\n1 test/test_ok.py\n2 test/test_ok.py\n"
            ),
            "missing file": self.root / "absent.txt",
        }
        for label, path in cases.items():
            with self.subTest(label):
                result = self.run_pytest(
                    "--file-shards=2", "--file-shard=1", f"--file-shard-pins={path}"
                )
                self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        good = self.write_pins("good.txt", 2, {"test/test_ok.py": 1})
        result = self.run_pytest(f"--file-shard-pins={good}")
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)

    def test_committed_pin_file_matches_the_workflow_shard_count(self):
        workflow = load_yaml_file(ROOT / ".github/workflows/ci.yml")
        for job, name in (
            ("backend-test", "ci_file_shard_pins.txt"),
            ("backend-test-windows", "ci_file_shard_pins_windows.txt"),
        ):
            count = len(full_run_shards(workflow["jobs"][job]))
            pins = read_pins(ROOT / "scripts" / name, count)
            # The pins balance the shards only if every shard holds some of them.
            self.assertEqual(set(pins.values()), set(range(1, count + 1)), name)

    def test_pin_generator_reads_only_the_named_platforms_artifacts(self):
        run = self.root / "runs" / "a"
        for platform, module in (("linux", "test/test_lin.py"), ("windows", "test/test_win.py")):
            shard_dir = run / f"{platform}-pytest-progress-1"
            shard_dir.mkdir(parents=True)
            record = {"event": "phase_end", "module": module, "phase": "call", "elapsed": 5.0}
            (shard_dir / "gw0.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
            self.write(module, "def test_ok(): pass\n")
        out = self.root / "pins.txt"
        argv = [str(run), "--platform=windows", "--shards=2", "--pins=5"]
        self.assertEqual(ci_file_shard_pins.main(argv + [f"--out={out}", f"--root={self.root}"]), 0)
        self.assertEqual(set(read_pins(out, 2)), {"test/test_win.py"})

    def test_pin_generator_balances_measured_seconds_and_is_deterministic(self):
        runs = self.root / "runs"
        heavy = {f"test/test_heavy_{i}.py": 100.0 - i for i in range(10)}
        light = {f"test/test_light_{i}.py": 1.0 for i in range(40)}
        weights = {**heavy, **light}
        for run, factor in (("a", 1.0), ("b", 2.0), ("c", 1.0)):
            shard_dir = runs / run / "linux-pytest-progress-1"
            shard_dir.mkdir(parents=True)
            records = [{"event": "collection_end", "elapsed": 9.0}]
            for name, seconds in weights.items():
                for phase in ("setup", "call", "teardown"):
                    records.append(
                        {
                            "event": "phase_end",
                            "module": name,
                            "phase": phase,
                            "elapsed": seconds * factor / 3,
                        }
                    )
            # A record with no module (an unattributable test) is not a file.
            records.append({"event": "phase_end", "test": "dynamic", "elapsed": 99.0})
            (shard_dir / "gw0.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
            )
        for name in weights:
            self.write(name, "def test_ok(): pass\n")
        # Measured but since deleted: never pinned, however heavy it was.
        records = [
            {"event": "phase_end", "module": "test/test_gone.py", "phase": "call", "elapsed": 500.0}
        ]
        for run in "abc":
            with (runs / run / "linux-pytest-progress-1" / "gw0.jsonl").open("a") as stream:
                stream.write("".join(json.dumps(r) + "\n" for r in records))
        out = self.root / "pins.txt"
        argv = [str(runs / run) for run in "abc"]
        argv += ["--shards=4", "--pins=10", f"--out={out}", f"--root={self.root}"]
        self.assertEqual(ci_file_shard_pins.main(argv), 0)
        first = out.read_text(encoding="utf-8")
        self.assertEqual(ci_file_shard_pins.main(argv), 0)
        self.assertEqual(out.read_text(encoding="utf-8"), first)
        pins = read_pins(out, 4)
        self.assertEqual(set(pins), set(heavy))
        self.assertNotIn("test/test_gone.py", pins)
        pinned = [0.0] * 4
        hashed = [0.0] * 4
        for name, seconds in weights.items():
            pinned[pins.get(name, hash_shard(name, 4)) - 1] += seconds
            hashed[hash_shard(name, 4) - 1] += seconds
        self.assertLess(max(pinned) - min(pinned), max(hashed) - min(hashed))
        self.assertLessEqual(max(pinned) - min(pinned), 100.0)

    def test_pin_generator_every_file_plans_each_measured_file_and_evens_the_rest(self):
        runs = self.root / "runs"
        # The names are chosen by hash: every light file's hash owner is shard 1,
        # so a plan that stops at the two heavy files cannot even the shards.
        light = [
            n for n in (f"test/test_light_{i}.py" for i in range(200)) if hash_shard(n, 2) == 1
        ]
        light = light[:30]
        weights = {"test/test_heavy_0.py": 100.0, "test/test_heavy_1.py": 100.0}
        weights.update(dict.fromkeys(light, 10.0))
        # Measured in one run of three: its median share is zero, so it has no weight.
        unweighted = "test/test_new.py"
        for run in "abc":
            shard_dir = runs / run / "linux-pytest-progress-1"
            shard_dir.mkdir(parents=True)
            seconds = {**weights, unweighted: 50.0} if run == "c" else weights
            records = [
                {"event": "phase_end", "module": name, "phase": "call", "elapsed": value}
                for name, value in seconds.items()
            ]
            (shard_dir / "gw0.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
            )
        for name in (*weights, unweighted):
            self.write(name, "def test_ok(): pass\n")
        out = self.root / "pins.txt"
        argv = [str(runs / run) for run in "abc"]
        argv += ["--shards=2", "--pins=2", f"--out={out}", f"--root={self.root}"]

        def spread() -> float:
            pins = read_pins(out, 2)
            load = [0.0, 0.0]
            for name, seconds in weights.items():
                load[pins.get(name, hash_shard(name, 2)) - 1] += seconds
            return abs(load[0] - load[1])

        self.assertEqual(ci_file_shard_pins.main(argv), 0)
        self.assertEqual(set(read_pins(out, 2)), {"test/test_heavy_0.py", "test/test_heavy_1.py"})
        self.assertEqual(spread(), 100.0)
        self.assertEqual(ci_file_shard_pins.main(argv + ["--every-file"]), 0)
        # Every weighted file is planned; the unweighted one keeps its hash shard.
        self.assertEqual(set(read_pins(out, 2)), set(weights))
        self.assertEqual(spread(), 0.0)

    def write_weights(self, name, seconds):
        return self.write(name, "".join(f"{value} {path}\n" for path, value in seconds.items()))

    def random_case(self, seed):
        """A targets set, a weights table and a shard count, the same for a given seed."""
        rng = random.Random(seed)
        count = rng.randint(1, 12)
        names = [f"test/d{rng.randint(0, 3)}/test_{i}.py" for i in range(rng.randint(0, 60))]
        weights = {}
        for name in names:
            roll = rng.random()
            if roll < 0.2:
                continue  # never measured
            # Zero, a run of equal weights, and a few files far heavier than the rest.
            weights[name] = 0 if roll < 0.3 else 1000 if roll < 0.5 else rng.randint(1, 10**6)
        for extra in range(rng.randint(0, 20)):
            weights[f"test/unlisted/test_{extra}.py"] = rng.randint(0, 10**6)
        return rng, count, names, weights

    def test_balance_gives_each_target_one_shard_within_the_longest_first_bound(self):
        for seed in range(300):
            with self.subTest(seed=seed):
                rng, count, names, weights = self.random_case(seed)
                owners = balance(names, weights, count)
                self.assertEqual(set(owners), set(names))
                self.assertLessEqual(set(owners.values()), set(range(1, count + 1)))
                default = statistics.median_low(weights.values()) if weights else 0
                weigh = {name: weights.get(name, default) for name in names}
                load = [0] * (count + 1)
                for name, shard in owners.items():
                    load[shard] += weigh[name]
                # Longest-first never leaves the slowest shard further above the
                # mean than one file: max <= total/m + (1 - 1/m) * heaviest.
                heaviest = max(weigh.values(), default=0)
                self.assertLessEqual(max(load) * count, sum(load) + (count - 1) * heaviest)
                # The `count` heaviest targets (ties by path) each open a shard.
                first = sorted(names, key=lambda name: (-weigh[name], name))[:count]
                self.assertEqual(len({owners[name] for name in first}), len(first))
                # Order and repeats in the list do not matter, only the set.
                shuffled = names + rng.sample(names, len(names) // 2)
                rng.shuffle(shuffled)
                self.assertEqual(balance(shuffled, weights, count), owners)
                # An unmeasured target is placed exactly as one weighing the median.
                self.assertEqual(balance(names, {**weights, **weigh}, count), owners)

    def test_balance_spreads_targets_evenly_when_no_weight_tells_them_apart(self):
        names = [f"test/test_new_{i}.py" for i in range(37)]
        tables = {
            "no weights at all": {},
            "none of the targets measured": {"test/test_other.py": 4000, "test/test_b.py": 9},
            "every target weighs nothing": dict.fromkeys(names, 0),
            "every target weighs the same": dict.fromkeys(names, 250),
        }
        for label, weights in tables.items():
            for count in (1, 2, 5, 8, 40):
                with self.subTest(label, count=count):
                    owners = balance(names, weights, count)
                    sizes = [list(owners.values()).count(s) for s in range(1, count + 1)]
                    self.assertLessEqual(max(sizes) - min(sizes), 1)

    def test_every_shard_index_and_path_flavour_computes_the_same_target_owners(self):
        for seed in range(40):
            rng, count, names, weights = self.random_case(seed)
            expected = balance(names, weights, count)
            pins = {name: rng.randint(1, count) for name in names}
            for root in (PurePosixPath("/checkout"), PureWindowsPath("C:/different checkout")):
                for index in range(1, count + 1):
                    plugin = FileShards(
                        root, count, index, pins, [root / name for name in names], weights
                    )
                    owners = {p.relative_to(root).as_posix(): s for p, s in plugin.balanced.items()}
                    self.assertEqual(owners, expected, (seed, root, index))
        # Windows spells a listed path either way; both name the one weighted file.
        root = PureWindowsPath("C:/checkout")
        weights = {"test/sub/test_heavy.py": 9000, "test/sub/test_light.py": 1}
        spelled = [root / "test\\sub\\test_heavy.py", root / "test/sub/test_light.py"]
        plugin = FileShards(root, 2, 1, None, [*spelled, root / "test/sub/test_heavy.py"], weights)
        self.assertEqual(len(plugin.balanced), 2)
        self.assertIn("2 targets placed by measured time", plugin.pytest_report_header())
        self.assertEqual(plugin.balanced[root / "test/sub/test_heavy.py"], 1)
        self.assertEqual(plugin.balanced[root / "test/sub/test_light.py"], 2)
        with self.assertRaises(pytest.UsageError):
            FileShards(root, 2, 1, None, [PureWindowsPath("D:/elsewhere/test_x.py")], weights)

    def test_shard_indices_split_a_target_list_with_no_gap_and_no_file_owned_twice(self):
        root = PurePosixPath("/checkout")
        plans = (
            (DEFAULT_WEIGHTS["linux"], "ci_file_shard_pins.txt"),
            (DEFAULT_WEIGHTS["windows"], "ci_file_shard_pins_windows.txt"),
        )
        for weights_path, pin_name in plans:
            weights = read_weights(weights_path)
            pins = read_pins(ROOT / "scripts" / pin_name, 8)
            measured = sorted(weights)
            pinned = sorted(pins)
            for seed, size in enumerate((1, 1, 2, 3, 5, 7, 8, 9, 16, 50, 200, 800) * 3):
                rng = random.Random(seed)
                # Measured files, pinned ones, and files no run has measured.
                chosen = rng.sample(measured, min(size, len(measured)))
                chosen += rng.sample(pinned, rng.randint(0, min(size, len(pinned))))
                chosen += [f"test/unmeasured/test_{rng.randint(0, 10**6)}.py" for _ in range(size)]
                names = set(rng.sample(chosen, size))
                listed = sorted(names) + rng.sample(sorted(names), (size + 1) // 2)
                rng.shuffle(listed)
                with self.subTest(weights=weights_path.name, seed=seed, size=size):
                    owned = []
                    digests = set()
                    for index in range(1, 9):
                        plugin = FileShards(
                            root, 8, index, pins, [root / name for name in listed], weights
                        )
                        digests.add(plugin.digest)
                        owned.append({n for n in names if plugin.owner(root / n) == index})
                    self.assertEqual(set().union(*owned), names)
                    self.assertEqual(sum(len(part) for part in owned), len(names))
                    self.assertEqual(digests, {targets_digest(names)})
                    if size <= 8:
                        # More shards than targets: no shard holds two while one is empty.
                        self.assertLessEqual(max(len(part) for part in owned), 1)

    def test_no_targets_list_leaves_every_file_on_its_pin_or_hash_shard(self):
        rng = random.Random(7)
        names = [f"test/d{i % 5}/test_{i}.py" for i in range(200)]
        pins = {name: rng.randint(1, 8) for name in names[::3]}
        for index in range(1, 9):
            plugin = FileShards(self.root, 8, index, pins)
            self.assertIsNone(plugin.balanced)
            self.assertIsNone(plugin.keep)
            self.assertEqual(plugin.pins, pins)
            self.assertNotIn("measured time", plugin.pytest_report_header())
        for name in names:
            owner = file_shard(self.root / name, self.root, 8, pins)
            self.assertEqual(owner, pins.get(name, hash_shard(name, 8)))

    def seed_targets(self):
        """Six files whose hash and pins put the two heavy ones on ONE shard of three."""
        owner = hash_shard("test/test_heavy_a.py", 3)
        twin = next(
            f"test/test_heavy_b{i}.py"
            for i in range(100)
            if hash_shard(f"test/test_heavy_b{i}.py", 3) == owner
        )
        seconds = {"test/test_heavy_a.py": 900.0, twin: 850.5, "test/test_mid.py": 40}
        seconds.update({f"apps/demo/test_light_{i}.py": 1.25 for i in range(2)})
        names = [*seconds, "test/nested/test_unmeasured.py"]
        for name in names:
            self.write(name, "def test_a(): pass\ndef test_b(): pass\n")
        self.write("test/test_unlisted.py", "raise RuntimeError('not a target')\n")
        # The list repeats a line and holds a blank; neither may change the result.
        targets = self.write("targets.txt", "\n".join([*names, "", names[0]]) + "\n")
        weights = self.write_weights("weights.txt", {**seconds, "test/test_deleted.py": 5})
        return names, twin, targets, weights

    def test_owner_follows_the_placement_for_targets_and_pin_or_hash_otherwise(self):
        names, twin, _targets, weights_file = self.seed_targets()
        weights = read_weights(weights_file)
        expected = balance(names, weights, 3)
        self.assertNotEqual(expected["test/test_heavy_a.py"], expected[twin])
        # Pins belong to the full suite: one that names a target does not move it.
        pins = {**dict.fromkeys(names, 1), "test/test_unlisted.py": 2}
        targets = [self.root / name for name in names]
        lines = set()
        for index in (1, 2, 3):
            plugin = FileShards(self.root, 3, index, pins, targets, weights)
            for name in names:
                self.assertEqual(plugin.owner(self.root / name), expected[name], name)
            # Not a target (reachable only if the skip is lifted): its pin, else its hash.
            self.assertEqual(plugin.owner(self.root / "test/test_unlisted.py"), 2)
            other = self.root / "test/test_elsewhere.py"
            self.assertEqual(plugin.owner(other), hash_shard("test/test_elsewhere.py", 3))
            owned = sum(owner == index for owner in expected.values())
            line = plugin.targets_line()
            self.assertIn(f"shard {index}/3 owns {owned}", line)
            lines.add(line.split(";")[0])
        # Every shard reports one list: the same count and the same digest.
        self.assertEqual(lines, {f"file-shard targets: 6 file(s), sha256 {targets_digest(names)}"})
        self.assertIsNone(FileShards(self.root, 3, 1, pins).targets_line())

    def test_targets_digest_names_the_set_and_nothing_else(self):
        for seed in range(60):
            rng, _count, names, _weights = self.random_case(seed)
            digest = targets_digest(names)
            shuffled = names + names[:3]
            rng.shuffle(shuffled)
            self.assertEqual(targets_digest(shuffled), digest)
            self.assertNotEqual(targets_digest([*names, "test/test_one_more.py"]), digest)
            if names:
                self.assertNotEqual(targets_digest(names[1:]), digest)
            for root in (PurePosixPath("/checkout"), PureWindowsPath("C:/other checkout")):
                plugin = FileShards(root, 4, 2, None, [root / name for name in names], {})
                self.assertEqual(plugin.digest, digest)
        # The documented shell spelling: sorted unique lines, each newline-ended.
        text = "test/a.py\ntest/b.py\n".encode()
        self.assertEqual(
            targets_digest(["test/b.py", "test/a.py"]), hashlib.sha256(text).hexdigest()
        )

    def test_a_file_wanted_in_part_weighs_its_share_and_leaves_out_the_listed_tests(self):
        names = ["test/test_a.py", "test/test_b.py", "test/test_c.py"]
        weights = {"test/test_a.py": 1000, "test/test_b.py": 600, "test/test_c.py": 300}
        entry = {"share": 0.1, "skip": ["test_x", "test_y[one]"]}
        parts = parse_skips(json.dumps({"test/test_a.py": entry}))
        # Whole, the first file has a shard to itself; a tenth of it goes with the third.
        self.assertEqual(balance(names, weights, 2), dict(zip(names, (1, 2, 2))))
        self.assertEqual(balance(names, weights, 2, parts), dict(zip(names, (2, 1, 2))))
        self.assertEqual(parts["test/test_a.py"].skip, {"test_x", "test_y[one]"})
        # The digest names what is left out too, in any order.
        digest = targets_digest(names, parts)
        self.assertNotEqual(digest, targets_digest(names))
        other = {**entry, "skip": entry["skip"][::-1]}
        again = parse_skips(json.dumps({"test/test_a.py": other}))
        self.assertEqual(targets_digest(names[::-1], again), digest)
        for changed in ({**entry, "skip": entry["skip"][1:]}, {**entry, "share": 0.2}):
            differs = parse_skips(json.dumps({"test/test_a.py": changed}))
            self.assertNotEqual(targets_digest(names, differs), digest)
        for bad in (
            [],
            {"test/test_a.py": []},
            {"test/test_a.py": {"share": 0.5}},
            {"test/test_a.py": {"share": 0.5, "skip": "test_x"}},
            {"test/test_a.py": {"share": 0.5, "skip": [1]}},
            {"test/test_a.py": {"share": 2, "skip": []}},
            {"test/test_a.py": {"share": "all", "skip": []}},
        ):
            with self.assertRaises((ValueError, TypeError, KeyError, AttributeError)):
                parse_skips(json.dumps(bad))

    # One interpreter child runs every scenario below in-process, and the group
    # keeps it on one worker beside no other child of this test.
    @pytest.mark.xdist_group(name="ci_file_shards_targets_child")
    def test_real_collection_obeys_the_placement_and_refuses_what_it_cannot_trust(self):
        names, twin, targets, weights = self.seed_targets()
        digest = targets_digest(names)
        measured = read_weights(weights)
        expected = balance(names, measured, 3)
        by_default = balance(names, read_weights(default_weights_path()), 3)
        # With no targets list the weights place every file they list; the rest hash.
        planned = balance(measured, measured, 3)
        self.assertNotEqual(planned["test/test_heavy_a.py"], planned[twin])
        self.write("test/test_ok.py", "def test_ok(): pass\n")
        collected = [*names, "test/test_ok.py"]
        one = self.write("one.txt", "test/test_ok.py\n")
        pins = self.write_pins("pins.txt", 3, dict.fromkeys(names, 1))
        bad_weights = {
            "negative": self.write("negative.txt", "-1 test/test_ok.py\n"),
            "not a number": self.write("word.txt", "heavy test/test_ok.py\n"),
            "not finite": self.write("inf.txt", "inf test/test_ok.py\n"),
            "nan": self.write("nan.txt", "nan test/test_ok.py\n"),
            "no path": self.write("nopath.txt", "12.5\n"),
            "weighted twice": self.write("twice.txt", "1 test/test_ok.py\n2 test/test_ok.py\n"),
            "missing file": self.root / "absent.txt",
        }
        good = self.write("good.txt", "# a comment\n\n0 test/test_ok.py\n")
        self.assertEqual(read_weights(good), {"test/test_ok.py": 0})
        blank = self.write("blank.txt", "\n\n")
        # Without targets the whole suite is collected, so the not-a-target tripwire is ignored.
        unlisted = "--ignore=test/test_unlisted.py"
        scenarios = {"unsharded": [unlisted]}
        for index in (1, 2, 3):
            shard = ["--file-shards=3", f"--file-shard={index}", f"--file-shard-targets={targets}"]
            scenarios[f"weights {index}"] = [*shard, f"--file-shard-weights={weights}"]
            scenarios[f"pinned {index}"] = [
                *scenarios[f"weights {index}"],
                f"--file-shard-pins={pins}",
            ]
            scenarios[f"default {index}"] = shard
            scenarios[f"digest {index}"] = [*shard, f"--file-shard-targets-sha256={digest.upper()}"]
            scenarios[f"no targets {index}"] = [
                *shard[:2],
                f"--file-shard-weights={weights}",
                unlisted,
            ]
        # Of one target only some tests are wanted; the digest then covers that too.
        heavy = "test/test_heavy_a.py"
        wanted = {heavy: {"share": 0.01, "skip": ["test_b"]}}
        skips = self.write("skips.json", json.dumps(wanted))
        parts = parse_skips(json.dumps(wanted))
        in_part = balance(names, measured, 3, parts)
        self.assertNotEqual(in_part, expected)
        for index in (1, 2, 3):
            scenarios[f"in part {index}"] = [
                *scenarios[f"weights {index}"],
                f"--file-shard-skips={skips}",
                f"--file-shard-targets-sha256={targets_digest(names, parts)}",
            ]
        scenarios["refused: whole files, a digest of parts"] = [
            *scenarios["weights 1"],
            f"--file-shard-targets-sha256={targets_digest(names, parts)}",
        ]
        scenarios["refused: parts, a digest of whole files"] = [
            *scenarios["digest 1"],
            f"--file-shard-skips={skips}",
        ]
        scenarios["refused: parts, no targets"] = [
            *scenarios["no targets 1"],
            f"--file-shard-skips={skips}",
        ]
        for label, text in (
            ("of no target", '{"test/test_ok.py": {"share": 1, "skip": []}}'),
            ("not JSON", "test_b"),
        ):
            path = self.write(f"{label}.json", text)
            scenarios[f"refused: parts {label}"] = [
                *scenarios["weights 1"],
                f"--file-shard-skips={path}",
            ]
        # Weights alone already decide every measured owner; a pin file as well is ambiguous.
        scenarios["refused: weights and pins"] = [
            *scenarios["no targets 1"],
            f"--file-shard-pins={pins}",
        ]
        shard = ["--file-shards=2", "--file-shard=1"]
        for label, path in bad_weights.items():
            scenarios[f"refused: {label}"] = [
                *shard,
                f"--file-shard-targets={one}",
                f"--file-shard-weights={path}",
            ]
        # A shard handed another list than the run expects stops before collecting.
        scenarios["refused: another list"] = [
            *shard,
            f"--file-shard-targets={one}",
            f"--file-shard-targets-sha256={digest}",
        ]
        # A digest describes a targets list; without one it is a mistake.
        scenarios["refused: digest, no targets"] = [*shard, f"--file-shard-targets-sha256={digest}"]
        scenarios["refused: weights, no shards"] = [f"--file-shard-weights={good}"]
        scenarios["refused: digest, no shards"] = [f"--file-shard-targets-sha256={digest}"]
        # A list of blank lines selects nothing: pytest's "no tests" exit, never the suite.
        scenarios["blank"] = [*shard, f"--file-shard-targets={blank}"]
        driver = self.write("driver.py", _COLLECT_DRIVER)
        plan = self.write("plan.json", json.dumps(scenarios))
        out = self.root / "collected.json"
        self.assert_ok(self.run_python(str(driver), str(plan), str(out)))
        got = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(set(got), set(scenarios))

        def files(label):
            self.assertEqual(got[label]["rc"], 0, label)
            return {item.split("::")[0] for item in got[label]["items"]}

        seen = []
        spread = []
        partly = []
        for index in (1, 2, 3):
            self.assertEqual(
                files(f"in part {index}"), {n for n, owner in in_part.items() if owner == index}
            )
            partly.extend(got[f"in part {index}"]["items"])
            owned = {name for name, owner in expected.items() if owner == index}
            self.assertEqual(files(f"weights {index}"), owned)
            self.assertEqual(got[f"pinned {index}"], got[f"weights {index}"])
            self.assertEqual(
                files(f"default {index}"), {n for n, owner in by_default.items() if owner == index}
            )
            self.assertEqual(got[f"digest {index}"], got[f"default {index}"])
            seen.extend(got[f"weights {index}"]["items"])
            owned = {n for n in collected if planned.get(n, hash_shard(n, 3)) == index}
            self.assertEqual(files(f"no targets {index}"), owned)
            spread.extend(got[f"no targets {index}"]["items"])
        self.assertCountEqual(seen, [f"{name}::test_{t}" for name in names for t in "ab"])
        self.assertCountEqual(partly, set(seen) - {f"{heavy}::test_b"})
        self.assertEqual(got["unsharded"]["rc"], 0)
        self.assertCountEqual(spread, got["unsharded"]["items"])
        self.assertEqual(len(spread), 2 * len(names) + 1)
        for label in scenarios:
            if label.startswith("refused"):
                self.assertEqual(got[label], {"rc": 4, "items": []}, label)
        self.assertEqual(got["blank"], {"rc": 5, "items": []})

    def test_committed_weights_files_parse_for_both_platforms(self):
        self.assertEqual(default_weights_path("win32"), DEFAULT_WEIGHTS["windows"])
        for platform in ("linux", "darwin"):
            self.assertEqual(default_weights_path(platform), DEFAULT_WEIGHTS["linux"])
        for path in DEFAULT_WEIGHTS.values():
            weights = read_weights(path)
            self.assertTrue(weights, path)
            self.assertGreater(statistics.median_low(weights.values()), 0, path)

    def test_pin_generator_writes_the_weights_it_measured_and_only_where_asked(self):
        seconds = {"test/test_heavy.py": 120.0, "test/test_light.py": 0.75}
        # Measured in one run of three (no weight), and too brief to round to any time.
        unweighted = {"test/test_new.py": 50.0, "test/test_instant.py": 0.0001}
        runs = self.root / "runs"
        for run in "abc":
            shard_dir = runs / run / "linux-pytest-progress-1"
            shard_dir.mkdir(parents=True)
            measured = {**seconds, "test/test_instant.py": 0.0001}
            if run == "c":
                measured["test/test_new.py"] = 50.0
            records = [
                {"event": "phase_end", "module": name, "phase": "call", "elapsed": value}
                for name, value in measured.items()
            ]
            (shard_dir / "gw0.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
            )
        for name in (*seconds, *unweighted):
            self.write(name, "def test_ok(): pass\n")
        out = self.root / "pins.txt"
        weights_out = self.root / "weights.txt"
        argv = [str(runs / run) for run in "abc"]
        argv += ["--shards=2", f"--out={out}", f"--root={self.root}"]
        committed = {path: path.read_bytes() for path in DEFAULT_WEIGHTS.values()}
        # A trial plan (--out) leaves the checked-in weights alone.
        self.assertEqual(ci_file_shard_pins.main(argv), 0)
        self.assertFalse(weights_out.exists())
        for path, content in committed.items():
            self.assertEqual(path.read_bytes(), content, path)
        self.assertEqual(ci_file_shard_pins.main(argv + [f"--weights-out={weights_out}"]), 0)
        first = weights_out.read_bytes()
        weights = read_weights(weights_out)
        self.assertEqual(set(weights), set(seconds))
        for name, value in seconds.items():
            # Each run's total differs by the file measured once, so allow the rescale.
            self.assertAlmostEqual(weights[name] / 1000, value, delta=value * 0.01)
        self.assertEqual(ci_file_shard_pins.main(argv + [f"--weights-out={weights_out}"]), 0)
        self.assertEqual(weights_out.read_bytes(), first)
        # What the generator wrote is what places a targets list.
        owners = balance([*seconds, *unweighted], weights, 2)
        self.assertNotEqual(owners["test/test_heavy.py"], owners["test/test_light.py"])

    def test_reduced_backend_scope_timeout_accounts_for_windows(self):
        self.assertEqual(
            _backend_scope_timeout_seconds(windows=False), _LINUX_BACKEND_SCOPE_TIMEOUT_SECONDS
        )
        self.assertEqual(
            _backend_scope_timeout_seconds(windows=True), _WINDOWS_BACKEND_SCOPE_TIMEOUT_SECONDS
        )

    def test_reduced_backend_scope_populates_every_ci_shard(self):
        timeout = _backend_scope_timeout_seconds(windows=os.name == "nt")
        result = self.run_python(
            str(ROOT / "scripts/ci-surface-tests.py"), "--surface", "backend", timeout=timeout
        )
        self.assert_ok(result)
        files = result.stdout.splitlines()
        self.assertTrue(files)
        self.assertEqual(len(files), len(set(files)))
        workflow = load_yaml_file(ROOT / ".github/workflows/ci.yml")
        count = len(full_run_shards(workflow["jobs"]["backend-test"]))
        buckets = {shard: [] for shard in range(1, count + 1)}
        # The list reaches pytest as --file-shard-targets, placed by measured time.
        owners = balance(files, read_weights(default_weights_path()), count)
        for name in files:
            self.assertTrue((ROOT / name).is_file(), name)
            buckets[owners[name]].append(name)
        for shard, bucket in buckets.items():
            self.assertTrue(bucket, f"reduced backend shard {shard}/{count} is empty")
        self.assertCountEqual([name for bucket in buckets.values() for name in bucket], files)

    def test_unassigned_file_is_not_imported_even_as_an_explicit_target(self):
        good = self.write("test/test_good.py", "def test_ok(): pass\n")
        owner = file_shard(good, self.root, 2)
        bad = next(
            self.root / f"test/test_bad_{i}.py"
            for i in range(100)
            if file_shard(self.root / f"test/test_bad_{i}.py", self.root, 2) != owner
        )
        self.write(bad.relative_to(self.root), "raise RuntimeError('poison import')\n")
        args = ("--file-shards=2", f"--file-shard={owner}")
        self.assert_ok(self.run_pytest(*args))
        self.assert_ok(self.run_pytest(*args, str(good), str(bad)))
        # Negative control: removing the shard filter exposes the import failure.
        result = self.run_pytest(str(good), str(bad))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("poison import", result.stdout)

    def test_xdist_workers_collect_identical_shards_and_keep_loadgroup(self):
        self.seed_suite()
        result = self.run_pytest(
            "-p", "xdist.plugin", "-n2", "--dist=loadgroup", "--file-shards=3", "--file-shard=2"
        )
        self.assert_ok(result)
        self.assertEqual(self.items("gw0"), self.items("gw1"))
        self.assertTrue(self.items("gw0"))
        for item in self.items("gw0"):
            self.assertEqual(file_shard(self.root / item.split("::")[0], self.root, 3), 2)

    def check_import_time_metric_guard(self, *worker_args):
        import ast

        source = (ROOT / "conftest.py").read_text(encoding="utf-8")
        names = {
            "_metrics_provider_module",
            "_pin_telemetry_off_for_the_process",
            "pytest_make_collect_report",
        }
        hooks = "\n\n".join(
            ast.unparse(node)
            for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef) and node.name in names
        )
        # Execute the actual root guard, without unrelated host-floor fixtures.
        self.write(
            "conftest.py",
            "import contextlib, json, os, sys, pytest\n"
            f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "IMPORT_TIME_METRIC_EMITTERS = []\n"
            + hooks
            + "\n_pin_telemetry_off_for_the_process()\n"
            "def pytest_collection_finish(session):\n"
            "    from kiro_crew.metrics import provider\n"
            "    worker = getattr(session.config, 'workerinput', {}).get('workerid', 'main')\n"
            "    data = [IMPORT_TIME_METRIC_EMITTERS, provider._ever_built,\n"
            "            [i.nodeid for i in session.items]]\n"
            "    (session.config.rootpath / (worker + '.json')).write_text(\n"
            "        json.dumps(data), encoding='utf-8')\n",
        )
        guard = self.root / "test/test_host_isolation_floor.py"
        owner = file_shard(guard, self.root, 4)
        shard = owner % 4 + 1
        self.write(guard.relative_to(self.root), "raise AssertionError('guard shard imported')\n")
        targets = [
            self.root / f"test/test_emitter_{i}.py"
            for i in range(100)
            if file_shard(self.root / f"test/test_emitter_{i}.py", self.root, 4) == shard
        ][:2]
        self.assertEqual(len(targets), 2)
        clean = (
            "from kiro_crew.metrics import provider\n"
            "def test_runtime_emission():\n"
            "    assert not provider._ever_built\n"
            "    try:\n"
            "        provider.get_recorder()\n"
            "        assert provider._ever_built\n"
            "    finally:\n"
            "        provider.reset_for_testing()\n"
            "    assert not provider._ever_built\n"
        )
        args = (*worker_args, "--file-shards=4", f"--file-shard={shard}")
        for target in targets:
            self.write(target.relative_to(self.root), clean)
        self.assert_ok(self.run_pytest(*args))
        for target in targets:
            self.write(target.relative_to(self.root), clean + "provider.get_recorder()\n")
        result = self.run_pytest(*args)
        self.assertEqual(result.returncode, 1 if worker_args else 2, result.stdout + result.stderr)
        self.assertIn("Import-time metric emission", result.stdout)
        self.assertNotIn("INTERNALERROR", result.stdout)
        expected = sorted(t.relative_to(self.root).as_posix() for t in targets)
        for worker in (("gw0", "gw1") if worker_args else ("main",)):
            emitters, built, items = json.loads(
                (self.root / f"{worker}.json").read_text(encoding="utf-8")
            )
            self.assertEqual(sorted(emitters), expected)
            self.assertFalse(built, "each import must reset the recorder before the next module")
            self.assertFalse(any("test_host_isolation_floor.py" in item for item in items))

    def test_import_time_metric_fails_without_guard_file(self):
        self.check_import_time_metric_guard()

    def test_import_time_metric_fails_xdist_controller_without_guard_file(self):
        self.check_import_time_metric_guard("-p", "xdist.plugin", "-n2", "--dist=loadgroup")

    def test_reduced_scope_is_partitioned_without_expanding_to_other_roots(self):
        files = [self.write(f"test/test_{i}.py", "def test_ok(): pass\n") for i in range(12)]
        self.write("apps/test_outside.py", "raise RuntimeError('outside reduced scope')\n")
        baseline = [f"test/test_{i}.py::test_ok" for i in range(12)]
        actual = []
        for index in (1, 2):
            self.assert_ok(
                self.run_pytest("--file-shards=2", f"--file-shard={index}", *map(str, files))
            )
            actual.extend(self.items())
        self.assertCountEqual(actual, baseline)

    def test_targets_file_collects_only_listed_files_without_putting_them_on_argv(self):
        self.write("test/conftest.py", "import pytest\n@pytest.fixture\ndef seeded(): return 1\n")
        self.write("test/test_listed.py", "def test_ok(seeded): assert seeded == 1\n")
        self.write("test/nested/test_deep.py", "def test_ok(): pass\n")
        # Neither the sibling nor a directory holding no target may be imported.
        self.write("test/test_sibling.py", "raise RuntimeError('sibling imported')\n")
        self.write("apps/demo/conftest.py", "raise RuntimeError('untargeted directory walked')\n")
        targets = self.write("targets.txt", "\ntest/test_listed.py\ntest/nested/test_deep.py\n")
        args = ("--file-shards=1", "--file-shard=1", f"--file-shard-targets={targets}")
        result = self.run_pytest(*args)
        self.assert_ok(result)
        self.assertCountEqual(
            self.items(), ["test/test_listed.py::test_ok", "test/nested/test_deep.py::test_ok"]
        )
        self.assertNotIn("not collected here", result.stdout)
        # One that discovery passes over runs nowhere, and the summary says so.
        self.write("test/nested/conftest.py", "collect_ignore = ['test_deep.py']\n")
        result = self.run_pytest(*args)
        self.assert_ok(result)
        self.assertEqual(self.items(), ["test/test_listed.py::test_ok"])
        said = "file-shard targets not collected here: test/nested/test_deep.py"
        self.assertIn(said, result.stdout.splitlines())
        # A listed path that is not a file fails, as it did as an argument.
        missing = self.write("missing.txt", "test/test_listed.py\ntest/test_gone.py\n")
        result = self.run_pytest(*args[:2], f"--file-shard-targets={missing}")
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        # Without sharding the targets would silently widen to the whole suite.
        result = self.run_pytest(f"--file-shard-targets={targets}")
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)

    def test_custom_filename_pattern_norecursedirs_and_cli_ignore_survive(self):
        self.write(
            "pytest.ini",
            "[pytest]\ntestpaths = test apps\npython_files = check_*.py\nnorecursedirs = data\n",
        )
        self.write("test/check_ok.py", "def test_ok(): pass\n")
        for name in ("test/test_bad.py", "test/data/check_bad.py", "apps/check_bad.py"):
            self.write(name, "raise RuntimeError('excluded')\n")
        self.assert_ok(
            self.run_pytest("--file-shards=1", "--file-shard=1", "--ignore=apps/check_bad.py")
        )
        self.assertEqual(self.items(), ["test/check_ok.py::test_ok"])

    def test_disabled_plugin_preserves_explicit_node_ids_and_spaced_paths(self):
        target = self.write(
            "test/a space/test_ok.py", "def test_one(): pass\ndef test_two(): assert False\n"
        )
        self.assert_ok(self.run_pytest(str(target) + "::test_one"))
        self.assertEqual(self.items(), ["test/a space/test_ok.py::test_one"])
        self.assert_ok(
            self.run_pytest("--file-shards=1", "--file-shard=1", str(target) + "::test_one")
        )

    def test_invalid_and_empty_shards_fail_instead_of_running_the_full_suite(self):
        self.write("test/test_ok.py", "def test_ok(): pass\n")
        for args in (
            ("--file-shards=0", "--file-shard=1"),
            ("--file-shards=2", "--file-shard=0"),
            ("--file-shards=2", "--file-shard=3"),
            ("--file-shards=2",),
            ("--file-shard=1",),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.run_pytest(*args).returncode, 4)
        owner = file_shard(self.root / "test/test_ok.py", self.root, 2)
        result = self.run_pytest("--file-shards=2", f"--file-shard={3 - owner}")
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertEqual(self.items(), [])

    def test_owned_import_error_and_test_failure_still_fail(self):
        self.write("test/test_bad.py", "raise RuntimeError('owned import failed')\n")
        self.assertEqual(self.run_pytest("--file-shards=1", "--file-shard=1").returncode, 2)
        self.write("test/test_bad.py", "def test_bad(): assert False\n")
        self.assertEqual(self.run_pytest("--file-shards=1", "--file-shard=1").returncode, 1)

    def test_cannot_apply_item_splitting_on_top_of_file_splitting(self):
        result = self.run_pytest(
            "-p",
            "pytest_split.plugin",
            "--splits=2",
            "--group=1",
            "--file-shards=2",
            "--file-shard=1",
        )
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn("cannot be combined", result.stderr)

    def test_coverage_union_matches_the_unsharded_run(self):
        from coverage import CoverageData

        self.write(
            "logic.py",
            "def choose(value):\n"
            "    if value % 2:\n"
            "        return 'odd'\n"
            "    return 'even'\n",
        )
        self.write("pytest.ini", "[pytest]\ntestpaths = test apps\npythonpath = .\n")
        for i in range(12):
            expected = "odd" if i % 2 else "even"
            self.write(
                f"test/test_cov_{i}.py",
                f"from logic import choose\ndef test_value(): assert choose({i}) == {expected!r}\n",
            )
        args = ("-p", "pytest_cov.plugin", "--cov=logic", "--cov-branch", "--cov-report=")
        self.assert_ok(self.run_pytest(*args))
        (self.root / ".coverage").rename(self.root / "baseline.coverage")
        baseline = CoverageData(basename=str(self.root / "baseline.coverage"))
        baseline.read()
        staged = self.root / "shards"
        staged.mkdir()
        for index in (1, 2):
            self.assert_ok(self.run_pytest(*args, "--file-shards=2", f"--file-shard={index}"))
            (self.root / ".coverage").rename(staged / f".coverage.shard{index}")
        self.assertEqual(len(list(staged.iterdir())), 2)
        self.assert_ok(self.run_python("-m", "coverage", "combine", str(staged)))
        combined = CoverageData(basename=str(self.root / ".coverage"))
        combined.read()
        self.assertEqual(combined.measured_files(), baseline.measured_files())
        self.assertTrue(baseline.measured_files())
        for filename in baseline.measured_files():
            self.assertEqual(
                sorted(combined.arcs(filename)), sorted(baseline.arcs(filename)), filename
            )

    def test_source_directory_measures_exec_variants_without_import_priming(self):
        self.write("src/kiro_crew/__init__.py", "")
        self.write(
            "src/kiro_crew/builder.py",
            "def choose(value):\n    if value:\n        return 'yes'\n    return 'no'\n",
        )
        probe = (
            "import importlib, json, sys, types\n"
            "from pathlib import Path\n"
            "from coverage import Coverage\n"
            "sys.path.insert(0, str(Path('src').resolve()))\n"
            "path = Path('src/kiro_crew/builder.py').resolve()\n"
            "cov = Coverage(source=[sys.argv[1]], branch=True, config_file=False)\n"
            "cov.start()\n"
            "if sys.argv[2] == 'prime':\n"
            "    importlib.import_module('kiro_crew.builder')\n"
            "mod = types.ModuleType('smc_build_v1')\n"
            "mod.__file__ = str(path)\n"
            "exec(compile(path.read_text(encoding='utf-8'), str(path), 'exec'), mod.__dict__)\n"
            "assert [mod.choose(True), mod.choose(False)] == ['yes', 'no']\n"
            "cov.stop()\n"
            "print(json.dumps(sorted(cov.get_data().lines(str(path)) or [])))\n"
        )
        for source, priming, expected in (
            ("kiro_crew", "none", []),
            ("kiro_crew", "prime", [1, 2, 3, 4]),
            ("src/kiro_crew", "none", [1, 2, 3, 4]),
            ("src/kiro_crew", "prime", [1, 2, 3, 4]),
        ):
            with self.subTest(source=source, priming=priming):
                result = self.run_python("-c", probe, source, priming)
                self.assert_ok(result)
                self.assertEqual(json.loads(result.stdout), expected)

    def test_ci_coverage_union_includes_exec_variants(self):
        from coverage import CoverageData

        # Read CI's selectors so reverting the workflow fails on missing exec lines.
        workflow = load_yaml_file(ROOT / ".github/workflows/ci.yml")
        command = next(
            step["run"]
            for step in workflow["jobs"]["backend-test"]["steps"]
            if step.get("name", "").startswith("Run tests")
        )
        selectors = tuple(word for word in command.split() if word.startswith("--cov="))
        self.assertTrue(selectors)
        self.write("src/kiro_crew/__init__.py", "")
        code = "def choose(value):\n    if value:\n        return 'yes'\n    return 'no'\n"
        builder_name = "src/kiro_crew/crew_packaging/build.py"
        builder = self.write(builder_name, code)
        logic_name = "src/kiro_crew/logic.py"
        self.write(logic_name, code)
        outside_name = "src/kiro_crew/builtin_skills/standalone/probe.py"
        outside = self.write(outside_name, "VALUE = 7\n")
        self.write("pytest.ini", "[pytest]\ntestpaths = test apps\npythonpath = src\n")
        # Keep the real path aliases, relative-file setting and every omit pattern.
        self.write("setup.cfg", (ROOT / "setup.cfg").read_text(encoding="utf-8"))
        targets = []
        for shard in range(1, 5):
            name = next(
                f"test/test_exec_{i}.py"
                for i in range(100)
                if file_shard(self.root / f"test/test_exec_{i}.py", self.root, 4) == shard
            )
            targets.append(name + "::test_value")
            self.write(
                name,
                "import types\nfrom pathlib import Path\n"
                "from kiro_crew import logic\n"
                "def test_value():\n"
                f"    outside = Path({str(outside)!r})\n"
                "    script = types.ModuleType('standalone_script')\n"
                "    exec(compile(outside.read_text(encoding='utf-8'), str(outside), 'exec'), script.__dict__)\n"
                "    assert script.VALUE == 7\n"
                f"    path = Path({str(builder)!r})\n"
                "    text = path.read_text(encoding='utf-8')\n"
                "    for mutated in (False, True):\n"
                "        mod = types.ModuleType('smc_build_v' + str(mutated))\n"
                "        mod.__file__ = str(path)\n"
                "        variant = text.replace(\"'yes'\", \"'changed'\") if mutated else text\n"
                "        exec(compile(variant, str(path), 'exec'), mod.__dict__)\n"
                f"        value = {bool(shard % 2)!r}\n"
                "        expected = ('changed' if mutated else 'yes') if value else 'no'\n"
                "        assert mod.choose(value) == expected\n"
                "    assert logic.choose(value) == ('yes' if value else 'no')\n",
            )
        args = ("-p", "pytest_cov.plugin", *selectors, "--cov-branch", "--cov-report=")
        self.assert_ok(self.run_pytest(*args))
        self.assertCountEqual(self.items(), targets)
        (self.root / ".coverage").rename(self.root / "baseline.coverage")
        baseline = CoverageData(basename=str(self.root / "baseline.coverage"))
        baseline.read()
        # pytest-cov erases sibling .coverage.* files when the next run starts.
        # Keep staged artifacts outside that glob until every shard has finished.
        staged = self.root / "shards"
        staged.mkdir()
        actual = []
        for shard in range(1, 5):
            self.assert_ok(self.run_pytest(*args, "--file-shards=4", f"--file-shard={shard}"))
            actual.extend(self.items())
            (self.root / ".coverage").rename(staged / f".coverage.shard{shard}")
        self.assertCountEqual(actual, targets)
        self.assertEqual(len(actual), len(set(actual)))
        self.assertEqual(len(list(staged.iterdir())), 4)
        self.assert_ok(self.run_python("-m", "coverage", "combine", str(staged)))
        combined = CoverageData(basename=str(self.root / ".coverage"))
        combined.read()
        self.assertEqual(combined.measured_files(), baseline.measured_files())
        for filename in baseline.measured_files():
            self.assertEqual(
                sorted(combined.arcs(filename)), sorted(baseline.arcs(filename)), filename
            )
        self.assert_covered_sources(combined, (builder_name, logic_name))
        self.assertNotIn(
            outside_name, {key.replace("\\", "/") for key in combined.measured_files()}
        )

    def test_coverage_data_mixed_keys_preserve_presence_lines_arcs_and_uniqueness(self):
        from coverage import CoverageData

        builder = "src/kiro_crew/builder.py"
        logic = "src/kiro_crew/logic.py"
        # One combined data file can hold a POSIX key beside a native Windows one.
        data = CoverageData(no_disk=True)
        native_builder = str(PureWindowsPath(builder))
        arcs = [(-1, 1), (1, 2), (2, 3), (3, 4), (4, -1)]
        data.add_arcs({native_builder: arcs, logic: arcs})
        self.assert_covered_sources(data, (builder, logic))
        self.assertIsNone(data.lines(builder), "the API itself must still query exact keys")
        self.assertEqual(sorted(data.arcs(native_builder)), sorted(arcs))
        self.assertEqual(sorted(data.arcs(logic)), sorted(arcs))
        with self.assertRaises(AssertionError):
            self.assert_covered_sources(data, ("src/kiro_crew/missing.py",))
        data.add_arcs({builder: arcs})
        with self.assertRaisesRegex(AssertionError, "duplicate source identity"):
            self.assert_covered_sources(data, (builder, logic))

    def test_assignment_is_stable_across_checkout_roots_and_path_flavours(self):
        unix_root = PurePosixPath("/checkout")
        win_root = PureWindowsPath("C:/different checkout")
        for i in range(100):
            name = f"test/sub dir/test_{i}.py"
            self.assertEqual(
                file_shard(unix_root / name, unix_root, 8),
                file_shard(win_root / name, win_root, 8),
            )

    def test_workflow_only_changes_linux_and_windows_non_leaf_partitioning(self):
        workflow = load_yaml_file(ROOT / ".github/workflows/ci.yml")
        for name in ("backend-test", "backend-test-windows"):
            job = workflow["jobs"][name]
            # Eight, unless a selected run says how many its tests are worth
            # (test_ci_test_selection_enforce.py).
            self.assertEqual(full_run_shards(job), list(range(1, 9)))
            self.assertIn("|| '[1, 2, 3, 4, 5, 6, 7, 8]')", job["strategy"]["matrix"]["group"])
            command = next(
                s["run"] for s in job["steps"] if s.get("name", "").startswith("Run tests")
            )
            self.assertIn("-p scripts.ci_file_shards", command)
            self.assertIn('--file-shards "$SHARD_COUNT" --file-shard ${{ matrix.group }}', command)
            self.assertNotIn("--splits", command)
            pins = (
                "ci_file_shard_pins.txt"
                if name == "backend-test"
                else "ci_file_shard_pins_windows.txt"
            )
            leaf = command.split('if [ "$LEAF" = "true" ]; then', 1)[1].split("exit 0", 1)[0]
            # Corpus gates are sharded; changed files are not (they repeat on every job).
            self.assertIn("ci_file_shards", leaf)
            self.assertIn("leaf changed files, pass", leaf)
            changed_loop = leaf.split("leaf changed files, pass", 1)[1]
            self.assertNotIn("ci_file_shards", changed_loop)
            self.assertIn('"${CHANGED[@]}"', leaf)
            # Subset lists reach pytest as a targets file, never as argv. The
            # `=` keeps the out-of-checkout path out of rootdir discovery.
            gates_run = leaf.split("leaf changed files, pass", 1)[0]
            self.assertIn('--file-shard-targets="$RUNNER_TEMP/leaf-gates.txt"', gates_run)
            reduced = command.rsplit('if [ "$REDUCED" = "true" ]; then', 1)[1]
            reduced = reduced.split("exit 0", 1)[0]
            self.assertIn('--file-shard-targets="$TARGETS_FILE"', reduced)
            self.assertNotIn("TARGETS[@]", reduced)
            # Pins are measured on the full suite and apply to it alone; the
            # leaf and reduced invocations keep pure hash ownership.
            self.assertEqual(command.count("--file-shard-pins"), 1)
            full = command.rsplit("exit 0", 1)[1]
            self.assertIn(f"--file-shard-pins scripts/{pins}", full)
            run_env = next(s for s in job["steps"] if s.get("name", "").startswith("Run tests"))[
                "env"
            ]
            self.assertEqual(run_env["REDUCED"], "${{ steps.scope.outputs.reduced }}")
            self.assertEqual(run_env["LEAF"], "${{ steps.scope.outputs.leaf }}")
            if name == "backend-test":
                self.assertEqual(run_env["LEAF_REPEAT"], "3")
                self.assertCountEqual(
                    [word for word in command.split() if word.startswith("--cov=")],
                    [
                        "--cov=kiro_crew",
                        "--cov=src/kiro_crew/crew_packaging",
                    ],
                )
            else:
                # Changed files run unsharded on all eight Windows shards; one
                # pass each keeps a heavy leaf diff inside the 60-minute job.
                self.assertEqual(run_env["LEAF_REPEAT"], "1")
                # The ~45 KB gate list would pass Windows' 32,767-character env
                # var limit and break every test that spawns a child.
                self.assertNotIn("LEAF_GATES", run_env)
                self.assertIn('done < "$GATES_FILE"', leaf)
                self.assertNotIn("--cov=", command)
                self.assertIn("--no-cov", command)
        # docs-contract-tests shards its selected readers the same way; its
        # invocation is pinned in test_fast_gate_barrier.py.
        for name, job in workflow["jobs"].items():
            if name not in ("backend-test", "backend-test-windows", "docs-contract-tests"):
                self.assertNotIn("ci_file_shards", json.dumps(job))

    def run_windows_scope(
        self,
        selector="printf 'test/test_a.py\\n'",
        timeout=_DEFAULT_SUBPROCESS_TIMEOUT_SECONDS,
        **env,
    ):
        """Execute backend-test-windows' "Select test scope" step; return (reduced, leaf)."""
        workflow = load_yaml_file(ROOT / ".github/workflows/ci.yml")
        step = next(
            s for s in workflow["jobs"]["backend-test-windows"]["steps"] if s.get("id") == "scope"
        )
        call = "python scripts/ci-surface-tests.py --surface backend --summary"
        self.assertEqual(step["run"].count(call), 1)
        out = self.root / "github-output"
        out.write_text("", encoding="utf-8")
        caps = {k: v for k, v in step["env"].items() if not v.startswith("${{")}
        inputs = {
            "EVENT": "pull_request",
            "WINDOWS_PATHS": "false",
            "ONLY_FRONTEND": "false",
            "LEAF_TESTS": "false",
            "LEAF_TARGETS": "",
            "LEAF_GATES": "",
            **env,
        }
        result = subprocess.run(
            # The shell flags Actions uses for `shell: bash`.
            [
                "bash",
                "--noprofile",
                "--norc",
                "-eo",
                "pipefail",
                "-c",
                step["run"].replace(call, selector),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            env={
                "PATH": os.environ.get("PATH", ""),
                "GITHUB_OUTPUT": str(out),
                "TARGETS_FILE": str(self.root / "targets.txt"),
                "GATES_FILE": str(self.root / "gates.txt"),
                **caps,
                **inputs,
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        outputs = dict(
            line.split("=", 1)
            for line in out.read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        return outputs.get("reduced"), outputs.get("leaf")

    # The step is OS-independent bash; on a Windows host `bash` on PATH can be the
    # WSL launcher (test/ai_review_workflows_helpers.py), so the Linux shards run it.
    @unittest.skipIf(os.name == "nt", "runs the workflow's bash; PATH bash may be WSL on Windows")
    def test_windows_scope_reduces_only_where_linux_does_and_no_windows_path_hit(self):
        leaf = {
            "LEAF_TESTS": "true",
            "LEAF_TARGETS": "test/test_a.py\ntest/test_gate.py\n",
            "LEAF_GATES": "test/test_gate.py\n",
        }
        frontend = {"ONLY_FRONTEND": "true"}
        # Frontend-only and leaf-only diffs take the reduced and leaf scopes.
        self.assertEqual(self.run_windows_scope(**frontend), ("true", None))
        self.assertEqual(self.run_windows_scope(**leaf), ("true", "true"))
        # A hit (or an absent) `windows` bucket keeps the full suite on both.
        for paths in ("true", ""):
            self.assertEqual(
                self.run_windows_scope(WINDOWS_PATHS=paths, **frontend), ("false", None)
            )
            self.assertEqual(self.run_windows_scope(WINDOWS_PATHS=paths, **leaf), ("false", None))
        # A push (main, release/**) always runs the full Windows suite.
        self.assertEqual(self.run_windows_scope(EVENT="push", **frontend), ("false", None))
        self.assertEqual(self.run_windows_scope(EVENT="push", **leaf), ("false", None))
        # A backend change, and `ci-full-run` (which forces only_frontend and
        # leaf_tests false in the `changes` job), run the full suite.
        self.assertEqual(self.run_windows_scope(), ("false", None))
        # Selector failure or empty output falls back to the full suite.
        self.assertEqual(self.run_windows_scope("false", **frontend), ("false", None))
        self.assertEqual(self.run_windows_scope("true", **frontend), ("false", None))
        # Empty leaf targets fall through to the frontend/backend decision.
        self.assertEqual(
            self.run_windows_scope(LEAF_TESTS="true", LEAF_TARGETS=" \n"), ("false", None)
        )
        # Leaf weight budget: past either cap the full suite runs instead.
        many = "".join(f"test/test_leaf_{i}.py\n" for i in range(41))
        self.assertEqual(
            self.run_windows_scope(LEAF_TESTS="true", LEAF_TARGETS=many), ("false", None)
        )
        heavy = sorted(read_pins(ROOT / "scripts/ci_file_shard_pins_windows.txt", 8))
        five = "".join(f"{name}\n" for name in heavy[:5])
        self.assertEqual(
            self.run_windows_scope(LEAF_TESTS="true", LEAF_TARGETS=five), ("false", None)
        )
        four = "".join(f"{name}\n" for name in heavy[:4])
        self.assertEqual(
            self.run_windows_scope(LEAF_TESTS="true", LEAF_TARGETS=four), ("true", "true")
        )
        # A file Windows never collects is dropped from the explicit changed list
        # (explicit paths bypass pytest_ignore_collect); none left runs full.
        listed = (ROOT / "test/windows-collect-ignore.txt").read_text(encoding="utf-8")
        ignored = next(n for n in (ln.split("#", 1)[0].strip() for ln in listed.splitlines()) if n)
        both = f"test/{ignored}\ntest/test_a.py\n"
        self.assertEqual(
            self.run_windows_scope(LEAF_TESTS="true", LEAF_TARGETS=both), ("true", "true")
        )
        kept = (self.root / "targets.txt").read_text(encoding="utf-8").split()
        self.assertEqual(kept, ["test/test_a.py"])
        self.assertEqual(
            self.run_windows_scope(LEAF_TESTS="true", LEAF_TARGETS=f"test/{ignored}\n"),
            ("false", None),
        )

    def test_full_run_and_push_leave_the_windows_scope_inputs_false(self):
        workflow = load_yaml_file(ROOT / ".github/workflows/ci.yml")
        changes = workflow["jobs"]["changes"]
        self.assertEqual(changes["outputs"]["windows_paths"], "${{ steps.filter.outputs.windows }}")
        steps = {s.get("id"): s for s in changes["steps"]}
        full_run = "${{ contains(github.event.pull_request.labels.*.name, 'ci-full-run') }}"
        for step_id in ("decide", "leaf"):
            self.assertEqual(steps[step_id]["env"]["FULL_RUN"], full_run)
        self.assertIn('[ "$FULL_RUN" != "true" ]', steps["decide"]["run"])
        self.assertIn('[ "$FULL_RUN" = "true" ] || [ -z "${BASE_SHA:-}" ]', steps["leaf"]["run"])
        windows = workflow["jobs"]["backend-test-windows"]
        scope = next(s for s in windows["steps"] if s.get("id") == "scope")
        self.assertEqual(
            scope["env"]["WINDOWS_PATHS"], "${{ needs.changes.outputs.windows_paths }}"
        )
        self.assertEqual(scope["env"]["EVENT"], "${{ github.event_name }}")


if __name__ == "__main__":
    unittest.main()
