"""The backend SDK's stdio MCP server for an app's own tools (``serve_mcp_tools``, level 28).

What is pinned: the name is published at seam level 28; the server lists a private copy
of the tools it was given and checks every call against that copy's ``inputSchema``
before the app's handler runs, with the gateway's own coercion and fail-closed check;
each call, refused or run, is one security event log row attributed ``app:<name>``; a
handler that raises or answers with no text becomes an ``Error:`` answer; the app name is
a required argument, never read from the environment, and a missing or invalid one or an
unservable tool list is refused before the loop starts; and the managed tool policy is
decided by where the app's handler lives, so an installed app's tool runs where a policy
read could only refuse.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import threading
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected, _tools_call  # noqa: F401

import kiro_crew.mcp_shared as mcp_shared
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.testing.wait import wait_until

_TOOLS = [
    {
        "name": "pin_add",
        "description": "Pin a note.",
        "inputSchema": {
            "type": "object",
            "properties": {"label": {"type": "string"}, "count": {"type": "integer"}},
            "required": ["label"],
            "additionalProperties": False,
        },
    },
    {"name": "pin_list", "description": "List the pins."},
]


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_tool_invocation(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def served(monkeypatch):
    """Run ``serve_mcp_tools`` with the stdio loop captured instead of started."""
    captured: dict[str, Any] = {}

    def _loop(server_name, version, list_tools_fn, call_tool_fn, **kwargs):
        captured.update(
            server_name=server_name,
            version=version,
            list_tools=list_tools_fn,
            call=call_tool_fn,
            kwargs=kwargs,
        )

    rows = _Rows()
    monkeypatch.setattr(mcp_shared, "run_mcp_stdio_loop", _loop)
    monkeypatch.setattr(mcp_shared, "sel", lambda: rows)
    captured["rows"] = rows.rows
    return captured


def _handler_log() -> tuple[list[tuple[str, dict]], Any]:
    calls: list[tuple[str, dict]] = []

    def call_tool(name: str, args: dict) -> str:
        calls.append((name, args))
        return f"ok:{name}"

    return calls, call_tool


# ── the name and its level ──────────────────────────────────────────────────


def test_serve_mcp_tools_is_published_at_level_twenty_eight() -> None:
    assert sdk._LAZY_EXPORTS["serve_mcp_tools"] == "mcp_server"
    assert sdk._EXPORT_LEVELS["serve_mcp_tools"] == 28
    assert "serve_mcp_tools" in sdk.__all__
    assert sdk.SDK_LEVEL >= 28


# ── listing ─────────────────────────────────────────────────────────────────


def test_the_server_lists_a_copy_that_a_later_edit_does_not_reach(served) -> None:
    tools = json.loads(json.dumps(_TOOLS))
    _, handler = _handler_log()
    sdk.serve_mcp_tools("docs", "1.0", tools, handler, app_name="doc-store")
    tools[0]["inputSchema"]["additionalProperties"] = True
    tools.append({"name": "late"})
    listed = served["list_tools"]()
    assert [t["name"] for t in listed] == ["pin_add", "pin_list"]
    assert listed[0]["inputSchema"]["additionalProperties"] is False
    assert served["server_name"] == "docs" and served["version"] == "1.0"


# ── each call ───────────────────────────────────────────────────────────────


def test_a_valid_call_runs_and_is_audited_as_the_app(served) -> None:
    calls, handler = _handler_log()
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name="doc-store")
    assert served["call"]("pin_add", {"label": "groceries"}) == "ok:pin_add"
    assert calls == [("pin_add", {"label": "groceries"})]
    (row,) = served["rows"]
    assert row["session_key"] == "app:doc-store"
    assert row["downstream_service"] == "doc-store:docs"
    assert row["tool_name"] == "pin_add"
    assert row["outcome"] == "completed"
    assert "groceries" not in json.dumps(row)


def test_arguments_the_schema_refuses_never_reach_the_handler(served) -> None:
    calls, handler = _handler_log()
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name="doc-store")
    answer = served["call"]("pin_add", {"label": "x", "colour": "red"})
    assert answer.startswith("Error: pin_add failed")
    assert served["call"]("pin_add", {}).startswith("Error: pin_add failed")
    assert served["call"]("pin_list", {"anything": 1}).startswith("Error: pin_list failed")
    assert calls == []
    assert [r["error"] for r in served["rows"]] == ["validation_failed"] * 3
    assert {r["session_key"] for r in served["rows"]} == {"app:doc-store"}


def test_a_tool_the_server_does_not_list_is_refused(served) -> None:
    calls, handler = _handler_log()
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name="doc-store")
    assert served["call"]("pin_drop", {}).startswith("Error: ")
    assert calls == []
    assert served["rows"][0]["outcome"] == "failed"


def test_a_string_argument_retyped_as_a_number_is_turned_back(served) -> None:
    calls, handler = _handler_log()
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name="doc-store")
    served["call"]("pin_add", {"label": 42, "count": 3})
    assert calls == [("pin_add", {"label": "42", "count": 3})]


def test_no_arguments_reach_the_handler_as_an_empty_object(served) -> None:
    calls, handler = _handler_log()
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name="doc-store")
    served["call"]("pin_list", None)
    assert calls == [("pin_list", {})]


def test_a_handler_that_raises_answers_an_error_naming_the_tool(served) -> None:
    def broken(name: str, args: dict) -> str:
        raise RuntimeError("store is locked")

    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, broken, app_name="doc-store")
    assert served["call"]("pin_list", {}) == "Error: pin_list failed: store is locked"
    assert served["rows"][0]["outcome"] == "failed"
    assert served["rows"][0]["session_key"] == "app:doc-store"


def test_an_answer_that_is_not_text_is_an_error(served) -> None:
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, lambda n, a: {"pins": []}, app_name="doc-store")
    assert served["call"]("pin_list", {}).startswith("Error: pin_list failed")


# ── the app name ────────────────────────────────────────────────────────────


def test_the_app_name_is_required_and_never_read_from_the_environment(served, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_APP_NAME", "doc-store")
    _, handler = _handler_log()
    with pytest.raises(TypeError):
        sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler)  # type: ignore[call-arg]
    assert "call" not in served
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name=" other-app ")
    served["call"]("pin_list", {})
    assert served["rows"][0]["session_key"] == "app:other-app"


@pytest.mark.parametrize("value", [None, "", "  ", "Not An App", "../other", 7])
def test_no_valid_app_name_is_refused_before_serving(served, value) -> None:
    _, handler = _handler_log()
    with pytest.raises(LookupError):
        sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name=value)
    assert "call" not in served


@pytest.mark.parametrize(
    "tools",
    [
        [{"description": "no name"}],
        [{"name": ""}],
        [{"name": "a"}, {"name": "a"}],
        [{"name": "a", "inputSchema": {"default": object()}}],
        "pin_add",
    ],
)
def test_a_tool_list_it_cannot_serve_is_refused_before_serving(served, tools) -> None:
    _, handler = _handler_log()
    with pytest.raises((TypeError, ValueError)):
        sdk.serve_mcp_tools("docs", "1.0", tools, handler, app_name="doc-store")
    assert "call" not in served


def test_a_blank_server_name_or_a_handler_that_is_not_callable_is_refused(served) -> None:
    with pytest.raises(ValueError):
        sdk.serve_mcp_tools(" ", "1.0", _TOOLS, lambda n, a: "", app_name="doc-store")
    with pytest.raises(TypeError):
        sdk.serve_mcp_tools("docs", "1.0", _TOOLS, "pin_add", app_name="doc-store")
    assert "call" not in served


# ── the managed tool policy ─────────────────────────────────────────────────

_APP_SOURCE = """
def call_tool(name, args):
    return "app:" + name
"""


def _app_handler(tmp_path, monkeypatch):
    """A tool handler imported from a directory outside the package, as an app's is."""
    path = tmp_path / "app_backend" / "mcp_server.py"
    path.parent.mkdir()
    path.write_text(_APP_SOURCE, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("kc_test_sdk_app_mcp_server", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module.call_tool


def test_the_policy_is_decided_by_the_app_handler_not_the_wrapper(
    served, tmp_path, monkeypatch
) -> None:
    handler = _app_handler(tmp_path, monkeypatch)
    sdk.serve_mcp_tools("docs", "1.0", _TOOLS, handler, app_name="doc-store")
    assert served["kwargs"]["tools_owner"] is handler
    # The wrapper is the SDK's own code, which the classifier reads as the gateway's.
    assert mcp_shared.serves_managed_tools(served["call"]) is True
    assert mcp_shared.serves_managed_tools(handler) is False


def test_an_app_tool_runs_over_stdio_when_no_identity_can_be_attested(
    tmp_path, monkeypatch
) -> None:
    handler = _app_handler(tmp_path, monkeypatch)
    rows = _Rows()
    responses: list = []
    reads: list = []
    rfd, wfd = os.pipe()
    stdin = io.TextIOWrapper(io.open(rfd, "rb"))
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(mcp_shared, "respond", lambda i, r, error=None: responses.append((i, r)))
    monkeypatch.setattr(mcp_shared, "sel", lambda: rows)

    def _unattestable(*args, **kwargs):
        reads.append(args)
        return mcp_shared.ToolPolicy(frozenset(), "identity_unattestable")

    monkeypatch.setattr(mcp_shared, "_resolve_tool_policy", _unattestable)
    server = threading.Thread(
        target=sdk.serve_mcp_tools,
        args=("docs", "1.0", _TOOLS, handler),
        kwargs={"app_name": "doc-store"},
        daemon=True,
    )
    server.start()
    try:
        os.write(wfd, (json.dumps(_tools_call(1, "pin_list")) + "\n").encode("utf-8"))
        wait_until(lambda: len(responses) >= 1, describe=lambda: repr(responses))
        body = json.dumps(responses[0][1])
        assert "app:pin_list" in body
        assert "identity_unattestable" not in body
        assert reads == []
        assert rows.rows[0]["session_key"] == "app:doc-store"
    finally:
        os.close(wfd)
        server.join(timeout=5.0)
    assert not server.is_alive()
