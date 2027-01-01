"""Which name of the Polly text file the AWS CLI is handed on POSIX, and when none.

The CLI opens the file by name, so ``polly_text_args`` hands it over only when
``_name_to_hand_over`` returns a name; else the text stays on main's argv.
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile

import pytest
from voice_reply_helpers import _no_argv_prefixers  # noqa: F401
from voice_reply_polly_text_helpers import _folders_above_the_run_s_own_temp_roots  # noqa: F401
from voice_reply_polly_text_helpers import (
    _MOD,
    _NOT_OS_ERRORS,
    _SSML,
    _break,
    _folder,
    _posix,
    _read_as,
    _read_file_arg,
    _temp_dir,
    _watched,
)

from kiro_crew import voice_reply_polly_text
from kiro_crew.voice_reply_polly_text import polly_text_args


def _stat_as(
    m,
    path,
    *,
    uid: int | None = None,
    mode: int | None = None,
    fault: type[BaseException] | None = None,
):
    """``os.lstat(path)`` answers owner ``uid`` or mode ``mode``, or raises ``fault``."""
    real_lstat = os.lstat

    def stand_in(asked, *a, **k):
        if not isinstance(asked, (str, os.PathLike)) or os.fspath(asked) != str(path):
            return real_lstat(asked, *a, **k)
        if fault is not None:
            raise fault(13, "injected") if fault is OSError else fault.__new__(fault)
        return _read_as(real_lstat(asked), uid=uid, mode=mode)

    m.setattr(os, "lstat", stand_in)


def _recording_fd(m, folder) -> list[int]:
    """Make the text file in ``folder`` and record its descriptor."""
    real_mkstemp = tempfile.mkstemp
    made: list[int] = []

    def noting(suffix=""):
        fd, path = real_mkstemp(suffix=suffix, dir=str(folder))
        made.append(fd)
        return fd, path

    m.setattr(voice_reply_polly_text.tempfile, "mkstemp", noting)
    return made


_OTHER_ACCOUNT = "an account that is neither this one nor uid 0"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX owner and mode bits")
class TestPosixFolderCheck:
    """The CLI opens the text file by name, so every folder of the name decides."""

    @staticmethod
    def _main_s_argv_and_nothing_written(got, folder, written, closed) -> None:
        assert got == (["--text", _SSML], None)
        assert list(folder.iterdir()) == []
        assert [data for _fd, data in written] == [b""], "no byte of the reply reached the file"
        assert [closed.count(fd) for fd, _data in written] == [1], "the descriptor is closed once"

    @pytest.mark.parametrize(
        "mode,to_file",
        [
            (0o700, True),
            (0o755, True),
            (0o1777, True),
            (0o1770, True),
            (0o1707, True),
            (0o777, False),
            (0o775, False),
            (0o757, False),
            (0o720, False),
            (0o702, False),
        ],
    )
    def test_the_mode_of_this_account_s_folder_decides(
        self, monkeypatch, tmp_path, mode, to_file
    ) -> None:
        """Sticky, or no write bit for group and others: the file. Else main's argv."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, mode)
        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        if not to_file:
            self._main_s_argv_and_nothing_written(got, folder, written, closed)
            return
        args, path = got
        assert path is not None and args == ["--text", f"file://{path}"]
        assert [str(p) for p in folder.iterdir()] == [path]
        assert _read_file_arg(args) == _SSML
        assert os.stat(path).st_mode & 0o777 == 0o600

    @pytest.mark.parametrize(
        "owner,mode,to_file",
        [
            (0, 0o1777, True),
            (0, 0o755, True),
            (0, 0o777, False),
            (_OTHER_ACCOUNT, 0o1777, False),
            (_OTHER_ACCOUNT, 0o755, False),
            (_OTHER_ACCOUNT, 0o700, False),
        ],
    )
    def test_the_owner_of_the_folder_decides(
        self, monkeypatch, tmp_path, owner, mode, to_file
    ) -> None:
        """uid 0 or this account may own it; ``os.lstat`` is a stand-in for the owner."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, mode)
        uid = os.geteuid() + 1 if owner is _OTHER_ACCOUNT else owner
        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            _stat_as(m, folder, uid=uid)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        if not to_file:
            self._main_s_argv_and_nothing_written(got, folder, written, closed)
            return
        args, path = got
        assert path is not None and args == ["--text", f"file://{path}"]
        assert _read_file_arg(args) == _SSML

    @staticmethod
    def _chain(tmp_path, *modes: int):
        """Folders ``d0/d1/...`` under ``tmp_path`` with these modes; the last is the temp folder."""
        made = []
        folder = tmp_path
        for depth, _mode in enumerate(modes):
            folder = folder / f"d{depth}"
            folder.mkdir()
            made.append(folder)
        for folder, mode in zip(made, modes):
            os.chmod(folder, mode)
        return made

    @pytest.mark.parametrize("above", [1, 2, 3])
    @pytest.mark.parametrize(
        "mode,to_file",
        [(0o777, False), (0o775, False), (0o757, False), (0o755, True), (0o1777, True)],
    )
    def test_a_folder_above_the_temp_folder_decides_too(
        self, monkeypatch, tmp_path, above, mode, to_file
    ) -> None:
        """The temp folder is this account's, 0700; a folder 1, 2 or 3 above it has ``mode``."""
        _posix(monkeypatch)
        chain = self._chain(tmp_path, *([mode] + [0o700] * above))
        folder = chain[-1]
        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        if not to_file:
            self._main_s_argv_and_nothing_written(got, folder, written, closed)
            return
        args, path = got
        assert path is not None and args == ["--text", f"file://{path}"]
        assert [str(p) for p in folder.iterdir()] == [path]
        assert _read_file_arg(args) == _SSML

    @pytest.mark.parametrize("what", ["mode 0777", "another owner", "a raising read"])
    def test_each_folder_up_to_the_root_is_read(self, monkeypatch, tmp_path, what) -> None:
        """One folder of the name at a time is made weak by a stand-in ``os.lstat``, the root too."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, 0o700)
        steps = [str(folder)]
        while os.path.dirname(steps[-1]) != steps[-1]:
            steps.append(os.path.dirname(steps[-1]))
        assert len(steps) > 3 and steps[-1] == os.path.dirname(steps[-1])
        for weak in steps:
            with monkeypatch.context() as m:
                _temp_dir(m, folder)
                if what == "mode 0777":
                    _stat_as(m, weak, mode=0o777)
                elif what == "another owner":
                    _stat_as(m, weak, uid=os.geteuid() + 1)
                else:
                    _stat_as(m, weak, fault=OSError)
                written, closed = _watched(m)
                got = polly_text_args("/usr/bin/aws", _SSML)
            assert got == (["--text", _SSML], None), weak
            assert list(folder.iterdir()) == [], weak
            assert [data for _fd, data in written] == [b""], weak

    @pytest.mark.parametrize("linked", [0, 1, 2])
    def test_a_symlink_on_the_way_is_not_in_the_name_handed_over(
        self, monkeypatch, tmp_path, linked
    ) -> None:
        """The temp folder's path goes through a symlink in a 0777 folder: the resolved name."""
        _posix(monkeypatch)
        chain = self._chain(tmp_path, 0o700, 0o700, 0o700)
        shared = tmp_path / "shared"
        shared.mkdir()
        # The subject of the test: a folder any account can write and that is
        # not sticky, so another account can replace the symlink in it. The
        # folder lives under the test's own tmp_path.
        os.chmod(shared, 0o777)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
        assert stat.S_IMODE(os.stat(shared).st_mode) == 0o777
        link = shared / "link"
        target = chain[len(chain) - 1 - linked]
        link.symlink_to(target, target_is_directory=True)
        through = os.path.join(str(link), *[d.name for d in chain[len(chain) - linked :]])
        assert os.path.realpath(through) == str(chain[-1]) != through
        with monkeypatch.context() as m:
            _temp_dir(m, through)
            args, path = polly_text_args("/usr/bin/aws", _SSML)
        assert path is not None and args == ["--text", f"file://{path}"]
        assert os.path.dirname(path) == str(chain[-1]), "no part of the name is in the 0777 folder"
        assert _read_file_arg(args) == _SSML
        # The other account's move: the symlink replaced by a folder of its own.
        link.unlink()
        link.mkdir()
        assert _read_file_arg(args) == _SSML

    @pytest.mark.parametrize("linked", [0, 1, 2])
    def test_a_symlink_to_a_folder_others_can_write_keeps_main_s_argv(
        self, monkeypatch, tmp_path, linked
    ) -> None:
        """The symlink is in a folder of this account; what it points at stands under mode 0777."""
        _posix(monkeypatch)
        chain = self._chain(tmp_path, 0o777, 0o700, 0o700, 0o700)
        link = tmp_path / "link"
        target = chain[len(chain) - 1 - linked]
        link.symlink_to(target, target_is_directory=True)
        through = os.path.join(str(link), *[d.name for d in chain[len(chain) - linked :]])
        with monkeypatch.context() as m:
            _temp_dir(m, through)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        self._main_s_argv_and_nothing_written(got, chain[-1], written, closed)

    def test_a_folder_that_is_a_symlink_when_it_is_read_keeps_main_s_argv(
        self, monkeypatch, tmp_path
    ) -> None:
        """A name that was not resolved (a stand-in ``realpath``) has a symlink for a folder.

        A stand-in ``os.lstat`` gives the symlink mode 0755, which one can have off Linux.
        """
        _posix(monkeypatch)
        chain = self._chain(tmp_path, 0o700, 0o700)
        link = tmp_path / "link"
        link.symlink_to(chain[0], target_is_directory=True)
        through = os.path.join(str(link), chain[1].name)
        with monkeypatch.context() as m:
            _temp_dir(m, through)
            m.setattr(os.path, "realpath", lambda path, **k: os.fspath(path))
            _stat_as(m, link, mode=0o755)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        self._main_s_argv_and_nothing_written(got, chain[1], written, closed)

    @pytest.mark.parametrize("mode", [0o1777, 0o700])
    def test_a_text_file_of_another_owner_keeps_main_s_argv(
        self, monkeypatch, tmp_path, mode
    ) -> None:
        """A stand-in ``os.lstat`` gives the text file another owner, with its own inode."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, mode)
        real_lstat = os.lstat

        def another_s_file(asked, *a, **k):
            found = real_lstat(asked, *a, **k)
            if isinstance(asked, str) and asked.endswith(".ssml"):
                return _read_as(found, uid=os.geteuid() + 1)
            return found

        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            m.setattr(os, "lstat", another_s_file)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        self._main_s_argv_and_nothing_written(got, folder, written, closed)

    @pytest.mark.parametrize("field", ["st_ino", "st_dev"])
    def test_the_name_must_be_the_file_behind_the_descriptor(
        self, monkeypatch, tmp_path, field
    ) -> None:
        """A stand-in ``os.fstat`` gives the descriptor's file another inode or device."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, 0o700)
        real_fstat = os.fstat

        def another_file(fd):
            fields = list(real_fstat(fd)[:10])
            fields[1 if field == "st_ino" else 2] += 1
            return os.stat_result(fields)

        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            m.setattr(os, "fstat", another_file)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        self._main_s_argv_and_nothing_written(got, folder, written, closed)

    def test_a_dollar_in_the_resolved_name_keeps_main_s_argv(self, monkeypatch, tmp_path) -> None:
        """The module's own temp folder name holds no ``$``; the name the CLI would get does."""
        _posix(monkeypatch)
        folder = tmp_path / "a$b"
        folder.mkdir(mode=0o700)
        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            written, closed = _watched(m)
            got = polly_text_args("/usr/bin/aws", _SSML)
        self._main_s_argv_and_nothing_written(got, folder, written, closed)

    @pytest.mark.parametrize("fault", [OSError, *_NOT_OS_ERRORS])
    def test_a_read_of_the_folder_that_raises(self, monkeypatch, tmp_path, fault) -> None:
        """An ``Exception``: main's argv. An interrupt travels. Nothing is left either way."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, 0o700)
        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            _stat_as(m, folder, fault=fault)
            written, closed = _watched(m)
            made = _recording_fd(m, folder)
            if issubclass(fault, Exception):
                got = polly_text_args("/usr/bin/aws", _SSML)
                self._main_s_argv_and_nothing_written(got, folder, written, closed)
            else:
                with pytest.raises(fault):
                    polly_text_args("/usr/bin/aws", _SSML)
                assert written == [], "nothing went through the descriptor"
        assert len(made) == 1 and closed.count(made[0]) == 1
        assert list(folder.iterdir()) == []

    @pytest.mark.parametrize("fault", [OSError, ValueError])
    def test_a_fault_closing_the_unwritten_file_ends_as_a_failed_write(
        self, monkeypatch, tmp_path, fault
    ) -> None:
        """The check answered false and the module's ``open`` raises: argv, or raised."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, 0o777)
        real_close = os.close
        closed: list[int] = []

        def closing(fd):
            closed.append(fd)
            return real_close(fd)

        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            made = _recording_fd(m, folder)
            _break(m, "open", fault)
            m.setattr(os, "close", closing)
            if fault is OSError:
                assert polly_text_args("/usr/bin/aws", _SSML) == (["--text", _SSML], None)
            else:
                with pytest.raises(fault):
                    polly_text_args("/usr/bin/aws", _SSML)
        assert len(made) == 1 and closed.count(made[0]) == 1
        assert list(folder.iterdir()) == []

    def test_a_host_with_no_geteuid_reads_nothing(self, monkeypatch, tmp_path) -> None:
        """Windows has no ``os.geteuid``: the POSIX tests there get the file as before."""
        _posix(monkeypatch)
        folder = _folder(tmp_path, 0o777)
        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            m.delattr(os, "geteuid")
            _stat_as(m, folder, fault=AssertionError)
            args, path = polly_text_args("/usr/bin/aws", _SSML)
        assert path is not None and args == ["--text", f"file://{path}"]
        assert _read_file_arg(args) == _SSML

    def test_the_batch_launcher_s_file_is_not_checked(self, monkeypatch, tmp_path) -> None:
        """With ``IS_WINDOWS`` true the folder is not read: the text never goes to ``cmd.exe``."""
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        folder = _folder(tmp_path, 0o777)
        with monkeypatch.context() as m:
            _temp_dir(m, folder)
            _stat_as(m, folder, fault=AssertionError)
            args, path = polly_text_args("C:\\aws\\aws.cmd", _SSML)
        assert path is not None and args == ["--text", f"file://{path}"]
        assert _read_file_arg(args) == _SSML
