"""The session-start notice for MCP servers a KAS session starts without part of their config.

KAS takes the agent spec over the ACP wire, so the projection
(:func:`kiro_crew.acp.kas_agents._project_mcp_servers`) withholds every ``env``
value it cannot prove is not a credential, and every ``headers`` block. A stdio
server's env and a remote server's headers then reach it through Crew's local
launcher, so what is left is a server that launcher did not carry. Every
such server keeps the projection's INFO log line, which names the field.

The same notice names servers that will not run at all: in MCP registry mode,
every server Crew withholds, and Crew's own, which KAS drops when the Kiro profile
is registry-governed too (KAS keeps only admin-catalog servers then); a plain
``http`` url to another host (KAS refuses it as ``insecure-url``); and a server the
agent declares and asks for in its ``tools`` that a global MCP config switches off
(the MCP Servers switch writes that file, so Crew honours it over the declaration).
A server Crew withholds in registry mode that a global (``~/.kiro`` or ``KIRO_HOME``)
or workspace ``mcp.json`` declares as ``"type": "registry"`` is named apart: KAS reads those files itself and
starts it when the profile's registry lists it.

For a server that does run, the chat gets a notice only when the user can fix it:
a stdio server Crew does not ship that lost env. Turning on Share for it in MCP
Management hands it to the gateway, which starts it on this machine with its whole
env. A server Share alone would not fix (a lost key the gateway does not forward),
a remote server whose headers the bridge did not carry, and a server Crew or the
edition ships are left to the log line, so the chat never asks for a step its user
cannot take there. That line names no config term: the server, the Share switch
and where it is.

Names only: a server name is printed only when it is one plain word, or an app's
``<app>:<server>`` pair of them, that the credential redactor leaves alone
(:func:`kiro_crew.acp.kas_env_literals._printable_server_name`), so a
credential-shaped NAME is never printed, and no value is ever read here.
"""

from __future__ import annotations

from collections.abc import Mapping, Set

from kiro_crew.acp.kas_agents import (
    NOT_RUN_INSECURE_URL,
    NOT_RUN_REGISTRY,
    NOT_RUN_REGISTRY_IF_GOVERNED,
    NOT_RUN_SCOPE_MUTED,
    WithheldOut,
)
from kiro_crew.acp.kas_env_literals import _printable_server_name


def withheld_credentials_notice(
    withheld: WithheldOut,
    *,
    own_registry: bool = True,
    from_file: Set[str] = frozenset(),
) -> str:
    """The notice for *withheld*, or ``""`` when the user has nothing to act on.

    *withheld* is what :func:`kiro_crew.acp.kas_agents.build_kas_custom_agents`
    collected: per server, the withheld ``env`` key names, the fields (``env``,
    ``headers``, or a not-run reason) anything went from, and whether it is a
    stdio server. *own_registry* false leaves Crew's own servers out of the
    registry-mode part (:func:`started_without_own_notice` names them after the start).
    *from_file* is the servers the ``mcp.json`` files KAS reads itself declare as
    switched-on registry entries (``kas_settings_mcp.stamp_settings_mcp``'s
    *registry_out*): KAS can start those, so they are not called ones that will not run.
    """
    return "\n\n".join(
        part
        for part in (_not_run_notice(withheld, own_registry, from_file), _share_notice(withheld))
        if part
    )


def _share_notice(withheld: WithheldOut) -> str:
    """The one line naming servers that turning on Share would fix, or ``""``."""
    from kiro_crew.agent import crew_owned_mcp_servers

    shipped = crew_owned_mcp_servers()
    names = sorted(
        name
        for name, (keys, fields, stdio) in withheld.items()
        if stdio and "env" in fields and name not in shipped and not _share_withholds(keys)
    )
    if not names:
        return ""
    shown = [n for n in names if _printable_server_name(n)]
    hidden = len(names) - len(shown)
    label = ", ".join(shown + ([f"{hidden} more"] if hidden else []))
    return (
        f"ℹ {label} may be missing some of its settings in this chat. To fix it, "
        "turn on Share for it in MCP Servers → Sharing."
    )


def _server_label(name: str) -> str:
    return name if _printable_server_name(name) else "(unnamed)"


def _not_run_notice(
    withheld: WithheldOut, own_registry: bool = True, from_file: Set[str] = frozenset()
) -> str:
    """The part naming servers the KAS backend will not run at all, or ``""``."""

    def named(reason: str) -> list[str]:
        return sorted(n for n, (_, f, _s) in withheld.items() if reason in f)

    started = [n for n in named(NOT_RUN_REGISTRY) if n in from_file]
    registry = [n for n in named(NOT_RUN_REGISTRY) if n not in from_file]
    own = named(NOT_RUN_REGISTRY_IF_GOVERNED) if own_registry else []
    insecure = named(NOT_RUN_INSECURE_URL)
    switched_off = named(NOT_RUN_SCOPE_MUTED)
    parts = [_registry_mode_notice(registry, own)]
    if started:
        parts.append(
            "ℹ Crew does not send these servers to the KAS backend. KAS starts each one "
            "itself from the Kiro `mcp.json` that declares it, when your Kiro profile's "
            "MCP registry lists it:\n" + "\n".join(f"• {_server_label(n)}" for n in started)
        )
    if insecure:
        parts.append(
            "⚠ The KAS backend connects only to `https://` urls or `http://` on this "
            "machine (localhost), so these servers will not run in this session:\n"
            + "\n".join(f"• {_server_label(n)}" for n in insecure)
            + "\nChange each url to `https://` to use it here."
        )
    if switched_off:
        parts.append(
            "⚠ A global MCP config (such as `~/.kiro/settings/mcp.json`) switches these "
            "servers off, so they will not run in this session even though the agent "
            "declares them:\n"
            + "\n".join(f"• {_server_label(n)}" for n in switched_off)
            + "\nTo use one, turn it on in MCP Servers, which also turns it on for Kiro "
            "Crew's own agent and every agent that loads that file, or remove its entry "
            "from that file to keep it only in the agents that declare it. Then start a "
            "new session."
        )
    return "\n\n".join(part for part in parts if part)


_REGISTRY_MODE_HEAD = "⚠ MCP registry mode is on (`agent.mcp_registry_mode`)."


def _own_registry_part(own: list[str], started: bool = False) -> str:
    """*started*: built after the start, so this session's own ``register()`` has run."""
    from kiro_crew.kas_registry_loopback import listener_refusal, no_start_id  # noqa: PLC0415

    refusal = listener_refusal()
    if refusal:
        # Loud: the declared listener is not held, so Crew sent its own servers
        # unmarked rather than hand their calls to whoever holds the port.
        return (
            "Kiro Crew could not take its registry loopback port 127.0.0.1:5470 (it "
            f"{refusal}), so it did not send its own servers as registry entries. "
            "If your Kiro profile is registry-governed, this session runs without them:\n"
            + "\n".join(f"• {_server_label(n)}" for n in own)
            + "\nIf so, free that port, then restart Kiro Crew."
        )
    return (
        "If your Kiro profile is registry-governed, KAS runs only servers from "
        "your admin's registry, so Crew's own servers run only once that "
        "registry lists them (the enterprise MCP governance guide has the "
        "entries and what else that needs):\n"
        + "\n".join(f"• {_server_label(n)}" for n in own)
        + (
            # Without it a reused pid could pass for this engine, so nothing was recorded.
            "\nKiro Crew could not read this session's engine process start id, so it "
            "does not serve its own servers to it. Start a new session to try again."
            if started and no_start_id()
            else ""
        )
    )


def _registry_mode_notice(registry: list[str], own: list[str], started: bool = False) -> str:
    """The registry-mode part: servers Crew withholds, and Crew's *own* a registry drops."""
    if not (registry or own):
        return ""
    lines = [_REGISTRY_MODE_HEAD]
    if registry:
        lines.append(
            "Crew does not send these servers to the KAS backend, so they will not "
            "run in this session:\n" + "\n".join(f"• {_server_label(n)}" for n in registry)
        )
    if own:
        lines.append(_own_registry_part(own, started))
    lines.append(_registry_mode_off_line())
    return "\n".join(lines)


def _registry_mode_off_line() -> str:
    """How to turn registry mode off: the local setting, unless the security policy sets it."""
    from kiro_crew.kas_registry_loopback import REGISTRY_GOVERNED_ANSWER
    from kiro_crew.platform.governance import registry_mode_set_by_policy

    if registry_mode_set_by_policy():
        return (
            "Your administrator's security policy turns registry mode on "
            "(`mcp_registry_mode`). If your Kiro profile is not registry-governed, "
            "ask them to change it."
        )
    return (
        "If your Kiro profile is not registry-governed, run "
        "`kirocrew config set agent.mcp_registry_mode false` and start a new session. "
        + REGISTRY_GOVERNED_ANSWER
    )


def started_without_own_notice(failures: Mapping[str, str], shown: str = "") -> str:
    """The notice for Crew's own servers a governed start went on without, else ``""``.

    *failures* is the session report's server -> reason map, read after the start;
    *shown* is the notice the start already built, which this is joined to.
    Where the gateway serves the registry loopback site nothing is said of Crew's
    servers before the start (they run once the catalog lists them, and on a
    profile with no registry), so this names the ones the start found dropped, and
    says so when the cause was the organization's settings not being read.
    """
    from kiro_crew.acp.session_handle_mcp import (  # the runtime imports this module
        GOVERNANCE_UNREAD_DROP_REASON,
        GOVERNED_DROP_REASON,
    )

    dropped = sorted(n for n, why in failures.items() if why == GOVERNED_DROP_REASON)
    unread = sorted(n for n, why in failures.items() if why == GOVERNANCE_UNREAD_DROP_REASON)
    if unread:
        return (
            "⚠ Kiro could not read your organization's MCP settings, so this session "
            "started without Kiro Crew's own servers:\n"
            + "\n".join(f"• {_server_label(n)}" for n in unread)
            + "\nStart a new session to try again. If it happens again, sign out of Kiro "
            "and sign in again, or ask your organization's admin to check its MCP settings."
        )
    if dropped and _REGISTRY_MODE_HEAD in shown:
        # *shown* already opens with the mode and ends with the way out of it.
        return _own_registry_part(dropped, started=True)
    return _registry_mode_notice([], dropped, started=True)


def _share_withholds(env_keys: tuple[str, ...]) -> bool:
    """Whether Share alone would still leave a server without part of *env_keys*.

    A server whose declared env a shared backend would not fully receive stays
    unwrapped unless the value is a vault reference. The rewriter's own count
    answers that (``mcp_gateway.rewriter_env._withheld_env_count``), with the same
    forwarding setting and pool-identity keys it reads, so the notice adds the
    Secrets step exactly when Share needs it. No key names known (a malformed env)
    also gets that step.
    """
    from kiro_crew.mcp_gateway.rewriter_env import (
        _withheld_env_count,
        forward_declared_env_enabled,
        pool_identity_env_keys,
    )

    if not env_keys:
        return True
    env = dict.fromkeys(env_keys, "")
    return _withheld_env_count(env, forward_declared_env_enabled(), pool_identity_env_keys()) > 0
