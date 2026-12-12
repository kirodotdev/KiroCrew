"""The adoption pin table the wheel ships, as ``test_builtin_adoption_pins.py`` pins it.

Equal to ``src/kiro_crew/apps/adoption-pins.json``'s ``pins`` list row for row: a pin
change edits both with the row ``adoption_pin.py compute`` printed (and, for a deleted
copy, the ``deletedCopy`` that ``adoption_pin.py freeze`` printed). Data only, in its own
module so the frozen copies do not crowd the tests that read them.
"""

from __future__ import annotations

SHIPPED_PINS = [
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
        "commit": "fb3dbc6534efc6e5dc9295a3b2d5eb39d24e8ea7",
        "version": "0.1.6",
        "treeSha256": "47abaa4783dd2433985c11f807609df269afc0d2f7601c4e39fdeb5e28360471",
        "archiveSha256": "3bd9f08b5ead9d81d3d68ebc76a42adf525416ff934f51668a7c393dfa161f22",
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
                    "issue_radar_record_investigation@81390e3076114b1fa64a49de85fc58a927cf1af0d1e6eacea5016f8dfbbf8c70",
                    "issue_radar_crew_read@2f3f1cfbcf3cdae9567725668c62268f6334c8212f51b66fe4b8e0bfcbf852dc",
                    "issue_radar_crew_record@aaec88986d429fe83e7762e5e1d054b26ddbc07c76db59954881a57a6245619f",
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
        "commit": "f89b7d68e7e8c3c7f12a9861c38c39608d3a3822",
        "version": "1.0.14",
        "treeSha256": "8c090ade82a2a2b74da7e4fb7a68670d75ac17da636995bb7b6f50df4058d87f",
        "archiveSha256": "2fe2634895edfb7d0278a1f3df53c964ee67b1209d26b3a3e742372c8eccad1e",
        "minAppSdkLevel": 71,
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
                "agentTools": [
                    "design_tweak_update_thread@5a64bf635d64aaf9be38dfdc57baa31afc36ccdc21f5adbd613291a7bfd28b3e"
                ],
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
        "commit": "0ff30308e7f3ab1fe82e39c9e001f914e945d4f4",
        "version": "0.1.10",
        "treeSha256": "f7df323cfee28d5799ab5746345078ca3b18bfefafae942a93774b89404b86e3",
        "archiveSha256": "90902764eaf3f6d5953b0e8f93993e13b61025ad341b4c868df055b81877bd01",
        "minAppSdkLevel": 68,
        "legacyNav": {"route": "/aws-control", "icon": "Cloud"},
    },
    {
        "name": "dev-fleet",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-dev-fleet",
        "commit": "cf857a417c598c8edd08d650a3008d8c367a323f",
        "version": "1.0.4",
        "treeSha256": "df2ed6e9557521ed0b637926eb07dfea517671f992e93f34efac55af3465774b",
        "archiveSha256": "a8854c6ea16d629bb544279a239ecf3a97aaddd1a43f442b18e731acf35b74ab",
        "minAppSdkLevel": 62,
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
        "commit": "2125c49f867db2902c2e15a52aa1c0f901aa4c65",
        "version": "1.0.5",
        "treeSha256": "6988022483f2836336f88cd6c703d6a03b24a891b08b81892d6bdb4bbc22c029",
        "archiveSha256": "10494185c45ffe2b76c1b610a4ccaebbe8d1132d6e5c44c8a909879654a322da",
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
        "commit": "53f3c161225c88412d224ec29800036ce6acee24",
        "version": "0.2.7",
        "treeSha256": "a5b4623293b4809a85a2df738b30d792dc9faa8cd1284e4d29251e3d2eab6dcb",
        "archiveSha256": "e02cc8418df1b52389ec5e2960b4f7965add1b01787ed3d21f129f5c92e39474",
        "minAppSdkLevel": 59,
        "legacyNav": {"route": "/ops-mission-control", "icon": "Radio"},
        # ``adoption_pin.py freeze ops-mission-control``: the copy at the parent of the
        # commit that deleted it, its ``agentTools`` grant entry and agent names included.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/apps/ops-mission-control",
                    "/api/apps/ops-mission-control/*",
                    "/api/chat",
                    "/api/chat/*",
                    "/api/approvals",
                    "/api/approvals/*",
                ],
                "events": ["slots", "notification"],
                "network": True,
                "storage": True,
                "cron": True,
                "mcpTools": [
                    "cron_add",
                    "cron_list",
                    "send_message",
                    "spawn_run",
                    "learn_add",
                    "ops_mission_control_api",
                ],
                "webhookSource": True,
                "slack": True,
            },
            "grants": {
                "api": [
                    "/api/apps/ops-mission-control",
                    "/api/apps/ops-mission-control/*",
                    "/api/chat",
                    "/api/chat/*",
                    "/api/approvals",
                    "/api/approvals/*",
                ],
                "events": ["slots", "notification"],
                "slack": ["configuredChannels"],
                "agentTools": [
                    "ops_mission_control_api@f9ca1fe718864cb1c9edc263002b47823add681f2c819b806eff25b82380ab8c"
                ],
            },
            "agentNames": ["ops-mission-control-heartbeat", "ops-mission-control-dispatch"],
            "agentTools": {
                "route": "agent-tools",
                "tools": [
                    {
                        "name": "ops_mission_control_api",
                        "title": "Call Ops Mission Control",
                        "description": (
                            "Call the Ops Mission Control app's HTTP API with the gateway's own "
                            "credential. This is the ONLY way an agent session reaches that "
                            "API: raw HTTP has no credential and is refused with 403, and no "
                            "CLI or environment variable provides one. Use it for every call an "
                            "ops-mission-control SOP asks for — reading "
                            "state/signals/incidents/rotation/ledger, claiming and "
                            "transitioning incidents, arming the rotation, posting ledger "
                            "entries. Paths are rooted at the app base (pass '/state', not the "
                            "full URL) and only the SOP surface is reachable: provider "
                            "configuration, settings, webhook ingest and the human "
                            "proposal-decision routes are deliberately not callable from here."
                        ),
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "method": {
                                    "type": "string",
                                    "enum": ["GET", "POST"],
                                    "description": "HTTP method",
                                },
                                "path": {
                                    "type": "string",
                                    "enum": [
                                        "/dispatch",
                                        "/handover",
                                        "/incident/action",
                                        "/incident/claim",
                                        "/incident/transition",
                                        "/incidents",
                                        "/ledger",
                                        "/ledger/contradictions",
                                        "/ledger/hygiene",
                                        "/rotation",
                                        "/rotation/arm",
                                        "/signals",
                                        "/state",
                                    ],
                                    "description": (
                                        "API path relative to /api/apps/ops-mission-control. "
                                        "GET: /state /signals /incidents /handover /rotation "
                                        "/ledger /ledger/contradictions. POST: /dispatch "
                                        "/incident/transition /incident/claim /incident/action "
                                        "/rotation/arm /ledger /ledger/hygiene."
                                    ),
                                },
                                "query": {
                                    "type": "string",
                                    "maxLength": 512,
                                    "description": (
                                        "Optional query string without the leading '?', GET "
                                        "only — e.g. 'status=investigating' or 'id=INV-42' on "
                                        "/incidents"
                                    ),
                                },
                                "body_json": {
                                    "type": "string",
                                    "maxLength": 32768,
                                    "description": (
                                        "JSON object for POST bodies, serialized as a string — "
                                        'e.g. \'{"id": "INV-42", "status": "resolved"}\' '
                                        "for /incident/transition"
                                    ),
                                },
                            },
                            "required": ["method", "path"],
                        },
                        "maxResultChars": 60000,
                    },
                ],
            },
        },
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
