"""A file a tool sends is read where the chat runs (``kiro_crew.mcp_sent_file``).

The stub's child puts a sealed copy of the file in ``mcp_spill/``; the server the gateway
launched takes the copy its call names and believes nothing else it finds there.
``test_mcp_sent_file_real_sandbox.py`` runs the child under the real sandbox; here it runs
beside the test, so every platform covers both ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from mcp_shared_helpers import _framing_undetected, _LoopHarness, _tools_call  # noqa: F401

from kiro_crew import hooks, mcp_caller, mcp_core, mcp_sent_file, platform_compat
from kiro_crew.hooks import FileTooLargeError
from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE
from kiro_crew.mcp_gateway import spill, stub_bridge
from kiro_crew.mcp_gateway.stub import StubSession, run_bridge
from kiro_crew.mcp_reply_limit import REPLY_LIMIT_META_KEY
from kiro_crew.mcp_sent_file import NotCopiedError
from kiro_crew.mcp_tools import control, messaging
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import default_timeout

_NONCE, _TOKEN = "0" * 32, "a" * 32
_SECRET, _MINE = b"not this chat's", b"mine, and nobody else's"

_NO_SPEC = "Error: invalid spec path. Give the full path of a file that this chat can open."

posix_only = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="plants POSIX links or pipes")


@pytest.fixture(name="spill_dir")
def _spill_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(spill, "config_dir", lambda: home)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    return home / "mcp_spill"


@pytest.fixture(name="shared")
def _shared(spill_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """This process as a server the gateway launched, in a call from ``_NONCE``."""
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    mcp_caller.set_current_tenant_nonce(_NONCE)
    _call_in_flight(_TOKEN)
    yield spill_dir
    mcp_caller.CURRENT_CALL_META.set(None)
    mcp_caller.set_current_tenant_nonce("")


def _call_in_flight(token: object) -> None:
    mcp_caller.CURRENT_CALL_META.set({mcp_sent_file.SENT_FILE_META_KEY: token})


def _stub_copies(path: object, nonce: str = _NONCE, token: str = _TOKEN, **more: str) -> None:
    args = {"path": str(path) if isinstance(path, Path) else path, **more}
    mcp_sent_file._copy(mcp_sent_file.key_for(nonce), token, "file_send", args)


def _not_copied(path: Path) -> bool:
    with pytest.raises(NotCopiedError):
        mcp_sent_file.read_chat_file(str(path))
    return True


@pytest.fixture(name="mine")
def _mine(tmp_path: Path) -> Path:
    path = tmp_path / "report.txt"
    path.write_bytes(_MINE)
    return path


@pytest.fixture(name="foreign")
def _foreign(tmp_path: Path) -> Path:
    path = tmp_path / "foreign.txt"
    path.write_bytes(_SECRET)
    return path


class TestAServerThatRunsWithItsChat:
    def test_reads_the_path_itself_and_copies_nothing(self, spill_dir, mine, monkeypatch):
        monkeypatch.delenv(POOLED_BACKEND_ENV, raising=False)
        with patch.object(hooks, "safe_read_file_bytes", return_value=b"x") as read:
            assert mcp_sent_file.read_chat_file(str(mine)) == b"x"
        read.assert_called_once_with(str(mine))
        assert not spill_dir.exists()

    def test_a_refusal_reads_as_before(self, spill_dir, tmp_path, monkeypatch):
        monkeypatch.delenv(POOLED_BACKEND_ENV, raising=False)
        gone = tmp_path / "gone.txt"
        answer = messaging.file_send("file_send", {"path": str(gone)})
        assert answer == f"Error: file not found or access denied: {gone}"


class TestTheCopy:
    def test_is_taken_once_and_removed(self, shared, mine):
        _stub_copies(mine)
        assert mcp_sent_file.read_chat_file(str(mine)) == _MINE
        assert list(shared.iterdir()) == []
        assert _not_copied(mine)

    def test_two_sends_of_one_path_each_have_their_own(self, shared, mine):
        _stub_copies(mine)
        mine.write_bytes(b"newer")
        _stub_copies(mine, token="b" * 32)
        assert mcp_sent_file.read_chat_file(str(mine)) == _MINE
        _call_in_flight("b" * 32)
        assert mcp_sent_file.read_chat_file(str(mine)) == b"newer"

    @posix_only
    def test_the_stub_opens_the_path_the_server_is_given(self, shared, mine):
        """Both read the argument after the schema tidied it."""
        (mine.parent / f"{mine.name} ").write_bytes(b"the name with a space")
        for spelled in (f"{mine} ", f"\u200b{mine}", f"{mine.parent}//{mine.name}"):
            _stub_copies(spelled)
            assert mcp_sent_file.read_chat_file(str(mine)) == _MINE

    @pytest.mark.parametrize(
        "bad", [{"path": ""}, {"description": "x" * 5001}, {"unknown": "x"}], ids=str
    )
    def test_a_call_the_server_will_refuse_copies_nothing(self, shared, mine, bad):
        _stub_copies(**{"path": mine, **bad})
        assert not shared.exists()

    def test_a_file_the_chat_cannot_open_is_refused_as_that(self, shared, mine):
        gone = mine.with_name("gone.txt")
        _stub_copies(gone)
        assert mcp_sent_file.read_chat_file(str(gone)) is None
        assert list(shared.iterdir()) == []

    def test_the_file_swapped_after_the_copy_changes_nothing(self, shared, mine, foreign):
        _stub_copies(mine)
        os.replace(foreign, mine)  # rename-ok: another program swaps the file
        assert mcp_sent_file.read_chat_file(str(mine)) == _MINE

    def test_a_file_over_the_cap_is_refused_as_too_large(self, shared, mine, monkeypatch):
        monkeypatch.setattr(hooks, "MAX_FILE_BYTES", 3)
        with patch.object(hooks, "safe_read_file_bytes", side_effect=FileTooLargeError("big")):
            _stub_copies(mine)
        assert [p.stat().st_size for p in shared.iterdir()] == [mcp_sent_file._SEAL_ADDS]
        with pytest.raises(FileTooLargeError):
            mcp_sent_file.read_chat_file(str(mine))
        assert list(shared.iterdir()) == []

    def test_a_copy_that_fails_half_way_leaves_nothing(self, shared, mine, monkeypatch):
        real = os.fdopen

        @contextlib.contextmanager
        def full(fd, mode, **more):
            with real(fd, mode, **more) as out:
                yield (
                    out
                    if mode == "rb"
                    else SimpleNamespace(write=Mock(side_effect=OSError(28, "no space left")))
                )

        monkeypatch.setattr(mcp_sent_file.os, "fdopen", full)
        with pytest.raises(OSError):
            _stub_copies(mine)
        assert list(shared.iterdir()) == []

    def test_one_nobody_took_goes_with_the_day_old_files(self, shared, mine):
        _stub_copies(mine)
        (entry,) = shared.iterdir()
        assert spill.cleanup_old_spill_files() == 0
        old = entry.stat().st_mtime - spill._SPILL_MAX_AGE_SECS - 60
        os.utime(entry, (old, old))
        assert spill.cleanup_old_spill_files() == 1
        assert not entry.exists()


class TestWhatAChatCanPlant:
    """Every chat can read and write in ``mcp_spill/``, and none may be believed."""

    @staticmethod
    def _entry(folder: Path, mine: Path) -> Path:
        _stub_copies(mine)
        (entry,) = folder.iterdir()
        entry.unlink()
        return entry

    @posix_only
    @pytest.mark.parametrize("link", [os.symlink, os.link], ids=["symlink", "hardlink"])
    def test_a_link_for_the_copy_is_refused_and_removed(self, shared, mine, foreign, link):
        entry = self._entry(shared, mine)
        link(foreign, entry)
        assert _not_copied(mine)
        assert list(shared.iterdir()) == []
        assert foreign.read_bytes() == _SECRET

    def test_a_copy_shows_nothing_of_the_file(self, shared, mine):
        _stub_copies(mine)
        (entry,) = shared.iterdir()
        assert _MINE not in entry.read_bytes()
        assert mine.name not in entry.name

    def test_a_file_put_in_place_of_the_copy_is_refused_and_removed(self, shared, mine, foreign):
        entry = self._entry(shared, mine)
        entry.write_bytes(foreign.read_bytes())
        assert _not_copied(mine)
        assert list(shared.iterdir()) == []

    def test_an_older_copy_under_the_name_of_a_new_one_is_refused(self, shared, mine):
        entry = self._entry(shared, mine)
        _stub_copies(mine, token="b" * 32)
        (older,) = shared.iterdir()
        older.rename(entry)  # rename-ok: another program swaps the copy
        assert _not_copied(mine)

    def test_a_copy_that_was_cut_short_is_refused(self, shared, mine):
        _stub_copies(mine)
        (entry,) = shared.iterdir()
        for size in (len(entry.read_bytes()) - 1, 5, 0):
            whole = entry.read_bytes()
            entry.write_bytes(whole[:size])
            assert _not_copied(mine)
            entry.write_bytes(whole)

    def test_a_folder_swapped_for_a_link_is_refused(self, shared, mine, tmp_path):
        _stub_copies(mine)
        moved = tmp_path / "moved"
        shared.rename(moved)  # rename-ok: another program swaps the folder
        make_dir_link(shared, moved)
        assert _not_copied(mine)

    @posix_only
    def test_a_pipe_or_a_folder_is_refused_and_closed(self, shared, mine, monkeypatch):
        entry = self._entry(shared, mine)
        opened, real = [], platform_compat.PinnedDirectory._open_file

        def spy(held, name):
            opened.append(real(held, name))
            return opened[-1]

        monkeypatch.setattr(platform_compat.PinnedDirectory, "_open_file", spy)
        for plant in (os.mkfifo, os.mkdir):
            plant(entry)
            assert _not_copied(mine)
            with pytest.raises(OSError):
                os.fstat(opened[-1])
        assert len(opened) == 2

    def test_a_file_past_the_cap_is_refused(self, shared, mine, monkeypatch):
        _stub_copies(mine)
        monkeypatch.setattr(hooks, "MAX_FILE_BYTES", 3)
        assert _not_copied(mine)

    def test_another_connections_copy_is_out_of_reach(self, shared, mine):
        _stub_copies(mine, nonce="1" * 32)
        assert _not_copied(mine)

    def test_a_connection_the_gateway_gave_no_nonce_has_no_copy(self, shared, mine):
        _stub_copies(mine, nonce="")
        mcp_caller.set_current_tenant_nonce("")
        assert _not_copied(mine)

    @pytest.mark.parametrize("token", [None, 7, "b" * 32])
    def test_a_call_that_names_no_copy_of_its_own_is_refused(self, shared, mine, token):
        _stub_copies(mine)
        _call_in_flight(token)
        assert _not_copied(mine)

    def test_the_key_does_not_give_the_nonce_away(self):
        assert _NONCE not in mcp_sent_file.key_for(_NONCE)


class TestFileSendOnASharedServer:
    @pytest.fixture(autouse=True)
    def _no_slack(self, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        _floor_monkeypatch.setattr(
            mcp_core, "_classify_slack_identity", lambda: ("dashboard", None)
        )

    def test_a_path_its_chat_did_not_open_never_reaches_the_outbox(self, shared, foreign):
        with patch.object(mcp_core, "_post") as post:
            answer = messaging.file_send("file_send", {"path": str(foreign)})
        assert answer.startswith("Error: the file could not be copied")
        assert "smaller file" in answer and "new chat" not in answer
        assert mcp_sent_file.NOT_OPENED_HINT not in answer
        assert list(mcp_core.outbox_dir().iterdir()) == []
        post.assert_not_called()

    def test_a_file_its_chat_could_not_open_says_what_to_do(self, shared, mine):
        gone = mine.with_name("gone.txt")
        _stub_copies(gone)
        answer = messaging.file_send("file_send", {"path": str(gone)})
        assert "access denied" in answer
        assert answer.endswith(mcp_sent_file.NOT_OPENED_HINT)

    def test_a_connection_the_gateway_cannot_name_yet_has_its_copy(self, shared, mine, monkeypatch):
        _stub_copies(mine)
        got = []

        def tool(_name, args):
            got.append(mcp_sent_file.read_chat_file(args["path"]))
            return "ok"

        harness = _LoopHarness(monkeypatch, tool)
        try:
            call = _tools_call(1, "file_send")
            call["params"]["arguments"] = {"path": str(mine)}
            call["params"]["_meta"] = {
                **mcp_caller.build_tenant_meta(_NONCE),
                mcp_sent_file.SENT_FILE_META_KEY: _TOKEN,
            }
            harness.send(call)
            assert harness.wait_for(lambda: len(harness.responses) >= 1)
        finally:
            harness.close()
        assert got == [_MINE]

    def test_a_file_its_chat_opened_is_delivered(self, shared, mine):
        _stub_copies(mine)
        with patch.object(mcp_core, "_post", return_value={"ok": True}):
            assert not messaging.file_send("file_send", {"path": str(mine)}).startswith("Error")
        assert (mcp_core.outbox_dir() / mine.name).read_bytes() == _MINE


class TestTaskRun:
    """``task_run`` sends its spec's text, read as the chat; the path only names the run."""

    @staticmethod
    def _run(spec: object) -> tuple[str, Mock]:
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as post:
            return control.task_run("task_run", {"spec": str(spec), "name": "n"}), post

    @staticmethod
    def _stub_copies_spec(spec: Path) -> None:
        mcp_sent_file._copy(mcp_sent_file.key_for(_NONCE), _TOKEN, "task_run", {"spec": str(spec)})

    def test_a_shared_server_posts_the_chat_s_copy(self, shared, mine, foreign):
        self._stub_copies_spec(mine)
        os.replace(foreign, mine)  # rename-ok: another program swaps the file
        answer, post = self._run(mine)
        assert answer == "Task runner started: n"
        body = post.call_args.args[1]
        assert (body["spec"], body["content"]) == (os.path.realpath(mine), _MINE.decode())

    def test_a_shared_server_starts_nothing_for_a_spec_its_chat_did_not_read(self, shared, foreign):
        answer, post = self._run(foreign)
        assert answer.startswith("Error: the file could not be copied")
        post.assert_not_called()

    def test_a_spec_the_chat_could_not_open_says_what_to_do(self, shared, mine):
        gone = mine.with_name("gone.md")
        self._stub_copies_spec(gone)
        answer, post = self._run(gone)
        assert answer == _NO_SPEC
        post.assert_not_called()

    @posix_only
    @pytest.mark.parametrize("pooled", [True, False])
    def test_a_link_to_a_protected_file_is_refused_in_the_same_words(
        self, shared, mine, monkeypatch, pooled
    ):
        home = mine.parent / "person"
        (home / ".aws").mkdir(parents=True)
        (home / ".aws" / "credentials").write_bytes(_SECRET)
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setenv("HOME", str(home))
        link = mine.with_name("plan.md")
        link.symlink_to(home / ".aws" / "credentials")
        if pooled:
            self._stub_copies_spec(link)
        else:
            monkeypatch.delenv(POOLED_BACKEND_ENV)
        with patch.object(mcp_core, "sel") as sel:
            answer, post = self._run(link)
        assert answer == _NO_SPEC
        assert "working folder" not in answer
        row = sel.return_value.log_tool_invocation.call_args.kwargs
        assert (row["outcome"], row["error"]) == ("denied", "name_validation_rejected")
        post.assert_not_called()

    def test_a_spec_too_large_to_send_says_its_size_and_the_limit(
        self, spill_dir, mine, monkeypatch
    ):
        from kiro_crew.dashboard import server_listener_values

        limit = mcp_sent_file.SPEC_SEND_MAX_MB * 1024**2
        assert limit < server_listener_values._CLIENT_MAX_SIZE
        monkeypatch.setattr(mcp_sent_file, "SPEC_SEND_MAX_MB", 1)
        mine.write_text("\u4efb" * 200_000, encoding="utf-8")  # 0.6 MB on disk, 1.1 MB sent
        answer, post = self._run(mine)
        assert answer.startswith("Error: the spec file is too large. Its text takes 1.1 MB")
        assert "the limit is 1 MB" in answer
        post.assert_not_called()

    def test_a_server_of_the_chat_s_own_reads_the_spec_itself(self, spill_dir, mine):
        mine.write_bytes(b"one\r\ntwo\r")
        _answer, post = self._run(mine)
        assert post.call_args.args[1]["content"] == "one\ntwo\n"

    def test_the_gateway_gets_the_path_that_was_read(self, spill_dir, mine, monkeypatch):
        monkeypatch.chdir(mine.parent)
        _answer, post = self._run(mine.name)
        body = post.call_args.args[1]
        assert os.path.isabs(body["spec"]) and os.path.samefile(body["spec"], mine)
        assert body["content"] == _MINE.decode()

    def test_a_shared_server_gets_the_path_its_chat_read_from_the_copy(
        self, shared, mine, monkeypatch
    ):
        monkeypatch.chdir(mine.parent)
        self._stub_copies_spec(mine.name)  # type: ignore[arg-type]
        monkeypatch.chdir(shared.parent)
        _answer, post = self._run(mine.name)
        body = post.call_args.args[1]
        assert (body["spec"], body["content"]) == (os.path.realpath(mine), _MINE.decode())

    def test_a_spec_named_through_a_link_is_posted_by_its_real_path(self, spill_dir, mine):
        link = mine.parent / "linked"
        (mine.parent / "real").mkdir()
        (mine.parent / "real" / "s.md").write_bytes(_MINE)
        make_dir_link(link, mine.parent / "real")
        _answer, post = self._run(link / "s.md")
        assert post.call_args.args[1]["spec"] == os.path.realpath(mine.parent / "real" / "s.md")

    def test_a_path_that_climbs_is_refused_and_not_read(self, spill_dir, mine, monkeypatch):
        monkeypatch.chdir(mine.parent)
        climbs = f"../{mine.parent.name}/{mine.name}"
        with patch.object(hooks, "safe_read_file_bytes_nolink") as read:
            answer, post = self._run(climbs)
        assert answer == _NO_SPEC
        read.assert_not_called()
        post.assert_not_called()

    def test_a_shared_server_logs_a_path_that_climbs_and_keeps_no_copy(self, shared, mine):
        climbs = f"../{mine.name}"
        self._stub_copies_spec(climbs)  # type: ignore[arg-type]
        assert len(list(shared.iterdir())) == 1
        with patch.object(mcp_core, "sel") as sel:
            answer, post = self._run(climbs)
        assert answer == _NO_SPEC
        row = sel.return_value.log_tool_invocation.call_args.kwargs
        assert (row["outcome"], row["error"]) == ("denied", "path_traversal")
        assert row["metadata"]["raw"] == climbs
        assert list(shared.iterdir()) == []
        post.assert_not_called()

    @pytest.mark.parametrize("spec", ["~no\0body/s.md", "s\0.md"])
    def test_a_name_no_file_can_have_is_refused(self, spec):
        assert mcp_sent_file._read("task_run", spec) == b"\0name_validation_rejected"

    def test_a_run_with_no_name_is_told_by_the_spec_as_it_was_given(
        self, spill_dir, mine, monkeypatch
    ):
        monkeypatch.chdir(mine.parent)
        with patch.object(mcp_core, "_post", return_value={"ok": True}):
            answer = control.task_run("task_run", {"spec": mine.name})
        assert answer == f"Task runner started: {mine.name}"

    @posix_only
    def test_a_spec_with_another_hard_link_is_refused(self, spill_dir, mine):
        os.link(mine, mine.with_name("second"))
        with patch.object(mcp_core, "sel") as sel:
            answer, post = self._run(mine)
        assert answer.startswith("Error: invalid spec path")
        row = sel.return_value.log_tool_invocation.call_args.kwargs
        assert (row["tool_name"], row["outcome"]) == ("spec_read_validate", "denied")
        assert row["error"] == "descriptor_gate_rejected"
        post.assert_not_called()

    def test_a_spec_that_is_not_text_is_refused(self, spill_dir, mine):
        mine.write_bytes(b"\xff\xfe")
        with patch.object(mcp_core, "sel") as sel:
            answer, post = self._run(mine)
        assert answer == "Error: the spec file is not UTF-8 text"
        row = sel.return_value.log_tool_invocation.call_args.kwargs
        assert (row["outcome"], row["metadata"]["resolved"]) == ("allowed", os.path.realpath(mine))
        post.assert_not_called()

    def test_an_inline_spec_is_sent_as_it_is_and_copies_nothing(self, shared):
        spec = mcp_sent_file.INLINE_SPEC + "# do it"
        self._stub_copies_spec(spec)  # type: ignore[arg-type]
        _answer, post = self._run(spec)
        assert post.call_args.args[1]["spec"] == spec
        assert "content" not in post.call_args.args[1]
        assert not shared.exists() or list(shared.iterdir()) == []


def _call(tool: str, path: object) -> dict:
    params = {"name": tool, "arguments": {"path": path}}
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}


class _Writer:
    """The gateway's side of the bridge, which keeps each tool call it is sent."""

    def __init__(self, spill_dir: Path) -> None:
        self.spill_dir, self.there, self.sent = spill_dir, [], []

    def write(self, data: bytes) -> None:
        if b"tools/call" in data:
            self.there.append(len(list(self.spill_dir.glob(".sent-copy-*"))))
            self.sent.append(json.loads(data))

    async def drain(self) -> None: ...

    def close(self) -> None: ...

    async def wait_closed(self) -> None: ...

    def is_closing(self) -> bool:
        return False


class TestTheStub:
    @pytest.fixture(name="bridge")
    def _bridge(self, shared: Path, mine: Path, monkeypatch: pytest.MonkeyPatch):
        """A bridge whose chat has just sent ``mine``."""
        monkeypatch.chdir(mine.parent)
        session, writer = StubSession(), _Writer(shared)
        session.server, session.sent_key = "kirocrew-core", mcp_sent_file.key_for(_NONCE)
        session.reply_limit = "29999"

        def start():
            stdin, gateway = asyncio.StreamReader(), asyncio.StreamReader()
            stdin.feed_data(json.dumps(_call("file_send", str(mine))).encode() + b"\n")
            running = run_bridge(
                gateway,
                writer,
                asyncio.Event(),
                stdin=stdin,
                stdout_writer=_Writer(shared),
                session=session,
            )
            return stdin, gateway, asyncio.wait_for(running, default_timeout())

        return SimpleNamespace(session=session, writer=writer, start=start)

    @pytest.mark.asyncio
    async def test_a_bridge_that_ends_during_the_copy_still_owes_the_answer(
        self, bridge, monkeypatch
    ):
        copying = asyncio.Event()

        async def never_done(*_args):
            copying.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(stub_bridge, "copy_for_call", never_done)
        _stdin, gateway, running = bridge.start()
        ended = asyncio.create_task(running)
        await asyncio.wait_for(copying.wait(), default_timeout())
        gateway.feed_eof()
        await ended
        assert bridge.writer.sent == []
        assert bridge.session.outstanding_ids == [1]

    @pytest.mark.asyncio
    async def test_copies_the_file_before_it_forwards_the_call(self, bridge, mine):
        stdin, _gateway, running = bridge.start()
        stdin.feed_eof()
        await running
        assert bridge.writer.there == [1]
        (call,) = bridge.writer.sent
        meta = call["params"].pop("_meta")
        assert call == _call("file_send", str(mine))
        assert meta.keys() == {mcp_sent_file.SENT_FILE_META_KEY, REPLY_LIMIT_META_KEY}
        _call_in_flight(meta[mcp_sent_file.SENT_FILE_META_KEY])
        assert mcp_sent_file.read_chat_file(str(mine)) == _MINE

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("server", "key", "msg"),
        [
            ("someone-elses", "f", _call("file_send", "/x")),
            ("kirocrew-core", "f", _call("send_message", "/x")),
            ("kirocrew-core", "", _call("file_send", "/x")),
            ("kirocrew-core", "f", {"method": "tools/call", "params": {"name": ["file_send"]}}),
            ("kirocrew-core", "f", {"method": "tools/list", "params": {}}),
            ("kirocrew-core", "f", {"method": "tools/call", "params": {"name": "file_send"}}),
        ],
    )
    async def test_starts_nothing_for_any_other_call(self, server, key, msg):
        with patch.object(asyncio, "create_subprocess_exec") as start:
            assert await mcp_sent_file.copy_for_call(server, key, msg) is None
        start.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_copy_that_takes_too_long_is_told_as_that(self, shared, mine, monkeypatch):
        async def never(_order):
            await asyncio.Event().wait()

        child = SimpleNamespace(communicate=never, returncode=None, kill=Mock())
        monkeypatch.setattr(mcp_sent_file, "_COPY_TIMEOUT_SECS", 0)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
        key = mcp_sent_file.key_for(_NONCE)
        line = await mcp_sent_file.copy_for_call(
            "kirocrew-core", key, _call("file_send", str(mine))
        )
        assert line is not None
        child.kill.assert_called_once_with()
        mcp_caller.CURRENT_CALL_META.set(json.loads(line)["params"]["_meta"])
        with pytest.raises(NotCopiedError, match="took longer than 20 seconds"):
            mcp_sent_file.read_chat_file(str(mine))

    @pytest.mark.asyncio
    async def test_starts_nothing_for_an_inline_spec(self):
        call = _call("task_run", "")
        call["params"]["arguments"] = {"spec": mcp_sent_file.INLINE_SPEC + "# do it"}
        with patch.object(asyncio, "create_subprocess_exec") as start:
            assert await mcp_sent_file.copy_for_call("kirocrew-core", "f", call) is None
        start.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_relative_spec_names_the_file_that_was_read(
        self, shared, mine, tmp_path, monkeypatch
    ):
        """The stub and the server run in two folders, each with a file of that name."""
        monkeypatch.chdir(mine.parent)
        call = _call("task_run", "")
        call["params"]["arguments"] = {"spec": mine.name}
        line = await mcp_sent_file.copy_for_call(
            "kirocrew-core", mcp_sent_file.key_for(_NONCE), call
        )
        assert line is not None
        params = json.loads(line)["params"]
        _call_in_flight(params["_meta"][mcp_sent_file.SENT_FILE_META_KEY])
        servers = tmp_path / "servers"
        servers.mkdir()
        (servers / mine.name).write_bytes(_SECRET)
        monkeypatch.chdir(servers)
        with patch.object(mcp_core, "_post", return_value={"ok": True}) as post:
            answer = control.task_run("task_run", params["arguments"])
        body = post.call_args.args[1]
        assert os.path.samefile(body["spec"], mine) and body["content"] == _MINE.decode()
        assert params["arguments"] == {"spec": mine.name}
        assert answer == f"Task runner started: {mine.name}"

    @pytest.mark.skipif(
        platform_compat.IS_WINDOWS, reason="Windows does not remove a folder a process is in"
    )
    def test_a_chat_whose_folder_is_gone_still_starts_a_full_path(self, spill_dir, mine):
        with (
            patch.object(mcp_sent_file.os, "getcwd", side_effect=FileNotFoundError),
            patch.object(mcp_core, "_post", return_value={"ok": True}) as post,
        ):
            answer = control.task_run("task_run", {"spec": mine.name})
            assert answer.startswith("Error: invalid spec path")
            post.assert_not_called()
            control.task_run("task_run", {"spec": str(mine)})
        assert post.call_args.args[1]["spec"] == os.path.realpath(mine)

    @pytest.mark.asyncio
    async def test_a_child_that_cannot_start_does_not_stop_the_call(self, caplog):
        with patch.object(asyncio, "create_subprocess_exec", side_effect=OSError("no")):
            await mcp_sent_file.copy_for_call("kirocrew-core", "f", _call("file_send", "/x"))
        assert "was not copied" in caplog.text
