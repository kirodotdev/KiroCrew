"""Pins on the shared MCP loop's switch seams: each off answer stays main's, each on
answer stays the runtime fabric's, and the fabric's hand copy of a main function is
told when main's function moves."""

from __future__ import annotations

import ast
import hashlib
import inspect

from kiro_crew import mcp_shared_dispatch

#: sha256 of main a0c32180523's ``_service_deferred`` without its docstring, its
#: blank and comment lines, and the fabric's one ``if fabric is not None:`` seam. In CI's
#: merge into main, main's function at that first parent is projected instead.
_MAINS_SERVICE_DEFERRED = "aa4aff859a3a74dcd4e322cbfa7120635f6071643fcb78bedaebaf4cd6b884c1"


def _service_deferred_without_the_seam(source: str) -> str:
    lines = source.splitlines()
    fn = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "_service_deferred"
    )
    dropped: set[int] = set()
    for stmt in fn.body:
        is_doc = isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
        is_seam = isinstance(stmt, ast.If) and ast.unparse(stmt.test) == "fabric is not None"
        if is_doc or is_seam:
            dropped.update(range(stmt.lineno, (stmt.end_lineno or stmt.lineno) + 1))
    kept = [
        lines[n - 1].rstrip()
        for n in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)
        if n not in dropped
    ]
    return "\n".join(line for line in kept if line.strip() and not line.strip().startswith("#"))


def test_mains_service_deferred_is_the_one_the_fabric_copied() -> None:
    """``LoopFabric.service_deferred`` is a hand copy of main's ``_service_deferred``
    for the fabric's on path. A change to main's function must reach the copy too."""
    from runtime_fabric_main_parent import main_file, main_parent, static_pin

    ours = _service_deferred_without_the_seam(inspect.getsource(mcp_shared_dispatch))
    digest = hashlib.sha256(ours.encode()).hexdigest()
    rev = main_parent()
    mains = static_pin(digest, _MAINS_SERVICE_DEFERRED, "_service_deferred sha256")
    if rev is not None:
        text = main_file(rev, "src/kiro_crew/mcp_shared_dispatch.py").decode("utf-8")
        mains = hashlib.sha256(_service_deferred_without_the_seam(text).encode()).hexdigest()
    assert digest == mains, (
        "main's _service_deferred changed: carry it into "
        "mcp_shared_dispatch_fabric.LoopFabric.service_deferred, then update this pin "
        f"to {digest}"
    )


def _secrets_loop_options(monkeypatch) -> dict:
    from kiro_crew import mcp_secrets

    seen: dict = {}
    monkeypatch.setattr(mcp_secrets, "run_mcp_stdio_loop", lambda *a, **kw: seen.update(kw))
    mcp_secrets.run_mcp_server()
    return seen


def test_with_the_fabric_off_the_secrets_server_runs_mains_loop(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert _secrets_loop_options(monkeypatch) == {"advertise_caller_identity": True}


def test_with_the_fabric_on_a_buffered_secrets_call_waits_2560_seconds(
    monkeypatch, runtime_fabric_on
) -> None:
    assert _secrets_loop_options(monkeypatch) == {
        "advertise_caller_identity": True,
        "pending_wait_max_secs": 2560.0,
    }


#: A forwarded caller block that names an origin, as the fabric's gateway sends it.
_BLOCK_WITH_ORIGIN = {
    "schemaVersion": 1,
    "sessionKey": "dashboard:a",
    "sessionType": "dashboard",
    "principalId": "p",
    "channelId": "c",
    "origin": "person",
}


def _parsed(block: dict):
    from kiro_crew.mcp_caller import CALLER_META_KEY, CallerContext

    return CallerContext.from_meta({CALLER_META_KEY: block})


def test_with_the_fabric_off_a_block_naming_an_origin_parses_to_mains_context(
    monkeypatch,
) -> None:
    from types import MappingProxyType

    from kiro_crew.mcp_caller import CALLER_META_KEY, CallerContext, build_caller_meta

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    ctx = _parsed(_BLOCK_WITH_ORIGIN)
    assert ctx == CallerContext(
        session_key="dashboard:a",
        session_type="dashboard",
        principal_id="p",
        channel_id="c",
        from_gateway=True,
        raw=MappingProxyType(dict(_BLOCK_WITH_ORIGIN)),
    )
    assert build_caller_meta(ctx) == {
        CALLER_META_KEY: {
            "schemaVersion": 1,
            "sessionKey": "dashboard:a",
            "sessionType": "dashboard",
            "principalId": "p",
            "channelId": "c",
        }
    }


def test_with_the_fabric_on_a_block_naming_an_origin_keeps_it(runtime_fabric_on) -> None:
    assert _parsed(_BLOCK_WITH_ORIGIN).origin == "person"
