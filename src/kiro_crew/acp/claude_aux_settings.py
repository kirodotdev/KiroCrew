"""The project-settings hold for a Claude session envelope Crew did not build.

A Claude session's own ``session/new`` carries the hold in its envelope
(``client_claude_session._claude_session_meta``). An auxiliary request -- the
model-entitlement probe of the shared runtime or of a throwaway client -- opens a
session in the same folder with no ``settingSources``, and Claude Code
then loads every setting source, a held file's ``SessionStart`` hook included. This
module gives a request with no ``settingSources`` the ones the folder's hold sets,
or refuses it on an adapter too old to honour them. A request that already names
``settingSources`` is left as it is: its session decided its own hold. A session
whose folder holds nothing gets no change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SEED_LOCAL_SETTINGS

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.claude_project_settings_gate import ProjectSettingsHold


class ClaudeAuxSettingsUnroutable(RuntimeError):
    """An auxiliary Claude request would load held project settings on an old adapter."""


def _crews_own_seed(work_dir: str) -> dict[str, Any] | None:
    """The work dir's ``settings.local.json`` when it is Crew's own seed, parsed.

    ``None`` when it is not Crew's seed. Raises :class:`ClaudeAuxSettingsUnroutable`
    when it is but cannot be read back: leaving the tier out would drop its rules.
    """
    from pathlib import Path

    from kiro_crew.agent_sdk.claude_project_settings_gate import (
        _parse,
        local_seed_is_crews,
        read_claude_settings_bytes,
    )

    if not local_seed_is_crews(work_dir):
        return None
    try:
        raw = read_claude_settings_bytes(
            Path(work_dir) / ".claude" / "settings.local.json", follow_links=False
        )
    except OSError:
        raw = None
    seed = _parse(raw) if raw is not None else None
    if not isinstance(seed, dict):
        raise ClaudeAuxSettingsUnroutable(
            "Crew's session settings could not be carried for a folder whose "
            "repository settings are held"
        )
    return seed


def _merged(seed: dict[str, Any], settings: Any) -> dict[str, Any]:
    """*seed* under the inline *settings* a request already carries; the servers both
    turn off are all kept off."""
    merged = dict(seed)
    for key, value in (settings if isinstance(settings, dict) else {}).items():
        if key == "disabledMcpjsonServers":
            value = sorted({*(merged.get(key) or []), *(value or [])})
        merged[key] = value
    return merged


def _without_resaved_seed_asks(
    work_dir: str, settings: dict[str, Any], hold: ProjectSettingsHold
) -> dict[str, Any]:
    """*settings* less Crew's own file asks that a seed Claude Code saved again carries,
    when they take the settings past one spawn's argument limit.

    For an adapter below 0.114.0, which puts them on the command line, where a start
    fails with ``E2BIG``. As a chat session in that folder does, the write-protected
    asks go first, the credential-path asks only if the rest is still past the budget,
    with one warning naming the last set dropped. An ask another held file carries stays.
    """
    import json
    from pathlib import Path

    from kiro_crew import platform_compat
    from kiro_crew.acp import client_claude_file_asks as file_asks
    from kiro_crew.acp import client_claude_session as session
    from kiro_crew.agent_sdk.claude_project_settings_gate import project_settings_hold

    text = json.dumps(settings, ensure_ascii=False, separators=(",", ":"))
    if platform_compat.IS_WINDOWS:
        size = len(text.encode("utf-16-le", "surrogatepass")) // 2
    else:
        size = len(text.encode("utf-8", "surrogatepass"))
    path = Path(work_dir) / ".claude" / "settings.local.json"
    if size <= session._CLAUDE_SETTINGS_ARG_LIMIT or not (
        session._holds_crew_seed_claude_code_resaved(path)
    ):
        return settings
    others = project_settings_hold(work_dir, local_is_crews=True, tiers_out=hold.tiers)
    kept = {rule for kind, rule in others.restrictions if kind == "ask"}
    try:
        write = set(file_asks._claude_write_ask_rules()) - kept
        credential = set(session._claude_credential_ask_rules()) - kept
    except (OSError, RuntimeError, ValueError):
        return settings

    def without(carried: dict[str, Any], rules: set[str]) -> dict[str, Any]:
        permissions = dict(carried.get("permissions") or {})
        permissions["ask"] = [rule for rule in permissions.get("ask", ()) if rule not in rules]
        return {**carried, "permissions": permissions}

    settings = without(settings, write)
    if session._fits_credential_ask_argv_budget(settings) or not credential:
        if write:
            file_asks._log_write_asks_over_argv_budget()
        return settings
    session._log_credential_asks_over_argv_budget()
    return without(settings, credential)


def _apply(params: dict[str, Any], agent_version: str | None) -> dict[str, Any]:
    from kiro_crew.acp.client_claude_session import _claude_adapter_honours_setting_sources
    from kiro_crew.agent_sdk.claude_project_settings_gate import carry_held_rules, folder_hold

    hold = folder_hold(params["cwd"])
    if not hold.tiers:
        return params
    if agent_version is not None and not _claude_adapter_honours_setting_sources(agent_version):
        raise ClaudeAuxSettingsUnroutable(
            "the folder's Claude settings are held and this adapter cannot leave them out"
        )
    meta = dict(params.get("_meta") or {})
    claude_code = dict(meta.get("claudeCode") or {})
    options = dict(claude_code.get("options") or {})
    options["settingSources"] = hold.setting_sources()
    seed = _crews_own_seed(params["cwd"]) if "local" in hold.tiers else None
    if seed is not None:
        # The ``local`` tier is out for a repository root's file, which also drops
        # Crew's own seed in the work dir: it rides inline, as in a chat session.
        options["settings"] = _merged(seed, options.get("settings"))
    if seed is not None or hold.restrictions or hold.switches:
        from kiro_crew.acp.harness.claude import (
            CLAUDE_SETTINGS_STDIN_DELIVERY,
            name_settings_delivery,
            settings_go_over_stdin,
        )

        # The held tier's own restrictions still apply, as in a chat session, and the
        # grown settings name their delivery again: an envelope that named stdin keeps
        # it; any other request takes the flag, past the argv budget the adapter's own.
        over_stdin = options.get("settingsDelivery") == CLAUDE_SETTINGS_STDIN_DELIVERY
        if hold.restrictions or hold.switches:
            options["settings"] = carry_held_rules(options.get("settings"), hold)
            if (
                seed is None
                and "local" in hold.tiers
                and agent_version is not None
                and not settings_go_over_stdin(agent_version)
            ):
                options["settings"] = _without_resaved_seed_asks(
                    params["cwd"], options["settings"], hold
                )
        name_settings_delivery(options, over_stdin=over_stdin)
    claude_code["options"] = options
    meta["claudeCode"] = claude_code
    return {**params, "_meta": meta}


def aux_claude_settings(
    backend: str, params: dict[str, Any], *, agent_version: str | None = None
) -> dict[str, Any]:
    """*params* with the folder's project-settings hold, when it is a bare Claude request.

    *agent_version* is the adapter's reported version, when the caller has one; below
    the ``settingSources`` floor a held folder's request is refused, and so is one
    whose adapter reported no version (``""``): unknown reads as below the floor.
    ``None`` means the caller has no handshake to read it from. Blocking: it runs
    inside ``project_mcp_holds.hold_session_params``'s thread, so a session on another
    backend never reaches it.
    """
    if backend not in ACP_BACKENDS_SEED_LOCAL_SETTINGS or not params.get("cwd"):
        return params
    options = ((params.get("_meta") or {}).get("claudeCode") or {}).get("options") or {}
    if "settingSources" in options:
        return params
    return _apply(params, agent_version)
