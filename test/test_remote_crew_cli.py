"""``kirocrew remote-crew``: the Remote Crew list from a shell (``instances/cli.py``).

Each test writes a registry in its own ``tmp_path``: the command's registry is
replaced, so the host's ``~/.kiro/crew/instances.json`` is never read or written,
and the SEL audit is replaced by a list so no audit file is touched either.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from kiro_crew.instances import cli
from kiro_crew.instances.registry import InstancesRegistry


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstancesRegistry:
    reg = InstancesRegistry(tmp_path / "instances.json")
    monkeypatch.setattr(cli, "_registry", lambda: reg)
    monkeypatch.setattr(cli, "_feature_enabled", lambda: True)
    return reg


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        cli, "_audit", lambda outcome, resources, error="": seen.append((outcome, resources))
    )
    return seen


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    cli.register_parser(sub)
    return parser.parse_args(["remote-crew", *argv])


def _run(*argv: str) -> int:
    with pytest.raises(SystemExit) as stopped:
        cli.run(_parse(*argv))
    return int(stopped.value.code or 0)


def _add_ssm(**extra: str) -> int:
    argv = [
        "add",
        "--name",
        "Cloud box",
        "--ssm-target",
        "i-0123456789abcdef0",
        "--aws-profile",
        "p-Admin",
        "--aws-region",
        "us-east-1",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return _run(*argv)


class TestAdd:
    def test_an_ssm_crew_is_the_row_the_add_form_writes(self, registry, audits) -> None:
        assert _add_ssm(run_as="jsmith") == 0
        [inst] = registry.list()
        assert (inst.id, inst.connection_method, inst.ssm_target) == (
            "cloud-box",
            "ssm",
            "i-0123456789abcdef0",
        )
        assert (inst.aws_profile, inst.aws_region, inst.ssm_run_as) == (
            "p-Admin",
            "us-east-1",
            "jsmith",
        )
        assert inst.remote_port == 5476
        assert audits == [("allowed", "add id=cloud-box method=ssm")]

    def test_an_ssm_crew_without_run_as_keeps_the_registry_default(self, registry, audits) -> None:
        assert _add_ssm() == 0
        assert registry.list()[0].ssm_run_as == "ec2-user"

    def test_an_ssh_crew(self, registry, audits) -> None:
        assert _run("add", "--name", "Box", "--ssh-host", "me@box.example.com") == 0
        [inst] = registry.list()
        assert (inst.connection_method, inst.ssh_host) == ("ssh", "me@box.example.com")

    def test_the_registry_refuses_a_malformed_target(self, registry, audits, capsys) -> None:
        assert _run("add", "--name", "Bad", "--ssm-target", "nope") == 1
        assert registry.list() == []
        assert "invalid ssm_target" in capsys.readouterr().err
        assert audits and audits[0][0] == "denied"

    @pytest.mark.parametrize(
        "argv",
        [
            ("add", "--name", "X"),
            ("add", "--name", "X", "--ssh-host", "h", "--ssm-target", "i-0123456789abcdef0"),
            ("add", "--name", "X", "--ssh-host", "h", "--run-as", "ubuntu"),
        ],
    )
    def test_usage_errors_write_nothing(self, registry, audits, argv) -> None:
        assert _run(*argv) == 2
        assert registry.list() == []
        assert audits == []

    def test_json_prints_the_new_row(self, registry, audits, capsys) -> None:
        _run("add", "--name", "Box", "--ssh-host", "box", "--json")
        row = json.loads(capsys.readouterr().out.splitlines()[0])
        assert row == {
            "id": "box",
            "name": "Box",
            "connection_method": "ssh",
            "remote_port": 5476,
            "ttl": "20h",
            "ssh_host": "box",
        }

    def test_a_disabled_feature_is_named_after_the_change(
        self, registry, audits, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(cli, "_feature_enabled", lambda: False)
        assert _add_ssm() == 0
        assert "instances.enabled true" in capsys.readouterr().out


class TestUpdate:
    def test_run_as_and_name_change_in_place(self, registry, audits) -> None:
        _add_ssm()
        assert _run("update", "cloud-box", "--run-as", "jsmith", "--name", "Renamed") == 0
        [inst] = registry.list()
        assert (inst.id, inst.name, inst.ssm_run_as) == ("cloud-box", "Renamed", "jsmith")
        assert audits[-1] == ("allowed", "update id=cloud-box fields=name,ssm_run_as")

    def test_tunnel_coordinates_are_not_offered(self) -> None:
        with pytest.raises(SystemExit):
            _parse("update", "cloud-box", "--ssm-target", "i-0fedcba9876543210")

    def test_run_as_on_an_ssh_crew_is_refused(self, registry, audits) -> None:
        _run("add", "--name", "Box", "--ssh-host", "box")
        assert _run("update", "box", "--run-as", "x") == 2
        assert registry.list()[0].ssm_run_as == "ec2-user"

    def test_an_unknown_id_and_an_empty_change_fail(self, registry, audits) -> None:
        assert _run("update", "nope", "--name", "x") == 1
        _add_ssm()
        assert _run("update", "cloud-box") == 2


class TestList:
    def test_empty_list_names_the_add_command(self, registry, capsys) -> None:
        assert _run("list") == 0
        assert "kirocrew remote-crew add" in capsys.readouterr().out

    def test_a_bare_command_lists(self, registry, capsys) -> None:
        _add_ssm(run_as="jsmith")
        capsys.readouterr()
        assert _run() == 0
        assert "cloud-box  Cloud box  ssm i-0123456789abcdef0 p-Admin us-east-1 as jsmith" in (
            capsys.readouterr().out
        )

    def test_json_holds_coordinates_only(self, registry, capsys) -> None:
        _add_ssm()
        capsys.readouterr()
        _run("list", "--json")
        [row] = json.loads(capsys.readouterr().out)
        assert set(row) == {
            "id",
            "name",
            "connection_method",
            "remote_port",
            "ttl",
            "ssm_target",
            "aws_profile",
            "aws_region",
            "run_as",
        }


def test_the_command_is_in_the_top_level_help() -> None:
    from kiro_crew import cli_help

    assert "remote-crew" in cli_help.SUMMARIES
