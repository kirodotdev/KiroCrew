"""``kirocrew desktop tunnel`` hands its three arguments to the tunnel keeper.

The keeper is imported when the subcommand runs, so the call goes through the
module attribute: the recorder below sees the host and both ports, and its
return value is the command's exit code.
"""

from __future__ import annotations

import argparse

from kiro_crew import cli_desktop
from kiro_crew.instances import tunnel_keeper


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew")
    cli_desktop.register_desktop_parser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(argv)


def test_desktop_tunnel_passes_host_and_ports_to_the_keeper(monkeypatch) -> None:
    calls: list[tuple[str, int, int]] = []

    def recorder(host: str, local_port: int, remote_port: int) -> int:
        calls.append((host, local_port, remote_port))
        return 7

    monkeypatch.setattr(tunnel_keeper, "run", recorder)
    args = _parse(
        "desktop", "tunnel", "--host", "crew-box", "--local-port", "7421", "--remote-port", "7420"
    )

    assert cli_desktop.desktop_cmd(args) == 7
    assert calls == [("crew-box", 7421, 7420)]
