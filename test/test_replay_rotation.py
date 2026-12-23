"""The one replay after a rotation, and every ordinary session replay.

A ``soft`` rotation restarts the session and records the context window its
projection charged. Its successor's first replay uses that window and clips an
oversized newest row to the charged budget. Delivering that history spends the
record. Every other replay carries its newest row whole. Rotation notices stay
out of every replay because they are status rows, not conversation.
"""

from __future__ import annotations

import pytest

from kiro_crew import context as ctx
from kiro_crew.context_assembly import markers as _markers
from kiro_crew.context_assembly.replay import replay_budget_chars
from kiro_crew.session_compaction_methods import ROTATION_NOTICE_META_KEY


class _Log:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def read_messages_chained(self, key: str) -> list[dict]:
        return list(self._rows)

    def read_newest_first(self, session_key, consume, *, chained=False):
        return consume(reversed(self._rows))


class _SessionSectionRaises:
    """A loaded config whose ``session`` section cannot be read, like a narrow test double."""

    def __init__(self, real: object) -> None:
        self._real = real

    def __getattr__(self, name: str) -> object:
        if name == "session":
            raise AttributeError(name)
        return getattr(self._real, name)


def _ts(second: int) -> str:
    return f"2026-09-15T12:00:{second:02d}+00:00"


def _row(role: str, content: str, second: int, **meta) -> dict:
    row = {"role": role, "content": content, "ts": _ts(second)}
    if meta:
        row["meta"] = meta
    return row


def _replay(rows: list[dict], **kw) -> str:
    out = ctx.build_session_replay(_Log(rows), "k", **kw)
    assert out is not None
    return out


def _path_render(replay: str, path: str) -> str:
    if path == "builder":
        return _markers._neutralize_context_payload(_markers.neutralize_replay_sender_tag(replay))
    return ctx._neutralize_structural_markers(replay)


class TestWithoutARotationNothingChanges:
    def test_conversation_and_inject_rows_render_as_before(self):
        rows = [
            _row("user", "hello", 1),
            _row("tool", "noise", 2),
            _row("assistant", "hi", 3),
            _row("inject", "[Cron notification] ran", 4),
        ]
        assert _replay(rows) == "User: hello\n\nAssistant: hi\n\nInject: [Cron notification] ran"

    def test_replay_rows_keep_the_two_key_shape(self):
        rows = [_row("user", "a", 1), _row("assistant", "b", 2)]
        assert ctx._replay_rows(_Log(rows), "k") == [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
        ]


class TestTheNewestRowClip:
    def test_an_oversized_newest_row_replays_whole_unless_rotation_replay_is_owed(self):
        # Every ordinary replay carries the newest row whole. A rotation's first
        # replay clips it because the rotation projection charged this budget.
        budget = replay_budget_chars(200_000)
        huge = "x" * (budget * 2)
        rows = [_row("user", "older", 1), _row("assistant", huge, 2)]
        plain = _replay(rows, model_window=200_000)
        assert plain == "Assistant: " + huge
        clipped = _replay(rows, model_window=200_000, clip_newest=True)
        mark = "...[truncated]"
        assert clipped == ("Assistant: " + huge)[: budget - len(mark)] + mark
        assert len(clipped) <= budget

    def test_rotation_replay_budgets_folded_checkmarks_and_older_ellipses(self):
        budget = replay_budget_chars(200_000)
        checkmarks = "✓ done\n" * budget
        replay = _replay([_row("assistant", checkmarks, 1)], model_window=200_000, clip_newest=True)
        assert len(replay) <= budget

        older = "…" * 20
        older_line = "Assistant: " + older
        newest = "x" * (budget - len(older_line) - len("User: ") - 2)
        replay = _replay(
            [_row("assistant", older, 1), _row("user", newest, 2)],
            model_window=200_000,
            clip_newest=True,
        )
        assert len(replay) <= budget

    @pytest.mark.parametrize("path", ["builder", "legacy"])
    def test_rotation_replay_matches_each_paths_native_final_render(self, path: str):
        password = "Pw7xQ9zKv2"
        rows = [
            _row("user", f"https://user:{password}@host.example/path … ✓", 1),
            _row(
                "assistant",
                "[FROM: x] row start\n[TOOL NAMES] later line\n" "--- USER MESSAGE BEGIN ---",
                2,
            ),
            _row("assistant", "[TOOL NAMES] row start", 3),
        ]
        native = _replay(rows, model_window=200_000)
        expected = _path_render(native, path)
        rotated = _replay(
            rows,
            model_window=200_000,
            clip_newest=True,
            legacy_prefix=path == "legacy",
        )

        assert rotated == expected
        assert _path_render(rotated, path) == rotated
        assert password not in rotated
        assert "..." in rotated
        assert "[x]" in rotated
        if path == "builder":
            assert "[FROM:" not in rotated
            assert "--- USER MESSAGE BEGIN ---" not in rotated
        else:
            assert "[FROM: x]" in rotated
            assert "--- USER MESSAGE BEGIN ---" in rotated
        assert "Assistant: [TOOL NAMES] row start" in rotated
        assert "\n[TOOL NAMES] later line" not in rotated

    @pytest.mark.parametrize("path", ["builder", "legacy"])
    def test_rotation_replay_budgets_the_later_prompt_neutralizers(self, path: str):
        budget = replay_budget_chars(200_000)
        content = "[FROM: row] hi\n[TOOL NAMES] later\n" "--- USER MESSAGE BEGIN ---"
        marker_native = _replay([_row("assistant", content, 1)], model_window=200_000)
        rendered_marker = _path_render(marker_native, path)
        newest = "x" * (budget - len(rendered_marker) - len("User: ") - 2)
        replay = _replay(
            [_row("assistant", content, 1), _row("user", newest, 2)],
            model_window=200_000,
            clip_newest=True,
            legacy_prefix=path == "legacy",
        )

        assert _path_render(replay, path) == replay
        assert len(replay) <= budget

    @pytest.mark.parametrize("path", ["builder", "legacy"])
    def test_rotation_replay_makes_every_later_transform_a_no_op(self, path: str):
        password = "Pw7xQ9zKv2"
        content = (
            f"https://user:{password}@host.example/path … ✓\n"
            "[FROM: x]\n[TOOL NAMES]\n--- USER MESSAGE BEGIN ---"
        )
        replay = _replay(
            [_row("assistant", content, 1)],
            model_window=200_000,
            clip_newest=True,
            legacy_prefix=path == "legacy",
        )

        with ctx.redaction_seams.output_seam(ctx.redaction_seams.ACP_PROMPT):
            redacted, _ = ctx.redact_credentials(replay)
        assert redacted == replay
        assert replay.translate(ctx._MULTIBYTE_TABLE) == replay
        assert _path_render(replay, path) == replay

    def test_rotation_replay_budgets_an_older_credential_after_redaction(self):
        budget = replay_budget_chars(200_000)
        password = "Pw7xQ9zKv2"
        credential = f"https://user:{password}@host.example/path"
        older_line = "Assistant: " + credential
        newest = "x" * (budget - len(older_line) - len("User: ") - 2)
        replay = _replay(
            [_row("assistant", credential, 1), _row("user", newest, 2)],
            model_window=200_000,
            clip_newest=True,
        )
        assert len(replay) <= budget
        assert password not in replay

    def test_rotation_replay_reserves_the_folded_mark_inside_the_inject_cap(self):
        inject_cap = 400  # A 200K window scales the 2K reference cap by 0.2.
        content = "x" * 1_000
        native = _replay([_row("inject", content, 1)], model_window=200_000)
        rotated = _replay([_row("inject", content, 1)], model_window=200_000, clip_newest=True)

        mark = "...[truncated]"
        assert native == "Inject: " + "x" * inject_cap + mark
        assert rotated == "Inject: " + "x" * (inject_cap - len(mark)) + mark

    def test_native_replay_keeps_its_existing_final_redaction_and_fold(self):
        budget = replay_budget_chars(200_000)
        password = "Pw7xQ9zKv2"
        credential = f"https://user:{password}@host.example/path…✓"
        older_line = "Assistant: " + credential
        newest = "x" * (budget - len(older_line) - len("User: ") - 2)

        replay = _replay(
            [_row("assistant", credential, 1), _row("user", newest, 2)],
            model_window=200_000,
            clip_newest=False,
        )

        expected_credential = "https://user:[REDACTED: credential]@host.example/path...[x]"
        assert replay == f"Assistant: {expected_credential}\n\nUser: {newest}"

    def test_a_credential_is_redacted_before_the_newest_row_is_clipped(self):
        budget = replay_budget_chars(200_000)
        password = "Pw7xQ9zKv2"
        mark = "...[truncated]"
        room = budget - len(mark)
        url_prefix = "https://user:"
        filler = "x" * (room - len("Assistant: ") - len(url_prefix) - 3)
        content = filler + url_prefix + password + "@host.example/path" + "x" * budget

        replay = _replay([_row("assistant", content, 1)], model_window=200_000, clip_newest=True)

        assert password not in replay
        assert password[:3] not in replay
        assert replay.endswith(mark)
        assert len(replay) <= budget

    def test_a_clipped_credential_stays_raw_when_prompt_redaction_is_off(self, monkeypatch):
        monkeypatch.setattr(ctx.redaction_seams, "_redaction_off", True)
        budget = replay_budget_chars(200_000)
        password = "Pw7xQ9zKv2"
        mark = "...[truncated]"
        room = budget - len(mark)
        url_prefix = "https://user:"
        filler = "x" * (room - len("Assistant: ") - len(url_prefix) - 3)
        content = filler + url_prefix + password + "@host.example/path" + "x" * budget

        replay = _replay([_row("assistant", content, 1)], model_window=200_000, clip_newest=True)

        assert replay == ("Assistant: " + content)[:room] + mark
        assert len(replay) <= budget

    def test_a_newest_row_that_fits_is_never_clipped(self):
        line = "Assistant: fits"
        rows = [_row("assistant", "fits", 1)]
        assert _replay(rows, clip_newest=True) == line


@pytest.mark.parametrize("role", ["tool", "system", "compacting", "done"])
def test_other_non_conversation_roles_stay_out_of_the_replay(role):
    rows = [_row("user", "a", 1), _row(role, "noise", 2), _row("assistant", "b", 3)]
    assert _replay(rows) == "User: a\n\nAssistant: b"


def _notice(second: int, *, method: str | None) -> dict:
    """A dashboard compaction notice; *method* set is how the dashboard marks a rotation's."""
    meta: dict = {"kind": "compaction"}
    if method is not None:
        meta[ROTATION_NOTICE_META_KEY] = method
    return {
        "role": "assistant",
        "content": "Auto-compacted at 72%. Session rotated (soft). The conversation "
        "above is still here; the agent remembers only the recent turns, earlier ones are "
        "gone from its memory.",
        "ts": _ts(second),
        "meta": meta,
    }


class TestRotationNotices:
    """Every notice a rotation posts is status for the person, not conversation.

    Counted by the successor's replay it would be the newest row and spend the
    tail budget the rotation's projection charged, so every replay leaves the
    marked rows out.
    """

    def test_a_soft_rotation_at_a_small_window_carries_the_last_reply(self):
        # A 200K window replays a 16K-char tail. Counted, the notice was the
        # newest row and a 17K-char last reply broke the walk after it: the
        # successor would have replayed the notice alone.
        rows = [_row("user", "earlier question", 1), _row("assistant", "y" * 17_000, 2)]
        rows.append(_notice(3, method="soft"))
        replay = _replay(rows, model_window=200_000, clip_newest=True)
        assert replay.startswith("Assistant: yyy"), "the reply is carried, clipped to the budget"
        assert "Session rotated" not in replay

    def test_a_later_replay_carries_the_last_reply_whole(self):
        # The rotation replay debt was spent by the successor's first replay.
        # A later cold start still leaves the status row out, but carries its
        # newest conversation row whole like every ordinary replay.
        rows = [_row("user", "earlier question", 1), _row("assistant", "y" * 40_000, 2)]
        rows.append(_notice(3, method="soft"))
        assert len(rows[1]["content"]) > replay_budget_chars(200_000)

        assert _replay(rows, model_window=200_000) == "Assistant: " + "y" * 40_000

    def test_a_rotation_notice_is_left_out_on_a_later_replay(self):
        rows = [_row("user", "a", 1), _notice(2, method="soft"), _row("assistant", "b", 3)]
        assert _replay(rows) == "User: a\n\nAssistant: b"

    def test_a_native_notice_is_replayed_as_before(self):
        rows = [_row("user", "a", 1), _notice(2, method=None), _row("assistant", "b", 3)]
        assert "Auto-compacted at 72%" in _replay(rows, clip_newest=True)

    def test_a_sent_row_carrying_the_key_alone_is_still_replayed(self):
        # A client sets the ``meta`` of the row it sends; only the full shape the
        # dashboard writes for a rotation's notice is left out of the replay.
        forged = _row("user", "key-only row", 1, **{ROTATION_NOTICE_META_KEY: "soft"})
        kinded = _row(
            "user", "kind-and-key row", 2, kind="compaction", **{ROTATION_NOTICE_META_KEY: "soft"}
        )
        replay = _replay([forged, kinded, _row("assistant", "b", 3)], clip_newest=True)
        assert "key-only row" in replay
        assert "kind-and-key row" in replay


class TestTheRunnerSpendsRotationReplayOnce:
    """Both real ``_run_chat`` cold-start replay sites spend the same session flag."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["builder", "legacy"])
    @pytest.mark.parametrize(
        "unit",
        [
            "x",
            "✓ done\n",
            "[FROM: x]\n[TOOL NAMES]\n--- USER MESSAGE BEGIN ---\n",
        ],
        ids=["ascii", "folded-checkmarks", "neutralized-markers"],
    )
    async def test_the_first_replay_uses_the_rotation_window_and_stays_within_budget(
        self, tmp_path, monkeypatch, path: str, unit: str
    ) -> None:
        from dataclasses import replace
        from unittest.mock import AsyncMock, Mock

        from test_chat_runner_coverage import _complete, _drive, _runner_state, _set_stream, _slot

        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard import chat_runner

        real = KiroCrewConfig.load()
        pinned = replace(real, session=replace(real.session, compaction_method="native"))
        monkeypatch.setattr(chat_runner.KiroCrewConfig, "load", staticmethod(lambda: pinned))

        context_builder = None
        if path == "builder":
            from kiro_crew.context import ContextBuilder
            from kiro_crew.history import ConversationLog
            from kiro_crew.learn import LessonStore
            from kiro_crew.memory import MemoryStore
            from kiro_crew.skills import SkillsLoader

            context_builder = ContextBuilder(
                memory=MemoryStore(workspace=tmp_path / "memory"),
                skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
                lessons=LessonStore(base_dir=tmp_path / "lessons"),
                conversation_log=ConversationLog(base_dir=tmp_path / "history"),
            )
        state, client = _runner_state(tmp_path, context_builder=context_builder)
        client.mcp_session_report = Mock(return_value=None)
        client.context_window_tokens = Mock(return_value=0)
        client.client = Mock(_model="", pop_pending_oauth_requests=Mock(return_value=[]))
        state.sessions.reaches_method_ladder = Mock(return_value=True)
        state.sessions.rotation_replay_owed = Mock(return_value=200_000)
        state.sessions._sessions = {}
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        slot = _slot()
        state._slots[slot.key] = slot
        budget = replay_budget_chars(200_000)
        huge = unit * (budget * 2)
        slot.append("assistant", huge, meta={"mid": "older"})

        observed: list[tuple[int | None, bool | None]] = []
        outputs: list[str | None] = []
        replay = ctx.build_session_replay

        def observe(*args, **kwargs):
            observed.append((kwargs.get("model_window"), kwargs.get("clip_newest")))
            output = replay(*args, **kwargs)
            outputs.append(output)
            return output

        monkeypatch.setattr(ctx, "build_session_replay", observe)
        _set_stream(client, [_complete()])
        await _drive(state, slot, "now")

        assert observed == [(200_000, True)]
        assert len(outputs) == 1
        output = outputs[0]
        assert output is not None
        assert output.endswith("...[truncated]")
        assert len(output) <= budget
        prompt = client.stream.call_args_list[0].args[0]
        assert output in prompt
        if unit.startswith("[FROM:"):
            assert "[TOOL NAMES]" not in output
            assert "[marker-removed]" in output
            assert unit not in prompt
            assert "[marker-removed]" in prompt
            if path == "builder":
                assert "[FROM:" not in output
                assert "--- USER MESSAGE BEGIN ---" not in output
            else:
                assert "[FROM: x]" in output
                assert "--- USER MESSAGE BEGIN ---" in output
        if unit == "x":
            mark = "...[truncated]"
            assert output == ("Assistant: " + huge)[: budget - len(mark)] + mark

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["builder", "legacy"])
    async def test_the_first_replay_redacts_a_credential_before_clipping(
        self, tmp_path, monkeypatch, path: str
    ) -> None:
        from dataclasses import replace
        from unittest.mock import AsyncMock, Mock

        from test_chat_runner_coverage import _complete, _drive, _runner_state, _set_stream, _slot

        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard import chat_runner

        real = KiroCrewConfig.load()
        pinned = replace(real, session=replace(real.session, compaction_method="native"))
        monkeypatch.setattr(chat_runner.KiroCrewConfig, "load", staticmethod(lambda: pinned))

        context_builder = None
        if path == "builder":
            from kiro_crew.context import ContextBuilder
            from kiro_crew.history import ConversationLog
            from kiro_crew.learn import LessonStore
            from kiro_crew.memory import MemoryStore
            from kiro_crew.skills import SkillsLoader

            context_builder = ContextBuilder(
                memory=MemoryStore(workspace=tmp_path / "memory"),
                skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
                lessons=LessonStore(base_dir=tmp_path / "lessons"),
                conversation_log=ConversationLog(base_dir=tmp_path / "history"),
            )
        state, client = _runner_state(tmp_path, context_builder=context_builder)
        client.mcp_session_report = Mock(return_value=None)
        client.context_window_tokens = Mock(return_value=0)
        client.client = Mock(_model="", pop_pending_oauth_requests=Mock(return_value=[]))
        state.sessions.reaches_method_ladder = Mock(return_value=True)
        state.sessions.rotation_replay_owed = Mock(return_value=200_000)
        state.sessions._sessions = {}
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        slot = _slot()
        state._slots[slot.key] = slot
        budget = replay_budget_chars(200_000)
        password = "Pw7xQ9zKv2"
        room = budget - len("...[truncated]")
        url_prefix = "https://user:"
        filler = "x" * (room - len("Assistant: ") - len(url_prefix) - 3)
        content = filler + url_prefix + password + "@host.example/path" + "x" * budget
        slot.append("assistant", content, meta={"mid": "older"})

        outputs: list[str | None] = []
        replay = ctx.build_session_replay

        def observe(*args, **kwargs):
            output = replay(*args, **kwargs)
            outputs.append(output)
            return output

        monkeypatch.setattr(ctx, "build_session_replay", observe)
        _set_stream(client, [_complete()])
        await _drive(state, slot, "now")

        assert len(outputs) == 1
        output = outputs[0]
        assert output is not None
        assert password not in output
        assert password[:3] not in output
        assert output.endswith("...[truncated]")
        assert len(output) <= budget

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["builder", "legacy"])
    @pytest.mark.parametrize(
        ("method", "expected_turn_method"),
        [("native", ""), ("soft", "soft"), ("unreadable", "")],
    )
    async def test_an_ordinary_cold_start_does_not_clip(
        self, tmp_path, monkeypatch, path: str, method: str, expected_turn_method: str
    ) -> None:
        from dataclasses import replace
        from unittest.mock import AsyncMock, Mock

        from test_chat_runner_coverage import _complete, _drive, _runner_state, _set_stream, _slot

        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard import chat_runner

        real = KiroCrewConfig.load()
        pinned: object
        if method == "unreadable":
            pinned = _SessionSectionRaises(real)
        else:
            pinned = replace(real, session=replace(real.session, compaction_method=method))
        monkeypatch.setattr(chat_runner.KiroCrewConfig, "load", staticmethod(lambda: pinned))

        context_builder = None
        if path == "builder":
            from kiro_crew.context import ContextBuilder
            from kiro_crew.history import ConversationLog
            from kiro_crew.learn import LessonStore
            from kiro_crew.memory import MemoryStore
            from kiro_crew.skills import SkillsLoader

            context_builder = ContextBuilder(
                memory=MemoryStore(workspace=tmp_path / "memory"),
                skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
                lessons=LessonStore(base_dir=tmp_path / "lessons"),
                conversation_log=ConversationLog(base_dir=tmp_path / "history"),
            )
        state, client = _runner_state(tmp_path, context_builder=context_builder)
        client.mcp_session_report = Mock(return_value=None)
        client.context_window_tokens = Mock(return_value=320_000)
        client.client = Mock(_model="", pop_pending_oauth_requests=Mock(return_value=[]))
        state.sessions.reaches_method_ladder = Mock(return_value=True)
        state.sessions.rotation_replay_owed = Mock(return_value=0)
        state.sessions._sessions = {}
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        slot = _slot()
        state._slots[slot.key] = slot
        huge = "x" * (replay_budget_chars(320_000) * 2)
        slot.append("assistant", huge, meta={"mid": "older"})

        observed: list[tuple[int | None, bool | None]] = []
        outputs: list[str | None] = []
        observed_methods: list[str] = []
        replay = ctx.build_session_replay
        rotation_method_for_session = chat_runner._rotation_method_for_session

        def observe(*args, **kwargs):
            observed.append((kwargs.get("model_window"), kwargs.get("clip_newest")))
            output = replay(*args, **kwargs)
            outputs.append(output)
            return output

        def observe_method(turn, configured):
            method_for_turn = rotation_method_for_session(turn, configured)
            observed_methods.append(method_for_turn)
            return method_for_turn

        monkeypatch.setattr(ctx, "build_session_replay", observe)
        monkeypatch.setattr(chat_runner, "_rotation_method_for_session", observe_method)
        _set_stream(client, [_complete()])
        await _drive(state, slot, "now")

        expected_window = 320_000 if path == "builder" else None
        assert observed == [(expected_window, False)]
        assert outputs == ["Assistant: " + huge]
        assert observed_methods == [expected_turn_method]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["builder", "legacy"])
    async def test_a_second_replay_uses_no_rotation_flag(
        self, tmp_path, monkeypatch, path: str
    ) -> None:
        from dataclasses import replace
        from unittest.mock import AsyncMock, Mock

        from test_chat_runner_coverage import _complete, _drive, _runner_state, _set_stream, _slot

        from kiro_crew.acp.types import EVENT_TEXT_CHUNK
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.providers.base import LLMEvent

        real = KiroCrewConfig.load()
        pinned = replace(real, session=replace(real.session, compaction_method="native"))
        monkeypatch.setattr(chat_runner.KiroCrewConfig, "load", staticmethod(lambda: pinned))

        context_builder = None
        if path == "builder":
            from kiro_crew.context import ContextBuilder
            from kiro_crew.history import ConversationLog
            from kiro_crew.learn import LessonStore
            from kiro_crew.memory import MemoryStore
            from kiro_crew.skills import SkillsLoader

            context_builder = ContextBuilder(
                memory=MemoryStore(workspace=tmp_path / "memory"),
                skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
                lessons=LessonStore(base_dir=tmp_path / "lessons"),
                conversation_log=ConversationLog(base_dir=tmp_path / "history"),
            )
        state, client = _runner_state(tmp_path, context_builder=context_builder)
        client.mcp_session_report = Mock(return_value=None)
        client.context_window_tokens = Mock(return_value=300_000)
        client.client = Mock(_model="", pop_pending_oauth_requests=Mock(return_value=[]))
        state.sessions.reaches_method_ladder = Mock(return_value=True)
        state.sessions._sessions = {}
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        replay_window = {"value": 200_000}
        state.sessions.rotation_replay_owed = Mock(side_effect=lambda _key: replay_window["value"])

        def consume(_key):
            replay_window["value"] = 0
            return True

        state.sessions.consume_first_turn_history_owed = Mock(side_effect=consume)
        slot = _slot()
        state._slots[slot.key] = slot
        budget = replay_budget_chars(200_000)
        huge = "x" * (budget * 2)
        slot.append("assistant", huge, meta={"mid": "older"})

        observed: list[tuple[int | None, bool | None]] = []
        outputs: list[str | None] = []
        replay = ctx.build_session_replay

        def observe(*args, **kwargs):
            observed.append((kwargs.get("model_window"), kwargs.get("clip_newest")))
            output = replay(*args, **kwargs)
            outputs.append(output)
            return output

        monkeypatch.setattr(ctx, "build_session_replay", observe)
        _set_stream(
            client,
            [LLMEvent(kind=EVENT_TEXT_CHUNK, text="delivered"), _complete()],
        )
        await _drive(state, slot, "first")
        assert replay_window["value"] == 0
        assert state.sessions.consume_first_turn_history_owed.call_count == 1

        slot.append("assistant", "y" * len(huge), meta={"mid": "later"})
        await _drive(state, slot, "second")

        live_window = 300_000 if path == "builder" else None
        assert observed == [(200_000, True), (live_window, False)]
        assert outputs[1] is not None
        assert outputs[1].endswith("Assistant: " + "y" * len(huge))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("session", "expected_turn_method"),
        [
            ("tab", "soft"),
            ("off_the_ladder", ""),
            ("cron_linked", ""),
            ("verdict_raises", ""),
        ],
    )
    async def test_a_session_that_never_rotates_replays_as_native(
        self, tmp_path, monkeypatch, session: str, expected_turn_method: str
    ) -> None:
        """Every cold start is native replay; admission narrows only the notice method.

        The coordinator declines a backend off its method ladder, a key the seed
        writer refuses, and a verdict that raises. An ordinary tab keeps ``soft``
        for the mid-turn notice. ``TestReachesTheMethodLadder`` pins each backend.
        """
        from dataclasses import replace
        from unittest.mock import AsyncMock, Mock

        from test_chat_runner_coverage import _complete, _drive, _runner_state, _set_stream, _slot

        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard import chat_runner

        real = KiroCrewConfig.load()
        pinned = replace(real, session=replace(real.session, compaction_method="soft"))
        monkeypatch.setattr(chat_runner.KiroCrewConfig, "load", staticmethod(lambda: pinned))
        state, client = _runner_state(tmp_path)
        client.mcp_session_report = Mock(return_value=None)
        client.client = Mock(pop_pending_oauth_requests=Mock(return_value=[]))
        state.sessions._sessions = {}
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        state.sessions.rotation_replay_owed = Mock(return_value=0)
        state.sessions.reaches_method_ladder = Mock(return_value=session != "off_the_ladder")
        if session == "verdict_raises":
            state.sessions.reaches_method_ladder = Mock(side_effect=RuntimeError("no verdict"))
        slot = _slot()
        if session == "cron_linked":
            slot.linked_session_key = "cron:job-7"
        state._slots[slot.key] = slot
        slot.append("user", "earlier", meta={"mid": "older"})

        observed: list[bool | None] = []
        observed_methods: list[str] = []
        replay = ctx.build_session_replay
        rotation_method_for_session = chat_runner._rotation_method_for_session

        def observe(*args, **kwargs):
            observed.append(kwargs.get("clip_newest"))
            return replay(*args, **kwargs)

        def observe_method(turn, configured):
            method_for_turn = rotation_method_for_session(turn, configured)
            observed_methods.append(method_for_turn)
            return method_for_turn

        monkeypatch.setattr(ctx, "build_session_replay", observe)
        monkeypatch.setattr(chat_runner, "_rotation_method_for_session", observe_method)
        _set_stream(client, [_complete()])
        await _drive(state, slot, "now")
        assert observed == [False]
        assert observed_methods == [expected_turn_method]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("threshold", "expected_turn_method"), [(None, ""), (50.0, "soft")])
    async def test_kas_with_soft_and_no_session_threshold_replays_as_native(
        self, tmp_path, monkeypatch, threshold: float | None, expected_turn_method: str
    ) -> None:
        """KAS at the global threshold keeps its native compaction path.

        A per-session threshold reaches the method ladder and keeps ``soft`` for
        the mid-turn notice. Neither cold start clips without a rotation replay.
        """
        from dataclasses import replace
        from unittest.mock import AsyncMock, Mock

        from test_chat_runner_coverage import _complete, _drive, _runner_state, _set_stream, _slot

        from kiro_crew.acp_backends import ACP_BACKEND_KAS
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.session import SessionManager

        real = KiroCrewConfig.load()
        pinned = replace(real, session=replace(real.session, compaction_method="soft"))
        monkeypatch.setattr(chat_runner.KiroCrewConfig, "load", staticmethod(lambda: pinned))
        state, client = _runner_state(tmp_path)
        client.mcp_session_report = Mock(return_value=None)
        client.client = Mock(pop_pending_oauth_requests=Mock(return_value=[]))
        # KAS's capability answers, set explicitly: a bare mock attribute reads
        # as no answer at all.
        client.manual_compact_unsupported_backend = None
        client.harness_managed_compaction_backend = ACP_BACKEND_KAS
        client.compaction_unmanaged_backend = None
        client.harness_compact_verb_advertised = True
        state.sessions._sessions = {}
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        state.sessions.rotation_replay_owed = Mock(return_value=0)
        mgr = SessionManager(KiroCrewConfig(), provider_factory=lambda *_a, **_kw: client)
        state.sessions.reaches_method_ladder = mgr.reaches_method_ladder
        slot = _slot()
        if threshold is not None:
            mgr.set_autocompact_pct(f"dashboard:{slot.key}", threshold)
        state._slots[slot.key] = slot
        slot.append("user", "earlier", meta={"mid": "older"})

        observed: list[bool | None] = []
        observed_methods: list[str] = []
        replay = ctx.build_session_replay
        rotation_method_for_session = chat_runner._rotation_method_for_session

        def observe(*args, **kwargs):
            observed.append(kwargs.get("clip_newest"))
            return replay(*args, **kwargs)

        def observe_method(turn, configured):
            method_for_turn = rotation_method_for_session(turn, configured)
            observed_methods.append(method_for_turn)
            return method_for_turn

        monkeypatch.setattr(ctx, "build_session_replay", observe)
        monkeypatch.setattr(chat_runner, "_rotation_method_for_session", observe_method)
        _set_stream(client, [_complete()])
        try:
            await _drive(state, slot, "now")
        finally:
            await mgr.close_all()
        assert observed == [False]
        assert observed_methods == [expected_turn_method]
