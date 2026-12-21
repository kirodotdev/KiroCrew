"""``kirocrew workspace create`` over a config.json the locked write cannot read.

The locked write (``_locked_config_write``) re-reads config.json inside the
sidecar lock. A file that does not parse (a hand edit with a trailing comma,
an empty file, bytes that are not UTF-8, a JSON list) raises ``ConfigReadError``
there. The command must answer with one ``Error:`` line and exit 1, as
``kirocrew config set --file`` does for the same file, not a traceback, and it
must leave the file and the data home as they were.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import cli_commands  # noqa: F401  (bind the facade before patches)
from kiro_crew.cli import main

BROKEN = {
    "trailing_comma": b'{"workspaces": {"default": {"dir": "workspace"},}}',
    "empty": b"",
    "not_utf8": b'{"workspaces": {"d\xff": {}}}',
    "json_list": b"[]",
}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(h))
    return h


def _run(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> int:
    monkeypatch.setattr("sys.argv", ["kirocrew", *argv])
    with pytest.raises(SystemExit) as exc_info:
        main()
    return exc_info.value.code


@pytest.mark.parametrize("kind", sorted(BROKEN))
def test_create_over_unreadable_config_is_one_error_line(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    cfg = home / "config.json"
    cfg.write_bytes(BROKEN[kind])

    code = _run(monkeypatch, ["workspace", "create", "--name", "proj"])

    err = capsys.readouterr().err
    error_lines = [ln for ln in err.splitlines() if ln.startswith("Error:")]
    assert code == 1
    assert "Traceback" not in err
    assert len(error_lines) == 1, err
    assert "config at" in error_lines[0]
    # Nothing was written and no folder was made for an entry that does not exist.
    assert cfg.read_bytes() == BROKEN[kind]
    assert not (home / "workspace-proj").exists()


def test_copy_from_over_unreadable_config_leaves_no_staging(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The copy runs before the lock; the refused write must drop the staged copy."""
    cfg = home / "config.json"
    cfg.write_text(json.dumps({"workspaces": {"src": {"dir": "workspace-src"}}}), "utf-8")
    (home / "workspace-src").mkdir()
    (home / "workspace-src" / "a.txt").write_text("hello", "utf-8")
    # The snapshot load reads the good file; a hand edit saved while the copy
    # runs leaves the in-lock read a file that does not parse.
    import shutil

    real_copytree = shutil.copytree

    def _copy_then_break(*args, **kwargs):
        out = real_copytree(*args, **kwargs)
        cfg.write_bytes(BROKEN["trailing_comma"])
        return out

    monkeypatch.setattr(shutil, "copytree", _copy_then_break)

    code = _run(monkeypatch, ["workspace", "create", "--name", "dst", "--copy-from", "src"])

    err = capsys.readouterr().err
    assert code == 1
    assert "Traceback" not in err
    assert [ln for ln in err.splitlines() if ln.startswith("Error:")]
    leftovers = sorted(
        p.name for p in home.iterdir() if p.name.startswith((".workspace-dst", "workspace-dst"))
    )
    assert leftovers == []


def test_readable_config_still_creates(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A readable file is still written and the folder made."""
    cfg = home / "config.json"
    cfg.write_text(json.dumps({"workspaces": {"default": {"dir": "workspace"}}}), "utf-8")
    monkeypatch.setattr("sys.argv", ["kirocrew", "workspace", "create", "--name", "proj"])
    main()
    assert "Created workspace: proj" in capsys.readouterr().out
    stored = json.loads(cfg.read_text("utf-8"))
    assert stored["workspaces"]["proj"] == {"dir": "workspace-proj"}
    assert (home / "workspace-proj").is_dir()
