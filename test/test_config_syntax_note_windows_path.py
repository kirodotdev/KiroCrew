"""The config syntax bell note shows a Windows config path as it is on disk.

The bell's detail panel renders a note body as CommonMark, where a backslash before
ASCII punctuation is an escape. The default Windows data home is
``%USERPROFILE%\\.kiro\\crew``, so a bare path in the body shows without the
backslash before ``.kiro``: a folder that does not exist. The bell's one-line
preview keeps a code span's text as written (``website/src/test/notifMeta.stripMd.test.ts``),
so a path set as code reads the same in both places. Pure logic: Windows path
objects and the CommonMark renderer the package already ships (``markdown-it-py``),
so it runs the same on every OS. The last test reads a real file through the watcher,
in a folder whose path puts a backslash before punctuation on every OS.
"""

from __future__ import annotations

import html
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
from markdown_it import MarkdownIt

from kiro_crew.config import live, loader, loosening_provenance, syntax_report
from kiro_crew.config.syntax_report import ConfigSyntaxError
from kiro_crew.notifications import config_syntax_note
from kiro_crew.notifications.bus import NotificationBus

HOMES = [
    pytest.param(r"C:\work\me\.kiro\crew", id="default-home"),
    pytest.param(r"D:\crew", id="no-punctuation-after-a-backslash"),
    pytest.param(r"\\server\share\crew", id="unc-share"),
    pytest.param(r"C:\work\o`me\.kiro\crew", id="backtick-in-a-folder"),
]


def _shown(markdown: str) -> str:
    """The text a CommonMark renderer shows for *markdown*, tags dropped."""
    return html.unescape(re.sub(r"<[^>]+>", "", MarkdownIt("commonmark").render(markdown)))


def _error(path: PureWindowsPath | PurePosixPath, **kw: object) -> ConfigSyntaxError:
    return ConfigSyntaxError(
        path=path,  # type: ignore[arg-type]
        line=3,
        column=5,
        message="Expecting ',' delimiter",
        fix="add a comma at the end of line 2",
        **kw,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("home", HOMES)
def test_the_start_note_shows_each_windows_path_it_names(home: str) -> None:
    base, local = PureWindowsPath(home, "config.json"), PureWindowsPath(home, "config.local.json")
    errors = [
        _error(base, backup=PureWindowsPath(home, "config.json.bak")),
        _error(local, overlay=True),
    ]

    shown = _shown(config_syntax_note.note_body(errors))

    for sentence in (f"{base} has a JSON", f"{base}.bak; it may be", f"{local} has a JSON"):
        assert sentence in shown, f"{sentence!r} not shown in: {shown!r}"
    # The terminal and the log keep the bare path.
    assert f"{base} has a JSON" in errors[0].explain()


def test_a_posix_path_is_left_as_it_was() -> None:
    path = PurePosixPath("/work/me/.kiro/crew/config.json")
    err = _error(path, backup=PurePosixPath(f"{path}.bak"))

    body = config_syntax_note.note_body([err])

    assert body == err.explain().replace("\n", "\n\n")


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(
            PureWindowsPath(r" C:\work\me\.kiro\crew\config.json "), id="space-at-both-edges"
        ),
        pytest.param(
            PureWindowsPath(r"C:\work\me\.kiro\crew\config.json`"), id="backtick-at-an-edge"
        ),
    ],
)
def test_a_path_with_a_space_or_backtick_at_its_edge_shows_as_written(
    path: PureWindowsPath,
) -> None:
    # CommonMark drops one space from each end of a code span whose text starts and
    # ends with one, and a backtick at either end of the text would join the fence.
    shown = _shown(config_syntax_note.note_body([_error(path)]))

    assert f"{path} has a JSON" in shown, f"{path!r} not shown in: {shown!r}"


class _State:
    """What the note publisher reads off the dashboard state: the log and the bus."""

    def __init__(self) -> None:
        self._notification_log: list[dict] = []
        self.notification_bus = NotificationBus(sink=self._notification_log.append)

    async def dismiss_notification(self, *, source: str, key: str) -> tuple[bool, bool]:
        self._notification_log[:] = [n for n in self._notification_log if n.get("key") != key]
        return True, True


@pytest.mark.parametrize("home", HOMES)
@pytest.mark.asyncio
async def test_the_live_note_shows_each_windows_path_it_names(
    monkeypatch: pytest.MonkeyPatch, home: str
) -> None:
    """The running watcher's note, as ``publish_tear`` stores it for a save that tears."""
    base, local = PureWindowsPath(home, "config.json"), PureWindowsPath(home, "config.local.json")
    monkeypatch.setattr(syntax_report, "config_path", lambda: base)
    monkeypatch.setattr(syntax_report, "config_local_path", lambda: local)
    tear = (
        syntax_report.position_sentence(base, 3, 5, "Expecting ',' delimiter"),
        f"{local} is not a JSON object.",
    )
    state = _State()

    assert await config_syntax_note.publish_tear(state, tear) is True
    # The same tear again rings nothing: its body is the same.
    assert await config_syntax_note.publish_tear(state, tear) is False

    (note,) = state._notification_log
    shown = _shown(note["body"])
    assert f"{base} has a JSON" in shown, shown
    assert f"{local} is not a JSON object." in shown, shown


@pytest.mark.asyncio
async def test_the_live_note_shows_the_path_the_watchers_own_sentence_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watcher names the file it read, and the note sets that same path as code:
    both read ``config_path`` through ``loader_locations``. A folder name holds the
    backslash on POSIX; on Windows it is the separator before ``.kiro``."""
    home = tmp_path / ("x\\.kiro" if os.sep == "/" else ".kiro")
    home.mkdir()
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    # The probe adds each torn file to a record kept until restart.
    monkeypatch.setattr(live, "_TORN_FILES", frozenset())
    path = home / "config.json"
    path.write_text('{\n  "agent": {}\n  "dashboard": {}\n}\n', encoding="utf-8")

    tear = live.ConfigWatch._document_tear()
    state = _State()

    assert tear == (syntax_report.position_sentence(path, 3, 3, "Expecting ',' delimiter"),)
    assert await config_syntax_note.publish_tear(state, tear) is True
    (note,) = state._notification_log
    assert note["title"] == "A config file does not parse; your last edit is not applied"
    shown = _shown(note["body"])
    assert f"{path} has a JSON syntax error on line 3, column 3" in shown, shown
