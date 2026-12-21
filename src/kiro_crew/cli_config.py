"""CLI config subcommand — get, set, edit configuration values."""

from __future__ import annotations

import argparse
import base64
import errno
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import beacon, platform_compat
from kiro_crew.atomic_write import retry_read_sharing_window
from kiro_crew.cli_config_settings_checks import settings_value_error
from kiro_crew.config import KiroCrewConfig, loader, loosening_provenance
from kiro_crew.config.loader import (
    ConfigReadError,
    ConfigWriteRefused,
    ResourceLimitsConfig,
    read_config_text,
    read_endorsed_config_text,
    update_config_locked,
    workspace_dir_from_entry,
)
from kiro_crew.config.paths import config_dir
from kiro_crew.config.resolution import (
    _SECTION_KEYS_EMITTED_ELSEWHERE,
    _deep_merge,
    drop_extra_section_keys,
)
from kiro_crew.config.sections import _migrate_workspaces, _sanitize_bot_name
from kiro_crew.config.sections_dashboard import (
    dashboard_replacing_non_object,
    previews_replacing_non_object,
)
from kiro_crew.config.sections_tailnet import TAILNET_OPENING_PATHS
from kiro_crew.config.superseded_defaults import (
    ack_explicit_write_tree,
    acked_superseded,
    adopt_coerced_keys,
    adopted_superseded,
    adoption_summary,
    coerced_value_drift,
    coercion_summary,
    drift_is_acked,
    drift_summary,
    drop_acks,
    drop_drifted_keys,
    record_acks,
    record_adoptions,
    stored_value_or_none,
    superseded_default_drift,
)
from kiro_crew.config.write_provenance import record_path
from kiro_crew.hooks import safe_read_file
from kiro_crew.sel import sel
from kiro_crew.user_json import loads_user_json, strict_json_equal, strip_utf8_bom, wide_bom_reason
from kiro_crew.windows_programs import editor_launch

if TYPE_CHECKING:
    from kiro_crew.config.schema import ConfigEntry

_MISSING = object()


def config_path() -> Path:
    """The base ``config.json``, looked up on the loader at call time.

    A name bound by ``from loader import config_path`` keeps whatever object the loader
    held at this module's first import, so a substitute in force then (a test's
    monkeypatch) would outlive its own undo and redirect every later save.
    """
    return loader.config_path()


def config_local_path() -> Path:
    """The ``config.local.json`` overlay, looked up on the loader at call time."""
    return loader.config_local_path()


#: How the OS sandbox refuses a write to a sealed config file: Seatbelt answers
#: ``EPERM``, and a Linux read-only file bind answers ``EROFS`` for an in-place write
#: and ``EBUSY`` for the rename ``atomic_write`` publishes with.
_SEALED_CONFIG_ERRNOS = frozenset({errno.EPERM, errno.EACCES, errno.EROFS, errno.EBUSY})


def _names_sealed_config(exc: OSError) -> bool:
    """Whether *exc* was raised against ``config.json``, ``config.local.json`` or their provenance.

    The publishing ``os.replace(tmp, path)`` reports the temp as ``filename`` and the
    destination as ``filename2``; an in-place ``open(path, "w")`` reports only
    ``filename``. Either way the sealed file is one of the two. A failure that names
    neither -- ``config edit``'s launch of an editor, a temp the data home itself
    refused -- is the caller's to report as what it is.
    """
    # Before it publishes, the config writer stores the endorsed copy and the publication
    # record inside the ``config-provenance`` directory, which is sealed the same way, so
    # a sandboxed save is refused there first, against a temp file of its own.
    sealed = {os.path.realpath(p) for p in (config_path(), config_local_path())}
    provenance = Path(os.path.realpath(record_path().parent))
    for name in (exc.filename, exc.filename2):
        if isinstance(name, (str, bytes, os.PathLike)):
            resolved = os.path.realpath(os.fsdecode(name))
            if resolved in sealed or Path(resolved).is_relative_to(provenance):
                return True
    return False


def _sandboxed_config_write_hint(exc: OSError) -> str | None:
    """The operator-facing reason a config write failed inside the agent sandbox.

    ``config.json`` and ``config.local.json`` are read-only to every sandboxed process
    (``sandbox._CREW_READONLY_LEAVES``) because they carry the switches that loosen
    confinement. Without this the refusal surfaces as a bare errno, which reads like a
    broken install. Decided from the failure itself -- a denial errno against one of
    the two sealed files or a path in their sealed ``config-provenance`` directory --
    and not from ``KIROCREW_SANDBOX_ACTIVE``: ``cli.main()`` pops that marker before
    dispatch so an inherited value can never buy a sandbox bypass, which means it is
    never set by the time this runs. ``None`` for any other failure, so the caller's
    own error path still reports a genuinely read-only or full data home, or an editor
    the sandbox would not exec.
    """
    if exc.errno not in _SEALED_CONFIG_ERRNOS:
        return None
    if not _names_sealed_config(exc):
        return None
    return (
        "❌ The config file was not written. Inside the agent sandbox config.json and "
        "config.local.json are read-only, so an agent cannot change the settings that "
        "confine it: change the setting in the dashboard (Settings), or run this command "
        "from your own terminal. Outside the sandbox, check the file's permissions."
    )


def _refuse_missing_workspace_dirs(data: dict, current: dict) -> dict:
    """Refuse a new or changed ``workspaces`` entry whose ``dir`` is not an existing directory.

    Same stance as ``workspace update``. The base dir is exempt: it is made on first use.
    """
    workspaces = data.get("workspaces")
    if not isinstance(workspaces, dict):
        return data
    on_disk = current.get("workspaces")
    old = _migrate_workspaces(on_disk) if isinstance(on_disk, dict) else {}
    base = workspace_dir_from_entry(None)
    for name, entry in _migrate_workspaces(workspaces).items():
        if name in old and old[name].dir == entry.dir:
            continue  # an unchanged binding is not this write's to judge
        try:
            path = workspace_dir_from_entry(entry)
            usable = isinstance(entry.dir, str) and (path == base or path.is_dir())
        except (RuntimeError, OSError, TypeError, ValueError):  # unknown ``~user``, bad type
            usable = False
        if not usable:
            raise ConfigWriteRefused(
                f"workspace {name!r}: dir {entry.dir!r} is not an existing directory"
            )
    return data


def _ack_edited_values(prefix: str, old: object, new: object) -> None:
    """Ack each value of *new* that differs from *old*, as ``config set`` acks what it writes.

    Values the edit left as they were are not acked: they are not a choice made now.
    """
    if isinstance(old, dict) and isinstance(new, dict):
        for child, child_value in new.items():
            key = f"{prefix}.{child}" if prefix else child
            if child in old:
                _ack_edited_values(key, old[child], child_value)
            else:
                ack_explicit_write_tree(key, child_value)
    elif not strict_json_equal(old, new):
        ack_explicit_write_tree(prefix, new)


def _warn_if_bot_name_altered(key: str, parsed: object) -> None:
    """Warn when a stored ``agent.bot_name`` will load differently from the typed value.

    ``config set`` stores and echoes the raw value, but the loader runs it
    through ``_sanitize_bot_name`` before any session reads it, dropping emoji,
    symbols and braces and capping the length.  The echoed ``✅`` line is the
    typed value, so without this the user learns nothing when the loaded name
    will differ — including the case where every character is dropped and the
    default name is used instead.  A non-text value never gets here: the
    declared-type check refuses it first.  The warning reports the loaded
    spelling; the write itself still succeeded, so this is advice, not a refusal.
    """
    if key != "agent.bot_name" or not isinstance(parsed, str):
        return
    loaded = _sanitize_bot_name(parsed)
    if loaded == parsed:
        return
    if loaded:
        print(
            f"⚠️  {key} will load as {json.dumps(loaded)}, not {json.dumps(parsed)} — "
            "the loader drops characters it cannot use in a name.",
            file=sys.stderr,
        )
    else:
        print(
            f"⚠️  {key} will load as empty — the loader drops every character of "
            f"{json.dumps(parsed)}, so the default name is used instead.",
            file=sys.stderr,
        )


_ADDRESS_SPACE_KEY = "resource_limits.max_address_space_mb"


def _non_finite_paths(key: str, parsed: object) -> list[str]:
    """Each dotted path under *key* whose value is a NaN or infinite float."""
    if isinstance(parsed, float) and not math.isfinite(parsed):
        return [key]
    if isinstance(parsed, dict):
        return [p for k, v in parsed.items() for p in _non_finite_paths(f"{key}.{k}", v)]
    if isinstance(parsed, list):
        return [p for i, v in enumerate(parsed) for p in _non_finite_paths(f"{key}[{i}]", v)]
    return []


def _warn_if_not_finite(key: str, parsed: object) -> None:
    """Warn when a write stores ``NaN`` or ``Infinity``, which the setting never uses.

    ``nan``, ``inf`` and an overflowing ``1e999`` parse as floats, pass the declared
    number type, and are written as the non-standard JSON tokens ``NaN`` and
    ``Infinity``. The loader's number reader (``config.fields._safe_float`` / ``_safe_int``) then
    replaces a non-finite value with the key's default, so the ``✅`` line names a
    value that never takes effect. Advice only: the write itself already succeeded.
    """
    for path in _non_finite_paths(key, parsed):
        print(
            f"⚠️  {path} is not a finite number: it is saved, but a number setting "
            "loads it as its default, so it will not take effect.",
            file=sys.stderr,
        )


def _warn_if_address_space_capped(key: str, parsed: object) -> None:
    """Warn when a write turns on the ``RLIMIT_AS`` cap, ``max_address_space_mb``.

    The cap is on VIRTUAL memory, applied soft == hard to every spawned tool, so
    a number that reads like a generous memory ceiling stops Node/V8 and GraalVM
    native binaries from starting at all. The resident cap most writers mean is
    ``max_memory_mb``. Covers the leaf write and a whole ``resource_limits``
    object. Advice only: the write itself already succeeded.
    """
    if key == "resource_limits":
        section = parsed
    elif key == _ADDRESS_SPACE_KEY:
        section = {"max_address_space_mb": parsed}
    else:
        return
    if not ResourceLimitsConfig.from_raw(section).max_address_space_mb:
        return
    print(
        f"⚠️  {_ADDRESS_SPACE_KEY} caps VIRTUAL address space (RLIMIT_AS) on every "
        "spawned tool, not resident memory. Node/V8 (kiro-cli, npx MCP servers) and "
        "GraalVM native binaries reserve far more than they use and can fail to "
        "start below about 64 GiB (65536). To cap resident memory, set "
        "resource_limits.max_memory_mb instead.",
        file=sys.stderr,
    )


#: The dotted key whose names the gateway shares only once their launch is approved.
_SHARE_LIST_KEY = "mcp_gateway.stub_servers"


def _warn_unapproved_share_names(key: str, parsed: object) -> None:
    """Name each server written to the share list whose launch nobody approved.

    The share list names servers, but what a shared server runs is approved by
    content in MCP Management. The next gateway start refuses a listed server
    with no approved launch, and only the dashboard says so; the ``✅`` line
    alone reads as if sharing were on. The write itself still succeeded, so
    this is advice, not a refusal.
    """
    if key != _SHARE_LIST_KEY or not isinstance(parsed, list):
        return
    from kiro_crew.mcp_gateway.launch_approval import unapproved_share_names

    for name in unapproved_share_names(parsed):
        print(
            f"⚠️  {name} has no approved launch, so the gateway will not share it until "
            "you approve it in MCP Servers.",
            file=sys.stderr,
        )


def _config_cmd(args: argparse.Namespace) -> None:
    """Get or set config values."""
    try:
        _run_config_cmd(args)
    except OSError as exc:
        hint = _sandboxed_config_write_hint(exc)
        if hint is None:
            raise
        print(hint, file=sys.stderr)
        sys.exit(1)


def _show_policy_registry_mode(d: dict, key: str | None) -> None:
    """Make *d* show ``agent.mcp_registry_mode`` on where the security policy turns it on.

    Only what ``config get`` prints changes: the stored value is left as it is, so
    taking the field out of the policy gives the machine its own value back. When the
    printed value includes the key, stderr says where it comes from.
    """
    from kiro_crew.platform.governance import registry_mode_set_by_policy

    agent = d.get("agent")
    if not isinstance(agent, dict) or not registry_mode_set_by_policy():
        return
    agent["mcp_registry_mode"] = True
    if not key or key in ("agent", "agent.mcp_registry_mode"):
        print(
            "ℹ️  agent.mcp_registry_mode is true: your administrator's security policy "
            "sets it (mcp_registry_mode), and this machine's own value cannot turn it off.",
            file=sys.stderr,
        )


def _run_config_cmd(args: argparse.Namespace) -> None:
    action = getattr(args, "config_action", None)
    if action == "get":

        cfg = KiroCrewConfig.load()
        d = cfg.to_dict(live=True)
        key = getattr(args, "key", None)
        _show_policy_registry_mode(d, key)
        if isinstance(d.get("memory"), dict):
            from kiro_crew import pinned_memory

            # The runtime's reading, so a half-read config prints off here too.
            d["memory"]["pinned_memory"] = pinned_memory.effective_mode(cfg)
        sel().log_api_access(
            caller="cli",
            operation="config_get",
            outcome="allowed",
            source="cli",
            resources=key or "*",
        )
        if not key:
            print(json.dumps(d, indent=2))
            return
        val = _dict_get(d, key)
        if val is _MISSING:
            print(f"❌ Unknown key: {key}", file=sys.stderr)
            sys.exit(1)
        if isinstance(val, (dict, list)):
            print(json.dumps(val, indent=2))
        else:
            print(val)
    elif action == "set":

        file_path = getattr(args, "file", None)
        # ``is not None``, never truthiness: ``--value-base64=`` is the empty string and
        # means "set empty text".
        encoded = getattr(args, "value_base64", None)
        if encoded is not None and file_path:
            print("❌ --value-base64 cannot be combined with --file", file=sys.stderr)
            sys.exit(1)
        if file_path and args.key is not None:
            # ``--file`` replaces the whole document, so a positional key/value
            # alongside it has nothing well-defined to apply to. Keep the
            # ``--file`` write (the behaviour today) and say the key/value was
            # ignored, rather than silently dropping it.
            print(
                f"⚠️  ignoring the key/value ({args.key}) given with --file: "
                "--file replaces the whole document",
                file=sys.stderr,
            )
        if file_path:
            use_local = getattr(args, "local", False)
            fp = Path(file_path).expanduser().resolve()

            try:
                data = loads_user_json(safe_read_file(str(fp)))
            except PermissionError as e:
                print(f"❌ {e}", file=sys.stderr)
                sys.exit(1)
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
                reason = _wide_encoding_reason(e)
                print(
                    f"❌ {fp}: {reason}" if reason else f"❌ Invalid JSON: {e}",
                    file=sys.stderr,
                )
                sys.exit(1)
            if not isinstance(data, dict):
                # A JSON array or scalar parses fine but is not a config. Refusing
                # here keeps the file untouched; writing it through would leave a
                # config.json that every reader rejects.
                print(
                    f"❌ Not a config object: {fp} holds a JSON "
                    f"{type(data).__name__}, expected an object",
                    file=sys.stderr,
                )
                sys.exit(1)

            local_warnings: list[str] = []
            file_before: list[dict] = []

            def _mutate_from_file(cur: dict) -> dict:
                local_warnings.clear()
                file_before[:] = [cur]
                # Every new or changed workspace dir must exist, as on a base write.
                # The overlay wins over config.json, so for ``--local`` an entry is
                # "unchanged" against what is in force now: the base with this
                # overlay over it. An overlay entry with no ``dir`` keeps the base dir.
                if not use_local:
                    _refuse_missing_workspace_dirs(data, cur)
                else:
                    try:
                        base = json.loads(read_endorsed_config_text(config_path()))
                    except (OSError, ValueError):
                        base = {}
                    if not isinstance(base, dict):
                        base = {}
                    base_ws = base.get("workspaces")
                    over_ws = cur.get("workspaces")
                    current = {
                        "workspaces": {
                            **(base_ws if isinstance(base_ws, dict) else {}),
                            **(over_ws if isinstance(over_ws, dict) else {}),
                        }
                    }
                    # Per workspace: an entry the base already binds to this dir
                    # passes the base-only check, so save it and warn rather than refuse.
                    workspaces = data.get("workspaces")
                    entries = workspaces.items() if isinstance(workspaces, dict) else ()
                    for name, entry in entries:
                        one = {"workspaces": {name: entry}}
                        try:
                            _refuse_missing_workspace_dirs(one, current)
                        except ConfigWriteRefused as e:
                            _refuse_missing_workspace_dirs(one, base)
                            local_warnings.append(str(e))
                for key, value in data.items():
                    ack_explicit_write_tree(key, value)
                return data

            # ``--local`` writes the overlay (config.local.json), whose values win
            # over config.json, instead of replacing the base. The overlay is a
            # partial document and is not meta-stamped, the same as the keyed
            # ``config set --local`` path above.
            target = config_local_path() if use_local else config_path()
            try:
                update_config_locked(
                    target,
                    mutate=_mutate_from_file,
                    on_corrupt="reset",
                    stamp_meta=not use_local,
                )
            except ConfigReadError as e:
                # The file cannot be read, or its bytes cannot be kept aside, so it
                # is not reset: nothing was written.
                print(f"Error: {fp}: {e}", file=sys.stderr)
                sys.exit(1)
            except ConfigWriteRefused as e:
                # Third writer behind the publish floor, same report as the keyed
                # paths: nothing was written. The message names an env-var key
                # (never its value) or a workspace and its dir. Anchored on the file,
                # since there is no single key to name.
                print(f"❌ {fp}: {e}", file=sys.stderr)
                sys.exit(1)
            sel().log_api_access(
                caller="cli",
                operation="config_set_local_file" if use_local else "config_set_file",
                outcome="allowed",
                source="cli",
                resources=str(fp),
            )
            dest = "config.local.json" if use_local else file_path
            if use_local:
                print(f"✅ Overlay loaded from {file_path} (saved to {dest})")
                for warning in local_warnings:
                    print(f"⚠  {warning}", file=sys.stderr)
            else:
                print(f"✅ Config loaded from {file_path}")
            # Per top-level key, as the keyed writes judge theirs: for ``--local``
            # the value that loads, merged over config.json. A top-level key with a
            # literal dot names no section the loader reads, so it moves nothing.
            moves = [
                (top, file_before[0].get(top, _MISSING), data.get(top, _MISSING))
                for top in dict.fromkeys([*file_before[0], *data])
                if "." not in top
            ]
            if use_local:
                moves = [
                    (top, _loaded_at(top, old), _loaded_at(top, new)) for top, old, new in moves
                ]
            _print_restart_hint(moves, base=not use_local)
            gateway_section = data.get("mcp_gateway")
            if isinstance(gateway_section, dict):
                _warn_unapproved_share_names(_SHARE_LIST_KEY, gateway_section.get("stub_servers"))
        else:
            key = args.key
            value = args.value
            use_local = getattr(args, "local", False)
            if encoded is not None:
                if value is not None:
                    print(
                        "❌ Give the value as VALUE or as --value-base64, not both",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                try:
                    value = _decode_value_base64(encoded)
                except ValueError as decode_error:
                    print(f"❌ --value-base64: {decode_error}", file=sys.stderr)
                    sys.exit(1)
            if not key or value is None:
                print("Usage: kirocrew config set <key> <value>", file=sys.stderr)
                print("       kirocrew config set --local <key> <value>", file=sys.stderr)
                print("       kirocrew config set --file <path.json>", file=sys.stderr)
                sys.exit(1)
            # A list-typed key takes a list or is refused: the generic parser
            # answers an unparsable word with the STRING itself, and a string
            # stored under a list key is replaced by the default at load.
            parsed: object
            try:
                if _is_list_key(key):
                    parsed = _parse_list_value(key, value)
                else:
                    parsed = _parse_value(value)
                    escaped = _escaped_control_error(key, value, parsed)
                    if escaped:
                        raise ValueError(escaped)
            except ValueError as list_error:
                print(f"❌ {key}: {list_error}", file=sys.stderr)
                sys.exit(1)
            # A declared enum is checked on EVERY write, stored or not, and what is
            # written is the enum's own spelling. The load path's answer to a
            # value outside it is to degrade the setting with a WARNING nobody
            # reads. `stt.provider off` was accepted this way while `off` did not
            # exist, and the loader turned it into the one provider the user was
            # trying to escape (kirodotdev/KiroCrew#13179). An object is checked
            # leaf by leaf, so `agent '{"sandbox": "zzz"}'` is refused as
            # `agent.sandbox zzz` is.
            try:
                parsed = _declared_enum_leaves(key, parsed)
            except ValueError as enum_error:
                print(f"❌ {enum_error}", file=sys.stderr)
                sys.exit(1)
            # `stt.threads` stores an int but accepts `auto` as the spelling of 0.
            # Refused here rather than written and degraded at load, for the same
            # reason as the enum check above: the write is the last point where the
            # mistake is still attributable to the command that made it.
            if key == "stt.threads":
                from kiro_crew.stt.limits import MAX_THREADS, parse_threads

                threads = parse_threads(parsed)
                if threads is None:
                    print(
                        f"❌ {key}: {parsed!r} is not 'auto', 0, or a thread count "
                        f"from 1 to {MAX_THREADS}",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                parsed = threads
            # The failover block is refused here rather than logged and read as
            # off at load, for the same reason. Written whole, so its parts are
            # always checked together.
            if key.startswith("agent.acp_failover."):
                print(
                    "❌ agent.acp_failover is set as one object, e.g. "
                    '\'{"enabled": true, "chain": ["codex", "claude"]}\'',
                    file=sys.stderr,
                )
                sys.exit(1)
            if key == "agent.acp_failover":
                from kiro_crew.config.sections_agent_fields import validate_acp_failover

                try:
                    parsed = validate_acp_failover(parsed)
                except ValueError as failover_error:
                    print(f"❌ {key}: {failover_error}", file=sys.stderr)
                    sys.exit(1)
            # Fourth write path to telemetry.beacon_enabled, after the dashboard
            # PATCH and `telemetry enable`. Gated here too, and BEFORE the
            # local/base split so it covers both: `--local` writes the overlay,
            # which takes precedence over the base file, so leaving it ungated
            # would make the generic setter the one way to store `true` on a
            # pinned host — the same false-promise-on-a-privacy-control failure
            # the 403 exists to prevent. Only the enable direction is refused
            # (tightest-wins), matching the other two chokepoints.
            if key == "telemetry.beacon_enabled" and parsed is True:
                # Audited for the same reason as the other enforcement calls, with
                # its own tool name so the trail says which control refused.
                if beacon.is_governance_pinned_off(audit_tool="config_set_cli"):
                    print(
                        "❌ The anonymous beacon is pinned OFF by your "
                        "administrator's security policy (capabilities.telemetry).",
                        file=sys.stderr,
                    )
                    print(
                        "   Not writing config — the setting would have no effect.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
            # Same shape for the tailnet origin derivation, and placed here for the
            # same reason: BEFORE the local/base split, so `--local` (whose overlay
            # takes precedence over the base file) cannot become the one way to
            # store `true` on a pinned host. Only the enable direction is refused
            # (tightest-wins), matching the PATCH 403 and the startup gate.
            if key in TAILNET_OPENING_PATHS and parsed is True:
                from kiro_crew.dashboard import tailnet

                if tailnet.is_governance_pinned_off(audit_tool="config_set_cli_tailnet"):
                    print(
                        "❌ Tailnet dashboard access is pinned OFF by your "
                        "administrator's security policy "
                        "(capabilities.tailnet_origin).",
                        file=sys.stderr,
                    )
                    print(
                        "   Not writing config — the setting would have no effect.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
            # Both destinations take the key check, BEFORE the split: the
            # overlay outranks config.json, so a key nothing reads written there
            # looks like a pinned setting and silently does nothing
            # (e.g. `config set --local memory.enabled false`).
            _refuse_unknown_key(key, parsed)
            model_error = _model_pin_error(key, parsed) or settings_value_error(key, parsed)
            if model_error:
                print(f"❌ {key}: {model_error}", file=sys.stderr)
                sys.exit(1)
            if use_local:
                p = config_local_path()

                # NOTE: unlike the automatic/background config writers (which now
                # fail closed via read_config_for_update), this interactive path
                # deliberately overwrites a corrupt overlay — the user typed an
                # explicit `config set --local` and sees the result on stdout.
                # Pinned by test_config_overlay.py::TestCliConfigSetLocal.
                #
                # on_corrupt="reset" handles the corrupt case inside the same
                # lock hold: the mutate callback receives {} and writes the
                # single key from scratch. No second critical section needed.
                dropped: list[str] = []
                local_before: list[object] = []

                def _mutate_local_overlay(_existing: dict) -> dict:
                    # Read under the same lock as the write, so the keys named
                    # are the ones this write really removed.
                    dropped[:] = _overlay_keys_dropped(_dict_get(_existing, key), parsed, key)
                    local_before[:] = [_dict_get(_existing, key)]
                    _dict_set_create(_existing, key, parsed)
                    ack_explicit_write_tree(key, parsed)
                    return _existing

                try:
                    update_config_locked(
                        p, mutate=_mutate_local_overlay, stamp_meta=False, on_corrupt="reset"
                    )
                except ConfigReadError as e:
                    # The overlay cannot be read, or its bytes cannot be kept aside,
                    # so it is not reset: nothing was written.
                    print(f"Error: {key}: {e}", file=sys.stderr)
                    sys.exit(1)
                except ConfigWriteRefused as e:
                    # The publish floor refused the document before writing it; the
                    # message names the offending env-var key and never its value.
                    print(f"❌ {key}: {e}", file=sys.stderr)
                    sys.exit(1)

                sel().log_api_access(
                    caller="cli",
                    operation="config_set_local",
                    outcome="allowed",
                    source="cli",
                    resources=f"{key}={json.dumps(parsed)}",
                )
                print(f"✅ {key} = {json.dumps(parsed)} (saved to config.local.json)")
                _print_restart_hint(
                    [(key, _loaded_at(key, local_before[0]), _loaded_at(key, parsed))]
                )
                if dropped:
                    _print_dropped_overlay_keys(key, dropped)
                _warn_if_bot_name_altered(key, parsed)
                _warn_if_address_space_capped(key, parsed)
                _warn_unapproved_share_names(key, parsed)
                _warn_if_not_finite(key, parsed)
            else:
                base_before: list[object] = []

                def _mutate_base(existing: dict) -> dict:
                    # Apply the set on the freshly-locked raw data.
                    # Key was already validated above; use _dict_set_create so
                    # sections that were never written (still at defaults) get
                    # their intermediate keys created.
                    # *existing* is config.json as stored, which holds no overlay
                    # values to keep out, so every other key is left as it is.
                    base_before[:] = [_dict_get(existing, key)]
                    _dict_set_create(existing, key, parsed)
                    ack_explicit_write_tree(key, parsed)
                    return existing

                try:
                    update_config_locked(config_path(), mutate=_mutate_base)
                except ConfigReadError as e:
                    print(
                        f"❌ Cannot set key in a corrupt config.json: {e}",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                except ConfigWriteRefused as e:
                    # Same shape as the corrupt-file refusal: nothing was written, and
                    # the message names the offending env-var key, never its value.
                    print(f"❌ {key}: {e}", file=sys.stderr)
                    sys.exit(1)
                sel().log_api_access(
                    caller="cli",
                    operation="config_set",
                    outcome="allowed",
                    source="cli",
                    resources=f"{key}={json.dumps(parsed)}",
                )
                print(f"✅ {key} = {json.dumps(parsed)}")
                shadowed = _written_leaves_overlay_decides(key, parsed)
                if shadowed:
                    _print_overlay_shadowed_keys(sorted({_addressable_key(s) for s in shadowed}))
                _print_restart_hint([(key, base_before[0], parsed)], base=True)
                bot_name = ("agent", "bot_name")
                if not any(bot_name[: len(s)] == s for s in shadowed):
                    # A shadowed name never loads, so its sanitized spelling
                    # would name a value that does not apply either.
                    _warn_if_bot_name_altered(key, parsed)
                _warn_if_address_space_capped(key, parsed)
                _warn_unapproved_share_names(key, parsed)
                _warn_if_not_finite(key, parsed)
    elif action == "edit":

        p = config_path()
        # A dangling link is a config.json that cannot be read, not a fresh install.
        if not p.exists() and not p.is_symlink():
            cfg = KiroCrewConfig()
            cfg.save()
            print(f"👻 Created default config: {p}")
        sel().log_api_access(
            caller="cli",
            operation="config_edit",
            outcome="allowed",
            source="cli",
            resources=str(p),
        )
        _edit_config_endorsed(os.environ.get("EDITOR", "vi"))
    elif action == "defaults":
        _defaults_cmd(args)
    elif action == "pending":
        from kiro_crew.cli_config_pending import pending_cmd

        pending_cmd(args)
    else:
        print("Usage: kirocrew config {get,set,edit,defaults,pending}", file=sys.stderr)
        sys.exit(1)


def _run_editor(editor: str, path: Path) -> int:
    """Run *editor* on *path*, wait for it, and return its exit status.

    Ctrl-C is the editor's to handle, but the terminal also sends it to this process
    while the editor runs a shell command, so SIGINT is ignored here until it exits.

    On Windows ``windows_programs.editor_launch`` chooses how it starts, and an editor
    that ``CreateProcess`` cannot start prints one line here and exits 1.
    """
    try:
        proc = subprocess.Popen(editor_launch(editor, path), env=dict(os.environ))
    except OSError as e:
        if not platform_compat.IS_WINDOWS:
            raise
        print(
            f"❌ Could not start the editor {editor!r} ({e.strerror or e}); nothing was "
            "written. Set EDITOR to one program on PATH with no arguments, e.g. notepad",
            file=sys.stderr,
        )
        sys.exit(1)
    with proc:
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            return proc.wait()
        finally:
            signal.signal(signal.SIGINT, previous)


def _read_config_for_edit() -> str:
    """``config.json`` as the loader reads it, retrying the Windows sharing window.

    A sync client or a virus scanner can hold the file open for a moment without read
    sharing, which fails the read with ``PermissionError``; the loader retries that
    window, so the edit's reads do too.
    """
    path = config_path()
    return retry_read_sharing_window(lambda: read_endorsed_config_text(path), path)


def _edit_config_endorsed(editor: str) -> None:
    """Edit a copy of ``config.json`` in *editor* and publish it as Kiro Crew's own write.

    The copy is staged inside the sealed ``config-provenance`` directory, which no
    sandboxed process can write, so what is published is what the editor saved.
    Publishing goes through ``update_config_locked``, which endorses the bytes it
    writes, so the edit takes effect at once instead of waiting as an outside change.
    """
    loosening_provenance.refuse_save_if_pending(loosening_provenance.LEAF_CONFIG)
    try:
        # As the loader reads it, so bytes swapped onto the file are never what is edited.
        original_text = _read_config_for_edit()
    except UnicodeDecodeError as e:
        print(
            f"❌ {config_path()} is not UTF-8 text, so it cannot be edited here: {e}",
            file=sys.stderr,
        )
        sys.exit(1)
    except PermissionError as e:
        print(
            f"❌ Could not read {config_path()}, so the editor was not opened: {e}", file=sys.stderr
        )
        sys.exit(1)
    original = original_text.encode("utf-8")
    # A corrupt original (the repair path) counts as empty: every edited value is new.
    try:
        original_raw: object = json.loads(strip_utf8_bom(original_text))
    except json.JSONDecodeError:
        original_raw = {}
    original_doc: dict = original_raw if isinstance(original_raw, dict) else {}
    parent = config_dir() / loosening_provenance.RECORD_DIR_LEAF
    parent.mkdir(mode=0o700, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="edit-", dir=parent))
    staged = staging / "config.json"
    keep = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(staged, flags, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(original)
        status = _run_editor(editor, staged)
        edited = staged.read_bytes()
        keep = edited != original
        kept = f"; the edited copy is kept at {staged}" if keep else ""
        if status != 0:
            print(
                f"❌ The editor exited with status {status}; nothing was written{kept}",
                file=sys.stderr,
            )
            sys.exit(1)
        if not keep:
            # A GUI launcher (EDITOR=code) returns at once, before anything is saved.
            print(
                "No changes to config.json, so nothing was written. If you did save a "
                "change, the editor returned before you saved it: set EDITOR to an "
                "editor that waits until the file is closed."
            )
            return
        try:
            data = json.loads(strip_utf8_bom(edited.decode("utf-8")))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            print(f"❌ Invalid JSON: {e}{kept}", file=sys.stderr)
            sys.exit(1)
        if not isinstance(data, dict):
            print(
                f"❌ Not a config object: the edit holds a JSON "
                f"{type(data).__name__}, expected an object{kept}",
                file=sys.stderr,
            )
            sys.exit(1)

        def _mutate(_cur: dict) -> dict:
            try:
                current: str | None = _read_config_for_edit()
            except (FileNotFoundError, UnicodeDecodeError):
                current = None
            except PermissionError as e:
                raise ConfigWriteRefused(
                    f"Could not read {config_path()}, so this edit was not saved: {e}"
                ) from e
            if current != original_text:
                raise ConfigWriteRefused(
                    "config.json changed while the editor was open, so this edit was not saved"
                )
            # Under the lock and before the write, so the next load keeps the choice.
            _ack_edited_values("", original_doc, data)
            return data

        try:
            update_config_locked(config_path(), mutate=_mutate, on_corrupt="reset")
        except (ConfigReadError, ConfigWriteRefused) as e:
            print(f"❌ {e}{kept}", file=sys.stderr)
            sys.exit(1)
        except OSError as e:
            # A write still refused past its retry names the kept copy too. On Windows
            # a PermissionError that gets this far is another program's hold: the
            # harness mask refuses the staging copy before the editor runs.
            if platform_compat.IS_WINDOWS and isinstance(e, PermissionError):
                hint = f"❌ Could not write {config_path()} (another program may have it open): {e}"
            else:
                hint = _sandboxed_config_write_hint(e) or f"❌ Could not write {config_path()}: {e}"
            print(f"{hint.removesuffix('.')}{kept}", file=sys.stderr)
            sys.exit(1)
        keep = False
        print(f"✅ Saved {config_path()}")
    finally:
        if not keep:
            shutil.rmtree(staging, ignore_errors=True)


def _defaults_cmd(args: argparse.Namespace) -> None:
    """Review, adopt, or affirm stored values that no longer match the shipped ones.

    Two kinds, and the difference decides what an operator may do:

    - a SUPERSEDED DEFAULT still wins, so it may be a deliberate choice. It can be
      adopted away or affirmed.
    - a COERCED value cannot win -- the loader replaces it at parse time -- so there
      is nothing to affirm and ``--keep`` refuses it by name rather than promising a
      setting that never takes effect.

    Three modes over one detection pass, so the list an operator reads and the set a
    flag acts on cannot disagree:

    - no flag: list both kinds, marking anything already affirmed.
    - ``--adopt``: remove the keys, so the loader resolves the current default.
      Rewriting is safe here where it is not on the load path because the operator
      asked by name, and only a key that IS drifted or coerced is ever removed.
      Detection runs again inside the write lock, so a value changed since it was
      listed is left alone.
    - ``--keep``: record the stored values as intentional, silencing the load-path
      notice for exactly those values. Changing a value later reports it again.

    A bare ``--adopt``/``--keep`` skips keys already affirmed, so it cannot silently
    undo an earlier decision; naming a key explicitly still acts on it. A key that
    is neither drifted nor coerced is refused rather than silently ignored, because
    a typo would otherwise read as success.
    """
    wanted = list(getattr(args, "keys", None) or [])
    listing = not (getattr(args, "adopt", False) or getattr(args, "keep", False) or wanted)
    if listing:
        # BEFORE config.json is opened: a ledger can outlive or outlast the file it
        # describes, and what an earlier load removed is still the answer to the
        # question this command was asked -- a missing or corrupt config must not
        # hide it. Listing only; an adopted key is not an --adopt/--keep target.
        _print_adopted()
    path = config_path()
    try:
        raw = json.loads(read_config_text(path))
    except FileNotFoundError:
        print("✅ No config.json yet — the current defaults already apply.")
        return
    except OSError as e:
        print(f"❌ Could not read {path}: {e}", file=sys.stderr)
        sys.exit(1)
    except ValueError as e:
        # ValueError covers both shapes of unreadable content without restating
        # them: json.JSONDecodeError and UnicodeDecodeError are both subclasses.
        print(f"❌ Could not read {path}: {e}", file=sys.stderr)
        sys.exit(1)
    if not isinstance(raw, dict):
        print(f"❌ {path} is not a JSON object", file=sys.stderr)
        sys.exit(1)

    # acked={} so the operator sees the whole truth; an ack answers the unsolicited
    # load-path line, not the question they just typed.
    drifted = superseded_default_drift(raw, acked={})
    coerced = coerced_value_drift(raw)
    acked = acked_superseded()
    if wanted:
        known = {e.dotted_key for e in drifted} | {c.dotted_key for c, _ in coerced}
        unknown = [k for k in wanted if k not in known]
        # ``--adopt`` is not held, so its own boot load may already have adopted a
        # named auto-adopt row: that key is done, not unknown.
        # Done means the ledger names it AND config.json does not store it: a key
        # that still holds a value is drift (adopted below) or not drift (refused).
        adopted_now = adopted_superseded() if getattr(args, "adopt", False) else {}
        done = [k for k in unknown if k in adopted_now and stored_value_or_none(raw, k) is None]
        for key in done:
            print(f"✅ {adoption_summary(key, adopted_now[key])}")
        unknown = [k for k in unknown if k not in done]
        wanted = [k for k in wanted if k not in done]
        if not wanted and not unknown:
            return
        if unknown:
            print(
                "❌ Not holding a superseded default or a coerced value: " + ", ".join(unknown),
                file=sys.stderr,
            )
            print(
                "   Run 'kirocrew config defaults' with no arguments to see the list.",
                file=sys.stderr,
            )
            sys.exit(1)
        drifted = [e for e in drifted if e.dotted_key in wanted]
        coerced = [(c, v) for c, v in coerced if c.dotted_key in wanted]

    if not drifted and not coerced:
        print("✅ No stored value holds a superseded default.")
        return

    keeping = getattr(args, "keep", False)
    if keeping and coerced:
        # There is nothing to affirm: the loader replaces the value whatever the
        # operator thinks of it, so recording it as intentional would promise a
        # setting that never takes effect.
        for centry, stored in coerced:
            print(
                f"⚠️  {centry.dotted_key} ({stored!r}) cannot be kept — "
                f"the loader replaces it. Use --adopt to drop it.",
                file=sys.stderr if wanted else sys.stdout,
            )
        coerced = []
        if not drifted:
            return

    if (getattr(args, "adopt", False) or keeping) and not wanted:
        # A bare --adopt/--keep means "all of them", and an affirmed value is not
        # one of them: the operator already answered for that key, so sweeping it
        # up here would silently undo their decision. Naming a key explicitly
        # still acts on it -- that is the operator saying so again.
        drifted = [e for e in drifted if not drift_is_acked(e, acked)]
        if not drifted and not coerced:
            print("✅ Nothing left to act on — every remaining value is acknowledged.")
            print("   Name a key explicitly to change one of those.")
            return

    keys = [e.dotted_key for e in drifted]

    if getattr(args, "adopt", False):
        removed: list[str] = []
        rewritten: dict[str, str] = {}
        coerced_keys = [c.dotted_key for c, _ in coerced]

        def _mutate(existing: dict) -> dict:
            # Re-detect inside the lock: the document read above is a snapshot, and
            # removing a key whose value changed since would discard a live choice.
            # The row is what was selected, not its key: a key can have a row per old
            # default, and a value moved from one of them to another is a new choice.
            fresh_entries = [
                e for e in superseded_default_drift(existing, acked={}) if e in drifted
            ]
            fresh = [e.dotted_key for e in fresh_entries]
            # An auto-adopt row is one-shot: record it as adopted BEFORE the removal,
            # the same marker-first order the load path uses. Without the record, a
            # value the operator writes back later would be auto-removed on the next
            # load. A failed record raises and aborts this write.
            auto = {
                e.dotted_key: stored_value_or_none(existing, e.dotted_key)
                for e in fresh_entries
                if e.auto_adopt
            }
            if auto:
                record_adoptions(auto)
            removed.extend(drop_drifted_keys(existing, fresh))
            # A coerced key is not dropped but REWRITTEN as what the loader resolves
            # it to (or dropped only when that is the default), so adopting never
            # moves the effective setting: an unknown speech provider that runs as
            # `off` stays `off`, rather than becoming the default `local` that the
            # user may have been trying to escape.
            live_coerced = [
                (c, v) for c, v in coerced_value_drift(existing) if c.dotted_key in coerced_keys
            ]
            for c, v in live_coerced:
                value = c.adopted_value(v)
                if value is not None:
                    rewritten[c.dotted_key] = value
            removed.extend(adopt_coerced_keys(existing, live_coerced))
            return existing

        try:
            update_config_locked(config_path(), mutate=_mutate)
        except ConfigReadError as e:
            print(f"❌ Cannot edit a corrupt config.json: {e}", file=sys.stderr)
            sys.exit(1)
        except ConfigWriteRefused as e:
            print(f"❌ {e}", file=sys.stderr)
            sys.exit(1)
        except OSError as e:
            # A read-only or full data home, or a refused link: report it and stop,
            # rather than letting the CLI die on a traceback.
            print(
                _sandboxed_config_write_hint(e) or f"❌ Could not write {config_path()}: {e}",
                file=sys.stderr,
            )
            sys.exit(1)
        # An adopted key no longer stores the acked value, so its ack is dead
        # bookkeeping; dropping it keeps a later deliberate choice reportable.
        try:
            if removed:
                drop_acks(removed)
        except OSError as e:
            print(f"⚠️  Adopted, but could not update acknowledgments: {e}", file=sys.stderr)
        sel().log_api_access(
            caller="cli",
            operation="config_adopt_defaults",
            outcome="allowed",
            source="cli",
            resources=",".join(removed) or "none",
        )
        # An overlay value outranks the base file, so for a key it also carries the
        # EFFECTIVE value does not change -- saying the default now applies would be
        # false. Report what actually happened instead.
        overridden = _overlay_keys(removed)
        for key in removed:
            if key in rewritten:
                print(f"✅ {key} set to {rewritten[key]!r} — what the stored value already ran as")
            elif key in overridden:
                print(f"✅ {key} removed from config.json — config.local.json still overrides it")
            else:
                print(f"✅ {key} removed — the current default now applies")
        if not removed:
            print("Nothing removed — the stored values changed since they were listed.")
        # The schema's restart=True mark is the one statement of which fields a
        # running gateway cannot adopt, so the restart hint names exactly those keys
        # -- and only where the effective value moved: an overlay-shadowed key runs
        # the same value after the edit as before it.
        # Imported here: the schema builds the full registry at import time, which
        # the listing and --keep paths never need.
        from kiro_crew.config.schema import requires_restart

        restart_bound = [key for key in removed if key not in overridden and requires_restart(key)]
        if restart_bound:
            print(
                "\nRestart the gateway for a running instance to pick up: "
                + ", ".join(restart_bound)
            )
        return

    if keeping:
        try:
            recorded = record_acks(keys)
        except ConfigReadError as e:
            print(f"❌ Cannot read a corrupt config.json: {e}", file=sys.stderr)
            sys.exit(1)
        except ConfigWriteRefused as e:
            print(f"❌ {e}", file=sys.stderr)
            sys.exit(1)
        except OSError as e:
            print(f"❌ Could not record acknowledgments: {e}", file=sys.stderr)
            sys.exit(1)
        if not recorded:
            print("Nothing recorded — the stored values changed since they were listed.")
            return
        sel().log_api_access(
            caller="cli",
            operation="config_keep_defaults",
            outcome="allowed",
            source="cli",
            resources=",".join(recorded),
        )
        notes = {e.dotted_key: e.note for e in drifted if e.note}
        for key in recorded:
            print(f"✅ {key} recorded as intentional — no longer reported")
            if key in notes:
                # Said again at the moment of affirming: the note is a fact the
                # choice to keep depends on, and this is the last line they read.
                print(f"   Note: {notes[key]}.")
        print("\nChanging one of these values later reports it again.")
        return

    for entry in drifted:
        mark = "✅ acknowledged as intentional" if drift_is_acked(entry, acked) else "ℹ️ "
        print(f"{mark} {drift_summary(entry)}\n")
    for centry, stored in coerced:
        print(f"ℹ️  {coercion_summary(centry, stored)}\n")
    if coerced or any(not drift_is_acked(e, acked) for e in drifted):
        print("Take the current defaults:  kirocrew config defaults --adopt")
        print("Affirm your values:         kirocrew config defaults --keep")
        print("Either accepts specific keys, e.g. --keep session.autocompact_pct")


def _print_adopted() -> None:
    """List what the load path already auto-adopted, with the undo for each.

    Listing only: an adopted key holds no stored value any more, so it is neither
    drift nor something ``--adopt``/``--keep`` can act on, and it is deliberately not
    folded into the ``known`` set those flags validate against. It is shown because
    the only other announcement was one WARNING line in a gateway log, and "what did
    the upgrade change in my file" is exactly the question a bare listing asks.
    """
    for dotted, removed in sorted(adopted_superseded().items()):
        print(f"ℹ️  {adoption_summary(dotted, removed)}\n")


def _overlay_keys(dotted_keys: list[str]) -> set[str]:
    """Return the subset of *dotted_keys* that ``config.local.json`` also carries.

    Removing such a key from the base file does not change the value the loader
    resolves -- the overlay still wins -- so the adopt report must not claim the
    current default now applies. Reads only, and treats an unreadable overlay as
    carrying nothing: a wrong claim is worse than a missing note either way, and
    every other surface already tolerates a broken overlay.
    """
    raw = _read_overlay()
    found = set()
    for dotted in dotted_keys:
        if _dict_get(raw, dotted) is not _MISSING:
            found.add(dotted)
    return found


def _read_overlay() -> dict:
    """Return ``config.local.json`` as a dict, or ``{}`` when absent or unreadable."""
    # Read as the loader reads it, so a pending hand edit the sandbox has not
    # endorsed (or a deleted file with an endorsed copy) answers like the load.
    try:
        raw = json.loads(read_endorsed_config_text(config_local_path()))
    except (OSError, ValueError):
        # ValueError covers malformed JSON and invalid UTF-8 alike; either way the
        # overlay is treated as carrying nothing.
        return {}
    return raw if isinstance(raw, dict) else {}


def _overlay_shadowing_keys(leaf_paths: list[tuple[str, ...]]) -> set[tuple[str, ...]]:
    """Return the overlay key paths that decide any of *leaf_paths* at load.

    The loader deep-merges ``config.local.json`` over ``config.json``: objects
    merge, any other overlay value replaces the base value whole. So a written
    leaf is decided by the overlay when the overlay holds a value at that leaf,
    or a non-object value at one of its ancestors (reported as that ancestor).
    Paths are segment tuples, so a mapping key holding a literal dot (a model
    id such as ``custom.v1``) stays one segment. Reads only; an unreadable
    overlay carries nothing, as in ``_overlay_keys``.
    """
    raw = _read_overlay()
    found = set()
    for parts in leaf_paths:
        cur: object = raw
        for i, part in enumerate(parts):
            if not isinstance(cur, dict) or part not in cur:
                break
            cur = cur[part]
            if i == len(parts) - 1 or not isinstance(cur, dict):
                found.add(parts[: i + 1])
                break
    return found


def _written_leaf_paths(key: str, value: object) -> list[tuple[str, ...]]:
    """Return the leaf key paths a ``config set <key> <value>`` writes.

    A scalar or list writes *key* itself; an object writes each of its leaves,
    so an overlay key the object does not mention is not reported as shadowed.
    """
    out: list[tuple[str, ...]] = []

    def walk(path: tuple[str, ...], v: object) -> None:
        if not isinstance(v, dict) or not v:
            out.append(path)
            return
        for child, child_value in v.items():
            walk(path + (str(child),), child_value)

    walk(tuple(key.split(".")), value)
    return out


def _written_leaves_overlay_decides(key: str, value: object) -> set[tuple[str, ...]]:
    """The overlay key paths that decide a leaf a base ``config set <key> <value>`` wrote.

    :func:`_overlay_shadowing_keys` over :func:`_written_leaf_paths`, less an empty
    object written where the overlay holds an object: the deep merge keeps the
    overlay's keys over it, so the write still clears every other key there.
    """
    overlay = _read_overlay()
    depth = len(key.split("."))
    return {
        path
        for path in _overlay_shadowing_keys(_written_leaf_paths(key, value))
        if not (_leaf_at(value, path[depth:]) == {} and isinstance(_leaf_at(overlay, path), dict))
    }


def _addressable_key(path: tuple[str, ...]) -> str:
    """Spell *path* as a dotted key ``config get``/``config set`` can address.

    A segment holding a literal dot cannot be spelled in a dotted key, so the
    key stops at the parent that holds it.
    """
    kept: list[str] = []
    for part in path:
        if "." in part:
            break
        kept.append(part)
    return ".".join(kept)


def _print_overlay_shadowed_keys(keys: list[str]) -> None:
    """Say that ``config.local.json`` still decides keys a base write just stored.

    The overlay deep-merges over ``config.json`` at load, so the value written
    there does not apply while the overlay sets the key. Advice on stderr, not a
    refusal: the write succeeded and takes effect once the overlay drops the key.
    The overlay's value is not printed; ``config get`` shows what loads.
    """
    for key in keys:
        print(
            f"⚠️  {key} is also set in config.local.json, which overrides config.json, "
            "so the value just saved does not apply until that key is removed there. "
            f"`kirocrew config get {key}` shows the value that loads; "
            f"`kirocrew config set --local {key} <value>` changes it.",
            file=sys.stderr,
        )


def _print_restart_hint(
    moves: list[tuple[str, object, object]],
    base: bool = False,
) -> None:
    """Say that a running gateway keeps the old value of the ``restart=True`` keys a set moved.

    *moves* holds one ``(key, before, after)`` per key the write replaced: one for a
    keyed ``config set``, one per top-level key for a ``--file`` document. The config
    watcher reloads such a key but no applier adopts it, so each leaf the
    write set or dropped whose value moved and that the overlay does not shadow (a
    shadowed one never loads) is checked on its own, as ``config defaults --adopt``
    does per key. A leaf dropped from the overlay counts too: the base value it
    uncovers may differ. *base* marks a ``config.json`` write, whose leaves the
    overlay may shadow; each leaf, set or dropped, is checked against it on its own.
    """
    # Imported here: the schema builds the full registry at import time, which
    # the other config actions never need.
    from kiro_crew.config.schema import requires_restart

    keys: list[str] = []
    for key, before, after in moves:
        depth = len(key.split("."))
        # Both sides: replacing an object can drop a leaf the write never names.
        leaves: list[tuple[str, ...]] = []
        for side in (after, before):
            if side is not _MISSING:
                leaves += [leaf for leaf in _written_leaf_paths(key, side) if leaf not in leaves]
        for leaf in leaves:
            if base and _overlay_shadowing_keys([leaf]):
                continue
            if _leaf_at(before, leaf[depth:]) == _leaf_at(after, leaf[depth:]):
                continue
            dotted = _addressable_key(leaf)
            if requires_restart(dotted) and dotted not in keys:
                keys.append(dotted)
    if keys:
        print(
            "Restart the gateway for a running instance to pick up: "
            + ", ".join(keys)
            + " (kirocrew restart)"
        )


def _loaded_at(key: str, overlay_value: object) -> object:
    """The value that loads at *key* when the overlay holds *overlay_value* there.

    Merged over ``config.json`` as the loader merges, so a ``--local`` write that
    leaves the loaded value as it was asks for no restart.
    """
    try:
        raw = json.loads(read_endorsed_config_text(config_path()))
    except (OSError, ValueError):
        raw = {}
    base_value = _dict_get(raw, key) if isinstance(raw, dict) else _MISSING
    if overlay_value is _MISSING:
        return base_value
    if isinstance(base_value, dict) and isinstance(overlay_value, dict):
        return _deep_merge(base_value, overlay_value)
    return overlay_value


def _leaf_at(value: object, parts: tuple[str, ...]) -> object:
    """The value at segment path *parts* under *value*, or ``_MISSING``."""
    for part in parts:
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _dict_get(d: dict, key: str) -> object:
    """Get a value from a nested dict using dot-separated key."""
    parts = key.split(".")
    cur: object = d
    for p in parts:
        if not isinstance(cur, dict) or p not in cur:
            return _MISSING
        cur = cur[p]
    return cur


def _dict_set(d: dict, key: str, value: object) -> bool:
    """Set a value in a nested dict using dot-separated key. Returns False if parent missing."""
    parts = key.split(".")
    cur = d
    for p in parts[:-1]:
        if not isinstance(cur, dict) or p not in cur:
            return False
        cur = cur[p]
    if not isinstance(cur, dict):
        return False
    if parts[-1] not in cur:
        return False
    cur[parts[-1]] = value
    return True


def _refuse_unknown_key(key: str, parsed: object) -> None:
    """Exit with ``Unknown key`` unless *key* is one the loaded config can hold.

    Validated before any lock is taken. A declared leaf counts as existing even
    when it is not stored yet. Its value is type-checked on every write, stored
    or not: the generic parser turns ``007`` into ``7`` and ``true`` into a bool,
    so a stored string leaf would otherwise save a non-string
    (kirodotdev/KiroCrew#24957). A ``null`` on a stored leaf keeps passing, as
    it always has, except on the section keys below; the type check refuses it
    only on a first write.

    A ``<section>.<name>`` listed in ``_SECTION_KEYS_EMITTED_ELSEWHERE`` is
    accepted on both destinations: the loader reads it in that section, but
    ``to_dict()`` writes it from outside the section, so the loaded document may
    not show it. Its value is checked as on a first write, ``null`` included.
    The top-level registry row of such a field exits 1 and names the key the
    loader reads. A key under that row when it is an object
    (``slack_channels.<id>.activation``) exits 1 too, saying nothing reads it
    (:func:`_section_key_read_for`).
    """
    parts = key.split(".")
    if len(parts) == 2 and parts[1] in _SECTION_KEYS_EMITTED_ELSEWHERE.get(parts[0], frozenset()):
        _refuse_emitted_elsewhere_value(key, parts[0], parts[1], parsed)
        return
    unread = _section_key_read_for(key)
    if unread is not None:
        row, read_from = unread
        if key == row:
            print(f"❌ {key} is read from {read_from}. Set that key instead.", file=sys.stderr)
        else:
            print(
                f"❌ {key}: {row} is read from {read_from}, so nothing reads a key under it.",
                file=sys.stderr,
            )
        sys.exit(1)
    cfg = KiroCrewConfig.load()
    d = cfg.to_dict()
    # ``to_dict()`` re-emits keys a modelled section does not declare, so a
    # save keeps them. They exist in the document but no code reads them, so
    # existence is judged without them (the dashboard's config view does the
    # same); ``preserved`` says the refusal is about such a key.
    preserved = _dict_get(d, key) is not _MISSING
    drop_extra_section_keys(d, getattr(cfg, "_extra_keys", {}))
    preserved = preserved and _dict_get(d, key) is _MISSING
    stored = _dict_set(d, key, parsed)
    declared = _declared_entry(key)
    if declared is None:
        if stored:
            return
        print(f"❌ Unknown key: {key}", file=sys.stderr)
        if preserved:
            print(
                "   It is in config.json, but this version does not read it, "
                "so setting it changes nothing.",
                file=sys.stderr,
            )
        sys.exit(1)
    if stored and parsed is None:
        return
    type_error = _declared_type_error(declared, parsed)
    if type_error:
        print(f"❌ {key}: {type_error}", file=sys.stderr)
        if declared.type == "string":
            print(
                """   To store it as text, quote it as JSON, e.g. '"007"'.""",
                file=sys.stderr,
            )
        sys.exit(1)


def _refuse_emitted_elsewhere_value(key: str, section: str, name: str, parsed: object) -> None:
    """Exit 1 when *parsed* does not fit the field ``to_dict()`` writes *key* from.

    The registry declares these fields by their dataclass spelling
    (``slack_dm_activation``, ``observe_max_messages``) or under the section
    (``slack.trusted_bot_ids``), so the first row found among those spellings
    supplies the type. ``slack.dm_activation`` also takes the loader's own
    activation check, which would otherwise turn a bad value into ``mention``.
    """
    from kiro_crew.config.sections_slack import _VALID_ACTIVATIONS, _validate_activation

    for path in (key, f"{section}_{name}", name):
        entry = _declared_entry(path)
        if entry is not None:
            error = _declared_type_error(entry, parsed)
            if error:
                print(f"❌ {key}: {error}", file=sys.stderr)
                sys.exit(1)
            break
    if key == "slack.dm_activation" and _validate_activation(str(parsed)) != parsed:
        allowed = ", ".join(sorted(_VALID_ACTIVATIONS))
        print(
            f"❌ {key}: {parsed!r} is not one of the selectable values: {allowed}", file=sys.stderr
        )
        sys.exit(1)


def _section_key_read_for(key: str) -> tuple[str, str] | None:
    """The top-level registry row *key* is or sits under, and the key the loader reads.

    These rows are the dataclass spellings :func:`_refuse_emitted_elsewhere_value`
    takes its types from (``slack_dm_activation``, ``slack_channels``,
    ``observe_max_messages``, ``observe_ttl_hours``). The dataclass prefixes some
    of these fields with the section and not others, so both spellings are
    tried, and only a declared row counts: ``channels`` and
    ``slack_trusted_bot_ids`` have none and stay unknown keys. The loader reads
    each field only from its section, so nothing reads a value stored under the
    row, or under it when the row is an object (``slack_channels.C1.activation``
    gives ``("slack_channels", "slack.channels")``). A key under a scalar row
    stays an unknown key. None for every other key.
    """
    head, dot, rest = key.partition(".")
    for section, names in _SECTION_KEYS_EMITTED_ELSEWHERE.items():
        for name in names:
            if head not in (f"{section}_{name}", name):
                continue
            entry = _declared_entry(head)
            if entry is not None and (not dot or (rest and entry.type == "object")):
                return head, f"{section}.{name}"
    return None


def _overlay_keys_dropped(old: object, new: object, prefix: str) -> list[str]:
    """Dotted keys under *prefix* that writing *new* over *old* removes.

    Only a section (a dict) can lose keys: a whole-object write keeps what the
    object names, recursively, and drops the rest; a scalar written over a
    section drops all of it. Nothing is dropped when *old* is not a section.
    """
    if not isinstance(old, dict):
        return []
    if not isinstance(new, dict):
        return [f"{prefix}.{k}" for k in old]
    out: list[str] = []
    for k, v in old.items():
        if k in new:
            out.extend(_overlay_keys_dropped(v, new[k], f"{prefix}.{k}"))
        else:
            out.append(f"{prefix}.{k}")
    return out


def _print_dropped_overlay_keys(key: str, dropped: list[str]) -> None:
    """Name the overlay keys a whole-object ``config set --local`` removed.

    The replace is kept (it is the only CLI way to remove a pinned key); the
    hint only makes it visible and names the form that keeps siblings.
    """
    print(
        f"⚠️  {key} was replaced in config.local.json, so it no longer pins: "
        f"{', '.join(dropped)}",
        file=sys.stderr,
    )
    print(
        f"   To change one key and keep the rest, set it by its dotted name: "
        f"kirocrew config set --local {key}.<name> <value>",
        file=sys.stderr,
    )


def _dict_set_create(d: dict, key: str, value: object) -> None:
    """Set a value in a nested dict, creating intermediate dicts as needed."""
    parts = key.split(".")
    before = {parts[0]: d[parts[0]]} if parts[0] in d else {}
    cur = d
    for i, p in enumerate(parts[:-1]):
        if p not in cur or not isinstance(cur[p], dict):
            cur[p] = _replacement(parts[: i + 1], cur, {})
        cur = cur[p]
    cur[parts[-1]] = _replacement(parts, cur, value)
    if len(parts) > 1:
        # The whole section as written, over what it replaced: a key under a
        # replaced ``dashboard`` can be the ``feature_previews`` map itself.
        d[parts[0]] = _replacement(parts[:1], before, d[parts[0]])


def _replacement(path: list[str], parent: dict, value: object) -> object:
    """*value* as it is stored at *path* in *parent*, over what *parent* holds there.

    A ``dashboard`` or ``dashboard.feature_previews`` stored as a non-object reads as
    every preview off, so a map that replaces it keeps the default-on previews it does
    not name off.
    """
    if not (
        path[-1] in parent and not isinstance(parent[path[-1]], dict) and isinstance(value, dict)
    ):
        return value
    if path == ["dashboard"]:
        return dashboard_replacing_non_object(value)
    if path == ["dashboard", "feature_previews"]:
        return previews_replacing_non_object(value)
    return value


def _declared_entry(key: str) -> ConfigEntry | None:
    """The ``SCHEMA_REGISTRY`` entry for *key*, or None when nothing declares it.

    ``_dict_set`` navigates the CURRENT document, so a declared sub-key of a
    dict-typed field - ``dashboard.terminal.shell``, ``completion.enabled`` - is
    unreachable from ``config set`` until something else writes it first: the
    field's ``default_factory`` does not carry it and nothing merges the schema's
    defaults into a stored dict. This restores the key the schema promises.

    Membership in ``SCHEMA_REGISTRY`` is the strict reading of "declared", and
    the reason the check is not a walk of ``JSON_SCHEMA``: such a field sets
    ``additionalProperties: True``, so a walk would also accept a typo under it
    and write the misspelling to disk. A wildcard entry (``agents.*``) does not
    match a concrete path here, which leaves those keys exactly as they were.

    The entry itself is returned, not a bool, because the caller must also check
    the value against the declared type.

    Imported lazily to mirror ``config.validation``: the registry is built at
    import time, and the CLI's other verbs should not pay for it.
    """
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    for entry in SCHEMA_REGISTRY:
        if entry.path == key:
            return entry
    return None


#: Declared JSON Schema type -> the Python types ``_parse_value`` may produce for
#: it. Absent from this table means "no opinion": a type the CLI cannot usefully
#: check (or a future one) must not become a refusal.
_DECLARED_VALUE_TYPES: dict[str, tuple[type, ...]] = {
    "array": (list,),
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "object": (dict,),
    "string": (str,),
}


def _declared_enum_value(key: str, value: object) -> object:
    """*value* as the enum for *key* spells it, or *value* itself when *key* has no enum.

    Raises ``ValueError`` with the message to print when *value* is outside the
    enum. Like :func:`_declared_type_error` this runs on every write, stored or
    not, because the load path degrades an out-of-enum value rather than rejecting
    it -- so the write is the last point at which the mistake is still attributable
    to the command that made it. A key that declares no enum, or is not declared at
    all, keeps the behaviour it had.

    Spelling is the one leniency, and the CANONICAL spelling is what comes back:
    the loader normalizes case on some enum keys (``agent.log_level`` is
    upper-cased, ``agent.yolo_duration`` lower-cased and stripped) but matches
    others exactly, so writing the user's spelling would admit ``Local`` here and
    have the loader degrade it there -- the write-then-degrade gap this check
    exists to close. Writing the enum's own spelling closes it for every key at
    once. A value the loader would degrade is exactly what this check refuses.
    """
    entry = _declared_entry(key)
    if entry is None or not entry.enum_values:
        return value
    if key == "memory.inject_lessons_per_turn" and isinstance(value, bool):
        # Was a boolean before it had a shadow mode: `true` / `false` still
        # write its mode, as a stored bool reads.
        from kiro_crew.config.memory_sections import inject_lessons_per_turn_mode_from

        return inject_lessons_per_turn_mode_from(value)
    if value in entry.enum_values:
        return value
    if key == "stt.provider" and isinstance(value, str):
        # The schema enum lists only the built-ins; an edition-registered
        # provider is selectable too, by the loader's own rule.
        from kiro_crew.config.sections_stt import valid_stt_providers

        if value in valid_stt_providers():
            return value
    if isinstance(value, str):
        if key == "stt.model":
            resolved = _stt_model_canonical(value)
            if resolved is not None:
                return resolved
        folded = value.strip().casefold()
        for candidate in entry.enum_values:
            if isinstance(candidate, str) and candidate.casefold() == folded:
                return candidate
    allowed = ", ".join(str(v) for v in entry.enum_values)
    raise ValueError(f"{value!r} is not one of the selectable values: {allowed}")


def _declared_enum_leaves(key: str, value: object) -> object:
    """:func:`_declared_enum_value` at *key*, then at every leaf of an object *value*.

    An object written at a key above a declared enum holds each such leaf to it as
    the dotted key would, and writes it in the enum's own spelling. A ``null`` leaf
    is not checked: it is saved as before. The ``ValueError`` names the dotted key
    it is about.
    """
    try:
        value = _declared_enum_value(key, value)
    except ValueError as error:
        raise ValueError(f"{key}: {error}") from None
    if not isinstance(value, dict):
        return value
    return {
        name: leaf if leaf is None else _declared_enum_leaves(f"{key}.{name}", leaf)
        for name, leaf in value.items()
    }


def _stt_model_canonical(value: str) -> str | None:
    """The catalog row a stored ``stt.model`` spelling selects, or ``None``.

    ``stt.model`` is the one enum whose list holds CANONICAL rows while its
    loader also accepts aliases onto them. The write admits the alias and stores
    the row it names, the same way the dashboard's STT PUT does through
    ``stt_models.canonical_name`` -- a bare membership test would refuse
    ``stt.model turbo`` that the loader resolves to ``large-v3-turbo`` on every
    load. A second such key would earn a table; one does not.
    """
    from kiro_crew.stt import models as stt_models

    return stt_models.canonical_name(value)


def _declared_type_error(entry: ConfigEntry, value: object) -> str | None:
    """Why *value* does not fit *entry*'s declared type, or None when it fits.

    ``_parse_value`` cannot fail: an unparsable word becomes the string itself,
    so ``config set <integer key> nope`` would otherwise store ``"nope"`` and
    surface as a TypeError deep in whatever compares it (a terminal open reads
    ``max_sessions`` and does ``len(registry) >= max_sessions``). Refusing at the
    write is the only place the mistake is still attributable to the command.

    Checked on every write of a declared key, stored or not. A scalar union
    (``int | str``, declared ``integer`` with ``string`` in ``other_types``)
    accepts a value of any of its types, so ``"auto"`` stays writable there.
    """
    expected = _DECLARED_VALUE_TYPES.get(entry.type)
    if expected is None:
        return None
    for other in entry.other_types:
        extra = _DECLARED_VALUE_TYPES.get(other)
        if extra is None:
            return None
        expected = expected + extra
    if value is None and entry.nullable:
        return None
    # bool is a subclass of int, so an integer leaf would silently accept `true`.
    if isinstance(value, bool) and bool not in expected:
        return f"expected {entry.type}, got boolean"
    if not isinstance(value, expected):
        return f"expected {entry.type}, got {type(value).__name__}"
    return None


#: The model pins ``config set`` holds to their Settings PATCH spec's type, length
#: bound and pattern, with the ids each takes. The installer copies
#: ``knowledge.extraction_model`` into the knowledge agent's spec as written
#: (kirodotdev/KiroCrew#30336), and the decision gate scrubs a wake judge pin
#: outside the bare-id grammar from every judge decision. The other model pins keep
#: taking any id: one no catalog claims, such as a regional Bedrock profile,
#: reaches the wire unchanged.
_CHECKED_MODEL_PINS = {
    "knowledge.extraction_model": "a bare id, or provider/model",
    "decisions.nudge_wake.llm_model": "a bare id the decision gate accepts",
}


def _model_pin_error(key: str, value: object) -> str | None:
    """Why Settings would refuse this write of a pin in ``_CHECKED_MODEL_PINS``, or None.

    The pin is checked whether it is set by its dotted key or inside an object
    written at a key above it (``knowledge``, ``decisions.nudge_wake``). Inside an
    object the pin must be a string, as the dotted key's type check already requires;
    a ``null`` there passes, as it does on a stored leaf.
    """
    for pin, takes in _CHECKED_MODEL_PINS.items():
        if pin != key and not pin.startswith(key + "."):
            continue
        leaf = value
        if pin != key:
            for name in pin[len(key) + 1 :].split("."):
                leaf = leaf.get(name) if isinstance(leaf, dict) else None
            if leaf is not None and not isinstance(leaf, str):
                return f"expected string at {pin}, got {type(leaf).__name__}"
        if not isinstance(leaf, str):
            continue
        # Deferred: it loads the whole dashboard handlers package, which only these keys pay for.
        from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

        spec = _EDITABLE_CONFIG[pin]
        if len(leaf) > spec["max_len"]:
            return f"must be at most {spec['max_len']} characters"
        if not re.fullmatch(spec["pattern"], leaf):
            return f"{leaf!r} is not a model id Settings accepts ({takes})"
    return None


def _decode_value_base64(token: str) -> str:
    """The UTF-8 text a ``--value-base64`` token carries, or raise ``ValueError``.

    Strict standard Base64: an alphabet or padding error is refused rather than
    skipped, so a token a shell mangled never decodes to a different value. The empty
    token is valid and decodes to empty text.
    """
    try:
        raw = base64.b64decode(token, validate=True)
    except ValueError:  # binascii.Error is a ValueError
        raise ValueError("not valid standard Base64 (check the padding and alphabet)") from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("the decoded bytes are not valid UTF-8 text") from None


def _wide_encoding_reason(error: Exception) -> str | None:
    """The repair reason when a user-JSON file failed because it is UTF-16 or UTF-32.

    Windows PowerShell 5.1's ``>`` saves UTF-16 with a mark, which fails the UTF-8
    decode, and the error carries the file's bytes. UTF-16 with no mark and only
    ASCII text decodes, NULs and all, and fails the JSON parse instead, whose error
    carries the text. ``None`` for every other failure, UTF-32 with no mark included:
    ``wide_bom_reason`` names only a marked one.
    """
    if isinstance(error, UnicodeDecodeError):
        return wide_bom_reason(error.object)
    if isinstance(error, json.JSONDecodeError):
        return wide_bom_reason(error.doc.encode("utf-8"))
    return None


def _is_list_key(key: str) -> bool:
    """True when *key* is declared ``array`` in the registry.

    The declaration is the authority (a wildcard path such as
    ``telegram.accounts.*.allowed_user_ids`` matches segment by segment). A key the
    registry does not know returns False: the base write path refuses an unknown
    key outright before this is consulted, so there is no reachable undeclared key
    for the loader-reset harm to apply to.
    """
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    parts = key.split(".")
    for entry in SCHEMA_REGISTRY:
        e_parts = entry.path.split(".")
        if len(e_parts) == len(parts) and all(
            e == "*" or e == p for e, p in zip(e_parts, parts, strict=True)
        ):
            return entry.type == "array"
    return False


def _parse_list_value(key: str, raw: str) -> list:
    """Parse *raw* as the value of the list-typed *key*, or raise ``ValueError``.

    Only a JSON array is accepted. The case that matters is the array whose quotes
    a shell removed (Windows PowerShell 5.1 delivers ``'["a","b"]'`` as ``[a,b]``):
    it is not JSON, so the scalar parser stored it as a string and the loader then
    dropped the whole field back to its default, un-trusting whatever the list
    held. No other spelling is guessed at: a list field's item type (``list[int]``
    for a Telegram user id, ``list[str]`` for a Slack one) is not known here, and a
    wrongly typed list is dropped the same way.

    An array with a control character in an item is refused too. Shells pass the
    backslashes of a typed Windows path through unchanged, and JSON reads the ``\\t``
    and ``\\b`` of ``["C:\\tools\\bin"]`` as a tab and a backspace, so the stored path
    is not the one typed. Most list settings hold paths, ids, names and hosts, where a
    control character is a typed escape; a value that needs one, such as a newline in
    a ``taskrunner.test_command`` script, is written with ``config edit`` or ``--file``.
    """
    text = raw.strip()
    try:
        loaded = json.loads(text)
    except ValueError:
        backslash = _doubled_backslashes_mend(raw)
        # repr doubles each backslash, which beside the advice to double them reads as
        # done, so that value is shown as typed, with only an unprintable character escaped.
        shown = (
            "'" + "".join(c if c.isprintable() else repr(c)[1:-1] for c in raw) + "'"
            if backslash
            else repr(raw)
        )
        hint = _list_hint(key, backslash=backslash)
        raise ValueError(f"expected a JSON array, got {shown}\n" + hint) from None
    if isinstance(loaded, list):
        for number, item in enumerate(loaded, start=1):
            if _holds_control_character(item):
                raise ValueError(
                    f"item {number} holds a control character (a JSON escape such as \\t)\n"
                    + _list_hint(key, backslash=True)
                    + _CONTROL_CHARACTER_EDIT_LINE
                )
        return loaded
    raise ValueError(
        f"expected a JSON array, got a JSON {type(loaded).__name__}\n" + _list_hint(key)
    )


_CONTROL_CHARACTER_EDIT_LINE = (
    "\n   A value that needs a tab or a newline is saved in config.json with kirocrew config edit."
)


def _escaped_control_error(key: str, raw: str, parsed: object) -> str | None:
    """The refusal of *raw* for *key*, not list-typed, when JSON put a control character in it.

    JSON refuses a raw control character inside a string, so one in a value read as
    JSON came from an escape: the ``\\t`` and ``\\n`` of a typed ``C:\\temp\\new.pem``,
    which a shell passes through unchanged (the list rule of ``_parse_list_value``).
    Text the parser kept as typed (*parsed* equals *raw*) is never refused: None.
    The retry example is an object for an object value, a JSON string otherwise.
    """
    if parsed == raw or not _holds_control_character(parsed):
        return None
    example = '{"NAME": "C:\\\\tools"}' if isinstance(parsed, dict) else '"C:\\\\tools"'
    return (
        "the value holds a control character (a JSON escape such as \\t)\n"
        + _list_hint(key, backslash=True, example=example)
        + _CONTROL_CHARACTER_EDIT_LINE
    )


def _holds_control_character(value: object) -> bool:
    """Whether a decoded JSON *value* has a character below U+0020 in any of its strings."""
    pending: list[object] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if any(ord(char) < 0x20 for char in item):
                return True
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def _doubled_backslashes_mend(raw: str) -> bool:
    """Whether *raw* is an accepted list value once each of its backslashes is doubled."""
    if "\\" not in raw:
        return False
    try:
        loaded = json.loads(raw.strip().replace("\\", "\\\\"))
    except ValueError:
        return False
    return isinstance(loaded, list) and not _holds_control_character(loaded)


def _list_hint(key: str, *, backslash: bool = False, example: str | None = None) -> str:
    """The retry lines for a refused list value: the forms that survive PowerShell.

    Both the example items (``["a","b"]``) and the key are rendered so that nothing
    the caller typed can break out of the retry line: the hint is printed for a
    human or an agent to paste into a shell, so a shell metacharacter in either
    would let the pasted command run something else. The items are a STATIC
    example; the key is shown verbatim only when it is a plain config dot-path
    (the only shape a real key has) and is replaced by a ``<key>`` placeholder
    otherwise, so a wildcard segment carrying ``;`` or a quote never reaches the
    shell. The task is to demonstrate the quoting that survives each shell, which
    a safe key and fixed items do.

    *backslash* asks for the backslash lines: in JSON a single backslash starts an
    escape, so their static example is ``["C:\\\\tools"]``, a path with each
    backslash doubled, and ``--value-base64`` is named as the other way to pass
    it. ``_parse_list_value`` asks for them for an item with a control character,
    which only an escape puts in a parsed string, and for a value that doubling
    each backslash makes an accepted list. Every other refusal gets the quote
    lines, the stripped-quote array of a doubled path (``[C:\\\\tools]``) included.
    *example* replaces the static array with another static JSON text, for
    ``_escaped_control_error``'s value that is not a list.
    """
    as_json = example or ('["C:\\\\tools"]' if backslash else '["a","b"]')
    escaped = as_json.replace('"', '\\"')
    safe_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.*-")
    safe_key = key if key and set(key) <= safe_chars else "<key>"
    prefix = f"kirocrew config set {safe_key}"
    retry = [
        f"     PowerShell 7.3+, sh:    {prefix} '{as_json}'",
        f"     Windows PowerShell 5.1: {prefix} '{escaped}'",
    ]
    if backslash:
        return "\n".join(
            [
                "   Nothing was written. In JSON a backslash starts an escape (\\t is a tab), so",
                "   write each backslash in a path twice. Retry with:",
                *retry,
                "   or give that JSON as Base64 in one attached argument: --value-base64=<token>",
            ]
        )
    return "\n".join(
        [
            "   Nothing was written. A shell may have stripped the quotes of a JSON array",
            "   (Windows PowerShell 5.1 does), leaving [a,b], which is not JSON. Retry with:",
            *retry,
        ]
    )


def _parse_value(raw: str) -> object:
    """Parse a CLI value string into the appropriate Python type."""
    if raw.lower() == "true":
        return True
    if raw.lower() == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        return json.loads(raw)
    except ValueError:
        pass
    return raw
