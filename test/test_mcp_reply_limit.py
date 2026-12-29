"""One tool answer reaches the model whole on an engine that takes less than the transport.

KAS gives its model a tool result only while the text is under 30,000 UTF-16 units, and
its first and last 500 from there on. What these tests pin: a tool that pages sends a page
that fits, with its own cursor; every other long answer keeps both ends and names the file
that holds all of it; the limit comes with the call on a shared server and from the
environment on a session's own; and with no limit an answer is what it was.
"""

from __future__ import annotations

import asyncio
import errno
import importlib
import importlib.util
import json
import os
import re
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest
from mcp_shared_helpers import _framing_undetected, _LoopHarness, _tools_call  # noqa: F401
from test_app_backend_sdk_download import _turn_into_a_link_in_place

from conftest import requires_symlinks
from kiro_crew import mcp_crew_log, platform_compat
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.mcp_caller import CallerContext, build_caller_meta, set_current_caller
from kiro_crew.mcp_gateway import spill, temp_result_copy
from kiro_crew.mcp_page_fit import fit_page_reply
from kiro_crew.mcp_session_read_fit import fit_read_reply
from kiro_crew.mcp_tools import learn
from kiro_crew.validation_parts.input_bounds import MAX_RESPONSE_LEN
from kiro_crew.validation_parts.wire_envelopes import TextWithImage, build_tool_response

_LIMIT = 29_999
_PATH = r"response truncated -- full \d+ bytes at (.+?), as plain text"
REPLY_LIMIT_ENV = "KIROCREW_TOOL_REPLY_LIMIT"
REPLY_LIMIT_META_KEY = "kirocrew.reply-limit"


def _module() -> ModuleType:
    """Imported here, so that on a tree without it each test fails on its own."""
    return importlib.import_module("kiro_crew.mcp_reply_limit")


def fit_answer(text: str, limit: int, server: str) -> str:
    return _module().fit_answer(text, limit, server)


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _model_reads(answer: str) -> str:
    """What a model on KAS gets of *answer*: the whole text, or its two ends."""
    text = build_tool_response(answer)["content"][0]["text"]
    return text if _units(text) < 30_000 else text[:500] + text[-500:]


@pytest.fixture(name="home")
def home_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(spill, "config_dir", lambda: tmp_path)
    monkeypatch.setenv("KIROCREW_MCP_SPILL_THRESHOLD", "262144")
    monkeypatch.delenv(REPLY_LIMIT_ENV, raising=False)
    return tmp_path


@pytest.fixture(name="on_kas")
def on_kas_fixture(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(REPLY_LIMIT_ENV, str(_LIMIT))
    return home


def _chat(rows: int) -> tuple[list[str], list[int]]:
    """A long chat of short messages, as ``session_read_message`` writes its rows."""
    text = "The river path is open again after the repair, and the sign has been moved. "
    return [f"[{i}] assistant: {text * 6}" for i in range(rows)], list(range(rows))


def _read(rows: list[str], indexes: list[int], *, since: bool) -> str:
    return fit_read_reply(
        "Session chat-7:",
        rows,
        list(indexes),
        lambda resume: f"Pass since={len(rows) if resume is None else resume} on your next read.",
        since_read=since,
    )


class TestALongChatRead:
    """The loss is the engine's: the tool's own answer is under every cap of ours."""

    def test_with_no_limit_the_engine_passes_on_the_two_ends(self, home: Path):
        answer = _read(*_chat(150), since=True)
        assert 60_000 < len(answer) < MAX_RESPONSE_LEN
        assert len(_model_reads(answer)) == 1_000

    @pytest.mark.parametrize("since", [True, False])
    def test_a_page_fits_and_its_cursor_names_the_rest(self, on_kas: Path, since: bool):
        rows, indexes = _chat(150)
        seen: list[str] = []
        start = 0
        while start < len(rows):
            answer = _read(rows[start:], indexes[start:], since=since)
            assert _model_reads(answer) == answer
            shown = [row for row in rows[start:] if row in answer]
            assert shown
            seen += shown
            if not since:
                # A tail read keeps the newest rows.
                assert shown == rows[-len(shown) :]
                return
            cursor = re.search(r"since=(\d+)", answer)
            assert cursor is not None
            start = start + len(shown)
            assert start == len(rows) or int(cursor[1]) == start
        assert seen == rows


#: The one row of each tool's page below, past the limit.
_LONG_ROWS = (("k", 95_000), ("z", 80_000), ("w", 35_000))


class TestOtherToolsThatPage:
    def test_a_listed_page_is_trimmed_to_the_limit(self, on_kas: Path):
        page = {"entries": ["x" * 900] * 80, "has_more": False, "next_offset": None}
        answer = fit_page_reply(page, 10, json.dumps)
        body = json.loads(answer)
        assert _model_reads(answer) == answer
        assert body["has_more"] is True and body["next_offset"] == 10 + len(body["entries"])

    def test_a_crew_log_page_moves_its_cursor(self, on_kas: Path):
        rows = [{"seq": i, "data": "z" * 900} for i in range(1, 60)]
        answer = mcp_crew_log._fit({"next_from": None}, rows)
        body = json.loads(answer)
        assert _model_reads(answer) == answer
        assert body["next_from"] == body["entries"][-1]["seq"] + 1

    def test_a_crew_log_page_is_measured_in_the_engines_units(self, on_kas: Path):
        """Two rows of 5,000 Chinese characters are 30,000 bytes and 10,000 units."""
        rows = [{"seq": i, "data": "\u5b57" * 5_000} for i in (1, 2)]
        body = json.loads(mcp_crew_log._fit({"next_from": None}, rows))
        assert len(body["entries"]) == 2 and "truncated_to_fit" not in body

    def test_a_page_the_engine_takes_is_not_refused(self, on_kas: Path):
        rows = [{"seq": i, "data": "z" * 14_700} for i in (1, 2)]
        answer = mcp_crew_log._fit({"next_from": None}, rows)
        assert 29_400 < len(answer) < 30_000 and len(json.loads(answer)["entries"]) == 2
        body = {"lessons": [{"category": "rule", "rule": "w" * 14_750}] * 2, "total": 2}
        with patch.object(learn.mcp_core, "_get", return_value={**body, "offset": 0, "limit": 2}):
            lessons = learn.learn_list("learn_list", {})
        assert 29_500 < len(lessons) < 30_000 and "w" * 14_750 in lessons

    def test_every_fitter_counts_a_character_of_two_units_twice(self, on_kas: Path):
        from kiro_crew import mcp_work
        from kiro_crew.mcp_tools import ledger, sessions

        face = "\U0001f642"
        chat = [{"role": "user", "content": face * 450} for _ in range(60)]
        rows = [{"item_id": f"it_{i}", "state": "open", "title": face * 450} for i in range(60)]
        events = [{"kind": "progress", "text": face * 450} for _ in range(60)]
        for answer in (
            sessions._transcript_reply("Chat", chat),
            mcp_work.fit_ledger({"items": rows}, _module().page_limit()),
            ledger._fit_read({"goal": "g"}, events),
        ):
            assert 15_000 < _units(answer) <= _LIMIT

    def test_a_page_of_lessons_names_a_limit_that_fits(self, on_kas: Path):
        lessons = [{"category": "rule", "rule": "w" * 900, "key": f"k{i}"} for i in range(50)]
        body = {"lessons": lessons, "total": 50, "offset": 0, "limit": 50}
        with patch.object(learn.mcp_core, "_get", return_value=body):
            answer = learn.learn_list("learn_list", {})
        assert _model_reads(answer) == answer
        fits = re.search(r"Pass limit=(\d+)", answer)
        assert fits is not None and 0 < int(fits[1]) * 900 < _LIMIT

    def test_one_row_longer_than_the_limit_reaches_the_file_whole(self, on_kas: Path):
        """The page keeps it, so the last step has all of it to save."""
        rows = ["[7] assistant: " + "k" * 95_000, "[8] assistant: next"]
        lesson = {"lessons": [{"category": "rule", "rule": "w" * 35_000}], "total": 1}
        with patch.object(learn.mcp_core, "_get", return_value={**lesson, "offset": 0, "limit": 1}):
            lessons = learn.learn_list("learn_list", {})
        for answer in (
            _read(rows, [7, 8], since=True),
            mcp_crew_log._fit({"next_from": None}, [{"seq": 1, "data": "z" * 80_000}]),
            lessons,
        ):
            sent = fit_answer(answer, _LIMIT, "s")
            assert _model_reads(sent) == sent
            path = Path(re.search(_PATH, sent)[1])
            saved = path.read_text(encoding="utf-8")
            assert any(mark * size in saved for mark, size in _LONG_ROWS)

    def test_a_page_is_measured_as_the_engine_measures_it(self, on_kas: Path):
        rows = [f"[{i}] assistant: " + "\U0001f642" * 480 for i in range(40)]
        answer = _read(rows, list(range(40)), since=True)
        assert _units(answer) <= _LIMIT and fit_answer(answer, _LIMIT, "s") is answer
        page = {"entries": ["\U0001f642" * 450] * 60, "has_more": False, "next_offset": None}
        listed = fit_page_reply(page, 0, lambda body: json.dumps(body, ensure_ascii=False))
        assert _units(listed) <= _LIMIT

    def test_only_a_result_that_arrives_whole_is_carried(self, on_kas: Path):
        """With no records after the results too: nothing later cuts the reply again."""
        from kiro_crew.mcp_tools.spawn_parts import wave

        fits = next(v for v in vars(wave).values() if hasattr(v, "_fit_reply"))._fit_reply
        for first in (2_000, 28_000, 29_970, 31_000):
            results = ["a" * first, "b" * 29_000]
            answer, carried = fits(results, [], {"a": 0, "b": 1})
            assert _model_reads(answer) == answer == fit_answer(answer, _LIMIT, "s")
            assert carried == (["a"] if first < _LIMIT - 24 else [])
            assert not carried or "a" * first in answer

    def test_no_result_is_carried_when_the_closing_records_fill_the_reply(self, on_kas: Path):
        """The engine shows only the two ends of such a reply, or the last step does."""
        from kiro_crew.mcp_tools.spawn_parts import wave

        fits = next(v for v in vars(wave).values() if hasattr(v, "_fit_reply"))._fit_reply
        refused = json.dumps({"status": "spawn_errors", "errors": ["\u5b57" * 60] * 90})
        answer, carried = fits(["a" * 2_000], [refused], {"a": 0})
        assert _units(refused) > _LIMIT and "a" * 2_000 not in _model_reads(answer)
        assert carried == []

    def test_with_no_limit_records_that_fill_the_reply_leave_the_first_result_carried(
        self, home: Path
    ):
        """The transport keeps the head, and with it the result."""
        from kiro_crew.mcp_tools.spawn_parts import wave

        fits = next(v for v in vars(wave).values() if hasattr(v, "_fit_reply"))._fit_reply
        answer, carried = fits(["a" * 2_000], ["r" * MAX_RESPONSE_LEN], {"a": 0})
        assert carried == ["a"] and "a" * 2_000 in _model_reads(answer[:2_500])

    def test_a_ledger_the_engine_takes_whole_keeps_its_events(
        self, on_kas: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from kiro_crew import mcp_core, mcp_work

        board = {"items": [{"item_id": "it_1", "state": "open", "events": [{"text": ""}]}]}
        event = board["items"][0]["events"][0]
        event["text"] = "e" * (29_500 - len(mcp_work._render(board)))
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-1")
        monkeypatch.setattr(mcp_work, "_get", lambda *_a, **_k: json.loads(json.dumps(board)))
        answer = mcp_work._call_tool("work_ledger_read", {})
        assert _units(answer) == 29_500 and json.loads(answer) == board
        event["text"] += "e" * 500
        trimmed = mcp_work._call_tool("work_ledger_read", {})
        assert json.loads(trimmed)["dropped_events_for"] == ["it_1"]

    def test_a_sub_agents_result_past_the_cut_is_left_for_its_completion(self, on_kas: Path):
        from kiro_crew.mcp_tools.spawn_parts import wave

        fits = next(v for v in vars(wave).values() if hasattr(v, "_fit_reply"))._fit_reply
        results = [f"member {name}: " + "r" * 18_000 for name in "ab"]
        answer, carried = fits(results, ['{"status": "done"}'], {"a": 0, "b": 1})
        assert _model_reads(answer) == answer
        assert carried == ["a"] and answer.endswith('{"status": "done"}')


class TestTheLastStep:
    _LINES = "\n".join(f"line {i} of a long answer" for i in range(3_000)) + "\nPage 1 of 1."

    def test_both_ends_stay_and_the_file_holds_the_whole(self, home: Path):
        answer = fit_answer(self._LINES, _LIMIT, "kirocrew-core")
        assert _model_reads(answer) == answer and _units(answer) <= _LIMIT
        assert answer.startswith("line 0 of") and answer.endswith("\nPage 1 of 1.")
        assert _units(answer) > _LIMIT - 10
        path = Path(re.search(_PATH, answer)[1])
        assert path.parent == (home / "mcp_spill").resolve()
        assert path.read_text(encoding="utf-8") == self._LINES

    def test_a_character_of_two_units_is_counted_and_not_split(self, home: Path):
        answer = fit_answer("\U0001f642" * 20_000, _LIMIT, "s")
        assert _units(answer) <= _LIMIT
        answer.encode("utf-8")

    def test_the_least_limit_repeats_nothing(self, home: Path):
        answer = fit_answer("".join(f"{i:04d}" for i in range(1_000)), 2_000, "s")
        assert _units(answer) <= 2_000
        head, end = answer.split("\n\n[Kiro Crew:")[0], answer.split("whole.]\n\n")[1]
        assert head and end and int(end[-4:]) == 999
        assert int(head[: len(head) // 4 * 4][-4:]) < int(end[-(len(end) // 4 * 4) :][:4])

    @pytest.mark.parametrize("length", [29_000, 29_500, 29_999])
    def test_what_the_engine_passes_on_whole_is_not_cut(self, on_kas: Path, length: int):
        """A session of a remote workspace could not open the file with the rest."""
        answer = fit_answer("a" * length, _module().reply_limit(), "s")
        assert answer == "a" * length == _model_reads(answer)

    @pytest.mark.parametrize("limit", [_LIMIT, MAX_RESPONSE_LEN])
    def test_an_answer_that_fits_is_returned_as_it_is(self, home: Path, limit: int):
        text = "a" * (_LIMIT if limit == _LIMIT else 250_000)
        assert fit_answer(text, limit, "s") is text
        assert not (home / "mcp_spill").exists()

    def test_an_answer_that_cannot_be_saved_goes_out_whole(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        def refuse(*_a: object, **_k: object) -> str:
            raise OSError("disk full")

        monkeypatch.setattr(spill, "save_text", refuse)
        assert fit_answer(self._LINES, _LIMIT, "s") is self._LINES

    def test_a_write_that_fails_leaves_no_part_of_a_file(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        class _Full:
            def __init__(self, fd: int, _mode: str):
                self.fd = fd

            def __enter__(self) -> "_Full":
                return self

            def __exit__(self, *_exc: object) -> None:
                os.close(self.fd)

            def write(self, data: bytes) -> None:
                os.write(self.fd, data[:10])
                raise OSError("disk full")

        monkeypatch.setattr(spill.os, "fdopen", _Full)
        assert fit_answer(self._LINES, _LIMIT, "s") is self._LINES
        assert list((home / "mcp_spill").iterdir()) == []

    @pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="an open folder is not renamed there")
    @pytest.mark.parametrize("windows_route", [False, True])
    def test_a_folder_swapped_for_a_link_after_the_check_gets_nothing(
        self,
        home: Path,
        tmp_path_factory: pytest.TempPathFactory,
        monkeypatch: pytest.MonkeyPatch,
        windows_route: bool,
    ):
        """The file goes into the folder that was opened, not to where the name points now."""
        monkeypatch.setattr(temp_result_copy, "_WINDOWS", windows_route)
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        opened = temp_result_copy._open_spill_dir

        def swapped() -> object:
            folder = opened()
            rename_with_retry(home / "mcp_spill", home / "moved")
            (home / "mcp_spill").symlink_to(elsewhere)
            return folder

        monkeypatch.setattr(temp_result_copy, "_open_spill_dir", swapped)
        # And no answer names a file that is not there.
        assert fit_answer(self._LINES, _LIMIT, "s") is self._LINES
        assert list(elsewhere.iterdir()) == list((home / "moved").iterdir()) == []

    @requires_symlinks
    @pytest.mark.parametrize(
        "windows_route",
        [
            pytest.param(
                False,
                marks=pytest.mark.skipif(
                    platform_compat.IS_WINDOWS, reason="os.O_DIRECTORY is POSIX-only"
                ),
            ),
            True,
        ],
    )
    def test_a_link_in_the_folders_place_is_refused_and_not_looked_behind(
        self,
        home: Path,
        tmp_path_factory: pytest.TempPathFactory,
        monkeypatch: pytest.MonkeyPatch,
        windows_route: bool,
    ):
        monkeypatch.setattr(temp_result_copy, "_WINDOWS", windows_route)
        behind = tmp_path_factory.mktemp("behind")
        spill_dir = home / "mcp_spill"
        spill_dir.symlink_to(behind, target_is_directory=True)
        followed: list[str] = []

        def watched(name: str):
            real = getattr(os, name)

            def call(path: object, *args: object, **kwargs: object) -> object:
                follows = name == "stat" and kwargs.get("follow_symlinks", True)
                if str(path).startswith(str(spill_dir)) and (follows or name == "listdir"):
                    followed.append(name)
                return real(path, *args, **kwargs)

            return call

        with monkeypatch.context() as watch:
            for name in ("stat", "listdir"):
                watch.setattr(os, name, watched(name))
            with pytest.raises(temp_result_copy._Refused):
                temp_result_copy._open_spill_dir()
        assert followed == [] and list(behind.iterdir()) == []

    def test_the_folder_is_held_before_its_permissions_change(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """On the route Windows takes, where the change goes by the folder's name."""
        monkeypatch.setattr(temp_result_copy, "_WINDOWS", True)
        pinned: list[str] = []
        pin, tighten = platform_compat.pinned_directory, platform_compat.make_owner_only_dir
        monkeypatch.setattr(
            platform_compat,
            "pinned_directory",
            lambda path, **kw: (pinned.append(str(path)), pin(path, **kw))[1],
        )

        def tightened(path: Path) -> None:
            assert pinned == [str(path)]
            tighten(path)

        monkeypatch.setattr(platform_compat, "make_owner_only_dir", tightened)
        assert re.search(_PATH, fit_answer(self._LINES, _LIMIT, "s"))

    def test_a_held_folder_is_never_empty_and_its_own_file_goes_with_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Windows turns an empty folder into a link in place, and no other one."""
        monkeypatch.setattr(temp_result_copy, "_WINDOWS", True)
        spill_dir = home / "mcp_spill"
        tighten, create = platform_compat.make_owner_only_dir, temp_result_copy._Dest.create
        steps: list[tuple[str, int]] = []

        def seen(step: str) -> None:
            steps.append((step, len(list(spill_dir.iterdir()))))

        monkeypatch.setattr(
            platform_compat, "make_owner_only_dir", lambda path: (seen("tighten"), tighten(path))
        )
        monkeypatch.setattr(
            temp_result_copy._Dest,
            "create",
            lambda folder, name: (seen("create"), create(folder, name))[1],
        )
        answer = fit_answer(self._LINES, _LIMIT, "s")
        assert steps == [("create", 0), ("tighten", 1), ("create", 1)]
        assert [str(path) for path in spill_dir.resolve().iterdir()] == [
            re.search(_PATH, answer)[1]
        ]

    def test_when_the_folders_own_file_is_refused_nothing_else_is_written(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(temp_result_copy, "_WINDOWS", True)
        asked: list[str] = []

        def refuse(_folder: object, name: str) -> int:
            asked.append(name)
            raise OSError(errno.EXDEV, "outside")

        monkeypatch.setattr(temp_result_copy._Dest, "create", refuse)
        monkeypatch.setattr(
            platform_compat, "make_owner_only_dir", lambda _path: asked.append("tighten")
        )
        assert fit_answer(self._LINES, _LIMIT, "s") is self._LINES
        assert len(asked) == 1 and asked[0].startswith(".held-")
        assert list((home / "mcp_spill").iterdir()) == []

    @pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="only Windows does that in place")
    def test_on_windows_the_held_folder_cannot_become_a_link(self, home: Path, tmp_path: Path):
        outside = tmp_path / "outside"
        outside.mkdir()
        folder = temp_result_copy._open_spill_dir()
        try:
            with pytest.raises(OSError):
                _turn_into_a_link_in_place(home / "mcp_spill", outside)
            os.close(folder.create("new.txt"))
        finally:
            folder.close()
        assert (home / "mcp_spill" / "new.txt").exists() and list(outside.iterdir()) == []

    @pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="share modes are Windows-only")
    def test_on_windows_the_folder_cannot_be_swapped_while_an_answer_is_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        opened = temp_result_copy._open_spill_dir

        def held() -> object:
            folder = opened()
            for name in (home / "mcp_spill", home):
                with pytest.raises(OSError):
                    moved = name.with_name(name.name + "-moved")
                    os.rename(name, moved)  # rename-ok: the test asserts that it is refused
            return folder

        monkeypatch.setattr(temp_result_copy, "_open_spill_dir", held)
        answer = fit_answer(self._LINES, _LIMIT, "s")
        assert Path(re.search(_PATH, answer)[1]).read_text(encoding="utf-8") == self._LINES

    def test_an_operator_who_keeps_no_answers_in_files_gets_none(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("KIROCREW_MCP_SPILL_THRESHOLD", "0")
        assert fit_answer(self._LINES, _LIMIT, "s") is self._LINES
        assert not (home / "mcp_spill").exists()

    def test_an_answer_past_the_transports_cut_keeps_its_end_unsaved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("KIROCREW_MCP_SPILL_THRESHOLD", "0")
        answer = fit_answer("k" * 120_000 + "\nPass since=8 on your next read.", _LIMIT, "s")
        sent = build_tool_response(answer)["content"][0]["text"]
        assert len(sent) <= MAX_RESPONSE_LEN and sent.endswith("Pass since=8 on your next read.")

    def test_old_files_are_looked_for_once_an_hour(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        swept: list[int] = []
        monkeypatch.setattr(spill, "cleanup_old_spill_files", lambda: swept.append(1))
        for _ in range(3):
            fit_answer(self._LINES, _LIMIT, "s")
        assert swept == [1]

    def test_a_picture_stays_with_its_answer(self, home: Path):
        answer = fit_answer(TextWithImage(self._LINES, ("aGk=", "image/png")), _LIMIT, "s")
        assert isinstance(answer, TextWithImage) and answer.image == ("aGk=", "image/png")

    @pytest.mark.parametrize("value", [None, "", "x", "0", "-5", "10", "100000", "9999999", 1e999])
    def test_a_value_that_is_no_limit_changes_nothing(self, value: object):
        assert _module().limit_in(value) == MAX_RESPONSE_LEN


class TestTheLimitOfTheProcessThatRunsTheTests:
    @pytest.fixture(scope="class", autouse=True)
    def _inherited(self):
        with pytest.MonkeyPatch.context() as patch_env:
            patch_env.setenv(REPLY_LIMIT_ENV, str(_LIMIT))
            yield

    def test_it_reaches_no_test(self):
        assert _module().reply_limit() == MAX_RESPONSE_LEN


class TestTheLimitReachesTheCall:
    _LONG = "word " * 16_000

    def _answer(self, monkeypatch: pytest.MonkeyPatch, meta: "dict | None") -> tuple[str, int]:
        seen: list[int] = []
        # Read from the call's own thread; a tree without the module still answers.
        found = importlib.util.find_spec("kiro_crew.mcp_reply_limit")
        limit = _module().reply_limit if found else (lambda: MAX_RESPONSE_LEN)

        def tool(_name: str, _args: dict) -> str:
            seen.append(limit())
            return self._LONG

        loop = _LoopHarness(monkeypatch, tool)
        try:
            call = _tools_call(1, "long")
            if meta is not None:
                call["params"]["_meta"] = meta
            loop.send(call)
            loop.wait_for(lambda: loop.responses)
        finally:
            loop.close()
        return loop.responses[0][1]["content"][0]["text"], seen[0]

    def test_with_none_the_answer_is_what_it_was(self, home: Path, monkeypatch: pytest.MonkeyPatch):
        text, limit = self._answer(monkeypatch, None)
        assert (text, limit) == (self._LONG.strip(), MAX_RESPONSE_LEN)

    def test_a_server_of_one_session_reads_its_environment(
        self, on_kas: Path, monkeypatch: pytest.MonkeyPatch
    ):
        text, limit = self._answer(monkeypatch, None)
        assert limit == _LIMIT and _units(text) <= _LIMIT and re.search(_PATH, text)

    def test_a_shared_server_takes_each_calls_own(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        caller = build_caller_meta(CallerContext(session_key="dashboard:main"))
        text, limit = self._answer(monkeypatch, {**caller, REPLY_LIMIT_META_KEY: str(_LIMIT)})
        assert limit == _LIMIT and _units(text) <= _LIMIT

    def test_another_session_of_the_same_server_has_none(self, home: Path):
        set_current_caller(CallerContext(session_key="a", reply_limit=str(_LIMIT)))
        try:
            assert _module().page_limit() == 29_000
            set_current_caller(CallerContext(session_key="b"))
            assert _module().reply_limit() == MAX_RESPONSE_LEN
        finally:
            set_current_caller(None)


class TestTheStubTellsASharedServer:
    async def _forwarded(self, frames: list[dict], raw: "list[bytes] | None" = None) -> list[dict]:
        from kiro_crew.mcp_gateway.stub_bridge import StubSession, run_bridge

        sent: list[bytes] = []

        class _Writer:
            def write(self, data: bytes) -> None:
                sent.append(data)

            async def drain(self) -> None: ...

            def close(self) -> None: ...

            async def wait_closed(self) -> None: ...

            def is_closing(self) -> bool:
                return False

        stdin, gateway, out = asyncio.StreamReader(), asyncio.StreamReader(), _Writer()
        for frame in frames:
            stdin.feed_data(json.dumps(frame, ensure_ascii=raw is None).encode() + b"\n")
        stdin.feed_eof()
        await run_bridge(
            gateway,
            _Writer(),
            asyncio.Event(),
            stdin=stdin,
            stdout_writer=out,
            session=StubSession(),
        )
        if raw is not None:
            raw += sent
        lines = [
            json.loads(line) for chunk in sent for line in chunk.splitlines() if line[:1] == b"{"
        ]
        return [line for line in lines if "jsonrpc" in line]

    @pytest.mark.asyncio
    async def test_a_call_carries_the_limit_and_keeps_its_meta(self, on_kas: Path):
        call = _tools_call(1, "long")
        call["params"]["_meta"] = {"progressToken": "t1"}
        listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        forwarded = await self._forwarded([call, listing])
        assert forwarded[0]["params"]["_meta"] == {
            "progressToken": "t1",
            REPLY_LIMIT_META_KEY: str(_LIMIT),
        }
        assert forwarded[1] == listing

    @pytest.mark.asyncio
    async def test_a_call_in_chinese_does_not_grow(self, on_kas: Path):
        call = _tools_call(1, "long")
        call["params"]["arguments"] = {"text": "\u5b57" * 12_000}
        raw: list[bytes] = []
        (sent,) = await self._forwarded([call], raw)
        assert sent["params"]["arguments"] == call["params"]["arguments"]
        assert max(map(len, raw)) < 37_000

    @pytest.mark.asyncio
    async def test_half_a_character_of_two_units_still_reaches_the_server(self, on_kas: Path):
        call = _tools_call(1, "long")
        call["params"]["arguments"] = {"text": "\ud83d"}
        assert (await self._forwarded([call]))[0]["params"]["arguments"] == {"text": "\ud83d"}

    @pytest.mark.asyncio
    async def test_without_a_limit_the_call_is_forwarded_as_it_came(self, home: Path):
        call = _tools_call(1, "long")
        assert await self._forwarded([call]) == [call]


class TestOnlyKasNamesALimit:
    def test_crews_own_servers_get_it_and_no_other(self):
        own = {"name": "kirocrew-core", "command": "py", "args": [], "env": []}
        other = {"name": "files", "command": "npx", "args": [], "env": []}
        remote = {"name": "kirocrew-cron", "type": "http", "url": "http://127.0.0.1/x"}
        sent = KasHarness().session_mcp_servers([own, other, remote], agent_capabilities={})
        assert sent[0]["env"] == [{"name": REPLY_LIMIT_ENV, "value": str(_LIMIT)}]
        assert sent[1:] == [other, remote]
        assert own["env"] == []
