"""Deleting a chat with thread replies on a data home that cannot hard-link.

FAT and exFAT answer ``link()`` with EPERM. The delete moves the thread sidecar
aside with a link; on such a home it falls back to the atomic no-replace rename,
which is just as exclusive, and refuses the delete exactly as before when that
rename is missing or the link failed for any other reason.
"""

from __future__ import annotations

import errno
import os

import pytest
from chat_test_helpers import _make_state

from kiro_crew import history_projection, platform_compat
from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.members import DM_SLOT_MODE

pytestmark = pytest.mark.skipif(
    not platform_compat.IS_POSIX or not platform_compat.RENAME_NOREPLACE_AVAILABLE,
    reason="the link-or-rename move aside is the POSIX path",
)


def _chat_with_a_reply(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("member-radar", agent="Radar", mode=DM_SLOT_MODE)
    row = slot.append("assistant", "Overnight triage: one needs you.", broadcast=False)
    log = state.conversation_log
    key = slot_history_key(slot)
    mid = row["meta"]["mid"]
    log.append(key, "assistant", row["content"], mid=mid)
    assert (
        log.append_thread_reply(
            key,
            mid,
            chat_threads._new_reply("user", "kept"),
            max_replies=500,
            max_total=5000,
            expected_created_at=log.thread_transcript_identity(key),
        )
        == "ok"
    )
    return log, key, mid, log.threads_sidecar_path(key)


def _refuse_sidecar_links(monkeypatch, err: int) -> None:
    """``os.link`` fails with *err* for the sidecar move only, as a FAT driver would."""
    real_link = os.link

    def _link(src, dst, *args, **kwargs):
        if ".deleting-" in os.fspath(dst):
            raise OSError(err, os.strerror(err), os.fspath(dst))
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(history_projection.os, "link", _link)


def _skip_unless_noreplace_rename_works_in(directory) -> None:
    """The syscall can exist while the mount under *directory* (NFS) refuses it."""
    (directory / "probe-src").write_text("", encoding="utf-8")
    fd = os.open(directory, os.O_RDONLY)
    try:
        platform_compat.rename_noreplace("probe-src", "probe-dst", src_dir_fd=fd, dst_dir_fd=fd)
    except NotImplementedError:
        pytest.skip("this filesystem refuses a no-replace rename")
    finally:
        os.close(fd)


def test_a_chat_with_replies_is_deleted_where_links_are_unsupported(tmp_path, monkeypatch):
    probe_dir = tmp_path / "probe"
    probe_dir.mkdir()
    _skip_unless_noreplace_rename_works_in(probe_dir)
    log, key, _mid, sidecar = _chat_with_a_reply(tmp_path)
    transcript = log._path(key)
    _refuse_sidecar_links(monkeypatch, errno.EPERM)
    assert log.delete_session(key) is True
    assert not transcript.exists() and not sidecar.exists()
    assert not list(sidecar.parent.glob("*.deleting-*"))


def test_the_rename_fallback_never_writes_over_a_leftover(tmp_path, monkeypatch):
    log, key, mid, sidecar = _chat_with_a_reply(tmp_path)
    monkeypatch.setattr(history_projection.secrets, "token_hex", lambda n: "feedface")
    leftover = sidecar.with_name(f"{sidecar.name}.deleting-{os.getpid()}-feedface")
    leftover.write_text('{"older": "replies"}', encoding="utf-8")
    _refuse_sidecar_links(monkeypatch, errno.EPERM)
    assert log.delete_session(key) is False
    assert leftover.read_text(encoding="utf-8") == '{"older": "replies"}'
    assert sidecar.exists() and log._path(key).exists()
    assert log.read_threads(key)[mid][0]["content"] == "kept"


def test_a_directory_at_the_sidecar_path_is_never_moved_aside(tmp_path, monkeypatch):
    """Linux answers ``link()`` on a directory with EPERM too; the rename fallback
    must not move one, because the purge cannot unlink it after the transcript went."""
    log, key, _mid, sidecar = _chat_with_a_reply(tmp_path)
    sidecar.unlink()
    sidecar.mkdir()
    (sidecar / "inside").write_text("x", encoding="utf-8")
    _refuse_sidecar_links(monkeypatch, errno.EPERM)
    assert log.delete_session(key) is False
    assert log._path(key).exists() and (sidecar / "inside").exists()
    assert not list(sidecar.parent.glob("*.deleting-*"))


@pytest.mark.parametrize("cause", ["no_noreplace_rename", "link_error_not_unsupported"])
def test_the_delete_is_still_refused_without_a_safe_move(tmp_path, monkeypatch, cause):
    log, key, mid, sidecar = _chat_with_a_reply(tmp_path)
    if cause == "no_noreplace_rename":
        _refuse_sidecar_links(monkeypatch, errno.EPERM)

        def _missing(*args, **kwargs):
            raise NotImplementedError("atomic no-replace rename is unavailable")

        monkeypatch.setattr(history_projection.platform_compat, "rename_noreplace", _missing)
    else:
        _refuse_sidecar_links(monkeypatch, errno.EIO)
    assert log.delete_session(key) is False
    assert sidecar.exists() and log._path(key).exists()
    assert log.read_threads(key)[mid][0]["content"] == "kept"
    assert not list(sidecar.parent.glob("*.deleting-*"))
