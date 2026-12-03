"""Agent Worlds' pin row freezes the host paths its page calls.

The page lists the live sessions, reads a session's recent messages, replies to
or steers it, decides its pending tool approval, starts a new session, and polls
the cron and subagent lists: ``POST /api/chat``, ``GET /api/chat/slots/{key}``,
``POST /api/chat/slots``, ``POST /api/chat/slots/{key}/approve``,
``POST /api/approvals/{id}/{action}``, ``GET /api/crons``, ``GET /api/spawn``,
``GET /api/config/default-agent`` (the label of an agent-less session) and
``GET /api/dashboard/config`` (the memory mode a new session starts with). The
installed bundle reaches them through the SDK's ``useHostSessions`` and the
scoped client, which refuse an undeclared path, so the app declares them in the
narrowest entries the matcher allows: the slot and approval families bare, since
their key is a path segment, and every other path exactly.

The wheel ships no copy of the app, so its pin row's ``deletedCopy`` is what E9
compares the repository's list with (``no_copy_baseline``). These checks read
that frozen copy from the shipped pin table: the repository's list adopts with no
widening, one path more or a bare ``/api/chat`` is a widening, and the frozen
entries reach the page's paths and nothing undeclared.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Permission parity of
the wheel copies" and section 18j.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import kiro_crew
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "agent-worlds"
#: The shipped pin table, read from the file so no cached or harness table stands in.
PINS = Path(kiro_crew.__file__).resolve().parent / "apps" / "adoption-pins.json"
HOST = [
    "=/api/chat",
    "/api/chat/slots",
    "/api/approvals",
    "=/api/crons",
    "=/api/spawn",
    "=/api/config/default-agent",
    "=/api/dashboard/config",
]
#: Every host path the page calls today.
PAGE_CALLS = [
    "/api/chat",
    "/api/chat/slots",
    "/api/chat/slots/chat-1-1787502679",
    "/api/chat/slots/chat-1-1787502679/approve",
    "/api/approvals/req-7/approve",
    "/api/approvals/req-7/reject",
    "/api/crons",
    "/api/spawn",
    "/api/config/default-agent",
    "/api/dashboard/config",
]
#: Host paths beside the page's that the frozen entries must not reach.
UNDECLARED = [
    "/api/chatx",
    "/api/chat/folders",
    "/api/chat/mode",
    "/api/chat/headroom",
    "/api/chat/slotsx",
    "/api/crons/job-1",
    "/api/crons/job-1/run",
    "/api/spawn/child-1",
    "/api/config/default-agentx",
    "/api/config",
    "/api/dashboard/config/x",
    "/api/sessions",
    "/api/apps",
]


def _frozen() -> dict[str, Any]:
    pin = parse_adoption_pins(json.loads(PINS.read_text(encoding="utf-8"))).get(NAME)
    assert pin is not None and pin.deleted_copy, f"{NAME} has no frozen copy in its pin row"
    return json.loads(pin.deleted_copy)


def _repository_manifest(api: list[str]) -> AppManifest:
    """The app repository's manifest, reduced to what E9 reads, with *api* as its grant."""
    return AppManifest.from_dict(
        {
            "name": NAME,
            "version": "1.0.2",
            "displayName": "Agent Worlds",
            "description": "Agents as characters in an animated scene.",
            "permissions": {"api": api},
            "ui": {"entry": "dist/index.mjs", "pages": [{"route": "/worlds", "label": "Worlds"}]},
        }
    )


def _refusal(api: list[str]) -> str | None:
    return widening_refusal(_repository_manifest(api), deleted_copy_baseline(_frozen()))


def test_the_frozen_copy_declares_the_host_paths_and_no_other_permission():
    frozen = _frozen()
    assert frozen["permissions"] == {"api": HOST}
    assert frozen["grants"] == {"api": HOST}


def test_the_repository_copy_adopts_without_widening():
    assert _refusal(HOST) is None


def test_one_more_host_path_is_still_a_widening():
    assert _refusal(HOST + ["/api/sessions"]) == "permission_widening"


def test_a_bare_chat_entry_is_still_a_widening():
    assert _refusal(["/api/chat"] + HOST[1:]) == "permission_widening"


def test_the_frozen_entries_reach_the_page_paths_and_nothing_undeclared():
    declared = _frozen()["permissions"]["api"]
    for path in PAGE_CALLS:
        assert any(scope._api_pattern_matches(entry, path) for entry in declared), path
    for path in UNDECLARED:
        assert not any(scope._api_pattern_matches(entry, path) for entry in declared), path
