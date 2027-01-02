"""``kirocrew kas -h``'s ``install --version`` example is a command this release runs.

The kas registrar's epilog shows ``kirocrew kas install --version <V>`` as the way to
name an engine version. ``kas install`` refuses every version but this release's pin
unless ``--unpinned`` is given, and the bump script an agent runs
(``scripts/kas_pin_bump.py``) rewrites only ``acp/kas_pin.py``. So the example reads
the pin itself; an example that names any other version is refused (exit 1) for a
person or Bot that copies it from ``-h``.

The test reads the help the real registrar builds, runs the example it prints through
the real ``kas install`` handler (the fake fetch stops it before any download, so
nothing leaves the process) and counts the fetches it starts: the pinned example
fetches once and is not refused.
The bare ``kas install`` example is checked the same way so the fake proves it can
tell the two apart.
"""

from __future__ import annotations

import argparse
import re

import pytest

from kiro_crew import cli_kas, cli_parser_gateway
from kiro_crew.agent_sdk import kas_bundle

_PIN = cli_kas.KAS_PIN_VERSION


def _root() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_gateway.register_kas_parser(root.add_subparsers(dest="command"))
    return root


def _kas_help(root: argparse.ArgumentParser) -> str:
    sub = next(a for a in root._actions if isinstance(a, argparse._SubParsersAction))
    return sub.choices["kas"].format_help()


def _example_argv(help_text: str, pattern: str) -> list[str]:
    """The argv of the first epilog example line that matches *pattern*, comment dropped."""
    for line in help_text.splitlines():
        command = line.split("#", 1)[0].strip()
        if re.fullmatch(pattern, command):
            return command.split()[1:]  # drop the program name
    raise AssertionError(f"no example matching {pattern!r} in:\n{help_text}")


@pytest.fixture
def fetches(monkeypatch):
    """Fake every step of ``kas install`` past the pin check; record each fetch."""
    seen: list[dict] = []

    def fake_fetch(base, *, version, sha256):
        seen.append({"base": base, "version": version, "sha256": sha256})
        raise kas_bundle.KasBundleError("stop after the fetch was asked for")

    monkeypatch.setattr(cli_kas, "host_pin_version", lambda: _PIN)
    monkeypatch.setattr(kas_bundle, "require_loadable_host", lambda: None)
    monkeypatch.setattr(cli_kas, "_already_installed", lambda version, force: None)
    monkeypatch.setattr(kas_bundle, "fetch_manifest", fake_fetch)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(
            lambda cls: argparse.Namespace(
                agent=argparse.Namespace(kas_bundle=False, kas_bundle_url="https://kas.test")
            )
        ),
    )
    return seen


def _run_example(pattern: str, capsys) -> tuple[list[str], str]:
    root = _root()
    argv = _example_argv(_kas_help(root), pattern)
    capsys.readouterr()
    cli_kas.kas_cmd(root.parse_args(argv))
    return argv, capsys.readouterr().err


def test_the_version_example_in_kas_help_is_not_refused_as_unpinned(fetches, capsys):
    argv, err = _run_example(r"kirocrew kas install --version \S+", capsys)
    assert "pass --unpinned" not in err, f"{' '.join(argv)!r} was refused: {err.strip()}"
    assert len(fetches) == 1
    assert fetches[0]["version"] == _PIN
    assert fetches[0]["sha256"] == cli_kas.KAS_PIN_MANIFESTS[_PIN]


def test_the_bare_install_example_fetches_the_pin_as_before(fetches, capsys):
    _argv, err = _run_example(r"kirocrew kas install", capsys)
    assert "pass --unpinned" not in err
    assert [f["version"] for f in fetches] == [_PIN]


def test_a_version_other_than_the_pin_is_still_refused_before_any_fetch(fetches, capsys):
    """The handler is unchanged: only the example moved."""
    root = _root()
    cli_kas.kas_cmd(root.parse_args(["kas", "install", "--version", "0.0.1-node1.2.3"]))
    assert fetches == []
    assert f"this release pins KAS {_PIN}; pass --unpinned" in capsys.readouterr().err
