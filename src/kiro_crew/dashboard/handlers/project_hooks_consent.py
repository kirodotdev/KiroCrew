"""Dashboard handler for the owner's per-folder project-hooks choice.

``PUT /api/project-hooks/consent`` ``{"folder": str, "enabled": bool, "tier"?: str,
"backend"?: str, "prints"?: dict, "fingerprint"?: str, "chat"?: str}`` records, for the
card's own tier, whether a KAS session in *folder* runs a folder agent's own ``hooks``
(``kas``), a Claude session loads the folder's own ``.claude`` settings files
(``claude``), or an opencode / MiMo session loads its project config (``harness``)
(``kiro_crew.project_hooks_consent``). An absent tier records ``kas`` only; only
``kirocrew project-settings allow`` records the Claude tier only; ``hold`` turns every tier off.
A KAS Turn on that sends the row's ``fingerprint`` saves nothing when the folder's hooks
changed after the row was drawn; a Claude Turn on sends ``prints``, the settings digests
its row showed, and is refused (409) once the files differ; a harness Turn on sends its
``{backend: digest}`` the same way. ``GET /api/project-hooks/consent?folder=`` (with
``tier``, ``backend`` or ``files``) reads one folder's current state back, read-only. Both are OWNER-gated, the same gate the other consent records use: a
Slack-allow-listed non-owner authenticates with ``app == ""`` too, and the owner
predicate refuses them. Every change is SEL-audited, and so is a refused read.

Known limit, as for the other owner switches: the owner gate is an identity check,
not proof that a human clicked.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import TypeGuard

from aiohttp import web

from kiro_crew import project_hooks_consent
from kiro_crew.dashboard.handlers._shared import _owner_denial_response
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

logger = logging.getLogger(__name__)

_CODE_OWNER_REQUIRED = "dashboard_owner_required"
_CODE_INVALID_JSON = "invalid_json"
_CODE_INVALID_BODY = "project_hooks_consent_invalid_body"
_CODE_WRITE_FAILED = "project_hooks_consent_write_failed"
_CODE_STORE_FULL = "project_hooks_consent_store_full"
_CODE_RECORD_UNREADABLE = "project_hooks_consent_record_unreadable"
_CODE_HOOKS_CHANGED = "project_hooks_consent_changed"
_CODE_CONFIG_CHANGED = "project_hooks_config_changed"
_CODE_CONFIG_BLOCKED = "project_hooks_config_blocked"
_CODE_STALE = "project_hooks_consent_stale"

#: The longest folder path accepted, so a request cannot grow the record unbounded.
_MAX_FOLDER_CHARS = 4096

#: The tiers this gateway's cards write. On the HTTP PUT an ABSENT tier means KAS only
#: (only an old dashboard tab sends none); a PRESENT value outside this set is refused
#: (400). The ``set_choice`` writer's own ``tier=None`` covers all tiers; only an off
#: (``kirocrew project-settings hold``) and in-process callers use it.
_KNOWN_TIERS = frozenset({"kas", "claude", "harness"})


def _audit(*, caller: str, outcome: str, detail: str = "") -> None:
    """Record a change or a refusal in the SEL. Never raises."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=f"project_hooks_consent.{outcome}",
            outcome=outcome,
            source="project-hooks-consent",
            resources=detail[:200],
        )
    except Exception:  # noqa: BLE001 - an audit failure must not break the request
        logger.debug("could not write the project-hooks consent audit event", exc_info=True)


def _folder_param_ok(folder: object) -> TypeGuard[str]:
    """The PUT's own folder check: a non-empty absolute path within the length bound."""
    return (
        isinstance(folder, str)
        and bool(folder)
        and len(folder) <= _MAX_FOLDER_CHARS
        and os.path.isabs(folder)
    )


def _prints_ok(prints: object) -> TypeGuard[dict[str, str]]:
    """A Claude ``prints`` body field: ``{settings file name: digest}``, as the row's meta
    has it."""
    return (
        isinstance(prints, dict)
        and len(prints) <= len(project_hooks_consent.CLAUDE_SETTINGS_FILES)
        and all(
            k in project_hooks_consent.CLAUDE_SETTINGS_FILES and isinstance(v, str) and len(v) <= 64
            for k, v in prints.items()
        )
    )


def _claude_settings_load(folder: str, files: frozenset[str] | None = None) -> bool:
    """Whether *folder*'s Claude settings files load: none of its own is held.

    *files* are the names the card's row listed; only those count then, so a
    repository root's row drawn for a sub-folder session (its ``settings.local.json``
    alone) is not turned off by the root's own ``settings.json``, and a file held
    since the yes still reads as off.
    """
    from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold

    key = project_hooks_consent.folder_key(folder)
    return not any(
        project_hooks_consent.folder_key(f.folder) == key
        and (files is None or Path(f.path).name in files)
        for f in folder_hold(folder).files
    )


def _files_param(raw: str | None) -> frozenset[str] | None:
    """``?files=`` as a set of settings file names; ``None`` when absent. Raises
    ``ValueError`` for a name that is not a Claude settings file."""
    if raw is None:
        return None
    names = frozenset(n for n in raw.split(",") if n)
    if not names or not names <= frozenset(project_hooks_consent.CLAUDE_SETTINGS_FILES):
        raise ValueError("files must name Claude settings files")
    return names


def _folder_state(
    folder: str,
    tier: str = "kas",
    backend: str | None = None,
    files: frozenset[str] | None = None,
) -> dict | None:
    """``{"state", "enabled", "blocked", "record_blocked"}`` for one folder, or ``None``
    when it is not a directory.

    ``state`` is the owner's Crew choice (``on``, ``off``, or ``unset``; a record
    that cannot be read is ``off``), ``enabled`` whether the hooks run now
    (kiro-cli's trust included), and ``blocked`` whether the folder is turned on but
    a hook file could not be read, so its tool calls are refused
    (``project_hooks_consent.folder_gate_state``, the one read the notice row and
    the gate's decision share). Only these three values: no other folder, path or
    record content. ``record_blocked``: the block is Crew's own record of choices,
    which no click can save past, so the card offers none. Read-only, and any
    failure reads as off.
    """
    if project_hooks_consent.folder_key(folder) is None:
        return None
    try:
        if tier == "harness":
            # The opencode / MiMo project-config card reads its OWN tier, not a KAS
            # agent's hooks: ``enabled`` is whether the folder's harness config now
            # loads, so the card shows the real state after a reload or a Turn on, and a
            # changed or un-vouchable config reads back as off rather than borrowing the
            # KAS hook fingerprint's answer. ``backend`` names the ONE backend the card
            # speaks for, so a folder that holds both opencode and MiMo reports each
            # card's own state; only an old row that carried no backend falls back to the
            # whole tier (held if ANY gated backend is held). The KAS gate's
            # ``blocked`` / ``record_blocked`` are hook-file state and do not apply to the
            # harness tier (its blocked config surfaces as the 409 on Turn on), so both
            # read False here.
            from kiro_crew.agent_sdk.project_config_gate import (
                DISABLE_ENV_VAR,
                is_gated_backend,
                project_config_held,
            )

            choice = project_hooks_consent.crew_choice(folder)
            if backend is not None and is_gated_backend(backend):
                enabled = not project_config_held(folder, backend)
            else:
                enabled = not any(project_config_held(folder, b) for b in DISABLE_ENV_VAR)
            blocked = False
            record_blocked = False
        else:
            # KAS tier: the one gate read the notice row and the tool gate share, which
            # carries the turned-on-but-hook-unreadable (blocked) and record-unreadable
            # states.
            gate = project_hooks_consent.folder_gate_state(folder)
            if gate is None:
                return None
            choice, enabled = gate.choice, gate.enabled
            blocked = gate.blocked_path is not None
            record_blocked = gate.blocked_path == project_hooks_consent.CONSENT_RECORD
            if tier == "claude":
                # The Claude card reads its own files: on while none it listed is held.
                # The KAS ``blocked`` names KAS hook files, so it does not apply here.
                enabled, blocked = _claude_settings_load(folder, files), False
    except Exception:  # noqa: BLE001 - fail closed: an unread state is off
        logger.debug("could not read the project-hooks choice", exc_info=True)
        return {"state": "off", "enabled": False, "blocked": False, "record_blocked": False}
    if choice is None:
        state = "unset"
    elif choice == project_hooks_consent.ON:
        state = "on"
    else:  # OFF, or UNREADABLE
        state = "off"
    return {
        "state": state,
        "enabled": bool(enabled),
        "blocked": blocked,
        "record_blocked": record_blocked,
    }


async def api_project_hooks_consent_get(request: web.Request) -> web.Response:
    """GET /api/project-hooks/consent?folder= -- one folder's current choice, read-only.

    Same owner gate and folder check as the PUT, so the notice card can show the
    real state after a reload instead of the state its old transcript row recorded.
    """
    if not is_owner_dashboard_request(request):
        caller = str(request.get("user") or "anonymous")
        await asyncio.to_thread(_audit, caller=caller, outcome="denied", detail="non-owner read")
        return _owner_denial_response(request, "dashboard owner required", _CODE_OWNER_REQUIRED)
    folder = request.query.get("folder")
    # ``tier`` selects which part of the folder's one choice the card reads back:
    # ``kas`` (default) a folder agent's own hooks, ``harness`` the folder's opencode /
    # MiMo project config. An unknown tier reads as the KAS default.
    raw_tier = request.query.get("tier")
    tier = raw_tier if raw_tier in ("harness", "claude") else "kas"
    # ``files`` (Claude tier): the settings file names the card's row listed.
    try:
        files = _files_param(request.query.get("files"))
    except ValueError:
        return web.json_response(
            {"error": "files must name Claude settings files", "code": _CODE_INVALID_BODY},
            status=400,
        )
    # ``backend`` names which gated harness the harness-tier card speaks for; an unknown
    # or absent value leaves ``_folder_state`` to read the whole tier (old rows).
    backend = request.query.get("backend")
    if not _folder_param_ok(folder):
        return web.json_response(
            {"error": "folder must be an absolute path", "code": _CODE_INVALID_BODY}, status=400
        )
    found = await asyncio.to_thread(_folder_state, folder, tier, backend, files)
    if found is None:
        return web.json_response(
            {"error": "folder is not an existing directory", "code": _CODE_INVALID_BODY}, status=400
        )
    # Per-folder and owner-only: never stored by a cache another viewer could read.
    return web.json_response(found, headers={"Cache-Control": "no-store"})


async def api_project_hooks_consent_put(request: web.Request) -> web.Response:
    """PUT /api/project-hooks/consent -- record ``on`` or ``off`` for one folder."""
    caller = str(request.get("user") or "anonymous")
    if not is_owner_dashboard_request(request):
        await asyncio.to_thread(_audit, caller=caller, outcome="denied", detail="non-owner caller")
        return _owner_denial_response(request, "dashboard owner required", _CODE_OWNER_REQUIRED)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": _CODE_INVALID_JSON}, status=400)
    folder = body.get("folder") if isinstance(body, dict) else None
    enabled = body.get("enabled") if isinstance(body, dict) else None
    # The KAS hooks fingerprint the card's row showed, so a KAS Turn on whose hooks
    # changed since is refused (409); the harness tier carries its digest in ``prints``
    # below instead.
    shown = body.get("fingerprint") if isinstance(body, dict) else None
    # ``tier`` scopes the choice to the card the owner clicked: ``kas`` the folder's own
    # agent hooks, ``harness`` its opencode / MiMo project config. Every dashboard card
    # (the KAS card included) sends its own tier. ABSENT defaults to ``kas`` -- exactly
    # what an absent tier meant before the harness tier existed -- so a legacy or
    # stale-tab client that sends no tier approves ONLY the folder's KAS hooks, never its
    # opencode / MiMo project config (which it was never shown). A tier that is PRESENT
    # but not one this gateway knows is a client/gateway mismatch -- refuse it with a 400.
    tier_raw = body.get("tier") if isinstance(body, dict) else None
    # A non-string tier (``[]``, a number) is as malformed as an unknown string -- 400,
    # never a 500 from a membership test on an unhashable value.
    if tier_raw is not None and (not isinstance(tier_raw, str) or tier_raw not in _KNOWN_TIERS):
        return web.json_response(
            {"error": f"tier must be one of {sorted(_KNOWN_TIERS)}", "code": _CODE_INVALID_BODY},
            status=400,
        )
    tier = (
        tier_raw if tier_raw is not None else "kas"
    )  # absent = KAS only, as before the harness tier
    # ``backend`` scopes a harness-tier choice to the one backend the card showed, so its
    # Turn on does not approve a sibling backend's unseen config; validated against the
    # gated set, and ignored unless the tier is ``harness``. The ``isinstance`` guard keeps
    # a non-string backend (``{}``) out of the dict-membership test, so it is ignored, not
    # a 500.
    from kiro_crew.agent_sdk.project_config_gate import is_gated_backend

    backend_raw = body.get("backend") if isinstance(body, dict) else None
    backend = (
        backend_raw
        if (tier == "harness" and isinstance(backend_raw, str) and is_gated_backend(backend_raw))
        else None
    )
    # A harness-tier write speaks for exactly ONE gated backend and records only that
    # backend's digest. Refuse a harness write that names no valid backend (400) rather
    # than letting it fall through to a write that would approve every gated backend's
    # config at once -- a card only ever showed one backend's files.
    if tier == "harness" and backend is None:
        return web.json_response(
            {
                "error": "a harness-tier choice must name a gated backend",
                "code": _CODE_INVALID_BODY,
            },
            status=400,
        )
    # The digest the card showed rides in ``prints`` -- the shared "digests its row
    # showed" field (a Claude turn-on names its settings-file digests the same way). For
    # the harness tier it is a single ``{backend: digest}`` entry, mirroring the stored
    # shape; the write refuses (409) if the config digests differently now. 64-char hex,
    # else ignored.
    prints = body.get("prints") if isinstance(body, dict) else None
    expect_digest = None
    if backend is not None and isinstance(prints, dict):
        shown_digest = prints.get(backend)
        if isinstance(shown_digest, str) and len(shown_digest) == 64:
            expect_digest = shown_digest
    # A Claude Turn on names the settings digests its row showed; it covers only those.
    needs_prints = tier == "claude" and enabled is True
    if (
        not isinstance(enabled, bool)
        or not _folder_param_ok(folder)
        or not (shown is None or isinstance(shown, str))
        or (needs_prints and not _prints_ok(prints))
    ):
        return web.json_response(
            {
                "error": "folder must be an absolute path, enabled a boolean, and a Claude "
                "turn-on must name the prints its row showed",
                "code": _CODE_INVALID_BODY,
            },
            status=400,
        )
    try:
        key = await asyncio.to_thread(
            project_hooks_consent.set_choice,
            folder,
            enabled,
            shown,
            tier=tier,
            backend=backend,
            expect_digest=expect_digest,
            # Only a Claude Turn on names its settings digests; every other call keeps
            # the writer's call as it was.
            **({"shown_claude_prints": prints} if needs_prints else {}),
        )
    except project_hooks_consent.ChoiceStale as exc:
        return web.json_response({"error": str(exc), "code": _CODE_STALE}, status=409)
    except ValueError:
        return web.json_response(
            {"error": "folder is not an existing directory", "code": _CODE_INVALID_BODY}, status=400
        )
    except project_hooks_consent.HarnessConfigChanged as exc:
        await asyncio.to_thread(_audit, caller=caller, outcome="denied", detail="config changed")
        return web.json_response({"error": str(exc), "code": _CODE_CONFIG_CHANGED}, status=409)
    except project_hooks_consent.HarnessConfigBlocked as exc:
        await asyncio.to_thread(_audit, caller=caller, outcome="denied", detail="config blocked")
        return web.json_response({"error": str(exc), "code": _CODE_CONFIG_BLOCKED}, status=409)
    except project_hooks_consent.StoreFull as exc:
        return web.json_response({"error": str(exc), "code": _CODE_STORE_FULL}, status=409)
    except project_hooks_consent.HooksChanged as exc:
        # The folder's hooks changed after the row was drawn: nothing was saved,
        # and the chat's next turn lists the hooks again.
        _note_click(request, body.get("chat"), folder, enabled, refused=True)
        return web.json_response({"error": str(exc), "code": _CODE_HOOKS_CHANGED}, status=409)
    except project_hooks_consent.StoreUnreadable:
        # The record of choices does not read, so nothing can be saved into it
        # until it is deleted; the row says so and offers no click.
        return web.json_response(
            {
                "error": "the record of project-hook choices cannot be read; delete it to start over",
                "code": _CODE_RECORD_UNREADABLE,
            },
            status=409,
        )
    except OSError as exc:
        logger.error("could not record the project-hooks choice: %s", type(exc).__name__)
        return web.json_response(
            {"error": "could not record the choice", "code": _CODE_WRITE_FAILED}, status=500
        )
    await asyncio.to_thread(
        _audit, caller=caller, outcome="enabled" if enabled else "disabled", detail=key
    )
    _note_click(request, body.get("chat"), folder, enabled)
    return web.json_response({"ok": True, "enabled": enabled})


def _note_click(
    request: web.Request, chat: object, folder: str, enabled: bool, *, refused: bool = False
) -> None:
    """Tell the chat whose card was clicked that its card shows the result, or, for
    a refused Turn on (*refused*), that its next turn draws the row again.

    *chat* is the row's own ``project_hooks_chat``. It selects whose "last shown"
    value is set and nothing else: the choice was already recorded above for the
    owner, and this decides no hook. It takes only the owner's own dashboard chat
    (no creator recorded, as a cron, a session tool or a person's shared chat has)
    that already showed this folder's row; anything else is ignored, and that chat's
    next turn shows the new state as a row, which is the fallback.
    """
    if not isinstance(chat, str) or not chat or len(chat) > _MAX_FOLDER_CHARS:
        return
    try:
        from kiro_crew.dashboard.project_hooks_last_shown import note_project_hooks_click

        slot = request.app["state"]._slots.get(chat)
        if slot is None:
            return
        if getattr(slot, "_created_by", "") or getattr(slot, "_saved_created_by", ""):
            return
        note_project_hooks_click(slot, folder, enabled, refused=refused)
    except Exception:  # noqa: BLE001 - a missed note costs one repeated row, never the save
        logger.debug("could not note the project-hooks click on its chat", exc_info=True)
