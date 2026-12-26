"""Section markers must survive the two transcript COPY paths: fork and transfer.

Both paths filtered to ``("user", "assistant")``, so a copied transcript kept
every turn but lost every section boundary -- the worst shape of the bug, because
the copy looks complete.

The invariant is two-sided: markers are PRESERVED (with their ``meta["label"]``,
not just the rendered divider), and the fork's INDEX SPACE does not move, so
``at_message_index`` still counts user/assistant turns only.

The transfer half also pins wire compatibility: markers ride in an additive
top-level ``section_markers`` field, not inside ``messages``, because the importer
validates message roles strictly and an older peer would reject the whole bundle.
"""

from __future__ import annotations

import gzip
import json
import pathlib
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from session_transfer_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_import_tmp,
)

from kiro_crew import validation
from kiro_crew.dashboard.session_directive_apply import SECTION_MARKER_ROLE
from kiro_crew.dashboard.session_transfer import (
    _MAX_TITLE_CHARS,
    BUNDLE_VERSION,
    _build_redacted_rows,
    _validate_bundle,
    build_transfer_bundle_async,
)
from kiro_crew.testing.synthetic_credentials import github_classic


def _marker(label: str = "Phase one") -> dict:
    return {
        "role": SECTION_MARKER_ROLE,
        "content": f"— End of section: {label} —",
        "cls": "",
        "ts": "2026-09-04T10:00:00Z",
        "meta": {"label": label},
    }


_SECRET = github_classic()
_LONG_TAG = "[REDACTED: " + "x" * 60 + "]"


def _lengthening(real):
    """*real* with the secret replaced by a tag LONGER than it, so the cap must re-apply."""

    def grow(text, *args, **kwargs):
        return real(text.replace(_SECRET, _LONG_TAG), *args, **kwargs)

    return grow


class TestForkPreservesSectionMarkers:
    """The in-process copy path."""

    @pytest.mark.asyncio
    async def test_fork_copies_the_marker_and_its_label(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("markerfork")
        slot.append("user", "before", "msg msg-u")
        slot.append(
            SECTION_MARKER_ROLE, "— End of section: Phase one —", "", meta={"label": "Phase one"}
        )
        slot.append("assistant", "after", "msg msg-a")
        slot._resumed_count = len(slot.messages)
        slot._disk_window_len = len(slot.messages)
        slot._dirty = False

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/markerfork/fork", json={})
            payload = await resp.json()

        assert resp.status == 200, f"fork failed: {payload}"
        forked = state._slots[payload["key"]]
        roles = [m.get("role") for m in forked.messages]
        assert SECTION_MARKER_ROLE in roles, (
            "the fork dropped the section marker: the copied transcript keeps every "
            f"turn but loses the boundary between them, roles={roles}"
        )
        marker = next(m for m in forked.messages if m.get("role") == SECTION_MARKER_ROLE)
        assert marker["cls"] == ""
        assert (marker.get("meta") or {}).get("label") == "Phase one", (
            "the marker survived but its label metadata did not, so the divider "
            f"renders unlabelled after a fork: meta={marker.get('meta')!r}"
        )

    @pytest.mark.asyncio
    async def test_a_marker_does_not_shift_the_fork_index_space(self, tmp_path, monkeypatch):
        """``at_message_index`` counts visible TURNS, markers excluded.

        The negative control for the fix: preserving markers must not smuggle them
        into the index space, or an index a caller already holds selects a
        different turn than it did before.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("markerindex")
        slot.append("user", "turn-0", "msg msg-u")
        slot.append(
            SECTION_MARKER_ROLE, "— End of section: Phase one —", "", meta={"label": "Phase one"}
        )
        slot.append("assistant", "turn-1", "msg msg-a")
        slot._resumed_count = len(slot.messages)
        slot._disk_window_len = len(slot.messages)
        slot._dirty = False

        async with TestClient(TestServer(_make_app(state))) as client:
            # Index 1 is the ASSISTANT turn (markers are not counted). Forking a
            # head at index 1 must therefore keep both turns.
            resp = await client.post(
                "/api/chat/slots/markerindex/fork", json={"at_message_index": 1}
            )
            payload = await resp.json()

        assert resp.status == 200, f"fork failed: {payload}"
        forked = state._slots[payload["key"]]
        contents = [m.get("content") for m in forked.messages]
        assert "turn-0" in contents and "turn-1" in contents, (
            "index 1 no longer names the assistant turn, so the marker entered the "
            f"fork index space and shifted the fork point: contents={contents}"
        )

    @pytest.mark.asyncio
    async def test_a_head_fork_keeps_the_marker_that_closes_its_last_turn(
        self, tmp_path, monkeypatch
    ):
        """A marker sits AFTER the turn whose section it closes, so a head slice
        ending at that turn must carry it. Cutting at ``position + 1`` drops it,
        silently moving the boundary the fork was supposed to preserve.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("headslice")
        slot.append("user", "turn-0", "msg msg-u")
        slot.append(
            SECTION_MARKER_ROLE, "— End of section: Phase one —", "", meta={"label": "Phase one"}
        )
        slot.append("assistant", "turn-1", "msg msg-a")
        slot._resumed_count = len(slot.messages)
        slot._disk_window_len = len(slot.messages)
        slot._dirty = False

        async with TestClient(TestServer(_make_app(state))) as client:
            # Head fork at the USER turn: the marker closing it must travel along.
            resp = await client.post("/api/chat/slots/headslice/fork", json={"at_message_index": 0})
            payload = await resp.json()

        assert resp.status == 200, f"fork failed: {payload}"
        forked = state._slots[payload["key"]]
        roles = [m.get("role") for m in forked.messages]
        contents = [m.get("content") for m in forked.messages]
        assert "turn-1" not in contents, f"head fork over-copied: contents={contents}"
        assert SECTION_MARKER_ROLE in roles, (
            "the head slice dropped the marker that closes its own last turn: "
            f"roles={roles} contents={contents}"
        )

    @pytest.mark.asyncio
    async def test_a_tail_fork_does_not_open_on_an_orphaned_marker(self, tmp_path, monkeypatch):
        """The mirror side: a tail starting at ``position + 1`` opens on the marker
        that closed the PREVIOUS turn, so the forked transcript begins with an
        "end of" rule for a section it does not contain.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_cfg = MagicMock()
        mock_cfg.dashboard.tail_fork_enabled = True
        monkeypatch.setattr("kiro_crew.dashboard.chat_fork.KiroCrewConfig.load", lambda: mock_cfg)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("tailslice")
        slot.append("user", "turn-0", "msg msg-u")
        slot.append(
            SECTION_MARKER_ROLE, "— End of section: Phase one —", "", meta={"label": "Phase one"}
        )
        slot.append("assistant", "turn-1", "msg msg-a")
        slot._resumed_count = len(slot.messages)
        slot._disk_window_len = len(slot.messages)
        slot._dirty = False

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/tailslice/fork",
                json={"at_message_index": 0, "direction": "tail"},
            )
            payload = await resp.json()

        assert resp.status == 200, f"tail fork failed: {payload}"
        forked = state._slots[payload["key"]]
        roles = [m.get("role") for m in forked.messages]
        assert (
            roles and roles[0] != SECTION_MARKER_ROLE
        ), f"the tail opens on an orphaned section boundary: roles={roles}"
        assert "turn-1" in [m.get("content") for m in forked.messages]


class TestTransferPreservesSectionMarkers:
    """The cross-instance copy path."""

    @pytest.mark.asyncio
    async def test_bundle_carries_markers_out_of_band_with_label(self, tmp_path):
        from test_session_transfer import _slot, _state

        msgs = [
            {"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""},
            _marker(),
            {"role": "assistant", "content": "after", "cls": "msg msg-a", "ts": ""},
        ]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")

        roles = [m["role"] for m in bundle["messages"]]
        assert SECTION_MARKER_ROLE not in roles, (
            "the marker was put INSIDE messages, where the importer validates roles "
            f"strictly -- an older peer would reject the whole bundle: roles={roles}"
        )
        markers = bundle.get("section_markers")
        assert markers, f"the bundle dropped the section marker entirely: {bundle.keys()}"
        assert (
            markers[0]["label"] == "Phase one"
        ), f"the marker travelled without its label: {markers[0]!r}"
        assert markers[0]["at"] == 1, (
            "the marker's insertion point must be its index in the visible message "
            f"list, so it lands between the same two turns: {markers[0]!r}"
        )

    @pytest.mark.asyncio
    async def test_bundle_omits_the_field_when_there_are_no_markers(self, tmp_path):
        """Back-compat control: a marker-free session produces the OLD bundle shape."""
        from test_session_transfer import _slot, _state

        msgs = [{"role": "user", "content": "hi", "cls": "msg msg-u", "ts": ""}]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")
        assert "section_markers" not in bundle, (
            "an empty sidecar was emitted, changing the wire shape for every "
            "marker-free session rather than only for sessions that have markers"
        )

    def test_validate_accepts_markers_and_rejects_an_out_of_range_index(self):
        base = {
            "bundle_version": BUNDLE_VERSION,
            "title": "t",
            "origin": "mac",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
        }

        ok, err = _validate_bundle(
            {**base, "section_markers": [{"at": 1, "label": "L", "content": "— L —", "ts": ""}]}
        )
        assert err is None, f"a well-formed sidecar was rejected: {err}"
        assert ok["section_markers"][0]["label"] == "L"

        # ``at`` indexes the message list, so 2 is past the end of a 1-message
        # bundle. A peer-supplied index must be bounds-checked, not trusted.
        _, err = _validate_bundle(
            {**base, "section_markers": [{"at": 2, "label": "L", "content": "x", "ts": ""}]}
        )
        assert err is not None, "an out-of-range peer-supplied marker index was accepted"

    def test_validate_refuses_an_imported_label_the_schema_would_reject(self):
        """An imported label is schema-validated, not shortened to fit.

        A marker created through the tool passes ``SECTION_MARKER_SCHEMA``; an imported
        one never goes through creation, so truncating here would accept 121-500 chars
        and line-break control characters that the one-line rule cannot render.
        """
        from kiro_crew import validation

        base = {
            "bundle_version": BUNDLE_VERSION,
            "title": "t",
            "origin": "mac",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
        }
        cap = next(f.max_len for f in validation.SECTION_MARKER_SCHEMA.fields if f.name == "label")

        # Read off the schema rather than re-spelled, so the test cannot drift from it.
        _, err = _validate_bundle(
            {**base, "section_markers": [{"at": 1, "label": "x" * (cap + 1), "ts": ""}]}
        )
        assert err is not None, f"a label of {cap + 1} chars was accepted"

        for bad, what in ((("a\nb"), "newline"), ("a\u2028b", "line separator")):
            _, err = _validate_bundle(
                {**base, "section_markers": [{"at": 1, "label": bad, "ts": ""}]}
            )
            assert err is not None, f"a label carrying a {what} was accepted"

        # Positive control: exactly at the cap, no control characters, still imports.
        ok, err = _validate_bundle(
            {**base, "section_markers": [{"at": 1, "label": "y" * cap, "ts": ""}]}
        )
        assert err is None, f"a label at the cap was wrongly refused: {err}"
        assert ok["section_markers"][0]["label"] == "y" * cap, "the label was altered"

    def test_validate_refuses_an_imported_ts_that_is_not_a_bounded_timestamp(self):
        """A peer bundle is untrusted, so an unbounded ``ts`` would defeat the caps on
        the label and content beside it."""
        base = {
            "bundle_version": BUNDLE_VERSION,
            "title": "t",
            "origin": "mac",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
        }
        for bad, what in (("1" * 65, "over-long"), ("not-a-time", "non-ISO"), (17, "non-string")):
            _, err = _validate_bundle(
                {**base, "section_markers": [{"at": 1, "label": "L", "ts": bad}]}
            )
            assert err is not None, f"a {what} marker ts was accepted"

        for good in ("", "2026-11-04T16:30:20.123456+00:00"):
            ok, err = _validate_bundle(
                {**base, "section_markers": [{"at": 1, "label": "L", "ts": good}]}
            )
            assert err is None, f"a valid marker ts {good!r} was refused: {err}"
            assert ok["section_markers"][0]["ts"] == good

    def test_a_marker_ts_past_the_clock_is_refused_not_crashed_on(self):
        """A marker ts later than this host's clock plus the skew allowance is refused.

        Each row after a marker, imported or appended live, is stamped one microsecond
        past it, so a year-9999 ts overflows on import or on the next message.
        """
        from datetime import datetime, timedelta, timezone

        from kiro_crew.dashboard.session_transfer import _MARKER_TS_CLOCK_SKEW

        base = {
            "bundle_version": BUNDLE_VERSION,
            "title": "t",
            "origin": "mac",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
        }
        too_late = (datetime.now(timezone.utc) + 2 * _MARKER_TS_CLOCK_SKEW).isoformat()
        for bad in ("9999-12-31T23:59:59.999999+00:00", "9999-12-31T23:59:59.999999", too_late):
            for at in (0, 1):
                _, err = _validate_bundle(
                    {**base, "section_markers": [{"at": at, "label": "L", "ts": bad}]}
                )
                assert err is not None, f"a future marker ts was accepted at {at}: {bad}"
                assert "transfer_section_marker_bad_ts" in err.text

        ahead = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        ok, err = _validate_bundle(
            {
                **base,
                "messages": [
                    {"role": "user", "content": "a", "ts": ""},
                    {"role": "assistant", "content": "b", "ts": ""},
                ],
                "section_markers": [{"at": 0, "label": "L", "ts": ahead}],
            }
        )
        assert err is None, f"a marker ts inside the skew allowance was refused: {err}"
        rows = _build_redacted_rows(ok["messages"], ok["section_markers"])
        assert [r["role"] for r in rows] == [SECTION_MARKER_ROLE, "user", "assistant"]

    def test_imported_marker_content_is_recapped_after_redaction(self, monkeypatch):
        """A replacement longer than the secret makes an at-cap content grow.

        Stored un-capped, the next export carries it and the receiver refuses the
        whole bundle with transfer_section_marker_too_long.
        """
        from kiro_crew.dashboard import chat_handlers

        real_rows = chat_handlers._redact_history_rows

        def grow_rows(rows, **kwargs):
            for row in rows:
                row["content"] = row["content"].replace(_SECRET, _LONG_TAG)
            return real_rows(rows, **kwargs)

        monkeypatch.setattr(chat_handlers, "_redact_history_rows", grow_rows)
        secret = _SECRET
        content = secret + "x" * (_MAX_TITLE_CHARS - len(secret))
        ok, err = _validate_bundle(
            {
                "bundle_version": BUNDLE_VERSION,
                "title": "t",
                "origin": "mac",
                "messages": [{"role": "user", "content": "hi", "ts": ""}],
                "section_markers": [{"at": 1, "label": "L", "content": content, "ts": ""}],
            }
        )
        assert err is None, f"an at-cap content was refused: {err}"
        rows = _build_redacted_rows(ok["messages"], ok["section_markers"])
        stored = next(r for r in rows if r["role"] == SECTION_MARKER_ROLE)["content"]
        assert secret not in stored
        assert 0 < len(stored) <= _MAX_TITLE_CHARS, f"stored {len(stored)} chars"

    @pytest.mark.asyncio
    async def test_exported_marker_content_is_capped_after_redaction(self, monkeypatch):
        from test_session_transfer import _slot, _state

        import kiro_crew.dashboard.session_transfer as st

        monkeypatch.setattr(st, "redact_credentials", _lengthening(st.redact_credentials))
        secret = _SECRET
        msgs = [
            {"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""},
            {
                "role": SECTION_MARKER_ROLE,
                "content": secret + "x" * (_MAX_TITLE_CHARS - len(secret)),
                "cls": "",
                "ts": "",
                "meta": {"label": "kept"},
            },
        ]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")
        sent = bundle["section_markers"][0]["content"]
        assert secret not in sent
        assert 0 < len(sent) <= _MAX_TITLE_CHARS, f"sent {len(sent)} chars"
        _, err = _validate_bundle(bundle)
        assert err is None, f"the receiver refused this host's own export: {err}"

    @pytest.mark.asyncio
    async def test_exported_marker_label_is_capped_after_redaction(self, monkeypatch):
        from test_session_transfer import _slot, _state

        import kiro_crew.dashboard.session_transfer as st

        monkeypatch.setattr(st, "redact_credentials", _lengthening(st.redact_credentials))
        cap = validation.max_section_label()
        label = "x" * (cap - len(_SECRET)) + _SECRET
        msgs = [
            {"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""},
            {
                "role": SECTION_MARKER_ROLE,
                "content": "— End of section —",
                "cls": "",
                "ts": "",
                "meta": {"label": label},
            },
        ]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")
        sent = bundle["section_markers"][0]["label"]
        assert _SECRET not in sent
        assert 0 < len(sent) <= cap, f"sent {len(sent)} chars"
        _, err = _validate_bundle(bundle)
        assert err is None, f"the receiver refused this host's own export: {err}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_ts", [None, 1733990400, {"t": 1}])
    async def test_a_non_string_marker_ts_is_exported_as_empty(self, bad_ts):
        from test_session_transfer import _slot, _state

        msgs = [
            {"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""},
            {**_marker("kept"), "ts": bad_ts},
        ]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")
        assert bundle["section_markers"][0]["ts"] == ""
        _, err = _validate_bundle(bundle)
        assert err is None, f"the receiver refused this host's own export: {err}"

    @pytest.mark.asyncio
    async def test_a_string_marker_ts_is_exported_unchanged(self):
        from test_session_transfer import _slot, _state

        msgs = [{"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""}, _marker()]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")
        assert bundle["section_markers"][0]["ts"] == "2026-09-04T10:00:00Z"

    def test_an_imported_label_is_stored_cleaned_not_raw(self):
        """The validator both REFUSES and CLEANS, and the two halves differ.

        An over-cap or line-broken label is refused outright (the test above), but
        Cc/Cf/Cs are STRIPPED and the cleaned value returned. Discarding that return
        and storing the raw string would let an imported marker carry a bidi override
        or zero-width run that a marker created through the tool can never hold.
        """
        from kiro_crew import validation

        base = {
            "bundle_version": BUNDLE_VERSION,
            "title": "t",
            "origin": "mac",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
        }
        for raw, what in (
            ("item\u200b42", "zero-width space"),
            ("item\u202e42", "bidi override"),
            ("item\u00ad42", "soft hyphen"),
        ):
            # The expectation comes from the validator itself, so this cannot drift
            # from whichever categories the shared sweep actually strips.
            expected = validation.validate_tool_args(
                {"label": raw}, validation.SECTION_MARKER_SCHEMA
            )["label"]
            assert expected != raw, f"the sweep no longer strips a {what}; test is vacuous"

            ok, err = _validate_bundle(
                {**base, "section_markers": [{"at": 1, "label": raw, "ts": ""}]}
            )
            assert err is None, f"a cleanable label was refused: {err}"
            stored = ok["section_markers"][0]["label"]
            assert stored == expected, f"a {what} survived import: {stored!r}"

    def test_validate_tolerates_a_bundle_with_no_sidecar(self):
        """An older peer sends no such key at all; that is normal, not an error."""
        ok, err = _validate_bundle(
            {
                "bundle_version": BUNDLE_VERSION,
                "title": "t",
                "origin": "mac",
                "messages": [{"role": "user", "content": "hi", "ts": ""}],
            }
        )
        assert err is None, f"a v1/v2 bundle without the sidecar was rejected: {err}"
        assert ok["section_markers"] == []

    @pytest.mark.asyncio
    async def test_imported_markers_land_between_the_turns_they_separated(
        self, tmp_path, monkeypatch
    ):
        """Placement is the whole job: a marker's ``at`` indexes the MESSAGE sequence.

        Import splices markers into the row sequence before the shared materialiser
        hydrates it, so an off-by-one does not error — it silently moves a chapter
        break to the wrong seam, or drops a trailing one whose index equals
        ``len(messages)`` and which no per-message step ever reaches. Pinning the
        whole role order catches both, and catches a reordering that leaves the
        count right.
        """
        from test_session_transfer import _make_request

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        before = set(state._slots)

        body = {
            "bundle_version": BUNDLE_VERSION,
            "title": "imported",
            "origin": "peer",
            "messages": [
                {"role": "user", "content": "first", "ts": ""},
                {"role": "assistant", "content": "second", "ts": ""},
            ],
            "section_markers": [
                {"at": 0, "label": "leading", "content": "— End of section: leading —", "ts": ""},
                {"at": 1, "label": "middle", "content": "— End of section: middle —", "ts": ""},
                {"at": 2, "label": "trailing", "content": "— End of section: trailing —", "ts": ""},
            ],
        }

        import kiro_crew.dashboard.session_transfer as st

        resp = await st.api_chat_slot_import(_make_request(state, body))
        assert resp.status == 200, f"import failed: {resp.text}"

        imported = next(state._slots[k] for k in set(state._slots) - before)
        roles = [m.get("role") for m in imported.messages]
        assert roles == [
            SECTION_MARKER_ROLE,
            "user",
            SECTION_MARKER_ROLE,
            "assistant",
            SECTION_MARKER_ROLE,
        ], f"markers did not land at the seams they were recorded at: {roles}"
        labels = [
            (m.get("meta") or {}).get("label")
            for m in imported.messages
            if m.get("role") == SECTION_MARKER_ROLE
        ]
        assert labels == [
            "leading",
            "middle",
            "trailing",
        ], f"markers landed in the wrong order: {labels}"


class TestTransferCapCannotOverrunTheSlot:
    """The import's row budget and the slot cap must stay tied, not merely happen to match.

    A destination slot front-trims past ``_MAX_SLOT_MESSAGES``, and for rows not yet
    persisted that trim is silent and unrecoverable. An import contributes messages AND
    markers, so what keeps it inside the slot cap is that both ride ONE row window
    whose limit is below that cap, across two constants in different modules that
    nothing connects. This is where that connection fails loudly if either end moves.
    """

    def test_the_import_window_cannot_overrun_the_destination_slot(self):
        """A maximal import must not overrun the destination slot's own cap.

        The two constants are INDEPENDENT literals, so comparing them is a real check
        rather than a vacuous one: neither side moves when the other does. What it
        catches is a row source arriving with a budget of its OWN, which would make
        the worst case a multiple of the window again, and either literal drifting.
        The sources are counted from a validated bundle rather than restated, so a new
        list cannot be added without this failing.
        """
        from kiro_crew.dashboard.session_transfer_install import _IMPORT_WINDOW
        from kiro_crew.dashboard.state import _MAX_SLOT_MESSAGES

        ok, err = _validate_bundle(
            {
                "bundle_version": BUNDLE_VERSION,
                "title": "t",
                "origin": "mac",
                "messages": [{"role": "user", "content": "hi", "ts": ""}],
                "section_markers": [{"at": 1, "label": "L", "ts": ""}],
            }
        )
        assert err is None, f"the probe bundle was rejected: {err}"

        # Every value that becomes transcript ROWS in the destination slot. A scalar or a
        # non-row list (title, origin) is not one; both current sources are lists of rows.
        row_sources = {
            k for k, v in ok.items() if isinstance(v, list) and all(isinstance(e, dict) for e in v)
        }
        assert row_sources == {"messages", "section_markers"}, (
            f"the bundle's row sources changed to {sorted(row_sources)}; "
            f"the window budget must be updated with them"
        )
        assert _IMPORT_WINDOW <= _MAX_SLOT_MESSAGES, (
            f"an import's {_IMPORT_WINDOW}-row window overruns the "
            f"{_MAX_SLOT_MESSAGES}-row slot cap"
        )

    def test_both_element_classes_land_in_the_one_list_that_window_bounds(self):
        """The comparison above holds only while markers share the messages' window.

        Read off the module rather than restated: a second ``window_limit`` on either
        class is exactly the drift the derivation exists to prevent.
        """
        from kiro_crew.dashboard import session_transfer_install
        from kiro_crew.dashboard.session_transfer_install import _splice_section_markers

        rows = [
            {"role": "user", "content": "a", "ts": ""},
            {"role": "assistant", "content": "b", "ts": ""},
        ]
        markers = [{"at": 1, "label": "L", "content": "c", "ts": ""}]
        assert len(_splice_section_markers(rows, markers)) == len(rows) + len(markers)

        source = pathlib.Path(session_transfer_install.__file__).read_text(encoding="utf-8")
        assert source.count("window_limit=_IMPORT_WINDOW") == 1, "the row window moved"


class TestProvenanceRefusalsShareOneSkeleton:
    """Two refusals, one gate: the shared clauses must come from one place.

    Pinned VERBATIM because the surrounding comment states that extending the
    directive set must not silently reword an unrelated tool's refusal. These
    assertions are what make that a checkable promise rather than an intention: a
    reword shows up here, while a pure factoring does not. Read by CALLING the
    gate, so no particular factoring of the two sentences is pinned alongside
    their text.
    """

    @staticmethod
    async def _refusal(kind: str, args: dict) -> str:
        from kiro_crew.dashboard.session_directive_apply import apply_session_directive

        class _Slot:
            key = "dashboard:x"

        return str(
            await apply_session_directive(
                None, _Slot(), "dashboard:x", kind, args, producer_is_user_facing=False
            )
        )

    @pytest.mark.asyncio
    async def test_the_surface_directive_refusal_is_unchanged(self):
        assert await self._refusal("set_project", {"path": "/tmp"}) == (
            "Error: set_project only works from a user-facing session (dashboard "
            "or a messaging channel); headless callers such as cron jobs and "
            "sub-agents are refused (this turn is 'dashboard:x'). "
            "Nothing was changed."
        )

    @pytest.mark.asyncio
    async def test_the_marker_refusal_is_unchanged(self):
        assert await self._refusal("section_marker", {"label": "unit"}) == (
            "Error: section_marker only works from a turn a person sent; cron "
            "jobs, sub-agents, task-runner turns and this session's own wakes are "
            "refused even when this session has an open dashboard tab (this "
            "turn is 'dashboard:x'). Nothing was changed."
        )


class TestSectionMarkerLabelIsRedactedAtBothBoundaries:
    """A label is a SECOND copy of caller text, so it needs the same scrub.

    Redacting the rendered divider content but not the label leaves the credential
    crossing the boundary in a field nobody looked at.
    """

    @pytest.mark.asyncio
    async def test_egress_redacts_the_label_not_only_the_content(self):
        from test_session_transfer import _slot, _state

        secret = _SECRET
        msgs = [
            {"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""},
            {
                "role": SECTION_MARKER_ROLE,
                "content": f"— End of section: {secret} —",
                "cls": "",
                "ts": "",
                "meta": {"label": secret},
            },
        ]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")

        marker = bundle["section_markers"][0]
        assert (
            secret not in marker["content"]
        ), f"the rendered content left the host unredacted: {marker['content']!r}"
        assert secret not in marker["label"], (
            "the label left the host unredacted while its own content was scrubbed, so "
            f"the secret crossed the egress boundary in the label field: {marker['label']!r}"
        )

    def test_ingress_rejects_an_oversized_marker_content_rather_than_shortening_it(self):
        """No producer writes near the cap, so an over-cap content is a malformed bundle.

        Shortening it instead would import a peer's truncated prose as though the
        sender had meant it, and hand the redaction regexes an unbounded string.
        """
        base = {
            "bundle_version": BUNDLE_VERSION,
            "title": "t",
            "origin": "mac",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
        }
        oversized = "x" * (_MAX_TITLE_CHARS + 1)
        _, err = _validate_bundle(
            {**base, "section_markers": [{"at": 1, "label": "L", "content": oversized, "ts": ""}]}
        )
        assert err is not None, "an over-cap peer marker content was accepted"

        # Just inside the bound still imports, so the guard is a bound and not a ban.
        ok, err = _validate_bundle(
            {
                **base,
                "section_markers": [
                    {"at": 1, "label": "L", "content": "x" * _MAX_TITLE_CHARS, "ts": ""}
                ],
            }
        )
        assert err is None, f"a marker at exactly the bound was rejected: {err}"
        assert len(ok["section_markers"][0]["content"]) == _MAX_TITLE_CHARS

    def test_ingress_redacts_an_admitted_marker_content(self):
        """An admitted marker is still peer text, so it is scrubbed before storage.

        The reject above bounds the raw value; the row redaction pass then scrubs
        the whole admitted string, so no credential survives as an unmatched prefix.
        """
        secret = _SECRET
        pad = "x" * (_MAX_TITLE_CHARS - len(secret) - 10)
        ok, err = _validate_bundle(
            {
                "bundle_version": BUNDLE_VERSION,
                "title": "t",
                "origin": "mac",
                "messages": [{"role": "user", "content": "hi", "ts": ""}],
                "section_markers": [
                    {"at": 1, "label": "L", "content": f"{pad}{secret} tail", "ts": ""}
                ],
            }
        )
        assert err is None, f"a well-formed bundle was rejected: {err}"
        rows = _build_redacted_rows(ok["messages"], ok["section_markers"])
        stored = next(r for r in rows if r["role"] == SECTION_MARKER_ROLE)["content"]
        assert secret not in stored, (
            "a credential inside an admitted marker content reached storage raw: "
            f"{stored[-40:]!r}"
        )
        # Positive control: the benign padding survives, so the assertion above is
        # not passing because the content was dropped wholesale.
        assert "x" in stored

    @pytest.mark.asyncio
    async def test_ingress_redacts_a_peer_supplied_label(self, tmp_path, monkeypatch):
        """The importer must not assume a well-behaved sender.

        A marker is never a user turn, so unlike a human's own words it carries no
        verbatim exemption on the way in.
        """
        from test_session_transfer import _make_request

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        secret = _SECRET
        state = _make_state(tmp_path)
        before = set(state._slots)

        body = {
            "bundle_version": BUNDLE_VERSION,
            "title": "imported",
            "origin": "peer",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
            "section_markers": [
                {"at": 1, "label": secret, "content": f"— End of section: {secret} —", "ts": ""}
            ],
        }

        import kiro_crew.dashboard.session_transfer as st

        resp = await st.api_chat_slot_import(_make_request(state, body))
        assert resp.status == 200, f"import failed: {resp.text}"

        imported = next(state._slots[k] for k in set(state._slots) - before)
        marker = next(m for m in imported.messages if m.get("role") == SECTION_MARKER_ROLE)
        assert marker["cls"] == ""
        assert secret not in marker.get(
            "content", ""
        ), f"peer content landed unredacted: {marker.get('content')!r}"
        assert secret not in (marker.get("meta") or {}).get("label", ""), (
            "a peer-supplied label landed unredacted in this host's transcript: "
            f"{(marker.get('meta') or {}).get('label')!r}"
        )

    @pytest.mark.asyncio
    async def test_ingress_recaps_a_label_that_redaction_lengthened(self, tmp_path, monkeypatch):
        """Redaction can make a label LONGER, so the cap has to be re-applied after it.

        A replacement longer than the secret makes a label the validator accepted at
        exactly the cap leave redaction over it. Storing that un-capped
        is invisible here and surfaces one hop later: the next export re-emits the
        over-cap label and the receiving validator rejects the whole bundle.
        """
        from test_session_transfer import _make_request

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        import kiro_crew.dashboard.session_transfer as st
        from kiro_crew import validation

        monkeypatch.setattr(st, "redact_credentials", _lengthening(st.redact_credentials))
        cap = validation.max_section_label()
        secret = _SECRET
        # Exactly at the cap on the wire, so only the redaction delta can push it over.
        label = secret + "x" * (cap - len(secret))
        assert len(label) == cap
        state = _make_state(tmp_path)
        before = set(state._slots)

        body = {
            "bundle_version": BUNDLE_VERSION,
            "title": "imported",
            "origin": "peer",
            "messages": [{"role": "user", "content": "hi", "ts": ""}],
            "section_markers": [
                {"at": 1, "label": label, "content": "— End of section —", "ts": ""}
            ],
        }

        import kiro_crew.dashboard.session_transfer as st

        resp = await st.api_chat_slot_import(_make_request(state, body))
        assert resp.status == 200, f"import failed: {resp.text}"

        imported = next(state._slots[k] for k in set(state._slots) - before)
        marker = next(m for m in imported.messages if m.get("role") == SECTION_MARKER_ROLE)
        stored = (marker.get("meta") or {}).get("label", "")
        assert len(stored) <= cap, (
            f"redaction lengthened the label to {len(stored)} > {cap} and it was stored "
            f"un-capped, so the next export emits a bundle its receiver rejects: {stored!r}"
        )
        # Positive control: the label is capped, not emptied -- an empty one would
        # satisfy the length assertion while proving nothing about the cap.
        assert stored, "the label was dropped wholesale rather than capped"


class TestMalformedMarkerContentDoesNotCrashEitherCopyPath:
    """A corrupted history row must not 500 the copy.

    The redactor's URL scan runs a regex over the content, which raises TypeError
    on a non-string. Both copy paths feed marker content to it, so a tampered or
    truncated history file would take the whole fork/transfer down. The content is
    coerced at each boundary instead, mirroring the marker label beside it.
    """

    @pytest.mark.asyncio
    async def test_fork_survives_a_non_string_marker_content(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("markerbad")
        slot.append("user", "before", "msg msg-u")
        slot.append(SECTION_MARKER_ROLE, "— End of section: ok —", "", meta={"label": "ok"})
        slot.messages[-1]["content"] = {"tampered": ["not", "a", "string"]}
        slot.append("assistant", "after", "msg msg-a")
        slot._resumed_count = len(slot.messages)
        slot._disk_window_len = len(slot.messages)
        slot._dirty = False
        source_len = len(slot.messages)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/markerbad/fork", json={})
            payload = await resp.json()

        assert resp.status == 200, f"a malformed marker content crashed the fork: {payload}"
        assert len(slot.messages) == source_len, "the failed copy mutated the source transcript"
        forked = state._slots[payload["key"]]
        marker = next(m for m in forked.messages if m.get("role") == SECTION_MARKER_ROLE)
        assert marker.get("content") == "", (
            "the non-string content was copied through instead of being coerced: "
            f"{marker.get('content')!r}"
        )

    @pytest.mark.asyncio
    async def test_fork_keeps_a_structured_user_message(self, tmp_path, monkeypatch):
        """Only a marker's content is coerced; a user row keeps what base copied."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("structured")
        slot.append("user", "placeholder", "msg msg-u")
        parts = [{"type": "text", "text": "keep this message"}]
        slot.messages[-1]["content"] = parts
        slot.append("assistant", "after", "msg msg-a")
        slot._resumed_count = len(slot.messages)
        slot._disk_window_len = len(slot.messages)
        slot._dirty = False

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/structured/fork", json={})
            payload = await resp.json()

        assert resp.status == 200, f"the fork failed: {payload}"
        forked = state._slots[payload["key"]]
        user = next(m for m in forked.messages if m.get("role") == "user")
        assert user.get("content") == parts, f"the user message was erased: {user!r}"

    @pytest.mark.asyncio
    async def test_transfer_export_survives_a_non_string_marker_content(self):
        from test_session_transfer import _slot, _state

        msgs = [
            {"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""},
            {
                "role": SECTION_MARKER_ROLE,
                "content": {"tampered": ["not", "a", "string"]},
                "cls": "",
                "ts": "",
                "meta": {"label": "ok"},
            },
        ]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")

        marker = bundle["section_markers"][0]
        assert marker["content"] == "", (
            "the non-string content reached the bundle instead of being coerced: "
            f"{marker['content']!r}"
        )
        assert marker["label"] == "ok", "the sibling label was lost with the bad content"

    @pytest.mark.asyncio
    async def test_an_ordinary_marker_still_copies_through_redacted(self):
        """The negative control: the guard must reject a TYPE, not blank every marker."""
        from test_session_transfer import _slot, _state

        secret = _SECRET
        msgs = [
            {"role": "user", "content": "before", "cls": "msg msg-u", "ts": ""},
            {
                "role": SECTION_MARKER_ROLE,
                "content": f"— End of section: {secret} —",
                "cls": "",
                "ts": "",
                "meta": {"label": "kept"},
            },
        ]
        bundle = await build_transfer_bundle_async(_state(msgs), _slot(msgs), origin="mac")

        marker = bundle["section_markers"][0]
        assert marker["content"], "the guard blanked a well-formed string content"
        assert secret not in marker["content"], "the string path stopped redacting"
        assert marker["label"] == "kept"


class TestPeerLabelIsBoundedBeforeValidation:
    """An imported label is bounded on RAW length before the validator runs.

    The validator is not a safe place to absorb an unbounded string from an untrusted
    peer: the bundle endpoint accepts a multi-megabyte body, so validating a label of
    that size is work done on the caller's behalf. The bound is read off the schema
    rather than re-spelled, so the two cannot drift apart.
    """

    def test_an_oversized_label_is_rejected_rather_than_validated(self, monkeypatch):
        # Rejection alone would be vacuous — the schema's own max_len refuses this too.
        # Spy on the validator: the finding is about what reaches it, not the outcome.
        from kiro_crew import validation
        from kiro_crew.dashboard.session_transfer import _validate_bundle

        seen: list[object] = []
        real = validation.validate_tool_args

        def spy(*args, **kwargs):
            seen.append(args)
            return real(*args, **kwargs)

        monkeypatch.setattr(validation, "validate_tool_args", spy)

        cap = validation.max_section_label()
        ok, err = _validate_bundle(
            {
                "bundle_version": BUNDLE_VERSION,
                "title": "t",
                "origin": "mac",
                "messages": [{"role": "user", "content": "hi", "ts": ""}],
                "section_markers": [{"at": 1, "label": "x" * (cap + 1), "ts": ""}],
            }
        )
        assert err is not None, "an over-cap label was accepted"
        assert ok == {}, "a rejected bundle must yield no cleaned payload"
        assert seen == [], "the validator ran on an over-cap label instead of being spared it"

    def test_a_label_exactly_at_the_bound_still_imports(self):
        # The bound must reject only what exceeds it; an at-cap label is legal input
        # and a guard that also refused it would be indistinguishable from a bug.
        from kiro_crew.dashboard.session_transfer import _validate_bundle

        cap = validation.max_section_label()
        ok, err = _validate_bundle(
            {
                "bundle_version": BUNDLE_VERSION,
                "title": "t",
                "origin": "mac",
                "messages": [{"role": "user", "content": "hi", "ts": ""}],
                "section_markers": [{"at": 1, "label": "y" * cap, "ts": ""}],
            }
        )
        assert err is None, f"an at-cap label was rejected: {err}"
        assert len(ok["section_markers"][0]["label"]) == cap


def _four_mib_host(st, monkeypatch) -> None:
    """A 4 MiB host where only the per-row allowance counts, so a refusal can only
    come from rows."""
    monkeypatch.setattr(st, "_cgroup_memory_bounds", lambda: (None, None))
    monkeypatch.setattr(st.platform_compat, "host_total_mib", lambda: 4)
    monkeypatch.setattr(st.platform_compat, "host_available_mib", lambda: 4)
    monkeypatch.setattr(st, "_MEMORY_HEADROOM_BYTES", 0)
    monkeypatch.setattr(st, "_memory_reserved", 0)
    monkeypatch.setattr(st, "_PER_VALUE_BYTES", 0)
    monkeypatch.setattr(st, "_PER_MESSAGE_BYTES", 512 * 1024)


def _marker_heavy_body(markers: int) -> dict:
    from session_transfer_helpers import _valid

    return _valid(section_markers=[{"at": 1, "label": "s", "ts": ""}] * markers)


def test_the_document_measure_counts_each_section_marker_as_a_row(tmp_path, monkeypatch):
    from kiro_crew.dashboard import session_transfer as st

    p = tmp_path / "doc.json"
    p.write_bytes(json.dumps(_marker_heavy_body(40)).encode())
    for chunk in (1, 2, 3, 4, 5, 7, 64, 1 << 20):
        monkeypatch.setattr(st, "_CHUNK_BYTES", chunk)
        assert st._measure_document(p)[1] >= 41, chunk


def test_the_document_measure_charges_rows_not_nested_objects(tmp_path, monkeypatch):
    """A ``meta`` inside a row and a Layer-B event are objects, not rows."""
    from session_transfer_helpers import _valid

    from kiro_crew.dashboard import session_transfer as st

    row = {"role": "user", "content": "x", "ts": "", "meta": {"a": {"b": {}}}}
    body = _valid(
        messages=[row] * 3,
        section_markers=[{"at": 1, "label": "s", "ts": ""}] * 2,
        layer_b={"sid": "s", "envelope": {}, "events": [{"e": {}}] * 7},
    )
    p = tmp_path / "doc.json"
    p.write_bytes(json.dumps(body).encode())
    for chunk in (1, 2, 3, 5, 7, 64, 1 << 20):
        monkeypatch.setattr(st, "_CHUNK_BYTES", chunk)
        assert st._measure_document(p)[1] == 5, chunk


@pytest.mark.asyncio
async def test_the_import_reserves_a_row_allowance_for_every_section_marker(monkeypatch):
    """One message and many markers: refused once the markers' rows outgrow the host."""
    from session_transfer_helpers import _run_import

    from kiro_crew.dashboard import session_transfer as st

    _four_mib_host(st, monkeypatch)

    assert (await _run_import(st, monkeypatch, _marker_heavy_body(0))).status == 200
    assert (await _run_import(st, monkeypatch, _marker_heavy_body(2000))).status == 413


def _escaped_key_document(markers: int) -> bytes:
    """A bundle whose every ``role`` and ``at`` key is spelled with a unicode escape,
    which JSON decoding turns back into the plain key."""
    doc = json.dumps(_marker_heavy_body(markers))
    return doc.replace('"role"', '"\\u0072ole"').replace('"at"', '"\\u0061t"').encode()


def test_escaped_keys_still_count_as_rows(tmp_path, monkeypatch):
    from kiro_crew.dashboard import session_transfer as st

    p = tmp_path / "doc.json"
    p.write_bytes(_escaped_key_document(40))
    assert b'"at"' not in p.read_bytes() and b'"role"' not in p.read_bytes()
    assert len(json.loads(p.read_bytes())["section_markers"]) == 40
    for chunk in (1, 2, 3, 5, 7, 64, 1 << 20):
        monkeypatch.setattr(st, "_CHUNK_BYTES", chunk)
        assert st._measure_document(p)[1] >= 41, chunk


@pytest.mark.asyncio
async def test_the_import_reserves_rows_for_markers_with_escaped_keys(monkeypatch):
    from session_transfer_helpers import _run_import

    from kiro_crew.dashboard import session_transfer as st

    _four_mib_host(st, monkeypatch)
    small, large = (gzip.compress(_escaped_key_document(n)) for n in (0, 2000))

    assert (await _run_import(st, monkeypatch, None, gz=small)).status == 200
    assert (await _run_import(st, monkeypatch, None, gz=large)).status == 413


@pytest.mark.asyncio
async def test_a_promotion_over_the_slot_cap_is_refused_not_trimmed(tmp_path, monkeypatch):
    """Promotion keeps every persisted row, so a system row that puts it past the
    cap refuses the copy rather than being dropped from it."""
    from kiro_crew.dashboard import chat_fork

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_fork, "_MAX_SLOT_MESSAGES", 4)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("secret", memory_mode="incognito")
    for role, content, cls in (
        ("user", "a", "msg msg-u"),
        ("assistant", "b", "msg msg-a"),
        ("system", "Stopped", "msg msg-sys"),
        ("user", "c", "msg msg-u"),
        ("assistant", "d", "msg msg-a"),
    ):
        slot.append(role, content, cls)
    slot._resumed_count = slot._disk_window_len = len(slot.messages)
    slot._dirty = False

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/secret/promote", json={})
        assert resp.status == 400, await resp.text()
        assert (await resp.json())["code"] == "fork_corpus_too_large"
    assert set(state._slots) == {"secret"}


def test_the_document_measure_keeps_small_state_for_deep_nesting(tmp_path, monkeypatch):
    """A long run of unclosed brackets, such as an expanded gzip bomb, counts no rows
    and is measured without holding state that grows with the run.

    The bound is on the peak above a plain chunked read of the same file, because
    the read buffer ``open`` allocates is sized by the Python version and the
    volume's block size, not by the measure."""
    import tracemalloc

    from kiro_crew.dashboard import session_transfer as st

    depth = 400_000
    chunk = 4096
    p = tmp_path / "deep.json"
    p.write_bytes(b'{"messages":[' + b"[" * depth + b"{}")
    monkeypatch.setattr(st, "_CHUNK_BYTES", chunk)

    def peak_of(read) -> tuple[int, object]:
        tracemalloc.start()
        try:
            result = read()
            return tracemalloc.get_traced_memory()[1], result
        finally:
            tracemalloc.stop()

    def read_only() -> None:
        with open(p, "rb") as f:
            while f.read(chunk):
                pass

    baseline, _ = peak_of(read_only)
    peak, measured = peak_of(lambda: st._measure_document(p))
    assert measured[1] == 0
    assert peak - baseline < depth // 4, (peak, baseline)


@pytest.mark.parametrize(
    ("markers", "code"),
    [
        ("x", "transfer_bad_section_markers"),
        ({"at": 1}, "transfer_bad_section_markers"),
        (["x"], "transfer_section_marker_not_object"),
        ([{"at": True, "label": "s"}], "transfer_section_marker_bad_at"),
        ([{"at": -1, "label": "s"}], "transfer_section_marker_bad_at"),
        ([{"at": "1", "label": "s"}], "transfer_section_marker_bad_at"),
        ([{"at": 1, "label": 3}], "transfer_section_marker_bad_text"),
        ([{"at": 1, "label": "s", "content": ["x"]}], "transfer_section_marker_bad_text"),
    ],
    ids=[
        "str",
        "dict",
        "not-object",
        "at-bool",
        "at-negative",
        "at-str",
        "label-int",
        "content-list",
    ],
)
def test_a_badly_shaped_section_marker_list_rejects_the_bundle(markers, code):
    from session_transfer_helpers import _valid

    from kiro_crew.dashboard import session_transfer as st

    validated, rejection = st._validate_bundle(_valid(section_markers=markers))
    assert validated == {}
    assert rejection is not None and rejection.status == 400
    assert json.loads(rejection.body)["code"] == code


def test_a_prefix_marker_row_is_drawn_as_a_rule():
    from kiro_crew.dashboard.session_transfer_install import _prefix_row

    row = _prefix_row({"role": SECTION_MARKER_ROLE, "content": "", "ts": "t", "meta": {"mid": "m"}})
    assert row["cls"] == ""
    assert _prefix_row({"role": "user", "content": "", "ts": "", "meta": {}})["cls"] == "msg msg-u"
