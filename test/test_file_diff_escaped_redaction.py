"""A credential the view's own escaping or byte reading would hide is still masked.

The CSV cells view writes a newline inside a quoted field as the two characters
``\\n``, a workbook cell and an archive member's name are escaped the same way, and
the hex view reads bytes as Latin-1. Each would split or change a credential before
the pass after it runs. The owner's own view with a composed policy keeps that
policy's own patterns only, so the core detectors never refuse it.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import engine
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")

#: Opaque: it matches no token shape, only the ``Authorization: Bearer`` context.
_TOKEN = "q7Zk2Lm9Xp4Rt8Vw3Ny6Hb1Cd5Fg0Js"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


def _served(s: dict) -> str:
    return repr(s) + repr(engine.hunks_page(s["diff_id"], 0, 50))


def test_a_csv_credential_across_a_newline_inside_a_quoted_field_is_masked(repo: Path) -> None:
    f = _commit(repo, "a.csv", b"id,note\n")
    f.write_text(f'id,note\n1,"Authorization: Bearer\n{_TOKEN}"\n', encoding="utf-8")

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells", redactor=redact))

    assert s.get("reason") is None and s["view"] == "cells", s
    assert s["redacted"] is True
    assert _TOKEN not in _served(s)


def test_a_workbook_cell_holding_a_newline_credential_is_masked(repo: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active["A1"] = "x"
    f = repo / "a.xlsx"
    book.save(f)
    _git(repo, "add", "a.xlsx")
    _git(repo, "commit", "-m", "c")
    book.active["A1"] = f"Authorization: Bearer\n{_TOKEN}"
    book.save(f)

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells", redactor=redact))

    assert s.get("reason") is None and s["view"] == "cells", s
    assert _TOKEN not in _served(s)


def test_a_hex_view_refuses_a_utf8_credential_the_byte_pass_cannot_read(repo: Path) -> None:
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    hidden = f"Authorization: Bea\u200brer {_TOKEN}".encode()
    f.write_bytes(head + hidden + b"\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "wide_credential_detected",
    ), s


def test_a_hex_view_of_binary_bytes_with_a_masked_ascii_token_still_shows(repo: Path) -> None:
    # Non-ASCII bytes beside a credential the byte pass does mask are no refusal.
    head = b"\x00\x01\x02BIN\xc3\xa9\xff" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + f"Authorization: Bearer {_TOKEN}".encode() + b"\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert s.get("reason") is None and s["redacted"] is True, s


def test_an_archive_member_name_holding_a_newline_credential_is_masked(repo: Path) -> None:
    import zipfile

    f = repo / "a.zip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("readme.txt", "x")
    _git(repo, "add", "a.zip")
    _git(repo, "commit", "-m", "c")
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("readme.txt", "x")
        z.writestr(f"Authorization: Bearer\n{_TOKEN}", "y")

    s = engine.compute(engine.DiffRequest(path=str(f), view="listing", redactor=redact))

    assert s.get("reason") is None and s["view"] == "listing", s
    assert _TOKEN not in _served(s)


def test_a_refusal_detail_quoting_a_repository_key_is_redacted(repo: Path) -> None:
    # A filter driver named with a token: the refusal quotes the key it found.
    token = github_classic(seed=931)
    f = _commit(repo, "a.txt", b"one\n")
    _git(repo, "config", f"filter.{token}.clean", "cat")
    f.write_bytes(b"two\n")

    shown = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))

    assert shown.get("reason") == "unsafe_repo_driver", shown
    assert token not in repr(shown)
    owner = engine.compute(engine.DiffRequest(path=str(f)))
    assert owner.get("reason") == "unsafe_repo_driver"


def _owner_view_pass(text: str) -> str:
    """A composed policy's owner-view pass with no pattern of its own."""
    return text


_owner_view_pass.redaction_mode = engine.REDACTION_OWNER_VIEW  # type: ignore[attr-defined]


def test_the_owner_view_pass_never_refuses_media_for_the_core_detectors(repo: Path) -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><desc>a</desc></svg>\n'
    f = _commit(repo, "a.svg", svg)
    f.write_bytes(
        b'<svg xmlns="http://www.w3.org/2000/svg"><desc>Authorization: Bearer '
        + _TOKEN.encode()
        + b"</desc></svg>\n"
    )

    owner = engine.compute(engine.DiffRequest(path=str(f), redactor=_owner_view_pass))
    assert owner["view"] == "media" and owner.get("reason") is None, owner
    others = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))
    assert others.get("reason_detail") == "media_credential_detected", others
