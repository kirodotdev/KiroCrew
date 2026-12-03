"""The level-21 backend SDK names (``kiro_crew.apps.backend_sdk``): each one by reference.

What is pinned: every name is published at seam level 21; each function forwards to
the gateway's own owner, looked up at call time, with the caller's arguments and
nothing added; each constant is the gateway's own object; and a signature carries no
parameter the private owner offers beyond what the apps use. A few real calls show the
answer is the owner's.
"""

from __future__ import annotations

import inspect
import os
import stat
from pathlib import Path

import pytest

from kiro_crew import atomic_write, constants, git_worktree_scope, platform_compat, security
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.messaging import split

#: Public name -> the submodule that binds it, for every level-21 name.
_LEVEL_21 = {
    "read_bytes_with_retry": "files",
    "replace_with_retry": "files",
    "rename_with_retry": "files",
    "restrict_to_owner": "files",
    "redact_local_paths": "redaction",
    "WINDOWS_DEVICE_STEMS": "paths",
    "worktree_probe_failure_is_empty_scope": "git_scope",
    "open_file_no_reparse": "pinned_leaf",
    "rename_noreplace": "pinned_leaf",
    "RENAME_NOREPLACE_AVAILABLE": "pinned_leaf",
    "iter_fence_spans": "markdown",
}


# ── the batch and its level ─────────────────────────────────────────────────


def test_every_name_of_the_batch_is_published_at_level_twenty_one() -> None:
    for name, submodule in _LEVEL_21.items():
        assert sdk._LAZY_EXPORTS[name] == submodule, name
        assert sdk._EXPORT_LEVELS[name] == 21, name
        assert name in sdk.__all__, name
    assert sdk.SDK_LEVEL >= 21


def test_the_constants_are_the_gateway_objects() -> None:
    assert sdk.WINDOWS_DEVICE_STEMS is constants.WINDOWS_DEVICE_STEMS
    assert sdk.RENAME_NOREPLACE_AVAILABLE is bool(platform_compat.RENAME_NOREPLACE_AVAILABLE)


@pytest.mark.parametrize(
    "name, parameters",
    [
        ("read_bytes_with_retry", ["path", "max_bytes"]),
        ("replace_with_retry", ["src", "dst"]),
        ("rename_with_retry", ["src", "dst"]),
        ("restrict_to_owner", ["path"]),
        ("redact_local_paths", ["text"]),
        ("worktree_probe_failure_is_empty_scope", ["gitdir", "base"]),
        ("open_file_no_reparse", ["path", "nonblocking"]),
        ("rename_noreplace", ["src", "dst", "src_dir_fd", "dst_dir_fd"]),
        ("iter_fence_spans", ["text"]),
    ],
)
def test_a_signature_carries_only_the_parameters_the_apps_use(name, parameters) -> None:
    # The private ``replace_with_retry`` also takes ``budget_s`` and the private
    # ``open_file_no_reparse`` takes ``links_only`` and ``deny_write``; none is offered.
    assert list(inspect.signature(getattr(sdk, name)).parameters) == parameters


# ── each function forwards to its owner at call time ────────────────────────


def _recorder(calls: list, answer=None):
    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return answer

    return record


def test_the_retries_forward_to_the_atomic_write_owner(monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(atomic_write, "read_bytes_with_retry", _recorder(calls, b"held"))
    monkeypatch.setattr(atomic_write, "replace_with_retry", _recorder(calls))
    monkeypatch.setattr(atomic_write, "rename_with_retry", _recorder(calls))

    assert sdk.read_bytes_with_retry("a.json", max_bytes=9) == b"held"
    sdk.replace_with_retry("tmp", "dst")
    sdk.rename_with_retry("old", "new")

    assert calls == [
        (("a.json",), {"max_bytes": 9}),
        (("tmp", "dst"), {}),
        (("old", "new"), {}),
    ]


def test_the_platform_names_forward_to_the_platform_compat_owner(monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(platform_compat, "restrict_to_owner", _recorder(calls))
    monkeypatch.setattr(platform_compat, "open_file_no_reparse", _recorder(calls, 7))
    monkeypatch.setattr(platform_compat, "rename_noreplace", _recorder(calls))

    sdk.restrict_to_owner("secret")
    assert sdk.open_file_no_reparse("note.md", nonblocking=True) == 7
    sdk.rename_noreplace("staged", "final", src_dir_fd=3, dst_dir_fd=4)

    assert calls == [
        (("secret",), {}),
        (("note.md",), {"nonblocking": True}),
        (("staged", "final"), {"src_dir_fd": 3, "dst_dir_fd": 4}),
    ]


def test_the_text_and_git_names_forward_to_their_owners(monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(security, "redact_local_paths", _recorder(calls, ("clean", ["n"])))
    monkeypatch.setattr(
        git_worktree_scope, "worktree_probe_failure_is_empty_scope", _recorder(calls, True)
    )
    monkeypatch.setattr(split, "iter_fence_spans", _recorder(calls, iter([(0, 3)])))

    assert sdk.redact_local_paths("raw") == ("clean", ["n"])
    assert sdk.worktree_probe_failure_is_empty_scope("/repo/.git\n", "/repo") is True
    assert list(sdk.iter_fence_spans("```")) == [(0, 3)]

    assert calls == [
        (("raw",), {}),
        (("/repo/.git\n", "/repo"), {}),
        (("```",), {}),
    ]


# ── the answers are the owner's ─────────────────────────────────────────────


def test_read_bytes_with_retry_reads_and_bounds_the_read(tmp_path) -> None:
    target = tmp_path / "store.json"
    target.write_bytes(b"0123456789")
    assert sdk.read_bytes_with_retry(target) == b"0123456789"
    assert sdk.read_bytes_with_retry(str(target), max_bytes=4) == b"0123"
    with pytest.raises(FileNotFoundError):
        sdk.read_bytes_with_retry(tmp_path / "absent.json")


def test_replace_and_rename_with_retry_move_the_file(tmp_path) -> None:
    staged, target = tmp_path / "staged", tmp_path / "target"
    staged.write_text("new", encoding="utf-8")
    target.write_text("old", encoding="utf-8")
    sdk.replace_with_retry(staged, target)
    assert target.read_text(encoding="utf-8") == "new" and not staged.exists()

    moved = tmp_path / "moved"
    sdk.rename_with_retry(target, moved)
    assert moved.read_text(encoding="utf-8") == "new" and not target.exists()


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX mode bits")
def test_restrict_to_owner_makes_an_existing_file_owner_only(tmp_path) -> None:
    secret = tmp_path / "token"
    secret.write_text("x", encoding="utf-8")
    os.chmod(secret, 0o644)
    sdk.restrict_to_owner(secret)
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600


def test_redact_local_paths_removes_a_host_path_and_quotes_none_of_it() -> None:
    text = "[Errno 2] No such file or directory: '/home/someone/.kiro/crew/vaults/v1'"
    redacted, notes = sdk.redact_local_paths(text)
    assert "/home/someone" not in redacted
    assert redacted == security.redact_local_paths(text)[0]
    assert notes and all("someone" not in note for note in notes)


def test_windows_device_stems_hold_the_reserved_names() -> None:
    assert {"con", "nul", "com1", "lpt9"} <= sdk.WINDOWS_DEVICE_STEMS
    assert "com10" not in sdk.WINDOWS_DEVICE_STEMS


def test_the_empty_worktree_scope_is_only_an_absent_config_file(tmp_path) -> None:
    gitdir = tmp_path / ".git"
    gitdir.mkdir()
    assert sdk.worktree_probe_failure_is_empty_scope(f"{gitdir}\n", str(tmp_path)) is True
    (gitdir / "config.worktree").write_text("[core]\n", encoding="utf-8")
    assert sdk.worktree_probe_failure_is_empty_scope(f"{gitdir}\n", str(tmp_path)) is False
    assert sdk.worktree_probe_failure_is_empty_scope("", str(tmp_path)) is False


def test_iter_fence_spans_covers_a_fence_and_a_dangling_opener() -> None:
    text = "intro\n```\ncode\n```\nprose\n~~~\nopen"
    assert list(sdk.iter_fence_spans(text)) == list(split.iter_fence_spans(text))
    spans = list(sdk.iter_fence_spans(text))
    assert len(spans) == 2
    assert text[spans[0][0] : spans[0][1]] == "```\ncode\n```\n"
    assert spans[1][1] == len(text)


def test_open_file_no_reparse_reads_a_file_and_refuses_a_link_at_its_name(tmp_path) -> None:
    target = tmp_path / "decisions.json"
    target.write_text("{}", encoding="utf-8")
    fd = sdk.open_file_no_reparse(target, nonblocking=True)
    try:
        assert os.read(fd, 8) == b"{}"
    finally:
        os.close(fd)
    link = tmp_path / "link.json"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create a symlink")
    with pytest.raises(OSError):
        os.close(sdk.open_file_no_reparse(link))


@pytest.mark.skipif(
    not platform_compat.RENAME_NOREPLACE_AVAILABLE, reason="no atomic no-replace rename"
)
def test_rename_noreplace_publishes_and_never_replaces(tmp_path) -> None:
    (tmp_path / "staged").write_text("new", encoding="utf-8")
    (tmp_path / "taken").write_text("theirs", encoding="utf-8")
    dir_fd = os.open(tmp_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        with pytest.raises(FileExistsError):
            sdk.rename_noreplace("staged", "taken", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        assert (tmp_path / "taken").read_text(encoding="utf-8") == "theirs"
        sdk.rename_noreplace("staged", "final", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    assert Path(tmp_path / "final").read_text(encoding="utf-8") == "new"
    assert not (tmp_path / "staged").exists()
