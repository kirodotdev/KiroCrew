"""Design Tweak's pin row freezes the host chat path its page calls.

The page creates and binds its per-project chat slot, reads the slot back to
confirm a batch arrived, and sends the batch: ``POST /api/chat``,
``POST /api/chat/slots``, ``POST /api/chat/slots/{key}/project``,
``POST /api/chat/slots/{key}/resume`` and ``GET /api/chat/slots/{key}``. A bundle
reaches them through the scoped client, which refuses an undeclared path, so the
app declares ``=/api/chat`` (that one path, exactly) and ``/api/chat/slots``:
a bare entry covers every path below it, which the slot routes need because their
key is a path segment, and on those routes an app token reaches only its own slots
(``dashboard/slot_ownership.py``). The rest of ``/api/chat/*`` (folders, channel
targets, headroom) stays out of reach.

The wheel ships no copy of the app, so its pin row's ``deletedCopy`` is what E9
compares the repository's list with (``no_copy_baseline``). These checks read
that frozen copy from the shipped pin table: the repository's list adopts with no
widening, one path more or a bare ``/api/chat`` is a widening, and the frozen
entries reach the page's paths and nothing undeclared. Its frozen grants also carry
the ``agentTools`` entry of the one agent tool the copy declared, as
``point_grants.grant_source`` reads the frozen block.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Permission parity of
the wheel copies".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import kiro_crew
from kiro_crew.apps.agent_tool_grants import agent_tool_grant_entries
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "design-tweak"
#: The shipped pin table, read from the file so no cached or harness table stands in.
PINS = Path(kiro_crew.__file__).resolve().parent / "apps" / "adoption-pins.json"
OWN = ["/apps/design-tweak/api", "/apps/design-tweak/api/*"]
HOST = ["=/api/chat", "/api/chat/slots"]
#: Every host path the page calls today (``ui/src/api.ts`` in the app repository).
PAGE_CALLS = [
    "/api/chat",
    "/api/chat/slots",
    "/api/chat/slots/design-tweak-abc/project",
    "/api/chat/slots/design-tweak-abc/resume",
    "/api/chat/slots/design-tweak-abc",
]
#: Host paths beside the page's that the frozen entries must not reach.
UNDECLARED = [
    "/api/chatx",
    "/api/chat/folders",
    "/api/chat/folders/reorder",
    "/api/chat/channel-targets",
    "/api/chat/headroom",
    "/api/chat/mode",
    "/api/chat/slotsx",
    "/api/sessions",
    "/api/source/pull-request",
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
            "version": "0.10.1",
            "displayName": "Design Tweak",
            "description": "Select elements in a live app preview and send scoped edits.",
            "permissions": {"api": api, "storage": True},
            "ui": {
                "entry": "dist/index.mjs",
                "pages": [{"route": "/apps/design-tweak", "label": "Design Tweak"}],
            },
        }
    )


def _refusal(api: list[str]) -> str | None:
    return widening_refusal(_repository_manifest(api), deleted_copy_baseline(_frozen()))


def test_the_frozen_copy_declares_its_own_paths_and_the_host_paths():
    frozen = _frozen()
    assert frozen["permissions"] == {"api": OWN + HOST, "storage": True}
    tools = agent_tool_grant_entries(frozen)
    assert [entry.partition("@")[0] for entry in tools["agentTools"]] == [
        "design_tweak_update_thread"
    ]
    assert frozen["grants"] == {"api": OWN + HOST, **tools}


def test_the_repository_copy_adopts_without_widening():
    assert _refusal(OWN + HOST) is None


def test_one_more_host_path_is_still_a_widening():
    assert _refusal(OWN + HOST + ["/api/sessions"]) == "permission_widening"


def test_a_bare_chat_entry_is_still_a_widening():
    assert _refusal(OWN + ["/api/chat"] + HOST[1:]) == "permission_widening"


def test_the_frozen_entries_reach_the_page_paths_and_nothing_undeclared():
    declared = _frozen()["permissions"]["api"]
    for path in PAGE_CALLS:
        assert any(scope._api_pattern_matches(entry, path) for entry in declared), path
    for path in UNDECLARED:
        assert not any(scope._api_pattern_matches(entry, path) for entry in declared), path
