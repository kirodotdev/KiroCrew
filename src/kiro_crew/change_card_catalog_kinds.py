"""The change-card kinds an agent may propose: their ids, constants and parameter fields.

The kind ids, the risk and limit constants, the :data:`KINDS` table that declares each
kind's parameters, :func:`list_kinds`, and the per-field cleaners the parameter checks
and the kind modules share (``_fail``, ``_only``, ``_clean_str`` and the rest). A new
kind goes here; a new check on a kind's parameters goes to
:mod:`kiro_crew.change_card_catalog_params`.

Served through :mod:`kiro_crew.change_card_catalog`, which callers import and tests
patch; its mirror (:mod:`kiro_crew._facade_mirror`) carries such a patch to this
module, and this module never imports it.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

from kiro_crew import change_card_app_kinds as _app_kinds
from kiro_crew import change_card_hook as _hook_kind
from kiro_crew import change_card_mcp_server as _mcp_server_kind
from kiro_crew import change_card_memory as _memory_kind
from kiro_crew import change_card_memory_send as _memory_send_kind
from kiro_crew import change_card_owner_kinds as _owner_kinds
from kiro_crew import change_card_project_mcp as _project_mcp_kind
from kiro_crew import change_card_restart as _restart_kind
from kiro_crew import change_card_skill_kinds as _skill_kinds
from kiro_crew import member_goals as _goals
from kiro_crew.acp_backends import CHAT_RUNTIME_SHARING_HARNESSES
from kiro_crew.config.sections import (
    FEATURE_PREVIEW_FLAGS,
    MAX_PER_CREATOR_MAX,
    MAX_PER_CREATOR_MIN,
    TASK_KINDS,
)
from kiro_crew.config.sections_computer_use import DESKTOP_AGENT_START_MODES

KIND_SETTING_CHANGE = "setting.change"
KIND_SCHEDULE_CREATE = "schedule.create"
KIND_SCHEDULE_UPDATE = "schedule.update"
KIND_CREWMATE_CREATE = "crewmate.create"
KIND_CREWMATE_UPDATE = "crewmate.update"
KIND_CREWMATE_CAPABILITIES = "crewmate.capabilities"
KIND_CREWMATE_GOAL = "crewmate.goal"
KIND_CREWMATE_KEY_RESULTS = "crewmate.key_results"
KIND_CREWMATE_CHECK_INS = "crewmate.check_ins"
#: A crewmate's one offer to write its own Dashboard page (``change_card_dashboard_page``).
KIND_CREWMATE_DASHBOARD_PAGE = "crewmate.dashboard_page"
#: A bot's own batch of memory deletes and edits (:mod:`kiro_crew.change_card_memory`).
KIND_CREWMATE_MEMORY = _memory_kind.KIND_CREWMATE_MEMORY
#: A set of this chat's memories proposed for another bot (:mod:`kiro_crew.change_card_memory_send`).
KIND_MEMORY_SEND = _memory_send_kind.KIND_MEMORY_SEND
KIND_TEMPLATE_UPDATE = "template.update"
#: One MCP server added to an agent template's additions record
#: (:mod:`kiro_crew.template_mcp_additions`), raised only by ``request_server``.
KIND_TEMPLATE_MCP_SERVER = "template.mcp_server"
KIND_MCP_INSTALL = "mcp.install"
KIND_MCP_ADD_CUSTOM = "mcp.add_custom"
KIND_MCP_TOGGLE = "mcp.toggle"
#: Add, change or remove one server on the MCP page (:mod:`kiro_crew.change_card_mcp_server`),
#: raised only by ``request_server``.
KIND_MCP_SERVER = _mcp_server_kind.KIND_MCP_SERVER
#: Create one PreToolUse hook the agent proposed (:mod:`kiro_crew.change_card_hook`),
#: raised only by ``propose_hook``.
KIND_HOOK_CREATE = _hook_kind.KIND_HOOK_CREATE
#: Start one server of a folder's own MCP file (:mod:`kiro_crew.change_card_project_mcp`).
KIND_PROJECT_MCP_SERVER = _project_mcp_kind.KIND_PROJECT_MCP_SERVER
#: Write settings that need a restart, then restart (:mod:`kiro_crew.change_card_restart`).
KIND_RESTART_GATEWAY = _restart_kind.KIND_RESTART_GATEWAY
#: Owner action cards, all in :mod:`kiro_crew.change_card_owner_kinds`.
KIND_OWNER_ACTION = _owner_kinds.KIND_OWNER_ACTION
KIND_OWNER_ACTION_GRANT = _owner_kinds.KIND_GRANT
KIND_OWNER_ACTION_REVOKE = _owner_kinds.KIND_REVOKE
#: App cards, all in :mod:`kiro_crew.change_card_app_kinds`.
APP_KINDS = _app_kinds.KINDS
#: Skill install and removal, and a plugin imported as an app, all in
#: :mod:`kiro_crew.change_card_skill_kinds`.
SKILL_KINDS = _skill_kinds.KINDS
KIND_SKILL_INSTALL = _skill_kinds.KIND_SKILL_INSTALL
KIND_SKILL_REMOVE = _skill_kinds.KIND_SKILL_REMOVE
KIND_PLUGIN_IMPORT = _skill_kinds.KIND_PLUGIN_IMPORT
KIND_CONNECTION_CONNECT = "connection.connect"
KIND_SECRET_SAVE = "secret.save"
KIND_TRUST_APP = "trust.app"
KIND_DENIED_COMMAND = "denied_command"
KIND_FOLDER_STEERING = "folder.steering"
#: Save a Python workflow script into the global workflow library, or append a
#: revision to a saved one. The card's Apply is the owner's own call to the
#: Workflows tab's routes, so nothing reaches ``workflow_library/`` until the
#: owner presses it; a crewmate never proposes one (``handlers.change_cards``).
KIND_WORKFLOW_SAVE = "workflow.save"
KIND_WORKFLOW_UPDATE = "workflow.update"
WORKFLOW_KINDS = frozenset({KIND_WORKFLOW_SAVE, KIND_WORKFLOW_UPDATE})
#: One crewmate from a ``.crewmate`` file
#: (``docs/request-for-change/rfc-crewmate-share.md``). The owner raises it from
#: the crewmate dropdown (``POST /api/members/import``); an agent never can, so
#: :func:`list_kinds` leaves it out.
KIND_CREWMATE_IMPORT = "crewmate.import"
#: The kinds whose apply step 0 creates a crewmate, so they share its evidence,
#: its identity-checked Undo (delete that crewmate) and its state reads.
CREWMATE_CREATING_KINDS = (KIND_CREWMATE_CREATE, KIND_CREWMATE_IMPORT)
APP_ONLY_KINDS = frozenset({KIND_CREWMATE_IMPORT})
#: Kinds only a crewmate raises about itself (``member_self.SELF_PROPOSALS``), never
#: through ``propose_change``: :func:`list_kinds` leaves them out.
SELF_ONLY_KINDS = frozenset({KIND_CREWMATE_DASHBOARD_PAGE, KIND_CREWMATE_MEMORY})
#: Kinds whose parameters the GATEWAY resolves (a server entry it built from its own
#: loaded servers or the official registry plan), so an agent never names them
#: through ``propose_change``: a caller-supplied entry would be a launch line the
#: agent wrote. Raised only by ``POST /api/cards/agent/request-server``;
#: :func:`list_kinds` leaves them out. ``mcp.server`` and ``mcp.add_custom`` are here
#: for the same refusal: an agent asks to change an MCP registry only through
#: ``request_server``, which raises ``mcp.server``; ``mcp.add_custom`` cards already
#: raised still render and apply.
#: ``mcp.project_server`` is raised by the chat at session start, never by an agent,
#: and ``restart.gateway`` by a setting change that needs a restart.
GATEWAY_RESOLVED_KINDS = frozenset(
    {
        KIND_TEMPLATE_MCP_SERVER,
        KIND_MCP_SERVER,
        KIND_MCP_ADD_CUSTOM,
        KIND_PROJECT_MCP_SERVER,
        KIND_RESTART_GATEWAY,
        *_owner_kinds.GATEWAY_ONLY,
        # The scope it offers is the gateway's, from the asking chat.
        KIND_HOOK_CREATE,
    }
)
#: Where a ``template.mcp_server`` entry came from (``mate_capability_catalog``'s sources).
TEMPLATE_SERVER_SOURCES = ("gateway", "registry")
#: The ``.crewmate`` ``formatVersion`` values this version reads. Any added
#: field bumps the version, so a newer file is refused rather than guessed at.
CREWMATE_FORMAT_VERSIONS = (1,)
#: The parts a ``crewmate.import`` card names as left out, as codes the
#: dashboard words: the bundle carried them and this version does not write them.
NOT_IMPORTED_CODES = ("crons", "keyResults", "avatar", "model", "dashboardTemplate")

#: The steps of a ``crewmate.create`` apply: the crewmate (0), its first goal
#: in its goal record (1), and its optional work schedule (2).
CREWMATE_CREATE_GOAL_STEP = 1
CREWMATE_CREATE_SCHEDULE_STEP = 2

LIST_OP_ADD = "add"
LIST_OP_REMOVE = "remove"
_LIST_OPS = (LIST_OP_ADD, LIST_OP_REMOVE)
_LIST_ITEM_MAX = 200

RISK_NORMAL = "normal"
RISK_TIGHTEN = "tighten"
RISK_WIDEN = "widen"
RISK_CODE_EXEC = "code_exec"

OP_APPLY = "apply"
OP_UNDO = "undo"

#: The crewmate template a proposed crewmate is built from: the one the
#: Crewmates page's New crewmate card builds from (``NewCrewmateDialog.tsx``
#: ``DEFAULT_CREWMATE_TEMPLATE``).
#:
#: Deliberately still "kirocrew", not the mate conductor
#: (``kirocrew-mate-conductor``, rfc-mate-owned-agent-config.md migration step
#: 1): this constant is user-visible (the dialog's "Built from" dropdown label
#: and the API payload it sends), and a label/UI change is its own design
#: decision, out of scope for step 1's pure sourcing move. The mate conductor
#: is wired in only where nothing displays its name --
#: ``first_crewmate._ORDINARY_TEMPLATE``.
DEFAULT_CREWMATE_TEMPLATE = "kirocrew"

REASON_MAX_CHARS = 500
_NAME_MAX = 128
_TEXT_MAX = 4000
_CREWMATE_NAME_MAX = 24
_CREWMATE_GOAL_MAX = 200
_CREWMATE_DESCRIPTION_MAX = 1000
#: A crewmate's goals and key results: the record's own bounds, so a
#: validated card never fails on apply and the record accepts nothing a card
#: could not propose.
_LONG_TERM_GOAL_MAX = _goals.LONG_TERM_MAX_CHARS
_KR_TEXT_MAX = _goals.KR_TEXT_MAX_CHARS
_KR_VALUE_MAX = _goals.KR_VALUE_MAX_CHARS
_PATTERN_MAX = 500
_MAX_CUSTOM_SERVERS = 8
_MAX_LIST_ITEMS = 300
_MAX_CAPABILITY_OPS = 100
_PARAMS_MAX_BYTES = 32 * 1024
#: The folder route's per-entry bound (``chat_folders.MAX_FOLDER_STEERING_DIR_LEN``),
#: so a canonical path the route accepts is one a stored card keeps.
FOLDER_STEERING_DIR_MAX = 4096
#: Largest workflow script a card carries, measured as JSON-encoded text (what the
#: card store counts: a quote or a line break takes two bytes, a non-ASCII character
#: six). The card keeps the script three times (its params, its Apply body and the
#: row that shows it) plus, for an update, a diff bounded the same way, all inside
#: one record (``change_cards_records.CARD_RECORD_MAX``, 64 KiB); a larger script
#: is saved from the Workflows tab instead.
WORKFLOW_SOURCE_MAX = 10_000
#: The slash-command form the library keeps (``workflows.library._slugify``): words
#: of ``[a-z0-9]`` joined by single hyphens. Any other spelling would be saved
#: under a different command than the card shows.
_WORKFLOW_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
#: Characters ``str.splitlines`` and a browser read as a line end but Python's
#: compiler does not: a script carrying one would show its next line as code
#: while running it as part of a comment or string, or the other way round.
_WORKFLOW_HIDDEN_BREAKS = frozenset("\u2028\u2029\u0085")
#: The ``template.update`` fields that hold a list, replaced whole, and so the ones
#: its ``clear`` may name.
_TEMPLATE_LIST_FIELDS = ("tools", "allowedTools", "skills")

#: The grammars the real routes enforce, so a card is never stricter than the
#: Settings page: a template name (``validation.TEMPLATE_NAME_RE``) and an app
#: grant name (``apps.execution.APP_NAME_RE``). Crewmate names follow
#: ``members.validate_member_name`` (free text, any script); stored-credential
#: names follow ``POST /api/secrets`` (any non-empty text). A config path segment
#: after the first also takes a capital and ``-``, so one may name a Bot
#: (``validation._AGENT_NAME_RE``) or an app (``apps.<name>.model``).
_TEMPLATE_NAME_RE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,61}[A-Za-z0-9]|[A-Za-z0-9])$")
_APP_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_MCP_NAME_RE = re.compile(r"^[@a-zA-Z0-9][@a-zA-Z0-9/_.:-]*$")
_CONFIG_PATH_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[A-Za-z0-9_-]+)+$")
_SETTING_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_CRON_EXPR_RE = re.compile(r"^[0-9*/,\- A-Za-z?#LW]{1,100}$")

#: The two previews that let an app act on the owner's approval. Every other one is in
#: ``_CANNOT_WIDEN_SETTINGS``.
_APP_ACCESS_PREVIEWS = ("app_browser_sdk", "installed_app_crew_api")

#: Settings whose change can widen what the agent may do without asking. Each
#: entry orders the values from tightest to widest, so a move toward the end is
#: ``widen`` and a move toward the start is ``tighten``.
_SETTING_ORDER: dict[str, tuple[Any, ...]] = {
    "agent.approval_mode": ("interactive", "auto"),
    "agent.sandbox": ("strict", "auto", "off"),
    "agent.yolo_duration": ("30m", "1h", "6h", "12h", "24h", "until_shutdown"),
    "agent.sandbox_allow_no_isolation": (False, True),
    # On, an agent that mounts the kirocrew-dashboard server may open, read,
    # message, stop and close the person's other sessions.
    "agent.session_control": (False, True),
    # On, an app may use what the owner approved on its page: the browser verbs, and a
    # Crew API grant with its scopes. The approval itself stays the owner's own click.
    **{f"dashboard.feature_previews.{_name}": (False, True) for _name in _APP_ACCESS_PREVIEWS},
    # ``on`` installs new versions of installed apps without a click. Only from
    # the repository each app is already trusted for and never with an added
    # permission, but it is still code that starts running unasked, so a card
    # moving toward ``on`` says it widens.
    "app_updates.mode": ("off", "on"),
    "dashboard.tailscale.enabled": (False, True),
    "dashboard.tailscale.trust_identity": (False, True),
    "dashboard.tailscale.bind_refresh_chains": (True, False),
    # ``login`` lets one session move between every device of the same tailnet
    # login; ``node`` pins it to one device.
    "dashboard.tailscale.pin_scope": ("node", "login"),
    "instances.enabled": (False, True),
    # On, an agent may add documents to the knowledge library
    # (``knowledge_add_document``); off, only a bot's own library takes one.
    "knowledge.auto_add_documents": (False, True),
    # On, a personal KAS chat may read the memories other Kiro clients saved.
    "agent.orchestrator_memory": (False, True),
    # On, an agent may pin memories to its chat and onto the workers it starts
    # (``pinned_memory``), and each pin is sent again after every compaction.
    "memory.pinned_memory": ("off", "enforce"),
    # Fair admission on holds each person to their limit; off lets one person
    # take the whole host.
    "dashboard.shared_crew.admission_enabled": (True, False),
    # On, the dashboard also listens on this machine's tailnet addresses.
    "dashboard.shared_crew.tailnet_direct": (False, True),
    # The direct listener's HTTPS port; 0 is off. A tailnet ACL may let a person reach
    # this port and not the plain one, so turning it on or moving it widens and 0
    # tightens. Ranked by ``change_card_catalog_plans._listener_port_risk``, not by
    # this order, since any port is "on".
    "dashboard.shared_crew.tailnet_direct_https_port": (0,),
    # On, the dashboard also listens on a loopback port for AWS SSM port forwards.
    "dashboard.shared_crew.ssm": (False, True),
    "skills.approval_required": (True, False),
    # On, an agent may start a Task Runner run (``task_run``); off, every start refuses.
    "taskrunner.enabled": (False, True),
    "telemetry.beacon_enabled": (False, True),
    # Kiro's own Chromium holds none of the person's logins; ``auto`` and
    # ``user_chrome`` hand the agent the person's Chrome, signed in.
    "browser.choice": ("headless", "kiro_chromium", "auto", "user_chrome"),
    # ``shared`` lets a chat use whatever the one browser is already signed in
    # to; ``per_session`` gives each chat a container no other chat can see.
    "browser.isolation": ("per_session", "shared"),
    # Off, password boxes show in the live picture.
    "browser.live.mask_passwords": (True, False),
    # On, every page in Kiro's Chromium may reach private-network addresses.
    "browser.local_network_access": (False, True),
    # On, Kiro's Chromium starts signed in to the edition's sites.
    "browser.credentials.enabled": (False, True),
    # On, a conductor may run sessions on a connected remote crew (``crew=``) and
    # this crew answers its headroom and takes bound work items.
    "work_ledger.remote_dispatch": (False, True),
    # On, MCP events and resource updates wake a chat unattended, and a waiting wake
    # or webhook message survives a restart and still starts its turn.
    "mcp_gateway.event_subscriptions.enabled": (False, True),
    "mcp_gateway.resource_subscriptions.enabled": (False, True),
    "mcp_gateway.resource_subscriptions.event_service": (False, True),
    "channel_servers.webhook_inbox": (False, True),
    # On, a waiting schedule wake is judged when the chat takes it, and an older build
    # that takes it runs it unjudged.
    "channel_servers.wake_policy_at_claim": (False, True),
    # On, a Bot's own Slack connection with listening rules hears the senders and channels
    # they name, and a text reply where a message was delivered needs no approval.
    "channel_servers.slack_listen_rules": (False, True),
    # On (with channel_servers.webhook_inbox on too), a webhook message for a chat or Bot
    # waits on disk in the chat's inbox and runs after a restart, with no one watching.
    "channel_servers.webhook_wake_inbox": (False, True),
    # On, a schedule's time missed just before a start still wakes its chat, late.
    "channel_servers.missed_minute_at_start": (False, True),
    # On, a conductor's patrol wake waits on disk and is sent again after a restart.
    "channel_servers.patrol_wake_outbox": (False, True),
    "mcp_gateway.event_subscriptions.bot_bindings": (True, False),
    # How many live sessions one creator may hold: a higher number lets an agent
    # that opens sessions hold more of them without asking.
    "session.max_per_creator": tuple(range(MAX_PER_CREATOR_MIN, MAX_PER_CREATOR_MAX + 1)),
    # What a new Ask Kiro Crew chat runs without asking.
    "computer_use.desktop_agent.start_mode": DESKTOP_AGENT_START_MODES,
    # On, a new KAS session reuses a stored remote MCP sign-in without asking.
    "agent.kas_persist_mcp_sign_in": (False, True),
}

#: Card-editable config paths (``_EDITABLE_CONFIG``) that no value can widen
#: what an agent may do: models, efforts, timeouts, budgets, display and
#: background-work switches (``skills.extra_paths`` is the one entry listed for
#: completeness only; see its note). Every editable path is in exactly one of this set,
#: ``_SETTING_ORDER``, ``_CODE_EXEC_SETTINGS`` or ``change_card_catalog_plans``'s
#: ``_EITHER_WAY_WIDENS_SETTINGS``, so a new path is classified
#: before a card can show it.
_CANNOT_WIDEN_SETTINGS: frozenset[str] = frozenset(
    {
        "agent.chat_turn_timeout_secs",
        # Whether one harness's chats may pool into one agent process while the
        # sharing preview is on: process placement only, never what a chat can reach.
        *(
            f"agent.chat_runtime_sharing_harnesses.{_name}"
            for _name in CHAT_RUNTIME_SHARING_HARNESSES
        ),
        "agent.completion_keep",
        "agent.completion_keep_chars",
        # Which notifications announce themselves: display only, never what a chat can reach.
        "dashboard.smart_notification",
        "dashboard.smart_notification_remote_crews",
        # Whether a long call moves to a background job on its own: when a call
        # runs, never what a chat can reach.
        "agent.kas_auto_background",
        "agent.fallback_model",
        "agent.model",
        # How Optimize prompt rewrites a draft. The optimizer runs no tools. One
        # applied card shapes every later rewrite, but each rewrite lands in the
        # composer for the user to read before sending, and the card offers undo.
        "agent.optimizer_instructions",
        "agent.provider",
        "agent.reasoning_effort",
        "agent.refusal_fallback_model",
        "agent.role_efforts.ask_panel",
        "agent.role_efforts.background",
        "agent.role_efforts.bot_background",
        "agent.role_efforts.optimizer",
        "agent.role_efforts.subagent",
        "agent.role_efforts.subagent_light",
        "agent.role_models.ask_panel",
        "agent.role_models.background",
        "agent.role_models.optimizer",
        "agent.role_models.subagent",
        "agent.role_models.subagent_light",
        # The task-kind roles: a value only changes which model a kind runs on,
        # never what an agent may reach.
        *(f"agent.role_models.subagent_{_kind}" for _kind in TASK_KINDS),
        *(f"agent.role_efforts.subagent_{_kind}" for _kind in TASK_KINDS),
        "agent.soft_stop_budget_secs",
        "agent.tool_search",
        "auto_update",
        "overnight_update",
        # A list, so no card reaches it (see ``skills.extra_paths``). Adding a
        # domain can widen where the edition's sign-in is used, so if cards ever
        # carry list values this moves to a widening class.
        "browser.credentials.domains",
        # The live view's shape: on/off, picture quality, frame-rate ceiling.
        "browser.live.enabled",
        "browser.live.max_fps",
        "browser.live.quality",
        "computer_use.max_tree_nodes",
        "computer_use.screenshot_max_px",
        # A list, so no card reaches it (see ``skills.extra_paths``). Loopback
        # ``host:port`` entries for the Preview tab, and also the only loopback
        # addresses the agent's ``browser`` tool may open, so adding one widens
        # what an agent may reach: if cards ever carry list values this moves to a
        # widening class.
        "dashboard.browser_local_origins",
        # Which surface the quick-search shortcut opens; both show only what the
        # dashboard already shows this person.
        "dashboard.command_bar_enabled",
        # Whether a page load starts in focus mode: it only hides the shell's own
        # chrome behind hover and shows nothing new.
        "dashboard.focus_mode_default",
        # Only whether Channels has a sidebar row; its page and `/api/channels`
        # are served either way.
        "dashboard.channels_enabled",
        "dashboard.crewmate_threads",
        "dashboard.dynamic_dashboard_cards",
        "dashboard.expand_linked_items",
        # A feature preview only decides whether the dashboard OFFERS an
        # unreleased page or menu entry; the feature's own routes and checks
        # are the same either way.
        *(
            f"dashboard.feature_previews.{_name}"
            for _name in FEATURE_PREVIEW_FLAGS
            if _name not in _APP_ACCESS_PREVIEWS
        ),
        "dashboard.folder_sort",
        "dashboard.mcp_probe_timeout_secs",
        # Only whether a Bot's notes offer answers and follow learned rules: a rule
        # changes how a note is delivered, never what an agent may run or reach.
        "dashboard.note_feedback",
        "dashboard.prevent_sleep",
        "dashboard.recent_tint_count",
        # An allowlist id that picks the local editor a link opens; no value
        # lets an agent run or reach anything.
        "dashboard.remote_editor.editor",
        "dashboard.session_sort",
        "dashboard.show_unread_dot",
        # Stored only: the edition's login handler re-checks every flag against
        # its own allowlist before it runs anything.
        "dashboard.sso_login_flags",
        "dashboard.terminal.completion.enabled",
        # An allowlist id, not a command: it names which allowlisted terminal app the Files tab's
        # "Open in <app>" row starts, and only the owner's own click in the desktop app, approved
        # by the gateway's launch grant, ever starts it. No value lets an agent launch anything.
        "dashboard.terminal.external_app",
        "dashboard.terminal.reuse_current",
        # Text for the tool-free title turns only (a dashboard chat's, and a Slack or
        # Telegram conversation's name): it shapes a name and reaches no other prompt.
        "dashboard.title_instructions",
        "dashboard.title_refresh_enabled",
        "dashboard.title_refresh_every_turns",
        "dashboard.unfiled_sessions_above_folders",
        "dashboard.update_nudge",
        "dashboard.update_reminders",
        "dashboard.user_role",
        "dashboard.user_role_other",
        "dashboard.user_technical_level",
        "dashboard.warm_task_brief",
        "dashboard.warm_task_brief_away_minutes",
        "decisions.bucket",
        "decisions.model_route.complex",
        "decisions.model_route.medium",
        "decisions.model_route.simple",
        "decisions.nudge_wake.llm_model",
        "decisions.nudge_wake.provider",
        # Only orders *Send a copy to* (the crew it lists first); nothing is
        # sent until the person clicks a row, and no agent path reads it.
        "instances.default_destination",
        # Only how many remote Crew panes this dashboard keeps loaded; it grants
        # no access and no agent path reads it.
        "instances.warm_set_cap",
        "knowledge.auto_ingest_artifacts",
        "knowledge.dedup_every_n_sweeps",
        "knowledge.embed_rate_limit",
        "knowledge.extraction_effort",
        "knowledge.extraction_model",
        "knowledge.extraction_pool_size",
        "knowledge.folder_ingest_chunk_budget",
        "knowledge.import_chunk_budget",
        "knowledge.sweep_chunk_budget",
        "monitoring.prefer_structured_arming",
        "power.on_battery",
        # One bell note when the host's battery runs low: a reminder to the owner,
        # which reads nothing an agent can reach and grants nothing.
        "power.low_battery_pct",
        "session.autocompact_pct",
        # Background compaction only decides how a long chat's history is shortened;
        # it spends credits but grants nothing.
        "session.background_compaction",
        "session.compact_wait_secs",
        "session.compaction_method",
        # Idle compaction only decides whether an idle chat is summarised before
        # its prompt cache expires; it spends credits but grants nothing.
        "session.idle_compaction",
        "session.idle_compaction_min_context_pct",
        "session.pool_size",
        "session.pool_ttl_secs",
        "session.timeout_secs",
        # Shutdown only decides how long the operator's own workspaces run; the
        # default picks among saved profiles.
        "session_environments.default_profile",
        "session_environments.stop_on_shutdown",
        "session_summary.enabled",
        # Listed for exactly-one completeness, not because a card can reach it: a card
        # carries no list value (``setting.change.value`` is scalar and ``op``/``item``
        # is confined to the dashboard store), so no card proposes this path. A list of
        # skill directories can widen what an agent loads, so if cards ever carry list
        # values this moves out of here to a widening class with a type-guarded list
        # comparator.
        "skills.extra_paths",
        # Generated skills still wait for approval unless
        # ``skills.approval_required`` (ordered above) is turned off.
        "skills.auto_create_from_sessions",
        # The weekly repeated-failures bell note: a reminder to the owner, which
        # writes no memory and grants nothing.
        "memory.repeated_failures_notice",
        # The chat line naming a lesson the contradiction sweep removed: display
        # only; the sweep and the agent's own notice run either way.
        "memory.show_lesson_sweep_notice",
        # How long the idle embedding model stays loaded: memory use only, grants nothing.
        "memory.embedding_idle_evict_secs",
        # Local recording only: the write route refuses the enable on a host
        # where it would start sending data out.
        "telemetry.enabled",
        # Shared Crew capacity numbers and the typing lock: they size how much
        # work runs at once and how long a draft holds the composer, never who
        # may act or what an agent may reach.
        "dashboard.shared_crew.crew_concurrency",
        "dashboard.shared_crew.principal_concurrency",
        "dashboard.shared_crew.typing_idle_seconds",
        # The loopback port the SSM listener binds: where it listens, never who is
        # admitted. The SSM switch itself is ordered above.
        "dashboard.shared_crew.ssm_port",
    }
)

#: Settings whose VALUE is a command this machine then runs, so changing one is
#: ``code_exec`` the same as installing an MCP server: the diff is a widen/tighten
#: order only if its direction is meaningful, which a free-form command string
#: has none of. ``dashboard.terminal.shell`` is the shell the dashboard terminal
#: launches; an agent that sets it chooses what program runs on every new
#: terminal, so the card says it runs code regardless of the before/after values.
#: ``agent.acp_backend`` picks the harness program every new session runs, and
#: harnesses differ in how they are made to ask before a tool runs
#: (``agent_sdk.backends.ACP_BACKEND_ROUTING``), so no fixed order fits it either.
#: ``session.pool_agent`` names the agent spec warm-pool processes start with, and
#: a session that names no agent claims one (``session_pool._claim_from_pool``),
#: so it picks which tool grants that session runs under. ``agent.kas_bundle``
#: swaps the program the KAS harness is spawned from (the installed kiro-cli or
#: Kiro Crew's own pinned engine bundle, ``acp.harness.kas.KasHarness.resolve_spawn``); a
#: different binary with its own update cadence is a different program, so a
#: bool flip here is code exec, not a widen or tighten.
#: ``knowledge.extraction_backend`` picks the harness program the Knowledge
#: Library's extraction workers run, so it is code exec for the reason
#: ``agent.acp_backend`` is.
#: ``dashboard.remote_editor.host`` is the machine the user's own editor connects
#: to over SSH with the user's keys, so an agent that sets it picks where those
#: keys are offered.
_CODE_EXEC_SETTINGS: frozenset[str] = frozenset(
    {
        "agent.acp_backend",
        "agent.kas_bundle",
        "dashboard.remote_editor.host",
        "dashboard.terminal.shell",
        "knowledge.extraction_backend",
        "session.pool_agent",
        # The Coder deployment and the template a session's workspace is built
        # from decide which machine runs that session's commands, and the
        # gateway proxies credentialed Git requests for it. A Sprites profile also
        # names the vault secret whose token the gateway sends to the Sprites API,
        # and a boxd profile the snapshot a session's machine starts from.
        "session_environments",
        "session_environments.coder_url",
        "session_environments.sprites_profiles",
        "session_environments.boxd_profiles",
        # Which vault secret the Strands harness is handed, and which provider
        # address (a LiteLLM proxy, an Ollama host) its conversation is sent to.
        "agent.strands_env",
        # Which vault secret the DeepSeek Harness is handed as its provider key.
        "agent.deepseek_env",
        # The provider and model a Strands session runs: where its conversation goes.
        "agent.strands_provider",
        "agent.strands_model",
        # The user's own providers: each entry names a vault secret and the base
        # URL that secret is sent to.
        "agent.strands_providers",
    }
)

_PLACEHOLDER = "{{%s}}"


class CardCatalogError(ValueError):
    """A proposal naming an unknown kind or carrying bad parameters."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


CardCatalogError.__module__ = "kiro_crew.change_card_catalog"


@dataclass(frozen=True)
class KindDef:
    id: str
    summary: str
    params_schema: dict[str, Any]
    editable: tuple[str, ...]


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }


_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_CRON_FIELDS = {
    "cron_expr": {"type": "string", "description": "5-field cron, e.g. '0 9 * * 1-5'"},
    "timezone": {"type": "string", "description": "IANA timezone, e.g. 'America/New_York'"},
}

#: A one-shot schedule's wall-clock time: an ISO-8601 local date-time with no
#: offset, read in the card's ``timezone`` (the configured zone when omitted).
_AT_FIELD = {
    "type": "string",
    "description": (
        "One-time run: ISO-8601 local date-time, e.g. '2026-10-04T09:00', read in "
        "`timezone`. Use instead of cron_expr."
    ),
}
_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$")

KINDS: dict[str, KindDef] = {
    k.id: k
    for k in (
        KindDef(
            KIND_SETTING_CHANGE,
            "Change one setting. Pass `setting_id` from find_setting (preferred) "
            "or a raw config `path`, and the new `value`. For a setting find_setting "
            "reports as value_type 'string_list', pass `op` ('add' or 'remove') and "
            "one `item` instead of `value`.",
            _obj(
                {
                    "setting_id": _STR,
                    "path": _STR,
                    "value": {},
                    "op": {"type": "string", "enum": [LIST_OP_ADD, LIST_OP_REMOVE]},
                    "item": _STR,
                },
                [],
            ),
            ("value",),
        ),
        KindDef(
            KIND_SCHEDULE_CREATE,
            "Create a scheduled job that sends `message` to an agent. Give exactly "
            "one of `cron_expr` (recurring) or `at` (runs ONCE, e.g. 'remind me "
            "tomorrow at 9am'), plus the `timezone` either is read in.",
            _obj(
                {"name": _STR, "message": _STR, **_CRON_FIELDS, "at": _AT_FIELD},
                ["name", "message"],
            ),
            ("name", "message", "cron_expr", "at", "timezone"),
        ),
        KindDef(
            KIND_SCHEDULE_UPDATE,
            "Change an existing schedule's name, message, cron or timezone.",
            _obj(
                {
                    "id": _STR,
                    "fields": _obj({"name": _STR, "message": _STR, **_CRON_FIELDS}, []),
                },
                ["id", "fields"],
            ),
            ("fields",),
        ),
        KindDef(
            KIND_CREWMATE_CREATE,
            "Create a Bot that owns a goal, optionally on a daily/cron schedule and "
            "pinned to a `model` (an id from the model list; omitted or 'auto' inherits).",
            _obj(
                {
                    "name": {"type": "string", "maxLength": _CREWMATE_NAME_MAX},
                    "goal": {"type": "string", "maxLength": _CREWMATE_GOAL_MAX},
                    "schedule": _obj(dict(_CRON_FIELDS), ["cron_expr"]),
                    "model": {"type": "string", "maxLength": 64},
                },
                ["name", "goal"],
            ),
            ("name", "goal", "schedule"),
        ),
        KindDef(
            KIND_CREWMATE_UPDATE,
            "Change one Bot's description, display name, model, effort or the "
            "approval mode of its own chat (normal, trust_reads, trust).",
            _obj(
                {
                    "name": _STR,
                    "fields": _obj(
                        {
                            "description": _STR,
                            "display_name": _STR,
                            "model": _STR,
                            "reasoning_effort": _STR,
                            "approval_mode": _STR,
                        },
                        [],
                    ),
                },
                ["name", "fields"],
            ),
            ("fields",),
        ),
        KindDef(
            KIND_CREWMATE_CAPABILITIES,
            "Change one Bot's tools / MCP servers / skills / autoApprove. `draft` is "
            "{operations:[{section,id,action:set|remove|inherit,value?}], enroll?}.",
            _obj(
                {
                    "member": _STR,
                    "draft": _obj(
                        {"operations": {"type": "array"}, "enroll": _BOOL},
                        ["operations"],
                    ),
                },
                ["member", "draft"],
            ),
            ("draft",),
        ),
        KindDef(
            KIND_CREWMATE_GOAL,
            "Add one goal for a Bot, or replace one of its goals: what it works "
            "toward. Without `goal_id` the text is added as a new goal; with the id of "
            "one of its goals (goal_read lists them) "
            "it replaces that goal's text. Goals are stored in its goal record, never "
            "in its rules. While its Heartbeat is off and was never declined, the card "
            "carries a Heartbeat checkbox, `heartbeat` (default true): true turns the "
            "Heartbeat on at its interval with the goal, false sets only the goal and "
            "no later goal card offers it again.",
            _obj(
                {
                    "member": _STR,
                    "long_term": {"type": "string", "maxLength": _LONG_TERM_GOAL_MAX},
                    "goal_id": {"type": "string", "maxLength": 9},
                    "heartbeat": _BOOL,
                },
                ["member", "long_term"],
            ),
            ("long_term", "heartbeat"),
        ),
        KindDef(
            KIND_CREWMATE_KEY_RESULTS,
            "Set one Bot's key results: readings that show how far it "
            "is from its goals, replacing the current set. `items` is "
            "[{text, target, goal_ids?}], target a number or a word such as 'yes', "
            "goal_ids the ids of the goals that key result serves.",
            _obj(
                {
                    "member": _STR,
                    "items": {
                        "type": "array",
                        "items": _obj(
                            {
                                "text": {"type": "string", "maxLength": _KR_TEXT_MAX},
                                "target": {"type": "string", "maxLength": _KR_VALUE_MAX},
                                "goal_ids": {
                                    "type": "array",
                                    "items": _STR,
                                },
                            },
                            ["text", "target"],
                        ),
                    },
                },
                ["member", "items"],
            ),
            ("items",),
        ),
        KindDef(
            KIND_CREWMATE_CHECK_INS,
            "Turn one Bot's check-ins on or off and set when they run: daily "
            "(the Daily Goal Reminder), weekly (the Weekly report, on `weekday`, "
            "0 = Sunday) and monthly (the Monthly review, on `month_day`, 1-28), "
            "all at `time` (HH:MM, 24-hour), and heartbeat (a wake every `interval` "
            f"minutes, {_goals.interval_minutes_text()}, read as "
            f"{_goals.interval_choices()}, in which the Bot moves its "
            "work forward on its own; each run uses credits). Give only the fields "
            "that change.",
            _obj(
                {
                    "member": _STR,
                    "daily": _BOOL,
                    "weekly": _BOOL,
                    "monthly": _BOOL,
                    "heartbeat": _BOOL,
                    "weekday": {"type": "integer", "minimum": 0, "maximum": 6},
                    "month_day": {"type": "integer", "minimum": 1, "maximum": _goals.MAX_MONTH_DAY},
                    "time": {"type": "string", "maxLength": 5},
                    "interval": {"type": "integer", "enum": list(_goals.HEARTBEAT_INTERVALS)},
                },
                ["member"],
            ),
            (
                "daily",
                "weekly",
                "monthly",
                "heartbeat",
                "weekday",
                "month_day",
                "time",
                "interval",
            ),
        ),
        KindDef(
            KIND_CREWMATE_DASHBOARD_PAGE,
            "One Bot offers, once, to write its own Dashboard page around its goal "
            "(the Bot's own offer_dashboard_page).",
            _obj({"member": _STR}, ["member"]),
            (),
        ),
        KindDef(
            KIND_TEMPLATE_UPDATE,
            "Change an agent template's tools, allowedTools, skills or model. Affects "
            "every member built from it. A list field is replaced whole; to empty one, "
            "name it in `clear` (e.g. clear: ['allowedTools']) rather than passing [], "
            "which some clients drop before it reaches the server.",
            _obj(
                {
                    "template": _STR,
                    "fields": _obj(
                        {
                            "tools": {"type": "array", "items": _STR},
                            "allowedTools": {"type": "array", "items": _STR},
                            "skills": {"type": "array", "items": _STR},
                            "model": _STR,
                        },
                        [],
                    ),
                    "clear": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(_TEMPLATE_LIST_FIELDS)},
                    },
                },
                ["template"],
            ),
            ("fields",),
        ),
        KindDef(
            KIND_MCP_INSTALL,
            "Install an MCP server from a discovery provider (runs third-party code). Unless "
            "that is 'capability', it is installed switched off; after Apply, send the user to "
            "the MCP Servers page to review its launch and turn it on there.",
            _obj({"provider": _STR, "id": _STR}, ["provider", "id"]),
            (),
        ),
        KindDef(
            KIND_MCP_ADD_CUSTOM,
            "Add custom MCP server(s): {servers:{name:{command,args?,env?}|{url}}, enable}.",
            _obj({"servers": {"type": "object"}, "enable": _BOOL}, ["servers"]),
            ("enable",),
        ),
        KindDef(
            KIND_MCP_TOGGLE,
            "Enable/disable an MCP server ({name, enabled}) or one tool ({server, tool, enabled}).",
            _obj({"name": _STR, "server": _STR, "tool": _STR, "enabled": _BOOL}, ["enabled"]),
            ("enabled",),
        ),
        KindDef(
            KIND_CREWMATE_MEMORY,
            "Delete or edit some of one Bot's own facts, experiences and lessons. Raised "
            "only by that Bot's propose_memory_changes.",
            _memory_kind.params_schema(),
            _memory_kind.EDITABLE,
        ),
        KindDef(
            KIND_MEMORY_SEND,
            "Send some of this chat's memories (facts and lessons by key, experiences by "
            "id) to another bot's memory; the user unticks rows and presses Send. On "
            "card_too_large, send the set on several cards.",
            _memory_send_kind.params_schema(),
            _memory_send_kind.EDITABLE,
        ),
        KindDef(
            KIND_MCP_SERVER,
            "Add, change or remove one MCP server on the MCP page. Raised only by "
            "request_server.",
            _mcp_server_kind.params_schema(),
            _mcp_server_kind.EDITABLE,
        ),
        KindDef(
            KIND_HOOK_CREATE,
            "Create one PreToolUse hook. Raised only by propose_hook.",
            _hook_kind.params_schema(),
            _hook_kind.EDITABLE,
        ),
        KindDef(
            KIND_PROJECT_MCP_SERVER,
            "Start one server a folder's own MCP file names. Raised by the chat only.",
            _project_mcp_kind.params_schema(),
            (),
        ),
        KindDef(
            KIND_RESTART_GATEWAY,
            "Write settings that need a restart, then restart once. Raised by the gateway only.",
            _restart_kind.params_schema(),
            (),
        ),
        *(KindDef(*row) for row in _owner_kinds.rows()),
        *(KindDef(*row) for row in _app_kinds.rows()),
        *(KindDef(*row) for row in _skill_kinds.rows()),
        KindDef(
            KIND_TEMPLATE_MCP_SERVER,
            "Add one MCP server to an agent template, for every session on it. Raised "
            "only by request_server; the gateway resolves the server entry.",
            _obj(
                {
                    "template": _STR,
                    "server": _STR,
                    "entry": {"type": "object"},
                    "origin": {"type": "object"},
                    "mount_only": _BOOL,
                },
                ["template", "server", "entry", "origin"],
            ),
            (),
        ),
        KindDef(
            KIND_CONNECTION_CONNECT,
            "Connect an account (OAuth) from the Connections registry by slug. Propose it "
            "in the turn the user asks for something in a service that is not connected "
            "yet, before answering: the card takes the sign-in, and the provider's OAuth "
            "app when it needs one, in the chat.",
            _obj({"slug": _STR}, ["slug"]),
            (),
        ),
        KindDef(
            KIND_SECRET_SAVE,
            "Ask the user to store a secret under `name`. The user types the value into the "
            "card; you never see or send it.",
            _obj({"name": _STR}, ["name"]),
            (),
        ),
        KindDef(
            KIND_TRUST_APP,
            "Allow a third-party app's code to run, bound to the repository it installs "
            "from (widens permissions).",
            _obj({"name": _STR, "repository": _STR}, ["name"]),
            (),
        ),
        KindDef(
            KIND_DENIED_COMMAND,
            "Add a user denied-command rule ({action:'add', pattern, note?}) or toggle one "
            "({action:'toggle', id, enabled}).",
            _obj(
                {
                    "action": {"type": "string", "enum": ["add", "toggle"]},
                    "pattern": _STR,
                    "note": _STR,
                    "id": _STR,
                    "enabled": _BOOL,
                },
                ["action"],
            ),
            ("note", "enabled"),
        ),
        KindDef(
            KIND_FOLDER_STEERING,
            "Replace a sidebar folder's additional steering directories (Folder settings "
            "-> Additional steering). `folder` is a folder id from chat_folder_tree; "
            "`steering_dirs` is the COMPLETE new list of absolute directory paths. To "
            "empty it, pass `clear: true` with no steering_dirs ([] means the same, but "
            "some clients drop it before it reaches the server).",
            _obj(
                {
                    "folder": _STR,
                    "steering_dirs": {"type": "array", "items": _STR},
                    "clear": _BOOL,
                },
                ["folder"],
            ),
            ("steering_dirs",),
        ),
        KindDef(
            KIND_WORKFLOW_SAVE,
            "Save a Python workflow script to the workflow library (Customize -> "
            "Workflows), so it runs as `/workflow <slug>`. `source` is the whole "
            "script, validated before the card is shown; `name` is required, "
            "`description` and `slug` (lowercase words joined by '-', not already "
            "used) are optional. Nothing is saved until the user presses the card's "
            "button.",
            _obj(
                {
                    "source": {"type": "string", "maxLength": WORKFLOW_SOURCE_MAX},
                    "name": _STR,
                    "description": _STR,
                    "slug": _STR,
                },
                ["source", "name"],
            ),
            (),
        ),
        KindDef(
            KIND_WORKFLOW_UPDATE,
            "Save a new revision of a saved Python workflow. `workflow` is its id or "
            "slug from workflow_library_list; `source` is the whole new script. "
            "`name` and `description` are optional. The card shows the change to the "
            "script; earlier revisions stay in the library.",
            _obj(
                {
                    "workflow": _STR,
                    "source": {"type": "string", "maxLength": WORKFLOW_SOURCE_MAX},
                    "name": _STR,
                    "description": _STR,
                },
                ["workflow", "source"],
            ),
            (),
        ),
        KindDef(
            KIND_CREWMATE_IMPORT,
            "Import one Bot from a .kirobot file (owner only).",
            _obj(
                {
                    "name": {"type": "string", "maxLength": _CREWMATE_NAME_MAX},
                    "description": _STR,
                    "goal": _STR,
                    "sender": _STR,
                    "format_version": {"type": "integer"},
                    "rules": _STR,
                    "crons": {"type": "array", "items": {"type": "object"}},
                    "skills": {"type": "array", "items": {"type": "object"}},
                    "avatar_traits": {"type": "object"},
                    "model_hint": _STR,
                    "reasoning_effort_hint": _STR,
                    "dashboard_template": _STR,
                    "bundle_sha256": _STR,
                    "not_imported": {"type": "array", "items": _STR},
                    "carried": {"type": "object"},
                },
                ["name", "format_version"],
            ),
            ("name",),
        ),
    )
}


def list_kinds() -> list[dict[str, Any]]:
    """The catalog as the ``list_change_kinds`` tool returns it, app-only kinds left out.

    A ``connection.connect`` slug is listed as the providers the gallery shows, so
    the agent names one that has a card instead of guessing a spelling.
    """
    kinds: list[dict[str, Any]] = []
    for k in KINDS.values():
        if k.id in APP_ONLY_KINDS or k.id in SELF_ONLY_KINDS or k.id in GATEWAY_RESOLVED_KINDS:
            continue
        schema: dict[str, Any] = copy.deepcopy(k.params_schema)
        if k.id == KIND_CONNECTION_CONNECT:
            schema["properties"]["slug"]["enum"] = _connectable_slugs()
        kinds.append(
            {
                "id": k.id,
                "summary": k.summary,
                "params_schema": schema,
                "editable": list(k.editable),
            }
        )
    return kinds


def _connectable_slugs() -> list[str]:
    """Slugs a ``connection.connect`` card can name: the gallery's providers."""
    from kiro_crew.connections.registry import get_visible_providers

    return sorted(str(p["slug"]) for p in get_visible_providers())


#: Where a ``crewmate.check_ins`` snapshot keeps the Heartbeat's active hours:
#: the card reads them for its daily bound and never writes them, so they are
#: neither a field below nor part of what the conflict checks compare
#: (``dashboard.change_cards_readers.comparable_state``).
HEARTBEAT_HOURS_KEY = "heartbeat_hours"

#: Where a ``crewmate.check_ins`` snapshot maps each switch it reads as off
#: because its job is paused, not gone, to that job's id: the card's Undo
#: pauses that job again (``hold`` on the schedules route) rather than
#: removing it.
PAUSED_CHECK_INS_KEY = "paused_check_ins"

#: The fields a ``crewmate.check_ins`` card may set.
CHECK_IN_FIELDS = (
    "daily",
    "weekly",
    "monthly",
    "heartbeat",
    "weekday",
    "month_day",
    "time",
    "interval",
)


# ── parameter validation ──


def _fail(code: str, message: str) -> CardCatalogError:
    return CardCatalogError(code, message)


def _clean_str(
    params: dict[str, Any],
    key: str,
    *,
    required: bool = True,
    max_len: int = _NAME_MAX,
    pattern: re.Pattern[str] | None = None,
    allow_empty: bool = False,
) -> str | None:
    value = params.get(key)
    if value is None:
        if required:
            raise _fail("missing_param", f"'{key}' is required")
        return None
    if not isinstance(value, str):
        raise _fail("invalid_param", f"'{key}' must be a string")
    value = value.strip()
    if not value and not allow_empty:
        raise _fail("invalid_param", f"'{key}' must not be empty")
    if len(value) > max_len:
        raise _fail("invalid_param", f"'{key}' must be at most {max_len} characters")
    if any(ord(ch) < 0x20 and ch not in "\n\t" for ch in value):
        raise _fail("invalid_param", f"'{key}' has control characters")
    if pattern is not None and value and not pattern.fullmatch(value):
        raise _fail("invalid_param", f"'{key}' has invalid characters")
    return value


def _goal_text(params: dict[str, Any], key: str, *, max_len: int, multiline: bool) -> str:
    """*key* as the goal record stores it (:func:`kiro_crew.member_goals.clean_text`).

    A card's params are what its apply writes and what its after-read is compared
    with, so they carry the record's own normalisation: a tab, a line break in a
    one-line field or a format character reads as the store will keep it.
    """
    from kiro_crew import member_goals

    raw = _clean_str(params, key, max_len=max_len)
    try:
        value = member_goals.clean_text(raw, max_chars=max_len, multiline=multiline, what=key)
    except member_goals.GoalError as exc:
        raise _fail("invalid_param", f"'{key}': {exc}") from None
    if not value:
        raise _fail("invalid_param", f"'{key}' must not be empty")
    return value


def _member_name(params: dict[str, Any], key: str, *, max_len: int = _NAME_MAX) -> str:
    """A crewmate name exactly as ``POST /api/agents`` accepts it (any script)."""
    from kiro_crew.members import MemberNameError, validate_member_name

    value = _clean_str(params, key, max_len=max_len)
    assert value is not None
    try:
        return validate_member_name(value)
    except MemberNameError as exc:
        raise _fail("invalid_param", f"'{key}': {exc}") from None


def _clean_bool(params: dict[str, Any], key: str, *, required: bool = True) -> bool | None:
    value = params.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, bool):
        raise _fail("invalid_param", f"'{key}' must be a boolean")
    return value


def _only(params: dict[str, Any], allowed: set[str], where: str = "params") -> None:
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise _fail("unknown_param", f"unknown field '{unknown[0][:64]}' in {where}")
