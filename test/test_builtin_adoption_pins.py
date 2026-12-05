"""The adoption pin table: validation (matrix row 21), the shipped file, no app names in core (row 20)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
import wheel_copy_limit_sources as limits
from builtin_adoption_helpers import NAME, REPOSITORY, install_pins, pin_row, requires_git

import kiro_crew
from kiro_crew.apps import builtin_adoption_pins as pins_mod
from kiro_crew.apps.builtin_adoption_pins import load_adoption_pins, parse_adoption_pins

_SRC = Path(kiro_crew.__file__).resolve().parent
COMMIT = "a" * 40
TREE = "b" * 64
ARCHIVE = "c" * 64


@pytest.fixture(autouse=True)
def _fresh_cache():
    load_adoption_pins.cache_clear()
    yield
    load_adoption_pins.cache_clear()


def _row(**overrides):
    return pin_row(COMMIT, TREE, ARCHIVE, **overrides)


def _parse(rows):
    return parse_adoption_pins({"schemaVersion": 1, "pins": rows})


def test_a_valid_row_loads_with_a_derived_archive_url():
    pins = _parse([_row()])
    pin = pins[NAME]
    assert pin.repository == REPOSITORY
    assert pin.archive_url == (
        f"https://codeload.github.com/FixtureOrg/kirocrew-app-fixture-former/tar.gz/{COMMIT}"
    )
    assert pin.archive_root == f"kirocrew-app-fixture-former-{COMMIT}"
    assert (pin.legacy_route, pin.legacy_icon) == (f"/{NAME}", "Box")


@pytest.mark.parametrize(
    "overrides",
    [
        {"repository": REPOSITORY + ".git"},
        {"repository": "https://user:pw@github.com/FixtureOrg/repo"},
        {"repository": "https://github.com/FixtureOrg/repo?x=1"},
        {"repository": "https://gitlab.com/FixtureOrg/repo"},
        {"commit": "A" * 40},
        {"commit": "a" * 39},
        {"treeSha256": "z" * 64},
        {"archiveSha256": "c" * 63},
        {"version": "1.0"},
        {"minAppSdkLevel": 0},
        {"minAppSdkLevel": True},
        {"name": "Not_Kebab"},
        {"name": "system"},
        {"legacyNav": {"route": "personal", "icon": "Box"}},
        {"legacyNav": {"route": "/x", "icon": "lowercase"}},
        {"legacyNav": {"route": "/x"}},
        {"archiveUrl": "https://evil.example/archive.tar.gz"},
        {"deletedCopy": {"permissions": {}}},
        {"deletedCopy": {"permissions": {}, "grants": {}, "version": "1.0.0"}},
        {"deletedCopy": {"permissions": [], "grants": {}}},
        {"deletedCopy": {"permissions": {}, "grants": {"api": "/api/x"}}},
        {"deletedCopy": {"permissions": {}, "grants": {"api": [""]}}},
        {"deletedCopy": {"permissions": {}, "grants": {"": ["/api/x"]}}},
        {"deletedCopy": None},
    ],
)
def test_a_malformed_row_is_dropped(overrides):
    assert _parse([_row(**overrides)]) == {}


def test_a_dropped_row_does_not_drop_its_neighbours():
    other = _row(name="other-app")
    assert set(_parse([_row(commit="bad"), other])) == {"other-app"}


def test_a_duplicated_name_drops_every_row_with_it():
    assert _parse([_row(), _row(commit="d" * 40), _row(name="other-app")]).keys() == {"other-app"}


def test_more_rows_than_the_cap_drop_the_whole_table():
    rows = [_row(name=f"app-{i}") for i in range(pins_mod.MAX_PINS + 1)]
    assert _parse(rows) == {}
    assert len(_parse(rows[:-1])) == pins_mod.MAX_PINS


@pytest.mark.parametrize("document", [[], {"schemaVersion": 2, "pins": []}, {"schemaVersion": 1}])
def test_an_unknown_document_shape_is_an_empty_table(document):
    assert parse_adoption_pins(document) == {}


def test_a_missing_or_unparseable_file_is_an_empty_table(tmp_path, monkeypatch):
    monkeypatch.setattr(pins_mod, "_PINS_PATH", tmp_path / "absent.json")
    assert load_adoption_pins() == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(pins_mod, "_PINS_PATH", bad)
    load_adoption_pins.cache_clear()
    assert load_adoption_pins() == {}


def test_the_table_is_read_once_per_process(tmp_path, monkeypatch):
    path = tmp_path / "pins.json"
    install_pins(monkeypatch, path, [_row()])
    assert pins_mod.adoption_pin_names() == {NAME}
    path.write_text(json.dumps({"schemaVersion": 1, "pins": []}), encoding="utf-8")
    assert pins_mod.adoption_pin(NAME) is not None
    load_adoption_pins.cache_clear()
    assert pins_mod.adoption_pin(NAME) is None


def test_the_harness_table_replaces_the_shipped_one(tmp_path, monkeypatch):
    table = tmp_path / "harness-pins.json"
    monkeypatch.setenv(pins_mod.HARNESS_PINS_ENV, str(table))
    assert load_adoption_pins() == {}, "an absent harness table is empty"
    table.write_text(json.dumps({"schemaVersion": 1, "pins": [_row()]}), encoding="utf-8")
    load_adoption_pins.cache_clear()
    assert set(load_adoption_pins()) == {NAME}
    assert load_adoption_pins()[NAME].harness_archive == ""


def test_a_deleted_copy_loads_as_immutable_canonical_text():
    frozen = {"grants": {"api": ["/api/x"]}, "permissions": {"api": ["/api/x"]}}
    pin = _parse([_row(deletedCopy=frozen)])[NAME]
    assert pin.deleted_copy == json.dumps(frozen, sort_keys=True)
    assert _parse([_row()])[NAME].deleted_copy == ""


def test_only_a_harness_table_row_may_name_a_local_archive(tmp_path, monkeypatch):
    archive = str(tmp_path / "fixture.tar.gz")
    assert _parse([_row(harnessArchive=archive)]) == {}
    harness = parse_adoption_pins(
        {"schemaVersion": 1, "pins": [_row(harnessArchive=archive)]}, harness=True
    )
    assert harness[NAME].harness_archive == archive
    relative = parse_adoption_pins(
        {"schemaVersion": 1, "pins": [_row(harnessArchive="fixture.tar.gz")]}, harness=True
    )
    assert relative == {}


# --------------------------------------------------------------------------- #
# The shipped file and the no-app-names rule (row 20)
# --------------------------------------------------------------------------- #


_SHIPPED_PINS = [
    {
        "name": "personal-shopper",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-personal-shopper",
        "commit": "2de66b467755be0104ec6b23884815c5213db409",
        "version": "0.1.2",
        "treeSha256": "b77353e2e427c43191de6d42f45308b6b88b0a97a877395deead6e2e1c38e63b",
        "archiveSha256": "aaa144450e1cf6b4b3f882717aabfb1b7de6ce717d9de9636f5bc57a62884498",
        "minAppSdkLevel": 1,
        "legacyNav": {"route": "/personal-shopper", "icon": "ShoppingBag"},
        # ``adoption_pin.py freeze personal-shopper``: the copy at the parent of
        # fb1031b31ff79067cf80c029d0500fcd3fc53597, the commit that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": ["/api/apps/personal-shopper", "/api/apps/personal-shopper/*"],
                "storage": True,
                "network": True,
            },
            "grants": {"api": ["/api/apps/personal-shopper", "/api/apps/personal-shopper/*"]},
        },
    },
    {
        "name": "papyrus",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-papyrus",
        "commit": "ffc0d1c247452018009353b796a78ae0d95b757a",
        "version": "0.2.3",
        "treeSha256": "d206cd24769a3a259b8ae45795df11eda9468dd4aacd69897f451a4135a4c8f2",
        "archiveSha256": "60764a84feec50d500a3365e53f9a05096a1a707ba1e5ffb971ab857e05ba7fd",
        "minAppSdkLevel": 21,
        "legacyNav": {"route": "/papyrus", "icon": "ScrollText"},
        # ``adoption_pin.py freeze papyrus``: the copy at the parent of the commit that
        # deleted it.
        "deletedCopy": {
            "permissions": {
                "api": ["/api/apps/papyrus", "/api/apps/papyrus/*"],
                "storage": True,
                "network": True,
                "cron": False,
            },
            "grants": {"api": ["/api/apps/papyrus", "/api/apps/papyrus/*"]},
        },
    },
    {
        "name": "file-explorer",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-file-explorer",
        "commit": "864051f69c16992562f30ebd087644672a9b29fd",
        "version": "1.0.3",
        "treeSha256": "977aa98acbbc5eeb6f9bcdb124432de34c402c690045179a13e9edb02b30a2d3",
        "archiveSha256": "5f15e57bf915cd3d0be73ef0e05468ae00894ce89329558ffa4b4e18380c21d6",
        "minAppSdkLevel": 46,
        "legacyNav": {"route": "/file-explorer", "icon": "FolderTree"},
        # ``adoption_pin.py freeze file-explorer``: the copy at the parent of the commit
        # that deleted it.
        "deletedCopy": {
            "permissions": {"api": ["/apps/file-explorer/api"]},
            "grants": {"api": ["/apps/file-explorer/api"]},
        },
    },
    {
        "name": "design-critique",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-design-critique",
        "commit": "0f54434d28a2fb8515d9b39878eef29bbd07646b",
        "version": "1.0.4",
        "treeSha256": "88196fcdb89c719ea9e33a018e8ef00b46cf6c1614f3f3785724cb5efdfee4cc",
        "archiveSha256": "6b9699f166e0ae1ab77859f902cb41afadeffed8911800594191a9fed4eaae75",
        "minAppSdkLevel": 18,
        "legacyNav": {"route": "/design-critique", "icon": "PencilRuler"},
        # ``adoption_pin.py freeze design-critique``: the copy at the parent of the
        # commit that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/chat",
                    "/api/chat/slots",
                    "/api/upload/file",
                    "/api/file-raw",
                    "/api/status",
                    "/api/apps/design-critique",
                    "/api/apps/design-critique/*",
                ],
                "events": ["chat_chunk", "chat_done", "chat_message", "chat_error", "slots"],
                "storage": False,
                "cron": False,
                "network": False,
            },
            "grants": {
                "api": [
                    "/api/chat",
                    "/api/chat/slots",
                    "/api/upload/file",
                    "/api/file-raw",
                    "/api/status",
                    "/api/apps/design-critique",
                    "/api/apps/design-critique/*",
                ],
                "events": ["chat_chunk", "chat_done", "chat_message", "chat_error", "slots"],
            },
            "workerSlotModes": ["design-critique"],
        },
    },
    {
        "name": "pptx-maker",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-pptx-maker",
        "commit": "1928fde9dd1b7008d1ed8656c0b8898d4b5a3bf0",
        "version": "0.3.8",
        "treeSha256": "1f4ef9f5eae637124092f2459587d312b8f0f9775161b70e2bff4b14ea460d2d",
        "archiveSha256": "92f0d4b15e4ac461e0078f735e1c36c9d7ce5f7b83e81345b2070096cebdd0c6",
        "minAppSdkLevel": 21,
        "legacyNav": {"route": "/pptx-maker", "icon": "Presentation"},
        # ``adoption_pin.py freeze pptx-maker``: the copy at the parent of the commit
        # that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": ["/api/apps/pptx-maker", "/api/apps/pptx-maker/*"],
                "mcpTools": [
                    "@sdpm/analyze_template",
                    "@sdpm/apply_style",
                    "@sdpm/code_to_slide",
                    "@sdpm/generate_pptx",
                    "@sdpm/grid",
                    "@sdpm/import_attachment",
                    "@sdpm/init_presentation",
                    "@sdpm/list_asset_sources",
                    "@sdpm/list_guides",
                    "@sdpm/list_styles",
                    "@sdpm/list_templates",
                    "@sdpm/list_workflows",
                    "@sdpm/measure_slides",
                    "@sdpm/pptx_to_json",
                    "@sdpm/read_examples",
                    "@sdpm/read_guides",
                    "@sdpm/read_workflows",
                    "@sdpm/run_python",
                    "@sdpm/run_style_python",
                    "@sdpm/search_assets",
                ],
                "network": True,
                "storage": True,
            },
            "grants": {"api": ["/api/apps/pptx-maker", "/api/apps/pptx-maker/*"]},
            "placeholderSpellings": {
                "{ENGINE_ROOT}": "{APP_DATA}/vendor/sdpm",
                "{ENGINE_MCP_DIR}": "{APP_DATA}/vendor/sdpm/mcp-local",
                "{APP_PROMPTS}": "{APP_ROOT}/prompts",
                "{TOOLS_PATH}": "{HOST_PATH}{PATH_SEP}{APP_DATA}/vendor/preview-tools/bin",
            },
        },
    },
    {
        "name": "issue-radar",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-issue-radar",
        "commit": "51a5dc353fae29c5af25d272dd119174998c174f",
        "version": "0.1.4",
        "treeSha256": "84fff92e3400e8ddc31722fcc9fa626be8aaac78d8a1a69eab48215bba8b6a78",
        "archiveSha256": "23f9c60ec17786111f5bc41573f873f0fea8eff035ebd2076892ded03370380a",
        "minAppSdkLevel": 53,
        "legacyNav": {"route": "/issue-radar", "icon": "Radar"},
        # ``adoption_pin.py freeze issue-radar``: the copy at the parent of the commit
        # that deleted it, its ``agentTools`` block and grant entries included.
        "deletedCopy": {
            "permissions": {
                "api": ["/api/apps/issue-radar", "/api/apps/issue-radar/*", "=/api/usage/turns"],
                "network": True,
                "storage": True,
                "agentTurns": True,
                "chatSlots": True,
                "githubCli": [
                    "GET user",
                    "GET users/{login}/events",
                    "GET repos/{owner}/{repo}",
                    "GET repos/{owner}/{repo}/issues",
                    "GET repos/{owner}/{repo}/issues/comments",
                    "GET repos/{owner}/{repo}/issues/{number}",
                    "GET repos/{owner}/{repo}/issues/{number}/timeline",
                    "GET repos/{owner}/{repo}/issues/{number}/dependencies/blocked_by",
                    "GET search/issues",
                    "GET repos/{owner}/{repo}/labels",
                    "GET repos/{owner}/{repo}/labels/{name}",
                    "GET repos/{owner}/{repo}/collaborators",
                    "GET repos/{owner}/{repo}/pulls",
                    "GET repos/{owner}/{repo}/pulls/{number}",
                    "GET repos/{owner}/{repo}/pulls/{number}/comments",
                    "GET repos/{owner}/{repo}/pulls/{number}/merge-async/{name}",
                    "GET repos/{owner}/{repo}/commits/{sha}/check-runs",
                    "GET repos/{owner}/{repo}/commits/{sha}/status",
                    "GET repos/{owner}/{repo}/actions/runs",
                    "GRAPHQL query repository.issues blockedBy timelineItems",
                    "GRAPHQL query repository.pullRequests summaries",
                    "GRAPHQL query repository.pullRequests mergeStateStatus",
                    "GRAPHQL query viewer search own open pull requests",
                    "PATCH repos/{owner}/{repo}/issues/{number}",
                    "POST repos/{owner}/{repo}/issues/{number}/labels",
                    "DELETE repos/{owner}/{repo}/issues/{number}/labels/{name}",
                    "POST repos/{owner}/{repo}/issues/{number}/comments",
                    "POST repos/{owner}/{repo}/labels",
                    "PATCH repos/{owner}/{repo}/pulls/{number}",
                    "POST repos/{owner}/{repo}/pulls/{number}/reviews",
                    "POST repos/{owner}/{repo}/pulls/{number}/comments/{id}/replies",
                    "PUT repos/{owner}/{repo}/pulls/{number}/merge-async",
                    "POST repos/{owner}/{repo}/actions/runs/{id}/cancel",
                    "POST repos/{owner}/{repo}/actions/runs/{id}/rerun",
                    "POST repos/{owner}/{repo}/actions/runs/{id}/rerun-failed-jobs",
                    "GRAPHQL mutation enablePullRequestAutoMerge",
                    "GRAPHQL mutation disablePullRequestAutoMerge",
                ],
                "workerAutoApprove": True,
            },
            "grants": {
                "api": ["/api/apps/issue-radar", "/api/apps/issue-radar/*", "=/api/usage/turns"],
                "workerAutoApprove": ["ownSlots"],
                "githubCli": [
                    "GET user",
                    "GET users/{login}/events",
                    "GET repos/{owner}/{repo}",
                    "GET repos/{owner}/{repo}/issues",
                    "GET repos/{owner}/{repo}/issues/comments",
                    "GET repos/{owner}/{repo}/issues/{number}",
                    "GET repos/{owner}/{repo}/issues/{number}/timeline",
                    "GET repos/{owner}/{repo}/issues/{number}/dependencies/blocked_by",
                    "GET search/issues",
                    "GET repos/{owner}/{repo}/labels",
                    "GET repos/{owner}/{repo}/labels/{name}",
                    "GET repos/{owner}/{repo}/collaborators",
                    "GET repos/{owner}/{repo}/pulls",
                    "GET repos/{owner}/{repo}/pulls/{number}",
                    "GET repos/{owner}/{repo}/pulls/{number}/comments",
                    "GET repos/{owner}/{repo}/pulls/{number}/merge-async/{name}",
                    "GET repos/{owner}/{repo}/commits/{sha}/check-runs",
                    "GET repos/{owner}/{repo}/commits/{sha}/status",
                    "GET repos/{owner}/{repo}/actions/runs",
                    "GRAPHQL query repository.issues blockedBy timelineItems",
                    "GRAPHQL query repository.pullRequests summaries",
                    "GRAPHQL query repository.pullRequests mergeStateStatus",
                    "GRAPHQL query viewer search own open pull requests",
                    "PATCH repos/{owner}/{repo}/issues/{number}",
                    "POST repos/{owner}/{repo}/issues/{number}/labels",
                    "DELETE repos/{owner}/{repo}/issues/{number}/labels/{name}",
                    "POST repos/{owner}/{repo}/issues/{number}/comments",
                    "POST repos/{owner}/{repo}/labels",
                    "PATCH repos/{owner}/{repo}/pulls/{number}",
                    "POST repos/{owner}/{repo}/pulls/{number}/reviews",
                    "POST repos/{owner}/{repo}/pulls/{number}/comments/{id}/replies",
                    "PUT repos/{owner}/{repo}/pulls/{number}/merge-async",
                    "POST repos/{owner}/{repo}/actions/runs/{id}/cancel",
                    "POST repos/{owner}/{repo}/actions/runs/{id}/rerun",
                    "POST repos/{owner}/{repo}/actions/runs/{id}/rerun-failed-jobs",
                    "GRAPHQL mutation enablePullRequestAutoMerge",
                    "GRAPHQL mutation disablePullRequestAutoMerge",
                ],
                "agentTools": [
                    "issue_radar_record_investigation@81390e307611",
                    "issue_radar_crew_read@2f3f1cfbcf3c",
                    "issue_radar_crew_record@aaec88986d42",
                ],
            },
            "agentTools": {
                "route": "agent-tools",
                "tools": [
                    {
                        "name": "issue_radar_record_investigation",
                        "description": "Record your conclusion on an Issue Radar investigation, so the verdict and summary appear on the issue's card instead of living only in this chat. Call this when you finish investigating an issue or PR opened via Issue Radar's Investigate button — the seed prompt names the owner, repo and number to pass back. Do NOT call it from a Review session: that prompt asks for a draft and forbids recording anything. This is the ONLY way to persist findings: a raw HTTP PUT to the same endpoint has no credential and is refused with 403. Local triage state only — nothing is written to GitHub or GitLab. Pass provider, host and kind with owner, repo and number: together they pick which record is written. Within one investigation run a write merges into the existing record, so a partial update is fine; the first findings written after the item's session changed (e.g. Start over) replace the previous run's findings.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "owner": {
                                    "type": "string",
                                    "description": "Repo owner / group",
                                    "maxLength": 500,
                                },
                                "repo": {
                                    "type": "string",
                                    "description": "Repo / project name",
                                    "maxLength": 500,
                                },
                                "number": {
                                    "type": "integer",
                                    "description": "Issue or PR number",
                                    "minimum": 1,
                                    "maximum": 1000000000,
                                },
                                "provider": {
                                    "type": "string",
                                    "enum": ["github", "gitlab"],
                                    "description": "Forge the repo lives on",
                                    "maxLength": 16,
                                },
                                "host": {
                                    "type": "string",
                                    "description": "Forge host, e.g. github.com or a self-hosted GitLab",
                                    "maxLength": 253,
                                },
                                "kind": {
                                    "type": "string",
                                    "enum": ["issue", "pull"],
                                    "description": "Which sequence the number belongs to. Matters on GitLab, where issue #5 and merge request !5 are unrelated items",
                                    "maxLength": 8,
                                },
                                "status": {
                                    "type": "string",
                                    "enum": ["investigating", "resolved", "archived"],
                                    "description": "Record status (default resolved)",
                                    "maxLength": 16,
                                },
                                "verdict": {
                                    "type": "string",
                                    "description": "bug | feature | question | duplicate | needs-info",
                                    "maxLength": 500,
                                },
                                "root_cause": {
                                    "type": "string",
                                    "description": "Root cause or the code area involved",
                                    "maxLength": 5000,
                                },
                                "suggested_labels": {
                                    "type": "array",
                                    "items": {"type": "string", "maxLength": 500},
                                    "description": "Labels you recommend for this item",
                                    "maxItems": 20,
                                },
                                "next_action": {
                                    "type": "string",
                                    "description": "Recommended next action",
                                    "maxLength": 5000,
                                },
                                "summary": {
                                    "type": "string",
                                    "description": "One-paragraph summary",
                                    "maxLength": 5000,
                                },
                            },
                            "required": ["owner", "repo", "number", "provider", "host", "kind"],
                        },
                    },
                    {
                        "name": "issue_radar_crew_read",
                        "description": "Read your Issue Radar crew's ledger: the crew record, the repo's protocol settings, and every work item that is not finished — each with its phase, its `next` step, what was already tried and rejected, its worktree, branch, PR and last CI reading. Takes no arguments: the crew is resolved from this session, so you cannot read another crew's ledger. It also returns `skipped_numbers` and `recent_skips` — the SHARED skip index for this repository, written by every crew on it, not just you. CHECK an issue against `skipped_numbers` BEFORE you investigate it: a number in that list has already been passed on and re-investigating it is wasted work that every crew would repeat. `recent_skips` says why the recent passes happened. Your per-turn nudge already carries a snapshot, so call this for the two cases a snapshot cannot cover: a turn long enough that the snapshot has gone stale, and a resume after compaction or a gateway restart where you must re-establish what you were doing before writing anything. A ledger too large for one answer leaves out its oldest entries, least needed first (finished items, progress lines, skip reasons, answers, then unfinished items), and `omitted` counts them; `skipped_numbers` is never trimmed. This is the ONLY read path: a raw HTTP GET to the same endpoint has no credential and is refused with 403.",
                        "inputSchema": {"type": "object", "properties": {}},
                        "strictSession": True,
                        "maxResultChars": 60000,
                    },
                    {
                        "name": "issue_radar_crew_record",
                        "description": "Record one step of Issue Radar crew work: it updates the work item AND appends one progress line, in a single call. There is deliberately no separate 'append event' tool — a phase must never move without a logged reason — so `event` and `event_kind` are REQUIRED whenever you pass `phase`. The ledger is your memory, not your report: write what a cold resume needs (`next` as an intent — 'add the Windows branch to _safe_chmod, the test already fails' — plus worktree, branch, base_sha, and any approach you tried and rejected). Fields you omit are left as an earlier write stored them, so a partial update is fine and is never a way to erase state. Setting `phase` to `skipped` also writes this repository's SHARED skip index, so every other crew sees the pass and none of them re-investigates the issue — pass `skip_scope` to say what kind of pass it was (architecture, new-feature, needs-design, needs-decision, needs-investigation, duplicate, already-fixed, not-reproducible, wrong-root-cause, breaking-change, gate-config, other) and put the real explanation in `why`, which is what the next crew reads. The crew and repo come from this session, not from arguments. To record that you checked the queue and took NOTHING, send `event_kind: sweep` with NO `number` — never invent an issue number for a cycle you did no work in. That writes one crew-level line and no work item, so it also takes none of the work-item fields. WARNING — `event` BECOMES PUBLIC: it is rendered into your claim comment on the forge as well as on your crew page. `why` is not posted to the forge, but it shows on your crew page and, for a skip, in the skip index every crew on this repo reads. Never put an absolute path, a host name or anything else about the machine you run on in either; worktree paths belong in `worktree`, which stays local. This is the ONLY write path: a raw HTTP PUT to the same endpoint has no credential and is refused with 403.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "number": {
                                    "type": "integer",
                                    "description": "Issue number this step belongs to. Omit it ONLY with `event_kind: sweep`, to record that you checked the queue and took nothing — never invent a number for that",
                                    "minimum": 1,
                                    "maximum": 1000000000,
                                },
                                "phase": {
                                    "type": "string",
                                    "enum": [
                                        "addressing-review",
                                        "awaiting-ci",
                                        "awaiting-merge",
                                        "awaiting-reply",
                                        "claimed",
                                        "handed-back",
                                        "implementing",
                                        "investigating",
                                        "preempted",
                                        "resolved",
                                        "selected",
                                        "skipped",
                                        "yielded",
                                    ],
                                    "description": "Work-item phase. Requires `event` + `event_kind`. Only one item may be in `implementing` or `addressing-review` at a time — a second is refused",
                                    "maxLength": 32,
                                },
                                "skip_scope": {
                                    "type": "string",
                                    "description": "Only with `phase: skipped`. What kind of pass this is, for the repo-wide shared skip index. Optional — an omitted or unrecognised value is recorded as `other`, and the pass is indexed either way. One of: already-fixed, architecture, breaking-change, duplicate, gate-config, needs-decision, needs-design, needs-investigation, new-feature, not-reproducible, other, wrong-root-cause",
                                    "maxLength": 32,
                                },
                                "outcome": {
                                    "type": "string",
                                    "description": "Why it ended. Set only in a terminal phase",
                                    "maxLength": 500,
                                },
                                "next": {
                                    "type": "string",
                                    "description": "The resumable intent — the concrete next step, not a status word",
                                    "maxLength": 5000,
                                },
                                "decision": {
                                    "type": "string",
                                    "description": "What you decided to do",
                                    "maxLength": 5000,
                                },
                                "why": {
                                    "type": "string",
                                    "description": "On what grounds",
                                    "maxLength": 5000,
                                },
                                "tried_approach": {
                                    "type": "string",
                                    "description": "An approach you tried and rejected — appended, so a resumed turn does not re-walk it",
                                    "maxLength": 5000,
                                },
                                "tried_rejected_because": {
                                    "type": "string",
                                    "description": "Why that approach was rejected",
                                    "maxLength": 5000,
                                },
                                "worktree": {
                                    "type": "string",
                                    "description": "Absolute worktree path (local only, never made public)",
                                    "maxLength": 4096,
                                },
                                "branch": {
                                    "type": "string",
                                    "description": "Working branch name",
                                    "maxLength": 255,
                                },
                                "base_sha": {
                                    "type": "string",
                                    "description": "Base commit the branch was cut from",
                                    "maxLength": 64,
                                },
                                "pr_number": {
                                    "type": "integer",
                                    "description": "PR / merge request number",
                                    "minimum": 1,
                                    "maximum": 1000000000,
                                },
                                "ci_state": {
                                    "type": "string",
                                    "description": "Latest CI verdict, e.g. success / failure / pending",
                                    "maxLength": 32,
                                },
                                "ci_passed": {
                                    "type": "integer",
                                    "description": "Checks passing",
                                    "minimum": 0,
                                    "maximum": 100000,
                                },
                                "ci_total": {
                                    "type": "integer",
                                    "description": "Checks total",
                                    "minimum": 0,
                                    "maximum": 100000,
                                },
                                "ci_round": {
                                    "type": "integer",
                                    "description": "Which CI round this is",
                                    "minimum": 0,
                                    "maximum": 1000,
                                },
                                "ci_inherited_reds": {
                                    "type": "integer",
                                    "description": "Failures already red on the base — record these so you do not rebase at the base branch's own breakage",
                                    "minimum": 0,
                                    "maximum": 100000,
                                },
                                "claim_comment_id": {
                                    "type": "integer",
                                    "description": "Id of your claim comment, so it can be edited in place",
                                    "minimum": 1,
                                    "maximum": 1000000000000000000,
                                },
                                "labels_applied": {
                                    "type": "array",
                                    "items": {"type": "string", "maxLength": 500},
                                    "description": 'Labels you applied, so a hand-back removes exactly those. Once you hold none, pass clear: ["labels_applied"] rather than an empty list, which some clients drop before it reaches the server',
                                    "maxItems": 20,
                                },
                                "clear": {
                                    "type": "array",
                                    "items": {"type": "string", "maxLength": 32},
                                    "description": "Fields to EMPTY, by name — the only way to erase one, since an omitted field is left as stored. `pr_number` once the pull request is closed, `claim_comment_id` once the claim comment is gone, `next` when there is no next step, `labels_applied` once you hold no labels. A field both cleared and set in the same call keeps the set value. One of: base_sha, branch, ci_state, claim_comment_id, decision, labels_applied, next, outcome, pr_number, why, worktree",
                                    "maxItems": 16,
                                },
                                "event": {
                                    "type": "string",
                                    "description": "PUBLIC one-line progress note, e.g. 'CI round 3 — 41/47 green, 6 inherited from main'. No paths, no host names",
                                    "maxLength": 500,
                                },
                                "event_kind": {
                                    "type": "string",
                                    "enum": [
                                        "ci",
                                        "claim",
                                        "conflict",
                                        "handback",
                                        "implement",
                                        "investigate",
                                        "merge",
                                        "reply",
                                        "review",
                                        "skip",
                                        "sweep",
                                        "yield",
                                    ],
                                    "description": "Which kind of step this line records",
                                    "maxLength": 16,
                                },
                            },
                            "required": [],
                        },
                        "strictSession": True,
                        "maxResultChars": 60000,
                    },
                ],
            },
        },
        "legacySlotKeyPrefixes": ["crew-"],
        "legacyLogEntryTypes": ["radar/recorded"],
    },
    {
        "name": "auto-improvement",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-auto-improvement",
        "commit": "0e1a22d2e10b49cef904d5839e9bb6d3ad2a4ab2",
        "version": "1.0.3",
        "treeSha256": "5b8647bce56b26c5fe7e440c85c42d30013168d45f04d28bbc3908bd417ef457",
        "archiveSha256": "624d2681fc0ba9ac8edbe9791e03da3b4247f04cdcd2b0ee9f0958e760d02355",
        "minAppSdkLevel": 2,
        "legacyNav": {"route": "/auto-improvement", "icon": "Brain"},
    },
    {
        "name": "design-tweak",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-design-tweak",
        "commit": "03a79a52ab2e670b2e72d658408b15611acae2c2",
        "version": "0.10.2",
        "treeSha256": "a059ae1f5d9c478e774728262764f90d820828b56fc6a4ae4fced30b65b83a64",
        "archiveSha256": "9a89fe334c4be9b84f30da4857d937cdc6e8272cb01a2725937d668bc1dff26e",
        "minAppSdkLevel": 22,
        "legacyNav": {"route": "/design-tweak", "icon": "Paintbrush"},
        # ``adoption_pin.py freeze design-tweak``: the copy at the parent of the
        # commit that deleted it, its ``agentTools`` grant entry included.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/apps/design-tweak/api",
                    "/apps/design-tweak/api/*",
                    "=/api/chat",
                    "/api/chat/slots",
                ],
                "storage": True,
            },
            "grants": {
                "api": [
                    "/apps/design-tweak/api",
                    "/apps/design-tweak/api/*",
                    "=/api/chat",
                    "/api/chat/slots",
                ],
                "agentTools": ["design_tweak_update_thread@5a64bf635d64"],
            },
            "agentTools": {
                "route": "agent-tools",
                "tools": [
                    {
                        "name": "design_tweak_update_thread",
                        "title": "Update design-tweak thread",
                        "description": (
                            "Report progress on one Design Tweak comment thread, so its dot in "
                            "the live preview updates as you apply the batched edits. This is "
                            "the ONLY way an agent session can update a thread: the raw `POST "
                            "/thread` the skill once documented needs a dashboard credential the "
                            "session does not hold (the credential-exfil safety floor blocks "
                            "minting one), so it 403s and the dots never change. The MCP server "
                            "process holds the credential and you never see one. Pass "
                            "`request_id` (the request's id) and usually `comment_id` (the `cid` "
                            "of the specific comment you are working) so the note lands on that "
                            "comment's bubble; omit `comment_id` only for a note that spans the "
                            "whole batch. Post a short `text` note when you start a comment and "
                            "at each meaningful step; when that comment is finished, send "
                            "`status='done'` so its dot turns green. `status` accepts only "
                            "`done` — the tool reports forward progress and exposes no "
                            "destructive thread action (it cannot clear or dismiss a request). "
                            "`text` or `status` is required. Never write the request file "
                            "yourself; progress is reported ONLY through this tool."
                        ),
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "request_id": {
                                    "type": "string",
                                    "description": (
                                        "The request's id (the `id` the request file is keyed "
                                        "by). Matches `^[A-Za-z0-9._-]+$`."
                                    ),
                                    "maxLength": 200,
                                },
                                "comment_id": {
                                    "type": "string",
                                    "description": (
                                        "The `cid` of the specific comment to report against, so "
                                        "the note lands on that comment's bubble. Omit for a "
                                        "request-level note that spans the whole batch (e.g. "
                                        "'rebuilding, one moment'). Matches `^[A-Za-z0-9._-]+$`."
                                    ),
                                    "maxLength": 200,
                                },
                                "text": {
                                    "type": "string",
                                    "description": (
                                        "A single short progress line, e.g. 'Editing styles.css "
                                        "— uppercasing .section-title'. Required unless "
                                        "`status` is given."
                                    ),
                                    "maxLength": 2048,
                                },
                                "status": {
                                    "type": "string",
                                    "enum": ["done"],
                                    "description": (
                                        "Set `done` to mark the comment finished so its dot "
                                        "turns green. Only `done` is accepted. Required unless "
                                        "`text` is given."
                                    ),
                                },
                            },
                            "required": ["request_id"],
                        },
                        "maxResultChars": 20000,
                    },
                ],
            },
        },
    },
    {
        "name": "spec-builder",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-spec-builder",
        "commit": "d23249373e9fedc8f4d5c3d828edb376a52f396a",
        "version": "0.1.4",
        "treeSha256": "0722f5c7a1259c49a37cacbf0288e5919d989b6192173a78cc5ffba7f5c916c9",
        "archiveSha256": "97a0bfd48fb0d5fb00dc81338bfd5b6677efcf402b9d69bdb20ba0dc90e381f1",
        "minAppSdkLevel": 21,
        "legacyNav": {"route": "/spec-builder", "icon": "ClipboardList"},
        # ``adoption_pin.py freeze spec-builder``: the copy at the parent of the commit
        # that deleted it, its ``agentReadOnlyDirs`` included (§ 33 row 9).
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/apps/spec-builder",
                    "/api/apps/spec-builder/*",
                    "/api/chat",
                    "/api/chat/*",
                    "=/api/models",
                    "=/api/recent-projects",
                ],
                "storage": True,
                "chatSlots": True,
            },
            "grants": {
                "api": [
                    "/api/apps/spec-builder",
                    "/api/apps/spec-builder/*",
                    "/api/chat",
                    "/api/chat/*",
                    "=/api/models",
                    "=/api/recent-projects",
                ]
            },
            "agentReadOnlyDirs": ["trust"],
        },
    },
    {
        "name": "auto-research",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-auto-research",
        "commit": "294c180516082b746dabd79f77007f854f103786",
        "version": "0.1.3",
        "treeSha256": "0e9c6aedcc89ffddfaed2325e7887d15a45bd8daecc25682d64a6df58898a667",
        "archiveSha256": "5e0571cf64b8f5c7f8cba6fc0d5a31c9a7087557b17c5b26f584164dd4ec6601",
        "minAppSdkLevel": 37,
        "legacyNav": {"route": "/auto-research", "icon": "FlaskConical"},
        # ``adoption_pin.py freeze auto-research``: the copy at the parent of the commit
        # that deleted it, with the worker declarations (``chatSlots``, ``workerAutoApprove``).
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/apps/auto-research",
                    "=/api/knowledge/ingest",
                    "=/api/artifacts",
                ],
                "agentTurns": True,
                "chatSlots": True,
                "workerAutoApprove": True,
                "workflows": ["research"],
            },
            "grants": {
                "api": [
                    "/api/apps/auto-research",
                    "=/api/knowledge/ingest",
                    "=/api/artifacts",
                ],
                "workerAutoApprove": ["ownSlots"],
                "workflows": ["research"],
            },
        },
        # The campaign workers' ``research-<cid>`` slots the copy opened (§ 41, legacy keys).
        "legacySlotKeyPrefixes": ["research-"],
    },
    {
        "name": "aws-control",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-aws-control",
        "commit": "8382917ef0eac04d349fed4f4ad5d90329226ae7",
        "version": "0.1.2",
        "treeSha256": "4c51069de5b7b08b66d1ad86ff3556e05ca5ffae6a0b38fc65da453b72845c68",
        "archiveSha256": "7218e3482b0af62ed170ed13e51a289e21a6ddbeaaec84aa696956bc4f3ebda6",
        "minAppSdkLevel": 2,
        "legacyNav": {"route": "/aws-control", "icon": "Cloud"},
    },
    {
        "name": "dev-fleet",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-dev-fleet",
        "commit": "9eb46b5fa9ce4409a9de87027b02620588cecef3",
        "version": "1.0.1",
        "treeSha256": "d23805a2bb02bd372e45f14cfeb0b8cc9cf6857ba82e8eea1a84d25699ff76ce",
        "archiveSha256": "03a7a476e1d52a3fc58819d9489d77eb42147efb08c99187255c6e217ec5c7d6",
        "minAppSdkLevel": 7,
        "legacyNav": {"route": "/dev-fleet", "icon": "Server"},
    },
    {
        "name": "meetings",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-meetings",
        "commit": "f813756bd6b3a41fdc1b5775af72f558a4fda9aa",
        "version": "0.1.6",
        "treeSha256": "36c5aa50c8bbf59fa6a704716bc8ae2a5c6f6942acc09887637296c6ef6e1da1",
        "archiveSha256": "d36f9f0be25a88a831f1b734e6dc0e394d223eca944df766d8d7aa2755d32450",
        "minAppSdkLevel": 22,
        "legacyNav": {"route": "/meetings", "icon": "CalendarClock"},
        # ``adoption_pin.py freeze meetings``: the copy at the parent of the commit
        # that deleted it, its ``agentReadOnlyDirs`` included (§ 33 row 9).
        "deletedCopy": {
            "permissions": {
                "api": ["/api/apps/meetings", "/api/apps/meetings/*", "/api/ws/stt"],
                "network": True,
                "storage": True,
                "agentTurns": True,
            },
            "grants": {
                "api": ["/api/apps/meetings", "/api/apps/meetings/*", "/api/ws/stt"],
            },
            "agentReadOnlyDirs": ["notes"],
        },
    },
    {
        "name": "project-scaffolder",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-project-scaffolder",
        "commit": "92b542c07940e9f6cc8d553b0b491b6cdeef4d50",
        "version": "0.1.1",
        "treeSha256": "319e00e4bfc6d1e185890a56fce0be4b20ea633a4b5985e25a22a98ecad6ac9d",
        "archiveSha256": "57b4ca60d07e073389b50b55d698091c0a3ea53d906e3c3870e0b18bc99d0f43",
        "minAppSdkLevel": 7,
        "legacyNav": {"route": "/project-scaffolder", "icon": "FolderPlus"},
        # ``adoption_pin.py freeze project-scaffolder``: the copy at the parent of
        # the commit that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/project-scaffold",
                    "/api/browse-dirs",
                    "/api/recent-projects",
                    "/api/favorite-projects",
                ],
            },
            "grants": {
                "api": [
                    "/api/project-scaffold",
                    "/api/browse-dirs",
                    "/api/recent-projects",
                    "/api/favorite-projects",
                ],
            },
        },
    },
    {
        "name": "md-notebook",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-md-notebook",
        "commit": "c9bbf17202a15311111a68c6052e3852667d1246",
        "version": "1.0.3",
        "treeSha256": "58e9eaee3d25b7f07e5e3b679466c0632de05de9437c4eb4d2258aa3506a85c1",
        "archiveSha256": "74bfe28fe9e44c1b10c4fa003d469670e25cdf8744caca87cc0d44827ee4acf2",
        "minAppSdkLevel": 21,
        "legacyNav": {"route": "/md-notebook", "icon": "NotebookPen"},
        # ``adoption_pin.py freeze md-notebook``: the copy at the parent of the commit
        # that deleted it, its ``credentialMasks`` included (§ 33 row 9).
        "deletedCopy": {
            "permissions": {"api": ["/apps/md-notebook/api", "/api/knowledge"]},
            "grants": {"api": ["/apps/md-notebook/api", "/api/knowledge"]},
            "credentialMasks": ["state/"],
        },
    },
    {
        "name": "code-review-sage",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-code-review-sage",
        "commit": "4031b962789d123a28b3d7abbb6995ad70f8c4b8",
        "version": "0.9.7",
        "treeSha256": "f96629f079102948cd177046e9978de2bd0ee0f9d8d82762d0d9a47c6aacae7a",
        "archiveSha256": "89cfd7672eb3a57bc6a599ec105a1330b2ddd88599f865903fdeb4d1ef34ee37",
        "minAppSdkLevel": 44,
        "legacyNav": {"route": "/code-review-sage", "icon": "ScanSearch"},
        # ``adoption_pin.py freeze code-review-sage``: the copy at the parent of the
        # commit that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/apps/code-review-sage",
                    "/api/apps/code-review-sage/*",
                    "/api/source/pull-request",
                    "=/api/artifacts",
                ],
                "network": True,
                "storage": True,
                "agentTurns": True,
                "unattended": True,
                "githubCli": [
                    "GET user",
                    "GET user/repos",
                    "GET users/{login}/events",
                    "GET repos/{owner}/{repo}/pulls",
                    "GET repos/{owner}/{repo}/pulls/{number}",
                    "GET repos/{owner}/{repo}/pulls/{number}/files",
                    "GET repos/{owner}/{repo}/pulls/{number}/reviews",
                    "GET repos/{owner}/{repo}/pulls/{number}/reviews/{id}/comments",
                    "search prs --review-requested=@me",
                    "POST repos/{owner}/{repo}/pulls/{number}/reviews",
                    "DELETE repos/{owner}/{repo}/pulls/{number}/reviews/{id}",
                ],
                "chatLaunch": {
                    "keyPrefix": "sage-followup-",
                    "agents": [
                        "code-review-sage-reviewer",
                        "kirocrew",
                    ],
                    "folder": "Sage Review",
                    "memoryModes": ["persistent"],
                },
            },
            "grants": {
                "api": [
                    "/api/apps/code-review-sage",
                    "/api/apps/code-review-sage/*",
                    "/api/source/pull-request",
                    "=/api/artifacts",
                ],
                "unattended": ["ownAgentTurns"],
                "githubCli": [
                    "GET user",
                    "GET user/repos",
                    "GET users/{login}/events",
                    "GET repos/{owner}/{repo}/pulls",
                    "GET repos/{owner}/{repo}/pulls/{number}",
                    "GET repos/{owner}/{repo}/pulls/{number}/files",
                    "GET repos/{owner}/{repo}/pulls/{number}/reviews",
                    "GET repos/{owner}/{repo}/pulls/{number}/reviews/{id}/comments",
                    "search prs --review-requested=@me",
                    "POST repos/{owner}/{repo}/pulls/{number}/reviews",
                    "DELETE repos/{owner}/{repo}/pulls/{number}/reviews/{id}",
                ],
            },
        },
    },
    {
        "name": "agent-worlds",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-agent-worlds",
        "commit": "9ba160acbb485894f9a8e7dfbe4cc8da5cd36951",
        "version": "1.0.3",
        "treeSha256": "185cf086cb1c53baec7b2675199da95654a3f489f99e0b5bf8a8c7da0f74b7f7",
        "archiveSha256": "788f0d744fecda3cdbeeb10a4c0e605f31144616c3791d134d9d912152afdc48",
        "minAppSdkLevel": 8,
        "legacyNav": {"route": "/worlds", "icon": "Gamepad2"},
        # ``adoption_pin.py freeze agent-worlds``: the copy at the parent of the
        # commit that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "=/api/chat",
                    "/api/chat/slots",
                    "/api/approvals",
                    "=/api/crons",
                    "=/api/spawn",
                    "=/api/config/default-agent",
                    "=/api/dashboard/config",
                ],
            },
            "grants": {
                "api": [
                    "=/api/chat",
                    "/api/chat/slots",
                    "/api/approvals",
                    "=/api/crons",
                    "=/api/spawn",
                    "=/api/config/default-agent",
                    "=/api/dashboard/config",
                ],
            },
        },
    },
    {
        "name": "ops-mission-control",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-ops-mission-control",
        "commit": "0872a9ddb9eb9d04ac9a0083eb54f14a7ede2e78",
        "version": "0.1.2",
        "treeSha256": "7f600663fda23d705c784347fd72e473c3bee535a78ca56b1a88bc9d68fdfc47",
        "archiveSha256": "363a24f2f8300e16c1961e8dd8c279f46de725c28d9769dba4b60e8270428214",
        "minAppSdkLevel": 10,
        "legacyNav": {"route": "/ops-mission-control", "icon": "Radio"},
    },
    {
        "name": "crew-companion",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-crew-companion",
        "commit": "e84d68868399647b39fa837e935debe18041c9b4",
        "version": "1.0.2",
        "treeSha256": "841f09c95ba2aaa7abdcd14186a437b0e85344e09f888ae93e09dc03f8650232",
        "archiveSha256": "31ca11767494f3906c482dd4053e3113928c5984022086932b6f11bec9f2e691",
        "minAppSdkLevel": 21,
        "legacyNav": {"route": "/crew-companion", "icon": "Ghost"},
        # ``adoption_pin.py freeze crew-companion``: the copy at the parent of the
        # commit that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/apps/crew-companion",
                    "/api/apps/crew-companion/*",
                ],
                "storage": True,
                "cron": False,
                "network": True,
                "events": ["crew-companion:fire"],
            },
            "grants": {
                "api": [
                    "/api/apps/crew-companion",
                    "/api/apps/crew-companion/*",
                ],
                "events": ["crew-companion:fire"],
            },
        },
    },
    {
        "name": "mochi",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-mochi",
        "commit": "692a8053cd06914ba5bb0266647e3d4a6945721e",
        "version": "0.1.2",
        "treeSha256": "9b928161b5c78f006a14caadcd01299fba3b6b96c17b1b8df51a26440c4b4f43",
        "archiveSha256": "4077abff58161922013cedd3bd590d001edba4bdb35cca45cdf9b79c06412c00",
        "minAppSdkLevel": 28,
        "legacyNav": {"route": "/mochi", "icon": "Cat"},
        # ``adoption_pin.py freeze mochi``: the copy at the parent of the commit
        # that deleted it, its stdio server and agent names included.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/apps/mochi",
                    "/api/apps/mochi/*",
                ],
                "storage": True,
                "events": [
                    "mochi:move",
                    "mochi:mood",
                    "mochi:notify",
                    "mochi:chat-push",
                    "mochi:quiet",
                    "mochi:peeking",
                    "mochi:idle",
                    "mochi:force-replan",
                    "mochi:watchlist-changed",
                    "mochi:gallery-packs-changed",
                    "mochi:color-map-changed",
                    "pet:state-change",
                    "pinned:files-changed",
                    "pinned:file-updated",
                    "pinned:file-deleted",
                ],
                "cron": True,
                "spawn": True,
                "mcpInventory": True,
                "desktopCapabilities": [
                    "screenCapture",
                    "localFiles",
                    "gatewayChoice",
                ],
            },
            "grants": {
                "api": [
                    "/api/apps/mochi",
                    "/api/apps/mochi/*",
                ],
                "events": [
                    "mochi:move",
                    "mochi:mood",
                    "mochi:notify",
                    "mochi:chat-push",
                    "mochi:quiet",
                    "mochi:peeking",
                    "mochi:idle",
                    "mochi:force-replan",
                    "mochi:watchlist-changed",
                    "mochi:gallery-packs-changed",
                    "mochi:color-map-changed",
                    "pet:state-change",
                    "pinned:files-changed",
                    "pinned:file-updated",
                    "pinned:file-deleted",
                ],
                "desktopCapabilities": [
                    "screenCapture",
                    "localFiles",
                    "gatewayChoice",
                ],
            },
            "mcpServers": {
                "mochi": {
                    "command": "kirocrew",
                    "args": [
                        "app",
                        "mcp",
                        "mochi",
                    ],
                    "disabled": False,
                },
            },
            "agentNames": [
                "mochi",
                "mochi-bg",
            ],
        },
    },
]


def test_the_shipped_pin_file_validates_and_pins_exactly_the_shipped_table():
    """A pin change edits this table with the row ``adoption_pin.py compute`` printed."""
    document = json.loads((_SRC / "apps" / "adoption-pins.json").read_text(encoding="utf-8"))
    assert document == {"schemaVersion": 1, "pins": _SHIPPED_PINS}
    assert sorted(parse_adoption_pins(document)) == sorted(row["name"] for row in _SHIPPED_PINS)


def test_every_shipped_pin_matches_its_wheel_built_in_version():
    """D12: a first-adoption pin carries the wheel built-in's version (downgrade-safe).

    A pin row can outlive its wheel copy (the copy is deleted, the row kept); such a
    row has no wheel version to match, as the gateway's own check has none to ask.
    Which copies may go is held by
    ``test_no_wheel_copy_a_security_limit_reads_is_deleted``.
    """
    from kiro_crew.apps.execution import _shipped_builtin_apps

    shipped = {}
    for root, name in _shipped_builtin_apps():
        shipped[name] = json.loads((root / "app.json").read_text(encoding="utf-8"))["version"]
    document = json.loads((_SRC / "apps" / "adoption-pins.json").read_text(encoding="utf-8"))
    mismatched = {
        pin.name: (pin.version, shipped[pin.name])
        for pin in parse_adoption_pins(document).values()
        if pin.name in shipped and pin.version != shipped[pin.name]
    }
    assert mismatched == {}


def test_a_shipped_row_carries_a_deleted_copy_exactly_when_its_wheel_copy_is_gone():
    """One source of truth for E9's baseline: the shipped copy, else the row's frozen one.

    While a copy ships, ``register_builtin_apps`` rewrites the record from it and a
    frozen copy beside it would be a second, unread record. Once it is gone, a row
    without one vouches for nothing and every never-adopted host is held back. What
    the frozen copy must equal is ``adoption_pin.py verify``'s, which reads the git
    history this suite does not have. The part of it the row's own ``permissions``
    and ``agentTools`` decide is checked here: their families as ``grant_source``
    reads them now, so a family registered after a row was frozen fails this suite
    until the row is frozen again.
    """
    from kiro_crew.apps.execution import _shipped_builtin_apps
    from kiro_crew.apps.point_grants import grant_source, point_grant_families

    shipped = {name for _root, name in _shipped_builtin_apps()}
    families = {"api", "events", *point_grant_families()}
    document = json.loads((_SRC / "apps" / "adoption-pins.json").read_text(encoding="utf-8"))
    wrong = {}
    for row in document["pins"]:
        frozen = row.get(pins_mod.DELETED_COPY_KEY)
        if (frozen is None) != (row["name"] in shipped):
            wrong[row["name"]] = "has a wheel copy" if frozen else "has neither"
        elif frozen is not None and not (
            set(frozen["grants"]) <= families and all(frozen["grants"].values())
        ):
            wrong[row["name"]] = "names an unknown or empty grant family"
        elif frozen is not None:
            parts = {key: frozen[key] for key in ("permissions", "agentTools") if key in frozen}
            derived = {f: e for f, e in (grant_source(parts) or {}).items() if e}
            stale = sorted(f for f, e in derived.items() if frozen["grants"].get(f) != e)
            if stale:
                wrong[row["name"]] = f"froze {stale} before its grant readers changed"
    assert wrong == {}


#: The pinned apps that supply the input of each core security limit only a wheel copy
#: reads (app-kit-platform.md § 33, the table under "A pin row with no wheel copy"), one
#: app per line. For a limit in ``limits.FROZEN`` an app keeps its line when its copy is
#: deleted, because its pin row then carries the input (``adoption_pin.py freeze``). For
#: any other limit, remove an app's line only in the PR that gives that limit a non-wheel
#: source for the app whose copy it deletes. Add one when a copy starts supplying a limit.
_LIMIT_INPUT_APPS = {
    limits.MCP_SERVERS: {
        "auto-improvement",
        "mochi",
    },
    limits.AGENT_TOOLS: {
        "design-tweak",
        "dev-fleet",
        "issue-radar",
        "ops-mission-control",
    },
    limits.SEAMS: {
        "aws-control",
        "design-critique",
    },
    limits.HOST_GRANTS: {
        "dev-fleet",
    },
    limits.DECLARED_DIRS: {
        "md-notebook",
        "meetings",
        "spec-builder",
    },
}


def test_no_wheel_copy_a_security_limit_reads_is_deleted():
    """A pinned app may lose its wheel copy only if every limit reading it there keeps a source.

    The tests above skip a pinned app with no wheel copy, so this is what stops a
    deletion that drops a limit: without its frozen row the relay credential refusal
    (§ 33 row 6) would fail open. A limit in ``limits.FROZEN`` keeps the app when its row
    carries the frozen input, so
    such a deletion passes only with ``adoption_pin.py freeze``'s ``deletedCopy`` in the
    row. The apps are pinned by name, so deleting one copy while another starts
    supplying the same limit still fails.
    """
    sources = limits.limit_sources()
    assert set(sources) == set(_LIMIT_INPUT_APPS)
    assert limits.FROZEN < set(sources)
    changed = [
        f"{limit}: dropped {sorted(pinned - sources[limit])},"
        f" added {sorted(sources[limit] - pinned)}"
        for limit, pinned in _LIMIT_INPUT_APPS.items()
        if sources[limit] != pinned
    ]
    assert changed == [], (
        "the pinned apps that supply the input of a core security limit only a wheel copy"
        " reads changed. A dropped app lost that limit with its copy: for a limit a pin row"
        " can carry, add the deletedCopy `adoption_pin.py freeze` prints to its row; for any"
        " other, give the limit a non-wheel source for it first, then remove its line. An"
        " added app supplies the limit from its copy: add its line. See"
        " app-kit-platform.md § 33, 'A pin row with no wheel copy'"
    )


def test_the_seam_scan_holds_every_seam_but_the_tombstone(tmp_path):
    tombstone = tmp_path / "tombstone.py"
    tombstone.write_text(
        "seams.register(seams.SEAM_STOPPED_LOOP_TOMBSTONE, APP, _P())\n", encoding="utf-8"
    )
    assert not limits._registers_a_limit(tombstone)
    for body in (
        "seams.register(seams.SEAM_AWS_ACCOUNT_POLICY, APP, _P())\n",
        "seams.register_worker_slot_mode(APP)\n",
        "seams.register(SEAM, APP, _P())\n",
    ):
        tombstone.write_text(body, encoding="utf-8")
        assert limits._registers_a_limit(tombstone), body


#: A fixture copy's ``host_grants`` data module, as a shipped built-in writes one.
_FIXTURE_HOST_GRANTS = (
    "HOST_GRANTS = {\n"
    f'    "app": "{NAME}",\n'
    f'    "relay_credential_paths": ("/apps/{NAME}/api/mint",),\n'
    "}\n"
)


def test_a_deleted_copy_keeps_its_limits_only_through_its_frozen_row(tmp_path, monkeypatch):
    """The derivation behind the list above, on a fixture wheel and table.

    A copy that supplies every frozen limit's input counts for each; deleted, it counts
    for none until its row carries what ``adoption_pin.py freeze`` printed from it, and
    then for each again. A limit outside ``limits.FROZEN`` is never satisfied by a row.
    """
    import shutil

    from builtin_adoption_helpers import PACKAGE, shipped_manifest, write_tree

    from kiro_crew.apps.builtin_adoption_baseline import freeze_deleted_copy

    builtins = tmp_path / "builtins"
    copy = write_tree(
        builtins / PACKAGE,
        shipped_manifest(
            mcpServers={"srv": {"command": "python3", "args": ["backend/srv.py"]}},
            agentTools={"route": "agent-tools", "tools": [{"name": "fixture_former_x"}]},
            credentialMasks=["secrets.json"],
        ),
        {"host_grants.py": _FIXTURE_HOST_GRANTS},
    )
    table = tmp_path / "adoption-pins.json"
    monkeypatch.setattr(limits, "_BUILTINS", builtins)
    monkeypatch.setattr(limits, "_PINS", table)

    def supplied(row):
        table.write_text(json.dumps({"schemaVersion": 1, "pins": [row]}), encoding="utf-8")
        return {limit for limit, apps in limits.limit_sources().items() if NAME in apps}

    assert supplied(_row()) == limits.FROZEN
    frozen = freeze_deleted_copy(copy)
    shutil.rmtree(copy)
    assert supplied(_row()) == set()
    assert supplied(_row(deletedCopy=frozen)) == limits.FROZEN
    partial = {key: frozen[key] for key in ("permissions", "grants", "agentTools")}
    assert supplied(_row(deletedCopy=partial)) == {limits.AGENT_TOOLS}


def test_the_package_ships_the_pin_file():
    setup = (_SRC.parents[1] / "setup.cfg").read_text(encoding="utf-8")
    assert "apps/adoption-pins.json" in setup


_ADOPTION_MODULES = (
    "apps/builtin_adoption.py",
    "apps/builtin_adoption_apply.py",
    "apps/builtin_adoption_baseline.py",
    "apps/builtin_adoption_checks.py",
    "apps/builtin_adoption_fetch.py",
    "apps/builtin_adoption_markers.py",
    "apps/builtin_adoption_mcp.py",
    "apps/builtin_adoption_pins.py",
    "apps/builtin_adoption_state.py",
    "apps/manager_adopt.py",
    "apps/agent_config_writer.py",
    "apps/legacy_state_moves.py",
)

#: The one stated exception to "no adoption module names a built-in": the row keys of
#: ``legacy_state_moves.LEGACY_STATE_MOVES``. A row binds a move out of a layout core
#: itself created (so the move's code is core's) to the app it moves state for, and goes
#: with that move once no supported upgrade path can still hold the layout
#: (app-kit-platform.md § 33, "A legacy state move holds the swap"). A new row fails here
#: until it is listed with the same reason.
_STATED_NAME_EXCEPTIONS: dict[str, frozenset[str]] = {
    "apps/legacy_state_moves.py": frozenset({"auto-research", "md-notebook"}),
}


def _builtin_identifiers() -> set[str]:
    """Every built-in name and package dir, and every pinned name with its package spelling.

    The pinned names keep the census whole once a wheel copy is deleted and its pin row kept.
    """
    from kiro_crew.apps.builtins import BUILTIN_NAMES
    from kiro_crew.apps.execution import _shipped_builtin_apps

    names = set(BUILTIN_NAMES)
    for root, name in _shipped_builtin_apps():
        names |= {name, root.name}
    document = json.loads((_SRC / "apps" / "adoption-pins.json").read_text(encoding="utf-8"))
    for name in parse_adoption_pins(document):
        names |= {name, name.replace("-", "_")}
    return names


def _string_literals(source: str) -> set[str]:
    return {
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


@pytest.mark.parametrize("rel", _ADOPTION_MODULES)
def test_no_adoption_module_names_a_shipped_built_in(rel):
    builtins = _builtin_identifiers()
    assert builtins, "the census found no shipped built-in"
    literals = _string_literals((_SRC / rel).read_text(encoding="utf-8"))
    assert sorted(literals & builtins) == sorted(_STATED_NAME_EXCEPTIONS.get(rel, ()))


def test_the_legacy_state_move_rows_are_the_stated_exception():
    """The live keys, not only the literals: a key spelled through a constant counts too."""
    from kiro_crew.apps.legacy_state_moves import LEGACY_STATE_MOVES

    assert set(LEGACY_STATE_MOVES) == _STATED_NAME_EXCEPTIONS["apps/legacy_state_moves.py"]
    assert set(LEGACY_STATE_MOVES) <= _builtin_identifiers()


def test_the_literal_scan_finds_a_planted_name():
    some = sorted(_builtin_identifiers())[0]
    assert some in _string_literals(f"X = {some!r}\n")


# --------------------------------------------------------------------------- #
# The frozen copy: E9's whole input, derived by E9's own readers
# --------------------------------------------------------------------------- #

#: A copy declaring host paths, events, a permission family, an explicit-only family and
#: the direct-check flags.
_COPY_PERMISSIONS = {
    "api": [f"/api/apps/{NAME}", "/api/browse-dirs"],
    "events": ["chat.message"],
    "workerAutoApprove": True,
    "bots": ["read"],
    "chatSlots": True,
    "sessionApproval": True,
    "storage": True,
}


def _copy(**permissions):
    from builtin_adoption_helpers import shipped_manifest

    return shipped_manifest(permissions={**_COPY_PERMISSIONS, **permissions})


def test_a_frozen_copy_is_every_family_grant_source_reads_and_its_own_permissions():
    from kiro_crew.apps.builtin_adoption_baseline import freeze_grant_inputs
    from kiro_crew.apps.point_grants import grant_source

    copy = _copy()
    frozen = freeze_grant_inputs(copy)
    assert frozen["permissions"] == copy["permissions"]
    assert frozen["grants"] == {f: e for f, e in grant_source(copy).items() if e}
    assert {"api", "events", "workerAutoApprove", "bots"} <= set(frozen["grants"])


def test_a_grant_family_registered_later_is_frozen_with_no_change(monkeypatch):
    from kiro_crew.apps import point_grants
    from kiro_crew.apps.builtin_adoption_baseline import freeze_grant_inputs

    def entries(permissions):
        raw = permissions.get("laterGrant") if isinstance(permissions, dict) else None
        return {"laterGrant": list(raw) if isinstance(raw, list) else []}

    monkeypatch.setattr(
        point_grants,
        "_PERMISSION_REGISTRY",
        [*point_grants._PERMISSION_REGISTRY, (("laterGrant",), entries)],
    )
    assert freeze_grant_inputs(_copy(laterGrant=["x"]))["grants"]["laterGrant"] == ["x"]


def test_a_frozen_copy_stands_for_the_record_registering_that_copy_writes(tmp_path, monkeypatch):
    """The baseline E9 reads is the record ``register_builtin_apps`` leaves for the copy."""
    from kiro_crew.apps import manager
    from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline, freeze_grant_inputs
    from kiro_crew.apps.manifest import AppManifest

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    copy = _copy()
    monkeypatch.setattr(manager, "_BUILTIN_APPS", [])
    monkeypatch.setattr(manager, "discover_builtin_apps", lambda *a, **k: [copy])
    monkeypatch.setattr(manager, "_edition_builtin_apps", lambda: [])
    manager.register_builtin_apps()

    document = {"schemaVersion": 1, "pins": [_row(deletedCopy=freeze_grant_inputs(copy))]}
    baseline = deleted_copy_baseline(json.loads(parse_adoption_pins(document)[NAME].deleted_copy))
    assert baseline.approved == manager._read_approved_grants(NAME)
    assert baseline.permissions == AppManifest.from_dict(copy).permissions
    assert baseline.permissions == manager.get_app_manifest(NAME).permissions


def test_e9_against_a_frozen_copy_holds_back_what_the_copy_did_not_declare():
    from builtin_adoption_helpers import repository_manifest

    from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline, freeze_grant_inputs
    from kiro_crew.apps.builtin_adoption_checks import widening_refusal
    from kiro_crew.apps.manifest import AppManifest

    baseline = deleted_copy_baseline(freeze_grant_inputs(_copy()))

    def refusal(**permissions):
        pinned = repository_manifest(permissions={**_COPY_PERMISSIONS, **permissions})
        return widening_refusal(AppManifest.from_dict(pinned), baseline)

    assert refusal() is None
    assert refusal(bots=[]) is None, "declaring less is no widening"
    for wider in (
        {"api": [*_COPY_PERMISSIONS["api"], "/api/recent-projects"]},
        {"bots": ["read", "wake"]},
        {"desktopCapabilities": ["screenCapture"]},
        {"chatLaunch": {"keyPrefix": "fixture-launch-", "agents": ["kirocrew"]}},
    ):
        assert refusal(**wider) == "permission_widening", wider
    narrower = deleted_copy_baseline(freeze_grant_inputs(_copy(chatSlots=False)))
    assert (
        widening_refusal(
            AppManifest.from_dict(repository_manifest(permissions=_COPY_PERMISSIONS)), narrower
        )
        == "permission_widening"
    )


# --------------------------------------------------------------------------- #
# scripts/adoption_pin.py: the release captain's tool measures what STAGE measures
# --------------------------------------------------------------------------- #


def _pin_tool(monkeypatch):
    """A private copy of the script; its ``sys.path`` insert stays inside the test."""
    import importlib.util
    import sys

    path = _SRC.parents[1] / "scripts" / "adoption_pin.py"
    spec = importlib.util.spec_from_file_location("adoption_pin_tool", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "adoption_pin_tool", module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("repository", "commit"),
    [
        ("--upload-pack=touch /tmp/x", COMMIT),
        ("https://example.com/owner/repo", COMMIT),
        (REPOSITORY + ".git", COMMIT),
        (REPOSITORY, "main"),
    ],
)
def test_the_pin_tool_refuses_a_bad_target_before_any_git_call(monkeypatch, repository, commit):
    tool = _pin_tool(monkeypatch)
    cloned = []
    monkeypatch.setattr(tool, "_clone", lambda *args: cloned.append(args))
    with pytest.raises(SystemExit):
        tool._compute(repository, commit)
    assert cloned == []


def test_the_pin_tool_leaves_the_probe_to_the_temporary_directory(monkeypatch):
    """A bare rmtree of a git checkout fails on Windows' read-only object files."""
    tool = _pin_tool(monkeypatch)
    seen = []

    def fake_clone(_repository, _commit, dest):
        dest.mkdir()
        (dest / "app.json").write_text(
            json.dumps({"name": NAME, "version": "1.2.3"}), encoding="utf-8"
        )

    def fake_measure(pin, work):
        seen.append((work / "probe").is_dir())
        return {"name": pin.name}

    monkeypatch.setattr(tool, "_clone", fake_clone)
    monkeypatch.setattr(tool, "_measure", fake_measure)
    assert tool._compute(REPOSITORY, COMMIT) == 0
    assert seen == [True]


@requires_git
def test_the_pin_tool_checks_out_without_the_operators_git_config(tmp_path, monkeypatch):
    """Git for Windows' installer sets ``core.autocrlf=true``; STAGE never reads it."""
    import subprocess

    from builtin_adoption_helpers import make_bare_repo, write_tree

    tree = write_tree(tmp_path / "tree", {"name": NAME})
    bare, commit = make_bare_repo(tmp_path / "git", tree)
    operator_config = tmp_path / "operator.gitconfig"
    operator_config.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(operator_config))
    probe = subprocess.run(
        ["git", "config", "--get", "core.autocrlf"],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert probe.stdout.strip() == "true", "the operator config is in effect for plain git"
    checkout = tmp_path / "checkout"
    _pin_tool(monkeypatch)._clone(bare.as_uri(), commit, checkout)
    assert b"\r\n" not in (checkout / "app.json").read_bytes()
    from kiro_crew.apps.builtin_adoption_fetch import adoption_tree_digest

    assert adoption_tree_digest(checkout) == adoption_tree_digest(tree)


# --------------------------------------------------------------------------- #
# scripts/adoption_pin.py: minAppSdkLevel comes from the seams the tree uses
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("manifest", "files", "uses"),
    [
        ({}, {}, {}),
        ({"agentTools": {}}, {}, {"app.json agentTools": 2}),
        (
            {"permissions": {"agentTurns": True, "workerAutoApprove": True}},
            {},
            {"app.json permissions.agentTurns": 2, "app.json permissions.workerAutoApprove": 2},
        ),
        ({"permissions": {"agentTurns": "true"}}, {}, {}),
        (
            {"credentialMasks": ["data/token.json"]},
            {},
            {"app.json credentialMasks": 3, "app.json credentialMasks tool gate": 10},
        ),
        ({"agentReadOnlyDirs": ["notes"]}, {}, {"app.json agentReadOnlyDirs": 7}),
        (
            {"permissions": {"api": ["/api/apps/demo", " =/api/apps"]}},
            {},
            {"app.json permissions.api exact entry": 7},
        ),
        ({"permissions": {"api": ["/api/apps/demo", "/api/a=b"]}}, {}, {}),
        (
            {"permissions": {"api": ["/api/crons/*", " /api/crons/*/enable "]}},
            {},
            {"app.json permissions.api one-segment wildcard": 23},
        ),
        (
            {"permissions": {"api": ["=/api/crons/*/enable", "/api/crons/j*/run"]}},
            {},
            {"app.json permissions.api exact entry": 7},
        ),
        ({"permissions": {"chatSlots": True}}, {}, {"app.json permissions.chatSlots": 7}),
        ({"permissions": {"chatSlots": "true"}}, {}, {}),
        (
            {},
            {"backend/_host.py": "def f(ctx):\n    return getattr(ctx, 'chat_slots', None)\n"},
            {"ctx.chat_slots": 7},
        ),
        (
            {"permissions": {"desktopCapabilities": ["localFiles"]}},
            {},
            {"app.json permissions.desktopCapabilities": 7},
        ),
        (
            {"credentialMasks": ["state/", "token.json"]},
            {},
            {
                "app.json credentialMasks": 3,
                "app.json credentialMasks directory": 8,
                "app.json credentialMasks tool gate": 10,
            },
        ),
        (
            {
                "desktop": {
                    "shortcuts": [{"id": "a", "platformAccelerators": {"macos": "Cmd+Alt+A"}}],
                }
            },
            {},
            {"app.json desktop.shortcuts platformAccelerators": 8},
        ),
        ({"desktop": {"shortcuts": [{"id": "a", "accelerator": "Cmd+Alt+A"}]}}, {}, {}),
        (
            {"permissions": {"webhookSource": True}},
            {},
            {"app.json permissions.webhookSource": 7},
        ),
        ({"permissions": {"webhookSource": "true"}}, {}, {}),
        (
            {"permissions": {"chatLaunch": {"keyPrefix": "demo-chat-", "agents": ["kirocrew"]}}},
            {},
            {"app.json permissions.chatLaunch": 10},
        ),
        (
            {
                "ui": {
                    "entry": "dist/index.mjs",
                    "pages": [{"route": "/apps/x", "label": "F", "opensPathParam": "path"}],
                }
            },
            {},
            {"app.json ui.pages opensPathParam": 21},
        ),
        (
            {"permissions": {"sandboxedChildren": True}},
            {},
            {"app.json permissions.sandboxedChildren": 29},
        ),
        ({"permissions": {"members": True}}, {}, {"app.json permissions.members": 36}),
        ({"permissions": {"members": "true"}}, {}, {}),
        ({"permissions": {"unattended": True}}, {}, {"app.json permissions.unattended": 44}),
        ({"permissions": {"unattended": 1}}, {}, {}),
        ({"permissions": {"slack": True}}, {}, {"app.json permissions.slack": 50}),
        ({"permissions": {"slack": "true"}}, {}, {}),
        ({}, {"backend/_host.py": "def f(ctx):\n    return ctx.slack\n"}, {"ctx.slack": 50}),
        (
            {},
            {"backend/_host.py": "def f(ctx):\n    return ctx.webhook_source.refusal()\n"},
            {"ctx.webhook_source": 7},
        ),
        (
            {},
            {"backend/engine.py": "def f(ctx):\n    return ctx.verified_download\n"},
            {"ctx.verified_download": 20},
        ),
        (
            {},
            {"backend/hooks.py": "def f(ctx):\n    return ctx.appearance_packs.list_packs()\n"},
            {"ctx.appearance_packs": 21},
        ),
        (
            {},
            {"backend/_host.py": '_TRANSFER = "kiro_crew.appearance_packs.transfer"\n'},
            {},
        ),
        (
            {},
            {"backend/agent.py": "def f(ctx):\n    return ctx.skills_dir / 'notes'\n"},
            {"ctx.skills_dir": 22},
        ),
        (
            {},
            {"backend/routes.py": "def f(ctx, r):\n    return ctx.is_restricted_session(r)\n"},
            {"ctx.is_restricted_session": 22},
        ),
        (
            {},
            {"backend/policy.py": "async def f(ctx):\n    return await ctx.refresh_agents()\n"},
            {"ctx.refresh_agents": 22},
        ),
        (
            {},
            {
                "backend/runner.py": "async def f(ctx):\n    return await ctx.start_sandboxed_child([])\n"
            },
            {"ctx.start_sandboxed_child": 29},
        ),
        (
            {},
            {"backend/routes.py": "def f(r, ctx):\n    return ctx.is_local_internal_caller(r)\n"},
            {"ctx.is_local_internal_caller": 31},
        ),
        (
            {},
            {
                "backend/pods.py": (
                    "async def f(ctx, p):\n"
                    "    async with ctx.checkout_start_reservation(p) as ok:\n"
                    "        return ok\n"
                )
            },
            {"ctx.checkout_start_reservation": 57},
        ),
        (
            {},
            {"backend/crew.py": "async def f(ctx):\n    return await ctx.members.list()\n"},
            {"ctx.members": 36},
        ),
        ({}, {"backend/routes.py": "def f(ctx):\n    return ctx.turns.run\n"}, {"ctx.turns": 2}),
        (
            {},
            {"backend/review.py": "def f(ctx):\n    return ctx.turns.pool(max_concurrent=3)\n"},
            {"ctx.turns": 2, "ctx.turns.pool": 38},
        ),
        (
            {},
            {"backend/review.py": "def f(ctx):\n    return getattr(ctx.turns, 'pool', None)\n"},
            {"ctx.turns": 2, "ctx.turns.pool": 38},
        ),
        (
            {},
            {"backend/review.py": "def f(pool):\n    return pool.run\n"},
            {},
        ),
        (
            {},
            {"backend/review.py": "def f(ctx):\n    return ctx.turns.pool(\n"},
            {"ctx.turns.pool": 38},
        ),
        (
            {},
            {"backend/followup.py": "async def f(ctx):\n    await ctx.chat_launch.prepare('k')\n"},
            {"ctx.chat_launch": 40},
        ),
        ({}, {"backend/_host.py": "x = _bound_ctx().lifecycle\n"}, {"ctx.lifecycle": 2}),
        (
            {},
            {"backend/hooks.py": "async def f(ctx):\n    return await ctx.app_token()\n"},
            {"ctx.app_token": 5},
        ),
        (
            {},
            {"backend/hooks.py": "def f(ctx):\n    return ctx.gateway_origin()\n"},
            {"ctx.gateway_origin": 5},
        ),
        (
            {},
            {"backend/_host.py": "def f(self):\n    return self._ctx.untrusted\n"},
            {"ctx.untrusted": 2},
        ),
        (
            {},
            {
                "backend/_host.py": "def f(bound):\n    return getattr(bound(), 'auto_approve', None)\n"
            },
            {"ctx.auto_approve": 2},
        ),
        (
            {},
            {
                "backend/_host.py": "def f(app_context):\n    return hasattr(app_context, 'lifecycle')\n"
            },
            {"ctx.lifecycle": 2},
        ),
        ({}, {"backend/_host.py": "def f(ctx:\n    ctx.lifecycle\n"}, {"ctx.lifecycle": 2}),
        (
            {},
            {"backend/_host.py": "from kiro_crew.apps.backend_sdk import is_sensitive_path\n"},
            {"kiro_crew.apps.backend_sdk": 7},
        ),
        (
            {},
            {"backend/_host.py": "sdk = _host_module('kiro_crew.apps.backend_sdk')\n"},
            {"kiro_crew.apps.backend_sdk": 7},
        ),
        (
            {},
            {"backend/_host.py": "from kiro_crew.apps import backend_sdk as sdk\n"},
            {"kiro_crew.apps.backend_sdk": 7},
        ),
        (
            {},
            {"backend/_host.py": "from kiro_crew.apps import (\n    backend_sdk,\n)\n"},
            {"kiro_crew.apps.backend_sdk": 7},
        ),
        (
            {},
            {"backend/_host.py": "from kiro_crew import apps\nsdk = apps.backend_sdk\n"},
            {"kiro_crew.apps.backend_sdk": 7},
        ),
        ({}, {"backend/_host.py": "import kiro_crew\nfrom . import my_backend_sdk\n"}, {}),
        ({}, {"tests/fakehost.py": "import kiro_crew.apps.backend_sdk\n"}, {}),
        (
            {},
            {"backend/_host.py": "from kiro_crew.apps.backend_sdk import canonical_file_path\n"},
            {
                "kiro_crew.apps.backend_sdk": 7,
                "kiro_crew.apps.backend_sdk.canonical_file_path": 14,
            },
        ),
        (
            {},
            {
                "backend/_host.py": "sdk = _host_module('kiro_crew.apps.backend_sdk')\n",
                "backend/routes.py": "gate = getattr(sdk, 'canonical_file_path', None)\n",
            },
            {
                "kiro_crew.apps.backend_sdk": 7,
                "kiro_crew.apps.backend_sdk.canonical_file_path": 14,
            },
        ),
        ({}, {"backend/routes.py": "def canonical_file_path(p):\n    return p\n"}, {}),
        (
            {},
            {
                "backend/_host.py": "from kiro_crew.apps import backend_sdk as sdk\n",
                "backend/run.py": "out = await sdk.run_sandboxed_async(argv, max_output_bytes=9)\n",
            },
            {
                "kiro_crew.apps.backend_sdk": 7,
                "kiro_crew.apps.backend_sdk.max_output_bytes": 17,
            },
        ),
        ({}, {"backend/runtime.py": "def run(cmd, max_output_bytes=None):\n    pass\n"}, {}),
        (
            {},
            {
                "backend/_host.py": (
                    "def audit_or_refuse(ctx):\n"
                    "    return getattr(ctx.audit, 'record_or_raise', None)\n"
                )
            },
            {"ctx.audit.record_or_raise": 17},
        ),
        (
            {},
            {"backend/hooks.py": "def f(ctx):\n    ctx.audit.record_or_raise('git', 'invoked')\n"},
            {"ctx.audit.record_or_raise": 17},
        ),
        ({}, {"tests/fakehost.py": "ctx.audit.record_or_raise('git', 'invoked')\n"}, {}),
        (
            {},
            {"tests/fakehost.py": "from kiro_crew.apps.backend_sdk import canonical_file_path\n"},
            {},
        ),
        ({}, {"backend/manifest.py": "def f(manifest):\n    return manifest.lifecycle\n"}, {}),
        ({}, {"tests/fakehost.py": "ctx.turns = None\n"}, {}),
        ({}, {"backend/test_seams.py": "ctx.turns = None\n"}, {}),
        ({}, {"conftest.py": "ctx.untrusted = None\n"}, {}),
    ],
)
def test_the_pin_tool_finds_every_seam_above_level_one(
    monkeypatch, tmp_path, manifest, files, uses
):
    from builtin_adoption_helpers import repository_manifest, write_tree

    tree = write_tree(tmp_path / "tree", repository_manifest(**manifest), files)
    assert _pin_tool(monkeypatch)._seam_level_uses(tree) == uses


def test_the_pin_tool_never_lets_a_level_fall_below_what_the_tree_uses(monkeypatch):
    tool = _pin_tool(monkeypatch)
    uses = {"ctx.turns": 2, "app.json credentialMasks": 3}
    assert tool._sdk_level_refusal(NAME, 1, {}) is None
    assert tool._sdk_level_refusal(NAME, 3, uses) is None
    for level in (1, 2):
        refusal = tool._sdk_level_refusal(NAME, level, uses)
        assert refusal is not None and "--min-sdk-level 3" in refusal
        assert "app.json credentialMasks" in refusal
    assert "ctx.turns" in tool._sdk_level_refusal(NAME, 1, uses)
    assert "ctx.turns" not in tool._sdk_level_refusal(NAME, 2, uses)


def test_the_pin_tool_holds_a_later_backend_sdk_name_at_its_own_level(monkeypatch, tmp_path):
    from builtin_adoption_helpers import repository_manifest, write_tree

    from kiro_crew.apps import backend_sdk

    tool = _pin_tool(monkeypatch)
    for name, level in sorted(backend_sdk._EXPORT_LEVELS.items()):
        source = f"from kiro_crew.apps.backend_sdk import {name}\n"
        tree = write_tree(tmp_path / name, repository_manifest(), {"backend/_host.py": source})
        uses = tool._seam_level_uses(tree)
        seam = f"{backend_sdk.__name__}.{name}"
        assert uses[seam] == level > backend_sdk.BACKEND_SDK_LEVEL
        refusal = tool._sdk_level_refusal(NAME, level - 1, uses)
        assert refusal is not None
        assert f"--min-sdk-level {level}" in refusal and seam in refusal
        assert tool._sdk_level_refusal(NAME, level, uses) is None


def test_the_pin_tool_holds_a_later_keyword_and_audit_method_at_their_level(monkeypatch, tmp_path):
    from builtin_adoption_helpers import repository_manifest, write_tree

    from kiro_crew.apps import audit_sdk, backend_sdk

    tool = _pin_tool(monkeypatch)
    cases = [
        (
            f"kw-{keyword}",
            "from kiro_crew.apps import backend_sdk\n"
            f"backend_sdk.run_sandboxed_async(['x'], {keyword}=1)\n",
            f"{backend_sdk.__name__}.{keyword}",
            level,
        )
        for keyword, level in sorted(backend_sdk._KEYWORD_LEVELS.items())
    ] + [
        (
            f"method-{method}",
            f"def f(ctx):\n    ctx.audit.{method}('op', 'ok')\n",
            f"ctx.audit.{method}",
            level,
        )
        for method, level in sorted(audit_sdk.METHOD_LEVELS.items())
    ]
    assert cases
    for label, source, seam, level in cases:
        tree = write_tree(tmp_path / label, repository_manifest(), {"backend/_host.py": source})
        uses = tool._seam_level_uses(tree)
        assert uses[seam] == level > backend_sdk.BACKEND_SDK_LEVEL, label
        assert level <= backend_sdk.SDK_LEVEL, label
        refusal = tool._sdk_level_refusal(NAME, level - 1, uses)
        assert refusal is not None and f"--min-sdk-level {level}" in refusal and seam in refusal
        assert tool._sdk_level_refusal(NAME, level, uses) is None


def _serve_tree(monkeypatch, tmp_path, tool, files=None, manifest=None):
    """Stub the pin tool's network with a local tree; ``(tree, archive)``."""
    import hashlib
    import shutil

    from builtin_adoption_helpers import make_archive, repository_manifest, write_tree

    tree = write_tree(tmp_path / "tree", manifest or repository_manifest(), files)
    archive = make_archive(tree, COMMIT)

    def fake_download(_url, dest):
        dest.write_bytes(archive)
        return hashlib.sha256(archive).hexdigest()

    monkeypatch.setattr(tool, "_clone", lambda _r, _c, dest: shutil.copytree(tree, dest))
    monkeypatch.setattr(tool, "_download", fake_download)
    return tree, archive


def _work(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return work


def _measure_tree(monkeypatch, tmp_path, tool, files, level):
    """``_measure`` end to end on a local tree, with the network and the E-checks stubbed."""
    from builtin_adoption_helpers import repository_manifest

    tree, _archive = _serve_tree(monkeypatch, tmp_path, tool, files)
    monkeypatch.setattr(tool, "_shipped", lambda _name: (tree, repository_manifest()))
    monkeypatch.setattr(tool, "pinned_tree_refusal", lambda *_args, **_kwargs: None)
    pin = _parse([_row(minAppSdkLevel=level)])[NAME]
    return tool._measure(pin, _work(tmp_path))


def _copy_dir(base, manifest, files=None):
    """A wheel copy's package directory under *base*, holding *manifest* and *files*."""
    from builtin_adoption_helpers import PACKAGE, write_tree

    return write_tree(base / PACKAGE, manifest, files)


def _gone_copy_table(
    monkeypatch, tmp_path, tool, *, frozen_from=None, deleted=None, pinned=None, **row
):
    """A table of one fixture row whose wheel copy is gone, served from a local tree.

    The row freezes *frozen_from* (the repository copy by default), the commit that
    deleted the copy held *deleted* (the same copy by default) and the pinned tree's
    ``app.json`` is *pinned* (the repository copy by default). ``(table, row)``.
    """
    import hashlib

    from builtin_adoption_helpers import repository_manifest

    from kiro_crew.apps.builtin_adoption_baseline import freeze_deleted_copy
    from kiro_crew.apps.builtin_adoption_fetch import adoption_tree_digest

    tree, archive = _serve_tree(monkeypatch, tmp_path, tool, manifest=pinned)
    copy = repository_manifest()
    deleted_root = _copy_dir(tmp_path / "deleted", deleted or copy)
    monkeypatch.setattr(tool, "_shipped", lambda _name: None)
    monkeypatch.setattr(tool, "_deleted_copy_root", lambda _name, _dest: deleted_root)
    fields = {
        "treeSha256": adoption_tree_digest(tree),
        "archiveSha256": hashlib.sha256(archive).hexdigest(),
        "deletedCopy": freeze_deleted_copy(_copy_dir(tmp_path / "frozen", frozen_from or copy)),
        **row,
    }
    pin = _row(**fields)
    table = tmp_path / "adoption-pins.json"
    table.write_text(json.dumps({"schemaVersion": 1, "pins": [pin]}), encoding="utf-8")
    monkeypatch.setattr(tool, "_PINS_PATH", table)
    return table, pin


def test_the_pin_tool_refuses_a_gone_copy_without_a_frozen_one(monkeypatch, tmp_path):
    tool = _pin_tool(monkeypatch)
    _gone_copy_table(monkeypatch, tmp_path, tool)
    table = json.loads(tool._PINS_PATH.read_text(encoding="utf-8"))
    del table["pins"][0]["deletedCopy"]
    tool._PINS_PATH.write_text(json.dumps(table), encoding="utf-8")
    with pytest.raises(SystemExit, match="carries no deletedCopy"):
        tool._measure(_parse([_row()])[NAME], _work(tmp_path))


@pytest.mark.parametrize("copy", ["shipped", "deleted"])
def test_the_pin_tool_refuses_a_pinned_tree_wider_than_the_copy(monkeypatch, tmp_path, copy):
    """E9 before the row ships: what every never-adopted host would refuse at each pass."""
    from builtin_adoption_helpers import repository_manifest

    tool = _pin_tool(monkeypatch)
    narrower = repository_manifest(permissions={"api": [f"/api/apps/{NAME}"]})
    _gone_copy_table(monkeypatch, tmp_path, tool, frozen_from=narrower)
    if copy == "shipped":
        monkeypatch.setattr(tool, "_shipped", lambda _name: (tmp_path / "tree", narrower))
        monkeypatch.setattr(tool, "pinned_tree_refusal", lambda *_args, **_kwargs: None)
    with pytest.raises(SystemExit, match=f"declares more than the {copy} copy"):
        tool._measure(_parse([_row()])[NAME], _work(tmp_path))


def test_the_pin_tool_freezes_the_copy_a_deletion_is_about_to_remove(monkeypatch, tmp_path, capsys):
    from builtin_adoption_helpers import repository_manifest

    from kiro_crew.apps.builtin_adoption_baseline import freeze_deleted_copy

    tool = _pin_tool(monkeypatch)
    table = tmp_path / "adoption-pins.json"
    table.write_text(json.dumps({"schemaVersion": 1, "pins": [_row()]}), encoding="utf-8")
    monkeypatch.setattr(tool, "_PINS_PATH", table)
    copy = repository_manifest()
    root = _copy_dir(tmp_path, copy)
    monkeypatch.setattr(tool, "_shipped", lambda _name: (root, copy))
    monkeypatch.setattr(tool, "_deleted_copy", lambda _name: pytest.fail("history read"))
    assert tool.main(["freeze", NAME]) == 0
    assert json.loads(capsys.readouterr().out) == {
        **_row(),
        "deletedCopy": freeze_deleted_copy(root),
    }


@requires_git
def test_the_pin_tool_reads_a_deleted_copy_from_the_commit_that_removed_it(monkeypatch, tmp_path):
    """Found by its manifest name, newest deletion first; nothing spells a package directory."""
    import shutil

    from builtin_adoption_helpers import git, shipped_manifest

    tool = _pin_tool(monkeypatch)
    repo = tmp_path / "checkout"
    builtins = repo / tool._BUILTINS_REL
    git("init", "-q", "-b", "main", str(repo), cwd=tmp_path)

    def commit(message, files):
        for rel, manifest in files.items():
            path = builtins / rel / "app.json"
            if manifest is None:
                shutil.rmtree(path.parent)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(manifest), encoding="utf-8")
                agent = path.parent / "agents" / "helper.json"
                agent.parent.mkdir(exist_ok=True)
                agent.write_text(json.dumps({"name": f"{message}-agent"}), encoding="utf-8")
        git("add", "-A", cwd=repo)
        git("commit", "-q", "-m", message, cwd=repo)
        return git("rev-parse", "HEAD", cwd=repo)

    older = shipped_manifest(permissions={"api": [f"/api/apps/{NAME}"]})
    newest = shipped_manifest(agents=["agents/helper.json"])
    commit("ship", {"pkg_a": older, "pkg_b": shipped_manifest(name="other-app")})
    commit("widen", {"pkg_a": newest})
    deletion = commit("delete", {"pkg_a": None})
    commit("delete the other", {"pkg_b": None})
    monkeypatch.setattr(tool, "_ROOT", repo)

    assert tool._deleted_copy(NAME) == (f"{deletion}^", f"{tool._BUILTINS_REL}/pkg_a")
    with pytest.raises(SystemExit, match="no commit that deletes"):
        tool._deleted_copy("never-shipped")
    # The whole package as that parent held it, under its own directory name: the agent
    # files the freezer reads beside the manifest come with it.
    root = tool._deleted_copy_root(NAME, tmp_path / "out")
    assert root.name == "pkg_a"
    assert json.loads((root / "app.json").read_text(encoding="utf-8")) == newest
    helper = json.loads((root / "agents" / "helper.json").read_text(encoding="utf-8"))
    assert helper == {"name": "widen-agent"}


def test_the_pin_tool_refuses_a_name_neither_shipped_nor_pinned(monkeypatch, tmp_path):
    tool = _pin_tool(monkeypatch)
    _serve_tree(monkeypatch, tmp_path, tool)
    monkeypatch.setattr(tool, "_shipped", lambda _name: None)
    table = tmp_path / "adoption-pins.json"
    table.write_text(json.dumps({"schemaVersion": 1, "pins": []}), encoding="utf-8")
    monkeypatch.setattr(tool, "_PINS_PATH", table)
    with pytest.raises(SystemExit, match="no shipped built-in and no pin row"):
        tool._measure(_parse([_row()])[NAME], _work(tmp_path))


def test_the_pin_tool_refuses_level_one_for_a_tree_that_uses_level_two(monkeypatch, tmp_path):
    tool = _pin_tool(monkeypatch)
    files = {"backend/_host.py": "def f(ctx):\n    return getattr(ctx, 'lifecycle', None)\n"}
    with pytest.raises(SystemExit, match="--min-sdk-level 2"):
        _measure_tree(monkeypatch, tmp_path / "a", tool, files, 1)
    row = _measure_tree(monkeypatch, tmp_path / "b", tool, files, 2)
    assert row["minAppSdkLevel"] == 2


def test_the_pin_tool_keeps_level_one_for_a_tree_without_newer_seams(monkeypatch, tmp_path):
    tool = _pin_tool(monkeypatch)
    assert _measure_tree(monkeypatch, tmp_path, tool, {}, 1)["minAppSdkLevel"] == 1


@pytest.mark.parametrize("level", [0, 99])
def test_the_pin_tool_refuses_a_level_this_build_cannot_run_before_any_git_call(monkeypatch, level):
    tool = _pin_tool(monkeypatch)
    cloned = []
    monkeypatch.setattr(tool, "_clone", lambda *args: cloned.append(args))
    with pytest.raises(SystemExit, match="--min-sdk-level"):
        tool._compute(REPOSITORY, COMMIT, level)
    assert cloned == []


def test_the_pin_tool_passes_the_flag_through_to_the_row(monkeypatch):
    tool = _pin_tool(monkeypatch)
    levels = []

    def fake_clone(_repository, _commit, dest):
        dest.mkdir()
        (dest / "app.json").write_text(
            json.dumps({"name": NAME, "version": "1.2.3"}), encoding="utf-8"
        )

    monkeypatch.setattr(tool, "_clone", fake_clone)
    monkeypatch.setattr(tool, "_measure", lambda pin, _work: levels.append(pin.min_app_sdk_level))
    assert tool.main(["compute", REPOSITORY, COMMIT]) == 0
    assert tool.main(["compute", REPOSITORY, COMMIT, "--min-sdk-level", "2"]) == 0
    assert levels == [1, 2]
