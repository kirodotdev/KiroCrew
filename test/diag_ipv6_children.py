"""DIAG, not for merge: measure the nested-collection crash of test_ci_ipv6_routing.

``test_real_collected_nodes_are_the_disjoint_fleet_and_hosted_union`` spawns its five
nested ``--collect-only`` runs from a ThreadPoolExecutor, and on Windows one of them
sometimes dies with an invalid std or capture handle. This runs the same five spawns
``DIAG_ITERATIONS`` times per variant and records every child that fails:

* ``A`` the spawn as the test makes it today (parallel, pipes, stdin inherited);
* ``B`` the same spawns one at a time;
* ``C`` parallel, with ``stdin=subprocess.DEVNULL``;
* ``D`` parallel, with stdout/stderr going to files instead of pipes.

Each child loads ``scripts.diag_child_probe``, which records its fds, std handles and
capture tmpfile at import, configure, sessionfinish, unconfigure and exit. Results go
to ``$DIAG_OUT/<variant>.json``; ``python test/diag_ipv6_children.py report <dir>``
prints the table. Without ``DIAG_OUT`` the JSON stays under the test's ``tmp_path``.
The tests never fail on a child failure: a failure is the data.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ITERATIONS = int(os.environ.get("DIAG_ITERATIONS", "40"))
#: Where the per-variant JSON goes; unset, it stays under the test's own tmp_path.
DIAG_OUT = os.environ.get("DIAG_OUT")


def _fd_info(fd):
    from scripts.diag_child_probe import _fd_info as info

    return info(fd)


def _jobs():
    from test_ci_ipv6_routing import TARGETS

    from scripts.ci_file_shards import file_shard

    owners = sorted({file_shard(ROOT / target, ROOT, 8) for target in TARGETS})
    return [
        (),
        ("-m", "not ipv6_required"),
        ("-m", "ipv6_required"),
        *(
            (
                "-p",
                "scripts.ci_file_shards",
                "--file-shards=8",
                f"--file-shard={owner}",
                "-m",
                "not ipv6_required",
            )
            for owner in owners
        ),
    ]


def _read_probe(path: Path):
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, ValueError) as exc:
        return [{"probe_read_err": repr(exc)}]


def _spawn(variant: str, root: Path, index: int, args: tuple) -> dict:
    from test_ci_ipv6_routing import _collect_argv, _env

    basetemp = root / "bt" / str(index)
    argv = _collect_argv(basetemp, *args)
    argv[4:4] = ["-p", "scripts.diag_child_probe"]  # after "-n0"
    probe = root / f"probe-{index}.jsonl"
    env = dict(_env(root), DIAG_CHILD_OUT=str(probe))
    common = dict(cwd=ROOT, env=env, timeout=120)  # flake-ok: diagnostic lost-run bound
    result: dict = {"args": list(args)}
    try:
        if variant == "D":
            out_path, err_path = root / f"out-{index}.txt", root / f"err-{index}.txt"
            with open(out_path, "wb") as out, open(err_path, "wb") as err:
                proc = subprocess.run(argv, stdout=out, stderr=err, **common)
            stdout = out_path.read_text(encoding="utf-8", errors="replace")
            stderr = err_path.read_text(encoding="utf-8", errors="replace")
        else:
            extra = {"stdin": subprocess.DEVNULL} if variant == "C" else {}
            proc = subprocess.run(
                argv, capture_output=True, text=True, encoding="utf-8", **common, **extra
            )
            stdout, stderr = proc.stdout, proc.stderr
        result["rc"] = proc.returncode
    except subprocess.TimeoutExpired as exc:
        result["rc"] = "timeout"
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
    nodes = [line for line in stdout.splitlines() if line.startswith("test/")]
    result.update(
        nodes=len(nodes),
        duplicates=len(nodes) - len(set(nodes)),
        stdout_len=len(stdout),
        stderr_len=len(stderr),
        stderr_tail=stderr[-1500:],
    )
    result["failed"] = result["rc"] != 0 or not nodes or result["duplicates"] != 0
    if result["failed"] or index == 0:
        result["probe"] = _read_probe(probe)
    return result


def _iteration(variant: str, root: Path, jobs) -> list[dict]:
    indexed = list(enumerate(jobs))
    if variant == "B":
        return [_spawn(variant, root, i, args) for i, args in indexed]
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(lambda item: _spawn(variant, root, *item), indexed))


@pytest.mark.timeout(3000)
@pytest.mark.parametrize("variant", ["A", "B", "C", "D"])
def test_diag_nested_collection(variant, tmp_path):
    jobs = _jobs()
    summary = {
        "variant": variant,
        "iterations": ITERATIONS,
        "children_per_iteration": len(jobs),
        "parent": {
            "fds": [_fd_info(fd) for fd in (0, 1, 2)],
            "run_kwargs": {
                "A": "capture_output=True, text=True, encoding=utf-8, timeout; stdin unset",
                "B": "as A, spawned one at a time",
                "C": "as A plus stdin=subprocess.DEVNULL",
                "D": "stdout/stderr = open files; stdin unset",
            }[variant],
            "close_fds": "default (True)",
        },
        "failures": [],
        "sample": None,
    }
    from test_ci_ipv6_routing import _env

    summary["parent"]["env_keys"] = sorted(_env(tmp_path))
    for iteration in range(ITERATIONS):
        root = tmp_path / f"it{iteration}"
        root.mkdir()
        results = _iteration(variant, root, jobs)
        if summary["sample"] is None:
            summary["sample"] = results[0]
        for result in results:
            if result["failed"]:
                summary["failures"].append(dict(result, iteration=iteration))
        shutil.rmtree(root, ignore_errors=True)
        # Written after every iteration, so a step timeout still leaves the data.
        summary["iterations"] = iteration + 1
        out = Path(DIAG_OUT) if DIAG_OUT else tmp_path / "diag-out"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{variant}.json").write_text(json.dumps(summary, indent=1, default=repr))


def _report(directory: Path) -> str:
    lines = [
        "| variant | iterations | child runs | failed children | exit codes / errors |",
        "|---|---|---|---|---|",
    ]
    details = []
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text())
        runs = data["iterations"] * data["children_per_iteration"]
        seen = sorted({str(f["rc"]) for f in data["failures"]})
        lines.append(
            f"| {data['variant']} | {data['iterations']} | {runs} | "
            f"{len(data['failures'])} | {', '.join(seen) or '-'} |"
        )
        for failure in data["failures"][:10]:
            details.append(
                f"### {data['variant']} it{failure['iteration']} {failure['args']} "
                f"rc={failure['rc']}\n```\n{json.dumps(failure, indent=1)[:6000]}\n```"
            )
        details.append(
            f"### {data['variant']} parent\n```\n{json.dumps(data['parent'], indent=1)}\n```"
        )
        if data.get("sample"):
            details.append(
                f"### {data['variant']} sample child\n```\n"
                f"{json.dumps(data['sample'], indent=1)[:6000]}\n```"
            )
    return "\n".join(lines + [""] + details)


if __name__ == "__main__" and sys.argv[1:2] == ["report"]:
    print(_report(Path(sys.argv[2])))
