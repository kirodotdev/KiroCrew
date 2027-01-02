"""Two output modes on one command line: the one that does not run is named.

``kirocrew doctor --bundle --reconcile-memory`` runs the reconcile and returns before
the bundle, and ``kirocrew manifest --url -o FILE`` prints the link and writes no
file. Both keep that order and exit 0, so a script that passes both keeps working,
and each says on stderr which mode it did not run, as ``setup --agent-only`` names
each channel flag it drops.

The note comes from the registrar's own argparse action, so it prints while the line
is parsed, in either flag order, before the handler runs. Each test parses the line
with the real registrar (``cli_parser_gateway``) and hands the namespace to the real
handler the way ``cli.main`` does, then counts what each
mode produced: a bundle collected, a reconcile pass, a file written, a link printed.
The single-mode lines are checked too: they print no such line.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from kiro_crew import cli_doctor, cli_parser_gateway, cli_setup, slack_manifest
from kiro_crew.doctor_checks import services


def _parse(argv: list[str]) -> argparse.Namespace:
    root = argparse.ArgumentParser(prog="kirocrew")
    sub = root.add_subparsers(dest="command")
    cli_parser_gateway.register_doctor_parser(sub)
    cli_parser_gateway.register_manifest_parser(sub)
    return root.parse_args(argv)


class _StopAfterCollect(Exception):
    """Raised by the fake collector once the bundle was asked for."""


@pytest.fixture
def doctor_modes(monkeypatch):
    counts = {"bundle": 0, "reconcile": 0}

    def fake_collect(**_kwargs):
        counts["bundle"] += 1
        raise _StopAfterCollect

    def fake_reconcile():
        counts["reconcile"] += 1

    monkeypatch.setattr(cli_doctor, "_reconcile_memory", fake_reconcile)
    monkeypatch.setattr(cli_doctor.diagnostics, "collect_bundle", fake_collect)
    monkeypatch.setattr(services, "_bundle_version_alignment", lambda: None)
    return counts


def _run_doctor(argv: list[str]) -> None:
    ns = _parse(argv)
    try:
        # As cli.main's doctor branch passes them.
        cli_doctor._doctor(
            platform_boot_error=None,
            bundle=ns.bundle,
            reconcile_memory=ns.reconcile_memory,
        )
    except _StopAfterCollect:
        pass


_BUNDLE_DROPPED = "--bundle is ignored with --reconcile-memory"


@pytest.mark.parametrize(
    "flags", [["--bundle", "--reconcile-memory"], ["--reconcile-memory", "--bundle"]]
)
def test_doctor_bundle_with_reconcile_memory_names_the_bundle_it_skips(doctor_modes, capsys, flags):
    _run_doctor(["doctor", *flags])  # returns: exit 0
    assert doctor_modes == {"bundle": 0, "reconcile": 1}
    err = capsys.readouterr().err
    assert err.count(_BUNDLE_DROPPED) == 1
    assert "kirocrew doctor --bundle" in err


@pytest.mark.parametrize(
    ("flag", "want"),
    [
        ("--bundle", {"bundle": 1, "reconcile": 0}),
        ("--reconcile-memory", {"bundle": 0, "reconcile": 1}),
    ],
)
def test_doctor_one_mode_alone_runs_with_no_warning(doctor_modes, capsys, flag, want):
    _run_doctor(["doctor", flag])
    assert doctor_modes == want
    assert _BUNDLE_DROPPED not in capsys.readouterr().err


def _run_manifest(argv: list[str]) -> None:
    ns = _parse(argv)
    # As cli.main's manifest branch passes them.
    cli_setup._manifest(alias=ns.alias, output=ns.output, url=ns.url)


def _links(out: str) -> int:
    return out.count(f"{slack_manifest._APP_CREATE_BASE}?new_app=1")


_FILE_DROPPED = "-o/--output is ignored with --url"


@pytest.mark.parametrize("url_first", [True, False])
def test_manifest_url_with_output_names_the_file_it_did_not_write(
    tmp_path: Path, capsys, url_first
):
    target = tmp_path / "slack-manifest.yaml"
    modes = ["--url", "-o", str(target)] if url_first else ["-o", str(target), "--url"]
    _run_manifest(["manifest", "--alias", "bob", *modes])  # exit 0
    captured = capsys.readouterr()
    assert not target.exists()
    assert _links(captured.out) == 1
    assert captured.err.count(_FILE_DROPPED) == 1
    assert str(target) in captured.err


def test_manifest_url_with_an_empty_output_still_names_it(capsys):
    """An unset shell variable gives ``-o ""``: it is named too, not dropped silently."""
    _run_manifest(["manifest", "--alias", "bob", "--url", "-o", ""])
    captured = capsys.readouterr()
    assert _links(captured.out) == 1
    assert f"{_FILE_DROPPED}: '' was not written" in captured.err


def test_manifest_output_alone_writes_the_file(tmp_path: Path, capsys):
    target = tmp_path / "slack-manifest.yaml"
    _run_manifest(["manifest", "--alias", "bob", "-o", str(target)])
    assert "name: KiroCrew-bob" in target.read_text(encoding="utf-8")  # brand-ok
    captured = capsys.readouterr()
    assert _links(captured.out) == 0
    assert _FILE_DROPPED not in captured.err


def test_manifest_url_alone_prints_one_link(capsys):
    _run_manifest(["manifest", "--alias", "bob", "--url"])
    captured = capsys.readouterr()
    assert _links(captured.out) == 1
    assert _FILE_DROPPED not in captured.err
