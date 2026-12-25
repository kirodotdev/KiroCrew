"""Tests for ``kiro_crew.service.live_target`` — the live-target pointer.

Pins the security and correctness properties of the mechanism that decides which
checkout the gateway executes:

- The pointer is validated before use and before write.
- Resolution is fail-safe, never fail-open: any unusable pointer is ignored.
- The loop guard is airtight: two independent mechanisms (env marker + realpath
  comparison) prevent infinite exec chains.
- The env set up by the exec carries the right identity into the child.
- The ``live_target.json`` leaf is keystone-fenced under both crew-home prefixes
  in the security module (a ratchet test that fails loudly if dropped).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew.service import live_target as live_target_module
from kiro_crew.service.live_target import (
    _FILENAME,
    EXEC_MARKER,
    InvalidTarget,
    _no_cwd_entries,
    maybe_reexec,
    pointer_path,
    read_previous_target,
    read_target,
    read_target_reason,
    restore,
    snapshot,
    target_bin,
    validate,
    write_target,
)


@pytest.fixture(autouse=True)
def _isolate_pointer(tmp_path, monkeypatch):
    """Route pointer_path() to tmp_path so no test touches the real data home."""
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)


def _place_entry_point(checkout: Path, mode: int = 0o755) -> Path:
    """Create the checkout's venv entry point where production looks for it.

    Routed through ``target_bin`` so the fixture tracks the platform layout
    (``.venv/bin/kirocrew`` vs ``.venv/Scripts/kirocrew.exe``) instead of pinning
    one and failing validation everywhere else.
    """
    kcbin = target_bin(checkout)
    kcbin.parent.mkdir(parents=True, exist_ok=True)
    kcbin.write_text("#!/bin/sh\n")
    kcbin.chmod(mode)
    return kcbin


def _make_valid_checkout(tmp_path: Path) -> Path:
    """Build a minimal valid checkout tree under tmp_path."""
    checkout = tmp_path / "my-checkout"
    checkout.mkdir()
    (checkout / "src" / "kiro_crew").mkdir(parents=True)
    _place_entry_point(checkout)
    return checkout


# ─── validate() ────────────────────────────────────────────────────────────


class TestValidate:
    """Each rejection reason produces InvalidTarget with a distinct message."""

    def test_rejects_empty_string(self):
        with pytest.raises(InvalidTarget, match="empty"):
            validate("")

    def test_rejects_blank_only(self):
        with pytest.raises(InvalidTarget, match="empty"):
            validate("   \t  ")

    def test_rejects_newline_control_character(self):
        with pytest.raises(InvalidTarget, match="control characters"):
            validate("/some/path\n/injected")

    def test_rejects_del_control_character(self):
        with pytest.raises(InvalidTarget, match="control characters"):
            validate("/some/path\x7f")

    def test_rejects_null_control_character(self):
        with pytest.raises(InvalidTarget, match="control characters"):
            validate("/some\x00path")

    def test_rejects_nonexistent_path(self, tmp_path):
        with pytest.raises(InvalidTarget, match="not a directory"):
            validate(str(tmp_path / "does-not-exist"))

    def test_rejects_file_not_directory(self, tmp_path):
        f = tmp_path / "afile"
        f.write_text("x")
        with pytest.raises(InvalidTarget, match="not a directory"):
            validate(str(f))

    def test_rejects_missing_venv_entry_point(self, tmp_path):
        checkout = tmp_path / "co"
        checkout.mkdir()
        (checkout / "src" / "kiro_crew").mkdir(parents=True)
        with pytest.raises(InvalidTarget, match="no .* in its .venv"):
            validate(str(checkout))

    def test_rejects_non_executable_entry_point(self, tmp_path):
        checkout = tmp_path / "co"
        checkout.mkdir()
        (checkout / "src" / "kiro_crew").mkdir(parents=True)
        kcbin = _place_entry_point(checkout, mode=0o644)
        if os.access(kcbin, os.X_OK):
            # Windows reports every existing file as executable, so the state
            # this asserts on cannot be constructed there.
            pytest.skip("platform cannot produce a non-executable file")
        with pytest.raises(InvalidTarget, match="not executable"):
            validate(str(checkout))

    def test_rejects_directory_lacking_src_kiro_crew(self, tmp_path):
        checkout = tmp_path / "co"
        checkout.mkdir()
        _place_entry_point(checkout)
        with pytest.raises(InvalidTarget, match="no src/kiro_crew"):
            validate(str(checkout))

    def test_happy_path_resolves_symlink(self, tmp_path):
        """A valid checkout with a symlink or '..' is returned resolved."""
        checkout = _make_valid_checkout(tmp_path)
        # Reference through a symlink
        link = tmp_path / "link-to-co"
        try:
            link.symlink_to(checkout)
        except OSError:
            pytest.skip("platform refuses symlink creation for this user")
        result = validate(str(link))
        assert result == checkout.resolve()
        assert result.is_absolute()
        # No symlink component remains
        assert not result.is_symlink()

    def test_happy_path_resolves_dotdot(self, tmp_path):
        """A path with '..' segments is normalised."""
        checkout = _make_valid_checkout(tmp_path)
        ref_via_dotdot = str(checkout) + "/src/../src/.."
        result = validate(ref_via_dotdot)
        assert result == checkout.resolve()

    def test_rejection_messages_are_distinct(self, tmp_path):
        """Every rejection reason produces a different message substring."""
        cases: list[tuple[str, str]] = [
            ("", "empty"),
            ("/x\n", "control characters"),
            (str(tmp_path / "nope"), "not a directory"),
        ]
        messages = set()
        for raw, _ in cases:
            try:
                validate(raw)
            except InvalidTarget as exc:
                messages.add(str(exc))
        # All messages are unique
        assert len(messages) == len(cases)


# ─── read_target_reason() / read_target() ──────────────────────────────────


class TestReadTargetReason:
    def test_absent_file_returns_none_none(self, tmp_path):
        target, reason = read_target_reason()
        assert target is None
        assert reason is None

    def test_unreadable_file_returns_none_with_reason(self, tmp_path):
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        path.chmod(0o000)
        if os.access(path, os.R_OK):
            # Running as root or on a filesystem ignoring perms
            pytest.skip("platform cannot produce an unreadable file")
        target, reason = read_target_reason()
        assert target is None
        assert reason is not None
        assert "could not be read" in reason

    def test_undecodable_bytes_return_none_with_reason(self, tmp_path):
        """Undecodable bytes are ignored, not raised.

        UnicodeDecodeError is a ValueError, not an OSError, so an except-OSError
        arm alone lets it escape the startup bootstrap and crash the gateway on
        every boot for as long as the pointer sits there.
        """
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xfe not utf-8 \x80")
        target, reason = read_target_reason()
        assert target is None
        assert reason is not None
        assert "could not be read" in reason

    def test_undecodable_bytes_do_not_break_the_bootstrap(self, tmp_path, monkeypatch):
        """The startup path stays fail-safe: it returns instead of raising."""
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xfe not utf-8 \x80")
        execs: list = []
        monkeypatch.setattr(os, "execve", lambda *a, **k: execs.append(a))
        maybe_reexec(["gateway"])  # must not raise
        assert execs == []

    @pytest.mark.parametrize("site", ["checkout", "entry point", "src/kiro_crew"])
    def test_checkout_stat_permission_error_is_ignored(self, tmp_path, monkeypatch, site):
        """A checkout the gateway cannot stat is an ignored pointer, not a crash.

        On Python 3.12 ``Path.is_dir``/``is_file`` re-raise an access error, so
        each of ``validate``'s stats is fed one.
        """
        checkout = _make_valid_checkout(tmp_path)
        denied = {
            "checkout": checkout,
            "entry point": target_bin(checkout),
            "src/kiro_crew": checkout / "src" / "kiro_crew",
        }[site].resolve()
        for name in ("is_dir", "is_file"):
            real = getattr(Path, name)

            def check(self, _real=real):
                if self == denied:
                    raise PermissionError(13, "Access is denied", str(self))
                return _real(self)

            monkeypatch.setattr(Path, name, check)
        pointer_path().write_text(json.dumps({"checkout": str(checkout)}))
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        log = MagicMock()

        try:
            target, reason = read_target_reason()
            maybe_reexec(["gateway"], log=log)
        except OSError as exc:
            pytest.fail(f"a checkout stat error escaped the live-target read: {exc!r}")

        assert target is None
        assert reason is not None
        assert "cannot be read" in reason and str(checkout.resolve()) in reason
        mock_execve.assert_not_called()
        args = log.warning.call_args[0]
        assert "ignoring" in args[0] % args[1:]

    def test_invalid_json_returns_none_with_reason(self, tmp_path):
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not json {{{")
        target, reason = read_target_reason()
        assert target is None
        assert reason is not None
        assert "not valid JSON" in reason

    def test_json_list_returns_none_with_reason(self, tmp_path):
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('["a", "b"]')
        target, reason = read_target_reason()
        assert target is None
        assert reason is not None
        assert "not a JSON object" in reason

    def test_object_missing_checkout_key(self, tmp_path):
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"other": "value"}')
        target, reason = read_target_reason()
        assert target is None
        assert "no 'checkout' string" in reason

    def test_object_with_non_string_checkout(self, tmp_path):
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"checkout": 42}')
        target, reason = read_target_reason()
        assert target is None
        assert "no 'checkout' string" in reason

    def test_valid_pointer_returns_path(self, tmp_path):
        checkout = _make_valid_checkout(tmp_path)
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checkout": str(checkout)}))
        target, reason = read_target_reason()
        assert target == checkout.resolve()
        assert reason is None

    def test_read_target_mirrors_path_only(self, tmp_path):
        checkout = _make_valid_checkout(tmp_path)
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checkout": str(checkout)}))
        assert read_target() == checkout.resolve()

    def test_read_target_returns_none_when_absent(self):
        assert read_target() is None

    def test_previous_target_round_trips_when_both_checkouts_validate(self, tmp_path):
        current_root = tmp_path / "current"
        previous_root = tmp_path / "previous"
        current_root.mkdir()
        previous_root.mkdir()
        current = _make_valid_checkout(current_root)
        previous = _make_valid_checkout(previous_root)

        write_target(current, previous_checkout=previous)

        assert read_target() == current.resolve()
        assert read_previous_target() == previous.resolve()

    def test_legacy_pointer_has_no_previous_target(self, tmp_path):
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        assert read_previous_target() is None

    def test_invalid_previous_target_fails_closed(self, tmp_path):
        checkout = _make_valid_checkout(tmp_path)
        pointer_path().write_text(
            json.dumps(
                {
                    "checkout": str(checkout),
                    "previous_checkout": str(tmp_path / "missing"),
                }
            )
        )
        assert read_previous_target() is None

    def test_unusable_current_target_keeps_valid_previous_available(self, tmp_path):
        previous = _make_valid_checkout(tmp_path)
        pointer_path().write_text(
            json.dumps(
                {
                    "checkout": str(tmp_path / "removed-current"),
                    "previous_checkout": str(previous),
                }
            )
        )
        assert read_previous_target() == previous.resolve()


# ─── write_target() ────────────────────────────────────────────────────────


class TestWriteTarget:
    def test_validates_before_writing(self, tmp_path):
        """An invalid target raises AND leaves no file behind."""
        with pytest.raises(InvalidTarget):
            write_target("/nonexistent/path")
        assert not pointer_path().exists()

    def test_writes_owner_only_permissions(self, tmp_path):
        """The pointer is owner-only however the platform expresses that."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        if os.name != "posix":
            # Windows has no POSIX bits: atomic_write(restrict_to_owner=True)
            # applies an owner-only DACL, which the next test pins directly.
            pytest.skip("POSIX permission bits are not meaningful here")
        assert pointer_path().stat().st_mode & 0o777 == 0o600

    def test_stages_in_the_masked_directory_never_beside_the_pointer(self, tmp_path, monkeypatch):
        """The temp file must never carry a name in the data-home root: every sandbox
        sees that root and, same-uid, could ``link(2)`` the temp before the rename —
        a second name for the inode the gateway execs from, outside the pointer's
        mask. So the temp is staged in the masked ``live-target-staging`` directory."""
        from kiro_crew.service import live_target as lt

        seen: list[Path] = []
        real = lt.atomic_write

        def spy(path, content, **kw):
            seen.append(Path(path))
            return real(path, content, **kw)

        monkeypatch.setattr(lt, "atomic_write", spy)
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        assert seen and all(p.parent == pointer_path().parent / lt._STAGING_LEAF for p in seen)
        assert read_target() == checkout.resolve()
        assert not list((pointer_path().parent / lt._STAGING_LEAF).iterdir()), "temp left behind"

    def test_refuses_to_stage_through_a_symlinked_staging_dir(self, tmp_path):
        from kiro_crew.service import live_target as lt

        if os.name != "posix":
            pytest.skip("symlink semantics are POSIX here")
        root = pointer_path().parent
        root.mkdir(parents=True, exist_ok=True)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (root / lt._STAGING_LEAF).symlink_to(elsewhere)
        checkout = _make_valid_checkout(tmp_path)
        with pytest.raises(OSError):
            write_target(checkout)
        assert not pointer_path().exists()

    def test_refuses_to_stage_through_a_staging_dir_that_is_not_owner_only(self, tmp_path):
        """The materialiser creates the directory 0700; one that is wider was made by
        something else, and its temps' names would be listable by another account. The
        write is refused with the remedy rather than the mode being silently repaired."""
        from kiro_crew.service import live_target as lt

        if os.name != "posix":
            pytest.skip("POSIX mode bits")
        root = pointer_path().parent
        root.mkdir(parents=True, exist_ok=True)
        staging = root / lt._STAGING_LEAF
        staging.mkdir(mode=0o755)
        # mkdir's mode is umask-filtered; pin the insecure mode this test is about.
        os.chmod(staging, 0o755)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- deliberately group/other-readable: the assertion below is that the publisher refuses it.  # noqa: E501  # fmt: skip
        checkout = _make_valid_checkout(tmp_path)
        with pytest.raises(OSError, match="not owner-only.*chmod 700"):
            write_target(checkout)
        assert not pointer_path().exists()
        os.chmod(staging, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- 0o700 is owner-only, the tightest traversable directory mode.  # noqa: E501  # fmt: skip
        assert write_target(checkout) == checkout.resolve()

    @pytest.mark.parametrize("precreated", [False, True])
    def test_a_volume_that_ignores_modes_is_named_as_the_cause(
        self, tmp_path, monkeypatch, precreated
    ):
        """On FAT every directory reads back the mount's mode, so ``chmod 700`` and
        removing the folder cannot help: the refusal names the volume instead, on the
        first try and on a retry that finds the folder already there."""
        from kiro_crew.service import live_target as lt

        if os.name != "posix":
            pytest.skip("POSIX mode bits")
        checkout = _make_valid_checkout(tmp_path)
        if precreated:
            (tmp_path / lt._STAGING_LEAF).mkdir(mode=0o700)
        real_lstat = os.lstat

        def fat_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if Path(os.fsdecode(path)).parent == tmp_path:
                return os.stat_result((st.st_mode | 0o055, *st[1:]))
            return st

        real_fstat = os.fstat

        def fat_fstat(fd):
            st = real_fstat(fd)
            return os.stat_result((st.st_mode | 0o055, *st[1:]))

        def fat_fchmod(*_args, **_kwargs):
            raise PermissionError("Operation not permitted")

        with monkeypatch.context() as patched:
            patched.setattr(os, "lstat", fat_lstat)
            patched.setattr(os, "fstat", fat_fstat)
            patched.setattr(os, "fchmod", fat_fchmod)
            with pytest.raises(OSError, match="cannot keep owner-only.*umask=077") as exc:
                write_target(checkout)
        assert "chmod" not in str(exc.value)
        assert not pointer_path().exists()
        assert not list(tmp_path.glob(".mode-probe-*")), "probe left behind"

    def test_a_volume_that_only_widens_new_folders_keeps_the_chmod_advice(
        self, tmp_path, monkeypatch
    ):
        """A bindfs mount can create folders wide yet honour ``chmod``: there
        ``chmod 700`` is the remedy that works, so the volume is not blamed."""
        from kiro_crew.service import live_target as lt

        if os.name != "posix":
            pytest.skip("POSIX mode bits")
        checkout = _make_valid_checkout(tmp_path)
        real_mkdir = os.mkdir

        def widening_mkdir(path, *args, **kwargs):
            real_mkdir(path, *args, **kwargs)
            os.chmod(path, 0o750)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- deliberately group-readable: it stands for the mount under test.  # noqa: E501  # fmt: skip

        # Made here: pathlib on Python 3.10 does not call the patched ``os.mkdir``.
        widening_mkdir(tmp_path / lt._STAGING_LEAF)
        with monkeypatch.context() as patched:
            patched.setattr(os, "mkdir", widening_mkdir)
            with pytest.raises(OSError, match="not owner-only.*chmod 700"):
                write_target(checkout)
        assert not list(tmp_path.glob(".mode-probe-*")), "probe left behind"
        os.chmod(tmp_path / lt._STAGING_LEAF, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- 0o700 is owner-only, the tightest traversable directory mode.  # noqa: E501  # fmt: skip
        assert write_target(checkout) == checkout.resolve()

    @pytest.mark.parametrize("failing", ["mkdtemp", "open"])
    def test_a_mode_probe_that_cannot_run_blames_no_volume(self, tmp_path, monkeypatch, failing):
        from kiro_crew.service import live_target as lt

        if os.name != "posix":
            pytest.skip("POSIX mode bits")

        def refuse(*_args, **_kwargs):
            raise PermissionError("no")

        with monkeypatch.context() as patched:
            patched.setattr(lt.tempfile if failing == "mkdtemp" else os, failing, refuse)
            answer = lt._ignores_directory_modes(tmp_path)
        assert answer is False
        assert not list(tmp_path.glob(".mode-probe-*"))

    def test_unpublishes_a_pointer_that_gained_a_second_link(self, tmp_path, monkeypatch):
        """If the published inode ends up with more than one name, the write is
        refused and the pointer removed: an absent pointer boots the gateway's own
        image, which is the safe default."""
        from kiro_crew.service import live_target as lt

        if os.name != "posix":
            pytest.skip("hard-link counts are POSIX here")
        real_replace = lt.replace_with_retry

        def replace_then_link(src, dst):
            real_replace(src, dst)
            os.link(dst, str(Path(dst).parent / "alias.json"))  # the race, won by the agent

        monkeypatch.setattr(lt, "replace_with_retry", replace_then_link)
        checkout = _make_valid_checkout(tmp_path)
        with pytest.raises(OSError) as exc:
            write_target(checkout)
        assert "hard link" in str(exc.value)
        assert not pointer_path().exists()

    def test_restore_stages_in_the_masked_directory(self, tmp_path, monkeypatch):
        from kiro_crew.service import live_target as lt

        seen: list[Path] = []
        real = lt.atomic_write

        def spy(path, content, **kw):
            seen.append(Path(path))
            return real(path, content, **kw)

        monkeypatch.setattr(lt, "atomic_write", spy)
        assert restore('{"checkout": "/x"}\n') is True
        assert seen and seen[-1].parent == pointer_path().parent / lt._STAGING_LEAF
        assert pointer_path().read_text() == '{"checkout": "/x"}\n'

    def test_lockdown_precedes_content(self, tmp_path, monkeypatch):
        """The pointer — a code-execution input read at startup — must never
        exist in a file that has not been locked down yet.

        atomic_write(restrict_to_owner=True) locks the TEMP file down before
        any content reaches it. Asserted by measuring the file's SIZE at
        lockdown time — zero means no payload byte existed yet. A post-write
        stat passes even when lockdown follows the write, so measuring at
        lockdown time is what makes this assertion meaningful.
        """
        from kiro_crew import platform_compat

        calls: list[tuple[Path, int]] = []
        real_restrict = platform_compat.restrict_to_owner

        def _measuring(target):
            calls.append((Path(target), os.stat(target).st_size))
            return real_restrict(target)

        monkeypatch.setattr("kiro_crew.platform_compat.restrict_to_owner", _measuring)
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        # Filter to the pointer's staging directory (the temp is locked down
        # there, before the rename): the hook is patched process-wide,
        # so an unrelated secret write must not shift the indexing.
        pointer_calls = [(p, s) for p, s in calls if p.parent.name == "live-target-staging"]
        assert pointer_calls, f"the pointer lockdown never ran: {calls}"
        _, size = pointer_calls[0]
        assert size == 0, f"the file already held {size} payload bytes at lockdown time"

    def test_round_trips_through_read_target(self, tmp_path):
        checkout = _make_valid_checkout(tmp_path)
        resolved = write_target(checkout)
        assert read_target() == resolved

    def test_returns_resolved_path(self, tmp_path):
        checkout = _make_valid_checkout(tmp_path)
        link = tmp_path / "symlink-co"
        try:
            link.symlink_to(checkout)
        except OSError:
            pytest.skip("platform refuses symlink creation for this user")
        resolved = write_target(link)
        assert resolved == checkout.resolve()


# ─── snapshot() / restore() ────────────────────────────────────────────────


class TestSnapshotRestore:
    def test_absent_file_returns_none(self):
        assert snapshot() is None

    def test_restore_none_unpins_with_the_absent_stub_not_an_absent_name(self, tmp_path):
        """Rolling back to "there was nothing" must not leave the NAME absent.

        The sandbox mask covers a regular file at the pointer's name; it cannot
        cover a name that does not exist. A launcher building a namespace between
        the rollback's unlink and its own materialising stub would mount nothing,
        and an agent could then create the pointer and pick the checkout the
        gateway executes next. So the rollback publishes ``NO_TARGET_DOCUMENT``
        -- indistinguishable from absence to every reader -- through the same
        hardened publisher.
        """
        from kiro_crew.service import live_target as lt

        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"checkout": "/was/pinned"}\n')
        assert restore(None) is True
        assert path.is_file(), "the name must stay occupied by a maskable regular file"
        assert path.read_text() == lt.NO_TARGET_DOCUMENT
        # Reads exactly like absence: no target, no reason to log.
        assert read_target_reason() == (None, None)
        assert snapshot() == lt.NO_TARGET_DOCUMENT
        if os.name != "nt":
            assert os.stat(path).st_mode & 0o077 == 0, "stub must be owner-only too"
            assert os.stat(path).st_nlink == 1

    def test_restore_none_when_already_absent_still_publishes_the_stub(self, tmp_path):
        """The first-cutover case: nothing was pinned, the cutover failed."""
        from kiro_crew.service import live_target as lt

        path = pointer_path()
        assert not path.exists()
        assert restore(None) is True
        assert path.read_text() == lt.NO_TARGET_DOCUMENT
        assert read_target() is None

    def test_restore_none_stages_in_the_masked_directory(self, tmp_path, monkeypatch):
        """The unpin takes the same link-safe path as every other publish."""
        from kiro_crew.service import live_target as lt

        seen: list[Path] = []
        real = lt.atomic_write

        def spy(path, content, **kw):
            seen.append(Path(path))
            return real(path, content, **kw)

        monkeypatch.setattr(lt, "atomic_write", spy)
        assert restore(None) is True
        assert seen and seen[-1].parent == pointer_path().parent / lt._STAGING_LEAF

    def test_restore_none_reports_false_when_the_publisher_refuses(self, tmp_path, monkeypatch):
        from kiro_crew.service import live_target as lt

        def refuse(_payload):
            raise OSError(1, "refused")

        monkeypatch.setattr(lt, "_publish_pointer", refuse)
        assert restore(None) is False

    def test_restore_text_rewrites_byte_for_byte(self, tmp_path):
        prior = '{"checkout": "/old/path"}\n'
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        result = restore(prior)
        assert result is True
        assert path.read_text() == prior

    def test_snapshot_of_unreadable_file_propagates_oserror(self, tmp_path):
        """Load-bearing distinction: unreadable != absent."""
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("content")
        path.chmod(0o000)
        if os.access(path, os.R_OK):
            pytest.skip("platform cannot produce an unreadable file")
        with pytest.raises(OSError):
            snapshot()

    def test_restore_reapplies_the_owner_only_dacl(self, tmp_path, monkeypatch):
        """A rollback must not be the step that widens access to the pointer.

        atomic_write(restrict_to_owner=True) locks the temp file down BEFORE
        the restored content reaches it — the pointer is a code-execution
        input read at every startup, and on a shared data home another local
        account could otherwise redirect it during the write window.
        """
        from kiro_crew import platform_compat

        calls: list[tuple[Path, int]] = []
        real_restrict = platform_compat.restrict_to_owner

        def _measuring(target):
            calls.append((Path(target), os.stat(target).st_size))
            return real_restrict(target)

        monkeypatch.setattr("kiro_crew.platform_compat.restrict_to_owner", _measuring)
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)

        assert restore('{"checkout": "/old/path"}\n') is True

        # Filter to the pointer's staging directory (the temp is locked down
        # there, before the rename): the hook is patched process-wide,
        # so an unrelated secret write must not shift the indexing.
        pointer_calls = [(p, s) for p, s in calls if p.parent.name == "live-target-staging"]
        assert pointer_calls, f"restore must harden the file it writes: {calls}"
        _, size = pointer_calls[0]
        assert size == 0, f"the file already held {size} payload bytes at lockdown time"

    def test_restore_none_hardens_the_stub_before_content(self, tmp_path, monkeypatch):
        """The unpin publishes a real file, so it gets the same lockdown as any
        other pointer write — applied to the staged temp before any payload byte
        exists (a stub with inherited permissions would be a writable code-
        execution input under the pointer's name)."""
        from kiro_crew import platform_compat

        calls: list[tuple[Path, int]] = []
        real_restrict = platform_compat.restrict_to_owner

        def _measuring(target):
            calls.append((Path(target), os.stat(target).st_size))
            return real_restrict(target)

        monkeypatch.setattr("kiro_crew.platform_compat.restrict_to_owner", _measuring)
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("anything")

        assert restore(None) is True

        pointer_calls = [(p, s) for p, s in calls if p.parent.name == "live-target-staging"]
        assert pointer_calls, f"the unpin must harden the stub it writes: {calls}"
        _, size = pointer_calls[0]
        assert size == 0, f"the stub already held {size} payload bytes at lockdown time"

    def test_restore_returns_false_when_hardening_fails(self, tmp_path, monkeypatch):
        """A partial rollback reports False so the caller can warn the operator.

        The lockdown failure now happens BEFORE the rename, so a rollback that
        could not be hardened also never publishes an unprotected pointer.
        """

        def boom(_path):
            raise OSError(5, "icacls failed")

        monkeypatch.setattr("kiro_crew.platform_compat.restrict_to_owner", boom)
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)

        assert restore('{"checkout": "/old/path"}\n') is False
        assert not path.exists(), "a failed rollback published an unprotected pointer"

    def test_restore_returns_false_on_oserror(self, tmp_path, monkeypatch):
        """Best-effort: returns False rather than raising."""
        # Parent is a FILE, so both the mkdir and the write fail on every
        # platform — an absolute path like /proc/... is creatable on Windows.
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("x")
        monkeypatch.setattr(
            "kiro_crew.service.live_target.pointer_path",
            lambda: blocker / "sub" / "file",
        )
        result = restore("some content")
        assert result is False

    def test_snapshot_round_trips(self, tmp_path):
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        prior = snapshot()
        assert prior is not None
        # Clobber
        pointer_path().write_text("junk")
        restore(prior)
        assert pointer_path().read_text() == prior


# ─── maybe_reexec() ───────────────────────────────────────────────────────


class TestMaybeReexec:
    """The core exec logic. os.execve is always monkeypatched (never actually exec)."""

    @pytest.fixture(autouse=True)
    def _posix_exec_path(self, _floor_monkeypatch):
        """Every test here takes the execve branch unless it pins Windows itself."""
        _floor_monkeypatch.setattr(live_target_module.platform_compat, "IS_WINDOWS", False)

    def test_returns_without_exec_when_marker_set(self, tmp_path, monkeypatch):
        """EXEC_MARKER in env terminates the chain unconditionally."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        monkeypatch.setenv(EXEC_MARKER, "1")
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        maybe_reexec(["gateway"])
        mock_execve.assert_not_called()

    def test_only_the_exec_d_image_reports_the_hand_over(self, monkeypatch):
        """True for the image the marker names; False once the marker is gone."""
        monkeypatch.setenv(EXEC_MARKER, "1")
        assert maybe_reexec(["gateway"]) is True
        assert maybe_reexec(["gateway"]) is False  # marker popped, no pointer

    def test_marker_is_not_inherited_by_a_restart_replacement(self, tmp_path, monkeypatch):
        """The exec'd gateway drops the marker, so a restart's replacement follows the pointer."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        monkeypatch.setattr(sys, "argv", ["/other/bin/kirocrew", "gateway"])
        monkeypatch.setenv(EXEC_MARKER, "1")
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        monkeypatch.setattr(os, "chdir", MagicMock())
        maybe_reexec(["gateway"])
        mock_execve.assert_not_called()
        assert EXEC_MARKER not in os.environ
        # The replacement inherits this environment and boots through the same bootstrap.
        maybe_reexec(["gateway"])
        mock_execve.assert_called_once()

    def test_returns_without_exec_when_no_pointer(self, monkeypatch):
        """No pointer file -> stay here."""
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        maybe_reexec(["gateway"])
        mock_execve.assert_not_called()

    def test_returns_without_exec_when_pointer_invalid_and_warns(self, tmp_path, monkeypatch):
        """An unusable pointer is ignored with a warning."""
        path = pointer_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checkout": "/nonexistent/path"}))
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        log = MagicMock()
        maybe_reexec(["gateway"], log=log)
        mock_execve.assert_not_called()
        log.warning.assert_called()
        # The warning mentions "ignoring"
        args = log.warning.call_args[0]
        assert "ignoring" in args[0] % args[1:]

    def test_loop_guard_same_image(self, tmp_path, monkeypatch):
        """Returns without exec when the pointer names the running image."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        kcbin = target_bin(checkout.resolve())
        # Arrange sys.argv[0] to be the target's entry point (same realpath)
        monkeypatch.setattr(sys, "argv", [str(kcbin), "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        assert maybe_reexec(["gateway"]) is False
        mock_execve.assert_not_called()

    def test_the_exec_keeps_inherited_signal_ignores(self, tmp_path, monkeypatch):
        """The successor starts with the ignores its launcher asked for, not the released handler."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        monkeypatch.setattr(sys, "argv", ["/usr/bin/kirocrew", "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        monkeypatch.setattr(os, "chdir", MagicMock())
        events: list[str] = []

        @contextlib.contextmanager
        def recording_keep():
            events.append("keep")
            try:
                yield ()
            finally:
                events.append("release again")

        monkeypatch.setattr(live_target_module, "kept_across_exec", recording_keep)

        def failing_execve(*_args):
            events.append("exec")
            raise OSError("no exec in a test")

        monkeypatch.setattr(os, "execve", failing_execve)
        assert maybe_reexec(["gateway"]) is False
        assert events == ["keep", "exec", "release again"]

    def test_exec_path_argv_and_env(self, tmp_path, monkeypatch):
        """On exec: argv is [kcbin, *argv], env has EXEC_MARKER + PROJECT_DIR + PATH."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        resolved = checkout.resolve()
        kcbin = target_bin(resolved)
        # argv[0] must differ from kcbin for the loop guard to pass
        monkeypatch.setattr(sys, "argv", ["/usr/bin/kirocrew", "gateway", "--port", "5476"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        # Also patch chdir to avoid side effects
        monkeypatch.setattr(os, "chdir", MagicMock())
        maybe_reexec(["gateway", "--port", "5476"])
        mock_execve.assert_called_once()
        call_args = mock_execve.call_args[0]
        exec_path = call_args[0]
        exec_argv = call_args[1]
        exec_env = call_args[2]
        assert exec_path == str(kcbin)
        assert exec_argv == [str(kcbin), "gateway", "--port", "5476"]
        assert exec_env[EXEC_MARKER] == "1"
        assert exec_env["KIROCREW_PROJECT_DIR"] == str(resolved)
        # Target venv bin is FIRST on PATH
        path_entries = exec_env["PATH"].split(os.pathsep)
        assert path_entries[0] == str(kcbin.parent)

    def test_the_default_path_keeps_no_current_directory_entry(self):
        """Windows' ``os.defpath`` is ``.;C:\\bin``: its ``.`` (and any empty entry)
        names the current directory, so the fallback drops it on every platform."""
        sep = os.pathsep
        windows_like = sep.join([".", "C:\\bin"])
        assert _no_cwd_entries(windows_like) == "C:\\bin"
        assert _no_cwd_entries(sep.join(["", "/bin", ".", "/usr/bin", ""])) == sep.join(
            ["/bin", "/usr/bin"]
        )

    @pytest.mark.parametrize("inherited", [None, ""], ids=["unset", "empty"])
    def test_an_empty_inherited_path_adds_no_current_directory_entry(
        self, tmp_path, monkeypatch, inherited
    ):
        """No inherited PATH: the exec searches the default path, as a process with no
        PATH does, and never an empty or ``.`` entry, which names the working
        directory (the target checkout after the chdir)."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        monkeypatch.setattr(sys, "argv", ["/usr/bin/kirocrew", "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        if inherited is None:
            monkeypatch.delenv("PATH", raising=False)
        else:
            monkeypatch.setenv("PATH", inherited)
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        monkeypatch.setattr(os, "chdir", MagicMock())
        maybe_reexec(["gateway"])
        entries = mock_execve.call_args[0][2]["PATH"].split(os.pathsep)
        assert entries[0] == str(target_bin(checkout.resolve()).parent)
        assert "" not in entries and "." not in entries
        expected = [p for p in os.defpath.split(os.pathsep) if p not in ("", ".")]
        assert entries[1:] == expected
        # The commands the new gateway runs by bare name still resolve.
        system_sh = shutil.which("sh", path=os.defpath)
        if system_sh:
            assert shutil.which("sh", path=os.pathsep.join(entries)) == system_sh

    def test_execve_oserror_is_swallowed(self, tmp_path, monkeypatch, caplog):
        """Fail-safe: OSError from execve does not propagate."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        monkeypatch.setattr(sys, "argv", ["/other/bin/kirocrew", "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)

        def raise_oserror(*args, **kwargs):
            raise OSError("exec failed")

        monkeypatch.setattr(os, "execve", raise_oserror)
        monkeypatch.setattr(os, "chdir", MagicMock())
        log = logging.getLogger("test_live_target.reexec")
        # Must NOT raise — the caller keeps booting, and says why.
        with caplog.at_level(logging.WARNING, logger=log.name):
            assert maybe_reexec(["gateway"], log=log) is False
        messages = [r.getMessage() for r in caplog.records if r.name == log.name]
        failed = [m for m in messages if m.startswith("live-target: could not execute ")]
        assert len(failed) == 1, messages
        assert failed[0].endswith(": exec failed")

    def test_a_failed_exec_boots_from_the_directory_it_started_in(self, tmp_path, monkeypatch):
        """An exec that fails falls back to the installed build, in its own cwd."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        start = tmp_path / "start"
        start.mkdir()
        monkeypatch.chdir(start)
        monkeypatch.setattr(sys, "argv", ["/other/bin/kirocrew", "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)

        def raise_oserror(*args, **kwargs):
            raise OSError("exec failed")

        monkeypatch.setattr(os, "execve", raise_oserror)
        maybe_reexec(["gateway"], log=MagicMock())
        assert Path(os.getcwd()).resolve() == start.resolve()

    @pytest.mark.parametrize(
        ("status", "exit_code"),
        [(3, 3), (0x7FFFFFFF, 0x7FFFFFFF), (0xC0000005, 0xC0000005 - (1 << 32))],
    )
    def test_windows_runs_the_target_as_a_child_and_exits_with_its_status(
        self, tmp_path, monkeypatch, status, exit_code
    ):
        """Windows has no exec: the caller stays alive until the target ends and
        exits with the target's status, and ``os.execve`` is never called."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        kcbin = target_bin(checkout.resolve())
        monkeypatch.setattr(sys, "argv", ["/other/bin/kirocrew", "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        monkeypatch.setattr(live_target_module.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(os, "chdir", MagicMock())
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        child = MagicMock()
        child.wait.side_effect = [KeyboardInterrupt, status]
        popen = MagicMock(return_value=child)
        monkeypatch.setattr(live_target_module.subprocess, "Popen", popen)
        monkeypatch.setattr(sys, "stdin", None)
        monkeypatch.setattr(sys, "stdout", MagicMock(fileno=MagicMock(return_value=11)))
        monkeypatch.setattr(sys, "stderr", MagicMock(fileno=MagicMock(side_effect=ValueError)))
        with pytest.raises(SystemExit) as exited:
            maybe_reexec(["gateway", "--port", "5476"])
        assert exited.value.code == exit_code
        mock_execve.assert_not_called()
        assert popen.call_args[0][0] == [str(kcbin), "gateway", "--port", "5476"]
        assert popen.call_args[1]["env"][EXEC_MARKER] == "1"
        # A redirected stream reaches the target; one this process lacks is left out.
        streams = [popen.call_args[1][name] for name in ("stdin", "stdout", "stderr")]
        assert streams == [None, 11, None]
        assert child.wait.call_count == 2  # a Ctrl+C keeps waiting

    def test_windows_target_that_cannot_start_takes_the_fail_safe(self, tmp_path, monkeypatch):
        """A target that cannot start takes the same fail-safe as a failed exec."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        start = tmp_path / "start"
        start.mkdir()
        monkeypatch.chdir(start)
        monkeypatch.setattr(sys, "argv", ["/other/bin/kirocrew", "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)
        monkeypatch.setattr(live_target_module.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            live_target_module.subprocess, "Popen", MagicMock(side_effect=OSError("no start"))
        )
        log = MagicMock()
        assert maybe_reexec(["gateway"], log=log) is False
        assert Path(os.getcwd()).resolve() == start.resolve()
        messages = [c[0][0] % c[0][1:] for c in log.warning.call_args_list]
        assert any("could not execute the live target" in m for m in messages), messages

    def test_chdir_failure_warned_but_exec_still_happens(self, tmp_path, monkeypatch):
        """A cwd we cannot enter is warned, not fatal — the exec still fires."""
        checkout = _make_valid_checkout(tmp_path)
        write_target(checkout)
        monkeypatch.setattr(sys, "argv", ["/other/bin/kirocrew", "gateway"])
        monkeypatch.delenv(EXEC_MARKER, raising=False)

        def chdir_fail(path):
            raise OSError("permission denied")

        monkeypatch.setattr(os, "chdir", chdir_fail)
        mock_execve = MagicMock()
        monkeypatch.setattr(os, "execve", mock_execve)
        log = MagicMock()
        maybe_reexec(["gateway"], log=log)
        # The exec was still attempted despite chdir failure
        mock_execve.assert_called_once()
        # A warning was emitted about chdir
        warn_calls = [c for c in log.warning.call_args_list if "chdir" in (c[0][0] % c[0][1:])]
        assert len(warn_calls) >= 1


# ─── Security ratchet ──────────────────────────────────────────────────────


class TestSecurityRatchet:
    """The pointer file is keystone-fenced — a security property, not an impl detail."""

    def test_live_target_json_in_sensitive_home_dirs_both_prefixes(self):
        """live_target.json must be protected under both crew-home prefixes."""
        from kiro_crew import security

        dirs = security.sensitive_home_dirs()
        prefixes = security.crew_home_prefixes()
        # Must be at least .kiro/crew and .kirocrew
        assert len(prefixes) >= 2
        for prefix in prefixes:
            expected = f"{prefix}/{_FILENAME}"
            assert expected in dirs, (
                f"{expected!r} missing from sensitive_home_dirs() — "
                f"the live-target pointer is unprotected under the {prefix!r} prefix"
            )
