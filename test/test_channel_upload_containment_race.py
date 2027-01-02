"""The channel upload gate reads the file it checked: a swap after the check is refused."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from kiro_crew.dashboard.handlers import files
from kiro_crew.sel import _redact_and_clip
from kiro_crew.testing.links import make_dir_link

#: What a volume with no such link (exFAT, FAT32, some shares) answers.
_UNSUPPORTED_ERRNOS = {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS}
_UNSUPPORTED_WINERRORS = {1, 50}  # ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED


def _link_or_skip(make, link: Path, target: Path) -> None:
    """Make *link*, or skip when this volume cannot hold that kind of link."""
    try:
        make(link, target)
    except OSError as exc:
        if exc.errno in _UNSUPPORTED_ERRNOS or getattr(exc, "winerror", None) in (
            _UNSUPPORTED_WINERRORS
        ):
            pytest.skip(f"this volume cannot make the link ({exc})")
        raise


def _dir_link(link: Path, target: Path) -> None:
    _link_or_skip(make_dir_link, link, target)


def _hard_link(link: Path, target: Path) -> None:
    _link_or_skip(lambda new, old: os.link(old, new), link, target)


_HIDDEN = b"hosts:\n  github.com:\n    user: someone\n"


@pytest.fixture
def roots(tmp_path, monkeypatch):
    outbox = tmp_path / "outbox"
    workspace = tmp_path / "workspace"
    hidden = tmp_path / "home" / ".config" / "gh" / "hosts.yml"
    for d in (outbox, workspace, hidden.parent):
        d.mkdir(parents=True)
    hidden.write_bytes(_HIDDEN)
    denials: list[str] = []

    class _Sel:
        def log_tool_invocation(self, **kwargs: object) -> None:
            denials.append(str(kwargs.get("error")))

    monkeypatch.setattr(files, "_sel", lambda: _Sel())
    monkeypatch.setattr(files.config_loader, "outbox_dir", lambda: outbox)
    monkeypatch.setattr(files.config_loader, "workspace_root", lambda: workspace)
    return outbox, workspace, hidden, denials


def _gate(path: Path, name: str = "report.txt"):
    return files._gate_upload_file(str(path), name, tool_kind="channel")


def test_a_folder_swapped_for_a_link_after_the_check_is_refused(roots, monkeypatch):
    outbox, workspace, hidden, denials = roots
    _dir_link(outbox / "probe", hidden.parent)  # skips here, not inside the gate
    if os.name == "nt":
        os.rmdir(outbox / "probe")  # a junction is removed as a folder
    else:
        (outbox / "probe").unlink()
    folder = outbox / "gh"
    folder.mkdir()
    report = folder / hidden.name
    report.write_bytes(b"weekly numbers\n")

    def swap_then_answer():
        # Runs during the containment check, after the path was resolved.
        report.unlink()
        folder.rmdir()
        make_dir_link(folder, hidden.parent)
        return workspace

    monkeypatch.setattr(files.config_loader, "workspace_root", swap_then_answer)
    response, resolved, raw = _gate(report)
    assert response is not None and 400 <= response.status < 500
    assert raw is None
    assert denials


def test_a_plain_outbox_file_still_uploads(roots):
    outbox, _workspace, _hidden, _denials = roots
    (outbox / "report.txt").write_bytes(b"weekly numbers\n")
    response, _resolved, raw = _gate(outbox / "report.txt")
    assert response is None and raw == b"weekly numbers\n"


def test_a_workspace_file_still_uploads(roots):
    _outbox, workspace, _hidden, _denials = roots
    (workspace / "notes.md").write_bytes(b"# notes\n")
    response, _resolved, raw = _gate(workspace / "notes.md", "notes.md")
    assert response is None and raw == b"# notes\n"


def test_a_link_to_another_workspace_folder_still_uploads(roots):
    _outbox, workspace, _hidden, _denials = roots
    (workspace / "docs").mkdir()
    (workspace / "docs" / "real.md").write_bytes(b"# real\n")
    _dir_link(workspace / "alias", workspace / "docs")
    response, _resolved, raw = _gate(workspace / "alias" / "real.md", "real.md")
    assert response is None and raw == b"# real\n"


def test_a_hardlinked_workspace_file_still_uploads(roots):
    _outbox, workspace, _hidden, _denials = roots
    (workspace / "a.md").write_bytes(b"# a\n")
    _hard_link(workspace / "b.md", workspace / "a.md")
    response, _resolved, raw = _gate(workspace / "b.md", "b.md")
    assert response is None and raw == b"# a\n"


def test_a_missing_file_is_a_4xx_with_an_audit_row(roots):
    outbox, _workspace, _hidden, denials = roots
    response, _resolved, raw = _gate(outbox / "gone.txt")
    assert response is not None and 400 <= response.status < 500
    assert raw is None and denials


def test_a_path_with_a_null_character_is_a_4xx_with_an_audit_row(roots):
    outbox, _workspace, _hidden, denials = roots
    response, resolved, raw = _gate(outbox / "report\0.txt")
    assert response is not None and 400 <= response.status < 500
    assert resolved is None and raw is None
    assert len(denials) == 1


def test_an_unresolvable_path_keeps_credentials_out_of_the_audit_row(roots):
    outbox, _workspace, _hidden, denials = roots
    token = "FAKE-TOKEN-FOR-TEST-ONLY-" + "0" * 10
    response, _resolved, _raw = _gate(outbox / f"report\0Authorization:\tBearer {token}")
    assert response is not None and response.status == 403
    stored = [_redact_and_clip(error) for error in denials]
    assert not any(token in error for error in stored)
    assert stored == ["path_unresolvable"]


@pytest.mark.skipif(os.name == "nt", reason="resolve() can return a link loop there unrefused")
def test_a_link_that_points_at_itself_is_a_403_with_an_audit_row(roots):
    _outbox, workspace, _hidden, denials = roots
    loop = workspace / "loop.txt"
    _link_or_skip(Path.symlink_to, loop, loop)
    response, resolved, raw = _gate(loop)
    assert response is not None and response.status == 403
    assert resolved is None and raw is None
    assert denials == ["path_unresolvable"]


@pytest.mark.parametrize("error", [OSError, RuntimeError, ValueError])
def test_a_path_that_cannot_be_resolved_is_a_403_with_an_audit_row(roots, monkeypatch, error):
    outbox, _workspace, _hidden, denials = roots
    report = outbox / "report.txt"
    report.write_bytes(b"weekly numbers\n")
    real_resolve = Path.resolve

    def resolve(self, strict=False):
        if self == report:
            raise error("cannot resolve")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    response, resolved, raw = _gate(report)
    assert response is not None and response.status == 403
    assert resolved is None and raw is None
    assert denials == ["path_unresolvable"]


def test_a_link_out_of_both_roots_is_still_refused(roots):
    outbox, _workspace, hidden, denials = roots
    _dir_link(outbox / "gh", hidden.parent)
    response, _resolved, raw = _gate(outbox / "gh" / hidden.name, "report.txt")
    assert response is not None and response.status == 403
    assert raw is None and denials
