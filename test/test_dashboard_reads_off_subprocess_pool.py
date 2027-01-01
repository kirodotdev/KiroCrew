"""Dashboard reads run on the discovery pool, never the subprocess pool.

Process-tree walks can hold every ``subprocess_executor()`` worker past their
callers' timeouts, so a quick dashboard read queued there waits behind them.
Each read named below must be handed to ``discovery_executor()``, and each
request path in ``_REQUEST_PATHS`` to the pool of its own it names.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import kiro_crew.executors as ex
from kiro_crew.dashboard.handlers.artifacts_parts import route_plumbing

_SRC = Path(__file__).resolve().parent.parent / "src" / "kiro_crew" / "dashboard"
DEADLINE_SECS = 10

_READS = [
    ("chat_folder_suggest.py", "_match_by_project_dir"),
    ("chat_folder_suggest.py", "_folder_sample_titles"),
    ("handlers/artifacts_parts/artifact_folders.py", "_list_serialized"),
    ("handlers/terminal.py", "_session_cwd"),
    ("handlers/terminal.py", "_session_title"),
    ("handlers/terminal.py", "_scan"),
]


def _executors_for(path: Path, fn_name: str) -> list[str]:
    """Name of the pool factory at every ``run_in_executor(pool(), fn, ...)``."""
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run_in_executor"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Name)
            and node.args[1].id == fn_name
        ):
            continue
        pool = node.args[0]
        if isinstance(pool, ast.Call) and isinstance(pool.func, ast.Name):
            found.append(pool.func.id)
        else:
            found.append(ast.dump(pool))
    return found


@pytest.mark.parametrize(("rel", "fn_name"), _READS)
def test_read_is_submitted_to_the_discovery_pool(rel: str, fn_name: str) -> None:
    pools = _executors_for(_SRC / rel, fn_name)
    assert pools, f"{rel}: no run_in_executor call submits {fn_name}"
    assert set(pools) == {"discovery_executor"}, f"{rel}: {fn_name} runs on {pools}"


#: Request-path coroutines, the pool each hands its blocking work to, and how many
#: ``run_in_executor`` calls each makes.
_REQUEST_PATHS = [
    ("token_auth_callers.py", "_verify_unix_peer", "peer_identity_executor", 2),
    ("agent_ipc.py", "_redeem", "peer_identity_executor", 1),
    ("agent_ipc.py", "agent_socket_gate", "peer_identity_executor", 2),
    ("handlers/artifacts_parts/route_plumbing.py", "_run_off_loop", "artifact_store_executor", 1),
    (
        "handlers/artifacts_parts/route_plumbing.py",
        "_resolve_folder_ref_off_loop",
        "artifact_store_executor",
        1,
    ),
    (
        "handlers/artifacts_parts/library_reads.py",
        "_chat_folder_session_names",
        "chat_list_pool_off_loop",
        1,
    ),
]


def _pools_in_coroutine(path: Path, coro_name: str) -> list[str]:
    """Pool factory named at every ``run_in_executor`` inside the coroutine *coro_name*."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    coro = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == coro_name
    )
    found: list[str] = []
    for node in ast.walk(coro):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run_in_executor"
            and node.args
        ):
            pool = node.args[0]
            if isinstance(pool, ast.Await):
                pool = pool.value
            if isinstance(pool, ast.Call) and isinstance(pool.func, ast.Name):
                found.append(pool.func.id)
            else:
                found.append(ast.dump(pool))
    return found


@pytest.mark.parametrize(("rel", "coro_name", "pool", "calls"), _REQUEST_PATHS)
def test_request_path_stays_off_the_subprocess_pool(
    rel: str, coro_name: str, pool: str, calls: int
) -> None:
    pools = _pools_in_coroutine(_SRC / rel, coro_name)
    assert pools == [pool] * calls, f"{rel}: {coro_name} runs on {pools}"


@contextlib.contextmanager
def _subprocess_pool_held(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Swap in a one-worker ``subprocess_executor()`` pool whose worker is busy."""
    release = threading.Event()
    started = threading.Event()
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(ex, "_subprocess_pool", pool)
    pool.submit(lambda: (started.set(), release.wait()))
    try:
        assert started.wait(DEADLINE_SECS)
        yield
    finally:
        release.set()
        pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_artifact_store_calls_answer_while_the_subprocess_pool_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(route_plumbing, "_resolve_folder_ref", lambda ref, **kw: ("folder-1", None))
    with _subprocess_pool_held(monkeypatch):
        calls = asyncio.ensure_future(
            asyncio.gather(
                route_plumbing._run_off_loop(lambda: "stored"),
                route_plumbing._resolve_folder_ref_off_loop("Docs", create_missing=False),
            )
        )
        done, _ = await asyncio.wait({calls}, timeout=DEADLINE_SECS)
        if calls not in done:
            calls.cancel()
        assert calls in done, "a store call waited for the held subprocess pool worker"
    assert calls.result() == ["stored", ("folder-1", None)]
