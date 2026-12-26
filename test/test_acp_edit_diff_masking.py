"""An edit's ``diff`` content block whose hunk cuts a private key out of its markers.

The lines are masked in the text a person reads (``tool_input``), at each of the
four sites that render such a block and on the permission request that follows.
What judges the call still reads the text as it was before the masks
(``tool_input_scan``), so a mask never hides a line from a gate.
"""

from __future__ import annotations

import copy
import json
import pickle

import pytest
from redaction_structured_cases import PEM_BEGIN, PEM_END, github_classic

from kiro_crew.acp import _dispatch, batch_guard
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import AcpEvent, JsonRpcMessage
from kiro_crew.dashboard.deferred_approvals import call_key
from kiro_crew.kas_workflows import policy, router_gate
from kiro_crew.llm_helpers_parts.tool_approval import tool_input_screen
from kiro_crew.llm_helpers_parts.turn_stream import _call_fingerprint
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import B64, synth

_PATH = "/w/deploy_key"
_BODY = [synth(64, B64, seed) for seed in range(30)]
_CHANGED = [*_BODY[:15], synth(64, B64, 99), *_BODY[16:]]
_REFUSED = "rm -rf /"


def _key_file(body: list[str], pad: int = 0) -> str:
    """A file holding one private key block, grown by *pad* characters of plain text."""
    return "\n".join(["# deploy key", PEM_BEGIN, *body, PEM_END, "owner = ops", "#" * pad])


def _frame(
    session_update: str, old: str, new: str, raw: dict | None = None, kind: str = "edit"
) -> dict:
    content = [{"type": "diff", "path": _PATH, "oldText": old, "newText": new}] if old else []
    frame = {"sessionUpdate": session_update, "toolCallId": "tc-key", "kind": kind}
    frame |= {"title": "Edit", "content": content}
    return frame | ({"rawInput": raw} if raw is not None else {})


def _permission() -> JsonRpcMessage:
    return JsonRpcMessage(
        id=7,
        method="session/request_permission",
        params={
            "sessionId": "s",
            "toolCall": {"title": "Edit", "toolCallId": "tc-key"},
            "options": [{"optionId": "allow_once", "name": "Allow", "kind": "allow_once"}],
        },
    )


class _Client:
    """The ``AcpClient`` sites: ``_extract_tool_event`` and ``_extract_tool_call_refinement``."""

    def __init__(self) -> None:
        self.client = AcpClient()

    def feed(self, frame: dict):
        msg = JsonRpcMessage(method="session/update", params={"sessionId": "s", "update": frame})
        if frame["sessionUpdate"] == "tool_call":
            return self.client._extract_tool_event(msg)
        return self.client._extract_tool_call_refinement(msg)

    def entry(self):
        return self.client._tool_call_inputs.get("tc-key")

    def permission(self):
        return self.client._build_permission_event(_permission())


class _Parser:
    """The shared parser's sites, with the caches a session handle hands it."""

    def __init__(self) -> None:
        names = ("tool_input", "tool_input_redacted", "shell", "raw_params", "diff_path")
        self.caches: dict[str, dict] = {f"{name}_cache": {} for name in names}

    def feed(self, frame: dict):
        return _dispatch.parse_session_update(frame, cache_scope="s", **self.caches)[0]

    def entry(self):
        return next(iter(self.caches["tool_input_cache"].values()), None)

    def permission(self):
        return _dispatch.build_permission_event(_permission(), cache_scope="s", **self.caches)[0]


_SITES = [
    pytest.param(_Client, "tool_call", id="client-tool_call"),
    pytest.param(_Client, "tool_call_update", id="client-refinement"),
    pytest.param(_Parser, "tool_call", id="parser-tool_call"),
    pytest.param(_Parser, "tool_call_update", id="parser-refinement"),
]


def _screen(event):
    return tool_input_screen(event, None, event.title, event.title, None)


@pytest.mark.parametrize(("make", "update"), _SITES)
class TestDiffBlockMasking:
    def test_a_key_line_cut_from_its_block_is_masked_for_a_person(self, make, update):
        old, new = _key_file(_BODY), _key_file(_CHANGED)
        plain = _dispatch.make_unified_diff(old, new, _PATH)
        assert PEM_BEGIN not in plain and _BODY[14] in plain  # the hunk is interior
        site = make()

        event = site.feed(_frame(update, old, new))
        request = site.permission()

        for shown in (event.tool_input, request.tool_input):
            assert not [line for line in (*_BODY, _CHANGED[15]) if line in shown]
            lines = shown.splitlines()
            assert lines[:3] == plain.splitlines()[:3]
            assert lines[3:] == (
                [" [REDACTED]"] * 3 + ["-[REDACTED]", "+[REDACTED]"] + [" [REDACTED]"] * 3
            )
        assert event.tool_input_redacted is True
        # the request's flag is the cache's, so a stored file grant applies as before
        assert request.tool_input_redacted is False
        # what judges the call reads the diff as its own redaction left it
        assert event.tool_input_scan == request.tool_input_scan == redact(plain)
        assert type(request.tool_input) is str and type(request.tool_input_scan) is str
        assert _to_llm_event(request).tool_input_scan == request.tool_input_scan
        assert "tool_input_scan" not in repr(request)

    def test_a_refused_line_inside_a_masked_block_is_still_refused(self, make, update):
        body = [*_BODY[:14], _REFUSED, *_BODY[14:]]
        changed = [*_CHANGED[:14], _REFUSED, *_CHANGED[14:]]
        site = make()

        site.feed(_frame(update, _key_file(body), _key_file(changed)))
        request = site.permission()

        assert _REFUSED not in request.tool_input and _REFUSED in request.tool_input_scan
        for event in (request, _to_llm_event(request)):
            verdict = _screen(event)
            assert verdict is not None and verdict[3] == "always_deny_input"
            assert "local-destructive-rm-wipe-root" in verdict[1]
        # the workflow step screen's second pass reads the same text
        screened = policy._screen_event(request, {})
        assert _REFUSED in screened.tool_input and screened.tool_input_scan == ""
        assert policy.step_input_denial(request, {}) is not None

    def test_readers_that_tell_calls_apart_read_the_text_before_the_masks(self, make, update):
        other = [*_BODY[:15], synth(64, B64, 98), *_BODY[16:]]
        first, second = make(), make()

        event = first.feed(_frame(update, _key_file(_BODY), _key_file(_CHANGED)))
        twin = second.feed(_frame(update, _key_file(_BODY), _key_file(other)))
        request, twin_request = first.permission(), second.permission()

        assert event.tool_input == twin.tool_input  # the two edits look the same to a person
        assert batch_guard._input_text(event) == event.tool_input_scan
        assert batch_guard._input_text(event) != batch_guard._input_text(twin)
        assert _call_fingerprint(request) != _call_fingerprint(twin_request)
        named = []
        for asked in (request, twin_request):
            asked = copy.copy(asked)
            asked.tool_name, asked.raw_params_trusted = "fs_write", True
            asked.raw_tool_params = {"path": _PATH}
            named.append(call_key(asked))
        assert named[0] and named[1] and named[0] != named[1]

    def test_a_shell_call_keeps_its_text_since_the_gates_read_it_as_the_command(self, make, update):
        old, new = _key_file(_BODY), _key_file(_CHANGED)
        site = make()

        event = site.feed(_frame(update, old, new, kind="execute"))
        request = site.permission()

        assert event.is_shell and request.is_shell
        assert (
            event.tool_input
            == request.tool_input
            == redact(_dispatch.make_unified_diff(old, new, _PATH))
        )
        assert event.tool_input_scan == request.tool_input_scan == ""
        assert event.tool_input_redacted is False and type(site.entry()) is str

    def test_sides_with_nothing_to_redact_keep_the_plain_diff(self, make, update):
        old, new = "one\ntwo\nthree\n", "one\nTWO\nthree\n"
        site = make()

        event = site.feed(_frame(update, old, new))
        request = site.permission()

        assert (
            event.tool_input == request.tool_input == _dispatch.make_unified_diff(old, new, _PATH)
        )
        assert event.tool_input_redacted is False and request.tool_input_redacted is False
        assert event.tool_input_scan == request.tool_input_scan == ""
        assert type(site.entry()) is str

    def test_a_rotated_token_still_shows_both_lines(self, make, update):
        old = f"a = 1\ntoken = {github_classic(seed=21)}\nb = 2\n"
        new = f"a = 1\ntoken = {github_classic(seed=22)}\nb = 2\n"
        site = make()

        event = site.feed(_frame(update, old, new))

        assert event.tool_input == redact(_dispatch.make_unified_diff(old, new, _PATH))
        assert event.tool_input.count("token = [REDACTED: credential]") == 2
        assert event.tool_input_redacted is True and event.tool_input_scan == ""
        assert type(site.entry()) is str

    def test_a_side_over_the_cap_keeps_the_hunk_only_pass(self, make, update):
        pad = _dispatch.DIFF_SIDE_REDACT_CAP - len(_key_file(_CHANGED))
        at_cap = make().feed(_frame(update, _key_file(_BODY, pad), _key_file(_CHANGED, pad)))
        over_sides = _key_file(_BODY, pad + 1), _key_file(_CHANGED, pad + 1)
        over = make().feed(_frame(update, *over_sides))

        assert _BODY[14] not in at_cap.tool_input and at_cap.tool_input_redacted is True
        raw = _dispatch.make_unified_diff(*over_sides, _PATH)
        assert over.tool_input == redact(raw) == raw
        assert over.tool_input_redacted is False and over.tool_input_scan == ""

    @pytest.mark.parametrize("over", ["old", "new"])
    def test_one_side_over_the_cap_still_masks_what_the_other_side_knows(self, make, update, over):
        pad = _dispatch.DIFF_SIDE_REDACT_CAP + 1 - len(_key_file(_CHANGED))
        old = _key_file(_BODY, pad if over == "old" else 0)
        new = _key_file(_CHANGED, pad if over == "new" else 0)
        assert (len(old) > _dispatch.DIFF_SIDE_REDACT_CAP) is (over == "old")
        assert (len(new) > _dispatch.DIFF_SIDE_REDACT_CAP) is (over == "new")
        site = make()

        event = site.feed(_frame(update, old, new))
        request = site.permission()

        # the side that fits is read whole: no key line stands on its own lines or on a
        # shared line; the side over the cap is not read, so its changed line stays
        own = {"old": "-" + _BODY[15], "new": "+" + _CHANGED[15]}[over]
        keys = {*_BODY, _CHANGED[15]}
        for shown in (event.tool_input, request.tool_input):
            lines = shown.splitlines()[2:]
            assert own in lines
            assert not [line for line in lines if line[:1] != own[0] and line[1:] in keys]
            assert {"old": "+[REDACTED]", "new": "-[REDACTED]"}[over] in lines
            assert " [REDACTED]" in lines
        assert event.tool_input_scan == request.tool_input_scan
        assert event.tool_input_scan == redact(_dispatch.make_unified_diff(old, new, _PATH))


@pytest.mark.parametrize("make", [_Client, _Parser])
def test_a_later_frame_without_a_diff_block_replaces_the_masked_entry(make):
    site = make()
    site.feed(_frame("tool_call", _key_file(_BODY), _key_file(_CHANGED)))
    assert site.entry().shown != site.entry()

    raw = {"path": _PATH, "command": "strReplace", "oldStr": "one", "newStr": "two"}
    event = site.feed(_frame("tool_call_update", "", "", raw))
    request = site.permission()

    assert type(site.entry()) is str and site.entry() == event.tool_input
    assert request.tool_input == event.tool_input and request.tool_input_scan == ""
    assert "[REDACTED]" not in request.tool_input


def test_the_masked_cache_entry_is_the_text_before_the_masks():
    entry = _dispatch.MaskedToolInput("before", "shown")

    assert entry == "before" and entry.shown == "shown" and isinstance(entry, str)
    assert type(str(entry)) is str and str(entry) == "before"
    # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- the bytes are this test's own dumps of its own entry; the round trip is what is under test
    for twin in (copy.copy(entry), copy.deepcopy(entry), pickle.loads(pickle.dumps(entry))):
        assert twin == "before" and twin.shown == "shown"
    assert json.dumps(entry) == json.dumps("before")
    assert _dispatch.is_rendered_edit_diff(_dispatch.MaskedToolInput("--- a\n+++ a\n", "x"))


def test_a_held_step_measures_the_scan_text_as_it_measures_the_input():
    long = "x" * (router_gate.MAX_RETAINED_TITLE_CHARS + 1)
    event = AcpEvent(kind="permission_request", title="Edit", tool_input="shown")

    assert router_gate._retained_event(event) is not None
    event.tool_input_scan = long
    assert router_gate._retained_event(event).tool_input_scan == long
    event.title = long
    assert router_gate._retained_event(event) is None
