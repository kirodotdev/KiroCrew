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
        "commit": "d5efadb7cfc5bb89849437bd934e4c807f4eae49",
        "version": "0.1.3",
        "treeSha256": "88616290c0a15d36ebab99f75fa80e9ff993d33df8fc4169dcbd703f84c9e4a9",
        "archiveSha256": "dce1a0c4ab9af8d93d4369f108ba95d4dc21b9c06c278e3445308289c1d30406",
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
        "commit": "db199492805521724093e93cac05d237356d8d78",
        "version": "1.1.1",
        "treeSha256": "2a2aa14298d6f72c8af3fa165cb387da6dec111ff9c27f3d75297de8d8965948",
        "archiveSha256": "97fbaff5f2b447895e931c1029ac03e22fb86ce5b9d737cc68ba1e7284489abc",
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
        "commit": "ca3124c4b151d2da42841ecf52a754190751af81",
        "version": "1.1.0",
        "treeSha256": "aa443df5d6e546c5d8dd9fdcb3659d4bf9f783c1d13f273f0dc5b98eac305b77",
        "archiveSha256": "1e041ef398af56ed97301aea728bd6828d9525b92713140ea5d42808e51357b8",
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
        "commit": "619101b818fd78c6fa3c3d53ea002ca492d19b64",
        "version": "0.3.9",
        "treeSha256": "32e884ad2f3532d2047c7f831b0ee5279b4a60f493b245eb5efeb555d8c72129",
        "archiveSha256": "fcad6aeb716b30105995eb844e23e50b018396443c5642c560479ed7cc0b261b",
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
        "commit": "00934c111362c679063fbf034b2ad4daf9decd55",
        "version": "0.1.7",
        "treeSha256": "e7e8ce829e4fc02af49b860357823b55adb1df6d6b86b128d2ab38fef42464b3",
        "archiveSha256": "183f895ba9e41f569c1c1114073a07a874b6a20f9f02ff4418e6fc13514e574f",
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
        "commit": "687ee475bace0bd02ff758922b54b1893b208f18",
        "version": "1.0.21",
        "treeSha256": "078a1467557dba52d805f16b813faa0265a72cf15d2a6220ba1e91a6dd7aaaf2",
        "archiveSha256": "20ba07f2b37d1814ca8c6e87365ce8928b28589a77283be53bf976c14f00eee4",
        "minAppSdkLevel": 98,
        "legacyNav": {"route": "/auto-improvement", "icon": "Brain"},
        # ``adoption_pin.py freeze auto-improvement``: the copy at the parent of the
        # commit that deleted it.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/api/apps/auto-improvement",
                    "/api/apps/auto-improvement/*",
                    "/api/chat",
                    "/api/chat/slots/*",
                    "/api/chat/folders",
                    "/api/source/pull-request",
                ],
                "events": [
                    "notification",
                ],
                "network": True,
                "storage": True,
                "members": True,
                "agentTurns": True,
                "unattended": True,
                "pullRequests": True,
            },
            "grants": {
                "api": [
                    "/api/apps/auto-improvement",
                    "/api/apps/auto-improvement/*",
                    "/api/chat",
                    "/api/chat/slots/*",
                    "/api/chat/folders",
                    "/api/source/pull-request",
                ],
                "events": [
                    "notification",
                ],
                "members": [
                    "ownBots",
                ],
                "unattended": [
                    "ownAgentTurns",
                ],
                "pullRequests": [
                    "read",
                ],
            },
            "mcpServers": {
                "auto-improvement": {
                    "command": "python3",
                    "args": [
                        "-m",
                        "kiro_crew.apps.builtins.auto_improvement.backend.mcp_server",
                    ],
                    "autoApprove": [
                        "get_status",
                        "get_ruler",
                        "list_findings",
                        "get_finding",
                        "get_progress",
                        "get_deps",
                    ],
                },
            },
            "agentNames": [
                "auto-improvement-discovery",
                "auto-improvement-pr-author",
                "auto-improvement-scout",
                "auto-improvement-engineer",
            ],
        },
    },
    {
        "name": "design-tweak",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-design-tweak",
        "commit": "0da4879d121a304e87a66cef2af8327f75316947",
        "version": "0.10.3",
        "treeSha256": "d83169876b22200a8b779947f5838a06d93a93d750189093cd1769f058670956",
        "archiveSha256": "fada85afb862165f5582bc693d5127d99a4769a2cb6ee23396e52e41874b50d7",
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
        "commit": "fad4c2c6e65d15e0927a0bdce9f1b48498e00ccf",
        "version": "0.1.5",
        "treeSha256": "d47f242a1611ecd5b31616f0a48091eff952fcebc291022a1efacdd35f70737b",
        "archiveSha256": "ed801e07e844d96e5459f8bb773e9eec33663e3c6f41552e34b1ea3ac15e9a7e",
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
        "commit": "ff156b8a5208e14e4affb603a0774158444412ae",
        "version": "0.1.4",
        "treeSha256": "89f806a607e952ec40c0f4c5bf7371086c0dbdfabf222f9e11dcaf986ec7cd54",
        "archiveSha256": "3e6d4b480904736d9f2ea9217cb54fbee89690a03b44f6f55fbed80c002f5376",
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
        "commit": "7376e833fb200acb60c05e9addabd46252414e68",
        "version": "0.1.17",
        "treeSha256": "417c1d29f076ae5beea417cc597c30c1c3b7146dd66274d7f179c7bf0c9c2884",
        "archiveSha256": "9b9dfd5309a10066663d656f4a249df96a26f6aac4d81a052e2162cb818e6b06",
        "minAppSdkLevel": 68,
        "legacyNav": {"route": "/aws-control", "icon": "Cloud"},
        "disclosure": {
            "permissions": {
                "awsCli": [
                    "ce get-cost-and-usage",
                    "resourcegroupstaggingapi get-resources",
                    "s3 presign",
                    "s3api copy-object",
                    "s3api create-bucket",
                    "s3api delete-object",
                    "s3api delete-objects",
                    "s3api get-bucket-policy",
                    "s3api get-object",
                    "s3api head-bucket",
                    "s3api head-object",
                    "s3api list-object-versions",
                    "s3api list-objects-v2",
                    "s3api put-bucket-policy",
                    "s3api put-bucket-versioning",
                    "s3api put-object",
                    "sts get-caller-identity",
                    "configure get",
                    "--version",
                ],
                "hostData": [
                    "awsProfiles.read",
                    "awsProfiles.edit",
                    "artifacts.read",
                    "export.snapshot",
                    "export.sessions",
                    "export.sessions.attachments",
                    "export.conversations",
                ],
                "api": ["/api/apps/aws-control", "/api/apps/aws-control/*", "=/api/aws/consent"],
            }
        },
        "deletedCopy": {
            "permissions": {
                "api": ["/api/apps/aws-control", "/api/apps/aws-control/*", "=/api/aws/consent"],
                "storage": True,
                "network": True,
                "jobs": True,
                "awsCli": [
                    "ce get-cost-and-usage",
                    "resourcegroupstaggingapi get-resources",
                    "s3 presign",
                    "s3api copy-object",
                    "s3api create-bucket",
                    "s3api delete-object",
                    "s3api delete-objects",
                    "s3api get-bucket-policy",
                    "s3api get-object",
                    "s3api head-bucket",
                    "s3api head-object",
                    "s3api list-object-versions",
                    "s3api list-objects-v2",
                    "s3api put-bucket-policy",
                    "s3api put-bucket-versioning",
                    "s3api put-object",
                    "sts get-caller-identity",
                    "configure get",
                    "--version",
                ],
                "hostData": [
                    "awsProfiles.read",
                    "awsProfiles.edit",
                    "artifacts.read",
                    "export.snapshot",
                    "export.sessions",
                    "export.conversations",
                ],
            },
            "grants": {
                "api": ["/api/apps/aws-control", "/api/apps/aws-control/*", "=/api/aws/consent"],
                "awsCli": [
                    "ce get-cost-and-usage",
                    "resourcegroupstaggingapi get-resources",
                    "s3 presign",
                    "s3api copy-object",
                    "s3api create-bucket",
                    "s3api delete-object",
                    "s3api delete-objects",
                    "s3api get-bucket-policy",
                    "s3api get-object",
                    "s3api head-bucket",
                    "s3api head-object",
                    "s3api list-object-versions",
                    "s3api list-objects-v2",
                    "s3api put-bucket-policy",
                    "s3api put-bucket-versioning",
                    "s3api put-object",
                    "sts get-caller-identity",
                    "configure get",
                    "--version",
                ],
                "hostData": [
                    "awsProfiles.read",
                    "awsProfiles.edit",
                    "artifacts.read",
                    "export.snapshot",
                    "export.sessions",
                    "export.conversations",
                ],
            },
        },
    },
    {
        "name": "dev-fleet",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-dev-fleet",
        "commit": "872e6252088a2bef69fd245e401728a8e781b118",
        "version": "1.1.12",
        "treeSha256": "c4057ddf90b90d4d06b00f78b35a76837e95d6176589e3c6c6fed434180113b1",
        "archiveSha256": "0763eb76f806281d244afb609fd254a6aba2ec9827df9bf87a231328eaeb7104",
        "minAppSdkLevel": 100,
        "legacyNav": {"route": "/dev-fleet", "icon": "Server"},
        # ``adoption_pin.py freeze dev-fleet``: the copy at the parent of the commit
        # that deleted it, its ``agentTools`` and ``hostGrants`` included.
        "deletedCopy": {
            "permissions": {
                "api": [
                    "/apps/dev-fleet/api",
                    "/apps/dev-fleet/api/*",
                    "/api/apps/dev-fleet/pod-token",
                    "/api/apps/dev-fleet/create-release-worktree",
                    "/api/apps/dev-fleet/pod-up",
                    "/api/apps/dev-fleet/pod-restart",
                    "/api/apps/dev-fleet/pod-down",
                    "=/api/apps/dev-fleet/pod-relay",
                    "=/api/gateway/live-target/cutover",
                    "=/api/gateway/live-target",
                    "=/api/gateway/live-target/removal-lease",
                    "=/api/restart",
                    "/api/pods/host-sign-in/*",
                    "=/api/apps",
                ],
                "network": True,
                "terminal": True,
                "pods": True,
            },
            "grants": {
                "api": [
                    "/apps/dev-fleet/api",
                    "/apps/dev-fleet/api/*",
                    "/api/apps/dev-fleet/pod-token",
                    "/api/apps/dev-fleet/create-release-worktree",
                    "/api/apps/dev-fleet/pod-up",
                    "/api/apps/dev-fleet/pod-restart",
                    "/api/apps/dev-fleet/pod-down",
                    "=/api/apps/dev-fleet/pod-relay",
                    "=/api/gateway/live-target/cutover",
                    "=/api/gateway/live-target",
                    "=/api/gateway/live-target/removal-lease",
                    "=/api/restart",
                    "/api/pods/host-sign-in/*",
                    "=/api/apps",
                ],
                "pods": [
                    "pinnedCheckouts",
                    "detachedLifecycle",
                ],
                "agentTools": [
                    "pod_up@399f04141cbd6151c9bf95d3c0b22042520eaf5019e641c0e28696edce9967e8",
                    "pod_restart@cb5cc4398473c43b4644747ff336634b0a3da691654d3005ac597216a6178d6b",
                    "pod_down@1b7f88ebe45258f872233359bf3b0dd97ed74e91a4d2674e56351b05edc820f5",
                    "pod_status@bf06a4ff20e802a28369de30b3d52605e65425b23928963ff38c4e832a04a22a",
                    "pod_ls@7588dea5aaef1ba30bb4e3ead0aac7b6bec7b51776c703b9c4c38239dbd42a66",
                    "pod_api@8be0088ad8191a20a5fe5cd2a2d4ba2a2ec458089872b95af80deee938121e6e",
                    "pod_provision_start@4adb0ebde561cecaa26b044620d9fcdf1bfd189e2485bf08d8eeeaee64ce8d8e",
                    "pod_provision_status@d86f8b56b6a827921e4b3423b13ea22dab983eadcced87ea5c30634c65f43b5a",
                ],
            },
            "agentTools": {
                "namespace": "pod",
                "route": "agent-tools",
                "tools": [
                    {
                        "name": "pod_up",
                        "description": "Boot a Kiro Crew POD -- a complete preview gateway for one git worktree, on its own port with its own data directory -- and get back its base_url, port and checkout. On a host whose sandbox denies this session the systemd user bus, this is the only way to start a pod: a pod is a systemd --user unit, and `kirocrew pod up` in your shell then fails with `Permission denied`. Check with `systemctl --user is-system-running` if you want to know which case you are in; either way this tool works, because the gateway holds the host bus and does the systemd part for you. Use it to test an unfinished change end to end without touching the live gateway. Blocking: it returns once the pod answers its own health check, a few seconds for a worktree that is already built. A worktree with no built dist is REFUSED with the CLI's own remedy in the message -- provisioning (venv + SPA build) is minutes of work and is not reachable from here; run it from the Dev Fleet page or `kirocrew pod provision <wt>`. Create the worktree under `<repo>/.worktrees/<name>`, never under `$KIROCREW_SCRATCH`: a session's scratch is private to it, so Dev Fleet cannot see a worktree there and refuses it. Requires the Dev Fleet app to be enabled. The reply carries no credential: read the pod's API with `pod_api`, and the owner opens a signed-in pod from its Dev Fleet card. Calling pod_up again on a running pod leaves it running. Release the pod with `pod_down` when done -- a pod holds a port and memory until it is stopped. `memory` and `cpu` set the pod's ceilings (default 4G and 200%); on a pod that is already running they are recorded and take effect with `pod_restart` (on Windows, with `pod_down` then `pod_up`).",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "worktree": {
                                    "type": "string",
                                    "description": "The worktree to bring up, named the way `pod_ls` and the Dev Fleet page name it -- its directory basename, e.g. 'kc-wt-10732'. NOT a path and NOT a branch",
                                    "maxLength": 200,
                                },
                                "memory": {
                                    "type": "string",
                                    "description": "Optional memory ceiling for the pod, e.g. '16G' (default 4G, capped at 80% of host RAM). Kept across restarts",
                                    "maxLength": 16,
                                },
                                "cpu": {
                                    "type": "string",
                                    "description": "Optional CPU ceiling, e.g. '800%' for eight cores (default 200%, capped at the host CPU count). Kept across restarts",
                                    "maxLength": 16,
                                },
                                "env": {
                                    "type": "array",
                                    "description": "Optional environment overrides for the pod's gateway, as KEY=VALUE strings, to point it at a test double. Only KIROCREW_KIRO_BIN is accepted: an absolute path to an executable, such as a fake kiro-cli that fails the way you want to see, e.g. ['KIROCREW_KIRO_BIN=/abs/path/fake-kiro-cli']. With it set, a kiro-cli that cannot start no longer stops the pod from booting, so the error shows in the pod's UI. Other keys are refused. Each pod_up replaces the overrides, so a pod_up without env clears them; pod_restart keeps them",
                                    "items": {
                                        "type": "string",
                                        "maxLength": 1100,
                                    },
                                    "maxItems": 4,
                                },
                            },
                            "required": [
                                "worktree",
                            ],
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 210,
                        "result": "text",
                    },
                    {
                        "name": "pod_restart",
                        "description": "Restart a running pod in place and KEEP its data directory: its sessions, config, installed apps and downloaded models survive. Use it to apply a new `memory` / `cpu` ceiling, to pick up a rebuilt worktree, or to revive a pod that crashed. Unlike `pod_down` followed by `pod_up`, nothing is deleted. Works only for a pod that has been started before and not torn down with `pod_down`. Not available on Windows, where it is refused before anything is stopped. Blocking until the pod answers its health check; returns the same handle as `pod_up`, with no credential in it.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "worktree": {
                                    "type": "string",
                                    "description": "The worktree whose pod should be restarted",
                                    "maxLength": 200,
                                },
                                "memory": {
                                    "type": "string",
                                    "description": "Optional memory ceiling for the pod, e.g. '16G' (default 4G, capped at 80% of host RAM). Kept across restarts",
                                    "maxLength": 16,
                                },
                                "cpu": {
                                    "type": "string",
                                    "description": "Optional CPU ceiling, e.g. '800%' for eight cores (default 200%, capped at the host CPU count). Kept across restarts",
                                    "maxLength": 16,
                                },
                            },
                            "required": [
                                "worktree",
                            ],
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 210,
                        "result": "text",
                    },
                    {
                        "name": "pod_down",
                        "description": "Stop a pod and reclaim its isolated data directory. Call this when you are finished with a pod you started: until then it holds its port, its memory and its unit. Same reason as `pod_up` for why this is a tool and not a shell command -- the systemd user bus is not reachable from this session. This DELETES that pod's data directory, which is by design (a pod is disposable) but is not undoable: anything you want to keep must be copied out of the pod first. It does not touch the worktree, its branch, or your commits.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "worktree": {
                                    "type": "string",
                                    "description": "The worktree whose pod should be stopped",
                                    "maxLength": 200,
                                },
                            },
                            "required": [
                                "worktree",
                            ],
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 180,
                        "result": "text",
                    },
                    {
                        "name": "pod_status",
                        "description": "Whether one worktree's pod is up, on which port, and what its health probe answers. Use it to check a pod you started is still serving before driving it, and to tell 'my request failed' apart from 'the pod is not running'. A `health` of 200/401/403 means this pod is up; 0 means nothing answers on that port; -2 means another process answers on that port, so this pod is not up.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "worktree": {
                                    "type": "string",
                                    "description": "The worktree whose pod state you want",
                                    "maxLength": 200,
                                },
                            },
                            "required": [
                                "worktree",
                            ],
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 45,
                        "result": "text",
                    },
                    {
                        "name": "pod_ls",
                        "description": "Every pod currently ACTIVE on this host, with its port and health. Takes no arguments. Read this before starting a pod: it is what tells you a pod you need is already up (start nothing), or that someone else's run owns the port yours would derive. The list is deliberately not filtered to one repository -- a filtered list would hide exactly the pod that explains a refusal.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {},
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 45,
                        "result": "text",
                    },
                    {
                        "name": "pod_api",
                        "description": "Send ONE read (GET or HEAD) to a running pod's own API and get back its status and body. The gateway mints the pod token, spends it on this one request over the pod's private socket, and scrubs it from the reply, so you never hold a token. Use it to read a pod you started with pod_up: GET /api/health, GET /api/kas-login, GET /api/kas-bundle (it confirms a bundle switch), or the endpoint under test. `path` is an /api path, with an optional query; a full URL's host is ignored, the request always goes to this pod. A route that mints, returns or manages a credential, and a read only the pod's owner may make (such as GET /api/config/kirocrew), are refused with nothing sent. Nothing but GET and HEAD is sent from here: a write is the owner's own `kirocrew pod api <worktree> PATCH ... --allow-write` in their terminal. The pod must be running from this worktree's checkout. Every call is recorded in the Security Event Log. The reply body is cut at 50,000 characters. Requires the Dev Fleet app to be enabled and its pod access approved.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "worktree": {
                                    "type": "string",
                                    "description": "The worktree whose pod to call, as pod_ls names it",
                                    "maxLength": 200,
                                },
                                "method": {
                                    "type": "string",
                                    "description": "The HTTP method: GET or HEAD",
                                    "enum": [
                                        "GET",
                                        "HEAD",
                                    ],
                                },
                                "path": {
                                    "type": "string",
                                    "description": "The /api path to read, e.g. '/api/health' or '/api/kas-bundle'. Never put a token in it",
                                    "maxLength": 2048,
                                },
                            },
                            "required": [
                                "worktree",
                                "method",
                                "path",
                            ],
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 60,
                        "result": "text",
                    },
                    {
                        "name": "pod_provision_start",
                        "description": "Start provisioning a worktree so pod_up can boot it: build its .venv and its SPA dist, the same run as the Dev Fleet page's Provision button. Returns at once with a run_id; the build itself takes minutes, so follow it with pod_provision_status and call pod_up once it reports done. A run already in flight for this worktree is refused and its run_id named. The build runs the worktree's own pip and npm steps inside a strict sandbox. Requires the Dev Fleet app to be enabled.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "worktree": {
                                    "type": "string",
                                    "description": "The worktree to provision, as pod_ls and the Dev Fleet page name it",
                                    "maxLength": 200,
                                },
                            },
                            "required": [
                                "worktree",
                            ],
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 60,
                        "result": "text",
                    },
                    {
                        "name": "pod_provision_status",
                        "description": "Whether a provision run started with pod_provision_start is still running, how it ended (exit code 0 is success), and its last 40 lines of output. Only a run this gateway started for that worktree answers.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "worktree": {
                                    "type": "string",
                                    "description": "The worktree the run provisions",
                                    "maxLength": 200,
                                },
                                "run_id": {
                                    "type": "string",
                                    "description": "The run_id pod_provision_start returned",
                                    "maxLength": 64,
                                },
                            },
                            "required": [
                                "worktree",
                                "run_id",
                            ],
                        },
                        "maxResultChars": 60000,
                        "timeoutSeconds": 30,
                        "result": "text",
                    },
                ],
            },
            "hostGrants": {
                "app": "dev-fleet",
                "build_rlimit": True,
                "backend_env_names": [
                    "KIROCREW_DEVFLEET_REPO",
                ],
                "backend_env_prefixes": [
                    "KIROCREW_DEVFLEET_BIN_",
                ],
                "config_top_keys": [
                    "dev_fleet",
                ],
                "strict_internal_paths": [
                    "/api/apps/dev-fleet/pod/up",
                    "/api/apps/dev-fleet/pod/restart",
                    "/api/apps/dev-fleet/pod/down",
                    "/api/apps/dev-fleet/pod/status",
                    "/api/apps/dev-fleet/pod/list",
                ],
                "relay_credential_paths": [
                    "/api/apps/dev-fleet/pod-token",
                    "/apps/dev-fleet/api/pod/token",
                ],
                "owner_held_api_entries": [
                    "=/api/apps/dev-fleet/pod-relay",
                ],
            },
        },
    },
    {
        "name": "meetings",
        "repository": "https://github.com/KiroCrewCaptain/kirocrew-app-meetings",
        "commit": "411b349288628e1951b7ac94a508138256d24014",
        "version": "0.1.8",
        "treeSha256": "cfb3523b8a39b6d508e35a535b056c4685b6dcc341a8675e0f6038a26c91eee2",
        "archiveSha256": "b60e8d329b8fa68490f3ae639b5342b4a6f819b9746e870d73dc4726cfcb92a6",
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
        "commit": "421fbc0d867b9fa5194515244b4fea4a7a11b96e",
        "version": "1.0.7",
        "treeSha256": "4066147a349dc6aeb4200ad5188c29f3fa39bca2add7fdb9ba09ff59b3b8cfef",
        "archiveSha256": "d6ba6b2320163b2bf2fe2d8a91cb8b276462708a03a9e5d8e2c4a8d4be638917",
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
        "commit": "5d2549f53c53d22ba49952523d5515566bb27fce",
        "version": "0.9.10",
        "treeSha256": "a8ab7af910fa8183568cd22e69ad1b4fcc1ab77fba8660d3d00317f80a95d3ed",
        "archiveSha256": "8d31f1185b0490c89c207bf69167542c8225bbdb3883a90eef3bc65158952077",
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
        "commit": "e664312cdb694dc03961f5f588df66a61d75fb14",
        "version": "1.1.0",
        "treeSha256": "5e298051c67dcf59fc9ae8ffeffd25879e94eba62de708a78dd3c51f6dda2409",
        "archiveSha256": "6a53da83f18551ead00f4da11d0266365e5b5609806a34dba20f7c22e18fc135",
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
        "commit": "756dee3a42de14b62830dbcf9d26acba0d6648f9",
        "version": "0.2.10",
        "treeSha256": "3c8c07684280c945eb2512c0b85c5a4162d3516392ce38c2f3733cfd68697030",
        "archiveSha256": "971e5905997bae6902e44e3378bd37cd8527fe0caed4f3c03dc871a48c86d83e",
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
        "commit": "3ad1470d18a22cff2eb8a99834c279936bc9bdab",
        "version": "1.1.0",
        "treeSha256": "5fd06eb99bca9d20aae3eb85c0c678e5eb06344794f6a9b00b8e8e8a5ea08984",
        "archiveSha256": "e4ada5f331978cf2bdfc1fb903244d4d22534cf42d91dd88ed20baa19ea8b70e",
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
        "commit": "1dc287a2c27f1a9d46b8629012f6b8bd47d868d3",
        "version": "0.1.4",
        "treeSha256": "d2ec63ede166f49e1bc55f9c10a80446d4d3e61561c4cdcf583e96112ade860f",
        "archiveSha256": "0967d4ecda8a29e8e31ca8606a2debae648b7d41b7b2ce410b2214d37235792c",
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

# Each row's `disclosure`, as `adoption_pin.py compute` printed it: what the store's
# trust card shows when a catalog row takes that pin.
SHIPPED_DISCLOSURES = {
    "auto-improvement": {
        "permissions": {
            "members": True,
            "unattended": True,
            "pullRequests": True,
            "api": [
                "/api/apps/auto-improvement",
                "/api/apps/auto-improvement/*",
                "/api/chat",
                "/api/chat/slots/*",
                "/api/chat/folders",
                "/api/source/pull-request",
            ],
        }
    },
    "dev-fleet": {
        "permissions": {
            "pods": True,
            "api": [
                "/apps/dev-fleet/api",
                "/apps/dev-fleet/api/*",
                "/api/apps/dev-fleet/pod-token",
                "/api/apps/dev-fleet/create-release-worktree",
                "/api/apps/dev-fleet/pod-up",
                "/api/apps/dev-fleet/pod-restart",
                "/api/apps/dev-fleet/pod-down",
                "=/api/apps/dev-fleet/pod-relay",
                "=/api/gateway/live-target/cutover",
                "=/api/gateway/live-target",
                "=/api/gateway/live-target/removal-lease",
                "=/api/restart",
                "/api/pods/host-sign-in/*",
                "=/api/apps",
            ],
        },
        "agentTools": {
            "tools": [
                {
                    "name": "pod_up",
                    "description": "Boot a Kiro Crew POD -- a complete preview gateway for one git worktree, on its own port with its own data directory -- and get back its base_url, port and checkout. On a host whose sandbox denies this session the systemd user bus, this is the only way to start a pod: a pod is a systemd --user unit, and `kirocrew pod up` in your shell then fails with `Permission denied`. Check with `systemctl --user is-system-running` if you want to know which case you are in; either way this tool works, because the gateway holds the host bus and does the systemd part for you. Use it to test an unfinished change end to end without touching the live gateway. Blocking: it returns once the pod answers its own health check, a few seconds for a worktree that is already built. A worktree with no built dist is REFUSED with the CLI's own remedy in the message -- provisioning (venv + SPA build) is minutes of work and is not reachable from here; run it from the Dev Fleet page or `kirocrew pod provision <wt>`. Create the worktree under `<repo>/.worktrees/<name>`, never under `$KIROCREW_SCRATCH`: a session's scratch is private to it, so Dev Fleet cannot see a worktree there and refuses it. Requires the Dev Fleet app to be enabled. The reply carries no credential: read the pod's API with `pod_api`, and the owner opens a signed-in pod from its Dev Fleet card. Calling pod_up again on a running pod leaves it running. Release the pod with `pod_down` when done -- a pod holds a port and memory until it is stopped. `memory` and `cpu` set the pod's ceilings (default 4G and 200%); on a pod that is already running they are recorded and take effect with `pod_restart` (on Windows, with `pod_down` then `pod_up`).",
                    "entry": "pod_up@399f04141cbd6151c9bf95d3c0b22042520eaf5019e641c0e28696edce9967e8",
                },
                {
                    "name": "pod_restart",
                    "description": "Restart a running pod in place and KEEP its data directory: its sessions, config, installed apps and downloaded models survive. Use it to apply a new `memory` / `cpu` ceiling, to pick up a rebuilt worktree, or to revive a pod that crashed. Unlike `pod_down` followed by `pod_up`, nothing is deleted. Works only for a pod that has been started before and not torn down with `pod_down`. Not available on Windows, where it is refused before anything is stopped. Blocking until the pod answers its health check; returns the same handle as `pod_up`, with no credential in it.",
                    "entry": "pod_restart@cb5cc4398473c43b4644747ff336634b0a3da691654d3005ac597216a6178d6b",
                },
                {
                    "name": "pod_down",
                    "description": "Stop a pod and reclaim its isolated data directory. Call this when you are finished with a pod you started: until then it holds its port, its memory and its unit. Same reason as `pod_up` for why this is a tool and not a shell command -- the systemd user bus is not reachable from this session. This DELETES that pod's data directory, which is by design (a pod is disposable) but is not undoable: anything you want to keep must be copied out of the pod first. It does not touch the worktree, its branch, or your commits.",
                    "entry": "pod_down@1b7f88ebe45258f872233359bf3b0dd97ed74e91a4d2674e56351b05edc820f5",
                },
                {
                    "name": "pod_status",
                    "description": "Whether one worktree's pod is up, on which port, and what its health probe answers. Use it to check a pod you started is still serving before driving it, and to tell 'my request failed' apart from 'the pod is not running'. A `health` of 200/401/403 means this pod is up; 0 means nothing answers on that port; -2 means another process answers on that port, so this pod is not up.",
                    "entry": "pod_status@bf06a4ff20e802a28369de30b3d52605e65425b23928963ff38c4e832a04a22a",
                },
                {
                    "name": "pod_ls",
                    "description": "Every pod currently ACTIVE on this host, with its port and health. Takes no arguments. Read this before starting a pod: it is what tells you a pod you need is already up (start nothing), or that someone else's run owns the port yours would derive. The list is deliberately not filtered to one repository -- a filtered list would hide exactly the pod that explains a refusal.",
                    "entry": "pod_ls@7588dea5aaef1ba30bb4e3ead0aac7b6bec7b51776c703b9c4c38239dbd42a66",
                },
                {
                    "name": "pod_api",
                    "description": 'Send ONE request to a running pod\'s own API and get back its status and body. The gateway mints the pod token, spends it on this one request over the pod\'s private socket, and scrubs it from the reply, so you never hold a token. Use it on a pod you started with pod_up. Reads: GET /api/health, GET /api/kas-login, GET /api/kas-bundle (it confirms a bundle switch), or the endpoint under test. Writes (POST, PUT, PATCH, DELETE, with a JSON `body`) drive the pod\'s chats as its owner, so do them yourself and never ask the owner to click: POST /api/chat/yolo-scope {"scope": "gateway"} turns on YOLO, POST /api/chat/mode {"mode": "trust"} turns on Trust, POST /api/chat {"message": ..., "slot": ...} sends a message (only those two fields; a new slot key opens the chat). Any other write or field (an approval answer, a stop, a config field, a file, a skill, an import) is refused: it stays the owner\'s `kirocrew pod api <worktree> PATCH ... --allow-write`. `path` is an /api path, with an optional query; a full URL\'s host is ignored, the request always goes to this pod. A route that mints, returns or manages a credential (a token, a sign-in link, an invite, a secret, a terminal, a cron job, an MCP server, hook or agent definition), and a read only the pod\'s owner may make (such as GET /api/config/kirocrew), are refused with nothing sent. The pod must be running from this worktree\'s checkout. Every call is recorded in the Security Event Log. The reply body is cut at 50,000 characters. Requires the Dev Fleet app to be enabled and its pod access approved.',
                    "entry": "pod_api@ed8bfefeaeb081b3b12d1b4cd80cc4d172029bb60abe444e1ac49a322acd482c",
                },
                {
                    "name": "pod_provision_start",
                    "description": "Start provisioning a worktree so pod_up can boot it: build its .venv and its SPA dist, the same run as the Dev Fleet page's Provision button. Returns at once with a run_id; the build itself takes minutes, so follow it with pod_provision_status and call pod_up once it reports done. A run already in flight for this worktree is refused and its run_id named. The build runs the worktree's own pip and npm steps inside a strict sandbox. Requires the Dev Fleet app to be enabled.",
                    "entry": "pod_provision_start@4adb0ebde561cecaa26b044620d9fcdf1bfd189e2485bf08d8eeeaee64ce8d8e",
                },
                {
                    "name": "pod_provision_status",
                    "description": "Whether a provision run started with pod_provision_start is still running, how it ended (exit code 0 is success), and its last 40 lines of output. Only a run this gateway started for that worktree answers.",
                    "entry": "pod_provision_status@d86f8b56b6a827921e4b3423b13ea22dab983eadcced87ea5c30634c65f43b5a",
                },
            ]
        },
    },
    "file-explorer": {"permissions": {"api": ["/apps/file-explorer/api"]}},
    "pptx-maker": {"permissions": {"api": ["/api/apps/pptx-maker", "/api/apps/pptx-maker/*"]}},
    "personal-shopper": {
        "permissions": {"api": ["/api/apps/personal-shopper", "/api/apps/personal-shopper/*"]}
    },
    "design-tweak": {
        "permissions": {
            "api": [
                "/apps/design-tweak/api",
                "/apps/design-tweak/api/*",
                "=/api/chat",
                "/api/chat/slots",
            ]
        },
        "agentTools": {
            "tools": [
                {
                    "name": "design_tweak_update_thread",
                    "description": "Report progress on one Design Tweak comment thread, so its dot in the live preview updates as you apply the batched edits. This is the ONLY way an agent session can update a thread: the raw `POST /thread` the skill once documented needs a dashboard credential the session does not hold (the credential-exfil safety floor blocks minting one), so it 403s and the dots never change. The MCP server process holds the credential and you never see one. Pass `request_id` (the request's id) and usually `comment_id` (the `cid` of the specific comment you are working) so the note lands on that comment's bubble; omit `comment_id` only for a note that spans the whole batch. Post a short `text` note when you start a comment and at each meaningful step; when that comment is finished, send `status='done'` so its dot turns green. `status` accepts only `done` — the tool reports forward progress and exposes no destructive thread action (it cannot clear or dismiss a request). `text` or `status` is required. Never write the request file yourself; progress is reported ONLY through this tool.",
                    "entry": "design_tweak_update_thread@5a64bf635d64aaf9be38dfdc57baa31afc36ccdc21f5adbd613291a7bfd28b3e",
                }
            ]
        },
    },
    "spec-builder": {
        "permissions": {
            "chatSlots": True,
            "api": [
                "/api/apps/spec-builder",
                "/api/apps/spec-builder/*",
                "/api/chat",
                "/api/chat/*",
                "=/api/models",
                "=/api/recent-projects",
            ],
        }
    },
    "md-notebook": {"permissions": {"api": ["/apps/md-notebook/api", "/api/knowledge"]}},
    "code-review-sage": {
        "permissions": {
            "unattended": True,
            "chatLaunch": {
                "keyPrefix": "sage-followup-",
                "agents": ["code-review-sage-reviewer", "kirocrew"],
                "folder": "Sage Review",
                "memoryModes": ["persistent"],
            },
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
            "api": [
                "/api/apps/code-review-sage",
                "/api/apps/code-review-sage/*",
                "/api/source/pull-request",
                "=/api/artifacts",
            ],
        }
    },
    "ops-mission-control": {
        "permissions": {
            "webhookSource": True,
            "slack": True,
            "api": [
                "/api/apps/ops-mission-control",
                "/api/apps/ops-mission-control/*",
                "/api/chat",
                "/api/chat/*",
                "/api/approvals",
                "/api/approvals/*",
            ],
        },
        "agentTools": {
            "tools": [
                {
                    "name": "ops_mission_control_api",
                    "description": "Call the Ops Mission Control app's HTTP API with the gateway's own credential. This is the ONLY way an agent session reaches that API: raw HTTP has no credential and is refused with 403, and no CLI or environment variable provides one. Use it for every call an ops-mission-control SOP asks for — reading state/signals/incidents/rotation/ledger, claiming and transitioning incidents, arming the rotation, posting ledger entries. Paths are rooted at the app base (pass '/state', not the full URL) and only the SOP surface is reachable: provider configuration, settings, webhook ingest and the human proposal-decision routes are deliberately not callable from here.",
                    "entry": "ops_mission_control_api@f9ca1fe718864cb1c9edc263002b47823add681f2c819b806eff25b82380ab8c",
                }
            ]
        },
    },
    "mochi": {
        "permissions": {
            "mcpInventory": True,
            "desktopCapabilities": ["screenCapture", "localFiles", "gatewayChoice"],
            "api": ["/api/apps/mochi", "/api/apps/mochi/*"],
        }
    },
    "design-critique": {
        "permissions": {
            "hiddenSessions": True,
            "api": [
                "/api/chat",
                "/api/chat/slots",
                "/api/upload/file",
                "/api/file-raw",
                "/api/status",
                "/api/apps/design-critique",
                "/api/apps/design-critique/*",
            ],
        }
    },
    "issue-radar": {
        "permissions": {
            "workerAutoApprove": True,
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
            "api": ["/api/apps/issue-radar", "/api/apps/issue-radar/*", "=/api/usage/turns"],
        },
        "agentTools": {
            "tools": [
                {
                    "name": "issue_radar_record_investigation",
                    "description": "Record your conclusion on an Issue Radar investigation, so the verdict and summary appear on the issue's card instead of living only in this chat. Call this when you finish investigating an issue or PR opened via Issue Radar's Investigate button — the seed prompt names the owner, repo and number to pass back. Do NOT call it from a Review session: that prompt asks for a draft and forbids recording anything. This is the ONLY way to persist findings: a raw HTTP PUT to the same endpoint has no credential and is refused with 403. Local triage state only — nothing is written to GitHub or GitLab. Pass provider, host and kind with owner, repo and number: together they pick which record is written. Within one investigation run a write merges into the existing record, so a partial update is fine; the first findings written after the item's session changed (e.g. Start over) replace the previous run's findings.",
                    "entry": "issue_radar_record_investigation@81390e3076114b1fa64a49de85fc58a927cf1af0d1e6eacea5016f8dfbbf8c70",
                },
                {
                    "name": "issue_radar_crew_read",
                    "description": "Read your Issue Radar crew's ledger: the crew record, the repo's protocol settings, and every work item that is not finished — each with its phase, its `next` step, what was already tried and rejected, its worktree, branch, PR and last CI reading. Takes no arguments: the crew is resolved from this session, so you cannot read another crew's ledger. It also returns `skipped_numbers` and `recent_skips` — the SHARED skip index for this repository, written by every crew on it, not just you. CHECK an issue against `skipped_numbers` BEFORE you investigate it: a number in that list has already been passed on and re-investigating it is wasted work that every crew would repeat. `recent_skips` says why the recent passes happened. Your per-turn nudge already carries a snapshot, so call this for the two cases a snapshot cannot cover: a turn long enough that the snapshot has gone stale, and a resume after compaction or a gateway restart where you must re-establish what you were doing before writing anything. A ledger too large for one answer leaves out its oldest entries, least needed first (finished items, progress lines, skip reasons, answers, then unfinished items), and `omitted` counts them; `skipped_numbers` is never trimmed. This is the ONLY read path: a raw HTTP GET to the same endpoint has no credential and is refused with 403.",
                    "entry": "issue_radar_crew_read@2f3f1cfbcf3cdae9567725668c62268f6334c8212f51b66fe4b8e0bfcbf852dc",
                },
                {
                    "name": "issue_radar_crew_record",
                    "description": "Record one step of Issue Radar crew work: it updates the work item AND appends one progress line, in a single call. There is deliberately no separate 'append event' tool — a phase must never move without a logged reason — so `event` and `event_kind` are REQUIRED whenever you pass `phase`. The ledger is your memory, not your report: write what a cold resume needs (`next` as an intent — 'add the Windows branch to _safe_chmod, the test already fails' — plus worktree, branch, base_sha, and any approach you tried and rejected). Fields you omit are left as an earlier write stored them, so a partial update is fine and is never a way to erase state. Setting `phase` to `skipped` also writes this repository's SHARED skip index, so every other crew sees the pass and none of them re-investigates the issue — pass `skip_scope` to say what kind of pass it was (architecture, new-feature, needs-design, needs-decision, needs-investigation, duplicate, already-fixed, not-reproducible, wrong-root-cause, breaking-change, gate-config, other) and put the real explanation in `why`, which is what the next crew reads. The crew and repo come from this session, not from arguments. To record that you checked the queue and took NOTHING, send `event_kind: sweep` with NO `number` — never invent an issue number for a cycle you did no work in. That writes one crew-level line and no work item, so it also takes none of the work-item fields. WARNING — `event` BECOMES PUBLIC: it is rendered into your claim comment on the forge as well as on your crew page. `why` is not posted to the forge, but it shows on your crew page and, for a skip, in the skip index every crew on this repo reads. Never put an absolute path, a host name or anything else about the machine you run on in either; worktree paths belong in `worktree`, which stays local. This is the ONLY write path: a raw HTTP PUT to the same endpoint has no credential and is refused with 403.",
                    "entry": "issue_radar_crew_record@aaec88986d429fe83e7762e5e1d054b26ddbc07c76db59954881a57a6245619f",
                },
            ]
        },
    },
    "auto-research": {
        "permissions": {
            "workerAutoApprove": True,
            "chatSlots": True,
            "workflows": ["research"],
            "api": ["/api/apps/auto-research", "=/api/knowledge/ingest", "=/api/artifacts"],
        }
    },
    "meetings": {
        "permissions": {"api": ["/api/apps/meetings", "/api/apps/meetings/*", "/api/ws/stt"]}
    },
    "agent-worlds": {
        "permissions": {
            "api": [
                "=/api/chat",
                "/api/chat/slots",
                "/api/approvals",
                "=/api/crons",
                "=/api/spawn",
                "=/api/config/default-agent",
                "=/api/dashboard/config",
            ]
        }
    },
    "crew-companion": {
        "permissions": {"api": ["/api/apps/crew-companion", "/api/apps/crew-companion/*"]}
    },
}
for _row in SHIPPED_PINS:
    if _row["name"] in SHIPPED_DISCLOSURES:
        _row["disclosure"] = SHIPPED_DISCLOSURES[_row["name"]]
