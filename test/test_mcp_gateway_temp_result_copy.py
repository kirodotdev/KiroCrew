"""A file a server names inside its own temp folder is copied where the chat can read it."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.mcp_gateway import backend_routing, spill
from kiro_crew.mcp_gateway import temp_result_copy as copy

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX links, FIFOs and paths")


@pytest.fixture(autouse=True)
def _free_disk_space(_floor_monkeypatch):
    _floor_monkeypatch.setattr(copy._Dest, "free_bytes", lambda self: 1024**4)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def temp_dir(home) -> Path:
    path = home / "run" / "t" / "abcd1234"
    path.mkdir(parents=True)
    return path


def _line(*items: dict, msg_id: int = 3) -> bytes:
    msg = {"jsonrpc": "2.0", "id": msg_id, "result": {"content": list(items)}}
    return json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _content(line: bytes) -> list:
    return json.loads(line)["result"]["content"]


def _copies(home: Path) -> list[Path]:
    spill_dir = home / spill._SPILL_DIR_NAME
    return sorted(spill_dir.iterdir()) if spill_dir.exists() else []


def _run(line: bytes, temp_dir: Path) -> bytes:
    return copy.copy_named_temp_files(line, temp_dir, "browser")


class TestCopied:
    def test_a_named_file_is_copied_and_the_path_rewritten(self, home, temp_dir):
        (temp_dir / "snap.txt").write_text("uid=1_2 button", encoding="utf-8")
        out = _run(_line(_text(f"Saved the snapshot to {temp_dir}/snap.txt")), temp_dir)

        (copied,) = _copies(home)
        assert copied.read_text(encoding="utf-8") == "uid=1_2 button"
        assert _content(out) == [_text(f"Saved the snapshot to {copied}")]
        assert copied.name.startswith("browser-copy-") and copied.name.endswith("-snap.txt")
        if sys.platform != "win32":
            assert stat.S_IMODE(copied.stat().st_mode) == 0o600

    def test_a_sentence_dot_after_the_path_is_kept(self, home, temp_dir):
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        out = _run(_line(_text(f"saved to {temp_dir}/a.md.")), temp_dir)
        (copied,) = _copies(home)
        assert _content(out)[0]["text"] == f"saved to {copied}."

    def test_a_nested_file_and_a_json_string_in_the_text(self, home, temp_dir):
        (temp_dir / "doc-1").mkdir()
        (temp_dir / "doc-1" / "notes.md").write_text("notes", encoding="utf-8")
        text = json.dumps({"filePath": f"{temp_dir}/doc-1/notes.md", "ok": True})
        out = _run(_line(_text(text)), temp_dir)
        (copied,) = _copies(home)
        assert json.loads(_content(out)[0]["text"]) == {"filePath": str(copied), "ok": True}

    def test_file_uris_in_text_resource_link_and_resource(self, home, temp_dir):
        (temp_dir / "shot.png").write_bytes(b"\x89PNG")
        uri = (temp_dir / "shot.png").as_uri()
        out = _run(
            _line(
                _text(f"see {uri}"),
                {"type": "resource_link", "uri": uri, "name": "shot"},
                {"type": "resource", "resource": {"uri": uri, "mimeType": "image/png"}},
            ),
            temp_dir,
        )
        (copied,) = _copies(home)  # one path named three times: one copy
        text, link, resource = _content(out)
        assert text["text"] == f"see {copied.as_uri()}"
        assert link["uri"] == copied.as_uri() and link["name"] == "shot"
        assert resource["resource"] == {"uri": copied.as_uri(), "mimeType": "image/png"}

    @posix_only
    def test_a_named_folder_copies_its_plain_files_one_level(self, home, temp_dir, tmp_path):
        folder = temp_dir / "quick-mcp-doc-x"
        folder.mkdir()
        (folder / "notes.md").write_text("n", encoding="utf-8")
        (folder / "b.csv").write_text("1,2", encoding="utf-8")
        (folder / "sub").mkdir()
        outside = tmp_path / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        os.symlink(outside, folder / "link.txt")

        out = _run(_line(_text(f"downloaded to {folder}/")), temp_dir)

        (copied,) = _copies(home)
        assert sorted(p.name for p in copied.iterdir()) == ["b.csv", "notes.md"]
        first, note = _content(out)
        assert first["text"] == f"downloaded to {copied}/"
        assert "2 entries that are not plain files" in note["text"]

    def test_a_folder_with_names_in_any_script_copies_every_file(self, home, temp_dir):
        folder = temp_dir / "doc"
        folder.mkdir()
        for name, body in (("报告.md", "a"), ("数据.md", "b"), ("a b.md", "c"), ("a_b.md", "d")):
            (folder / name).write_text(body, encoding="utf-8")
        long_name = "长" * 80 + ".md"  # 243 bytes: the copy keeps its last 120
        (folder / long_name).write_text("e", encoding="utf-8")

        out = _run(_line(_text(f"downloaded to {folder}")), temp_dir)

        (copied,) = _copies(home)
        names = {p.name for p in copied.iterdir()}
        assert {"报告.md", "数据.md"} <= names and len(names) == 5
        assert sorted(p.read_text(encoding="utf-8") for p in copied.iterdir()) == list("abcde")
        assert all(len(n.encode("utf-8")) <= 120 for n in names)
        assert len(_content(out)) == 1  # no failure note

    def test_a_full_disk_keeps_the_result_and_says_why(self, home, temp_dir, monkeypatch):
        (temp_dir / "big.txt").write_text("x", encoding="utf-8")

        def full(fd, size, dest, name):
            os.close(fd)
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(copy, "_copy_fd", full)
        text = f"saved to {temp_dir}/big.txt"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text)
        assert note["text"] == (
            "[Kiro Crew: big.txt stays in the server's temp folder, which file tools cannot "
            "open: the copy failed (No space left on device). Call the tool again.]"
        )
        assert _copies(home) == []

    def test_a_copy_that_would_eat_the_disk_reserve_is_not_made(self, home, temp_dir, monkeypatch):
        # A sparse file costs the server nothing and the copy its full size.
        with open(temp_dir / "sparse.bin", "wb") as handle:
            handle.truncate(10 * 1024**2)
        monkeypatch.setattr(copy, "_DISK_RESERVE_BYTES", 0)
        monkeypatch.setattr(copy._Dest, "free_bytes", lambda self: 1024**2)
        text = f"saved to {temp_dir}/sparse.bin"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text)
        assert note["text"] == (
            "[Kiro Crew: sparse.bin stays in the server's temp folder, which file tools "
            "cannot open: a copy would leave less than 1 GiB of free disk. Free some space, "
            "then call the tool again.]"
        )
        assert _copies(home) == []

    @pytest.mark.parametrize("omitted", [("z.bin",), ("0.bin", "z.bin")])
    def test_a_folder_keeps_files_that_fit_the_disk_reserve(
        self, home, temp_dir, monkeypatch, omitted
    ):
        folder = temp_dir / "doc"
        folder.mkdir()
        (folder / "a.txt").write_bytes(b"a")
        for name in omitted:
            (folder / name).write_bytes(b"zz")
        monkeypatch.setattr(copy._Dest, "free_bytes", lambda self: copy._DISK_RESERVE_BYTES + 1)

        out = _run(_line(_text(f"saved to {folder}")), temp_dir)

        (copied,) = _copies(home)
        assert [p.name for p in copied.iterdir()] == ["a.txt"]
        assert (copied / "a.txt").read_bytes() == b"a"
        verb, pronoun = ("stays", "it") if len(omitted) == 1 else ("stay", "them")
        assert _content(out) == [
            _text(f"saved to {copied}"),
            _text(
                f"[Kiro Crew: {', '.join(omitted)} {verb} in the server's temp folder, "
                f"which file tools cannot open: copying {pronoun} would leave less than "
                "1 GiB of free disk. Free some space, then call the tool again.]"
            ),
        ]

    def test_a_folder_with_no_files_that_fit_keeps_the_original_path(
        self, home, temp_dir, monkeypatch
    ):
        folder = temp_dir / "doc"
        folder.mkdir()
        for name in ("a.txt", "z.bin"):
            (folder / name).write_bytes(b"zz")
        monkeypatch.setattr(copy._Dest, "free_bytes", lambda self: copy._DISK_RESERVE_BYTES)
        text = f"saved to {folder}"

        out = _run(_line(_text(text)), temp_dir)

        assert _copies(home) == []
        assert _content(out) == [
            _text(text),
            _text(
                "[Kiro Crew: doc stays in the server's temp folder, which file tools "
                "cannot open: a copy would leave less than 1 GiB of free disk. Free some "
                "space, then call the tool again.]"
            ),
        ]

    def test_a_file_that_grows_after_the_check_is_copied_as_it_was(
        self, home, temp_dir, monkeypatch
    ):
        path = temp_dir / "grow.txt"
        path.write_bytes(b"first")
        check = copy._check_regular

        def check_then_grow(info):
            check(info)
            with open(path, "ab") as handle:
                handle.write(b"x" * 4096)

        monkeypatch.setattr(copy, "_check_regular", check_then_grow)
        _run(_line(_text(f"saved to {path}")), temp_dir)
        (copied,) = _copies(home)
        assert copied.read_bytes() == b"first"


class TestResourceUris:
    @pytest.mark.parametrize("kind", ["resource_link", "resource"])
    def test_encoded_space_is_copied(self, home, temp_dir, kind):
        source = temp_dir / "Quarterly report.pdf"
        source.write_bytes(b"quarterly report")
        uri = source.as_uri()
        assert "Quarterly%20report.pdf" in uri
        item = {"type": kind, "uri": uri}
        if kind == "resource":
            item = {"type": kind, "resource": {"uri": uri}}

        out = _run(_line(item), temp_dir)

        (copied,) = _copies(home)
        assert copied.read_bytes() == b"quarterly report"
        expected = {"type": kind, "uri": copied.as_uri()}
        if kind == "resource":
            expected = {"type": kind, "resource": {"uri": copied.as_uri()}}
        assert _content(out) == [expected]

    @pytest.mark.parametrize("kind", ["resource_link", "resource"])
    @pytest.mark.parametrize("escape", ["encoded_parent", "sibling_prefix"])
    def test_outside_uri_is_unchanged(self, home, temp_dir, kind, escape):
        sibling = temp_dir.with_name(temp_dir.name + "x")
        sibling.mkdir()
        (sibling / "a.txt").write_text("outside", encoding="utf-8")
        if escape == "encoded_parent":
            uri = f"{temp_dir.as_uri()}/%2e%2e/{sibling.name}/a.txt"
        else:
            uri = (sibling / "a.txt").as_uri()
        item = {"type": kind, "uri": uri}
        if kind == "resource":
            item = {"type": kind, "resource": {"uri": uri}}
        line = _line(item)

        assert _run(line, temp_dir) == line
        assert _copies(home) == []


@posix_only
class TestRefused:
    """Each case would copy a file the server could not name as its own if its guard went."""

    def _assert_kept(self, home, temp_dir, path: str) -> None:
        line = _line(_text(f"saved to {path}"))
        assert _run(line, temp_dir) == line
        assert [p for p in _copies(home) if p.is_file() or p.is_dir()] == []

    def _secret(self, tmp_path) -> Path:
        secret = tmp_path / "id_rsa"
        secret.write_text("PRIVATE KEY", encoding="utf-8")
        return secret

    def test_a_link_to_a_file_outside(self, home, temp_dir, tmp_path):
        os.symlink(self._secret(tmp_path), temp_dir / "out.txt")
        self._assert_kept(home, temp_dir, f"{temp_dir}/out.txt")

    def test_a_linked_folder_on_the_way(self, home, temp_dir, tmp_path):
        self._secret(tmp_path)
        os.symlink(tmp_path, temp_dir / "sub")
        self._assert_kept(home, temp_dir, f"{temp_dir}/sub/id_rsa")

    def test_a_hard_link_to_a_file_outside(self, home, temp_dir, tmp_path):
        os.link(self._secret(tmp_path), temp_dir / "hard.txt")
        self._assert_kept(home, temp_dir, f"{temp_dir}/hard.txt")

    def test_a_fifo_does_not_hang(self, home, temp_dir):
        os.mkfifo(temp_dir / "pipe")
        self._assert_kept(home, temp_dir, f"{temp_dir}/pipe")

    def test_a_dot_dot_step_into_another_backend(self, home, temp_dir):
        other = temp_dir.parent / "ffff0000"
        other.mkdir()
        (other / "theirs.txt").write_text("other chat", encoding="utf-8")
        self._assert_kept(home, temp_dir, f"{temp_dir}/../ffff0000/theirs.txt")

    def test_another_backends_folder_by_its_own_name(self, home, temp_dir):
        other = temp_dir.parent / "ffff0000"
        other.mkdir()
        (other / "theirs.txt").write_text("other chat", encoding="utf-8")
        self._assert_kept(home, temp_dir, f"{other}/theirs.txt")

    def test_a_file_in_run_itself(self, home, temp_dir):
        secret = home / "run" / "gateway-7776.secret"
        secret.write_text("token", encoding="utf-8")
        self._assert_kept(home, temp_dir, f"{temp_dir}/../../gateway-7776.secret")
        self._assert_kept(home, temp_dir, str(secret))

    def test_the_temp_folder_itself(self, home, temp_dir):
        (temp_dir / ".owner").write_text("1", encoding="utf-8")
        self._assert_kept(home, temp_dir, f"{temp_dir}/")
        self._assert_kept(home, temp_dir, str(temp_dir))

    def test_a_file_that_is_gone(self, home, temp_dir):
        self._assert_kept(home, temp_dir, f"{temp_dir}/never.txt")

    def test_a_linked_spill_folder(self, home, temp_dir, tmp_path):
        (temp_dir / "a.txt").write_text("x", encoding="utf-8")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        home.mkdir(exist_ok=True)
        os.symlink(elsewhere, home / spill._SPILL_DIR_NAME)
        line = _line(_text(f"saved to {temp_dir}/a.txt"))
        assert _run(line, temp_dir) == line
        assert list(elsewhere.iterdir()) == []

    @pytest.mark.parametrize("named", ["a.json", "folder"])
    def test_the_copy_writes_only_through_its_no_follow_handle(
        self, home, temp_dir, tmp_path, monkeypatch, named
    ):
        # The path-level link check is made to read "plain folder", so only the
        # handle decides where the copy is written.
        (temp_dir / "a.json").write_text("{}", encoding="utf-8")
        (temp_dir / "folder").mkdir()
        (temp_dir / "folder" / "b.json").write_text("{}", encoding="utf-8")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        home.mkdir(exist_ok=True)
        os.symlink(elsewhere, home / spill._SPILL_DIR_NAME)
        monkeypatch.setattr(copy.platform_compat, "is_link_or_junction", lambda path: False)
        line = _line(_text(f"saved to {temp_dir}/{named}"))
        assert _run(line, temp_dir) == line
        assert list(elsewhere.iterdir()) == []

    def test_the_copied_folder_cleanup_removes_only_through_its_handle(
        self, home, tmp_path, monkeypatch
    ):
        elsewhere = tmp_path / "elsewhere"
        old = elsewhere / "x-copy-00000000-doc"
        old.mkdir(parents=True)
        day_ago = time.time() - 2 * 24 * 3600
        os.utime(old, (day_ago, day_ago))
        home.mkdir(exist_ok=True)
        os.symlink(elsewhere, home / spill._SPILL_DIR_NAME)
        monkeypatch.setattr(copy.platform_compat, "is_link_or_junction", lambda path: False)
        copy.cleanup_old_copy_folders(24 * 3600, time.time())
        assert old.exists()


class TestLeftAlone:
    def test_the_probe_needs_this_backends_own_folder_name(self, temp_dir):
        assert copy.line_may_name_temp(_line(_text(f"{temp_dir}/x")), temp_dir)
        assert not copy.line_may_name_temp(_line(_text("/tmp/x")), temp_dir)
        # A server that declared its own TMPDIR has none: nothing is copied.
        assert not copy.line_may_name_temp(_line(_text(f"{temp_dir}/x")), None)

    def test_a_request_and_a_non_result_are_returned_as_is(self, temp_dir):
        (temp_dir / "x").write_text("x", encoding="utf-8")
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "m", "params": {}}).encode()
        assert _run(request, temp_dir) is request
        error = json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"message": f"{temp_dir}/x"}})
        assert _run(error.encode(), temp_dir) == error.encode()

    @pytest.mark.skipif(sys.platform == "win32", reason="a backslash is a separator there")
    def test_a_backslash_name_on_posix_is_not_a_path(self, home, temp_dir):
        (temp_dir / "a.txt").write_text("x", encoding="utf-8")
        line = _line(_text(f"saved to {temp_dir}\\a.txt"))
        assert _run(line, temp_dir) == line


@posix_only
class TestPathFallback:
    """The path-joined branch Windows takes (no ``dir_fd`` there), run here on POSIX."""

    @pytest.fixture(autouse=True)
    def _path_branch(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(copy, "_WINDOWS", True)

    def test_a_sentence_dot_after_the_path_is_kept_without_a_failure_note(self, home, temp_dir):
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        out = _run(_line(_text(f"saved to {temp_dir}/a.md.")), temp_dir)

        (copied,) = _copies(home)
        assert copied.read_text(encoding="utf-8") == "x"
        assert _content(out) == [_text(f"saved to {copied}.")]

    def test_a_file_and_a_folder_are_copied(self, home, temp_dir):
        (temp_dir / "a.txt").write_text("a", encoding="utf-8")
        (temp_dir / "doc").mkdir()
        (temp_dir / "doc" / "n.md").write_text("n", encoding="utf-8")
        (temp_dir / "doc" / "sub").mkdir()
        out = _run(_line(_text(f"saved to {temp_dir}/a.txt and {temp_dir}/doc")), temp_dir)
        file_copy, folder_copy = sorted(_copies(home), key=lambda p: p.is_dir())
        assert file_copy.read_text(encoding="utf-8") == "a"
        assert [p.name for p in folder_copy.iterdir()] == ["n.md"]
        text, note = _content(out)
        assert text["text"] == f"saved to {file_copy} and {folder_copy}"
        assert note["text"] == (
            "[Kiro Crew: copied the files of doc so you can read them. 1 entry that is not "
            "a plain file (a subfolder or a link) was left out.]"
        )

    def test_a_link_on_the_way_and_outside_paths_are_refused(self, home, temp_dir, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("s", encoding="utf-8")
        os.symlink(outside, temp_dir / "sub")
        for named in (f"{temp_dir}/sub/secret.txt", f"{temp_dir}/sub"):
            line = _line(_text(f"saved to {named}"))
            assert _run(line, temp_dir) == line
        assert _copies(home) == []

    def test_a_linked_spill_folder_is_refused(self, home, temp_dir, tmp_path):
        (temp_dir / "a.txt").write_text("x", encoding="utf-8")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        home.mkdir(exist_ok=True)
        os.symlink(elsewhere, home / spill._SPILL_DIR_NAME)
        line = _line(_text(f"saved to {temp_dir}/a.txt"))
        assert _run(line, temp_dir) == line
        assert list(elsewhere.iterdir()) == []

    @pytest.fixture
    def folders_refuse_open(self, temp_dir, _floor_monkeypatch):
        """Opening a folder fails with EACCES, as ``os.open`` does on Windows."""
        real_open = os.open

        def fake_open(path, flags, *args, **kwargs):
            if (
                kwargs.get("dir_fd") is None
                and Path(path).is_dir()
                and temp_dir in Path(path).parents
            ):
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_open(path, flags, *args, **kwargs)

        _floor_monkeypatch.setattr(copy.os, "open", fake_open)

    def test_a_final_dot_is_never_part_of_the_name(self, home, temp_dir):
        # Windows cannot hold ``a.md.`` (it opens ``a.md``); the dot stays text.
        (temp_dir / "a.md.").write_text("dotted", encoding="utf-8")
        (temp_dir / "a.md").write_text("plain", encoding="utf-8")
        out = _run(_line(_text(f"saved to {temp_dir}/a.md.")), temp_dir)
        (copied,) = _copies(home)
        assert copied.read_text(encoding="utf-8") == "plain"
        assert _content(out) == [_text(f"saved to {copied}.")]

    def test_files_and_a_subfolder_leave_the_subfolder_out(
        self, home, temp_dir, folders_refuse_open
    ):
        (temp_dir / "doc" / "sub").mkdir(parents=True)
        (temp_dir / "doc" / "a.md").write_text("a", encoding="utf-8")
        out = _content(_run(_line(_text(f"saved to {temp_dir}/doc")), temp_dir))
        (copied,) = _copies(home)
        assert [p.name for p in copied.iterdir()] == ["a.md"]
        assert out == [
            _text(f"saved to {copied}"),
            _text(
                "[Kiro Crew: copied the files of doc so you can read them. 1 entry that is "
                "not a plain file (a subfolder or a link) was left out.]"
            ),
        ]

    def test_only_subfolders_say_none_is_a_plain_file(self, home, temp_dir, folders_refuse_open):
        (temp_dir / "doc" / "a").mkdir(parents=True)
        (temp_dir / "doc" / "b").mkdir()
        text = f"saved to {temp_dir}/doc"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text)
        assert "none of its 2 entries is a plain file" in note["text"]
        assert _copies(home) == []

    def test_a_linked_child_is_left_out(self, home, temp_dir, tmp_path, folders_refuse_open):
        (tmp_path / "outside").mkdir()
        (tmp_path / "outside.md").write_text("s", encoding="utf-8")
        (temp_dir / "doc").mkdir()
        (temp_dir / "doc" / "a.md").write_text("a", encoding="utf-8")
        os.symlink(tmp_path / "outside", temp_dir / "doc" / "dirlink")
        os.symlink(tmp_path / "outside.md", temp_dir / "doc" / "filelink.md")
        out = _content(_run(_line(_text(f"saved to {temp_dir}/doc")), temp_dir))
        (copied,) = _copies(home)
        assert [p.name for p in copied.iterdir()] == ["a.md"]
        assert "2 entries that are not plain files" in out[1]["text"]

    def test_the_copied_folder_cleanup(self, home):
        spill_dir = home / spill._SPILL_DIR_NAME
        old = spill_dir / "browser-copy-00000000-doc"
        fresh = spill_dir / "browser-copy-11111111-doc"
        for folder in (old, fresh):
            folder.mkdir(parents=True)
        day_ago = time.time() - 2 * 24 * 3600
        os.utime(old, (day_ago, day_ago))
        assert copy.cleanup_spill_copy_folders() == 1
        assert not old.exists() and fresh.exists()


@posix_only
def test_a_spill_folder_owned_by_another_account_is_refused(home, temp_dir, monkeypatch):
    (temp_dir / "a.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(copy.platform_compat, "effective_uid", lambda: -1)
    line = _line(_text(f"saved to {temp_dir}/a.txt"))
    assert _run(line, temp_dir) == line
    assert [p for p in _copies(home)] == []


@posix_only
class TestPathFormsAndNotes:
    """Each case: a file that should be copied is, and a note appears only when it is true."""

    def test_a_probe_of_one_spelling_adds_no_note(self, home, temp_dir, monkeypatch):
        # Win32 refuses a name ending in ":" with EINVAL; the stripped name then copies.
        monkeypatch.setattr(copy, "_WINDOWS", True)
        real_open = os.open

        def win32_open(path, flags, *args, **kwargs):
            if str(path).endswith(":"):
                raise OSError(errno.EINVAL, "Invalid argument")
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(copy.os, "open", win32_open)
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        out = _run(_line(_text(f"Saved to {temp_dir}/a.md: 3 rows")), temp_dir)
        (copied,) = _copies(home)
        assert _content(out) == [_text(f"Saved to {copied}: 3 rows")]

    def test_a_destination_that_fails_says_so(self, home, temp_dir, monkeypatch):
        def gone(self, name):
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")

        monkeypatch.setattr(copy._Dest, "create", gone)
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        text = f"saved to {temp_dir}/a.md"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text) and "the copy failed" in note["text"]

    @pytest.mark.parametrize(
        "before, after", [("文件已保存到 ", "。"), ("saved to “", "”"), ("see ", ":12")]
    )
    def test_punctuation_or_a_line_number_after_the_path(self, home, temp_dir, before, after):
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        out = _run(_line(_text(f"{before}{temp_dir}/a.md{after}")), temp_dir)
        (copied,) = _copies(home)
        assert _content(out) == [_text(f"{before}{copied}{after}")]

    def test_a_file_uri_in_text_with_an_escaped_name(self, home, temp_dir):
        (temp_dir / "my file.md").write_text("x", encoding="utf-8")
        out = _run(_line(_text(f"see {(temp_dir / 'my file.md').as_uri()}")), temp_dir)
        (copied,) = _copies(home)
        assert copied.read_text(encoding="utf-8") == "x"
        assert _content(out) == [_text(f"see {copied.as_uri()}")]

    def test_one_failed_file_keeps_the_rest_of_its_folder(self, home, temp_dir, monkeypatch):
        folder = temp_dir / "doc"
        folder.mkdir()
        for name in ("1.md", "2.md"):
            (folder / name).write_text(name, encoding="utf-8")
        real = copy._copy_fd

        def locked(fd, size, dest, name):
            if name == "2.md":
                os.close(fd)
                raise PermissionError(errno.EACCES, "Permission denied")
            return real(fd, size, dest, name)

        monkeypatch.setattr(copy, "_copy_fd", locked)
        out = _run(_line(_text(f"saved to {folder}")), temp_dir)
        (copied,) = _copies(home)
        assert [p.name for p in copied.iterdir()] == ["1.md"]
        first, note = _content(out)
        assert first == _text(f"saved to {copied}")
        assert note["text"] == (
            "[Kiro Crew: 2.md stays in the server's temp folder, which file tools cannot open: "
            "the copy failed (Permission denied). Call the tool again.]"
        )

    def test_two_failed_files_are_named_with_stay(self, home, temp_dir, monkeypatch):
        folder = temp_dir / "doc"
        folder.mkdir()
        for name in ("1.md", "2.md", "3.md"):
            (folder / name).write_text(name, encoding="utf-8")
        real = copy._copy_fd

        def locked(fd, size, dest, name):
            if name != "1.md":
                os.close(fd)
                raise PermissionError(errno.EACCES, "Permission denied")
            return real(fd, size, dest, name)

        monkeypatch.setattr(copy, "_copy_fd", locked)
        _first, note = _content(_run(_line(_text(f"saved to {folder}")), temp_dir))
        assert note["text"] == (
            "[Kiro Crew: 2.md, 3.md stay in the server's temp folder, which file tools cannot "
            "open: the copy failed (Permission denied). Call the tool again.]"
        )

    def test_a_folder_of_only_subfolders_keeps_its_path_and_says_why(self, home, temp_dir):
        (temp_dir / "doc" / "sub").mkdir(parents=True)
        text = f"saved to {temp_dir}/doc"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text) and _copies(home) == []
        assert note["text"] == (
            "[Kiro Crew: doc stays in the server's temp folder, which file tools cannot open: "
            "none of its 1 entry is a plain file, and only plain files are copied. To read it, "
            "set TMPDIR, TMP and TEMP in this server's env to a folder outside the data home, "
            "then call the tool again.]"
        )

    def test_a_file_gone_since_the_listing_is_skipped_quietly(self, home, temp_dir, monkeypatch):
        folder = temp_dir / "doc"
        folder.mkdir()
        for name in ("a.md", "gone.md"):
            (folder / name).write_text(name, encoding="utf-8")
        real_open = os.open

        def vanished(path, flags, *args, **kwargs):
            if path == "gone.md":
                raise FileNotFoundError(errno.ENOENT, "No such file or directory")
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(copy.os, "open", vanished)
        out = _run(_line(_text(f"saved to {folder}")), temp_dir)
        (copied,) = _copies(home)
        assert _content(out) == [_text(f"saved to {copied}")]

    def test_a_longer_path_that_only_contains_the_folder_is_left_alone(self, home, temp_dir):
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        line = _line(_text(f"copy at /backup{temp_dir}/a.md"))
        assert _run(line, temp_dir) == line
        assert _copies(home) == []

    def test_a_bad_name_or_uri_refuses_only_itself(self, home, temp_dir):
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        out = _run(
            _line(
                _text(f"a: {temp_dir}/a.md and b: {temp_dir}/b\x00.md"),
                {"type": "resource_link", "uri": "file://[x/a.md"},
            ),
            temp_dir,
        )
        (copied,) = _copies(home)
        text, link = _content(out)
        assert text == _text(f"a: {copied} and b: {temp_dir}/b\x00.md")
        assert link == {"type": "resource_link", "uri": "file://[x/a.md"}

    def test_a_windows_uri_with_the_drive_read_as_host(self, monkeypatch):
        monkeypatch.setattr(copy, "_WINDOWS", True)
        asked: list[list[str]] = []

        class Stub:
            temp_dir = Path("C:/srv/run/t/abcd1234")

            def full(self, parts):
                return False

            def copy(self, parts):
                asked.append(parts)
                return "/copied/a.md"

        uri = copy._rewrite_uri("file://C:/srv/run/t/abcd1234/a.md", None, Stub())
        assert asked == [["a.md"]] and uri == Path("/copied/a.md").as_uri()


_RESERVE_NOTE = (
    "[Kiro Crew: {name} stays in the server's temp folder, which file tools cannot open: "
    "a copy would leave less than 1 GiB of free disk. Free some space, then call the tool "
    "again.]"
)


def _too_big_note(name: str) -> str:
    return (
        f"[Kiro Crew: {name} stays in the server's temp folder, which file tools cannot open: "
        "it is larger than 256 MiB, the most one copy takes. To read it, set TMPDIR, TMP and "
        "TEMP in this server's env to a folder outside the data home, then call the tool "
        "again.]"
    )


class TestANoteIsNeverLost:
    """A refused copy keeps its note, whatever the file is named."""

    @pytest.fixture(autouse=True)
    def _no_room(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(copy._Dest, "free_bytes", lambda self: copy._DISK_RESERVE_BYTES)

    @pytest.mark.parametrize("name", ["my%20file.md", "100%.txt", "notes_"])
    def test_under_the_reserve(self, home, temp_dir, name):
        (temp_dir / name).write_text("x", encoding="utf-8")
        text = f"saved to {temp_dir}/{name}"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text)
        assert note == _text(_RESERVE_NOTE.format(name=name))
        assert _copies(home) == []

    def test_a_percent_name_that_fits_copies(self, home, temp_dir, _floor_monkeypatch):
        _floor_monkeypatch.setattr(copy._Dest, "free_bytes", lambda self: 1024**4)
        (temp_dir / "100%.txt").write_text("x", encoding="utf-8")
        out = _run(_line(_text(f"saved to {temp_dir}/100%.txt")), temp_dir)
        (copied,) = _copies(home)
        assert _content(out) == [_text(f"saved to {copied}")]

    def test_a_decoded_name_that_exists_copies_that_file(self, home, temp_dir, _floor_monkeypatch):
        _floor_monkeypatch.setattr(copy._Dest, "free_bytes", lambda self: 1024**4)
        (temp_dir / "my file.md").write_text("decoded", encoding="utf-8")
        out = _run(_line(_text(f"saved to {temp_dir}/my%20file.md")), temp_dir)
        (copied,) = _copies(home)
        assert copied.read_text(encoding="utf-8") == "decoded"
        assert len(_content(out)) == 1


def test_the_caps_are_the_ones_the_notes_name():
    assert copy._MAX_FILE_BYTES == 256 * 1024**2
    assert copy._MAX_FOLDER_ENTRIES == 500


class TestOneCopyIsBounded:
    @pytest.fixture(autouse=True)
    def _small_cap(self, _floor_monkeypatch):
        # A small stand-in, so no test writes 256 MiB; the notes name the real cap.
        _floor_monkeypatch.setattr(copy, "_MAX_FILE_BYTES", 4096)

    def _sparse(self, path: Path, size: int) -> None:
        with open(path, "wb") as handle:
            handle.truncate(size)

    def test_a_file_of_exactly_the_cap_is_copied(self, home, temp_dir):
        self._sparse(temp_dir / "big.bin", copy._MAX_FILE_BYTES)
        out = _run(_line(_text(f"saved to {temp_dir}/big.bin")), temp_dir)
        (copied,) = _copies(home)
        assert copied.stat().st_size == copy._MAX_FILE_BYTES
        assert _content(out) == [_text(f"saved to {copied}")]

    def test_one_byte_over_the_cap_keeps_the_path_and_says_why(self, home, temp_dir):
        self._sparse(temp_dir / "big.bin", copy._MAX_FILE_BYTES + 1)
        text = f"saved to {temp_dir}/big.bin"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text) and note == _text(_too_big_note("big.bin"))
        assert _copies(home) == []

    @pytest.mark.parametrize("kind", ["resource_link", "resource"])
    def test_a_uri_item_over_the_cap(self, home, temp_dir, kind):
        self._sparse(temp_dir / "big.bin", copy._MAX_FILE_BYTES + 1)
        uri = (temp_dir / "big.bin").as_uri()
        item = {"type": kind, "uri": uri}
        if kind == "resource":
            item = {"type": kind, "resource": {"uri": uri}}
        first, note = _content(_run(_line(item), temp_dir))
        assert first == item and note == _text(_too_big_note("big.bin"))
        assert _copies(home) == []

    def test_a_folder_file_over_the_cap_is_named_and_the_rest_kept(self, home, temp_dir):
        folder = temp_dir / "doc"
        folder.mkdir()
        (folder / "a.md").write_text("a", encoding="utf-8")
        self._sparse(folder / "z.bin", copy._MAX_FILE_BYTES + 1)
        first, note = _content(_run(_line(_text(f"saved to {folder}")), temp_dir))
        (copied,) = _copies(home)
        assert [p.name for p in copied.iterdir()] == ["a.md"]
        assert first == _text(f"saved to {copied}")
        assert note == _text(_too_big_note("z.bin"))

    @pytest.mark.parametrize("count", [500, 501])
    def test_a_folder_reads_at_most_500_entries(self, home, temp_dir, count):
        folder = temp_dir / "doc"
        folder.mkdir()
        for index in range(count):
            (folder / f"{index:04d}.md").write_text("x", encoding="utf-8")
        out = _content(_run(_line(_text(f"saved to {folder}")), temp_dir))
        (copied,) = _copies(home)
        names = sorted(p.name for p in copied.iterdir())
        assert names == [f"{index:04d}.md" for index in range(500)]
        if count == 500:
            assert len(out) == 1
        else:
            assert out[1] == _text(
                "[Kiro Crew: read only the first 500 entries of doc, the most one copy reads. "
                "1 more left out.]"
            )

    def test_a_folder_of_only_too_big_files_names_the_files(self, home, temp_dir):
        folder = temp_dir / "doc"
        folder.mkdir()
        for name in ("a.bin", "b.bin"):
            self._sparse(folder / name, copy._MAX_FILE_BYTES + 1)
        text = f"saved to {folder}"
        first, note = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text)
        assert note == _text(
            "[Kiro Crew: a.bin, b.bin stay in the server's temp folder, which file tools "
            "cannot open: each is larger than 256 MiB, the most one copy takes. To read "
            "them, set TMPDIR, TMP and TEMP in this server's env to a folder outside the "
            "data home, then call the tool again.]"
        )
        assert _copies(home) == []

    def test_a_folder_whose_read_entries_are_not_files_names_the_cap(
        self, home, temp_dir, _floor_monkeypatch
    ):
        _floor_monkeypatch.setattr(copy, "_MAX_FOLDER_ENTRIES", 3)
        folder = temp_dir / "doc"
        folder.mkdir()
        for name in ("a", "b", "c"):
            (folder / name).mkdir()
        (folder / "z.md").write_text("x", encoding="utf-8")
        text = f"saved to {folder}"
        first, *notes = _content(_run(_line(_text(text)), temp_dir))
        assert first == _text(text)
        assert notes == [
            _text(
                "[Kiro Crew: read only the first 3 entries of doc, the most one copy reads. "
                "1 more left out.]\n"
                "[Kiro Crew: doc stays in the server's temp folder, which file tools cannot "
                "open: none of its first 3 entries is a plain file, and only plain files are "
                "copied. To read it, set TMPDIR, TMP and TEMP in this server's env to a folder "
                "outside the data home, then call the tool again.]"
            )
        ]

    @pytest.mark.parametrize("named", ["notes_", "notes_."])
    def test_a_refused_file_that_is_there_is_not_replaced_by_a_shorter_name(
        self, home, temp_dir, named
    ):
        self._sparse(temp_dir / "notes_", copy._MAX_FILE_BYTES + 1)
        (temp_dir / "notes").write_text("x", encoding="utf-8")
        link = {"type": "resource_link", "uri": (temp_dir / "notes_").as_uri()}
        text = f"see {temp_dir}/{named}"
        out = _content(_run(_line(_text(text), link), temp_dir))
        assert out == [_text(text), link, _text(_too_big_note("notes_"))]
        assert _copies(home) == []

    def test_a_trailing_mark_after_each_refusal_kind(self, home, temp_dir, _floor_monkeypatch):
        _floor_monkeypatch.setattr(copy, "_MAX_FOLDER_ENTRIES", 2)
        self._sparse(temp_dir / "big.bin", copy._MAX_FILE_BYTES + 1)
        (temp_dir / "dirs").mkdir()
        (temp_dir / "dirs" / "sub").mkdir()
        (temp_dir / "many").mkdir()
        for name in ("a.md", "b.md", "c.md"):
            (temp_dir / "many" / name).write_text("x", encoding="utf-8")
        text = f"see {temp_dir}/big.bin. and {temp_dir}/dirs. and {temp_dir}/many."
        first, *notes = _content(_run(_line(_text(text)), temp_dir))
        (copied,) = _copies(home)
        assert sorted(p.name for p in copied.iterdir()) == ["a.md", "b.md"]
        assert first == _text(text.replace(f"{temp_dir}/many.", f"{copied}."))
        assert notes == [
            _text(
                _too_big_note("big.bin") + "\n"
                "[Kiro Crew: dirs stays in the server's temp folder, which file tools cannot "
                "open: none of its 1 entry is a plain file, and only plain files are copied. "
                "To read it, set TMPDIR, TMP and TEMP in this server's env to a folder outside "
                "the data home, then call the tool again.]\n"
                "[Kiro Crew: read only the first 2 entries of many, the most one copy reads. "
                "1 more left out.]"
            )
        ]

    @posix_only
    def test_a_trailing_mark_after_a_link_keeps_the_text(self, home, temp_dir, tmp_path):
        (tmp_path / "outside.md").write_text("s", encoding="utf-8")
        os.symlink(tmp_path / "outside.md", temp_dir / "link.md")
        (temp_dir / "link").write_text("not this one", encoding="utf-8")
        line = _line(_text(f"see {temp_dir}/link.md."))
        assert _run(line, temp_dir) == line
        assert _copies(home) == []

    def test_a_subfolder_two_levels_down_is_left_out(self, home, temp_dir):
        (temp_dir / "doc" / "sub" / "inner").mkdir(parents=True)
        (temp_dir / "doc" / "a.md").write_text("a", encoding="utf-8")
        (temp_dir / "doc" / "sub" / "b.md").write_text("b", encoding="utf-8")
        out = _content(_run(_line(_text(f"{temp_dir}/doc and {temp_dir}/doc/sub")), temp_dir))
        doc, sub = sorted(_copies(home), key=lambda p: p.name.endswith("-sub"))
        assert [p.name for p in doc.iterdir()] == ["a.md"]
        assert [p.name for p in sub.iterdir()] == ["b.md"]
        assert out[1]["text"].count("1 entry that is not a plain file") == 2

    def test_a_long_run_of_marks_costs_a_few_tries(self, home, temp_dir, _floor_monkeypatch):
        (temp_dir / "a.md").write_text("x", encoding="utf-8")
        tried: list[tuple[str, ...]] = []
        real_copy = copy._Copier._copy

        def counting(self, parts):
            tried.append(tuple(parts))
            return real_copy(self, parts)

        _floor_monkeypatch.setattr(copy._Copier, "_copy", counting)
        out = _run(_line(_text(f"saved to {temp_dir}/a.md" + "." * 8000)), temp_dir)
        (copied,) = _copies(home)
        assert _content(out) == [_text(f"saved to {copied}" + "." * 8000)]
        assert len(tried) <= 5

    @posix_only
    def test_a_stop_keeps_only_the_notes_of_the_name_that_is_there(
        self, home, temp_dir, tmp_path, _floor_monkeypatch
    ):
        # A missing longer name that says something, then a link that is there
        # and refused without a word: the missing name's note must not show.
        (tmp_path / "outside.md").write_text("s", encoding="utf-8")
        os.symlink(tmp_path / "outside.md", temp_dir / "x.md")
        real_copy = copy._Copier._copy

        def noisy(self, parts):
            if parts[-1] == "x.md_":
                self.notes.append("[stale]")
                return None
            return real_copy(self, parts)

        _floor_monkeypatch.setattr(copy._Copier, "_copy", noisy)
        line = _line(_text(f"see {temp_dir}/x.md_"))
        assert _run(line, temp_dir) == line

    def test_a_file_is_read_a_chunk_at_a_time(self, home, temp_dir, _floor_monkeypatch):
        _floor_monkeypatch.setattr(copy, "_MAX_FILE_BYTES", 256 * 1024**2)
        self._sparse(temp_dir / "big.bin", 3 * 1024**2 + 5)
        reads: list[int] = []
        real_fdopen = os.fdopen

        class Recording:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return self.handle.__exit__(*exc)

            def read(self, size):
                reads.append(size)
                return self.handle.read(size)

        def fdopen(fd, mode="r", *args, **kwargs):
            handle = real_fdopen(fd, mode, *args, **kwargs)
            return Recording(handle) if mode == "rb" else handle

        _floor_monkeypatch.setattr(copy.os, "fdopen", fdopen)
        _run(_line(_text(f"saved to {temp_dir}/big.bin")), temp_dir)
        (copied,) = _copies(home)
        assert copied.stat().st_size == 3 * 1024**2 + 5
        assert reads and max(reads) <= 1024**2

    def test_a_folder_listing_holds_only_the_names_it_keeps(self):
        import tracemalloc

        def listing():
            for index in range(100_000, 0, -1):
                yield f"entry-{index:06d}-" + "x" * 40

        tracemalloc.start()
        try:
            kept, more = copy._first_names(listing())
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert len(kept) == 500 and more == 99_500
        assert kept == sorted(kept) and kept[0].startswith("entry-000001-")
        # 100,000 names of ~53 characters held at once would take several MB.
        assert peak < 1_000_000

    def test_a_result_naming_more_paths_than_one_result_copies(
        self, home, temp_dir, _floor_monkeypatch
    ):
        _floor_monkeypatch.setattr(copy, "_MAX_LOOKUPS", 3)
        for name in ("a", "b", "c", "d", "e"):
            (temp_dir / f"{name}.md").write_text(name, encoding="utf-8")
        link = {"type": "resource_link", "uri": (temp_dir / "e.md").as_uri()}
        text = " ".join(f"{temp_dir}/{name}.md" for name in ("a", "b", "c", "d"))
        first, item, note = _content(_run(_line(_text(text), link), temp_dir))
        copies = sorted(_copies(home), key=lambda p: p.read_text(encoding="utf-8"))
        assert [p.read_text(encoding="utf-8") for p in copies] == ["a", "b", "c"]
        assert first == _text(" ".join([*map(str, copies), f"{temp_dir}/d.md"]))
        assert item == link
        assert note == _text(
            "[Kiro Crew: this result names more files than one result copies. 2 more paths "
            "stay in the server's temp folder, which file tools cannot open. Ask for fewer "
            "files at a time.]"
        )

    def test_one_result_looks_up_at_most_its_cap(self, home, temp_dir):
        text = " ".join(f"{temp_dir}/n{index}.md." for index in range(1000))
        copier = copy._Copier(temp_dir, "browser")
        copy._rewrite_text(text, copy._pattern(temp_dir), copier)
        assert len(copier.done) == copy._MAX_LOOKUPS
        assert copier.skipped > 0

    def test_a_refused_path_named_many_times_holds_one_note(self, home, temp_dir):
        self._sparse(temp_dir / "big.bin", copy._MAX_FILE_BYTES + 1)
        copier = copy._Copier(temp_dir, "browser")
        copy._rewrite_text(f"{temp_dir}/big.bin " * 1000, copy._pattern(temp_dir), copier)
        assert copier.notes == [_too_big_note("big.bin")]

    def test_a_note_lists_at_most_twenty_names_each_cut_short(self, home, temp_dir):
        folder = temp_dir / "doc"
        folder.mkdir()
        names = [f"{index:02d}-" + "y" * 150 for index in range(25)]
        for name in names:
            self._sparse(folder / name, copy._MAX_FILE_BYTES + 1)
        _, note = _content(_run(_line(_text(f"saved to {folder}")), temp_dir))
        shown = ", ".join(name[:99] + "…" for name in names[:20])
        assert note["text"].startswith(f"[Kiro Crew: {shown} and 5 more stay in ")

    @pytest.mark.parametrize(
        "named",
        ["/ab" * 5000, "/" + "a" * 5000, "/a%20" * 2000, "/a" * 3000],
        ids=["many-parts", "one-long-name", "escaped", "parts-past-the-bound"],
    )
    def test_a_path_longer_than_any_that_opens_is_left_alone(self, home, temp_dir, named):
        link = {"type": "resource_link", "uri": f"file://{temp_dir}{named}"}
        copier = copy._Copier(temp_dir, "browser")
        text = f"see {temp_dir}{named}"
        assert copy._rewrite_text(text, copy._pattern(temp_dir), copier) == text
        assert copy._rewrite_uri(link["uri"], copy._pattern(temp_dir), copier) == link["uri"]
        assert copier.done == {} and copier.notes == []

    def test_a_path_of_millions_of_parts_costs_no_memory_per_part(self, home, temp_dir):
        import tracemalloc

        text = f"see {temp_dir}" + "/ab" * 1_000_000
        pattern = copy._pattern(temp_dir)
        copier = copy._Copier(temp_dir, "browser")
        tracemalloc.start()
        try:
            out = copy._rewrite_text(text, pattern, copier)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert out == text and copier.done == {}
        # The text is 3 MB; state per part would take tens of MB.
        assert peak < 2 * len(text) + 1_000_000

    def test_a_path_of_the_longest_length_with_a_long_run_of_marks_copies(self, home, temp_dir):
        name = "n" * 200
        (temp_dir / name).write_text("x", encoding="utf-8")
        out = _run(_line(_text(f"{temp_dir}/{name}" + "." * 10_000)), temp_dir)
        (copied,) = _copies(home)
        assert _content(out) == [_text(f"{copied}" + "." * 10_000)]

    @pytest.mark.parametrize(
        "text", ["/a.py:12:3", "/a.py", "/a:12", "/a.py:", "/a::12", ":12", "/a:x12", "/a:12:"]
    )
    def test_the_line_suffix_is_cut_as_the_old_pattern_cut_it(self, text):
        import re

        assert copy._without_line_suffix(text) == re.sub(r"(?::\d+)+$", "", text)

    def test_a_long_line_suffix_is_cut_in_one_pass(self):
        assert copy._without_line_suffix("/a.py" + ":1" * 200_000) == "/a.py"

    def test_a_refused_path_named_twice_gets_one_note(self, home, temp_dir):
        self._sparse(temp_dir / "big.bin", copy._MAX_FILE_BYTES + 1)
        text = f"saved to {temp_dir}/big.bin, again {temp_dir}/big.bin"
        out = _content(_run(_line(_text(text)), temp_dir))
        assert out == [_text(text), _text(_too_big_note("big.bin"))]


def test_two_chats_on_one_shared_backend_at_once(home, temp_dir):
    for name in ("a.txt", "b.txt"):
        (temp_dir / name).write_text(name, encoding="utf-8")
    lines = {
        "a": _line(_text(f"chat a: {temp_dir}/a.txt"), msg_id=1),
        "b": _line(_text(f"chat b: {temp_dir}/b.txt"), msg_id=2),
        "same": _line(_text(f"chat c: {temp_dir}/a.txt"), msg_id=3),
    }
    results: dict[str, bytes] = {}
    start = threading.Barrier(len(lines))

    def call(key: str) -> None:
        start.wait()
        results[key] = _run(lines[key], temp_dir)

    threads = [threading.Thread(target=call, args=(key,)) for key in lines]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    paths = {key: Path(_content(out)[0]["text"].split(": ", 1)[1]) for key, out in results.items()}
    assert len(set(paths.values())) == 3  # each call gets its own copy
    assert paths["a"].read_text(encoding="utf-8") == "a.txt"
    assert paths["b"].read_text(encoding="utf-8") == "b.txt"
    assert paths["same"].read_text(encoding="utf-8") == "a.txt"


def test_the_gateway_pump_routes_the_rewritten_line(home, temp_dir):
    (temp_dir / "snap.txt").write_text("snap", encoding="utf-8")
    routed: list[bytes] = []

    async def _route(line: bytes) -> None:
        routed.append(line)

    backend = SimpleNamespace(pool_key=SimpleNamespace(server_name="browser"), temp_dir=temp_dir)
    backend._route_backend_line = _route
    line = _line(_text(f"saved to {temp_dir}/snap.txt"))
    asyncio.run(asyncio.wait_for(backend_routing._handle_stdout_line(backend, line), 30))

    (copied,) = _copies(home)
    assert _content(routed[0]) == [_text(f"saved to {copied}")]


def test_the_copy_runs_on_its_own_pool(home, temp_dir, monkeypatch):
    # A server picks the file, so a copy can be slow; it must not hold the
    # maintenance pool that every server's results share.
    (temp_dir / "snap.txt").write_text("snap", encoding="utf-8")
    seen: list[str] = []
    real = copy.copy_named_temp_files

    def recording(*args):
        seen.append(threading.current_thread().name)
        return real(*args)

    monkeypatch.setattr(copy, "copy_named_temp_files", recording)

    async def _route(line: bytes) -> None:
        return None

    backend = SimpleNamespace(pool_key=SimpleNamespace(server_name="browser"), temp_dir=temp_dir)
    backend._route_backend_line = _route
    line = _line(_text(f"saved to {temp_dir}/snap.txt"))
    asyncio.run(asyncio.wait_for(backend_routing._handle_stdout_line(backend, line), 30))
    assert len(seen) == 1 and seen[0].startswith("mc-temp-copy")


@posix_only
def test_the_spill_cleanup_takes_old_copied_folders_only(home, tmp_path):
    spill_dir = home / spill._SPILL_DIR_NAME
    old = spill_dir / "browser-copy-00000000-doc"
    fresh = spill_dir / "browser-copy-11111111-doc"
    for folder in (old, fresh):
        (folder / "sub").mkdir(parents=True)
        (folder / "notes.md").write_text("n", encoding="utf-8")
    target = tmp_path / "keep"
    target.mkdir()
    (target / "file").write_text("k", encoding="utf-8")
    os.symlink(target, spill_dir / "x-copy-22222222-link")
    day_ago = time.time() - 2 * 24 * 3600
    for path in (old, spill_dir / "x-copy-22222222-link"):
        os.utime(path, (day_ago, day_ago), follow_symlinks=False)

    copy.cleanup_spill_copy_folders()

    assert not old.exists() and fresh.exists()
    assert (target / "file").exists() and (spill_dir / "x-copy-22222222-link").is_symlink()
