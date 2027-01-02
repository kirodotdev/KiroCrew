"""A steering key with a drive or stream in it never leaves the steering root on Windows."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.handlers import steering


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(steering, "_IS_WINDOWS", True)


@pytest.mark.parametrize(
    "key",
    ["user/C:/x.md", "user/C:x.md", "workspace/sub/D:/x.md", "user/notes.md:evil.md"],
)
def test_a_windows_key_with_a_drive_or_stream_is_refused(windows, key):
    assert steering._split_key(key) is None


@pytest.mark.parametrize(
    ("key", "parts"),
    [
        ("user/steering/team.md", ("user", "steering/team.md")),
        ("workspace/sub/dir/notes.md", ("workspace", "sub/dir/notes.md")),
    ],
)
def test_a_plain_windows_key_still_splits(windows, key, parts):
    assert steering._split_key(key) == parts


def test_a_posix_name_with_a_colon_still_splits(monkeypatch):
    monkeypatch.setattr(steering, "_IS_WINDOWS", False)
    assert steering._split_key("user/notes:2024.md") == ("user", "notes:2024.md")


def test_a_plain_key_still_resolves_under_the_root(monkeypatch, tmp_path):
    root = tmp_path / "steering"
    root.mkdir()
    (root / "team.md").write_text("# Team\n", encoding="utf-8")
    monkeypatch.setattr(steering, "steering_roots", lambda *a: [("workspace", root)])
    resolved = steering.resolve_steering_file("workspace/team.md", tmp_path)
    assert resolved is not None
    assert resolved.resolve() == (root / "team.md").resolve()
