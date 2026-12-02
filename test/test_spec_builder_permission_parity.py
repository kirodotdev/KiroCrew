"""Spec Builder's wheel copy declares the two host lists the built-in reads.

The built-in reads the model list (``GET /api/models``, through the dashboard's shared
``useAvailableModels()``) and the dashboard's recent project folders (its backend reads
``recent_projects.json``) as dashboard code. The adopted app reads both through its
page's scoped client, which refuses an undeclared path, so its repository declares
``=/api/models`` and ``=/api/recent-projects``, each one path exactly. E9 holds an
adopted manifest to what the wheel copy declared, and once the copy is deleted to the
copy its pin row froze, so the copy declares the same two entries first.

The wheel ships no copy of the app, so its pin row's ``deletedCopy`` is what E9
compares the repository's list with (``no_copy_baseline``). These checks read that
frozen copy from the shipped pin table: the list adopts with no widening, one host
path more is a widening, and the two entries reach their own path and nothing beside
it.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Permission parity of
the wheel copies" and section 41, "The built-in".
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

NAME = "spec-builder"
#: The shipped pin table, read from the file so no cached or harness table stands in.
PINS = Path(kiro_crew.__file__).resolve().parent / "apps" / "adoption-pins.json"
OWN = ["/api/apps/spec-builder", "/api/apps/spec-builder/*"]
CHAT = ["/api/chat", "/api/chat/*"]
HOST = ["=/api/models", "=/api/recent-projects"]
#: The two host lists the adopted page reads.
PAGE_READS = ["/api/models", "/api/recent-projects"]
#: Host paths beside them that the two exact entries must not reach.
UNDECLARED = [
    "/api/models/kas-bundle",
    "/api/modelsx",
    "/api/recent-projectsx",
    "/api/recent-projects/x",
    "/api/favorite-projects",
    "/api/browse-dirs",
    "/api/project-scaffold",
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
            "version": "0.1.3",
            "displayName": "Spec Builder",
            "description": "Spec-driven development inside Kiro Crew.",
            "permissions": {"api": api, "storage": True, "chatSlots": True},
            "agentReadOnlyDirs": ["trust"],
            "ui": {
                "entry": "dist/index.mjs",
                "pages": [{"route": "/apps/spec-builder", "label": "Spec Builder"}],
            },
        }
    )


def _refusal(api: list[str]) -> str | None:
    return widening_refusal(_repository_manifest(api), deleted_copy_baseline(_frozen()))


def test_the_frozen_copy_declares_its_own_paths_the_chat_paths_and_the_two_host_reads():
    frozen = _frozen()
    assert frozen["permissions"] == {
        "api": OWN + CHAT + HOST,
        "storage": True,
        "chatSlots": True,
    }
    assert frozen["grants"] == {"api": OWN + CHAT + HOST}


def test_the_repository_list_adopts_without_widening():
    assert _refusal(OWN + CHAT + HOST) is None


def test_the_list_without_the_two_host_reads_adopts_too():
    """The release pinned before the switch declares neither, which is no widening."""
    assert _refusal(OWN + CHAT) is None


def test_one_more_host_path_is_a_widening():
    assert _refusal(OWN + CHAT + HOST + ["=/api/favorite-projects"]) == "permission_widening"


def test_a_bare_models_entry_is_a_widening():
    assert _refusal(OWN + CHAT + ["/api/models", HOST[1]]) == "permission_widening"


def test_the_two_entries_reach_the_page_reads_and_nothing_undeclared():
    for path in PAGE_READS:
        assert any(scope._api_pattern_matches(entry, path) for entry in HOST), path
    for path in UNDECLARED:
        assert not any(scope._api_pattern_matches(entry, path) for entry in HOST), path
