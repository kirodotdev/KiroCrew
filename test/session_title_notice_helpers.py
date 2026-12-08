"""The installed app, the noted slot and the title stand-ins the title notice tests share.

Nothing here is a fixture. ``install_row_app`` writes a real installed app (its
``app.json``, its record and its approved grant set) into the isolated test home, so
the create's plausibility check and the send's grant read run against what an
install stores.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

from kiro_crew.apps import hooks_integration
from kiro_crew.apps import manager as apps_manager
from kiro_crew.apps import manager_records
from kiro_crew.dashboard import chat_title
from kiro_crew.dashboard.chat_utils import slot_history_key

#: The metadata-line key the record is saved under, spelled here and not imported, so a
#: tree without the feature still collects these tests and fails them where they assert.
META_KEY = "session_title_notice"
APP = "ws-app"
ROW = "new-workspace"
EVENT = "session_title_ready"
HOOK = "on_session_title_ready"


def row_manifest(
    *, hook: bool = True, rows: tuple[str, ...] = (ROW,), events: tuple[str, ...] = (EVENT,)
) -> dict[str, Any]:
    """An app with a Sessions New row per id in *rows*, the hook and *events* declared."""
    backend: dict[str, Any] = {"entryPoint": "server.py", "port": "auto"}
    if hook:
        backend["hooks"] = {HOOK: "backend.title:on_title_ready"}
    return {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Workspace",
        "description": "synthetic",
        "backend": backend,
        "contributes": {
            "sessionCreateItems": [
                {
                    "id": row,
                    "label": "New workspace session",
                    "icon": "Package",
                    "endpoint": f"/api/apps/{APP}/create",
                }
                for row in rows
            ]
        },
        "permissions": {"events": list(events)},
    }


def install_row_app(
    manifest: dict[str, Any] | None = None,
    *,
    enabled: bool = True,
    approved_events: tuple[str, ...] | None = None,
) -> None:
    """Install *manifest* (``row_manifest()`` by default) with its approved set stored.

    *approved_events* is the approved ``permissions.events`` list; ``None`` approves
    every declared entry, as an install whose card listed them all stores.
    """
    manifest = row_manifest() if manifest is None else manifest
    root = apps_manager.app_dir(APP)
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / apps_manager.INSTALLED_META_FILENAME).write_text(
        json.dumps({"name": APP, "enabled": enabled, "approvedGrantsStored": True}),
        encoding="utf-8",
    )
    events = manifest["permissions"]["events"] if approved_events is None else approved_events
    manager_records._write_approved_grants(APP, {"api": [], "events": list(events)})


def record_for(project: str) -> dict[str, str]:
    return {"app": APP, "item_id": ROW, "project_dir": project}


async def line_of(state, slot) -> dict[str, Any]:
    """*slot*'s metadata line as it is on disk now."""
    return await asyncio.to_thread(state.conversation_log.get_metadata, slot_history_key(slot))


async def noted_slot(state, project: str, *, key: str = "ws-chat"):
    """A person's slot on *project* holding the record, answered once and fully saved."""
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    slot = state.get_or_create_slot(key)
    slot.project = project
    slot.session_title_notice = record_for(project)
    slot.append("user", "set up the workspace migration plan", "msg msg-u")
    slot.append("assistant", "Here is a plan.", "msg msg-a")
    slot.drain()
    assert await save_slot_off_loop(state, slot, force=True, best_effort=False)
    assert (await line_of(state, slot))[META_KEY] == record_for(project)
    return slot


def stand_in_titling(monkeypatch, *, title: str = "Workspace migration plan") -> SimpleNamespace:
    """Answer the title and refresh calls from *t* and record every app event sent.

    ``t.title`` is the first title the model gives, ``t.refreshed`` its refresh
    reply ("" keeps the title), ``t.sent`` every ``(app, hook, event)`` dispatched.
    """
    t = SimpleNamespace(title=title, refreshed="", sent=[], dispatch=None)

    async def generate(_state, _messages, *, session_key: str = "") -> str:
        return t.title

    async def refresh(_state, _messages, _current, *, session_key: str = "") -> str:
        return t.refreshed

    async def quiet(*_a: Any, **_kw: Any) -> None:
        return None

    async def dispatch(app: str, hook: str, event: dict[str, Any]) -> bool:
        t.sent.append((app, hook, event))
        if t.dispatch is not None:
            await t.dispatch()
        return True

    monkeypatch.setattr(chat_title, "_generate_title_via_kiro", generate)
    monkeypatch.setattr(chat_title, "_generate_refreshed_title", refresh)
    monkeypatch.setattr(chat_title, "_reveal_title", quiet)
    monkeypatch.setattr(chat_title, "maybe_suggest_folder", quiet)
    monkeypatch.setattr(hooks_integration, "dispatch_app_event", dispatch)
    return t


def sent_event(project: str, title: str) -> tuple[str, str, dict[str, str]]:
    return (
        APP,
        HOOK,
        {"event": EVENT, "item_id": ROW, "project_dir": project, "title": title},
    )
