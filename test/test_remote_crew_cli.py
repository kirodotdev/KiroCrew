"""``kirocrew remote-crew``: the Remote Crew list from a shell (``instances/cli.py``).

Each test writes a registry in its own ``tmp_path``: the command's registry is
replaced, so the host's ``~/.kiro/crew/instances.json`` is never read or written,
and the SEL audit is replaced by a list so no audit file is touched either.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import threading
from pathlib import Path

import pytest

from kiro_crew.instances import cli
from kiro_crew.instances.registry import InstancesRegistry


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> InstancesRegistry:
    reg = InstancesRegistry(tmp_path / "instances.json")
    monkeypatch.setattr(cli, "_registry", lambda: reg)
    monkeypatch.setattr(cli, "_feature_enabled", lambda: True)
    # No gateway runs in a test; the lock-peer check has its own tests.
    from kiro_crew.instances import registry_lock_peer

    monkeypatch.setattr(registry_lock_peer, "gateways_without_lock", lambda: [])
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

    def test_a_disabled_feature_is_named_on_stderr(
        self, registry, audits, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(cli, "_feature_enabled", lambda: False)
        assert _add_ssm() == 0
        captured = capsys.readouterr()
        assert "instances.enabled true" in captured.err
        assert "instances.enabled true" not in captured.out

    def test_json_stdout_parses_whole_when_the_feature_is_off(
        self, registry, audits, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(cli, "_feature_enabled", lambda: False)
        assert _run("add", "--name", "Box", "--ssh-host", "box", "--json") == 0
        assert json.loads(capsys.readouterr().out)["id"] == "box"

    def test_a_name_with_controls_prints_as_one_safe_line(self, registry, audits, capsys) -> None:
        registry.add(name="Box", ssh_host="box")
        capsys.readouterr()
        # Planted past the registry's name check, as a hand edit of the file could.
        raw = json.loads(registry.path.read_text())
        raw["instances"][0]["name"] = "Box\nfake  row\x1b[2J"
        registry.path.write_text(json.dumps(raw))
        assert _run("list") == 0
        out = capsys.readouterr().out
        assert out.count("\n") == 1
        assert "\x1b" not in out
        assert "Box\\x0afake  row" in out

    def test_pasted_values_are_trimmed(self, registry, audits) -> None:
        assert _add_ssm(**{"ttl": "8h ", "run_as": " jsmith "}) == 0
        [inst] = registry.list()
        assert (inst.ttl, inst.ssm_run_as) == ("8h", "jsmith")

    def test_a_write_error_is_an_error_line_and_a_denied_audit(
        self, registry, audits, monkeypatch, capsys
    ) -> None:
        def _fails(**_kwargs):
            raise PermissionError("read-only folder")

        monkeypatch.setattr(registry, "add", _fails)
        assert _run("add", "--name", "Box", "--ssh-host", "box") == 1
        assert "read-only folder" in capsys.readouterr().err
        assert audits[-1][0] == "denied"


class TestUpdate:
    def test_name_and_ttl_change_in_place(self, registry, audits) -> None:
        _add_ssm()
        assert _run("update", "cloud-box", "--ttl", "8h", "--name", "Renamed") == 0
        [inst] = registry.list()
        assert (inst.id, inst.name, inst.ttl) == ("cloud-box", "Renamed", "8h")
        assert audits[-1] == ("allowed", "update id=cloud-box fields=name,ttl")

    @pytest.mark.parametrize(
        "flag,value",
        [
            ("--ssm-target", "i-0fedcba9876543210"),
            # A live tunnel is built from these, so changing them needs the
            # gateway's teardown, which only the panel can ask for.
            ("--run-as", "jsmith"),
            ("--remote-bin", "/opt/kirocrew"),
        ],
    )
    def test_tunnel_fields_are_not_offered(self, flag, value) -> None:
        with pytest.raises(SystemExit):
            _parse("update", "cloud-box", flag, value)

    def test_ttl_on_a_crew_without_a_dashboard_is_refused(self, registry, audits) -> None:
        registry.add(
            name="Task",
            ssm_target=f"ecs:crews_{'0' * 32}_{'a' * 32}-1234567890",
            connection_method="fargate",
        )
        assert _run("update", "task", "--ttl", "30m") == 2
        assert registry.list()[0].ttl == "20h"
        assert _run("update", "task", "--name", "Renamed") == 0
        assert registry.list()[0].name == "Renamed"

    def test_an_update_names_a_disabled_feature_on_stderr(
        self, registry, audits, monkeypatch, capsys
    ) -> None:
        _add_ssm()
        monkeypatch.setattr(cli, "_feature_enabled", lambda: False)
        capsys.readouterr()
        assert _run("update", "cloud-box", "--name", "Renamed") == 0
        assert "instances.enabled true" in capsys.readouterr().err

    def test_a_pasted_ttl_is_trimmed(self, registry, audits) -> None:
        _add_ssm()
        assert _run("update", "cloud-box", "--ttl", " 8h ") == 0
        assert registry.list()[0].ttl == "8h"

    def test_a_damaged_registry_is_not_an_unknown_id(self, registry, audits, capsys) -> None:
        registry.path.write_text("{not json")
        assert _run("update", "box", "--name", "x") == 1
        assert "not valid JSON" in capsys.readouterr().err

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

    def test_a_damaged_registry_is_an_error_not_an_empty_list(self, registry, capsys) -> None:
        registry.path.write_text("{not json")
        assert _run("list", "--json") == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "not valid JSON" in captured.err

    def test_a_fargate_row_shows_no_run_as_user(self, registry, capsys) -> None:
        registry.add(
            name="Task",
            ssm_target=f"ecs:crews_{'0' * 32}_{'a' * 32}-1234567890",
            connection_method="fargate",
            ssm_run_as="jsmith",
        )
        assert _run("list") == 0
        assert " as " not in capsys.readouterr().out
        _run("list", "--json")
        [row] = json.loads(capsys.readouterr().out)
        assert "run_as" not in row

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


def _add_in_child(path: str, name: str, start) -> None:
    if not start.wait(60):
        raise SystemExit(3)
    reg = InstancesRegistry(Path(path))
    for n in range(10):
        reg.add(name=f"{name}-{n}", ssh_host="box")


def test_two_processes_adding_at_once_keep_every_crew(tmp_path: Path) -> None:
    """The registry's file lock serialises a read-modify-write across processes."""
    path = tmp_path / "instances.json"
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    children = [
        ctx.Process(target=_add_in_child, args=(str(path), name, start)) for name in ("a", "b")
    ]
    try:
        for child in children:
            child.start()
    finally:
        # Set even when a spawn failed, so a started child never waits forever.
        start.set()
    for child in children:
        child.join(60)
        if child.is_alive():
            child.kill()
            child.join(5)
        assert child.exitcode == 0
    names = {inst.name for inst in InstancesRegistry(path).list()}
    assert names == {f"{who}-{n}" for who in ("a", "b") for n in range(10)}


def test_a_reader_does_not_wait_on_another_process_holding_the_file_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mutation waiting for the file lock holds no thread lock, so readers go on."""
    from kiro_crew import platform_compat
    from kiro_crew.instances import registry as regmod

    reg = InstancesRegistry(tmp_path / "instances.json")
    reg.add(name="Box", ssh_host="box")
    fd = platform_compat.open_create_or_existing(tmp_path / "instances.json.lock", os.O_RDWR, 0o600)
    real_file_lock = platform_compat.file_lock
    reached = threading.Event()
    done = threading.Event()

    def _signalling_file_lock(*args, **kwargs):
        # The writer is at the acquire: from here it can only wait for our hold.
        reached.set()
        return real_file_lock(*args, **kwargs)

    try:
        with real_file_lock(fd, exclusive=True, required=True):
            # Stands in for another process: flock counts this descriptor as a rival.
            monkeypatch.setattr(regmod.platform_compat, "file_lock", _signalling_file_lock)
            writer = threading.Thread(
                target=lambda: (reg.add(name="Late", ssh_host="box"), done.set()), daemon=True
            )
            writer.start()
            assert reached.wait(30)
            assert [i.name for i in reg.list()] == ["Box"]
            assert not done.is_set()
        writer.join(30)
        assert done.is_set()
    finally:
        os.close(fd)
    assert {i.name for i in reg.list()} == {"Box", "Late"}


class TestLockPeer:
    """The CLI writes only when every live gateway takes the registry file lock."""

    @pytest.fixture
    def run_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        from kiro_crew.instances import registry_lock_peer

        monkeypatch.setattr(registry_lock_peer, "config_dir", lambda: tmp_path)
        d = tmp_path / "run"
        d.mkdir()
        return d

    def _gateway(self, run_dir: Path, port: int, token: str) -> None:
        (run_dir / f"gateway-{port}.pid").write_text(f"{os.getpid()}\n")
        (run_dir / f"gateway-{port}.start").write_text(f"{token}\n")

    def test_a_live_gateway_without_a_record_is_named(self, run_dir, monkeypatch) -> None:
        from kiro_crew.instances import registry_lock_peer, run_marker

        token = run_marker.pid_start_token(os.getpid())
        self._gateway(run_dir, 5476, token)
        assert registry_lock_peer.gateways_without_lock() == [os.getpid()]
        registry_lock_peer.write_record(5476)
        assert registry_lock_peer.gateways_without_lock() == []

    def test_a_dead_gateway_is_ignored(self, run_dir) -> None:
        from kiro_crew.instances import registry_lock_peer

        self._gateway(run_dir, 5476, "not-this-process")
        assert registry_lock_peer.gateways_without_lock() == []

    def test_a_record_from_another_process_does_not_vouch(self, run_dir) -> None:
        from kiro_crew.instances import registry_lock_peer, run_marker

        self._gateway(run_dir, 5476, run_marker.pid_start_token(os.getpid()))
        (run_dir / "gateway-5476.registry-lock").write_text(f"{os.getpid()} older-start\n")
        assert registry_lock_peer.gateways_without_lock() == [os.getpid()]

    def test_a_record_with_windows_line_endings_vouches(self, run_dir) -> None:
        from kiro_crew.instances import registry_lock_peer, run_marker

        token = run_marker.pid_start_token(os.getpid())
        self._gateway(run_dir, 5476, token)
        (run_dir / "gateway-5476.registry-lock").write_bytes(f"{os.getpid()} {token}\r\n".encode())
        assert registry_lock_peer.gateways_without_lock() == []

    def test_a_live_pid_with_no_start_identity_counts(self, run_dir, monkeypatch) -> None:
        from kiro_crew.instances import registry_lock_peer

        # A gateway from before the .start sidecar: a pid file and nothing else.
        (run_dir / "gateway-5476.pid").write_text(f"{os.getpid()}\n")
        assert registry_lock_peer.gateways_without_lock() == [os.getpid()]
        # A record cannot vouch for a pid with no start identity.
        (run_dir / "gateway-5476.registry-lock").write_text(f"{os.getpid()} \n")
        assert registry_lock_peer.gateways_without_lock() == [os.getpid()]

    def test_a_gone_pid_with_no_start_identity_is_ignored(self, run_dir, monkeypatch) -> None:
        from kiro_crew.instances import registry_lock_peer

        (run_dir / "gateway-5476.pid").write_text("4242\n")
        monkeypatch.setattr(registry_lock_peer.platform_compat, "pid_exists", lambda _pid: False)
        assert registry_lock_peer.gateways_without_lock() == []

    def test_add_and_update_refuse_while_one_runs(
        self, registry, audits, monkeypatch, capsys
    ) -> None:
        from kiro_crew.instances import registry_lock_peer

        registry.add(name="Box", ssh_host="box")
        monkeypatch.setattr(registry_lock_peer, "gateways_without_lock", lambda: [4242])
        assert _run("add", "--name", "Lab", "--ssh-host", "lab") == 1
        assert _run("update", "box", "--name", "Renamed") == 1
        assert "pid 4242" in capsys.readouterr().err
        assert [i.name for i in registry.list()] == ["Box"]
        assert [a[0] for a in audits] == ["denied", "denied"]
