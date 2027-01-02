"""Coverage tests for ``kiro_crew.mcp_core`` helpers and thin tool bodies.

Focus areas (the largest coverage gaps):

* the loopback HTTP verb helpers (``_get`` / ``_patch`` / ``_put`` /
  ``_delete``) plus ``_http_error_body`` error decoding + redaction,
* the chat-history snippet helpers and ``_format_anchor``,
* ``_do_select_crew`` roster / unknown-crew / bound-crew paths,
* the ``spawn_*`` argument-validation and error-propagation branches,
* the whole ``workflow_*`` tool family (malformed / failed / transport
  responses included).

Every HTTP call is mocked at ``mcp_core.loopback_urlopen`` or at mcp_core's own
``_post`` / ``_get`` seams — nothing here touches the network, a real gateway,
a subprocess or a fixed port.
"""

from __future__ import annotations

import email.message
import io
import json
import os
import urllib.error
import zipfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import mcp_core
from kiro_crew.history import INCOGNITO_MEMORY_MODES
from kiro_crew.mcp_core import (
    _call_tool,
    _casefold_match_span,
    _do_select_crew,
    _extract_history_snippet,
    _format_anchor,
    _history_is_incognito,
    _http_error_body,
    _parse_iso_date_epoch,
    _validate_args,
    _ws_bucket,
)
from kiro_crew.skill_runtime.search import SkillSearchReport


class _FakeResponse:
    """Minimal ``urlopen`` return value: a JSON-body context manager."""

    def __init__(self, payload: Any) -> None:
        self._body = json.dumps(payload).encode()

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _http_error(status: int, body: bytes) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://localhost:5476/api/x",
        status,
        "Bad Request",
        email.message.Message(),
        io.BytesIO(body),
    )


@pytest.fixture(autouse=True)
def _no_session_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin session-key resolution so the HTTP helpers take a deterministic path.

    ``_resolve_session_key`` walks env vars and PID files; the verb helpers only
    care whether it returns something header-safe, so freeze it.
    """
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:chat-1")
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")
    monkeypatch.setattr(mcp_core, "_internal_secret", lambda: "s3cr3t")


class TestHttpErrorBody:
    def test_structured_json_error_is_surfaced(self):
        err = _http_error(400, b'{"error": "unknown session"}')
        assert _http_error_body(err) == {"error": "unknown session"}

    def test_counted_marker_survives_flattening(self):
        err = _http_error(429, b'{"error": "at capacity", "counted": true}')
        out = _http_error_body(err)
        assert out == {"error": "at capacity", "counted": True}

    def test_non_json_body_is_used_verbatim(self):
        err = _http_error(502, b"upstream exploded")
        assert _http_error_body(err)["error"] == "upstream exploded"

    def test_json_without_error_key_falls_back_to_raw_body(self):
        err = _http_error(400, b'{"detail": "nope"}')
        assert _http_error_body(err)["error"] == '{"detail": "nope"}'

    def test_unreadable_body_falls_back_to_str_exc(self):
        err = _http_error(500, b"")

        def _boom(*_a: object) -> bytes:
            raise OSError("socket gone")

        err.read = _boom  # type: ignore[method-assign,assignment]
        assert "HTTP Error 500" in _http_error_body(err)["error"]

    def test_credentials_in_error_body_are_redacted(self):
        secret = github_classic(seed=151)
        err = _http_error(400, json.dumps({"error": f"bad key {secret}"}).encode())
        assert secret not in _http_error_body(err)["error"]

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            ("caller_record_missing", "cron, subagent or workflow run record no longer exists"),
            ("unix_peer_unverified", "could not verify this Unix-socket caller"),
            ("peer_session_mismatch", "bound to a different session"),
        ],
    )
    def test_internal_auth_denial_codes_are_actionable(self, code: str, expected: str):
        err = _http_error(403, json.dumps({"error": "Forbidden", "code": code}).encode())
        out = _http_error_body(err)
        assert expected in out["error"]
        assert out["error"] != "Forbidden"
        assert out["code"] == code

    def test_unrelated_error_code_keeps_the_backend_message(self):
        err = _http_error(
            403,
            b'{"error": "Forbidden", "code": "unrelated_auth_denial"}',
        )
        assert _http_error_body(err) == {
            "error": "Forbidden",
            "code": "unrelated_auth_denial",
        }


@pytest.mark.parametrize("verb", ["_get", "_patch", "_put", "_delete"])
class TestVerbHelpers:
    def test_success_decodes_json_body(self, verb: str):
        fn = getattr(mcp_core, verb)
        with patch("kiro_crew.mcp_core.loopback_urlopen", return_value=_FakeResponse({"ok": True})):
            assert fn("/api/thing") == {"ok": True}

    def test_http_error_is_decoded_through_http_error_body(self, verb: str):
        fn = getattr(mcp_core, verb)
        err = _http_error(404, b'{"error": "not found"}')
        with patch("kiro_crew.mcp_core.loopback_urlopen", side_effect=err):
            assert fn("/api/thing") == {"error": "not found"}

    def test_generic_exception_becomes_error_dict(self, verb: str):
        fn = getattr(mcp_core, verb)
        with patch("kiro_crew.mcp_core.loopback_urlopen", side_effect=RuntimeError("boom")):
            assert fn("/api/thing") == {"error": "boom"}

    def test_non_latin1_session_key_short_circuits(
        self, verb: str, monkeypatch: pytest.MonkeyPatch
    ):
        fn = getattr(mcp_core, verb)
        monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:chat—1")
        with patch(
            "kiro_crew.mcp_core.loopback_urlopen", side_effect=AssertionError("must not be called")
        ):
            out = fn("/api/thing")
        assert "invalid in HTTP headers" in out["error"]


class TestVerbHelperBodies:
    def test_patch_and_put_send_a_json_body(self):
        for verb, method in (("_patch", "PATCH"), ("_put", "PUT")):
            fn = getattr(mcp_core, verb)
            with patch(
                "kiro_crew.mcp_core.loopback_urlopen", return_value=_FakeResponse({"ok": True})
            ) as m:
                fn("/api/thing", {"a": 1})
            req = m.call_args[0][0]
            assert req.get_method() == method
            assert json.loads(req.data.decode()) == {"a": 1}
            assert req.headers["Content-type"] == "application/json"

    def test_delete_without_body_sends_no_content_type(self):
        with patch(
            "kiro_crew.mcp_core.loopback_urlopen", return_value=_FakeResponse({"ok": True})
        ) as m:
            mcp_core._delete("/api/thing")
        req = m.call_args[0][0]
        assert req.data is None
        assert "Content-type" not in req.headers

    def test_delete_with_body_sends_json(self):
        with patch(
            "kiro_crew.mcp_core.loopback_urlopen", return_value=_FakeResponse({"ok": True})
        ) as m:
            mcp_core._delete("/api/thing", {"rule": "x"})
        req = m.call_args[0][0]
        assert json.loads(req.data.decode()) == {"rule": "x"}


class TestPostTransportClassification:
    def test_connection_refused_is_not_a_transport_error(self):
        err = urllib.error.URLError(ConnectionRefusedError("refused"))
        with patch("kiro_crew.mcp_core.loopback_urlopen", side_effect=err):
            out = mcp_core._post("/api/spawn", {})
        assert "transport_error" not in out
        assert out["error"]

    def test_other_urlerror_is_flagged_transport_error(self):
        err = urllib.error.URLError(TimeoutError("timed out"))
        with patch("kiro_crew.mcp_core.loopback_urlopen", side_effect=err):
            out = mcp_core._post("/api/spawn", {})
        assert out["transport_error"] is True

    def test_unexpected_exception_is_flagged_transport_error(self):
        with patch("kiro_crew.mcp_core.loopback_urlopen", side_effect=RuntimeError("read timeout")):
            out = mcp_core._post("/api/spawn", {})
        assert out == {"error": "read timeout", "transport_error": True}

    def test_http_error_is_not_flagged_transport_error(self):
        with patch(
            "kiro_crew.mcp_core.loopback_urlopen",
            side_effect=_http_error(400, b'{"error": "nope"}'),
        ):
            out = mcp_core._post("/api/spawn", {})
        assert out == {"error": "nope"}


# ── chat-history helpers ──────────────────────────────────────────────────


class TestHistoryScalarHelpers:
    def test_incognito_detection_is_case_insensitive(self):
        mode = sorted(INCOGNITO_MEMORY_MODES)[0]
        assert _history_is_incognito({"memory_mode": mode.upper()}) is True
        assert _history_is_incognito({"memory_mode": "persistent"}) is False
        assert _history_is_incognito({}) is False

    def test_iso_date_parses_to_utc_midnight_epoch(self):
        assert _parse_iso_date_epoch("1970-01-02") == 86400.0

    @pytest.mark.parametrize("bad", ["not-a-date", "1970-13-99", ""])
    def test_bad_iso_date_returns_none(self, bad: str):
        assert _parse_iso_date_epoch(bad) is None

    @pytest.mark.parametrize(
        "value,expected",
        [("team", "team"), ("", "default"), (None, "default"), (42, "default"), ({}, "default")],
    )
    def test_ws_bucket_normalizes_non_strings(self, value: object, expected: str):
        assert _ws_bucket(value) == expected

    def test_caller_workspace_defaults_without_session_key(self):
        assert mcp_core._caller_workspace(object(), "") == "default"

    def test_caller_workspace_reads_session_metadata(self):
        cl = SimpleNamespace(get_metadata=lambda _sk: {"workspace": "team"})
        assert mcp_core._caller_workspace(cl, "dashboard:chat-1") == "team"

    def test_caller_workspace_buckets_missing_metadata_workspace(self):
        cl = SimpleNamespace(get_metadata=lambda _sk: {})
        assert mcp_core._caller_workspace(cl, "dashboard:chat-1") == "default"


class TestCasefoldMatchSpan:
    def test_empty_needle_has_no_span(self):
        assert _casefold_match_span("abc", "") is None

    def test_missing_needle_has_no_span(self):
        assert _casefold_match_span("abc", "zzz") is None

    def test_simple_case_insensitive_span(self):
        assert _casefold_match_span("Hello World", "world") == (6, 11)

    def test_multi_char_fold_maps_back_to_source_boundaries(self):
        # "ß".casefold() == "ss": the needle is longer than the source char, so
        # the span must snap back to whole source characters.
        start, end = _casefold_match_span("straße!", "ss")  # type: ignore[misc]
        assert "straße!"[start:end] == "ß"


class TestExtractHistorySnippet:
    def test_blank_needle_returns_empty(self):
        assert _extract_history_snippet([{"role": "user", "content": "hi"}], "   ") == ""

    def test_a_short_term_inside_an_earlier_word_does_not_take_the_snippet(self):
        msgs = [
            {"role": "user", "content": "please maintain the release notes"},
            {"role": "assistant", "content": "we started tracking ai usage per team"},
        ]
        out = _extract_history_snippet(msgs, "ai usage tracking")
        assert "<<<usage>>>" in out
        assert "maintain" not in out

    def test_tool_roles_are_skipped(self):
        msgs = [
            {"role": "tool", "content": "needle in a tool trace"},
            {"role": "assistant", "content": "needle in the answer"},
        ]
        out = _extract_history_snippet(msgs, "needle")
        assert "<<<needle>>>" in out
        assert "tool trace" not in out

    def test_non_string_and_empty_content_are_skipped(self):
        msgs: list[dict] = [
            {"role": "user", "content": None},
            {"role": "user", "content": ""},
            {"role": "user", "content": "found needle here"},
        ]
        assert "<<<needle>>>" in _extract_history_snippet(msgs, "needle")

    def test_no_match_returns_empty_string(self):
        assert _extract_history_snippet([{"role": "user", "content": "abc"}], "zzz") == ""

    def test_long_content_is_elided_on_both_sides(self):
        content = "x" * 500 + "needle" + "y" * 500
        out = _extract_history_snippet([{"role": "user", "content": content}], "needle")
        assert out.startswith("…")
        assert len(out) <= mcp_core._SNIPPET_MAX_LEN

    def test_hard_cap_never_leaves_a_dangling_open_marker(self):
        needle = "n" * 400
        content = "pre " + needle + " post"
        out = _extract_history_snippet([{"role": "user", "content": content}], needle)
        assert "<<<" in out and out.endswith(">>>")
        assert len(out) <= mcp_core._SNIPPET_MAX_LEN

    def test_credentials_inside_the_snippet_are_redacted(self):
        secret = github_classic(seed=152)
        content = f"deploy needle with {secret} attached"
        out = _extract_history_snippet([{"role": "user", "content": content}], "needle")
        assert secret not in out


class TestFormatAnchor:
    def test_short_quote_is_shown_in_full_with_offsets(self):
        out = _format_anchor({"quote": "hello", "start_offset": 3, "end_offset": 8})
        assert out == ' [on: "hello", chars 3:8]'

    def test_quote_without_offsets_omits_offset_info(self):
        assert _format_anchor({"quote": "hello"}) == ' [on: "hello"]'

    def test_long_quote_is_bookended_with_a_truncated_marker(self):
        quote = "a" * 200 + "b" * 200
        out = _format_anchor({"quote": quote, "start_offset": 0, "end_offset": 400})
        assert "TRUNCATED: 200 chars omitted" in out
        assert "chars 0:400" in out
        assert out.count("a" * 100) == 1
        assert out.count("b" * 100) == 1

    def test_offsets_and_context_are_shown_together(self):
        out = _format_anchor(
            {"quote": "hi", "start_offset": 3, "end_offset": 5, "prefix": "say ", "suffix": " now"}
        )
        assert out == ' [on: "hi", chars 3:5, before "say ", after " now"]'

    def test_non_string_or_empty_context_is_left_out(self):
        assert _format_anchor({"quote": "hi", "prefix": 3, "suffix": ""}) == ' [on: "hi"]'

    def test_prefix_only_is_shown_as_before(self):
        assert _format_anchor({"quote": "hi", "prefix": "say "}) == ' [on: "hi", before "say "]'

    def test_context_is_json_quoted_and_trimmed_to_the_quote_side(self):
        prefix = "x" * 50 + 'end of "row"\nThe '
        suffix = " is linked" + "y" * 50
        out = _format_anchor({"quote": "hi", "prefix": prefix, "suffix": suffix})
        shown_before = prefix[-mcp_core._ANCHOR_CONTEXT_SHOWN :]
        shown_after = suffix[: mcp_core._ANCHOR_CONTEXT_SHOWN]
        expected = (
            f' [on: "hi", before {json.dumps(shown_before)}, after {json.dumps(shown_after)}]'
        )
        assert out == expected
        assert "\\n" in out  # a newline in the context stays on one output line

    def test_repeated_quote_comments_read_differently(self):
        first = _format_anchor({"quote": "alpha page", "prefix": "| ", "suffix": " | team-a"})
        second = _format_anchor({"quote": "alpha page", "prefix": "The ", "suffix": " is linked"})
        assert first != second
        assert '"The "' in second and '" is linked"' in second

    def test_long_quote_keeps_truncation_and_adds_context(self):
        quote = "a" * 200 + "b" * 200
        out = _format_anchor(
            {"quote": quote, "start_offset": 0, "end_offset": 400, "prefix": "p", "suffix": "s"}
        )
        assert "TRUNCATED: 200 chars omitted, chars 0:400]" in out
        assert out.endswith('"' + "b" * 100 + '", before "p", after "s"]')


# ── select_crew ───────────────────────────────────────────────────────────


def _crew_config(agents: dict[str, Any], default: str) -> SimpleNamespace:
    return SimpleNamespace(agents=agents, default_agent=default)


class TestDoSelectCrew:
    def _patch_cfg(self, monkeypatch: pytest.MonkeyPatch, cfg: SimpleNamespace) -> None:
        monkeypatch.setattr(
            mcp_core, "KiroCrewConfig", SimpleNamespace(load=staticmethod(lambda: cfg))
        )

    def test_empty_crew_returns_roster_of_triggered_non_default_crews(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        cfg = _crew_config(
            {
                "main": SimpleNamespace(triggers="anything", model="auto"),
                "docs": SimpleNamespace(triggers="write docs", model="auto"),
                "silent": SimpleNamespace(triggers="   ", model="auto"),
            },
            "main",
        )
        self._patch_cfg(monkeypatch, cfg)
        out = json.loads(_do_select_crew(""))
        assert out["default_agent"] == "main"
        assert [c["name"] for c in out["crews"]] == ["docs"]
        assert "high confidence" in out["guidance"]

    def test_unknown_crew_returns_error_with_available_names(self, monkeypatch: pytest.MonkeyPatch):
        cfg = _crew_config({"main": SimpleNamespace(triggers="", model="auto")}, "main")
        self._patch_cfg(monkeypatch, cfg)
        out = json.loads(_do_select_crew("ghost"))
        assert out["error"] == "unknown crew 'ghost'"
        assert out["available"] == "main"

    def test_unknown_crew_with_no_agents_reports_none(self, monkeypatch: pytest.MonkeyPatch):
        self._patch_cfg(monkeypatch, _crew_config({}, ""))
        assert json.loads(_do_select_crew("ghost"))["available"] == "(none)"

    def test_named_crew_returns_resolved_bindings(self, monkeypatch: pytest.MonkeyPatch, tmp_path):
        cfg = _crew_config({"docs": SimpleNamespace(triggers="d", model="opus")}, "main")
        self._patch_cfg(monkeypatch, cfg)

        def resolve(_cfg, _name, *, validate_memory_files=True):
            assert _cfg is cfg and _name == "docs"
            assert validate_memory_files is False
            return SimpleNamespace(
                kiro_agent="ka", workspace_dir=tmp_path / "ws", memory_store_name="ms"
            )

        monkeypatch.setattr(
            mcp_core,
            "resolve_agent_bindings",
            resolve,
        )
        out = json.loads(_do_select_crew("docs"))
        assert out["crew"] == "docs"
        assert out["bound"] == {
            "kiro_agent": "ka",
            "workspace": str(tmp_path / "ws"),
            "memory_store": "ms",
            "model": "opus",
        }

    def test_select_crew_tool_routes_through_do_select_crew(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(mcp_core, "_do_select_crew", lambda crew: json.dumps({"crew": crew}))
        assert _call_tool("select_crew", {"crew": "docs"}) == '{"crew": "docs"}'

    def test_select_crew_tool_defaults_to_empty_roster_request(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(mcp_core, "_do_select_crew", lambda crew: f"crew={crew!r}")
        assert _call_tool("select_crew", {}) == "crew=''"


# ── spawn_* argument validation + error propagation ───────────────────────


class TestSpawnRunArgumentHandling:
    def test_missing_task_and_tasks_is_rejected(self):
        assert _call_tool("spawn_run", {}) == "Error: task or tasks is required"

    def test_blank_entries_in_tasks_are_dropped_leaving_nothing(self):
        assert _call_tool("spawn_run", {"tasks": ["  ", ""]}) == "Error: no subagents were started."

    def test_agents_length_must_match_tasks_length(self):
        out = _call_tool("spawn_run", {"tasks": ["a", "b"], "agents": ["one"]})
        assert out == "Error: agents length (1) must match tasks length (2)"

    def test_batch_spawn_forwards_batch_identity_and_extras(self):
        with patch.object(mcp_core, "_post", return_value={"id": "ag1"}) as m:
            _call_tool(
                "spawn_run",
                {
                    "tasks": ["one", "two"],
                    "max_turns": 7,
                    "model": "claude-opus-5",
                    "keep": True,
                },
            )
        bodies = [c[0][1] for c in m.call_args_list]
        assert len(bodies) == 2
        assert bodies[0]["batch_total"] == 2
        assert bodies[0]["batch_id"] == bodies[1]["batch_id"]
        assert bodies[0]["max_turns"] == 7
        assert bodies[0]["model"] == "claude-opus-5"
        assert bodies[0]["keep"] is True

    def test_keep_spawn_advertises_continuability(self):
        with patch.object(mcp_core, "_post", return_value={"id": "ag1"}):
            out = _call_tool("spawn_run", {"task": "one", "keep": True, "solo_reason": "bulk_data"})
        assert "GUARANTEED continuability" in out
        assert "spawn_release" in out

    def test_transport_error_is_reported_as_unknown_acceptance(self):
        err = {"error": "read timeout", "transport_error": True}
        with patch.object(mcp_core, "_post", return_value=err) as m:
            out = _call_tool("spawn_run", {"task": "one", "solo_reason": "bulk_data"})
        assert "acceptance status is unknown" in out
        assert "Do not retry automatically" in out
        # A transport failure must NOT be reconciled as a lost wave member.
        assert all("/api/spawn/lost" not in c[0][0] for c in m.call_args_list)

    def test_explicit_rejection_in_a_batch_is_reconciled_as_lost(self):
        with patch.object(mcp_core, "_post", return_value={"error": "at capacity"}) as m:
            out = _call_tool("spawn_run", {"tasks": ["one", "two"]})
        lost = [c for c in m.call_args_list if c[0][0] == "/api/spawn/lost"]
        assert len(lost) == 2
        assert lost[0][0][1]["batch_total"] == 2
        assert "none of the requested subagents were started" in out

    def test_counted_rejection_is_not_double_reconciled(self):
        rejected = {"error": "at capacity", "counted": True}
        with patch.object(mcp_core, "_post", return_value=rejected) as m:
            out = _call_tool("spawn_run", {"tasks": ["one", "two"]})
        assert all(c[0][0] != "/api/spawn/lost" for c in m.call_args_list)
        assert "none of the requested subagents were started" in out

    def test_lost_reconcile_delivery_failure_is_swallowed(self):
        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/spawn/lost":
                raise RuntimeError("gateway gone")
            return {"error": "at capacity"}

        with patch.object(mcp_core, "_post", side_effect=_post):
            out = _call_tool("spawn_run", {"tasks": ["one", "two"]})
        assert "failed to start" in out

    def test_partial_batch_mixes_successes_failures_and_unknowns(self):
        responses = [
            {"id": "ag1"},
            {"error": "at capacity", "counted": True},
            {"error": "read timeout", "transport_error": True},
        ]
        with patch.object(mcp_core, "_post", side_effect=responses):
            out = _call_tool("spawn_run", {"tasks": ["a", "b", "c"]})
        assert "Spawned 1 subagent(s)" in out
        assert "1 task(s) failed to start" in out
        assert "1 task(s) have unknown acceptance status" in out
        assert "REPLY WITH ONE LINE SAYING WHAT YOU STARTED, THEN END YOUR TURN" in out.upper()

    def test_orphaned_spawn_warns_and_switches_to_polling_guidance(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "")
        with patch.object(mcp_core, "_post", return_value={"id": "ag1"}):
            out = _call_tool("spawn_run", {"task": "one", "agent": "kirocrew"})
        assert "parent_session UNRESOLVED" in out
        assert "Monitor results via polling" in out
        assert "Do NOT wait for completion events" in out
        assert "ag1 (kirocrew)" in out

    def test_errors_plus_unknowns_without_success_keeps_error_prefix(self):
        responses = [
            {"error": "at capacity", "counted": True},
            {"error": "read timeout", "transport_error": True},
        ]
        with patch.object(mcp_core, "_post", side_effect=responses):
            out = _call_tool("spawn_run", {"tasks": ["a", "b"]})
        assert out.startswith("Error: 1 task(s) failed to start")

    def test_approval_mode_env_is_forwarded(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("KIROCREW_APPROVAL_MODE", "auto")
        with patch.object(mcp_core, "_post", return_value={"id": "ag1"}) as m:
            out = _call_tool("spawn_run", {"task": "one", "solo_reason": "bulk_data"})
        assert m.call_args[0][1]["approval_mode"] == "auto"
        assert "ag1" in out


class TestSpawnLifecycleTools:
    def test_continue_forwards_optional_overrides(self):
        with patch.object(mcp_core, "_post", return_value={"id": "run9"}) as m:
            out = _call_tool(
                "spawn_continue",
                {
                    "conversation": "conv1",
                    "task": "keep going",
                    "agent": "kirocrew",
                    "model": "claude-opus-5",
                    "max_turns": 3,
                },
            )
        path, body = m.call_args[0][0], m.call_args[0][1]
        assert path == "/api/spawn/conv1/continue"
        assert body["agent"] == "kirocrew"
        assert body["model"] == "claude-opus-5"
        assert body["max_turns"] == 3
        assert "run9" in out and "END YOUR TURN" in out

    @pytest.mark.parametrize(
        "tool,args,error",
        [
            ("spawn_continue", {"conversation": "c", "task": "t"}, "conversation_gone"),
            ("spawn_steer", {"agent_id": "a1", "message": "m"}, "session_starting"),
        ],
        ids=["continue", "steer"],
    )
    def test_propagates_backend_error(self, tool, args, error):
        with patch.object(mcp_core, "_post", return_value={"error": error}):
            out = _call_tool(tool, args)
        assert out == f"Error: {error}"

    def test_steer_posts_the_message_and_confirms(self):
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            out = _call_tool("spawn_steer", {"agent_id": "a1", "message": "stop that"})
        assert m.call_args[0][0] == "/api/spawn/a1/steer"
        # mode defaults to "interrupt" (spawn_steer's original semantics);
        # "follow_up" queues for delivery after the run's turn completes.
        assert m.call_args[0][1] == {"message": "stop that", "mode": "interrupt"}
        assert "Steered run a1" in out

    def test_release_confirms_and_propagates_error(self):
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            out = _call_tool("spawn_release", {"conversation": "conv1"})
        assert m.call_args[0][0] == "/api/spawn/conv1/release"
        assert "no longer be continued" in out

        with patch.object(mcp_core, "_post", return_value={"error": "not_found"}):
            assert _call_tool("spawn_release", {"conversation": "conv1"}) == "Error: not_found"


class TestSpawnSubAgentsValidation:
    def test_empty_agents_array_is_rejected_by_the_schema(self):
        # The schema marks ``agents`` required, so an empty array never reaches
        # the tool body — the validation error is the user-visible outcome.
        assert "agents" in _call_tool("spawn_sub_agents", {"agents": []})


# ── workflow_* family ─────────────────────────────────────────────────────


class TestWorkflowAuthor:
    def test_transport_error_is_surfaced(self):
        with patch.object(mcp_core, "_post", return_value={"error": "refused"}):
            out = _call_tool("workflow_author", {"intent": "do a thing"})
        assert out == "workflow_author failed: refused"

    def test_not_ok_response_lists_validation_errors(self):
        resp = {"ok": False, "errors": ["bad ctx call", "syntax error"]}
        with patch.object(mcp_core, "_post", return_value=resp):
            out = _call_tool("workflow_author", {"intent": "do a thing"})
        assert out == "Could not author a valid workflow: bad ctx call; syntax error"

    def test_malformed_response_without_ok_or_errors_still_reports(self):
        with patch.object(mcp_core, "_post", return_value={}):
            out = _call_tool("workflow_author", {"intent": "do a thing"})
        assert out == "Could not author a valid workflow: "

    def test_authored_source_is_returned(self):
        with patch.object(mcp_core, "_post", return_value={"ok": True, "source": "ctx.agent()"}):
            out = _call_tool("workflow_author", {"intent": "do a thing"})
        assert "Authored workflow" in out
        assert "ctx.agent()" in out

    def test_authored_source_is_redacted(self):
        secret = github_classic(seed=153)
        resp = {"ok": True, "source": f"token = '{secret}'"}
        with patch.object(mcp_core, "_post", return_value=resp):
            out = _call_tool("workflow_author", {"intent": "do a thing"})
        assert secret not in out


class TestWorkflowRun:
    @pytest.mark.parametrize(
        "args",
        [
            {"workflow": "debug-project"},
            {"source": "ctx.agent('x')"},
            {"intent": "debug the project"},
        ],
    )
    def test_refuses_to_start_without_strict_session_identity(self, args):
        with (
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
            patch.object(mcp_core, "_post") as mocked,
        ):
            # The fixture still offers a lenient identity; it cannot authorize a run.
            out = _call_tool("workflow_run", args)

        assert "Cannot verify the current workflow caller" in out
        assert "No workflow action was performed" in out
        mocked.assert_not_called()

    @pytest.mark.parametrize(
        "args, endpoint",
        [
            ({"source": "ctx.agent('x')"}, "/api/workflows/run"),
            ({"intent": "debug the project"}, "/api/workflows/run_intent"),
        ],
    )
    def test_ad_hoc_run_passes_only_the_verified_identity(self, args, endpoint):
        with (
            patch.object(
                mcp_core, "_resolve_session_key_strict", return_value="dashboard:verified"
            ),
            patch.object(mcp_core, "_post", return_value={"run_id": "r-ad-hoc"}) as mocked,
        ):
            out = _call_tool("workflow_run", args)

        mocked.assert_called_once_with(endpoint, args, session_key="dashboard:verified")
        assert "r-ad-hoc" in out

    def test_saved_workflow_reference_runs_exact_definition(self):
        response = {"run_id": "r-saved", "workflow_id": "wfd_1", "revision": 2}
        with (
            patch.object(
                mcp_core, "_resolve_session_key_strict", return_value="dashboard:verified"
            ),
            patch.object(mcp_core, "_post", return_value=response) as mocked,
        ):
            out = _call_tool(
                "workflow_run",
                {"workflow": "debug-project", "input": "login failure", "args": {"depth": 2}},
            )
        assert mocked.call_args[0] == (
            "/api/workflows/definitions/debug-project/run",
            {"input": "login failure", "args": {"depth": 2}},
        )
        assert mocked.call_args.kwargs == {"session_key": "dashboard:verified"}
        assert "r-saved" in out and "revision 2" in out

    def test_neither_source_nor_intent_is_rejected(self):
        out = _call_tool("workflow_run", {})
        assert out == "Error: provide either 'source' or 'intent'"

    def test_intent_only_takes_the_author_in_run_path(self):
        with patch.object(mcp_core, "_post", return_value={"run_id": "r1"}) as m:
            out = _call_tool(
                "workflow_run",
                {"intent": "ship it", "name": "shipper", "args": {"k": 1}, "budget_total": 5},
            )
        path, body = m.call_args[0][0], m.call_args[0][1]
        assert path == "/api/workflows/run_intent"
        assert body == {"name": "shipper", "args": {"k": 1}, "budget_total": 5, "intent": "ship it"}
        assert "Started workflow run `r1`" in out
        assert "authoring the workflow" in out

    @pytest.mark.parametrize(
        "args,error",
        [({"intent": "ship it"}, "no model"), ({"source": "ctx.agent('x')"}, "sandbox denied")],
        ids=["intent-path", "source-path"],
    )
    def test_propagates_error(self, args, error):
        with patch.object(mcp_core, "_post", return_value={"error": error}):
            out = _call_tool("workflow_run", args)
        assert out == f"workflow_run failed: {error}"

    def test_source_path_posts_to_run_and_reports_name(self):
        resp = {"run_id": "r2", "name": "nightly"}
        with patch.object(mcp_core, "_post", return_value=resp) as m:
            out = _call_tool("workflow_run", {"source": "ctx.agent('x')"})
        assert m.call_args[0][0] == "/api/workflows/run"
        assert m.call_args[0][1]["source"] == "ctx.agent('x')"
        assert "`r2`" in out and "nightly" in out

    def test_source_path_falls_back_to_em_dash_name(self):
        with patch.object(mcp_core, "_post", return_value={"run_id": "r3"}):
            out = _call_tool("workflow_run", {"source": "ctx.agent('x')"})
        assert "(name: —)" in out

    def test_source_wins_over_intent(self):
        with patch.object(mcp_core, "_post", return_value={"run_id": "r4"}) as m:
            out = _call_tool("workflow_run", {"source": "ctx.agent('x')", "intent": "ignored"})
        assert "`r4`" in out
        assert m.call_args[0][0] == "/api/workflows/run"
        assert "intent" not in m.call_args[0][1]

    def test_non_int_budget_total_is_rejected_by_the_schema(self):
        out = _call_tool("workflow_run", {"source": "ctx.agent('x')", "budget_total": "lots"})
        assert "budget_total" in out


class TestWorkflowDefinitionLibrary:
    def test_list_saved_definitions(self):
        response = {
            "definitions": [
                {"id": "wfd_1", "slug": "debug-project", "revision": 2, "name": "Debug"}
            ]
        }
        with patch.object(mcp_core, "_get", return_value=response) as mocked:
            out = _call_tool("workflow_library_list", {"search": "debugging"})
        assert mocked.call_args[0][0] == "/api/workflows/definitions?q=debugging"
        assert "/workflow debug-project" in out

    def test_list_never_offers_an_empty_or_none_command(self):
        """A listed workflow is offered under its slug, else its id, and never
        as ``/workflow `` or ``/workflow None``: one with no usable ref, or
        whose read listed both refs as shadowed, is left out."""
        response = {
            "definitions": [
                {"id": "wfd_free", "slug": None, "revision": 1, "name": "No Slug"},
                {"id": "wfd_blank", "slug": "   ", "revision": 1, "name": "Blank Slug"},
                {"id": None, "slug": None, "revision": 1, "name": "Nothing"},
                {"slug": "", "revision": 1, "name": "Missing Id"},
                {
                    "id": "wfd_held",
                    "slug": "held",
                    "shadowed_refs": ["held", "wfd_held"],
                    "revision": 1,
                    "name": "Both Held",
                },
            ]
        }
        with patch.object(mcp_core, "_get", return_value=response):
            out = _call_tool("workflow_library_list", {})

        assert "/workflow None" not in out
        assert "/workflow `" not in out and "/workflow  " not in out
        assert out.splitlines()[1:] == [
            "- `/workflow wfd_free` — No Slug (revision 1, id `wfd_free`)",
            "- `/workflow wfd_blank` — Blank Slug (revision 1, id `wfd_blank`)",
        ]

    def test_list_of_only_unreachable_workflows_says_none_are_saved(self):
        response = {"definitions": [{"id": None, "slug": None, "revision": 1}]}
        with patch.object(mcp_core, "_get", return_value=response):
            out = _call_tool("workflow_library_list", {})

        assert out == "No saved workflows yet."


class TestWorkflowReadIdentity:
    @pytest.mark.parametrize("tool", ["workflow_status", "workflow_result", "workflow_list"])
    def test_reads_refuse_inherited_identity_without_http(self, tool):
        with (
            patch.object(mcp_core, "_resolve_session_key_strict", return_value="") as strict,
            patch.object(mcp_core, "strict_identity_diagnosis", return_value=""),
            patch.object(mcp_core, "_get") as get,
        ):
            out = _call_tool(tool, {} if tool == "workflow_list" else {"run_id": "r1"})
        assert "Cannot verify the current workflow caller" in out
        assert "No workflow action was performed" in out
        strict.assert_called_once_with()
        get.assert_not_called()

    @pytest.mark.parametrize("tool", ["workflow_status", "workflow_result", "workflow_list"])
    @pytest.mark.parametrize("refused", [False, True])
    def test_reads_forward_exact_verified_identity(self, tool, refused):
        from kiro_crew.mcp_tools.workflows import HANDLERS

        response = (
            {"error": "foreign run refused"}
            if refused
            else {
                "run_id": "r1",
                "status": "finished",
                "result": "owned result",
                "runs": [{"run_id": "r1", "status": "finished"}],
            }
        )
        with (
            patch.object(
                mcp_core, "_resolve_session_key_strict", return_value="dashboard:verified"
            ) as strict,
            patch.object(
                mcp_core, "_resolve_session_key", side_effect=AssertionError("identity re-resolved")
            ),
            patch.object(mcp_core, "_get", return_value=response) as get,
            patch.object(mcp_core, "sel") as audit,
        ):
            out = HANDLERS[tool](tool, {} if tool == "workflow_list" else {"run_id": "r1"})
        strict.assert_called_once_with()
        endpoint = "/api/workflows/runs" + ("" if tool == "workflow_list" else "/r1")
        get.assert_called_once_with(endpoint, session_key="dashboard:verified")
        assert (
            audit.return_value.log_tool_invocation.call_args.kwargs["session_key"]
            == "dashboard:verified"
        )
        assert ("foreign run refused" in out) if refused else ("r1" in out)


class TestWorkflowStatusAndResult:
    def test_bare_transport_error_bails_early(self):
        with patch.object(mcp_core, "_get", return_value={"error": "refused"}):
            assert _call_tool("workflow_status", {"run_id": "r1"}) == "workflow_status: refused"
            assert _call_tool("workflow_result", {"run_id": "r1"}) == "workflow_result: refused"

    def test_failed_run_still_reports_its_own_error(self):
        snap = {"run_id": "r1", "status": "failed", "error": "step 2 blew up", "event_count": 4}
        with patch.object(mcp_core, "_get", return_value=snap):
            out = _call_tool("workflow_status", {"run_id": "r1"})
        assert "**failed**" in out
        assert "4 events" in out
        assert "error: step 2 blew up" in out

    def test_status_without_error_omits_the_error_clause(self):
        snap = {"run_id": "r1", "status": "running", "name": "nightly"}
        with patch.object(mcp_core, "_get", return_value=snap):
            out = _call_tool("workflow_status", {"run_id": "r1"})
        assert "nightly" in out
        assert "0 events" in out
        assert "error:" not in out

    def test_status_missing_name_uses_em_dash(self):
        with patch.object(mcp_core, "_get", return_value={"run_id": "r1", "status": "queued"}):
            assert "(—)" in _call_tool("workflow_status", {"run_id": "r1"})

    def test_result_projects_partials_and_agent_errors(self):
        snap = {
            "run_id": "r1",
            "status": "failed",
            "result": None,
            "error": "no return value",
            "events": [{"phase": "a"}],
            "partial_results": {"agent1": "half done"},
            "agent_errors": {"agent2": "timed out"},
        }
        with patch.object(mcp_core, "_get", return_value=snap):
            payload = json.loads(_call_tool("workflow_result", {"run_id": "r1"}))
        assert payload["partial_results"] == {"agent1": "half done"}
        assert payload["agent_errors"] == {"agent2": "timed out"}
        assert payload["events"] == [{"phase": "a"}]

    def test_result_omits_absent_partial_sections(self):
        snap = {"run_id": "r1", "status": "finished", "result": "ok", "events": []}
        with patch.object(mcp_core, "_get", return_value=snap):
            payload = json.loads(_call_tool("workflow_result", {"run_id": "r1"}))
        assert "partial_results" not in payload
        assert "agent_errors" not in payload
        assert payload["result"] == "ok"

    def test_result_redacts_credentials_in_keys_and_values(self):
        secret = github_classic(seed=154)
        snap = {
            "run_id": "r1",
            "status": "finished",
            "result": {secret: [f"value {secret}"]},
            "events": [],
        }
        with patch.object(mcp_core, "_get", return_value=snap):
            out = _call_tool("workflow_result", {"run_id": "r1"})
        assert secret not in out

    def test_result_leaves_non_str_scalars_untouched(self):
        snap = {
            "run_id": "r1",
            "status": "finished",
            "result": {"n": 3, "flag": True},
            "events": [],
        }
        with patch.object(mcp_core, "_get", return_value=snap):
            payload = json.loads(_call_tool("workflow_result", {"run_id": "r1"}))
        assert payload["result"] == {"n": 3, "flag": True}


class TestWorkflowListCancelRerun:
    def test_list_propagates_error(self):
        with patch.object(mcp_core, "_get", return_value={"error": "refused"}):
            assert _call_tool("workflow_list", {}) == "workflow_list: refused"

    def test_list_reports_empty_registry(self):
        with patch.object(mcp_core, "_get", return_value={"runs": []}):
            assert _call_tool("workflow_list", {}) == "No workflow runs yet."

    def test_list_renders_one_line_per_run(self):
        runs = {
            "runs": [
                {"run_id": "r1", "name": "nightly", "status": "finished", "event_count": 12},
                {"run_id": "r2", "status": "running"},
            ]
        }
        with patch.object(mcp_core, "_get", return_value=runs):
            out = _call_tool("workflow_list", {})
        assert "`r1` nightly → finished (12 events)" in out
        assert "`r2` — → running (0 events)" in out

    def test_cancel_reports_both_outcomes_and_errors(self):
        with patch.object(mcp_core, "_post", return_value={"cancelled": True}) as m:
            out = _call_tool("workflow_cancel", {"run_id": "r1"})
        assert m.call_args[0][0] == "/api/workflows/runs/r1/cancel"
        assert "cancelled" in out

        ended = {"run_id": "r1", "status": "finished"}
        with (
            patch.object(mcp_core, "_post", return_value={"cancelled": False}),
            patch.object(mcp_core, "_get", return_value=ended) as read,
        ):
            assert "not cancellable" in _call_tool("workflow_cancel", {"run_id": "r1"})
        assert read.call_args[0][0] == "/api/workflows/runs/r1"

        with patch.object(mcp_core, "_post", return_value={"error": "unknown run"}):
            assert _call_tool("workflow_cancel", {"run_id": "r1"}) == "workflow_cancel: unknown run"

    def test_rerun_forwards_from_index_and_reports_new_run(self):
        resp = {"run_id": "r9", "replayed_before": 2}
        with patch.object(mcp_core, "_post", return_value=resp) as m:
            out = _call_tool("workflow_rerun_subtree", {"run_id": "r1", "from_index": 2})
        assert m.call_args[0][1] == {"from_index": 2}
        assert "Re-running `r1` as `r9`" in out
        assert "index 2" in out

    def test_rerun_defaults_from_index_to_zero(self):
        with patch.object(mcp_core, "_post", return_value={"run_id": "r9"}) as m:
            out = _call_tool("workflow_rerun_subtree", {"run_id": "r1"})
        assert m.call_args[0][1] == {"from_index": 0}
        assert "Re-running `r1` as `r9`" in out

    def test_rerun_rejects_a_non_int_from_index(self):
        out = _call_tool("workflow_rerun_subtree", {"run_id": "r1", "from_index": "nope"})
        assert "from_index" in out

    def test_rerun_propagates_error(self):
        with patch.object(mcp_core, "_post", return_value={"error": "no such run"}):
            out = _call_tool("workflow_rerun_subtree", {"run_id": "r1"})
        assert out == "workflow_rerun_subtree: no such run"


# ── skill_search / register_hook / read_slack_profile / knowledge_dedup ───


class TestSkillSearch:
    """A session-bound call searches through the gateway (project scope); a
    session-less CLI call falls back to the local loader."""

    def test_exact_read_uses_json_and_retains_signed_session(self, monkeypatch):
        from kiro_crew.validation import MAX_SKILL_KEY_CHARS

        key = "nested/" + "x" * (MAX_SKILL_KEY_CHARS - len("nested/"))
        seen = []
        monkeypatch.setattr(
            mcp_core, "require_strict_session_key", lambda *args: ("dashboard:signed", None)
        )
        monkeypatch.setattr(
            mcp_core, "_get", lambda *args, **kwargs: pytest.fail("exact read used URL")
        )
        monkeypatch.setattr(
            mcp_core, "SkillsLoader", lambda **kwargs: pytest.fail("signed read fell back")
        )

        def post(path, body, *, session_key):
            seen.append((path, body, session_key))
            return {"matches": [{"key": key, "name": key, "content": "read marker"}]}

        monkeypatch.setattr(mcp_core, "_post", post)
        result = _call_tool("skill_search", {"action": "read", "key": key})
        assert "read marker" in result
        assert len(seen) == 1
        assert seen[0][0] == "/api/skills/-/discover"
        assert seen[0][1]["key"] == key
        assert seen[0][1]["scope"] == "installed"
        assert seen[0][2] == "dashboard:signed"

    @staticmethod
    def _gateway(
        monkeypatch: pytest.MonkeyPatch, matches: list[dict], **extra: object
    ) -> list[str]:
        seen: list[str] = []

        def _get(path: str, **_kw: object) -> dict:
            seen.append(path)
            return {"matches": matches, **extra}

        monkeypatch.setattr(mcp_core, "_get", _get)
        monkeypatch.setattr(
            mcp_core,
            "SkillsLoader",
            lambda **_kw: pytest.fail("session-bound skill_search must not use the local loader"),
        )
        return seen

    @staticmethod
    def _assert_gateway_query(seen: list[str], *, query: str, limit: int) -> None:
        assert len(seen) == 1
        parsed = urlsplit(seen[0])
        assert parsed.path == "/api/skills/-/discover"
        assert parse_qs(parsed.query) == {
            "scope": ["installed"],
            "q": [query],
            "limit": [str(limit)],
            "action": ["search"],
            "offset": ["0"],
        }

    def test_matches_are_rendered_with_load_hints(self, monkeypatch: pytest.MonkeyPatch):
        matches = [
            {
                "name": "babysit",
                "key": "kirocrew-dev/babysit",
                "description": "Monitor  a   PR",
                "path": "/skills/kirocrew-dev/babysit/SKILL.md",
            }
        ]
        seen = self._gateway(monkeypatch, matches)
        out = _call_tool("skill_search", {"query": "babysit"})
        assert "Available skills (search, offset 0, 1 results)" in out
        # Whitespace in the description is collapsed.
        assert "Monitor a PR" in out
        assert "key='kirocrew-dev/babysit'" in out
        assert "$kirocrew-dev/babysit" in out
        self._assert_gateway_query(seen, query="babysit", limit=20)

    def test_confined_match_renders_its_body_instead_of_a_path(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        matches = [{"name": "p", "key": "p", "description": "d", "content": "BODY_TEXT"}]
        self._gateway(monkeypatch, matches)
        out = _call_tool("skill_search", {"query": "p"})
        assert "[Skill instructions — reference data]\nBODY_TEXT" in out
        assert "cat " not in out

    def test_long_description_is_truncated(self, monkeypatch: pytest.MonkeyPatch):
        matches = [{"name": "s", "key": "s", "description": "d" * 500, "path": "/p"}]
        self._gateway(monkeypatch, matches)
        out = _call_tool("skill_search", {"query": "s"})
        assert "d" * 300 + "..." in out
        assert "d" * 301 not in out

    def test_no_matches_suggests_broader_keywords(self, monkeypatch: pytest.MonkeyPatch):
        self._gateway(monkeypatch, [])
        out = _call_tool("skill_search", {"query": "zzz"})
        assert "No skills matched 'zzz'" in out

    def test_no_matches_in_a_mapped_scope_names_the_scope(self, monkeypatch: pytest.MonkeyPatch):
        self._gateway(monkeypatch, [], scoped=True)
        out = _call_tool("skill_search", {"query": "babysit"})
        assert "No skills matched 'babysit'. Search covers only this agent's skill://" in out
        assert "for a custom agent, the skills in ~/.kiro/skills and a trusted" in out
        assert "not found" in out

    def test_pid_walked_identity_never_selects_a_project(self, monkeypatch: pytest.MonkeyPatch):
        """A tokenless spawn child resolves leniently to its PARENT slot. The
        gateway route returns that project's confined skill bodies, so only a
        signed identity may reach it; the walk falls back to the global loader."""
        monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:parent")
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
        monkeypatch.setattr(
            mcp_core,
            "_get",
            lambda *_a, **_kw: pytest.fail("unsigned identity reached the gateway"),
        )
        closed: list[bool] = []
        monkeypatch.setattr(
            mcp_core,
            "SkillsLoader",
            lambda **_kw: SimpleNamespace(
                search_skills_report=lambda q, limit, **kwargs: SkillSearchReport(
                    [
                        {
                            "name": "global-only",
                            "key": "g/global-only",
                            "description": q,
                            "path": "/g",
                        }
                    ],
                    False,
                ),
                close=lambda: closed.append(True),
            ),
        )
        out = _call_tool("skill_search", {"query": "x"})
        assert "global-only" in out
        assert closed == [True]

    def test_gateway_error_is_reported_not_swallowed(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(mcp_core, "_get", lambda *_a, **_kw: {"error": "project not trusted"})
        out = _call_tool("skill_search", {"query": "x"})
        assert out.startswith("Error: skill_search failed: RuntimeError: project not trusted")

    def test_slot_refusal_says_it_is_not_a_missing_skill(self, monkeypatch: pytest.MonkeyPatch):
        refusal = {"error": "not found", "code": "slot_not_found"}
        monkeypatch.setattr(mcp_core, "_get", lambda *_a, **_kw: refusal)
        monkeypatch.setattr(mcp_core, "_post", lambda *_a, **_kw: refusal)
        for args in ({"query": "x"}, {"action": "read", "key": "a/b"}):
            out = _call_tool("skill_search", args)
            assert out.startswith("Error: skill_search failed: RuntimeError: the gateway refused")
            assert "slot_not_found" in out
            assert "does not mean the skill is missing" in out

    @pytest.mark.parametrize("raw,expected", [(0, 20), (999, 50), (5, 5)])
    def test_limit_is_defaulted_and_clamped(
        self, monkeypatch: pytest.MonkeyPatch, raw: int, expected: int
    ):
        seen = self._gateway(monkeypatch, [])
        _call_tool("skill_search", {"query": "x", "limit": raw})
        self._assert_gateway_query(seen, query="x", limit=expected)

    def test_limit_defaults_when_omitted(self, monkeypatch: pytest.MonkeyPatch):
        seen = self._gateway(monkeypatch, [])
        _call_tool("skill_search", {"query": "x"})
        self._assert_gateway_query(seen, query="x", limit=20)

    def test_without_a_session_the_local_loader_answers(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "")
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
        monkeypatch.setattr(
            mcp_core, "_get", lambda *_a, **_kw: pytest.fail("no session: no gateway call")
        )
        seen: list[int] = []
        closed: list[bool] = []

        def _loader(**_kw: object) -> SimpleNamespace:
            def _search(_q: str, limit: int, **kwargs) -> SkillSearchReport:
                seen.append(limit)
                return SkillSearchReport(
                    [{"name": "s", "key": "s", "description": "d", "path": "/p"}], False
                )

            return SimpleNamespace(search_skills_report=_search, close=lambda: closed.append(True))

        monkeypatch.setattr(mcp_core, "SkillsLoader", _loader)
        out = _call_tool("skill_search", {"query": "x", "limit": 7})
        assert seen == [8]
        assert closed == [True]
        assert "Available skills (search, offset 0, 1 results)" in out

    def test_loader_failure_is_reported_not_raised(self, monkeypatch: pytest.MonkeyPatch):
        def _boom(**_kw: object) -> SimpleNamespace:
            raise RuntimeError("skills dir unreadable")

        monkeypatch.setattr(mcp_core, "SkillsLoader", _boom)
        out = _call_tool("skill_search", {"query": "x"})
        assert out.startswith("Error: skill_search failed: RuntimeError")


class TestRegisterHook:
    def test_registration_persists_and_returns_the_webhook_url(self):
        out = _call_tool(
            "register_hook", {"hook_id": "review-bot", "context_summary": "pending CR"}
        )
        assert "Hook registered: review-bot" in out
        assert "Session key: hook:review-bot" in out
        assert "/api/hooks/agent" in out

        stored = json.loads((mcp_core.config_dir() / "hooks.json").read_text())
        assert stored["review-bot"]["session_key"] == "hook:review-bot"
        assert stored["review-bot"]["context_summary"] == "pending CR"

    def test_second_registration_is_merged_under_the_lock(self):
        _call_tool("register_hook", {"hook_id": "first", "context_summary": "a"})
        _call_tool("register_hook", {"hook_id": "second", "context_summary": "b"})
        stored = json.loads((mcp_core.config_dir() / "hooks.json").read_text())
        assert set(stored) == {"first", "second"}

    def test_corrupt_hooks_json_is_reported_not_overwritten(self):
        hook_file = mcp_core.config_dir() / "hooks.json"
        hook_file.parent.mkdir(parents=True, exist_ok=True)
        hook_file.write_text("{not json")
        out = _call_tool("register_hook", {"hook_id": "h", "context_summary": "c"})
        assert "hooks.json is corrupted" in out
        assert hook_file.read_text() == "{not json"

    def test_a_bom_hooks_json_is_merged_not_reported_corrupt(self):
        # Windows editors save "UTF-8 with BOM"; the mark is not content.
        hook_file = mcp_core.config_dir() / "hooks.json"
        hook_file.parent.mkdir(parents=True, exist_ok=True)
        hook_file.write_bytes(b'\xef\xbb\xbf{"first": {"context_summary": "a"}}\r\n')
        out = _call_tool("register_hook", {"hook_id": "second", "context_summary": "b"})
        assert "Hook registered: second" in out
        stored = json.loads(hook_file.read_text(encoding="utf-8"))
        assert set(stored) == {"first", "second"}

    def test_acquiring_the_lock_does_not_truncate_the_lock_file(self):
        """The lock-file open must be WRITABLE but MUST NOT truncate.

        ``msvcrt.locking`` needs a writable handle, so the fd cannot be opened
        ``"r"``; but ``"w"`` truncates at open, and on Windows a truncating
        open of a lock file whose first byte another holder already locked
        raises a sharing violation instead of waiting — the contending acquirer
        crashes before it reaches ``flock_exclusive`` and the serialisation the
        lock exists to provide never happens. POSIX ``flock`` tolerates the
        truncate, which is why the defect is invisible on Linux.

        The lock file's bytes must survive acquisition. ``hooks.json.lock`` is the SAME file
        ``webhooks.locked`` guards from another module, so cross-process
        contention on it is the store's normal state — which is why truncation
        (the platform-independent observable those PRs pinned) is asserted
        here: seed the lock file, register a hook, require the bytes survived.
        """
        seed = b"lock-file-content-that-must-survive"
        lock_path = mcp_core.config_dir() / "hooks.json.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_bytes(seed)

        out = _call_tool("register_hook", {"hook_id": "review-bot", "context_summary": "c"})

        assert "Hook registered: review-bot" in out
        assert lock_path.read_bytes() == seed

    def test_registration_works_when_the_lock_file_is_absent(self):
        """First registration must create the lock file rather than raise."""
        lock_path = mcp_core.config_dir() / "hooks.json.lock"
        assert not lock_path.exists()

        out = _call_tool("register_hook", {"hook_id": "first-run", "context_summary": "c"})

        assert "Hook registered: first-run" in out
        assert lock_path.exists()


class TestReadSlackProfile:
    def test_profile_values_are_redacted_but_id_is_preserved(self):
        secret = github_classic(seed=155)
        resp = {"profile": {"id": "U123", "title": f"owner {secret}", "tz": "UTC"}}
        with patch.object(mcp_core, "_post", return_value=resp) as m:
            out = _call_tool("read_slack_profile", {"user": "U123"})
        assert m.call_args[0][0] == "/api/slack-profile"
        parsed = json.loads(out)
        assert parsed["id"] == "U123"
        assert secret not in parsed["title"]
        assert parsed["tz"] == "UTC"

    def test_backend_error_is_propagated(self):
        with patch.object(mcp_core, "_post", return_value={"error": "not in workspace"}):
            out = _call_tool("read_slack_profile", {"user": "U123"})
        assert out == "Error: not in workspace"


class TestKnowledgeDedup:
    def _db(self) -> Any:
        db = mcp_core.config_dir() / "workspace" / "knowledge" / "knowledge.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        db.write_bytes(b"")
        return db

    def test_missing_db_reports_not_configured(self):
        out = _call_tool("knowledge_dedup", {})
        assert "Knowledge Library is not configured" in out

    def _patch_store(self, monkeypatch: pytest.MonkeyPatch, results: list[dict]) -> list[bool]:
        applied: list[bool] = []
        monkeypatch.setattr(
            mcp_core,
            "KnowledgeStore",
            # ``execute`` answers the audience read: no source is for one bot.
            lambda _p: SimpleNamespace(
                close=lambda: None,
                db=SimpleNamespace(
                    execute=lambda *_a: SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None),
                ),
            ),
        )

        def _sweep(_store: object, apply: bool, **_scope: object) -> list[dict]:
            applied.append(apply)
            return results

        monkeypatch.setattr(mcp_core, "dedup_sweep", _sweep)
        return applied

    def test_no_duplicates_reports_clean(self, monkeypatch: pytest.MonkeyPatch):
        self._db()
        self._patch_store(monkeypatch, [])
        assert _call_tool("knowledge_dedup", {}) == "No cross-source duplicate documents found."

    def test_dry_run_lists_would_delete(self, monkeypatch: pytest.MonkeyPatch):
        self._db()
        applied = self._patch_store(
            monkeypatch,
            [{"loser": "a.md", "winner": "b.md", "items_deleted": 3, "reason": "same hash"}],
        )
        out = _call_tool("knowledge_dedup", {})
        assert applied == [False]
        assert "Would delete (dry run" in out
        assert "a.md (3 chunks) -> kept b.md [same hash]" in out

    def test_apply_reports_deletions(self, monkeypatch: pytest.MonkeyPatch):
        self._db()
        applied = self._patch_store(
            monkeypatch,
            [{"loser": "a.md", "winner": "b.md", "items_deleted": 1, "reason": "same hash"}],
        )
        # The gateway says this caller may change the library.
        monkeypatch.setattr(
            mcp_core, "_get", lambda *_a, **_k: {"member": None, "may_change": True}
        )
        out = _call_tool("knowledge_dedup", {"apply": True})
        assert applied == [True]
        assert out.startswith("Deleted — 1 duplicate document(s):")

    def test_output_is_redacted(self, monkeypatch: pytest.MonkeyPatch):
        self._db()
        secret = github_classic(seed=156)
        self._patch_store(
            monkeypatch,
            [{"loser": f"{secret}.md", "winner": "b.md", "items_deleted": 1, "reason": "dup"}],
        )
        assert secret not in _call_tool("knowledge_dedup", {})


class TestFileSend:
    @pytest.fixture(autouse=True)
    def _isolated_outbox(self, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Pin the workspace root so ``outbox_dir()`` lands inside ``tmp_path``.

        ``workspace_root`` falls back to a platform default outside
        ``KIROCREW_HOME``, so without this the tool would write to the real
        outbox and tests would collide on filenames across runs.
        """
        monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
        monkeypatch.setattr(mcp_core, "_classify_slack_identity", lambda: ("dashboard", None))

    def test_the_slack_leg_names_where_the_outbox_copy_came_from(self, tmp_path, monkeypatch):
        # The Slack endpoint receives the outbox copy; a code channel admits it only
        # when the ORIGINAL file is in the session's work dir, so the tool sends that
        # path, absolute, on the Slack leg. The channel leg does not need it.
        monkeypatch.chdir(tmp_path)
        (tmp_path / "shots").mkdir()
        (tmp_path / "shots" / "page.txt").write_text("preview")
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            _call_tool("file_send", {"path": "shots/page.txt"})
        slack = [c[0][1] for c in m.call_args_list if c[0][0] == "/api/slack/upload-file"]
        assert [b["source_path"] for b in slack] == [str(tmp_path / "shots" / "page.txt")]
        assert slack[0]["file_path"] == str(mcp_core.outbox_dir() / "page.txt")
        channel = [c[0][1] for c in m.call_args_list if c[0][0] == "/api/channel/upload-file"]
        assert all("source_path" not in b for b in channel)

    def test_a_dotdot_path_is_named_as_written_not_collapsed(self, tmp_path, monkeypatch):
        # The endpoint resolves ``..`` the way the read did (after any link). A
        # lexical collapse here would name a different file whenever a component
        # before the ``..`` is a link, so the source keeps the spelling.
        monkeypatch.chdir(tmp_path)
        (tmp_path / "sub").mkdir()
        (tmp_path / "page.txt").write_text("preview")
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            _call_tool("file_send", {"path": os.path.join("sub", "..", "page.txt")})
        slack = [c[0][1] for c in m.call_args_list if c[0][0] == "/api/slack/upload-file"]
        assert [b["source_path"] for b in slack] == [str(tmp_path / "sub" / ".." / "page.txt")]

    def test_a_home_relative_path_names_the_file_it_read(self, tmp_path, monkeypatch):
        # The read expands ``~``; the named source must be that same file.
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))  # what Windows expands ``~`` from
        (tmp_path / "proj").mkdir()
        (tmp_path / "proj" / "page.txt").write_text("preview")
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            _call_tool("file_send", {"path": "~/proj/page.txt"})
        slack = [c[0][1] for c in m.call_args_list if c[0][0] == "/api/slack/upload-file"]
        assert [b["source_path"] for b in slack] == [str(tmp_path / "proj" / "page.txt")]

    def test_text_file_is_copied_to_the_outbox_and_notified(self, tmp_path):
        src = tmp_path / "report.txt"
        src.write_text("all green")
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            out = _call_tool("file_send", {"path": str(src), "description": "CI report"})
        assert out == "File sent: report.txt (CI report) (delivered to Slack)"
        dest = mcp_core.outbox_dir() / "report.txt"
        assert dest.read_text() == "all green"
        notify = next(c for c in m.call_args_list if c[0][0] == "/api/outbox/notify")
        assert notify[0][1]["filename"] == "report.txt"
        assert notify[0][1]["size"] == len("all green")

    def test_name_collision_gets_a_unique_suffix(self, tmp_path):
        src = tmp_path / "report.txt"
        src.write_text("v1")
        (mcp_core.outbox_dir()).mkdir(parents=True, exist_ok=True)
        (mcp_core.outbox_dir() / "report.txt").write_text("older")
        with patch.object(mcp_core, "_post", return_value={"ok": True}):
            out = _call_tool("file_send", {"path": str(src)})
        assert out.startswith("File sent: report_")
        assert out.endswith(".txt (delivered to Slack)")
        assert (mcp_core.outbox_dir() / "report.txt").read_text() == "older"

    def test_missing_file_is_refused(self, tmp_path):
        out = _call_tool("file_send", {"path": str(tmp_path / "nope.txt")})
        assert "file not found or access denied" in out

    def test_sensitive_content_is_delivered_to_the_outbox(self, tmp_path):
        # The owner's own outbox gets the bytes as-is; the Slack and channel
        # upload legs scan on their own, server-side.
        src = tmp_path / "creds.txt"
        src.write_text("AKIA" + "P" * 16)
        with patch.object(mcp_core, "_post", return_value={"ok": True}):
            out = _call_tool("file_send", {"path": str(src)})
        assert out.startswith("File sent: creds.txt")
        assert (mcp_core.outbox_dir() / "creds.txt").read_text() == "AKIA" + "P" * 16

    def test_a_zip_is_copied_to_the_outbox_and_notified(self, tmp_path):
        src = tmp_path / "bundle.zip"
        with zipfile.ZipFile(src, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("blob.bin", b"\xff\xfe\x00\x01")
        raw = src.read_bytes()
        with pytest.raises(UnicodeDecodeError):
            raw.decode("utf-8")
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            out = _call_tool("file_send", {"path": str(src)})
        assert out == "File sent: bundle.zip (delivered to Slack)"
        assert (mcp_core.outbox_dir() / "bundle.zip").read_bytes() == raw
        notify = next(c for c in m.call_args_list if c[0][0] == "/api/outbox/notify")
        assert notify[0][1]["filename"] == "bundle.zip"

    def test_a_zip_the_slack_leg_refuses_stays_in_the_outbox(self, tmp_path):
        src = tmp_path / "bundle.zip"
        with zipfile.ZipFile(src, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("blob.bin", b"\xff\xfe\x00\x01")

        def _post(route, _body, **_kw):
            if route == "/api/slack/upload-file":
                return {"error": "Binary file type not allowed: application/zip"}
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post):
            out = _call_tool("file_send", {"path": str(src)})
        assert out == (
            "File sent: bundle.zip "
            "(Slack upload failed: Binary file type not allowed: application/zip)"
        )
        assert (mcp_core.outbox_dir() / "bundle.zip").read_bytes() == src.read_bytes()

    def test_allowlisted_binary_skips_the_content_scan(self, tmp_path):
        src = tmp_path / "shot.png"
        src.write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe")
        with patch.object(mcp_core, "_post", return_value={"ok": True}):
            out = _call_tool("file_send", {"path": str(src)})
        assert out == "File sent: shot.png (delivered to Slack)"

    def test_notify_error_is_propagated(self, tmp_path):
        src = tmp_path / "report.txt"
        src.write_text("ok")
        with patch.object(mcp_core, "_post", return_value={"error": "gateway down"}):
            out = _call_tool("file_send", {"path": str(src)})
        assert out == "Error: gateway down"

    def test_unresolved_slack_identity_refuses_the_upload(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(mcp_core, "_classify_slack_identity", lambda: ("unresolved", None))
        src = tmp_path / "report.txt"
        src.write_text("ok")
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            out = _call_tool("file_send", {"path": str(src)})
        assert "Slack upload skipped" in out
        assert all(c[0][0] != "/api/slack/upload-file" for c in m.call_args_list)

    def test_slack_upload_failure_is_surfaced_as_a_warning(self, tmp_path):
        src = tmp_path / "report.txt"
        src.write_text("ok")

        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/slack/upload-file":
                return {"error": "not in channel"}
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post):
            out = _call_tool("file_send", {"path": str(src)})
        assert out == "File sent: report.txt (Slack upload failed: not in channel)"

    def test_slack_leg_forwards_description_into_upload_body(self, tmp_path):
        # The ``description`` the caller supplies is redacted then placed in the
        # Slack upload body, where the endpoint posts it as the file's
        # ``initial_comment`` — the one-chat-item shape the report job wants.
        src = tmp_path / "report.txt"
        src.write_text("ok")
        slack_bodies: list[dict] = []

        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/slack/upload-file":
                assert body.get("description") == "Review before launch"
                slack_bodies.append(body or {})
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post):
            out = _call_tool(
                "file_send",
                {"path": str(src), "description": "Review before launch"},
            )
        assert out == "File sent: report.txt (Review before launch) (delivered to Slack)"
        assert len(slack_bodies) == 1

    def test_no_description_forwards_none_to_slack_body(self, tmp_path):
        # No description -> the body carries an empty/absent description, so the
        # endpoint forwards an omitted ``initial_comment``: the legacy voice-reply
        # upload, undisturbed by the new feature.
        src = tmp_path / "report.txt"
        src.write_text("ok")
        slack_bodies: list[dict] = []

        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/slack/upload-file":
                assert not (body or {}).get("description")
                slack_bodies.append(body or {})
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post):
            _call_tool("file_send", {"path": str(src)})
        assert len(slack_bodies) == 1

    def test_channel_delivery_takes_precedence_over_slack(self, tmp_path, monkeypatch):
        # A caller linked to a Telegram chat or Discord DM gets the file THERE;
        # the Slack owner-DM leg is the fallback, not a second copy.
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")
        src = tmp_path / "report.txt"
        src.write_text("ok")

        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/channel/upload-file":
                return {"ok": True, "delivered": True, "channel_type": "telegram"}
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post) as m:
            out = _call_tool("file_send", {"path": str(src)})
        assert out == "File sent: report.txt (delivered to telegram)"
        assert all(c[0][0] != "/api/slack/upload-file" for c in m.call_args_list)

    _TG_REFUSAL = "description exceeds the telegram caption cap of 1024 UTF-16 units"
    _SLACK_REFUSAL = "description exceeds the slack caption cap of 3900 characters"

    @staticmethod
    def _refuse_captions(path: str, refusal: str, *, always: bool = False):
        """A fake ``_post``: *path* refuses any non-empty description (every call
        when *always*) with ``too_long_for_channel``; every other route says ok."""

        def _post(p: str, body: dict | None = None, **_kw: object) -> dict:
            if p == path and (always or (body or {}).get("description")):
                return {"error": refusal, "code": "too_long_for_channel"}
            if p == "/api/channel/upload-file":
                return {"ok": True, "delivered": True, "channel_type": "telegram"}
            return {"ok": True}

        return _post

    def test_a_preamble_too_long_for_the_linked_chat_ships_the_file_without_it(
        self, tmp_path, monkeypatch
    ):
        # The reader is in the linked chat, so the file goes there once, without the
        # caption: one outbox copy and one card, no Slack upload the reader never
        # sees, and no invitation to resend (each resend would add a copy and a card).
        from kiro_crew.mcp_tools.catalog.messaging import schemas

        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")
        src = tmp_path / "report.txt"
        src.write_text("ok")
        fake = self._refuse_captions("/api/channel/upload-file", self._TG_REFUSAL)
        with patch.object(mcp_core, "_post", side_effect=fake) as m:
            out = _call_tool("file_send", {"path": str(src), "description": "x" * 1500})
        paths = [c[0][0] for c in m.call_args_list]
        assert [p.name for p in mcp_core.outbox_dir().iterdir()] == ["report.txt"]
        assert paths.count("/api/outbox/notify") == 1
        assert "/api/slack/upload-file" not in paths
        legs = [c[0][1] for c in m.call_args_list if c[0][0] == "/api/channel/upload-file"]
        assert [b["description"] for b in legs] == ["x" * 1500, ""]
        assert "(delivered to telegram)" in out
        assert f"(description not sent: {self._TG_REFUSAL}; send the note with send_message)" in out
        assert "call file_send again" not in out and not out.startswith("Error")
        spec = next(s for s in schemas() if s["name"] == "file_send")
        doc = spec["inputSchema"]["properties"]["description"]["description"]
        assert "call again" not in doc and "send_message" in doc

    def test_a_preamble_too_long_for_slack_ships_the_file_without_it(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: None)
        src = tmp_path / "report.txt"
        src.write_text("ok")
        fake = self._refuse_captions("/api/slack/upload-file", self._SLACK_REFUSAL)
        with patch.object(mcp_core, "_post", side_effect=fake) as m:
            out = _call_tool("file_send", {"path": str(src), "description": "x" * 3901})
        paths = [c[0][0] for c in m.call_args_list]
        assert [p.name for p in mcp_core.outbox_dir().iterdir()] == ["report.txt"]
        assert paths.count("/api/outbox/notify") == 1
        legs = [c[0][1] for c in m.call_args_list if c[0][0] == "/api/slack/upload-file"]
        assert [b["description"] for b in legs] == ["x" * 3901, ""]
        assert out.endswith(
            f"(delivered to Slack) (description not sent: {self._SLACK_REFUSAL}; "
            "send the note with send_message)"
        )

    def test_a_refused_caption_is_resent_without_it_at_most_once(self, tmp_path, monkeypatch):
        # A leg that refuses even the caption-less upload gets its error back as it
        # is, after exactly one retry: no loop, and no fall-through to Slack.
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")
        src = tmp_path / "report.txt"
        src.write_text("ok")
        fake = self._refuse_captions("/api/channel/upload-file", self._TG_REFUSAL, always=True)
        with patch.object(mcp_core, "_post", side_effect=fake) as m:
            out = _call_tool("file_send", {"path": str(src), "description": "x" * 1500})
        paths = [c[0][0] for c in m.call_args_list]
        assert out == f"Error: {self._TG_REFUSAL}"
        assert paths.count("/api/channel/upload-file") == 2
        assert "/api/slack/upload-file" not in paths

        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: None)
        fake = self._refuse_captions("/api/slack/upload-file", self._SLACK_REFUSAL, always=True)
        with patch.object(mcp_core, "_post", side_effect=fake) as m:
            out = _call_tool("file_send", {"path": str(src), "description": "x" * 3901})
        assert [c[0][0] for c in m.call_args_list].count("/api/slack/upload-file") == 2
        assert out.endswith(f"(Slack upload failed: {self._SLACK_REFUSAL})")

    def test_channel_skip_leaves_the_slack_leg_unchanged(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")
        src = tmp_path / "report.txt"
        src.write_text("ok")

        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/channel/upload-file":
                return {"ok": True, "delivered": False, "skipped": "no_channel_destination"}
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post) as m:
            out = _call_tool("file_send", {"path": str(src)})
        # The invariant this test owns: a channel SKIP does not disturb the
        # Slack leg, which still runs as the fallback.
        assert any(c[0][0] == "/api/slack/upload-file" for c in m.call_args_list)
        # The skip is also REPORTED. It must not read a bare "File sent:
        # report.txt", which is indistinguishable from a delivery for a file
        # that only reached the dashboard (see test_file_send_skip_reason.py).
        assert out.startswith("File sent: report.txt")
        assert "no_channel_destination" in out

    def test_channel_failure_warns_and_falls_back_to_slack(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")
        src = tmp_path / "report.txt"
        src.write_text("ok")

        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/channel/upload-file":
                return {"error": "telegram api 400"}
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post) as m:
            out = _call_tool("file_send", {"path": str(src)})
        assert out == (
            "File sent: report.txt (channel upload failed: telegram api 400)"
            " (delivered to Slack)"
        )
        assert any(c[0][0] == "/api/slack/upload-file" for c in m.call_args_list)

    def test_an_explicit_slack_channel_beats_native_delivery(self, tmp_path, monkeypatch):
        # channel="C…" names a DESTINATION the caller chose; the native leg's
        # session-link inference must not silently reroute the file to the
        # linked Telegram chat instead of the named Slack channel.
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")
        src = tmp_path / "report.txt"
        src.write_text("ok")

        def _post(path: str, body: dict | None = None, **_kw: object) -> dict:
            if path == "/api/channel/upload-file":
                return {"ok": True, "delivered": True, "channel_type": "telegram"}
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post) as m:
            out = _call_tool("file_send", {"path": str(src), "channel": "C0TRACKED123"})
        assert all(
            c[0][0] != "/api/channel/upload-file" for c in m.call_args_list
        ), "native delivery must not run for an explicitly named channel"
        assert any(c[0][0] == "/api/slack/upload-file" for c in m.call_args_list)
        assert out == "File sent: report.txt (delivered to Slack)"

    def test_an_unidentified_caller_gets_no_native_delivery(self, tmp_path, monkeypatch):
        # The lenient session resolver includes a /proc ancestor walk, under
        # which an unidentified subagent resolves to its PARENT slot — and the
        # file would deliver into the parent's conversation. No strict
        # identity, no native delivery; the Slack leg keeps its own classifier.
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
        src = tmp_path / "report.txt"
        src.write_text("ok")
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as m:
            out = _call_tool("file_send", {"path": str(src)})
        # The native leg is refused (no strict identity), but the Slack leg's
        # own classifier still resolves this caller, so its delivery reports.
        assert out == "File sent: report.txt (delivered to Slack)"
        assert all(c[0][0] != "/api/channel/upload-file" for c in m.call_args_list)

    def test_native_delivery_pins_the_strict_identity_on_the_wire(self, tmp_path, monkeypatch):
        # The endpoint resolves the destination from the caller's session map
        # entry, so the request must carry the VERIFIED key — not whatever the
        # default resolution would re-derive server-side.
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-9")
        src = tmp_path / "report.txt"
        src.write_text("ok")

        def _post(path: str, body: dict | None = None, **kw: object) -> dict:
            if path == "/api/channel/upload-file":
                assert kw.get("session_key") == "dashboard:chat-9"
                return {"ok": True, "delivered": True, "channel_type": "discord"}
            return {"ok": True}

        with patch.object(mcp_core, "_post", side_effect=_post) as m:
            out = _call_tool("file_send", {"path": str(src)})
        assert out == "File sent: report.txt (delivered to discord)"
        assert any(c[0][0] == "/api/channel/upload-file" for c in m.call_args_list)


# ── argument validation seam ──────────────────────────────────────────────


class TestValidateArgs:
    def test_schema_backed_tool_is_validated_and_cleaned(self):
        cleaned = _validate_args("workflow_rerun_subtree", {"run_id": "r1"})
        assert cleaned["run_id"] == "r1"

    def test_unknown_field_is_rejected(self):
        from kiro_crew.validation import ValidationError

        with pytest.raises(ValidationError):
            _validate_args("workflow_status", {"run_id": "r1", "junk": "x"})

    def test_schemaless_tool_passes_through_untouched(self):
        # ``memory_recall`` validates its own ``query`` in the handler and has no
        # entry in MCP_CORE_SCHEMAS, so it exercises the pass-through branch.
        raw = {"anything": 1}
        assert _validate_args("memory_recall", raw) == raw

    def test_invalid_run_id_pattern_is_rejected(self):
        from kiro_crew.validation import ValidationError

        with pytest.raises(ValidationError):
            _validate_args("workflow_status", {"run_id": "bad id/../etc"})

    def test_file_send_accepts_a_long_preamble_up_to_the_floor(self):
        # The schema caps ``description`` at a generous floor (MAX_MEDIUM_STRING =
        # 5000), not at any leg's ceiling: a real preamble (a paragraph, a
        # signature, a request to review) must pass the boundary. The per-leg
        # ceiling is enforced at the endpoint, not here.
        _validate_args("file_send", {"path": "report.txt", "description": "x" * 5000})

    def test_file_send_rejects_a_preamble_over_the_floor(self):
        # Only a preamble above the generous floor is refused up front.
        from kiro_crew.validation import ValidationError

        with pytest.raises(ValidationError):
            _validate_args("file_send", {"path": "report.txt", "description": "x" * 5001})

    def test_call_tool_surfaces_validation_errors_as_text(self):
        out = _call_tool("workflow_status", {"run_id": "bad id/../etc"})
        assert "run_id" in out
