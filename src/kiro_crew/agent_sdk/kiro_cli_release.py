"""What Crew knows about an installed kiro-cli release, through the agent-backend boundary.

The tested range and its notice are in :mod:`kiro_crew.acp.client_turn_control`, and
the read of the engine a relay runs in :mod:`kiro_crew.acp.chat_runtime_sharing`.
``kirocrew doctor`` reaches them here. The ACP modules are imported on first call, so
importing this one costs nothing.
"""

from __future__ import annotations

from collections.abc import Mapping


def kiro_cli_tested_range_label() -> str:
    """The tested kiro-cli range, in the words the untested-release notice uses."""
    from kiro_crew.acp.client_turn_control import backend_tested_range_label
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

    return backend_tested_range_label(ACP_BACKEND_KIRO)


def kiro_cli_untested_version_notice(version: str) -> str:
    """The new-session notice for a kiro-cli *version* outside the tested range.

    ``""`` inside the range, and for an empty or unparseable *version*: not knowing
    the version is no evidence that it is untested.
    """
    from kiro_crew.acp.client_turn_control import untested_version_issue
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

    return untested_version_issue(ACP_BACKEND_KIRO, version)


def kiro_cli_update_step(binary: str, environ: Mapping[str, str]) -> str:
    """The step that updates the kiro-cli at *binary*, as the chat notices give it.

    Blocking: reads the binary's real path.
    """
    from kiro_crew.acp.harness.kas_version_floors import kiro_cli_update_step as step

    return step(binary, environ)


def kas_relay_engine_version(cli: tuple[int, int, int]) -> tuple[int, int, int] | None:
    """The KAS engine kiro-cli *cli* unpacked for its relay, ``None`` when unread.

    Its parsed numbers, not the manifest's own text: that is a file on disk, and a
    caller that prints it must not hand a terminal what it holds. Blocking (reads
    kiro-cli's engine extract); never raises.
    """
    from kiro_crew.acp import chat_runtime_sharing
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version

    try:
        return parse_kiro_cli_version(chat_runtime_sharing.relay_engine_version(cli) or "")
    except Exception:  # noqa: BLE001 - an unreadable extract is an unknown engine
        return None


__all__ = [
    "kas_relay_engine_version",
    "kiro_cli_tested_range_label",
    "kiro_cli_untested_version_notice",
]
