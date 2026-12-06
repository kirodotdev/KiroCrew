"""A Windows run's completion message lists the drive-letter files its result names."""

from __future__ import annotations

import pytest

from conftest import assert_rejected_without_backtracking
from kiro_crew import platform_compat
from kiro_crew.dashboard.workflow_inject import _collect_artifact_paths, _summarize


def _paths(value: object) -> list[str]:
    out: list[str] = []
    _collect_artifact_paths(value, out)
    return out


@pytest.fixture
def windows_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("wrote C:\\work\\out\\report.md", "C:\\work\\out\\report.md"),
        ("wrote C:/work/out/report.md", "C:/work/out/report.md"),
        ("wrote D:\\data\\a+b\\report.md.", "D:\\data\\a+b\\report.md"),
        ("wrote C:\\report.md", "C:\\report.md"),
        ("wrote C:\\work\\Año Nuevo\\out\\r.md", "C:\\work\\Año Nuevo\\out\\r.md"),
        ("wrote C:\\work\\a b\\c.json next", "C:\\work\\a b\\c.json"),
        ("wrote C:\\a\\b.c\\d.md", "C:\\a\\b.c\\d.md"),
        ("wrote C:/Program Files (x86)/app/r.md", "C:/Program Files (x86)/app/r.md"),
        ("wrote C:\\Program Files (x86)\\app\\r.md", "C:\\Program Files (x86)\\app\\r.md"),
        ("wrote C:\\Users\\RUNNER~1\\Temp\\r.md", "C:\\Users\\RUNNER~1\\Temp\\r.md"),
        ("Updated C:\\repo\\src\\main.py and test\\test_main.py", "C:\\repo\\src\\main.py"),
        ("Saved to C:\\work\\notes.md. Next see docs\\x.md", "C:\\work\\notes.md"),
    ],
    ids=[
        "backslash",
        "forward-slash",
        "other-drive-plus",
        "drive-root",
        "accent-space",
        "space",
        "dotted-folder",
        "parentheses-forward",
        "parentheses-backslash",
        "short-name",
        "prose-then-relative-path",
        "sentence-then-relative-path",
    ],
)
def test_a_drive_letter_file_is_listed_whole(
    windows_gateway: None, text: str, expected: str
) -> None:
    assert _paths(text) == [expected]


def test_a_posix_file_is_still_listed_beside_a_drive_letter_file(windows_gateway: None) -> None:
    assert _paths("C:\\a\\x.md and /mnt/c/b/y.md") == ["C:\\a\\x.md", "/mnt/c/b/y.md"]


@pytest.mark.parametrize(
    "text",
    [
        "see C:\\work\\folder",
        "C:\\ no file here",
        "a:b\\c",
        "read https://example.com/files/report.md",
        "the ratio was 16:9/4.5 and 4:3",
        "met at 10:30\\notes.md and 9:15/plan.md",
        "read https://host/C:/work/out/report.md",
        "read file:///C:/work/out/report.md",
        "wrote C:\\work\\my report.md",
    ],
    ids=[
        "folder",
        "bare-drive",
        "ratio-like",
        "url",
        "ratio",
        "time",
        "url-drive-segment",
        "file-url",
        "file-name-with-space",
    ],
)
def test_text_that_is_not_a_file_path_lists_nothing(windows_gateway: None, text: str) -> None:
    assert _paths(text) == []


def test_the_completion_message_lists_a_drive_letter_file(windows_gateway: None) -> None:
    snapshot = {
        "name": "report",
        "run_id": "wf_1",
        "status": "finished",
        "result": {"summary": "x" * 5000, "file": "C:\\work\\out\\report.md"},
    }
    assert "- `C:\\work\\out\\report.md`" in _summarize(snapshot)


def test_a_posix_gateway_reads_paths_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _paths("wrote /srv/u/out/report.md") == ["/srv/u/out/report.md"]
    assert _paths("wrote C:\\work\\out\\report.md") == []


@pytest.mark.parametrize(
    "unit",
    ["a ", "a\\", ".-", "C:\\a ", "a a\\", "(a) ", "a.~"],
    ids=[
        "spaced-words",
        "folders",
        "dotted",
        "repeated-drives",
        "spaced-folders",
        "parentheses",
        "short-name",
    ],
)
def test_a_long_path_with_no_file_is_rejected_without_backtracking(
    windows_gateway: None, unit: str
) -> None:
    def reject(text: str) -> None:
        assert _paths(text) == []

    assert_rejected_without_backtracking(reject, lambda n: "C:\\" + unit * n + " !")
