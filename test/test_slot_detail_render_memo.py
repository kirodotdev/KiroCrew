"""The slot-detail render reuses unchanged rows without changing a byte of output.

``wire_render.prepare_messages_json`` must return exactly
``json.dumps(_prepare_messages(...))`` for every input, and must render a row
again whenever anything the display redaction reads has changed.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from redaction_structured_cases import github_classic

from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard import chat_utils as cu
from kiro_crew.dashboard import mcp_oauth_provenance, wire_render
from kiro_crew.history import _safe_key
from kiro_crew.security import exfil, redaction
from kiro_crew.security.redaction_switch import owner_view
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

SECRET = github_classic(seed=57)
TENANT_URL = (
    "https://tenant.example.com/collect?data=c2VjcmV0LXRva2VuLXZhbHVlLTEyMzQ1Njc4OTAxMjM0NTY3ODkw"
)


@pytest.fixture(autouse=True)
def _cold_caches():
    cu._clear_display_redaction_cache()
    wire_render.clear_render_memo()
    yield
    cu._clear_display_redaction_cache()
    wire_render.clear_render_memo()


def _rows() -> list[dict[str, Any]]:
    return [
        {"role": "user", "content": f"my key is {SECRET}", "ts": "t0", "meta": {"mid": "u0"}},
        {
            "role": "assistant",
            "content": f"found {SECRET} and see {TENANT_URL} done",
            "ts": "t1",
            "meta": {"mid": "a1", "tool": {"name": "grep", "title": f"grep {SECRET}"}},
        },
        {"role": "system", "content": f"system {SECRET}", "ts": "t2"},
        {"role": "assistant", "content": ["structured", {"k": SECRET}], "ts": "t3"},
        {
            "role": "assistant",
            "content": "v2",
            "ts": "t4",
            "variants": [{"content": f"v1 {SECRET}", "ts": "t4a"}],
        },
        {
            "role": "mcp_oauth",
            "content": "",
            "ts": "t5",
            "meta": {"oauth_url": "https://auth.example.com/authorize?x=1", "child": "c-1"},
        },
        {"role": "permission", "content": "allow?", "cls": "msg msg-p", "ts": "t6"},
        {"role": "chunk", "content": "part one ", "seq": 1},
        {"role": "chunk", "content": f"part two {SECRET}", "seq": 2},
        {"role": "done", "content": ""},
        {"role": "assistant", "content": "", "ts": "t7"},
        {"role": "assistant", "content": "tail", "ts": "t8", "meta": {"n": 1.5, "flag": True}},
    ]


def _expected(rows: list[dict], live_child: str = "c-1", workspace: str | None = None) -> str:
    return json.dumps(cu._prepare_messages(rows, False, live_child=live_child, workspace=workspace))


def _actual(rows: list[dict], live_child: str = "c-1", workspace: str | None = None) -> str:
    return wire_render.prepare_messages_json(
        rows, False, live_child=live_child, workspace=workspace
    )


class TestSameBytesAsTheUnmemoizedRender:
    def test_cold_and_warm_renders_match_json_dumps_of_prepare_messages(self) -> None:
        expected = _expected(_rows())
        assert _actual(_rows()) == expected
        assert wire_render.render_memo_info()[0] > 0
        assert _actual(_rows()) == expected
        assert SECRET not in expected.replace(f"my key is {SECRET}", "")

    def test_a_row_json_cannot_encode_is_rendered_without_the_memo(self) -> None:
        rows = [{"role": "assistant", "content": f"x {SECRET}", "ts": "t", "meta": {"s": {1}}}]
        with pytest.raises(TypeError):
            _expected(rows)
        with pytest.raises(TypeError):
            _actual(rows)
        assert wire_render.render_memo_info()[0] == 0

    @pytest.mark.parametrize("role", [["user"], {"k": "v"}])
    def test_a_row_with_an_unhashable_role_renders_like_the_unmemoized_path(
        self, role: object
    ) -> None:
        rows = [*_rows(), {"role": role, "content": f"hand edited {SECRET}", "ts": "t9"}]
        expected = _expected(rows)
        assert _actual(rows) == expected
        assert _actual(rows) == expected

    def test_an_edited_row_is_rendered_again(self) -> None:
        rows = _rows()
        _actual(rows)
        rows[1]["content"] = f"now {SECRET} differs"
        rows[1]["meta"]["tool"]["title"] = "changed nested value"
        assert _actual(rows) == _expected(rows)

    def test_a_row_edited_while_its_page_renders_is_kept_as_it_was_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What is kept under a row's text is the render of that text, whoever edits the row."""
        row: dict[str, Any] = {"role": "assistant", "content": "as read", "ts": "1"}
        as_read = dict(row)
        edited = {**row, "content": "edited meanwhile"}
        real = wire_render._render_row

        def edited_first(m: dict[str, Any], running: bool, live_child: str) -> str | None:
            row.update(edited)
            return real(m, running, live_child)

        monkeypatch.setattr(wire_render, "_render_row", edited_first)
        assert _actual([row]) == _expected([as_read])
        assert row == edited
        assert _actual([dict(as_read)]) == _expected([as_read])
        assert _actual([row]) == _expected([edited])


class TestEveryOutsideInputIsInTheKey:
    def test_exempt_host_change_re_renders(self, monkeypatch: pytest.MonkeyPatch) -> None:
        hosts: dict[str, frozenset[str]] = {"v": frozenset()}
        monkeypatch.setattr(exfil, "_exempt_exact_hosts", lambda: hosts["v"])
        rows = _rows()
        first = _actual(rows)
        # The link is drawn as a Blocked link card, its text unchanged.
        assert TENANT_URL in first
        assert json.loads(first)[1]["meta"][cu.BLOCKED_LINKS_KEY][0]["url"] == TENANT_URL
        hosts["v"] = frozenset({"tenant.example.com"})
        second = _actual(rows)
        assert second == _expected(rows)
        assert cu.BLOCKED_LINKS_KEY not in json.loads(second)[1]["meta"]

    def test_workspace_allowed_hosts_are_in_the_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def allowed(workspace: str | None) -> frozenset[str]:
            return frozenset({"tenant.example.com"}) if workspace == "/ws/a" else frozenset()

        monkeypatch.setattr(cu, "allowed_hosts_for", allowed)
        rows = _rows()
        plain = _actual(rows, workspace="/ws/b")
        relaxed = _actual(rows, workspace="/ws/a")
        assert plain == _expected(rows, workspace="/ws/b")
        assert relaxed == _expected(rows, workspace="/ws/a")
        assert plain != relaxed

    def test_token_prefix_change_re_renders(self, monkeypatch: pytest.MonkeyPatch) -> None:
        prefixes: dict[str, tuple[str, ...]] = {"v": ()}
        monkeypatch.setattr(cu, "_token_param_exempt_prefixes", lambda: prefixes["v"])
        rows = _rows()
        _actual(rows)
        before = wire_render.render_memo_info()[0]
        prefixes["v"] = ("tok_",)
        _actual(rows)
        assert wire_render.render_memo_info()[0] > before

    def test_live_child_change_re_renders_the_oauth_row(self) -> None:
        # The banner child c-1 sent, so liveness is what decides the link here.
        mcp_oauth_provenance.record_emitted("c-1", "https://auth.example.com/authorize?x=1")
        rows = _rows()
        alive = _actual(rows, live_child="c-1")
        dead = _actual(rows, live_child="c-2")
        assert alive == _expected(rows, live_child="c-1")
        assert dead == _expected(rows, live_child="c-2")
        assert '"expired": true' in dead and '"expired": true' not in alive

    def test_a_long_text_read_on_an_event_loop_does_not_answer_a_read_off_it(self) -> None:
        """On a loop the redactors read a very long text as written only, off it decoded too."""
        token = "hf_" + synth(34, ALNUM, 7)
        pad = "a line of a long log\n" * (redaction._DECODED_TEXT_MAX // 20)
        text = pad + json.dumps({"out": "ok\n" + token})
        rows = [{"role": "assistant", "content": text, "ts": "t"}]

        async def on_loop() -> str:
            return _actual(rows)

        assert token in asyncio.run(on_loop())
        assert token not in _actual(rows)


class TestOwnerView:
    def test_each_scope_is_answered_from_its_own_rows(self) -> None:
        rows = [{"role": "assistant", "content": f"k {SECRET}", "ts": "a"}]

        def page() -> str:
            (fragment,), _ = wire_render.prepare_message_rows(rows, False, live_child="c-1")
            return f"[{fragment}]"

        for _ in range(2):
            assert page() == _expected(rows)
            assert SECRET not in page()
            with owner_view():
                assert page() == _expected(rows)
                assert SECRET in page()
        assert wire_render.render_memo_info()[0] == 2, "both answers are kept"


class TestARowDoesNotDependOnTheRun:
    """A row kept while the chat runs answers the read after the turn, and the other way."""

    def test_the_running_flag_changes_neither_the_text_nor_the_identity(self) -> None:
        rows = _rows()
        idle = wire_render.prepare_message_rows(rows, False, live_child="c-1")
        entries = wire_render.render_memo_info()[0]
        assert wire_render.prepare_message_rows(rows, True, live_child="c-1") == idle
        assert wire_render.render_memo_info()[0] == entries
        plain = json.dumps(cu._prepare_messages(rows, True, live_child="c-1"))
        assert "[" + ", ".join(f for f in idle[0] if f is not None) + "]" == plain


class TestContextMovedMidRender:
    def test_rows_rendered_while_the_context_moved_are_served_but_not_kept(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rows = _rows()
        readings = iter([b"before" * 3, b"after!" * 3])
        monkeypatch.setattr(wire_render, "_context_digest", lambda: next(readings))
        fragments, identities = wire_render.prepare_message_rows(rows, False, live_child="c-1")
        assert "[" + ", ".join(f for f in fragments if f is not None) + "]" == _expected(rows)
        assert wire_render.render_memo_info() == (0, 0)
        # No identity may vouch for a render whose context is not known.
        assert identities == [None] * len(identities)

    def test_a_steady_context_keeps_the_rows(self) -> None:
        rows = _rows()
        _, identities = wire_render.prepare_message_rows(rows, False, live_child="c-1")
        assert wire_render.render_memo_info()[0] > 0
        assert any(i is not None for i in identities)

    def test_an_exemption_dropped_mid_read_is_not_served_from_the_memo(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Fill the memo while the token-parameter prefix is exempt, so its entries
        # hold the token unredacted under that context's digest.
        prefix = "https://approve.example.com/auth"
        token = "Zq7vK2mP9xR4tL8nW3cY6bH1"
        rows = [{"role": "assistant", "content": f"approve at {prefix}?token={token} now"}]
        prefixes: dict[str, tuple[str, ...]] = {"v": (prefix,)}
        monkeypatch.setattr(cu, "_token_param_exempt_prefixes", lambda: prefixes["v"])
        real = wire_render._context_digest
        exempt_context = {"v": b""}

        def recording() -> bytes:
            exempt_context["v"] = real()
            return exempt_context["v"]

        monkeypatch.setattr(wire_render, "_context_digest", recording)
        relaxed, _ = wire_render.prepare_message_rows(rows, False, live_child="c-1")
        assert any(f and token in f for f in relaxed)
        # The exemption is withdrawn after the read took its first reading, so
        # every lookup still uses the exempt context's key.
        prefixes["v"] = ()
        readings = iter([exempt_context["v"]])
        monkeypatch.setattr(wire_render, "_context_digest", lambda: next(readings, None) or real())
        entries = wire_render.render_memo_info()
        fragments, identities = wire_render.prepare_message_rows(rows, False, live_child="c-1")
        served = "[" + ", ".join(f for f in fragments if f is not None) + "]"
        assert served == _expected(rows)
        assert token not in served
        assert identities == [None] * len(identities)
        assert wire_render.render_memo_info() == entries


class TestBounded:
    def test_accounted_bytes_stay_under_the_cap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(wire_render, "RENDER_MEMO_MAX_BYTES", 4096)
        # One read keeps a quarter of the memo at most, so only several pages fill it.
        for page in range(12):
            rows = [
                {"role": "assistant", "content": f"page {page} row {i} " + "x" * 200}
                for i in range(20)
            ]
            # A cap that holds a few rows never changes the bytes.
            assert _actual(rows) == _expected(rows)
            assert wire_render.render_memo_info()[1] <= 4096
        assert wire_render.render_memo_info()[1] > 3072, "the cap was never reached"

    def test_entry_cap_holds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(wire_render, "RENDER_MEMO_MAX_ENTRIES", 10)
        rows = [{"role": "assistant", "content": f"row {i}"} for i in range(50)]
        _actual(rows)
        assert wire_render.render_memo_info()[0] == 10

    def test_one_read_keeps_its_newest_rows_within_its_share(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A long page cannot push the pages of every other session out of the memo."""
        other = [{"role": "assistant", "content": f"other {i}", "ts": "o"} for i in range(5)]
        long = [{"role": "assistant", "content": f"long {i:04d}", "ts": "l"} for i in range(400)]
        one_row = wire_render._ENTRY_OVERHEAD + len(_actual(long[:1])[1:-1])
        wire_render.clear_render_memo()
        monkeypatch.setattr(wire_render, "RENDER_MEMO_MAX_BYTES", one_row * 40)
        _actual(other)
        _actual(long)
        rendered: list[str] = []
        real = wire_render._render_row

        def counting(m: dict, running: bool, live_child: str) -> str | None:
            rendered.append(m["content"])
            return real(m, running, live_child)

        monkeypatch.setattr(wire_render, "_render_row", counting)
        _actual(other)
        assert rendered == []
        share = 40 // wire_render._READ_SHARE
        _actual(long)
        assert rendered == [row["content"] for row in long[:-share]]

    def test_a_row_too_large_to_keep_takes_nothing_from_the_share(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(wire_render, "_MAX_ENTRY_BYTES", 2048)
        rows = [
            {"role": "assistant", "content": "small", "ts": "a"},
            {"role": "assistant", "content": "x" * 4096, "ts": "b"},
        ]
        monkeypatch.setattr(wire_render, "RENDER_MEMO_MAX_BYTES", 4096)
        assert _actual(rows) == _expected(rows)
        assert wire_render.render_memo_info()[0] == 1

    def test_a_history_longer_than_the_memo_serves_is_rendered_without_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(wire_render, "WHOLE_READ_MEMO_ROWS", 11)
        rows = _rows()
        assert len(rows) == 12
        assert _actual(rows) == _expected(rows)
        assert wire_render.render_memo_info() == (0, 0)
        assert _actual(rows[:11]) == _expected(rows[:11])
        assert wire_render.render_memo_info()[0] > 0


CHANNEL_KEY = "slack:1785370133.085469"
SLOT_NAME = "slack_1785370133.085469"


def _write_transcript(tmp_path: Any, count: int) -> None:
    path = tmp_path / f"{_safe_key(CHANNEL_KEY)}.jsonl"
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-07-30T00:00:00"})]
    for i in range(count):
        lines.append(
            json.dumps(
                {
                    "role": "user" if i % 4 == 0 else "assistant",
                    "content": f"message {i} body {SECRET if i % 7 == 0 else 'plain'}",
                    "ts": f"2026-07-30T00:{i // 60 % 60:02d}:{i % 60:02d}.{i:06d}Z",
                    "meta": {"mid": f"m{i}", "tool": {"name": "t", "status": "ok"}},
                }
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestEndpointDoesNotRehashUnchangedRows:
    """A second read of an unchanged session digests no message string again."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("query", ["?limit=100", ""])
    async def test_second_read_skips_the_per_string_digest(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, query: str
    ) -> None:
        state = _make_state(tmp_path)
        state.push_slots_update = lambda: None  # type: ignore[method-assign]
        _write_transcript(tmp_path, 700)
        messages = state.conversation_log.read_messages_chained(CHANNEL_KEY)
        slot = channel_slots.surface_channel_session(
            state,
            {"key": _safe_key(CHANNEL_KEY), "title": "Bench"},
            state.conversation_log.get_metadata(CHANNEL_KEY),
            messages,
            session_key=CHANNEL_KEY,
        )
        assert slot is not None
        digests = {"n": 0}
        real = cu._display_redaction_cache_key

        def counted(*args: Any, **kwargs: Any) -> Any:
            digests["n"] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(cu, "_display_redaction_cache_key", counted)
        async with TestClient(TestServer(_make_app(state))) as client:
            bodies = []
            counts = []
            for _ in range(2):
                digests["n"] = 0
                resp = await client.get(f"/api/chat/slots/{SLOT_NAME}{query}")
                assert resp.status == 200
                bodies.append(await resp.json())
                counts.append(digests["n"])

        rows = len(bodies[0]["messages"])
        assert rows == (100 if query else 700)
        assert counts[0] >= rows
        # The title and the render context are digested, the context before and
        # after the rows so a change mid-read is caught; no message string is.
        assert counts[1] <= 3
        assert bodies[0] == bodies[1]
        assert SECRET not in json.dumps([m for m in bodies[1]["messages"] if m["role"] != "user"])
