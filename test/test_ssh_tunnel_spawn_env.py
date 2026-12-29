"""The supervised ssh tunnel starts its child with the environment that
``ssh_spawn_argv_env`` returned."""

from __future__ import annotations

import pytest

import kiro_crew.instances.ssh_tunnel_manager as stm
import kiro_crew.instances.ssh_tunnel_manager_child as child
from kiro_crew.instances.ssh_tunnel_manager import _SshTunnel
from kiro_crew.instances.token_mint import RefusedAws


def _tunnel(transport: str) -> _SshTunnel:
    return _SshTunnel(
        instance_id="i1",
        ssh_host="dev-1",
        local_port=7777,
        remote_port=7777,
        transport=transport,
        ssm_target="i-0123456789abcdef0" if transport == "ssm" else "",
    )


@pytest.fixture
def spawn_kwargs(monkeypatch) -> dict:
    """The keyword arguments of the tunnel's spawn; the spawn itself is stopped."""
    seen: dict = {}

    async def fake_exec(*argv, **kw):
        seen.update(kw)
        raise OSError("stop here: only the spawn kwargs matter")

    monkeypatch.setattr(stm.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(stm.platform_compat, "IS_POSIX", True)
    return seen


@pytest.mark.asyncio
async def test_ssh_child_gets_the_environment_returned_with_its_argv(monkeypatch, spawn_kwargs):
    """The tunnel starts its ssh child with the environment ``ssh_spawn_argv_env``
    returned with the argv, not with a second one built afterwards."""
    returned_with_argv = {"PATH": "<returned with the argv>", "AWS_PROFILE": "k"}
    monkeypatch.setattr(
        stm,
        "ssh_spawn_argv_env",
        lambda argv: (["/usr/bin/ssh", *argv[1:]], dict(returned_with_argv)),
    )
    monkeypatch.setattr(stm, "tool_spawn_env", lambda head: {"PATH": "<built afterwards>"})
    # The refusal readers scan the host's install folders and wait on the shared
    # trust lock. Their answers are not under test here.
    monkeypatch.setattr(child, "refused_plugin_message", lambda: "")
    monkeypatch.setattr(child, "refused_aws_message", lambda: RefusedAws("", ""))
    monkeypatch.setattr(child, "refused_plugin_folder", lambda refused: RefusedAws("", ""))
    monkeypatch.setattr(child, "left_off_plugin_folder", lambda refused: RefusedAws("", ""))

    tunnel = _tunnel("ssh")
    await tunnel.start()

    assert spawn_kwargs["env"] == returned_with_argv
    # The exit classifier reports the PATH the child was really given.
    assert tunnel._child_path == "<returned with the argv>"
    # The tunnel keeps no copy of the environment once the child has it.
    assert tunnel._ssh_spawn_env is None


@pytest.mark.asyncio
async def test_a_replaced_argv_builder_still_gets_an_environment(monkeypatch, spawn_kwargs):
    """A caller that swaps the argv builder builds no environment with it, so the
    tunnel builds one for that argv's head in the same step."""
    monkeypatch.setattr(stm, "tool_spawn_env", lambda head: {"PATH": f"<for {head}>"})
    tunnel = _tunnel("ssh")
    monkeypatch.setattr(tunnel, "_build_argv", lambda: ["/opt/fake/ssh", "dev-1"])

    await tunnel.start()

    assert spawn_kwargs["env"] == {"PATH": "<for /opt/fake/ssh>"}


@pytest.mark.asyncio
async def test_an_environment_from_an_earlier_start_is_not_reused(monkeypatch, spawn_kwargs):
    """Each start builds its own: the one kept from the last ssh argv is dropped
    before the next argv is built."""
    monkeypatch.setattr(stm, "tool_spawn_env", lambda head: {"PATH": "<fresh>"})
    tunnel = _tunnel("ssh")
    tunnel._ssh_spawn_env = {"PATH": "<stale>"}
    monkeypatch.setattr(tunnel, "_build_argv", lambda: ["/opt/fake/ssh", "dev-1"])

    await tunnel.start()

    assert spawn_kwargs["env"] == {"PATH": "<fresh>"}


@pytest.mark.asyncio
async def test_a_failed_argv_build_leaves_no_environment_on_the_tunnel(monkeypatch, spawn_kwargs):
    """When a reader raises after ``_build_argv`` left the environment on the tunnel,
    the tunnel keeps nothing."""
    monkeypatch.setattr(
        stm, "ssh_spawn_argv_env", lambda argv: (["/usr/bin/ssh", *argv[1:]], {"PATH": "<p>"})
    )

    def unreadable() -> str:
        raise OSError("the trust state could not be read")

    monkeypatch.setattr(child, "refused_plugin_message", unreadable)
    tunnel = _tunnel("ssh")

    with pytest.raises(OSError):
        await tunnel.start()

    assert tunnel._ssh_spawn_env is None
    assert not spawn_kwargs  # nothing was spawned
