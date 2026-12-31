"""Tests for kiro_crew.validation — tool input/output validation."""

from __future__ import annotations

import os

import pytest
from named_cases_helpers import named_cases

from kiro_crew.validation import (
    ARTIFACT_SAVE_SCHEMA,
    CHANNEL_ID_RE,
    CRON_ADD_SCHEMA,
    FILE_READ_SCHEMA,
    FILE_WRITE_SCHEMA,
    LEARN_ADD_SCHEMA,
    SEND_MESSAGE_SCHEMA,
    SET_PROJECT_SCHEMA,
    SLACK_THREAD_TS_RE,
    SPAWN_RUN_SCHEMA,
    TASK_RUN_SCHEMA,
    FieldSpec,
    JsonRpcEnvelopeError,
    McpTextContent,
    ValidationError,
    build_tool_response,
    normalize_unicode,
    sanitize_json_values,
    sanitize_response,
    sanitize_string,
    strip_hidden_unicode,
    validate_api_body,
    validate_field,
    validate_jsonrpc_request,
    validate_jsonrpc_response,
    validate_mcp_tool_arguments,
    validate_string_field,
    validate_tool_args,
)

# ── String Sanitization ──


class TestStripHiddenUnicode:
    def test_preserves_normal_text(self):
        assert strip_hidden_unicode("hello world\nfoo") == "hello world\nfoo"

    def test_strips_zero_width_space(self):
        assert strip_hidden_unicode("he\u200bllo") == "hello"

    def test_preserves_zero_width_joiner(self):
        # ZWJ is script-essential where it can actually shape: it welds emoji
        # sequences and is required by Arabic / Persian / Indic text. Between
        # two ASCII characters it shapes nothing, so it is dropped there (that
        # is the credential-redaction bypass — see the credential test below).
        assert (
            strip_hidden_unicode("\U0001f468\u200d\U0001f469")
            == "\U0001f468\u200d\U0001f469"
        )
        assert strip_hidden_unicode("\u0915\u200d\u0937") == "\u0915\u200d\u0937"
        assert strip_hidden_unicode("a\u200db") == "ab"

    def test_preserves_zwnj_and_variation_selector(self):
        assert strip_hidden_unicode("\u0645\u06cc\u200c\u062e") == "\u0645\u06cc\u200c\u062e"
        assert strip_hidden_unicode("\u2764\ufe0f") == "\u2764\ufe0f"

    def test_format_chars_are_deny_by_default(self):
        # Cf is fail-closed: only ZWNJ/ZWJ/LRM/RLM are allowed through, so a
        # format character nobody enumerated is stripped rather than silently
        # becoming an evasion vector.
        for ch in (
            "\u00ad",  # SOFT HYPHEN
            "\u180e",  # MONGOLIAN VOWEL SEPARATOR
            "\u2063",  # INVISIBLE SEPARATOR
            "\u2060",  # WORD JOINER
            "\ufff9",  # INTERLINEAR ANNOTATION ANCHOR
        ):
            assert ch not in strip_hidden_unicode(f"a{ch}b"), f"{ch!r} should be stripped"

    def test_shaping_marks_need_a_non_ascii_neighbour(self):
        # The four allowlisted marks shape NON-ASCII text, so between two ASCII
        # characters they have no rendering effect and are dropped.
        for ch in ("\u200c", "\u200d", "\u200e", "\u200f"):
            assert strip_hidden_unicode(f"a{ch}b") == "ab", f"{ch!r} between ASCII"
            assert strip_hidden_unicode(f"\u0645{ch}\u062e") == f"\u0645{ch}\u062e"
            assert strip_hidden_unicode(f"{ch}abc") == "abc", f"leading {ch!r}"
            assert strip_hidden_unicode(f"abc{ch}") == "abc", f"trailing {ch!r}"

    def test_marks_cannot_vouch_for_each_other(self):
        # "\u200d".isascii() is False, so a RUN of shaping marks would let each
        # one qualify as the next one's non-ASCII neighbour and all of them
        # survive inside an ASCII credential. The neighbour test skips over
        # adjacent marks, and runs after the other hidden characters are
        # already removed, so a stripped character cannot vouch either.
        clean = "AKIAIOSFODNN7EXAMPLE"
        for spike in (
            "\u200d\u200d",  # doubled ZWJ
            "\u200d\u200c\u200e",  # mixed run of three
            "\u200b\u200d",  # stripped ZWSP then ZWJ
            "\ufeff\u200c",  # stripped BOM then ZWNJ
            "\u202e\u200d",  # stripped bidi override then ZWJ
        ):
            assert strip_hidden_unicode(f"AKIA{spike}IOSFODNN7EXAMPLE") == clean, spike
        # A doubled joiner between real emoji is still legitimate and survives.
        emoji = "\U0001f468\u200d\u200d\U0001f469"
        assert strip_hidden_unicode(emoji) == emoji

    def test_invisible_cannot_hide_a_credential_from_redaction(self):
        # This sanitizer runs BEFORE credential redaction, so an invisible
        # character embedded in a credential must not survive to defeat the
        # redaction patterns and carry a recoverable secret into the dashboard
        # or the notification JSONL. Covers the allowlisted shaping marks too:
        # a credential is ASCII, so they have no neighbour that justifies them.
        clean = "AKIAIOSFODNN7EXAMPLE"
        for ch in (
            "\u200b",  # ZWSP
            "\u2063",  # invisible separator
            "\ufeff",  # BOM
            "\u00ad",  # soft hyphen
            "\u200c",  # ZWNJ — allowlisted, but not between ASCII
            "\u200d",  # ZWJ — same
            "\u200e",  # LRM — same
            "\u200f",  # RLM — same
        ):
            spiked = f"AKIA{ch}IOSFODNN7EXAMPLE"
            assert strip_hidden_unicode(spiked) == clean, f"{ch!r} survived"

    def test_strips_bom(self):
        assert strip_hidden_unicode("\ufeffhello") == "hello"

    def test_strips_directional_overrides(self):
        assert strip_hidden_unicode("a\u202eb\u202c") == "ab"

    def test_preserves_tab_and_newline(self):
        assert strip_hidden_unicode("a\tb\nc") == "a\tb\nc"

    def test_strips_null_byte(self):
        assert strip_hidden_unicode("a\x00b") == "ab"

    def test_preserves_emoji(self):
        assert strip_hidden_unicode("hello 🦞") == "hello 🦞"

    def test_preserves_cjk(self):
        assert strip_hidden_unicode("你好世界") == "你好世界"


class TestNormalizeUnicode:
    def test_nfc_normalization(self):
        # é as combining sequence → single codepoint
        assert normalize_unicode("e\u0301") == "\u00e9"

    def test_already_nfc(self):
        assert normalize_unicode("café") == "café"


class TestSanitizeString:
    def test_full_pipeline(self):
        # BOM + zero-width + combining + trailing space
        result = sanitize_string("\ufeffhe\u200bllo\u0301 ")
        assert result == "helló"

    def test_empty_string(self):
        assert sanitize_string("") == ""

    def test_only_hidden_chars(self):
        # ZWSP is always dropped. ZWNJ/ZWJ shape neighbouring non-ASCII text,
        # and a string of nothing but marks has no such neighbour, so it
        # collapses to empty rather than keeping decorative invisibles.
        assert sanitize_string("\u200b") == ""
        assert sanitize_string("\u200b\u200c\u200d") == ""
        # Beside real script they survive.
        assert sanitize_string("\u0645\u200c\u062e") == "\u0645\u200c\u062e"

    def test_composes_across_stripped_format_char(self):
        assert sanitize_string("cafe\u00ad\u0301") == "caf\u00e9"

    @pytest.mark.parametrize("hidden", ["\u00ad", "\ufeff", "\u200b", "\u202e"])
    @pytest.mark.parametrize(
        "base,mark",
        [("e", "\u0301"), ("a", "\u0308"), ("n", "\u0303"), ("c", "\u0327")],
    )
    def test_idempotent_with_hidden_char_before_combining_mark(self, hidden, base, mark):
        once = sanitize_string(f"x{base}{hidden}{mark}y")
        assert sanitize_string(once) == once
        assert once == normalize_unicode(f"x{base}{mark}y")

    @pytest.mark.parametrize("ascii_after_nfc", ["\u212a", "\u037e", "\u1fef"])
    def test_shaping_mark_dropped_when_nfc_makes_neighbour_ascii(self, ascii_after_nfc):
        once = sanitize_string(f"AKIA{ascii_after_nfc}\u200dIOSFODNN7EXAMPLE")
        assert "\u200d" not in once
        assert sanitize_string(once) == once

    @pytest.mark.parametrize("raw", ["x\u200d\u00a0", "\u00a0\u200dAKIA", "AKIA\u200d\u3000"])
    def test_shaping_mark_dropped_when_edge_trim_leaves_ascii_neighbour(self, raw):
        once = sanitize_string(raw)
        assert "\u200d" not in once
        assert sanitize_string(once) == once

    def test_shaping_mark_kept_beside_non_ascii_edge(self):
        assert sanitize_string("\u0645\u200c \u00a0") == "\u0645\u200c"
        assert sanitize_string("\u3000\u200d\U0001f468") == "\u200d\U0001f468"

    def test_edge_runs_need_one_strip_pass(self, monkeypatch):
        import kiro_crew.validation as validation

        calls = []
        real = validation.strip_hidden_unicode

        def counting(text):
            calls.append(len(text))
            return real(text)

        monkeypatch.setattr(validation, "strip_hidden_unicode", counting)
        assert sanitize_string("a" + " \u200d\u00a0" * 2000) == "a"
        assert len(calls) == 1


class TestSanitizeJsonValues:
    def test_strips_hidden_chars_from_nested_values_and_keys(self):
        # A ``\u200b`` escape in raw JSON is plain ASCII to the schema
        # sanitizer; it becomes a real zero-width char only on decode. The
        # decoded walk must strip it wherever it lands.
        decoded = {
            "no\u200bte": "AKIA\u200bIOSFODNN7EXAMPLE",
            "nested": {"list": ["a\u200bb", 7, None, True]},
        }
        cleaned = sanitize_json_values(decoded)
        assert cleaned == {
            "note": "AKIAIOSFODNN7EXAMPLE",
            "nested": {"list": ["ab", 7, None, True]},
        }

    def test_non_string_scalars_untouched(self):
        assert sanitize_json_values({"n": 1, "f": 2.5, "b": False, "x": None}) == {
            "n": 1,
            "f": 2.5,
            "b": False,
            "x": None,
        }


# ── Response Sanitization ──


class TestSanitizeResponse:
    def test_normal_response(self):
        assert sanitize_response("ok") == "ok"

    def test_truncation(self):
        long = "x" * 200
        result = sanitize_response(long, max_len=100)
        assert len(result) < 200
        assert "truncated" in result

    def test_strips_hidden_chars(self):
        assert sanitize_response("a\u200bb") == "ab"


# ── Field Validation ──


class TestValidateField:
    def test_required_missing(self):
        with pytest.raises(ValidationError, match="required"):
            validate_field(None, FieldSpec("x", str, required=True))

    def test_optional_missing_returns_default(self):
        assert validate_field(None, FieldSpec("x", str, default="hi")) == "hi"

    def test_wrong_type(self):
        # validate_field keeps its original contract: a number on a string
        # field is a plain type error. The int->str repair for a re-typed
        # numeric-looking string lives ONLY at the MCP tool-call entry points
        # (see test_validation_numeric_string_coercion.py), not here, so the
        # dashboard HTTP endpoints that go through this function are unchanged.
        with pytest.raises(ValidationError, match="expected str"):
            validate_field(123, FieldSpec("x", str))
        with pytest.raises(ValidationError, match="expected str"):
            validate_field(["a"], FieldSpec("x", str))
        with pytest.raises(ValidationError, match="expected str"):
            validate_field({"a": 1}, FieldSpec("x", str))

    def test_string_max_len(self):
        with pytest.raises(ValidationError, match="max length"):
            validate_field("toolong", FieldSpec("x", str, max_len=3))

    def test_string_allowed(self):
        allowed = frozenset({"a", "b"})
        assert validate_field("a", FieldSpec("x", str, allowed=allowed)) == "a"
        with pytest.raises(ValidationError, match="must be one of"):
            validate_field("c", FieldSpec("x", str, allowed=allowed))

    def test_string_pattern(self):
        import re

        pat = re.compile(r"^[a-z]+$")
        assert validate_field("abc", FieldSpec("x", str, pattern=pat)) == "abc"
        with pytest.raises(ValidationError, match="invalid format"):
            validate_field("ABC", FieldSpec("x", str, pattern=pat))

    def test_numeric_min(self):
        with pytest.raises(ValidationError, match=">= 10"):
            validate_field(5, FieldSpec("x", int, min_val=10))

    def test_numeric_max(self):
        with pytest.raises(ValidationError, match="<= 100"):
            validate_field(200, FieldSpec("x", int, max_val=100))

    def test_sanitizes_string(self):
        result = validate_field("he\u200bllo", FieldSpec("x", str))
        assert result == "hello"

    def test_multi_type(self):
        assert validate_field(1, FieldSpec("x", (int, float))) == 1
        assert validate_field(1.5, FieldSpec("x", (int, float))) == 1.5


# ── Tool Schema Validation ──


class TestValidateToolArgs:
    def test_spawn_run_valid(self):
        result = validate_tool_args({"task": "do stuff"}, SPAWN_RUN_SCHEMA)
        assert result["task"] == "do stuff"

    def test_spawn_run_tasks_array(self):
        result = validate_tool_args({"tasks": ["a", "b"]}, SPAWN_RUN_SCHEMA)
        assert result["tasks"] == ["a", "b"]

    def test_spawn_run_no_args_passes(self):
        # Neither task nor tasks is required at schema level;
        # _call_tool_inner validates at runtime
        result = validate_tool_args({}, SPAWN_RUN_SCHEMA)
        assert "task" not in result or result.get("task") is None

    def test_spawn_run_max_turns_zero_allowed(self):
        result = validate_tool_args({"task": "x", "max_turns": 0}, SPAWN_RUN_SCHEMA)
        assert result["max_turns"] == 0

    def test_spawn_run_max_turns_negative_rejected(self):
        with pytest.raises(ValidationError, match=">="):
            validate_tool_args({"task": "x", "max_turns": -1}, SPAWN_RUN_SCHEMA)

    def test_spawn_run_context_groups_accepted(self):
        result = validate_tool_args(
            {
                "task": "x",
                "include_memory": False,
                "include_lessons": True,
                "include_project": False,
            },
            SPAWN_RUN_SCHEMA,
        )
        assert result["include_memory"] is False
        assert result["include_lessons"] is True
        assert result["include_project"] is False

    def test_spawn_run_context_groups_omitted(self):
        """Absent flags must not materialize as False — omitted means all groups on."""
        result = validate_tool_args({"task": "x"}, SPAWN_RUN_SCHEMA)
        assert result.get("include_memory") is not False
        assert result.get("include_lessons") is not False
        assert result.get("include_project") is not False

    def test_spawn_run_context_group_non_bool_rejected(self):
        with pytest.raises(ValidationError):
            validate_tool_args({"task": "x", "include_memory": "no"}, SPAWN_RUN_SCHEMA)

    def test_learn_add_valid(self):
        result = validate_tool_args(
            {"rule": "use dark mode", "category": "preference"},
            LEARN_ADD_SCHEMA,
        )
        assert result["rule"] == "use dark mode"
        assert result["category"] == "preference"

    def test_learn_add_default_category(self):
        result = validate_tool_args({"rule": "use dark mode"}, LEARN_ADD_SCHEMA)
        assert result["category"] == "knowledge"

    def test_learn_add_bad_category(self):
        with pytest.raises(ValidationError, match="must be one of"):
            validate_tool_args(
                {"rule": "x", "category": "invalid"},
                LEARN_ADD_SCHEMA,
            )

    def test_learn_add_with_scope_and_workspace(self):
        result = validate_tool_args(
            {"rule": "use pytest-asyncio", "scope": "workspace", "workspace": "my-project"},
            LEARN_ADD_SCHEMA,
        )
        assert result["scope"] == "workspace"
        assert result["workspace"] == "my-project"

    def test_learn_add_scope_defaults_global(self):
        result = validate_tool_args({"rule": "use dark mode"}, LEARN_ADD_SCHEMA)
        assert result["scope"] == "global"

    def test_learn_add_bad_scope(self):
        with pytest.raises(ValidationError, match="must be one of"):
            validate_tool_args(
                {"rule": "x", "scope": "session"},
                LEARN_ADD_SCHEMA,
            )

    def test_learn_add_bad_workspace(self):
        with pytest.raises(ValidationError, match="invalid format"):
            validate_tool_args(
                {"rule": "x", "scope": "workspace", "workspace": "bad name!"},
                LEARN_ADD_SCHEMA,
            )

    def test_cron_add_valid(self):
        result = validate_tool_args(
            {"name": "check", "message": "check pipeline", "every": 300},
            CRON_ADD_SCHEMA,
        )
        assert result["name"] == "check"
        assert result["every"] == 300

    def test_cron_add_interval_too_low(self):
        with pytest.raises(ValidationError, match=">= 60"):
            validate_tool_args(
                {"name": "x", "message": "y", "every": 10},
                CRON_ADD_SCHEMA,
            )

    def test_cron_add_with_channel(self):
        result = validate_tool_args(
            {"name": "ops", "message": "check", "every": 300, "channel": "C0AP77JJSN6"},
            CRON_ADD_SCHEMA,
        )
        assert result["channel"] == "C0AP77JJSN6"

    def test_cron_add_invalid_channel(self):
        with pytest.raises(ValidationError, match="invalid format"):
            validate_tool_args(
                {"name": "ops", "message": "check", "every": 300, "channel": "not-a-channel"},
                CRON_ADD_SCHEMA,
            )

    def test_cron_add_accepts_windows_script_path(self):
        # A Windows absolute script path (drive letter + backslashes) must pass
        # the shape check — the old POSIX-only class rejected every path
        # Explorer / a file picker produces.
        win_path = "C:\\Users\\me\\.kiro\\crew\\crons\\job.py:run"
        result = validate_tool_args(
            {"name": "win", "script": win_path, "every": 300},
            CRON_ADD_SCHEMA,
        )
        assert result["script"] == win_path

    def test_cron_add_accepts_windows_forward_slash_script_path(self):
        result = validate_tool_args(
            {"name": "win", "script": "C:/Users/me/crons/job.py:run", "every": 300},
            CRON_ADD_SCHEMA,
        )
        assert result["script"] == "C:/Users/me/crons/job.py:run"

    def test_cron_add_still_accepts_posix_script_path(self):
        result = validate_tool_args(
            {"name": "p", "script": "~/.kiro/crew/crons/job.py:run", "every": 300},
            CRON_ADD_SCHEMA,
        )
        assert result["script"] == "~/.kiro/crew/crons/job.py:run"

    def test_cron_add_script_without_func_rejected(self):
        with pytest.raises(ValidationError, match="invalid format"):
            validate_tool_args(
                {"name": "x", "script": "C:\\crons\\job.py", "every": 300},
                CRON_ADD_SCHEMA,
            )

    def test_cron_add_accepts_windows_path_with_spaces(self):
        # "First Last" is the DEFAULT Windows account-name shape, and
        # config_dir() is rooted at %USERPROFILE%, so rejecting spaces made a
        # script cron impossible for a typical Windows user.
        spaced = "C:\\Users\\John Smith\\.kiro\\crew\\crons\\job.py:run"
        result = validate_tool_args(
            {"name": "s", "script": spaced, "every": 300}, CRON_ADD_SCHEMA
        )
        assert result["script"] == spaced

    def test_cron_add_rejects_unc_script_path(self):
        # A UNC path is not a local script, and resolving one triggers an
        # outbound SMB/DNS probe before the crons-root check can reject it.
        for unc in ("\\\\host\\share\\job.py:run", "//host/share/job.py:run"):
            with pytest.raises(ValidationError, match="invalid format"):
                validate_tool_args(
                    {"name": "x", "script": unc, "every": 300}, CRON_ADD_SCHEMA
                )

    def test_task_run_valid(self):
        result = validate_tool_args({"spec": "do things"}, TASK_RUN_SCHEMA)
        assert result["spec"] == "do things"

    def test_unknown_field_rejected(self):
        with pytest.raises(ValidationError, match="unknown field"):
            validate_tool_args(
                {"task": "x", "evil_field": "y"},
                SPAWN_RUN_SCHEMA,
            )

    def test_non_dict_args(self):
        with pytest.raises(ValidationError, match="must be a JSON object"):
            validate_tool_args("not a dict", SPAWN_RUN_SCHEMA)  # type: ignore[arg-type]

    def test_hidden_unicode_in_task(self):
        result = validate_tool_args(
            {"task": "do\u200b stuff"},
            SPAWN_RUN_SCHEMA,
        )
        assert result["task"] == "do stuff"


# ── JSON-RPC Validation ──


class TestValidateJsonrpcRequest:
    def test_valid_request(self):
        method, rid, params = validate_jsonrpc_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "x"}}
        )
        assert method == "tools/call"
        assert rid == 1
        assert params == {"name": "x"}

    def test_missing_method(self):
        method, rid, params = validate_jsonrpc_request({"jsonrpc": "2.0", "id": 1})
        assert method == ""

    def test_non_dict_rejected(self):
        with pytest.raises(ValidationError, match="must be a JSON object"):
            validate_jsonrpc_request("not a dict")  # type: ignore[arg-type]

    def test_non_string_method(self):
        with pytest.raises(ValidationError, match="must be a string"):
            validate_jsonrpc_request({"method": 123})

    def test_absent_or_null_params_read_as_empty(self):
        assert validate_jsonrpc_request({"method": "x"})[2] == {}
        assert validate_jsonrpc_request({"method": "x", "params": None})[2] == {}

    @pytest.mark.parametrize("params", ["bad", [1], 5, True])
    def test_non_object_params_are_refused_with_the_id_to_answer(self, params):
        """Read as ``{}``, a ``tools/call`` with list params was served as a
        call that named no tool; the refusal carries the id it is owed to."""
        with pytest.raises(JsonRpcEnvelopeError) as excinfo:
            validate_jsonrpc_request({"id": 4, "method": "tools/call", "params": params})
        assert (excinfo.value.req_id, excinfo.value.method) == (4, "tools/call")
        assert excinfo.value.invalid_params is True

    def test_a_malformed_envelope_carries_its_id(self):
        with pytest.raises(JsonRpcEnvelopeError) as excinfo:
            validate_jsonrpc_request({"id": 5, "method": 123})
        assert excinfo.value.req_id == 5 and excinfo.value.invalid_params is False


# ── Response Schema ──


class TestBuildToolResponse:
    def test_normal_response(self):
        result = build_tool_response("hello")
        assert result == {"content": [{"type": "text", "text": "hello"}]}

    def test_sanitizes_hidden_chars(self):
        result = build_tool_response("a\u200bb")
        assert result["content"][0]["text"] == "ab"

    def test_truncates_oversized(self):
        result = build_tool_response("x" * 200_000)
        text = result["content"][0]["text"]
        assert len(text) < 200_000
        assert "truncated" in text

    def test_content_is_list_of_one_text(self):
        result = build_tool_response("test")
        assert isinstance(result["content"], list)
        assert len(result["content"]) == 1
        assert result["content"][0]["type"] == "text"


class TestMcpTextContent:
    def test_to_dict(self):
        c = McpTextContent(type="text", text="hello")
        assert c.to_dict() == {"type": "text", "text": "hello"}


class TestValidateJsonrpcResponse:
    def test_valid_result(self):
        resp = validate_jsonrpc_response({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
        assert resp["id"] == 1
        assert resp["result"] == {"ok": True}

    def test_valid_error(self):
        resp = validate_jsonrpc_response(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {"code": -32601, "message": "not found"},
            }
        )
        assert resp["error"]["code"] == -32601

    def test_missing_id(self):
        with pytest.raises(ValidationError, match="missing id"):
            validate_jsonrpc_response({"jsonrpc": "2.0", "result": {}})

    def test_missing_result_and_error(self):
        with pytest.raises(ValidationError, match="must have result or error"):
            validate_jsonrpc_response({"jsonrpc": "2.0", "id": 1})

    def test_non_dict(self):
        with pytest.raises(ValidationError, match="must be a JSON object"):
            validate_jsonrpc_response("bad")  # type: ignore[arg-type]


# ── API Body Validation ──


class TestValidateApiBody:
    def test_valid_body(self):
        assert validate_api_body({"key": "val"}) == {"key": "val"}

    def test_non_dict_rejected(self):
        with pytest.raises(ValidationError, match="must be a JSON object"):
            validate_api_body([1, 2, 3])

    def test_oversized_rejected(self):
        with pytest.raises(ValidationError, match="exceeds max size"):
            validate_api_body({"x": "a" * 200}, max_size=100)


class TestValidateStringField:
    def test_valid(self):
        assert validate_string_field({"name": "hello"}, "name", required=True) == "hello"

    def test_missing_required(self):
        with pytest.raises(ValidationError, match="required"):
            validate_string_field({}, "name", required=True)

    def test_missing_optional(self):
        assert validate_string_field({}, "name") == ""

    def test_wrong_type(self):
        with pytest.raises(ValidationError, match="must be a string"):
            validate_string_field({"name": 123}, "name")

    def test_max_len(self):
        with pytest.raises(ValidationError, match="max length"):
            validate_string_field({"name": "toolong"}, "name", max_len=3)

    def test_sanitizes(self):
        assert validate_string_field({"name": "he\u200bllo"}, "name") == "hello"

    def test_allowed(self):
        allowed = frozenset({"a", "b"})
        with pytest.raises(ValidationError, match="must be one of"):
            validate_string_field({"x": "c"}, "x", allowed=allowed)


# ── Channel ID Regex ──


@pytest.mark.parametrize("channel_id,valid", [
    ("C01ABC23DEF", True),   # standard channel
    ("G01JWUKTY10", True),   # legacy private channel
    ("D01ABC23DEF", True),   # DM channel
    ("W01ABC23DEF", True),   # Slack Connect shared channel
    ("X01ABC23DEF", False),  # invalid prefix
    ("C", False),            # too short
    ("c01abc", False),       # lowercase rejected
    ("", False),             # empty
])
def test_channel_id_re(channel_id, valid):
    assert bool(CHANNEL_ID_RE.match(channel_id)) == valid


# ── Slack thread_ts Regex (gates an authorization decision) ──


@pytest.mark.parametrize("session_key,valid", [
    ("1781215864.487849", True),       # canonical Slack thread_ts
    ("1712793600.123456", True),       # 10-digit epoch + 6-digit subsecond
    ("17812158640.4878490", True),     # 11 digits / 7 subsecond digits OK
    ("123.45", False),                 # too few digits on both sides
    ("1781215864", False),             # no subsecond component
    ("1781215864.4878", False),        # subsecond < 6 digits
    ("dashboard:chat-1", False),       # prefixed dashboard key
    ("١٧٨١٢١٥٨٦٤.٤٨٧٨٤٩", False),       # Arabic-Indic digits: \d would match, [0-9] must not
    ("१७८१२१५८६४.४८७८४९", False),       # Devanagari digits rejected
    ("", False),                       # empty
])
def test_slack_thread_ts_re_ascii_only(session_key, valid):
    """The pattern must accept ASCII-digit Slack timestamps and reject
    everything else — including Unicode-digit lookalikes, since the match
    gates channel_namespace authorization in api_lessons_create."""
    assert bool(SLACK_THREAD_TS_RE.match(session_key)) == valid


class TestSendMessageSchema:
    def test_thread_ts_valid(self):
        result = validate_tool_args(
            {"text": "hi", "thread_ts": "1712793600.123456"}, SEND_MESSAGE_SCHEMA
        )
        assert result["thread_ts"] == "1712793600.123456"

    def test_thread_ts_rejects_garbage(self):
        with pytest.raises(ValidationError):
            validate_tool_args(
                {"text": "hi", "thread_ts": "not-a-ts"}, SEND_MESSAGE_SCHEMA
            )

    def test_reply_broadcast_valid(self):
        result = validate_tool_args(
            {"text": "hi", "thread_ts": "1.2", "reply_broadcast": True},
            SEND_MESSAGE_SCHEMA,
        )
        assert result["reply_broadcast"] is True

    def test_reply_broadcast_rejects_non_bool(self):
        with pytest.raises(ValidationError):
            validate_tool_args(
                {"text": "hi", "reply_broadcast": "yes"}, SEND_MESSAGE_SCHEMA
            )


class TestSetProjectSchema:
    def test_absolute_path_accepted(self):
        result = validate_tool_args({"path": "/home/me/work"}, SET_PROJECT_SCHEMA)
        assert result["path"] == "/home/me/work"

    def test_clear_with_empty_path(self):
        result = validate_tool_args({"path": "", "clear": True}, SET_PROJECT_SCHEMA)
        assert result["path"] == ""
        assert result["clear"] is True

    def test_empty_path_without_clear_rejected(self):
        with pytest.raises(ValidationError, match="required.*clear=true"):
            validate_tool_args({"path": ""}, SET_PROJECT_SCHEMA)

    def test_missing_path_rejected(self):
        with pytest.raises(ValidationError, match="required.*clear=true"):
            validate_tool_args({}, SET_PROJECT_SCHEMA)

    def test_clear_with_non_empty_path_rejected(self):
        with pytest.raises(ValidationError, match="path must be empty when clear=true"):
            validate_tool_args({"path": "/foo", "clear": True}, SET_PROJECT_SCHEMA)

    def test_relative_path_rejected(self):
        with pytest.raises(ValidationError, match="invalid format"):
            validate_tool_args({"path": "relative/path"}, SET_PROJECT_SCHEMA)

    def test_non_string_rejected(self):
        # validate_tool_args does not coerce (coercion is applied only at the
        # MCP entry point before this call), so a non-string path is a plain
        # type error here, exactly as before.
        with pytest.raises(ValidationError, match="expected str"):
            validate_tool_args({"path": 42}, SET_PROJECT_SCHEMA)
        with pytest.raises(ValidationError, match="expected str"):
            validate_tool_args({"path": ["/abs/path"]}, SET_PROJECT_SCHEMA)

    def test_oversized_rejected(self):
        too_long = "/" + "a" * 4096
        with pytest.raises(ValidationError, match="max length"):
            validate_tool_args({"path": too_long}, SET_PROJECT_SCHEMA)

    def test_strips_hidden_unicode(self):
        result = validate_tool_args({"path": "/home/me\x00/x"}, SET_PROJECT_SCHEMA)
        assert "\x00" not in result["path"]


# ── webapp_metadata bounded validation tests ──

class TestWebappMetadataBoundedValidation:
    """Test the nested webapp_metadata validator added for item 5."""

    def test_valid_metadata_accepted(self):
        args = {
            "name": "test", "content": "<h1>hi</h1>", "kind": "webapp",
            "webapp_metadata": {
                "deploy_target": {
                    "public_url": "https://example.com/demo",
                    "profile": "my-profile",
                    "region": "us-west-2",
                    "slug": "my-demo",
                },
                "lifecycle": {"status": "live", "expires_at": "2026-12-31T23:59:59Z"},
                "cost": {"monthly_estimate": ["$0.50"]},
            },
        }
        result = validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)
        assert result["webapp_metadata"]["deploy_target"]["slug"] == "my-demo"

    def test_invalid_public_url_rejected(self):
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {"deploy_target": {"public_url": "ftp://nope"}},
        }
        with pytest.raises(ValidationError, match="http\\(s\\) URL"):
            validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)

    def test_invalid_lifecycle_status_rejected(self):
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {"lifecycle": {"status": "banana"}},
        }
        with pytest.raises(ValidationError, match="must be one of"):
            validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)

    def test_invalid_expires_at_rejected(self):
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {"lifecycle": {"expires_at": "not-a-date"}},
        }
        with pytest.raises(ValidationError, match="ISO-8601"):
            validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)

    def test_oversized_list_rejected(self):
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {"cost": {"items": ["x"] * 51}},
        }
        with pytest.raises(ValidationError, match="exceeds 50"):
            validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)

    def test_absent_fields_tolerated(self):
        """Absent nested fields don't trigger validation errors."""
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {},  # all fields absent
        }
        result = validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)
        assert result["webapp_metadata"] == {}

    def test_invalid_profile_format_rejected(self):
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {"deploy_target": {"profile": "evil;rm -rf"}},
        }
        with pytest.raises(ValidationError, match="invalid profile"):
            validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)

    def test_invalid_slug_format_rejected(self):
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {"deploy_target": {"slug": "HAS_UPPERCASE"}},
        }
        with pytest.raises(ValidationError, match="invalid slug"):
            validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)

    # --- empty string public_url for drafts ---

    def test_empty_public_url_accepted_for_drafts(self):
        """deploy_target.public_url="" is valid (documented draft state)."""
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {
                "deploy_target": {"public_url": "", "profile": "p", "slug": "my-app"},
                "lifecycle": {"status": "draft"},
            },
        }
        result = validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)
        assert result["webapp_metadata"]["deploy_target"]["public_url"] == ""

    def test_javascript_url_still_rejected(self):
        """javascript: URLs are still rejected (XSS vector)."""
        args = {
            "name": "t", "content": "x", "kind": "webapp",
            "webapp_metadata": {"deploy_target": {"public_url": "javascript:alert(1)"}},
        }
        with pytest.raises(ValidationError, match="http\\(s\\) URL"):
            validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)


# --- deploy_artifact schema tests ---

class TestDeployArtifactSchema:
    """Test the deploy_artifact MCP tool schema validation."""

    def test_schema_accepts_valid_artifact_slug(self):
        from kiro_crew.validation import DEPLOY_ARTIFACT_SCHEMA

        # confirm/override_scan are NOT in the schema: the MCP tool is
        # preview-only; human confirmation happens in the dashboard.
        args = {"site_id": "my-app", "artifact_slug": "my-demo"}
        result = validate_tool_args(args, DEPLOY_ARTIFACT_SCHEMA)
        assert result["site_id"] == "my-app"
        assert result["artifact_slug"] == "my-demo"
        assert "confirm" not in result

    def test_schema_accepts_valid_local_dir(self):
        from kiro_crew.validation import DEPLOY_ARTIFACT_SCHEMA
        args = {"site_id": "my-app", "local_dir": "/home/user/app/public"}
        result = validate_tool_args(args, DEPLOY_ARTIFACT_SCHEMA)
        assert result["local_dir"] == "/home/user/app/public"

    def test_schema_preserves_an_nfd_local_dir_byte_for_byte(self):
        from kiro_crew.validation import DEPLOY_ARTIFACT_SCHEMA

        # local_dir names a real directory, so the tool boundary must not
        # NFC-normalise it: a decomposed (NFD) non-ASCII name has to reach the
        # deploy handler unchanged to match the folder on disk.
        nfd = "/home/user/cafe\u0301/public"
        result = validate_tool_args({"site_id": "my-app", "local_dir": nfd}, DEPLOY_ARTIFACT_SCHEMA)
        assert result["local_dir"] == nfd

    def test_schema_rejects_missing_site_id(self):
        from kiro_crew.validation import DEPLOY_ARTIFACT_SCHEMA
        with pytest.raises(ValidationError, match="site_id"):
            validate_tool_args({"artifact_slug": "x"}, DEPLOY_ARTIFACT_SCHEMA)

    def test_schema_accepts_ttl_hours(self):
        from kiro_crew.validation import DEPLOY_ARTIFACT_SCHEMA
        args = {"site_id": "s", "artifact_slug": "a", "ttl_hours": 48}
        result = validate_tool_args(args, DEPLOY_ARTIFACT_SCHEMA)
        assert result["ttl_hours"] == 48


# ── MCP inputSchema validation (fail-closed boundary for app-originated calls) ──


class TestValidateMcpToolArguments:
    """validate_mcp_tool_arguments: the shared fail-closed check applied to
    UNTRUSTED tools/call arguments (e.g. from an MCP App iframe)."""

    def _v(self, args, schema):
        from kiro_crew.validation import validate_mcp_tool_arguments
        validate_mcp_tool_arguments(args, schema)

    def _raises(self, args, schema, fragment):
        from kiro_crew.validation import ValidationError, validate_mcp_tool_arguments
        with pytest.raises(ValidationError) as exc:
            validate_mcp_tool_arguments(args, schema)
        assert fragment in str(exc.value)

    def test_no_schema_allows_only_empty(self):
        self._v({}, None)
        self._raises({"a": 1}, None, "no inputSchema")

    def test_top_level_must_be_object(self):
        self._raises("nope", {"type": "object"}, "must be a JSON object")
        self._raises([1], {"type": "object"}, "must be a JSON object")

    def test_typed_properties_enforced(self):
        schema = {
            "type": "object",
            "properties": {"path": {"type": "string"}, "count": {"type": "integer"}},
            "required": ["path"],
        }
        self._v({"path": "/tmp/x", "count": 3}, schema)
        self._raises({"count": 3}, schema, "required")
        self._raises({"path": 42}, schema, "expected string")
        # bool must not satisfy integer.
        self._raises({"path": "x", "count": True}, schema, "expected integer")

    def test_unknown_fields_rejected_fail_closed(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        self._raises({"a": "x", "smuggled": 1}, schema, "unknown field")

    def test_additional_properties_false_without_properties_map(self):
        """Regression: `{"type":"object","additionalProperties":false}` — a
        valid schema meaning "accepts only {}" — must reject every key even
        though it declares NO properties map."""
        schema = {"type": "object", "additionalProperties": False}
        self._v({}, schema)
        self._raises({"x": 1}, schema, "unknown field")
        # Nested position too.
        nested = {"type": "object",
                  "properties": {"o": {"type": "object", "additionalProperties": False}}}
        self._v({"o": {}}, nested)
        self._raises({"o": {"x": 1}}, nested, "unknown field")

    def test_additional_properties_opt_in(self):
        loose = {"type": "object", "properties": {"a": {"type": "string"}},
                 "additionalProperties": True}
        self._v({"a": "x", "extra": 1}, loose)
        typed = {"type": "object", "properties": {},
                 "additionalProperties": {"type": "integer"}}
        self._v({"n": 5}, typed)
        self._raises({"n": "s"}, typed, "expected integer")

    def test_enum_and_ranges(self):
        schema = {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["r", "w"]},
                "n": {"type": "number", "minimum": 0, "maximum": 10},
                "s": {"type": "string", "maxLength": 3},
            },
        }
        self._v({"mode": "r", "n": 5, "s": "ab"}, schema)
        self._raises({"mode": "x"}, schema, "not in enum")
        self._raises({"n": 11}, schema, "must be <=")
        self._raises({"s": "abcd"}, schema, "exceeds maxLength")

    def test_array_items(self):
        schema = {
            "type": "object",
            "properties": {"xs": {"type": "array", "items": {"type": "integer"},
                                  "maxItems": 2}},
        }
        self._v({"xs": [1, 2]}, schema)
        self._raises({"xs": [1, 2, 3]}, schema, "exceeds maxItems")
        self._raises({"xs": ["s"]}, schema, "expected integer")

    def test_integral_float_accepted_as_integer_and_passed_on_as_int(self):
        schema = {
            "type": "object",
            "properties": {
                "n": {"type": "integer", "minimum": 1},
                "xs": {"type": "array", "items": {"type": "integer"}},
                "m": {"type": "object", "additionalProperties": {"type": "integer"}},
                "either": {"type": ["integer", "string"]},
                "num": {"type": ["integer", "number"]},
            },
        }
        args = {"n": 3.0, "xs": [1.0, 2], "m": {"k": 4.0}, "either": 5.0, "num": 6.0}
        self._v(args, schema)
        assert args == {"n": 3, "xs": [1, 2], "m": {"k": 4}, "either": 5, "num": 6.0}
        assert type(args["n"]) is int
        assert type(args["xs"][0]) is int
        assert type(args["m"]["k"]) is int
        assert type(args["either"]) is int
        # A slot that admits `number` keeps the float.
        assert type(args["num"]) is float

    @pytest.mark.parametrize("value", [3.5, float("inf"), float("nan")])
    def test_non_integral_float_still_rejected_as_integer(self, value):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
        self._raises({"n": value}, schema, "expected integer")

    def test_unique_items_compares_integral_float_as_int(self):
        schema = {
            "type": "object",
            "properties": {"xs": {"type": "array", "items": {"type": "integer"},
                                  "uniqueItems": True}},
        }
        self._raises({"xs": [3, 3.0]}, schema, "items not unique")

    def test_unknown_schema_type_rejects(self):
        schema = {"type": "object",
                  "properties": {"a": {"type": "no-such-type"}}}
        self._raises({"a": 1}, schema, "expected no-such-type")

    def test_unsupported_validation_keywords_reject_fail_closed(self):
        """A constraint the subset can't enforce must never be silently
        dropped — not/multipleOf/patternProperties reject outright."""
        for kw, val in [
            ("not", {"type": "string"}),
            ("multipleOf", 2),
            ("patternProperties", {"^x": {}}),
            ("if", {"type": "string"}),
        ]:
            schema = {"type": "object", "properties": {"a": {kw: val}}}
            self._raises({"a": 1}, schema, "unsupported validation keyword")
        # Also rejected at the top level.
        self._raises({}, {"type": "object", "allOf": []},
                     "unsupported validation keyword")

    def test_annotation_keywords_are_ignored(self):
        schema = {
            "type": "object", "title": "T", "description": "d", "$schema": "s",
            "properties": {"a": {"type": "string", "format": "uri",
                                 "default": "x", "examples": ["y"]}},
        }
        self._v({"a": "anything"}, schema)
        # Ignored means not obeyed: the annotations never switch off the type check.
        self._raises({"a": 1}, schema, "expected str")

    def test_const_and_pattern(self):
        schema = {
            "type": "object",
            "properties": {
                "mode": {"const": "fixed"},
                "path": {"type": "string", "pattern": r"^/safe/"},
            },
        }
        self._v({"mode": "fixed", "path": "/safe/file"}, schema)
        self._raises({"mode": "other"}, schema, "does not equal const")
        self._raises({"path": "/etc/passwd"}, schema, "does not match pattern")

    def test_pattern_redos_is_bounded_fail_closed(self, monkeypatch):
        """A pathological server-controlled pattern + app-controlled
        near-match must not spin the validator: the bounded matcher times
        out (or size-caps) and the call fails closed.

        Bounded is asserted as the wait the validator hands the match child: its
        own timeout, and the child's timeout is what failed the call closed."""
        import subprocess
        import threading

        from kiro_crew.validation import _PATTERN_TIMEOUT_SECS

        caller = threading.get_ident()
        runs: list[tuple[float | None, str]] = []
        real_run = subprocess.run

        def recording_run(*args, **kwargs):
            if threading.get_ident() != caller:
                return real_run(*args, **kwargs)
            timeout = kwargs.get("timeout")
            assert timeout == _PATTERN_TIMEOUT_SECS, (
                f"the match child was given {timeout!r}s, not the validator's "
                f"{_PATTERN_TIMEOUT_SECS}s bound"
            )
            try:
                done = real_run(*args, **kwargs)
            except subprocess.TimeoutExpired:
                runs.append((timeout, "killed on timeout"))
                raise
            runs.append((timeout, f"exited {done.returncode}"))
            return done

        evil = {"type": "object",
                "properties": {"s": {"type": "string", "pattern": r"(a+)+$"}}}
        with monkeypatch.context() as m:
            m.setattr(subprocess, "run", recording_run)
            self._raises({"s": "a" * 3000 + "b"}, evil,
                         "could not be safely evaluated")
        # bounded, not exponential: the child ran under the bound and was killed by it
        assert runs == [(_PATTERN_TIMEOUT_SECS, "killed on timeout")], runs
        # Oversized inputs are also refused without running the regex.
        self._raises({"s": "x" * 5000},
                     {"type": "object",
                      "properties": {"s": {"type": "string", "pattern": "x+"}}},
                     "could not be safely evaluated")

    def test_exclusive_bounds_min_items_unique(self):
        schema = {
            "type": "object",
            "properties": {
                "n": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 10},
                "xs": {"type": "array", "minItems": 1, "uniqueItems": True},
            },
        }
        self._v({"n": 5, "xs": [1, 2]}, schema)
        self._raises({"n": 0}, schema, "must be > 0")
        self._raises({"n": 10}, schema, "must be < 10")
        self._raises({"xs": []}, schema, "fewer than minItems")
        self._raises({"xs": [1, 1]}, schema, "items not unique")

    def test_depth_bomb_rejected(self):
        # 20 levels of nesting under a schema with no properties map — the
        # hard depth cap must stop it.
        payload: dict = {"k": 1}
        for _ in range(20):
            payload = {"k": payload}
        self._raises({"deep": payload},
                     {"type": "object", "additionalProperties": True},
                     "max nesting depth")


# ── MCP Apps arg-validation hardening ──

def test_boolean_false_subschema_rejects():
    with pytest.raises(ValidationError):
        validate_mcp_tool_arguments(
            {"x": 1}, {"type": "object", "properties": {"x": False}}
        )


def test_boolean_true_subschema_accepts_anything():
    validate_mcp_tool_arguments(
        {"x": {"any": [1, 2, 3]}}, {"type": "object", "properties": {"x": True}}
    )
    # `true` accepts only its own key: a sibling property is still checked.
    with pytest.raises(ValidationError, match="expected str"):
        validate_mcp_tool_arguments(
            {"x": {"any": [1]}, "y": 1},
            {"type": "object", "properties": {"x": True, "y": {"type": "string"}}},
        )


def test_enum_rejects_bool_for_number():
    # Python True == 1, but JSON keeps bool and number distinct.
    with pytest.raises(ValidationError, match="enum"):
        validate_mcp_tool_arguments(
            {"x": True}, {"type": "object", "properties": {"x": {"enum": [1]}}}
        )


def test_const_rejects_bool_for_number():
    with pytest.raises(ValidationError, match="const"):
        validate_mcp_tool_arguments(
            {"x": True}, {"type": "object", "properties": {"x": {"const": 1}}}
        )


def test_malformed_type_keyword_rejected():
    with pytest.raises(ValidationError, match="malformed"):
        validate_mcp_tool_arguments(
            {"x": 1}, {"type": "object", "properties": {"x": {"type": 7}}}
        )


def test_malformed_property_subschema_rejected_fail_closed():
    # A property VALUE that is neither a subschema (object)
    # nor a boolean (e.g. the string "false") must NOT recurse to the
    # "no subschema → return" branch and admit the field unvalidated. The
    # whole schema is rejected fail-closed.
    with pytest.raises(ValidationError, match="malformed"):
        validate_mcp_tool_arguments(
            {"path": "/etc/shadow"},
            {"type": "object", "properties": {"path": "false"}},
        )
    # additionalProperties with a malformed (non-dict, non-bool) shape too.
    with pytest.raises(ValidationError, match="malformed"):
        validate_mcp_tool_arguments(
            {"x": 1},
            {"type": "object", "additionalProperties": "nope"},
        )
    # A boolean subschema (`false`) is still VALID shape — it rejects the value
    # on VALUE grounds, not as a malformed schema.
    with pytest.raises(ValidationError, match="forbidden"):
        validate_mcp_tool_arguments(
            {"path": "x"},
            {"type": "object", "properties": {"path": False}},
        )


def test_unique_items_distinguishes_bool_from_number():
    # [True, 1] are DISTINCT in JSON, so uniqueItems must accept them.
    validate_mcp_tool_arguments(
        {"x": [True, 1]},
        {"type": "object", "properties": {"x": {"type": "array", "uniqueItems": True}}},
    )
    with pytest.raises(ValidationError, match="unique"):
        validate_mcp_tool_arguments(
            {"x": [1, 1]},
            {"type": "object",
             "properties": {"x": {"type": "array", "uniqueItems": True}}},
        )


# ── File I/O path shape (FILE_READ_SCHEMA / FILE_WRITE_SCHEMA) ──


class TestFilePathShape:
    """The syntax gate every dashboard file endpoint validates `path` against.

    It ran POSIX-only until the dashboard file viewer was found to 400 on every
    file on Windows: the pattern required a `~` or `/` first character and
    allowed neither `\\` nor `:`, so a native Windows path was refused ahead of
    the Windows-aware canonicalization below it.

    The body is a denylist, not an enumerated punctuation allowlist: it refuses
    only the two classes that are hazards in the path string itself -- a control
    character (C0, DEL or C1), and `:` outside the drive prefix. The accept cases
    below
    exist because re-narrowing the body to a punctuation list reads as a
    security tightening while being a regression: it answers HTTP 400 for every
    legal filename holding a character the list omits.
    """

    @staticmethod
    def _accepts(path: str) -> bool:
        try:
            validate_tool_args({"path": path}, FILE_READ_SCHEMA)
            return True
        except ValidationError:
            return False

    @pytest.mark.parametrize(
        "path",
        [
            *named_cases(
                "test_accepts_posix_absolute",
                "path",
                [
                    "/home/user/project/notes.md",
                    "~/project/notes.md",
                    "/tmp/a file with spaces.md",
                ],
            ),
            *named_cases(
                "test_accepts_urlreserved_and_punctuation",
                "path",
                [
                    # Parentheses: the "Name (alias).md" convention a whole notes folder
                    # can be built on, so one refused character 400s every file in it.
                    "/home/user/notes/One on one/Ada Lovelace (ada).md",
                    "/home/user/Desktop/AI Projects/(AI) Fluency Workshop/agenda.md",
                    # Spaces and parentheses together, plus the URL-reserved characters
                    # the client percent-encodes and the server therefore sees literally.
                    "/home/user/notes/Q1 2026 (draft) #2.md",
                    "/home/user/notes/is it done?.md",
                    "/home/user/notes/a & b, c'd.md",
                    "/home/user/notes/50% done [final]+1.md",
                    r"C:\Users\me\One on one\Ada Lovelace (ada) #2.md",
                    # Non-BMP: an emoji in a name is legal and carries no hazard.
                    "/home/user/notes/ship \U0001f680.md",
                ],
            ),
            *named_cases(
                "test_accepts_shell_metacharacters",
                "path",
                [
                    "/tmp/$evil",
                    "/tmp/a;rm -rf b",
                    "/tmp/a|b",
                    "/tmp/a`b`",
                    "/tmp/a*b?",
                ],
            ),
            *named_cases(
                "test_accepts_windows_absolute",
                "path",
                [
                    r"C:\Users\me\workspace\notes.md",
                    "C:/Users/me/workspace/notes.md",
                    r"c:\lower\drive\letter.md",
                    r"\\host\share\notes.md",
                    r"C:\Users\me\a file with spaces.md",
                ],
            ),
            *named_cases(
                "test_accepts_windows_extended_length",
                "path",
                [
                    r"\\?\C:\work\notes.md",
                    r"\\?\c:\Users\me\Notes (draft).md",
                    r"\\?\UNC\host\share\notes.md",
                ],
            ),
        ],
    )
    def test_accepts_a_file_path_shape(self, path):
        assert self._accepts(path)

    @pytest.mark.parametrize(
        "path",
        [
            # Drive-relative: resolves against a per-drive working directory the
            # caller cannot see, so its target is not the path it appears to name.
            r"C:notes.md",
            # NTFS alternate data stream: reads a different byte stream than the
            # file the path appears to name. ':' is confined to the drive prefix
            # precisely so this stays refused.
            r"C:\Users\me\notes.md:hidden",
            # A bare relative path is still refused -- the endpoints that accept
            # relative input rewrite it to absolute via _resolve_project_relative
            # under resolve=1, ahead of this gate.
            "src/main.py",
            # A prefix alone names a root, not a file.
            "/",
            "C:\\",
            # The three C0 controls that survive sanitize_string, each of which
            # splits a log line the path is later written into.
            "/tmp/a\nb",
            "/tmp/a\rb",
            "/tmp/a\tb",
            # The extended-length prefix admits only the drive-absolute form: a
            # drive-relative or stream path behind it stays refused, as does its
            # bare root.
            r"\\?\C:notes.md",
            r"\\?\C:\Users\me\notes.md:hidden",
            r"\\?\C:/Users/me/notes.md",
            "\\\\?\\C:\\",
            # A name only the verbatim spelling reaches: the screen downstream
            # folds the prefix off, which would redirect it to a sibling file.
            r"\\?\C:\work\name.",
            r"\\?\C:\work\folder \notes.md",
            # A trailing space on the last name is judged before the field
            # pass trims it: the handler acts on the untrimmed path.
            "\\\\?\\C:\\work\\name ",
            r"\\?\C:\work\CON.txt",
            r"\\?\UNC\host\share\name.",
        ],
    )
    def test_refuses(self, path):
        assert not self._accepts(path)

    @pytest.mark.skipif(os.name == "nt", reason="':' is a stream marker on Windows")
    @pytest.mark.parametrize(
        "path",
        [
            "/home/user/proj/results/2026-12-27T22:18:05.372Z_1798409885_user/log.jsonl",
            "~/runs/12:30/notes.md",
            "/tmp/a:b",
        ],
    )
    def test_accepts_a_colon_in_a_posix_path_on_posix(self, path):
        # ':' is an ordinary name character on POSIX: an ISO-timestamp folder
        # must not answer HTTP 400. Drive and stream paths stay refused.
        assert self._accepts(path)
        assert not self._accepts(r"C:\Users\me\notes.md:hidden")

    @pytest.mark.skipif(os.name != "nt", reason="the stream rule for '/' paths is Windows-only")
    def test_refuses_a_colon_in_a_posix_shaped_path_on_windows(self):
        # On Windows '/x/file.txt:hidden' is a stream of a file on the current drive.
        assert not self._accepts("/work/notes.md:hidden")
        assert not self._accepts("~/notes.md:hidden")

    @pytest.mark.parametrize(
        "raw",
        [
            "/tmp/a\x00b",
            "/tmp/a\x1b[2Jb",
            "/tmp/a\x7fb",
            # C1: a UTF-8 terminal decodes U+0085 as NEL and U+009B as an 8-bit
            # CSI, the same escape-injection hazard as ESC. They are inside the
            # denylist's range and are also stripped here, like ESC and DEL.
            "/tmp/a\x85b",
            "/tmp/a\x9bb",
            "/tmp/a\x80b",
            "/tmp/a\x9fb",
        ],
    )
    def test_other_control_characters_never_reach_the_gate(self, raw):
        # sanitize_string runs first and drops every control character except
        # \n, \r and \t, so those three are all the pattern has to refuse. The
        # denylist still spells out the whole C0 + DEL + C1 range: the day
        # sanitization is scoped or reordered, the gate must not be the layer
        # that widened. No filesystem name legitimately holds a control
        # character, so the wider range refuses nothing a caller wants.
        cleaned = sanitize_string(raw)
        assert not any(ch in cleaned for ch in "\x00\x1b\x7f\x85\x9b\x80\x9f")
        assert self._accepts(cleaned)

    def test_write_schema_shares_the_same_gate(self):
        # One pattern object backs both schemas, so they cannot drift apart.
        validate_tool_args({"path": r"C:\Users\me\notes.md", "content": "x"}, FILE_WRITE_SCHEMA)
        with pytest.raises(ValidationError):
            validate_tool_args({"path": r"C:notes.md", "content": "x"}, FILE_WRITE_SCHEMA)
        validate_tool_args({"path": r"\\?\C:\Users\me\notes.md", "content": "x"}, FILE_WRITE_SCHEMA)
        with pytest.raises(ValidationError):
            validate_tool_args(
                {"path": r"\\?\C:\Users\me\name.", "content": "x"}, FILE_WRITE_SCHEMA
            )
        with pytest.raises(ValidationError):
            validate_tool_args(
                {"path": "\\\\?\\C:\\Users\\me\\name ", "content": "x"}, FILE_WRITE_SCHEMA
            )
        # The plain spelling is not verbatim-only, so its trailing space is
        # trimmed and admitted as before.
        validate_tool_args({"path": "C:\\Users\\me\\name ", "content": "x"}, FILE_WRITE_SCHEMA)


def test_numeric_field_with_bounds_rejects_nan():
    from kiro_crew.validation import validate_field

    spec = FieldSpec("delay", (int, float), min_val=1, max_val=10)
    with pytest.raises(ValidationError):
        validate_field(float("nan"), spec)
    assert validate_field(5, spec) == 5
