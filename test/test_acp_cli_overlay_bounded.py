"""The workspace ``cli.json`` is read at most ``_CLI_JSON_MAX_BYTES`` and never on the loop.

A repository can track ``.kiro/settings/cli.json`` at any size. The provider
constructor runs on the gateway event loop, and every overlay writer reads and
rewrites the whole file under the shared settings lock, so an unbounded file blocked
every session and grew the process by a multiple of its size. A file past the ceiling
is now left unread and unchanged: no key of Kiro Crew's lands in it, and the writers
say so instead of replacing the person's settings.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import threading
import tracemalloc
from pathlib import Path
from unittest.mock import AsyncMock, call, patch

import pytest

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.atomic_write import pinned_parent_replace_supported
from kiro_crew.providers import acp as acp_mod
from kiro_crew.providers import acp_cli_overlay
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.acp_cli_overlay import (
    _CLI_JSON_MAX_BYTES,
    _clear_cli_overlay_effort,
    _OverlayTooLarge,
    _OverlayUnmergeable,
    _read_cli_overlay,
    _write_cli_overlay,
    _write_tool_search_overlay,
)
from kiro_crew.testing.links import make_dir_link

MODEL = "claude-opus-4.7"
HUGE = 256 * 1024 * 1024


def _overlay(work_dir: Path) -> Path:
    return work_dir / ".kiro" / "settings" / "cli.json"


def _sparse(work_dir: Path, size: int) -> Path:
    """A ``size``-byte cli.json that costs no disk: reading it all would still cost the RAM."""
    path = _overlay(work_dir)
    path.parent.mkdir(parents=True)
    with path.open("wb") as handle:
        handle.truncate(size)
    return path


def _padded(work_dir: Path, size: int, document: dict) -> Path:
    """A valid JSON document padded with trailing whitespace to exactly ``size`` bytes."""
    path = _overlay(work_dir)
    path.parent.mkdir(parents=True)
    body = json.dumps(document).encode()
    path.write_bytes(body + b" " * (size - len(body)))
    return path


def _fingerprint(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _provider(work_dir: Path, backend: str = ACP_BACKEND_KIRO, **kwargs: object) -> AcpProvider:
    return AcpProvider(acp_backend=backend, work_dir=work_dir, model=MODEL, **kwargs)


async def _noop(*_args: object, **_kwargs: object) -> None:
    return None


def test_the_ceiling_is_one_mebibyte() -> None:
    assert _CLI_JSON_MAX_BYTES == 1024 * 1024


class TestReaderIsBounded:
    def test_a_file_past_the_ceiling_reads_as_empty_without_being_read(self, tmp_path):
        _sparse(tmp_path, HUGE)
        tracemalloc.start()
        try:
            assert _read_cli_overlay(tmp_path) == {}
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        # The ceiling plus one byte at most, never a multiple of the file.
        assert peak < 4 * _CLI_JSON_MAX_BYTES

    def test_a_file_exactly_at_the_ceiling_is_still_read(self, tmp_path):
        doc = {"chat.modelDefaults": {MODEL: {"output_config": {"effort": "max"}}}}
        _padded(tmp_path, _CLI_JSON_MAX_BYTES, doc)
        assert _read_cli_overlay(tmp_path) == {MODEL: "max"}

    def test_one_byte_past_the_ceiling_is_refused(self, tmp_path):
        doc = {"chat.modelDefaults": {MODEL: {"output_config": {"effort": "max"}}}}
        _padded(tmp_path, _CLI_JSON_MAX_BYTES + 1, doc)
        assert _read_cli_overlay(tmp_path) == {}

    def test_a_byte_order_mark_still_decodes(self, tmp_path):
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        doc = {"chat.modelDefaults": {MODEL: {"reasoning": {"effort": "low"}}}}
        path.write_bytes(b"\xef\xbb\xbf" + json.dumps(doc).encode())
        assert _read_cli_overlay(tmp_path) == {MODEL: "low"}


class TestWritersLeaveAnOversizedFileUnchanged:
    def test_the_effort_writer_refuses_and_leaves_the_file(self, tmp_path):
        path = _sparse(tmp_path, HUGE)
        before = _fingerprint(path)
        with pytest.raises(_OverlayTooLarge):
            _write_cli_overlay(tmp_path, MODEL, "max")
        assert _fingerprint(path) == before

    def test_the_tool_search_writer_refuses_and_leaves_the_file(self, tmp_path):
        path = _sparse(tmp_path, HUGE)
        before = _fingerprint(path)
        with pytest.raises(_OverlayTooLarge):
            _write_tool_search_overlay(tmp_path, True)
        assert _fingerprint(path) == before

    def test_a_refusal_does_not_grow_the_process_by_the_file_size(self, tmp_path):
        _sparse(tmp_path, HUGE)
        tracemalloc.start()
        try:
            with pytest.raises(_OverlayTooLarge):
                _write_cli_overlay(tmp_path, MODEL, "max")
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 4 * _CLI_JSON_MAX_BYTES

    def test_the_clear_answers_false_and_leaves_the_file(self, tmp_path):
        # The file may still name a level for the model: the clear did not happen.
        path = _sparse(tmp_path, HUGE)
        before = _fingerprint(path)
        assert _clear_cli_overlay_effort(tmp_path, MODEL) is False
        assert _fingerprint(path) == before

    def test_a_file_at_the_ceiling_is_still_rewritten(self, tmp_path):
        _padded(tmp_path, _CLI_JSON_MAX_BYTES, {"keep": "me"})
        _write_tool_search_overlay(tmp_path, True)
        data = json.loads(_overlay(tmp_path).read_text(encoding="utf-8"))
        assert data["keep"] == "me"
        assert data["toolSearch.enabled"] is True

    def test_a_rewrite_that_would_pass_the_ceiling_is_refused(self, tmp_path):
        # Indented, one small integer per line is several times its compact size, so a
        # file under the ceiling can publish one over it -- which the next read would
        # then refuse. The writer declines instead of leaving that file behind.
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"x": [1] * 200_000}, separators=(",", ":")), encoding="utf-8")
        assert path.stat().st_size < _CLI_JSON_MAX_BYTES
        before = path.read_bytes()
        for write in (
            lambda: _write_cli_overlay(tmp_path, MODEL, "max"),
            lambda: _write_tool_search_overlay(tmp_path, True),
        ):
            with pytest.raises(_OverlayTooLarge):
                write()
            assert path.read_bytes() == before

    @pytest.mark.parametrize("text", ["{ not json", '{"keep": "me",}', "[1, 2]", '"text"'])
    def test_a_file_that_is_not_a_json_object_is_left_unchanged(self, tmp_path, text):
        # It can be the person's own settings with a typo: a merge into {} would
        # publish only Kiro Crew's keys and drop everything the file held.
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        for write in (
            lambda: _write_cli_overlay(tmp_path, MODEL, "max"),
            lambda: _write_tool_search_overlay(tmp_path, True),
        ):
            with pytest.raises(_OverlayUnmergeable):
                write()
            assert path.read_text(encoding="utf-8") == text

    def test_an_absent_file_is_still_created(self, tmp_path):
        _write_cli_overlay(tmp_path, MODEL, "max")
        assert _read_cli_overlay(tmp_path) == {MODEL: "max"}


class TestProviderLeavesAnOversizedFileAlone:
    def test_the_effort_apply_answers_false_and_never_raises(self, tmp_path):
        path = _sparse(tmp_path, HUGE)
        before = _fingerprint(path)
        provider = _provider(tmp_path, effort_per_model={MODEL: "max"})
        assert provider._apply_effort_overlay() is False
        assert _fingerprint(path) == before

    def test_the_tool_search_apply_never_raises(self, tmp_path):
        path = _sparse(tmp_path, HUGE)
        before = _fingerprint(path)
        provider = _provider(tmp_path, tool_search=True)
        provider._apply_tool_search_overlay()
        assert _fingerprint(path) == before

    @pytest.mark.asyncio
    async def test_recovery_seeds_nothing_from_an_oversized_file(self, tmp_path):
        _sparse(tmp_path, HUGE)
        provider = _provider(tmp_path)
        await provider._recover_effort_overlay()
        assert provider._effort_per_model == {}


#: A settings file with a trailing comma, and one saved as UTF-16, which does not decode.
_BROKEN = '{"chat.defaultModel": "claude-opus-5",}'.encode()
_UTF16 = '{"chat.defaultModel": "claude-opus-5"}'.encode("utf-16")


class TestProviderLeavesAFileThatDoesNotParseAlone:
    """A start leaves the person's broken settings for them to repair."""

    @pytest.fixture(params=[_BROKEN, _UTF16], ids=["trailing-comma", "utf-16"])
    def broken(self, request, tmp_path) -> tuple[Path, bytes]:
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_bytes(request.param)
        return path, request.param

    def test_the_effort_apply_answers_false_and_marks_the_level_live_only(self, tmp_path, broken):
        path, before = broken
        provider = _provider(tmp_path, effort_per_model={MODEL: "max"})
        assert provider._apply_effort_overlay() is False
        assert provider._effort_overlay_too_large is True
        assert path.read_bytes() == before

    def test_the_tool_search_apply_never_raises(self, tmp_path, broken):
        path, before = broken
        provider = _provider(tmp_path, tool_search=True)
        provider._apply_tool_search_overlay()
        assert path.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_level_changed_live_goes_live_and_the_file_is_kept(self, tmp_path, broken):
        path, before = broken
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO, work_dir=tmp_path, model=MODEL)
        provider._client.send_command = AsyncMock()
        assert await provider.change_effort("high") is True
        provider._client.send_command.assert_awaited_once_with("/effort", args={"level": "high"})
        assert path.read_bytes() == before

    def test_the_readers_read_it_as_naming_no_level(self, tmp_path, broken):
        path, before = broken
        assert _read_cli_overlay(tmp_path) == {}
        assert _clear_cli_overlay_effort(tmp_path, MODEL) is True
        assert path.read_bytes() == before


class TestTheReplacementKeepsTheFileItReplaces:
    """A writer replaces the person's own settings file without widening or detaching it."""

    @pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits only")
    @pytest.mark.parametrize("mode", [0o600, 0o640])
    def test_the_permission_bits_of_the_replaced_file_are_kept(self, tmp_path, mode):
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text('{"keep": "me"}', encoding="utf-8")
        path.chmod(mode)
        _write_tool_search_overlay(tmp_path, True)
        _write_cli_overlay(tmp_path, MODEL, "max")
        assert stat.S_IMODE(path.stat().st_mode) == mode
        assert json.loads(path.read_text(encoding="utf-8"))["keep"] == "me"
        assert _clear_cli_overlay_effort(tmp_path, MODEL) is True
        assert stat.S_IMODE(path.stat().st_mode) == mode

    def test_a_file_symlink_and_its_target_are_left_unchanged(self, tmp_path):
        target = tmp_path / "dotfiles-cli.json"
        level = {MODEL: {"reasoning": {"effort": "high"}}}
        text = json.dumps({"keep": "me", "chat.modelDefaults": level})
        target.write_text(text, encoding="utf-8")
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.symlink_to(target)
        for write in (
            lambda: _write_cli_overlay(tmp_path, MODEL, "max"),
            lambda: _write_tool_search_overlay(tmp_path, True),
        ):
            with pytest.raises(_OverlayUnmergeable):
                write()
        # The target names a level for the model, so the clear has one to remove,
        # reaches the publish and is refused too.
        assert _clear_cli_overlay_effort(tmp_path, MODEL) is False
        assert path.is_symlink()
        assert target.read_text(encoding="utf-8") == text

    @pytest.mark.parametrize(
        "document",
        [
            {"keep": "me"},
            {"chat.modelDefaults": {"other-model": {"reasoning": {"effort": "high"}}}},
            {"chat.modelDefaults": {MODEL: {"reasoning": {}}}},
        ],
        ids=["no-defaults", "other-model-only", "empty-entry"],
    )
    def test_a_clear_over_a_link_that_names_no_level_succeeds(self, tmp_path, document):
        """Nothing to remove is a success: no write, so the link does not refuse Default."""
        target = tmp_path / "dotfiles-cli.json"
        text = json.dumps(document)
        target.write_text(text, encoding="utf-8")
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.symlink_to(target)

        assert _clear_cli_overlay_effort(tmp_path, MODEL) is True
        assert path.is_symlink()
        assert target.read_text(encoding="utf-8") == text

    def test_a_replacement_carries_from_the_file_in_its_pinned_folder(self, tmp_path, monkeypatch):
        """The mode and ACL carry reads a descriptor of the replaced file (macOS ACLs need one)."""
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text('{"keep": "me"}', encoding="utf-8")
        seen: list[dict] = []
        real = acp_mod.atomic_write

        def _spy(target, content, **kwargs):
            seen.append(kwargs)
            return real(target, content, **kwargs)

        monkeypatch.setattr(acp_mod, "atomic_write", _spy)
        _write_tool_search_overlay(tmp_path, True)

        (kwargs,) = seen
        pinned = pinned_fs.supports_pinned_walk() and pinned_parent_replace_supported()
        if pinned:
            assert isinstance(kwargs["parent_dir_fd"], int)
            assert isinstance(kwargs["preserve_access_control_from"], int)
        else:
            assert kwargs["parent_dir_fd"] is None
            assert kwargs["preserve_windows_dacl"] is True
        assert json.loads(path.read_text(encoding="utf-8"))["keep"] == "me"

    def test_a_directory_link_at_the_name_is_left_unchanged(self, tmp_path):
        """The Windows counterpart: a junction needs no privilege to make."""
        target = tmp_path / "elsewhere"
        target.mkdir()
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        make_dir_link(path, target)
        for write in (
            lambda: _write_cli_overlay(tmp_path, MODEL, "max"),
            lambda: _write_tool_search_overlay(tmp_path, True),
        ):
            with pytest.raises((OSError, _OverlayUnmergeable)):
                write()
        assert platform_compat.is_link_or_junction(path)
        assert list(target.iterdir()) == []

    def test_a_link_makes_the_effort_go_live_only(self, tmp_path):
        target = tmp_path / "dotfiles-cli.json"
        target.write_text("{}", encoding="utf-8")
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        path.symlink_to(target)
        provider = _provider(tmp_path, effort_per_model={MODEL: "max"})
        assert provider._apply_effort_overlay() is False
        assert provider._effort_overlay_too_large is True
        assert target.read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a platform with FIFOs")
class TestAFifoAtTheNameNeverBlocks:
    """A FIFO with no writer at ``cli.json`` is refused before any read, so a start never stalls."""

    @staticmethod
    def _promptly(fifo: Path, call):
        done = threading.Event()
        outcome: dict = {}

        def _run():
            try:
                outcome["value"] = call()
            except BaseException as exc:  # handed back to the test thread below
                outcome["error"] = exc
            done.set()

        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        if not done.wait(10):
            # Open a writer so the blocked open returns, then fail.
            writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            os.close(writer)
            worker.join(5)
            pytest.fail("opening the FIFO blocked")
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]

    @pytest.fixture
    def fifo(self, tmp_path) -> Path:
        path = _overlay(tmp_path)
        path.parent.mkdir(parents=True)
        os.mkfifo(path)
        return path

    def test_the_readers_read_it_as_naming_no_level(self, tmp_path, fifo):
        assert self._promptly(fifo, lambda: _read_cli_overlay(tmp_path)) == {}
        assert self._promptly(fifo, lambda: _clear_cli_overlay_effort(tmp_path, MODEL)) is True

    def test_the_writers_leave_it_as_it_is(self, tmp_path, fifo):
        for write in (
            lambda: _write_cli_overlay(tmp_path, MODEL, "max"),
            lambda: _write_tool_search_overlay(tmp_path, True),
        ):
            with pytest.raises(_OverlayUnmergeable):
                self._promptly(fifo, write)
        assert stat.S_ISFIFO(os.lstat(fifo).st_mode)

    @pytest.mark.asyncio
    async def test_a_start_recovers_no_level_from_it(self, tmp_path, fifo):
        provider = _provider(tmp_path)
        await asyncio.wait_for(provider._recover_effort_overlay(), 30)
        assert provider._effort_per_model == {}


class TestTheLevelGoesLivePastTheCeiling:
    """A file past the ceiling never takes the level, so it goes live and each start pushes it."""

    @staticmethod
    def _oversized(work_dir: Path) -> Path:
        return _padded(work_dir, _CLI_JSON_MAX_BYTES + 1, {"keep": "me"})

    @staticmethod
    def _kiro(work_dir: Path, **kwargs: object) -> AcpProvider:
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO, work_dir=work_dir, **kwargs)
        # The model kiro-cli reports serving once the session is ready.
        provider._client._resolved_model_id = MODEL
        provider._client.send_command = AsyncMock()
        return provider

    @staticmethod
    async def _start(provider: AcpProvider, times: int = 1) -> None:
        with (
            patch.object(AcpProvider, "_start_kiro_runtime", _noop),
            patch.object(AcpProvider, "_note_zero_tool_servers", _noop),
        ):
            for _ in range(times):
                await provider.start()

    @pytest.mark.asyncio
    async def test_an_unpinned_pick_is_pushed_and_stored_and_the_file_kept(self, tmp_path):
        path = self._oversized(tmp_path)
        before = path.read_bytes()
        provider = self._kiro(tmp_path, model="", unbound_effort="high")
        await self._start(provider)
        provider._client.send_command.assert_awaited_once_with("/effort", args={"level": "high"})
        assert provider._effort_per_model == {MODEL: "high"}
        assert path.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_restart_of_the_same_provider_pushes_it_again(self, tmp_path):
        self._oversized(tmp_path)
        provider = self._kiro(tmp_path, model="", unbound_effort="high")
        await self._start(provider, times=2)
        push = call("/effort", args={"level": "high"})
        assert provider._client.send_command.await_args_list == [push, push]

    @pytest.mark.asyncio
    async def test_a_refused_push_stores_nothing_and_leaves_the_file(self, tmp_path):
        path = self._oversized(tmp_path)
        before = path.read_bytes()
        provider = self._kiro(tmp_path, model="", unbound_effort="high")
        provider._client.send_command = AsyncMock(side_effect=RuntimeError("refused"))
        await self._start(provider)
        assert provider._effort_per_model == {}
        assert path.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_pinned_start_pushes_its_level_after_the_spawn(self, tmp_path):
        path = self._oversized(tmp_path)
        before = path.read_bytes()
        provider = self._kiro(tmp_path, model=MODEL, effort_per_model={MODEL: "max"})
        await self._start(provider)
        provider._client.send_command.assert_awaited_once_with("/effort", args={"level": "max"})
        assert path.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_restart_that_loses_the_lock_still_pushes_its_level(self, tmp_path):
        self._oversized(tmp_path)
        provider = self._kiro(tmp_path, model=MODEL, effort_per_model={MODEL: "max"})
        await self._start(provider)
        with patch.object(acp_cli_overlay, "_write_cli_overlay", side_effect=TimeoutError("held")):
            await self._start(provider)
        push = call("/effort", args={"level": "max"})
        assert provider._client.send_command.await_args_list == [push, push]

    @pytest.mark.asyncio
    async def test_a_refused_restart_push_leaves_no_level_stored(self, tmp_path):
        self._oversized(tmp_path)
        provider = self._kiro(tmp_path, model="", unbound_effort="high")
        await self._start(provider)
        provider._client.send_command = AsyncMock(side_effect=RuntimeError("refused"))
        await self._start(provider)
        assert provider._effort_per_model == {}

    @pytest.mark.asyncio
    async def test_a_live_level_is_not_cleared_to_its_model_default(self, tmp_path):
        """The unread file may still name a level for the model, so a reset could run it."""
        path = self._oversized(tmp_path)
        before = path.read_bytes()
        provider = self._kiro(tmp_path, model=MODEL)
        await self._start(provider)
        assert await provider.change_effort("high") is True
        assert provider._effort_per_model == {MODEL: "high"}
        assert await provider.clear_effort(every_model=True) is None
        assert provider._effort_per_model == {MODEL: "high"}
        assert path.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_default_recorded_during_a_turn_keeps_the_live_level(self, tmp_path):
        path = self._oversized(tmp_path)
        before = path.read_bytes()
        provider = self._kiro(tmp_path, model=MODEL)
        await self._start(provider)
        assert await provider.change_effort("high") is True
        assert await provider.forget_effort() is False
        assert provider._effort_per_model == {MODEL: "high"}
        assert path.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_fresh_conversation_in_place_pushes_the_unpinned_level_again(self, tmp_path):
        """An in-place swap opens a fresh session, and the file holds no level for it."""
        self._oversized(tmp_path)
        provider = self._kiro(tmp_path, model="", unbound_effort="high")
        await self._start(provider)
        provider._client.new_conversation = AsyncMock()  # type: ignore[method-assign]
        await provider.new_conversation()
        push = call("/effort", args={"level": "high"})
        assert provider._client.send_command.await_args_list == [push, push]

    @pytest.mark.asyncio
    async def test_a_clear_to_the_workspace_default_pushes_it_live(self, tmp_path):
        path = self._oversized(tmp_path)
        before = path.read_bytes()
        provider = self._kiro(tmp_path, model=MODEL, effort_per_model={MODEL: "max"})
        provider._effort_defaults = {MODEL: "low"}
        await self._start(provider)
        assert await provider.clear_effort() is True
        assert provider._client.send_command.await_args_list == [
            call("/effort", args={"level": "max"}),
            call("/effort", args={"level": "low"}),
        ]
        assert path.read_bytes() == before


class TestConstructionOpensNoFile:
    @pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
    def test_a_huge_file_costs_the_constructor_nothing(self, tmp_path, backend):
        path = _sparse(tmp_path, HUGE)
        before = _fingerprint(path)
        real_open = Path.open
        real_os_open = os.open
        touched: list[str] = []

        def _path_open(self, *args, **kwargs):
            if self.name == "cli.json":
                touched.append(str(self))
            return real_open(self, *args, **kwargs)

        def _os_open(target, *args, **kwargs):
            if Path(os.fsdecode(target)).name == "cli.json":
                touched.append(str(target))
            return real_os_open(target, *args, **kwargs)

        tracemalloc.start()
        try:
            with patch.object(Path, "open", _path_open), patch("os.open", _os_open):
                provider = _provider(tmp_path, backend, effort_per_model={MODEL: "max"})
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert touched == []
        assert peak < HUGE // 16
        assert _fingerprint(path) == before
        assert provider._effort_per_model == {MODEL: "max"}


class TestStartWritesOffTheLoop:
    @pytest.mark.asyncio
    async def test_the_recovery_read_and_both_writes_run_in_worker_threads(self, tmp_path):
        provider = _provider(tmp_path, effort_per_model={MODEL: "max"}, tool_search=True)
        loop_thread = threading.get_ident()
        seen: dict[str, int] = {}

        def _track(name, real):
            def _wrapped(*args, **kwargs):
                seen[name] = threading.get_ident()
                return real(*args, **kwargs)

            return _wrapped

        with (
            patch.object(
                acp_cli_overlay,
                "_read_cli_overlay",
                _track("read", acp_cli_overlay._read_cli_overlay),
            ),
            patch.object(
                acp_cli_overlay,
                "_write_cli_overlay",
                _track("effort", acp_cli_overlay._write_cli_overlay),
            ),
            patch.object(
                acp_cli_overlay,
                "_write_tool_search_overlay",
                _track("search", acp_cli_overlay._write_tool_search_overlay),
            ),
            patch.object(AcpProvider, "_start_kiro_runtime", _noop),
            patch.object(AcpProvider, "_note_zero_tool_servers", _noop),
            patch.object(AcpProvider, "_bind_unbound_effort", _noop),
            patch.object(AcpProvider, "_apply_initial_effort", _noop),
        ):
            await provider.start()

        assert set(seen) == {"read", "effort", "search"}
        assert loop_thread not in seen.values()
        assert asyncio.get_running_loop() is not None

    @pytest.mark.asyncio
    async def test_start_survives_an_oversized_file_and_leaves_it(self, tmp_path):
        path = _sparse(tmp_path, HUGE)
        before = _fingerprint(path)
        provider = _provider(tmp_path, effort_per_model={MODEL: "max"}, tool_search=True)

        with (
            patch.object(AcpProvider, "_start_kiro_runtime", _noop),
            patch.object(AcpProvider, "_note_zero_tool_servers", _noop),
            patch.object(AcpProvider, "_bind_unbound_effort", _noop),
            patch.object(AcpProvider, "_apply_initial_effort", _noop),
        ):
            await provider.start()

        assert _fingerprint(path) == before
