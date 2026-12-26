"""``kirocrew config set`` on a key that is not list-typed: a JSON escape is not a path.

A shell passes the backslashes of a typed Windows path through unchanged, and JSON
reads the ``\\t`` and ``\\n`` of ``C:\\temp\\new.pem`` as a tab and a line feed. A
value whose strings hold a control character after JSON read it is refused before
anything is written, as a list item is (``test_cli_config_set_lists.py``).

Every test writes under a temp data home; none touches ``~/.kiro/crew``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _config_cmd

TYPED_ENV = r'{"NODE_EXTRA_CA_CERTS": "C:\temp\new.pem"}'
DOUBLED_ENV = r'{"NODE_EXTRA_CA_CERTS": "C:\\temp\\new.pem"}'


def _set(home: Path, key: str, value: str, *, local: bool = False) -> None:
    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_path", return_value=home / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    return d


def _refused(home: Path, key: str, value: str, *, local: bool = False, capsys) -> str:
    with pytest.raises(SystemExit) as exc:
        _set(home, key, value, local=local)
    assert exc.value.code == 1
    return capsys.readouterr().err


@pytest.mark.parametrize("local", [False, True])
def test_an_escaped_path_in_an_object_is_refused_and_writes_nothing(home, capsys, local):
    _set(home, "agent.streaming", "false", local=local)
    target = home / ("config.local.json" if local else "config.json")
    before = target.read_text(encoding="utf-8")
    err = _refused(home, "agent.env", TYPED_ENV, local=local, capsys=capsys)
    assert target.read_text(encoding="utf-8") == before
    assert "agent.env: the value holds a control character" in err
    assert 'kirocrew config set agent.env \'{"NAME": "C:\\\\tools"}\'' in err
    assert "--value-base64=<token>" in err
    assert "kirocrew config edit" in err


def test_the_doubled_backslash_form_stores_the_typed_path(home):
    _set(home, "agent.env", DOUBLED_ENV)
    stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert stored["agent"]["env"] == {"NODE_EXTRA_CA_CERTS": "C:\\temp\\new.pem"}


def test_an_escaped_object_key_is_refused_before_the_path_check(home, capsys):
    err = _refused(home, "aws.project_profiles", r'{"D:\repos\new": "dev"}', capsys=capsys)
    assert "the value holds a control character" in err
    assert "absolute directory path" not in err
    assert not (home / "config.json").exists()


def test_a_json_string_with_an_escape_is_refused(home, capsys):
    err = _refused(home, "dashboard.url", r'"C:\temp"', capsys=capsys)
    assert "kirocrew config set dashboard.url '\"C:\\\\tools\"'" in err
    assert not (home / "config.json").exists()


def test_text_that_is_not_json_is_kept_as_typed(home):
    # A control character the shell passed (not a JSON escape) is kept too.
    _set(home, "dashboard.url", "C:\\temp\tx")
    stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert stored["dashboard"]["url"] == "C:\\temp\tx"
