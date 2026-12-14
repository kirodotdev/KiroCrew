"""The tool catalogue of the ``kirocrew-dashboard`` MCP server, and the server's declaration.

What ``tools/list`` returns and what ``initialize`` says about the server: each tool's
name, description and argument schema, in the order the server advertises them, and the
preview switches that add or drop parts of them. Nothing here imports a tool handler: an
agent engine holds a session's first prompt until every MCP server has listed its tools,
so this is all the server loads before it answers (``kiro_crew.mcp_shared_listing``), and
what the gateway relays for it (``kiro_crew.mcp_listing_relay``).

The handlers stay where they were. :mod:`kiro_crew.mcp_dashboard` builds ``TABLE`` from
one ``Tool`` row per tool, each row joined to its entry here by name (:func:`listed`), so
the table lists exactly what :func:`_list_tools` lists.
"""

from __future__ import annotations

import copy
from typing import Any

from kiro_crew.config.sections import AUTOCOMPACT_PCT_MAX, AUTOCOMPACT_PCT_MIN
from kiro_crew.mcp_instructions import SESSION_CONTROL
from kiro_crew.mcp_shared_listing import StdioServer
from kiro_crew.mcp_tool_titles import with_titles
from kiro_crew.platform.tool_paths import _TARGET_PATH_MAX_PATHS
from kiro_crew.validation_parts.input_bounds import MAX_TRIGGER_SKILL_KEY_LEN, MAX_TRIGGER_SKILLS

SERVER_NAME = "kirocrew-dashboard"
SERVER_VERSION = "1.0.0"

#: ``session_create``'s ``skills``, which ``work_dispatch`` passes on.
_TRIGGER_SKILLS_PROPERTY = {
    "type": "array",
    "items": {"type": "string", "maxLength": MAX_TRIGGER_SKILL_KEY_LEN},
    "minItems": 1,
    "maxItems": MAX_TRIGGER_SKILLS,
    "description": (
        "Worker only (kirocrew-worker or a Bot's worker): the skill keys whose "
        "triggers may fire in its session; skills.max_triggered still caps them. "
        "Nothing else narrows: skill_search and $key reach its whole scope. A key "
        "outside that scope refuses the create (`unknown_skills`). Omit for today's "
        "matching."
    ),
}

_MCP_SERVERS_PROPERTY = {
    "type": "array",
    "items": {"type": "string", "maxLength": 128},
    "maxItems": 64,
    "description": (
        "Only narrows the new session's MCP servers, to names in [WORKER MCP]; "
        "kirocrew-core and kirocrew-work are always kept (and a conductor's "
        "kirocrew-dashboard). An unknown name, or a harness that cannot narrow, "
        "refuses. Omitted: a `kirocrew-worker` gets only the always-kept servers, a "
        "narrowed caller passes its narrowing on, other agents keep theirs."
    ),
}

# The ``target`` text of the manager-reach verbs: list_sessions lists every session,
# so without it the documented path hands a fenced caller keys that are refused. The
# reach and the fenced callers are the ones session_handoff's description spells out.
_FENCED_TARGET_DESC = (
    "Session key (list_sessions) or title. Fenced callers (see session_handoff) reach "
    "only what they manage: created and kept, handed over, or theirs via "
    "agent.session_manager_chain; else not_creator."
)
# The ``target`` text of the creator-only verbs, whose operations are outside
# HANDOFF_WIDENED_OPERATIONS: the fence reads ``_created_by``, which no handoff moves.
_CREATOR_TARGET_DESC = (
    "Session key (list_sessions) or title. Fenced callers (see session_handoff) reach "
    "only sessions they created; neither a handoff nor agent.session_manager_chain "
    "widens that; else not_creator."
)

#: The tools that take ``crew``.
CREW_TOOLS = (
    "session_create",
    "session_send",
    "session_read_message",
    "session_stop",
    "session_close",
)

#: The goal-conductor skill keeps its remote-dispatch procedure out of SKILL.md, so
#: a conductor learns of it only from these descriptions, which exist only while
#: the preview is on.
_READ_FIRST = (
    "Before your first crew or work_item call, read references/remote-dispatch.md "
    "in the goal-conductor skill's directory and follow it."
)

_CREW_PROPERTY: dict[str, Any] = {
    "type": "string",
    "description": (
        "Preview. Run this on a connected remote crew instead of this machine: the "
        "crew's instance id or exact name. The session lives on that crew and shows "
        "in its sidebar group. With crew, session_create takes only title, agent, "
        'agent_kind ("template" only), model, work_item and requires (omit agent to '
        "get the crew's own default), and send, read, stop and "
        "close reach only a crew session YOU opened with session_create(crew=) on "
        "that same crew, or one an open work item of yours is bound to there; only "
        "the work-item binding survives a gateway restart. Pass the key it returned "
        "as target. " + _READ_FIRST
    ),
}


_WORK_ITEM_PROPERTY: dict[str, Any] = {
    "type": "string",
    "description": (
        "Preview. One of YOUR open, unbound work items (it_<8 hex>): the crew "
        "session is created already bound to it, so skip work_ledger_record bind. "
        "Omit crew and the hub picks the connected crew with the most headroom; when "
        "none has room the item stays unbound, and only a turn the owner sends can "
        "retry. Its reports reach your next work_ledger_read, and a decide reaches "
        "the worker. " + _READ_FIRST
    ),
}


_REQUIRES_PROPERTY: dict[str, Any] = {
    "type": "object",
    "description": (
        "Preview, with work_item. What the crew must have: tags (words the crew's "
        "operator set in work_ledger.remote_dispatch_tags) and logins (gh, glab or "
        'az, each reported "valid" by that crew), e.g. {"logins": ["gh"]}. Placement '
        "skips a crew that lacks any of them; with crew, that crew is checked. When "
        "none qualifies the call is refused crew_requirements_unmet naming what each "
        "crew lacked."
    ),
    "properties": {
        "tags": {"type": "array", "items": {"type": "string"}},
        "logins": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


def with_crew_schema(tools: list[dict[str, Any]], enabled: bool) -> list[dict[str, Any]]:
    """*tools* with ``crew`` added to the five schemas when *enabled*, else unchanged."""
    if not enabled:
        return tools
    out = []
    for tool in tools:
        if tool.get("name") in CREW_TOOLS:
            tool = copy.deepcopy(tool)
            props = tool.setdefault("inputSchema", {}).setdefault("properties", {})
            props["crew"] = dict(_CREW_PROPERTY)
            if tool.get("name") == "session_create":
                props["work_item"] = dict(_WORK_ITEM_PROPERTY)
                props["requires"] = copy.deepcopy(_REQUIRES_PROPERTY)
        out.append(tool)
    return out


def with_crew_list(tools: list[dict[str, Any]], enabled: bool) -> list[dict[str, Any]]:
    """*tools* without ``crew_list`` while remote dispatch is off."""
    return tools if enabled else [t for t in tools if t.get("name") != "crew_list"]


#: Every tool this server has, in the order ``tools/list`` advertises them: its name,
#: its description and its argument schema. ``kiro_crew.mcp_dashboard`` joins each to the
#: row that runs it (:func:`listed`).
_LISTINGS: tuple[dict[str, Any], ...] = (
    {
        "name": "chat_folder_tree",
        "description": "Show the user's SIDEBAR folder tree — the folders they organize "
        "their chat sessions in — with the live sessions filed in each one. "
        "Folders are listed in the SAME ORDER the sidebar draws them, in the "
        "person's folder sort mode (custom = their stored positions, name = "
        "natural alphabetical, created = newest first); the header line names "
        "the active mode. In custom mode the sequence you read here is the "
        "one the person sees, which is what makes it safe to pick a "
        "``before``/``after`` anchor for chat_folder_move. One exception this "
        "listing cannot see: the person may turn on a browser-only sidebar view "
        "that draws folders holding unread chats above that order; an anchor "
        "still sets the stored position, and the view moves only while a "
        "folder has unread chats. In name or created "
        "mode the listing says so and warns that an anchor sets the stored "
        "position without changing the displayed order. Returns per "
        "folder: id, human path, project directory, default "
        "agent, a hidden flag, and the steering directories it DECLARES "
        "(``steering=[…]``; a folder inherits its ancestors' too, "
        "root-first, so read up the tree for the full set); "
        "then one line per live session (slot key + title) nested under it, "
        "and an '(unfiled)' group for sessions at the top level. In each group "
        "the pinned sessions come first, in the order the sidebar draws them, "
        "which is the order chat_session_pin_move's anchors refer to. Use this to "
        "get folder ids/paths and session keys before calling "
        "chat_folder_create / chat_folder_move / chat_folder_move_session / "
        "chat_folder_delete, or when the user asks what their tree looks like. This is the "
        "folder-shaped view; list_sessions is the flat newest-first one.",
        "schema": {"type": "object", "properties": {}},
    },
    {
        "name": "chat_folder_create",
        "description": "Create a sidebar folder (or subfolder) for chat sessions. "
        "``parent`` accepts a folder id OR a '/'-separated human path from "
        "chat_folder_tree; missing path segments are created too (mkdir -p). "
        "Omit ``parent`` (or pass 'root') for a top-level folder. Creating a "
        "folder never moves anything — file sessions into it with "
        "chat_folder_move_session. An app agent may create at the top level "
        "inside a folder it created itself, or directly inside the folder "
        "its own session is filed in; the new folder belongs to it. Creating "
        "anywhere else in the person's folders is refused. A Bot "
        "follows the same rule. An existing same-name folder of yours is "
        "reused; one that is not yours is refused, never duplicated.",
        "schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": (
                        "Folder name (max 100 chars). Cannot contain '/' — that "
                        "would render like a nested path and be unaddressable."
                    ),
                },
                "parent": {
                    "type": "string",
                    "description": "Parent folder id or human path. Omit / 'root' for top level.",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "chat_folder_move",
        "description": "Reparent a sidebar folder AND/OR set its position among its "
        "siblings — nest it under another folder, move it back to the top "
        "level, or just slide it up or down where it already is. Moves the "
        "folder with everything in it (sessions and subfolders travel with "
        "it); nothing is deleted. Cycle-guarded: a folder cannot become its "
        "own descendant. ``folder`` and ``new_parent`` are each a folder id "
        "or human path; omit ``new_parent`` (or pass 'root') for the top "
        "level. For POSITION pass ``before`` or ``after`` (not both) naming "
        "a SIBLING folder to sit next to — with an anchor and no "
        "``new_parent`` the anchor chooses the parent, which is how you "
        "reorder a folder without moving it. chat_folder_tree lists folders "
        "in the same order the sidebar draws them, so read it first to pick "
        "the anchor. A position is a STORED position: the sidebar shows it "
        "in its custom folder order, and when the person has sorted folders "
        "by name or creation date (chat_folder_tree's header says which) an "
        "anchor changes nothing they see until they switch back. An app "
        "agent may move only a folder it created itself, "
        "and only to the top level or under another of its own; positioning "
        "is refused outright when it would renumber siblings the app does "
        "not own. A Bot is bound by the same own-folders-only rule.",
        "schema": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Folder to move (id or path)."},
                "new_parent": {
                    "type": "string",
                    "description": "Destination parent folder (id or path). Omit / 'root' for top level.",
                },
                "before": {
                    "type": "string",
                    "description": (
                        "Sit immediately BEFORE this sibling folder (id or path). "
                        "Mutually exclusive with 'after'."
                    ),
                },
                "after": {
                    "type": "string",
                    "description": (
                        "Sit immediately AFTER this sibling folder (id or path). "
                        "Mutually exclusive with 'before'."
                    ),
                },
            },
            "required": ["folder"],
        },
    },
    {
        "name": "chat_folder_update",
        "description": "Rename a sidebar folder and/or set its icon or color. ``folder`` "
        "is a folder id or '/'-separated human path from chat_folder_tree. "
        "Pass any of ``name`` (max 100 chars, no '/', like "
        "chat_folder_create), ``icon`` (exactly one emoji; '' restores the "
        "default glyph) or ``color`` (a folder palette value such as "
        "'#22c55e'; '' clears it). A name a sibling folder already has is "
        "refused, since the two could not be told apart by path. Metadata "
        "only: sessions and subfolders stay where they are. To reparent or "
        "reorder use chat_folder_move. This tool deliberately cannot set "
        "project_dir, default_agent or steering_dirs (they are unknown "
        "fields here): those fields change the working directory, agent, "
        "memory boundary or standing instructions of every future session "
        "filed in the folder, which is the person's call in the folder "
        "settings, not an agent's. To ask for a steering_dirs change, "
        "propose_change(kind='folder.steering') puts a card in front of "
        "the person. An app agent or Bot may update "
        "only a folder it created. Refused in a session linked to a channel "
        "(a resumed channel conversation, a channel mirror or a linked Slack "
        "thread).",
        "schema": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Folder to update (id or path)."},
                "name": {
                    "type": "string",
                    "description": "New name (max 100 chars, cannot contain '/').",
                },
                "icon": {
                    "type": "string",
                    "description": "One emoji for the folder glyph; '' restores the default.",
                },
                "color": {
                    "type": "string",
                    "description": (
                        "Folder palette color ('#rrggbb' from the palette); '' clears it."
                    ),
                },
            },
            "required": ["folder"],
        },
    },
    {
        "name": "chat_folder_move_session",
        "description": "File a LIVE chat session into a sidebar folder, or unfile it to the "
        "top level (omit ``folder`` / pass 'root'). ``session`` is a slot key "
        "or 'dashboard:<slot>' session key from chat_folder_tree, or a "
        "session's exact title when that title is unique. ``folder`` is a "
        "folder id or human path — the folder must already exist "
        "(chat_folder_create makes one). Metadata only: the session keeps its "
        "transcript, model, and any running turn. ARCHIVED (history) sessions "
        "cannot be moved — bring one back with session_revive first, then call this. "
        "An app agent may file only its own sessions; a Bot may file "
        "only a session it owns or created.",
        "schema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "Slot key, 'dashboard:<slot>' session key, or exact unique session title.",
                },
                "folder": {
                    "type": "string",
                    "description": "Destination folder id or human path. Omit / 'root' to unfile.",
                },
            },
            "required": ["session"],
        },
    },
    {
        "name": "chat_folder_delete",
        "description": "Delete an EMPTY sidebar folder that THIS session created, to clean "
        "up after your own work. ``folder`` is a folder id or human path "
        "from chat_folder_tree. Refused for a folder the person created, "
        "a same-name folder you reused, another session's folder, or one "
        "the person has since renamed, moved, restyled, hidden, filed a "
        "session into or nested a folder under: those are the person's. "
        "Also refused unless it holds no subfolders, no live sessions and "
        "no archived (history) sessions; the dashboard checks all of this "
        "in the same step as the removal, and never unfiles a session or "
        "lifts a subfolder. An app agent or a Bot is refused.",
        "schema": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Folder to delete (id or path)."},
            },
            "required": ["folder"],
        },
    },
    {
        "name": "chat_tag_list",
        "description": "List the sidebar's tag vocabulary: every tag's id, name, color and "
        "whether it is a STATUS tag (a status tag is what a Trello-style "
        "column filters on, so a session normally carries one at a time). "
        "Read-only. Call it before chat_tag_assign to see which tags exist, "
        "and chat_tag_create when the one you need does not.",
        "schema": {"type": "object", "properties": {}},
    },
    {
        "name": "chat_tag_create",
        "description": "Create a NEW tag in the sidebar's shared vocabulary. ``name`` is "
        "matched case-insensitively against existing tags: an existing name "
        "is returned rather than duplicated, so calling this for a tag that "
        "already exists is a safe no-op. ``color`` is an optional '#rrggbb'; "
        "``status`` marks it a status tag (one a Trello-style column can "
        "filter on). Create only — rename, recolor or reflag with chat_tag_update; "
        "this server can never delete a tag, so nothing here can lose a label "
        "the person put on a session. An app agent and a Bot cannot "
        "write the shared vocabulary at all (a coined tag has no owner in the "
        "person's list); they read it with chat_tag_list and assign existing "
        "tags with chat_tag_assign.",
        "schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Tag name (max 60 chars)."},
                "color": {
                    "type": "string",
                    "description": "Optional '#rrggbb' color; the dashboard default when omitted.",
                },
                "status": {
                    "type": "boolean",
                    "description": "Mark as a status tag (default false).",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "chat_tag_update",
        "description": "Rename, recolor, or toggle the STATUS flag of an existing tag in the "
        "sidebar's shared vocabulary. ``tag`` is a tag id or exact name (see "
        "chat_tag_list); pass any of ``name``, ``color`` ('#rrggbb') or "
        "``status``. Metadata only: every session carrying the tag keeps it, "
        "and columns filtering on it keep filtering on it — a rename changes "
        "the label people see, nothing else. This server can create and "
        "update tags but never delete one, so nothing here can lose a label "
        "the person put on a session. An app agent and a Bot cannot "
        "write the shared vocabulary; they assign existing tags with "
        "chat_tag_assign instead.",
        "schema": {
            "type": "object",
            "properties": {
                "tag": {"type": "string", "description": "Tag id or exact tag name."},
                "name": {"type": "string", "description": "New name (max 60 chars)."},
                "color": {"type": "string", "description": "New '#rrggbb' color."},
                "status": {
                    "type": "boolean",
                    "description": "Whether it is a status tag (one a column can filter on).",
                },
            },
            "required": ["tag"],
        },
    },
    {
        "name": "chat_tag_assign",
        "description": "Add and/or remove tags on a LIVE chat session. ``session`` is a slot "
        "key or 'dashboard:<slot>' session key from chat_folder_tree, or a "
        "session's exact title when that title is unique. ``add`` and "
        "``remove`` each take tag ids or exact tag names (see chat_tag_list); "
        "at least one must be non-empty, and a tag must already exist "
        "(chat_tag_create makes one). This is a DELTA on the session's current "
        "tags — tags you do not name are kept — and it is applied "
        "compare-and-set against the tag list this call read, so if the "
        "person changes the session's tags at the same moment the call fails "
        "with the current list instead of overwriting their click; re-read and "
        "retry. Metadata only: the transcript, model and any running turn are "
        "untouched. ARCHIVED (history) sessions cannot be tagged — bring one back "
        "with session_revive first. An app agent may tag only its own sessions; "
        "a Bot may tag only a session it owns or created. The agent "
        "tag-grants policy applies the same way it does to the chat_tag "
        "set_state directive: a tag the person RESERVED (a protected grant row "
        "with policy 'none', or 'add-only' when you try to remove it) is refused "
        "``tag_policy_denied``; a workflow-STATUS tag whose protected identity is "
        "missing is refused ``status_identity_unprotected`` on add as well as "
        "strip, and adding one that would leave the session with two states is "
        "refused ``status_tag_requires_set_state`` (use chat_tag set_state for "
        "workflow states); "
        "and when the grants store is unavailable the refusal is "
        "``tag_grants_unavailable``. An ordinary label with no protected row is "
        "yours to apply. A tag chat_tag_create makes stays rowless until the "
        "owner adopts it, so a freshly-created workflow-STATUS tag may not be "
        "assignable until then.",
        "schema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "Slot key, 'dashboard:<slot>' session key, or exact unique session title.",
                },
                "add": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tag ids or exact names to add.",
                },
                "remove": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tag ids or exact names to remove.",
                },
            },
            "required": ["session"],
        },
    },
    {
        "name": "chat_session_pin",
        "description": "Pin or unpin a LIVE chat session in the sidebar. ``session`` is a slot "
        "key or 'dashboard:<slot>' session key from chat_folder_tree, or a "
        "session's exact title when that title is unique. ``pinned`` is true to "
        "pin, false to unpin; asking for the state the session already has "
        "writes nothing and reports it. chat_folder_tree marks pinned sessions "
        "``[pinned]``. Metadata only: the transcript, model and any running "
        "turn are untouched. ARCHIVED (history) sessions cannot be pinned — "
        "bring one back with session_revive first. An app agent may pin only its own "
        "sessions; a Bot may pin only a session it owns or created.",
        "schema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "Slot key, 'dashboard:<slot>' session key, or exact unique session title.",
                },
                "pinned": {
                    "type": "boolean",
                    "description": "true to pin, false to unpin.",
                },
            },
            "required": ["session", "pinned"],
        },
    },
    {
        "name": "chat_session_pin_move",
        "description": "Reorder a PINNED session among the pinned sessions of its sidebar "
        "group (the folder it is filed in, or the top level). Pass "
        "``before`` or ``after`` (exactly one) naming another pinned session "
        "in the same group to sit next to. ``session`` and the anchor are "
        "each a slot key, a 'dashboard:<slot>' session key, or an exact "
        "unique title. chat_folder_tree lists each group's pinned sessions "
        "first, in the order the sidebar draws them, so read it first to "
        "pick the anchor. Pinned sessions with no stored position follow "
        "in most-recent-activity order, the sidebar's default sort. This "
        "call stores a position for EVERY pinned session, so ones that had "
        "none keep that most-recent-activity order from then on, even for a "
        "person whose sidebar sorts some other way (that sort choice lives "
        "only in their browser). "
        "It only reorders: it does not pin, unpin or move a session between "
        "folders. The pinned order is the person's own sidebar preference, "
        "so an app agent or a Bot cannot change it.",
        "schema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "The pinned session to move (slot key, 'dashboard:<slot>' key, or exact unique title).",
                },
                "before": {
                    "type": "string",
                    "description": (
                        "Sit immediately BEFORE this pinned session in the same "
                        "group. Mutually exclusive with 'after'."
                    ),
                },
                "after": {
                    "type": "string",
                    "description": (
                        "Sit immediately AFTER this pinned session in the same "
                        "group. Mutually exclusive with 'before'."
                    ),
                },
            },
            "required": ["session"],
        },
    },
    {
        "name": "chat_tag_column_list",
        "description": "List the sidebar board's columns in board order: each column's id, "
        "name, and what it shows (the tags it filters on, or the live-state "
        "lane it follows). Read-only. Call it before chat_tag_column_move to "
        "see the order, and before chat_tag_column_create to see whether a "
        "column for a tag already exists.",
        "schema": {"type": "object", "properties": {}},
    },
    {
        "name": "chat_tag_column_create",
        "description": "Append a column to the sidebar board that shows the sessions carrying "
        "``tag`` (a tag id or exact name; see chat_tag_list — the tag must "
        "already exist, chat_tag_create makes one). ``name`` is the column "
        "heading (max 60 chars). A column with the same name that already "
        "filters on exactly that tag is returned instead of duplicated, so "
        "calling this again is a safe no-op. Create only: this server can "
        "never delete a column or change what one filters on, because the "
        "board is the person's own layout. Place the new column with "
        "chat_tag_column_move. An app agent and a Bot cannot write "
        "the board; they read it with chat_tag_column_list.",
        "schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Column heading (max 60 chars)."},
                "tag": {"type": "string", "description": "Tag id or exact tag name."},
            },
            "required": ["name", "tag"],
        },
    },
    {
        "name": "chat_tag_column_move",
        "description": "Move one sidebar board column so it sits directly before or after "
        "another. ``column`` is the column to move and exactly one of "
        "``before`` / ``after`` names the column to place it next to; each is "
        "a column id or exact name (see chat_tag_column_list). Every other "
        "column keeps its relative order, and nothing a column filters on "
        "changes. An app agent and a Bot cannot write the board.",
        "schema": {
            "type": "object",
            "properties": {
                "column": {"type": "string", "description": "Column id or exact name to move."},
                "before": {
                    "type": "string",
                    "description": "Column id or exact name to place it before.",
                },
                "after": {
                    "type": "string",
                    "description": "Column id or exact name to place it after.",
                },
            },
            "required": ["column"],
        },
    },
    {
        "name": "session_move_to_column",
        "description": "Move a LIVE session's card into a sidebar board column, the same as "
        "dragging it there. ``session`` is a slot key or 'dashboard:<slot>' "
        "session key from chat_folder_tree, or a session's exact title when "
        "that title is unique. ``column`` is a column id or a column name, "
        "matched case-insensitively (see chat_tag_column_list); a name two "
        "columns share is refused. The session takes the one status tag the "
        "column filters on and loses its other status tags; plain labels "
        "stay. A column with no single status tag, and a live-state lane, "
        "cannot take a card, and the result says so. The rules of chat_tag "
        "set_state apply: the column's status must be one an agent may both "
        "add and remove, so a status the person reserved or made add-only "
        "is refused (tag_policy_denied). An "
        "app agent may move only its own sessions; a Bot only a "
        "session it owns or created.",
        "schema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "Slot key, 'dashboard:<slot>' session key, or exact unique session title.",
                },
                "column": {
                    "type": "string",
                    "description": "Column id, or column name (case-insensitive).",
                },
            },
            "required": ["session", "column"],
        },
    },
    {
        "name": "session_create",
        "description": "Open a NEW chat session, pre-named and bound to the agent you pick, as a "
        "home for a separate workstream. It appears in the user's sidebar — they "
        "can read it, take it over and close it — so use it to run work alongside "
        "this one, not to hide work. Without `message` it starts empty. `message` "
        "starts its first turn in this same call, attributed to you as a "
        "session_send would be. An agent that auto-approves session_create but "
        "not session_send (conductor, team lead) must not pass it (refused, "
        "`message_needs_send_approval`): create, then session_send. Returns its "
        "key and, with `message`, the delivery receipt; pass the key as `target` "
        "to the other session tools. Never session_send to a key this call has "
        "not returned yet. For a session that already CARRIES a transcript, use "
        "session_fork instead.",
        "schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": (
                        "Short name for the session, shown in the sidebar. Say what the "
                        "session is FOR so the user can tell your sessions apart."
                    ),
                },
                "agent": {
                    "type": "string",
                    "description": (
                        "Agent to bind the session to. Omitting it inherits the "
                        "CALLER'S OWN agent, not a global default: create_session "
                        "falls back to the calling slot's agent so the child stays in "
                        "this workspace's memory boundary. A conductor that omits it "
                        "therefore gets a second conductor, which has no fs_write and "
                        "cannot do the work. Name the agent the child needs "
                        "explicitly \u2014 kirocrew-worker for a leaf work item. "
                        "In a Bot's own chat this field is not used: the "
                        "session is always that Bot's own worker."
                    ),
                },
                "agent_kind": {
                    "type": "string",
                    "enum": ["template"],
                    "description": (
                        "Pass 'template' to run the shared template `agent` names "
                        "on YOUR OWN memory, even when a Bot carries the "
                        "same name. Omit for the usual name-first resolution (a "
                        "member wins, with its own memory). Always pass 'template' "
                        "for kirocrew-worker: a worker needs no memory of its own, "
                        "and on installs where an older agent sync enrolled a crew "
                        "member of that name the bare name selects that member and "
                        "is refused `memory_delegation_denied`. Requires `agent`."
                    ),
                },
                "folder": {
                    "type": "string",
                    "description": (
                        "Sidebar folder to file the new session into, atomically with "
                        "creation — a folder id or a '/'-separated human path. Missing "
                        "path segments are created (mkdir -p), like chat_folder_create's "
                        "`parent`. Omit to file it in your own session's folder; './x' is "
                        "below your folder, '/' the top level."
                    ),
                },
                "model": {
                    "type": "string",
                    "description": (
                        "Model the new session starts on, pinned exactly as if the "
                        "person had picked it in the session's model dropdown: an id "
                        "from that same list, or 'auto'. If omitted: when YOU are a "
                        "Bot, the child gets a copy of your profile's worker model "
                        "(or your own model when none is set), made at creation, so a "
                        "later profile change does not reach it; otherwise it uses the "
                        "agent's or the global default. A well-formed id the account "
                        "cannot serve is accepted here but withheld at the session's "
                        "first turn: the turn succeeds on the account's default model, "
                        "and the only signal is a notice in that session's transcript. "
                        "The person can still change it later."
                    ),
                },
                "reasoning_effort": {
                    "type": "string",
                    "description": (
                        "Reasoning effort the new session starts at, one of the five "
                        "standard levels: 'low', 'medium', 'high', 'xhigh', 'max'. "
                        "If omitted, it is filled the same way as `model`: a Bot's "
                        "child gets a copy of the profile's worker effort (or the "
                        "Bot's own), made at creation; anyone else's child keeps "
                        "the model's default."
                    ),
                },
                "backend": {
                    "type": "string",
                    "description": (
                        "Harness (agent backend) the new session runs on, spelled as "
                        "spawn_run's `backend` takes it, e.g. 'kiro', 'claude', 'codex'. "
                        "Kept for the session's whole life: every turn, restart, reset "
                        "and compaction runs on it, and a spawn_run from that session "
                        "with no `backend` of its own starts its child on it too. It "
                        "outranks a Bot's own harness setting, as spawn_run's does. A "
                        "backend that is unknown, not allowed by policy or not installed "
                        "here is refused with nothing created (`unknown_backend`, "
                        "`backend_not_installed`, `backend_restart_required`), and the "
                        "refusal lists the ones that can start. `model`, when given, "
                        "must be an id THAT backend serves (`model_rejected` otherwise). "
                        "Omit to run on the default harness, as today. Not taken with "
                        "`crew`."
                    ),
                },
                "autocompact_pct": {
                    "type": "number",
                    "minimum": AUTOCOMPACT_PCT_MIN,
                    "maximum": AUTOCOMPACT_PCT_MAX,
                    "description": (
                        "Context-usage percent at which the NEW session auto-compacts, "
                        "set as that session's own override exactly as if the person "
                        "had set 'Auto-compact at' in its context meter. Only the new "
                        "session gets it: the global session.autocompact_pct and every "
                        "other session, including yours, are unchanged. Omit to follow "
                        "the agent's own default, else the global value. The person can "
                        "still change or reset it later."
                    ),
                },
                "skills": _TRIGGER_SKILLS_PROPERTY,
                "mcp_servers": _MCP_SERVERS_PROPERTY,
                "include_lessons": {
                    "type": "boolean",
                    "description": (
                        "false keeps lessons out of the new session for its whole "
                        "life. Only for one that just reads and reports."
                    ),
                },
                "include_memory": {
                    "type": "boolean",
                    "description": (
                        "false keeps stored memory out of the new session for its "
                        "whole life. Put any fact it needs in `message`. Unset keeps "
                        "memory; agent.subagent_memory does not apply here."
                    ),
                },
                "message": {
                    "type": "string",
                    "description": (
                        "First message for the new session, delivered through "
                        "session_send's own path (same authorization, size limit and "
                        "'sent by' line), so its first turn starts on it. A message "
                        "session_send would refuse is refused here before any session "
                        "is opened. If the session opens but delivery fails, the reply "
                        "still gives the key plus the delivery error; the session is "
                        "kept, so you can session_send to it."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "session_fork",
        "description": "Open a NEW chat session that CARRIES the transcript of an existing one — "
        "the same thing as the dashboard's Fork button. The child holds a copy of "
        "the source's messages up to and including the fork point (the whole "
        "transcript by default), so it starts with the context already built "
        "instead of empty; use it to split a long investigation into several "
        "sessions that each know what was found so far. By default the source is "
        "YOUR OWN session. The child inherits the source's agent, model, memory "
        "store and mode, project and folder exactly as a human fork does — there "
        "is deliberately no agent, model or mode override here (a fork must stay "
        "inside the memory boundary its transcript came from); to open a session "
        "bound to a different agent use session_create. It starts IDLE: the copied "
        "messages are history, and no turn runs until you session_send into it or "
        "the person types. It appears in the user's sidebar like any other session, "
        "for them to read, take over and close. Returns its key; pass that as "
        "`target` to the other session tools.",
        "schema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": (
                        "The session to copy from: a session key from list_sessions, a "
                        "slot key, or its exact unique title. Omit to fork YOUR OWN "
                        "session. Forking another session requires the same "
                        "authorization as reading it with session_read_message, but "
                        "fenced callers (see session_handoff) reach only sessions they "
                        "created; neither a handoff nor agent.session_manager_chain "
                        "widens that; else not_creator."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": (
                        "Short name for the new session, shown in the sidebar. Omit to "
                        "start from `Fork of <source title>`, which is renamed "
                        "automatically after the first message a person sends the fork."
                    ),
                },
                "folder": {
                    "type": "string",
                    "description": (
                        "Sidebar folder to file the new session into — a folder id or a "
                        "'/'-separated human path, created if missing (mkdir -p). Omit to "
                        "leave it in the source's folder."
                    ),
                },
                "at_message_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Fork point: the position of the LAST message to carry, counting "
                        "the source's user and assistant messages from 0 (system and "
                        "tool rows are not counted). Messages after it are left behind. "
                        "Omit to carry the whole transcript."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "session_stop",
        "description": "Stop another session's in-flight turn — the same thing as pressing Stop "
        "in that tab. Use it when a peer session is working on something you now "
        "know is wrong or already done, and letting it finish would waste the run "
        "or make a conflicting change. The stop is cooperative and safe to "
        "re-send: a repeat within two minutes reports that the earlier stop is "
        "still in progress instead of escalating to a hard kill, so retrying a "
        "call that timed out cannot discard the target's queued messages. "
        "A stop card appears in the "
        "target's transcript so the person reading it sees what happened. Stopping "
        "discards the turn's work, so read the session first when you are not sure "
        "what it is doing.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _FENCED_TARGET_DESC,
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_end_wait",
        "description": "Wake a session you created that is sleeping in the `wait` tool, "
        "without cancelling its turn: the same thing as pressing End wait on "
        "its countdown. The target's wait returns a normal result that names "
        "your session as the one that ended it, and its turn carries on. Use "
        "it when the thing a worker is waiting for has already happened. "
        "Only sessions you created are reachable. "
        "Unlike session_stop nothing is discarded, and unlike session_send "
        "no text reaches the target. A target that is not waiting gets an "
        "informational reply, not an error, so there is nothing to retry. "
        "The wake lands on the target's next keepalive ping, within about "
        "five seconds.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Session key from list_sessions, or its exact title.",
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_retry",
        "description": "Re-run another session's last turn when it FAILED: it ended in an "
        "error (for example 'Request initialize timed out' at start) or with no "
        "reply. Does the same thing as pressing Resume in that tab: the session "
        "picks up its most recent request, and no second copy of the prompt is "
        "added. Use this instead of re-sending the prompt with session_send. "
        "Refused while the target is running, busy or has queued messages, and "
        "refused when its last turn finished normally or was stopped, so it "
        "cannot regenerate a good answer. After two failed starts in a row it is "
        "refused with session_start_repeat: the host needs attention, not a "
        "third retry.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _CREATOR_TARGET_DESC,
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_continue",
        "description": "Hand another session's thread back to its agent, the same as pressing "
        "Continue in that tab. Use it when a turn was cut short by a gateway "
        "restart or a killed process: such a turn leaves no error row and looks "
        "finished, so session_retry refuses it. The session is sent one of two "
        "fixed messages and the result says which: 'resumed' (its last turn was "
        "interrupted, pick it up) or 'continued' (its last turn ended cleanly, "
        "carry on). Takes no prompt text; to ask for something new use "
        "session_send. Refused while the target is running, busy or has queued "
        "messages, and after two failed session starts in a row "
        "(session_start_repeat).",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _CREATOR_TARGET_DESC,
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_set_model",
        "description": "Change the model and/or reasoning effort another session runs on; "
        "pass either or both. Only an IDLE session takes the change: if the "
        "target has a turn or sub-agents in flight the call fails with "
        "'session busy, model not changed' and nothing changes. To force it, "
        "stop the target with session_stop first, then retry. The change is "
        "applied when the target's next turn starts, after the same permission "
        "check runs again; if the target has become channel-linked or otherwise "
        "out of reach by then, the change is dropped. A model or effort the "
        "user picks in the meantime wins. The conversation is kept. 'auto', "
        "'Auto (decision model)' and sessions bound to a remote crew are refused.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _CREATOR_TARGET_DESC,
                },
                "model": {
                    "type": "string",
                    "description": (
                        "Model to switch to: a canonical key or provider id, e.g. "
                        "'sonnet' or 'opus'. 'auto' is owner-only. Omit it to keep "
                        "the target's model and change only reasoning_effort."
                    ),
                },
                "reasoning_effort": {
                    "type": "string",
                    "description": (
                        "Reasoning effort for the target, one of the five standard "
                        "levels: 'low', 'medium', 'high', 'xhigh', 'max'. Omit it to "
                        "keep the target's current level. Other levels, and going "
                        "back to the model's default, are set from the dropdown."
                    ),
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_reload",
        "description": "Relaunch the agent process of a session you created, the same thing as "
        "Reload session in that tab's menu. Use it after a change that a running "
        "session cannot see: a newly granted or enabled MCP server, an MCP "
        "config edit, or an agent-spec fix. The new process re-reads its agent "
        "spec, environment and MCP servers; the conversation is kept, and the "
        "target's transcript shows a notice naming your session. Only an IDLE "
        "session can be reloaded: a running or starting turn, queued messages "
        "or attached sub-agents fail with 'session busy, not reloaded' and "
        "nothing changes. You cannot reload yourself, and the agent, model and "
        "workspace stay as they are.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _CREATOR_TARGET_DESC,
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_set_color",
        "description": "Set the sidebar color of a session you created, so a "
        'conductor can group its workers at a glance. ``color`` is one of: "0" to '
        '"6", the seven palette swatches the sidebar color menu shows (they follow '
        'the viewer\'s theme), or "none" to clear the color. Custom hex colors and '
        "anything else are refused. Metadata only: the transcript, model and any "
        "running turn are untouched. This session itself and sessions you did not "
        "create are refused, including the person's own tabs.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _CREATOR_TARGET_DESC,
                },
                "color": {
                    "type": "string",
                    "description": '"0"-"6" palette swatch, or "none" to clear.',
                },
            },
            "required": ["target", "color"],
        },
    },
    {
        "name": "session_set_note",
        "description": "Leave a note in a session you created without starting a turn there: "
        "a note line in its transcript, which its next turn also reads once as "
        'background context labelled "session_set_note". A session that is '
        "running a turn gets the note when that turn ends. State facts, do not "
        "ask questions: a question rides along and may be answered on an "
        "unrelated turn. This session itself and sessions you did not create "
        "are refused, including the person's own tabs.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _CREATOR_TARGET_DESC,
                },
                "note": {
                    "type": "string",
                    "description": "The note text, a short declarative statement.",
                },
            },
            "required": ["target", "note"],
        },
    },
    {
        "name": "session_rename",
        "description": "Rename a live session's sidebar title: your own session, or one you "
        "may control with session_stop. A conductor uses it to relabel the "
        "workers it created as their work changes. The new title is final, the "
        "same as a manual rename: the automatic titler stops refreshing that "
        "session. Metadata only; the transcript, model and any running turn "
        "are untouched. A Bot or an agent-created session may rename "
        "only itself and sessions it created; a scheduled run may rename only "
        "sessions it created, never its own session. ARCHIVED (history) "
        "sessions are not addressable.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": (
                        "Session key (list_sessions) or title. Fenced callers (see "
                        "session_handoff) reach only sessions they created, and "
                        "themselves where allowed above; neither a handoff nor "
                        "agent.session_manager_chain widens that; else not_creator."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": (
                        "New title, 1-200 characters after surrounding whitespace is "
                        "stripped; no control characters."
                    ),
                },
            },
            "required": ["target", "title"],
        },
    },
    {
        "name": "session_generate_title",
        "description": "Regenerate the sidebar title of a live session YOU created, from its "
        "recent transcript, the same as the sidebar's 'Regenerate title' action. "
        "Costs one model call on the titling model and waits for it, so the "
        "reply carries the new title (or the unchanged one when the model had "
        "nothing better). The new title replaces the current one, including a "
        "title someone set by hand, and the automatic titler may revise it "
        "later. Only sessions this session created are reachable, never your "
        "own. One call per session every 5 minutes; a repeat inside that window "
        "is refused. To set an exact title instead, use session_rename.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _CREATOR_TARGET_DESC,
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_close",
        "description": "Close another session — the same thing as pressing the ✕ on that tab. "
        "The conversation is archived to history (session_revive brings it back); "
        "this is NOT a permanent delete, but it does dismiss the live tab and, "
        "if the target is mid-turn, cancels that turn first and discards its "
        "work. Use it to tidy up a peer session you created and are done with "
        "(a finished watcher, a workstream you handed off), not to interrupt one "
        "you might still need — for that, session_stop only cancels the turn and "
        "leaves the tab open. Read the session first when you are unsure what it "
        "is doing. You may also pass your OWN session key to close yourself once "
        "your one job is finished; that cancels this turn, so make it your last "
        "call and write anything the person should read before it.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _FENCED_TARGET_DESC,
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_revive",
        "description": "Bring an ARCHIVED (history) session back into the live sidebar — the "
        "mirror of session_close. The conversation reopens as a live tab with "
        "its full transcript, the same thing as clicking it in the History tab; "
        "nothing runs until someone sends it a message. Use it when a closed "
        "session is the right home for new work (an investigation to continue, "
        "a session to tag or file), then address it with the returned key: "
        "session_send, session_read_message, chat_folder_move_session and "
        "chat_tag_assign all work on it afterwards. A session that is already "
        "open is refused with its live key — just use that. Only dashboard "
        "sessions in the caller's own workspace are addressable; a Bot "
        "or agent-created session may revive only a session it created itself, verified against "
        "the gateway's crew-log lineage (on by default; refused ownership_unverified "
        "when the log is off, unseeded, or predates the session).",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": (
                        "The archived session: its slot key (``chat-7-...``), its "
                        "'dashboard:<slot>' session key, the transcript name "
                        "list_sessions reports, or its exact title when that title "
                        "is unique among archived sessions."
                    ),
                },
                "folder": {
                    "type": "string",
                    "description": (
                        "Sidebar folder to file the revived session into once it is live "
                        "— a folder id or a '/'-separated human path; missing path "
                        "segments are created (mkdir -p). "
                        "Filing is best-effort AFTER the revive has landed: the result's "
                        "`filed` says whether it happened, and a revive whose filing "
                        "failed still succeeds (the session is live, unfiled). Omit to "
                        "leave it where it was."
                    ),
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_history_list",
        "description": "List ARCHIVED (history) sessions the caller could bring back with "
        "session_revive, newest first: one row per session with the key "
        "session_revive takes, its title, when it was last active, and the "
        "folder it is filed in. Read-only. Use it to find the target before "
        "reviving, e.g. when asked to reopen last week's investigation in a "
        "folder. Only sessions session_revive would accept for this caller "
        "are listed: same workspace, not incognito or temporary, not "
        "app-scoped or channel-linked; a Bot or agent-created "
        "session sees only sessions it created itself (the same crew-log "
        "lineage check session_revive applies). Live sessions are not here; "
        "chat_folder_tree lists those.",
        "schema": {
            "type": "object",
            "properties": {
                "folder": {
                    "type": "string",
                    "description": (
                        "Only sessions filed in this sidebar folder: a folder id or "
                        "a '/'-separated human path from chat_folder_tree. Omit for "
                        "every folder and the unfiled ones."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Most rows to return (default 20). The reply says when more exist.",
                },
            },
        },
    },
    {
        "name": "session_send",
        "description": "Send a message into another session — the way to seed a session "
        "you just created with session_create, answer a question it "
        "raised, or correct it while it works. An idle target starts a "
        "turn on your message straight away. A BUSY target queues it for "
        "its next turn, unless you pass steer=true, which injects it into "
        "the turn already running so the target reads it mid-work; the "
        "result says which happened. The message lands in the target's "
        "transcript tagged as sent by your session, so the person reading "
        "it can tell it from their own typing. Use session_read_message "
        "afterwards to watch what the target did with it.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _FENCED_TARGET_DESC,
                },
                "message": {
                    "type": "string",
                    "description": (
                        "The message to deliver. It becomes the target's next "
                        "user-role turn, so write it as you would type into "
                        "that session's composer."
                    ),
                },
                "steer": {
                    "type": "boolean",
                    "description": (
                        "Cut into the target's RUNNING turn instead of waiting "
                        "for it to end. Use it when waiting wastes the work in "
                        "flight — the target is heading the wrong way, or the "
                        "thing it is working on is already done. Ignored when "
                        "the target is idle (the message starts a turn either "
                        "way), and when mid-turn injection is unavailable the "
                        "message is held and injected at its next tool boundary. "
                        "Default false."
                    ),
                },
            },
            "required": ["target", "message"],
        },
    },
    {
        "name": "work_dispatch",
        "description": "Dispatch one work item per call (several go in one block): "
        "work_ledger_record action=create, "
        "then session_create, then work_ledger_record action=bind, then "
        "session_send the seed. The seed is sent only after the bind succeeded, "
        "and only to the session this call opened, so no id is carried between "
        "calls. Returns the item_id and worker_session_key. On a failure it names "
        "the step (create, session_create, bind, seed), the route's refusal code, "
        "and what it cleaned up: a failed session_create closes the item, a failed "
        "bind closes the session and the item, and a failed seed cleans up nothing. "
        "outcome=outcome_unknown means a reply was lost, not that the step was "
        "refused. It never opens a work ledger: open yours first with "
        "work_ledger_record action=goal, or create is refused no_ledger. To bind an "
        "existing session instead, use the four calls one at a time.",
        "schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "What the item is, <= 200 chars, as action=create takes it.",
                },
                "acceptance": {
                    "type": "object",
                    "description": (
                        "The condition object, stored verbatim, as "
                        "work_ledger_record action=create takes it: its "
                        "acceptance argument lists the object for each kind."
                    ),
                },
                "agent": {
                    "type": "string",
                    "description": "The worker's agent, as session_create takes it.",
                },
                "agent_kind": {
                    "type": "string",
                    "enum": ["template"],
                    "description": "As session_create takes it.",
                },
                "folder": {
                    "type": "string",
                    "description": "Sidebar folder for the session, as session_create takes it.",
                },
                "session_title": {
                    "type": "string",
                    "description": "The session's sidebar title. Defaults to `title`.",
                },
                "seed": {
                    "type": "string",
                    "description": (
                        "The seed prompt: the item's whole contract, sent with "
                        "session_send once the bind succeeded."
                    ),
                },
                "model": {"type": "string", "description": "As session_create takes it."},
                "reasoning_effort": {
                    "type": "string",
                    "description": "As session_create takes it.",
                },
                "backend": {
                    "type": "string",
                    "description": (
                        "The harness the worker runs on, as session_create takes it. "
                        "A backend that cannot start here refuses the dispatch at "
                        "session_create, and the item is closed."
                    ),
                },
                "items": {
                    "type": "array",
                    "maxItems": 1000,
                    "items": {"type": "object"},
                    "description": (
                        "Batch: one {{name}} values object per item. A call names under "
                        f"{_TARGET_PATH_MAX_PATHS} paths in all (path, file_path, filePath, "
                        "targetFile keys, acceptance too): split a larger batch into calls."
                    ),
                },
                "retry_unbound": {
                    "type": "boolean",
                    "description": (
                        "Call again with the same templates: restarts the open batch "
                        "items that have no worker and no start queued."
                    ),
                },
                "skills": {
                    **_TRIGGER_SKILLS_PROPERTY,
                    "description": "As session_create takes it.",
                },
                "mcp_servers": {
                    **_MCP_SERVERS_PROPERTY,
                    "description": ("As session_create takes it. A refused list closes the item."),
                },
                "guidance": {
                    "type": "string",
                    "description": (
                        "A worker guidance name this chat allows (your turn lists "
                        "them), for agent=kirocrew-worker with agent_kind omitted or "
                        "template only: the worker gets that file's text after its prompt. "
                        "Omitted: the chat's default guidance, if any. Any other "
                        "name is refused and nothing is created."
                    ),
                },
            },
            "required": ["title", "acceptance", "agent", "seed"],
        },
    },
    {
        "name": "session_broadcast",
        "description": "Send ONE message to several peer sessions at once — the fan-out "
        "counterpart of session_send, for when the thing you have to say "
        "is true of every worker rather than of one. Name `targets` to reach a "
        "subset, or pass `all: true` to reach every session YOU created, "
        "which is the usual case for a conductor. A call with neither is "
        "refused and delivers nothing, so when your audience computes to "
        "nobody, skip the call. `mode` picks the delivery "
        "and is required, because the two are different instructions: "
        "`queue` waits for each target's current turn to end (use it for "
        "'the base moved, rebase before you push'), while `steer` cuts "
        "into every running turn so each target reads it mid-work (use it "
        "for 'stop, that issue is already fixed'). Every target is checked "
        "the same way a single session_send is, so this can reach nothing "
        "a session_send could not. PARTIAL DELIVERY IS NORMAL and the "
        "result says so per target: a session that was closed, went "
        "incognito, or belongs to an app is one refused row and the rest "
        "still get the message — read the rows rather than assuming all or "
        "nothing. Poll the targets afterwards with session_read_message, "
        "or take the roster with session_status.",
        "schema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": (
                        "The message every target receives. It becomes each "
                        "one's next user-role turn and is tagged as a "
                        "broadcast in their transcripts, so a worker can tell "
                        "an instruction its siblings also got from one aimed "
                        "at it alone. Write it so it is true for all of them."
                    ),
                },
                "mode": {
                    "type": "string",
                    "enum": ["queue", "steer"],
                    "description": (
                        "`queue`: each target runs the message when its "
                        "current turn ends (an idle one starts immediately). "
                        "`steer`: cut into the turn already running so the "
                        "target reads it mid-work; on an idle target it starts "
                        "a turn either way, and where injection is unavailable "
                        "it is held for the next tool boundary. No default — say which."
                    ),
                },
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Session keys or exact titles, as session_send takes "
                        "them. An empty list counts as no list, so it never "
                        "reaches anyone. A repeated target is delivered to "
                        "once. Give this or `all`, not both."
                    ),
                },
                "all": {
                    "type": "boolean",
                    "description": (
                        "`true` reaches every session you created. Use it "
                        "instead of `targets`, never together with it."
                    ),
                },
            },
            "required": ["message", "mode"],
        },
    },
    {
        "name": "session_status",
        "description": "List the sessions YOU stood up and what each one is doing right "
        "now — the roster a conductor patrols. Each live row's `activity` "
        "names its turn, turn admission, running or queued sub-agents, workflow, "
        "synthesis, "
        "preparation, compaction or automation. Its status is `working` "
        "when current execution is active, `queued` when an idle session "
        "has messages or sub-agents that will start on their own, "
        "`idle` (open and doing nothing — this is the one that needs a "
        "decision), `closed` (the crew log recorded a DELIBERATE tab close "
        "and the dashboard no longer holds it: a worker that FINISHED and "
        "closed its tab — ignore it, it carries `closed_at`), `lost` (the "
        "crew log remembers the session, the dashboard no longer holds it, "
        "and it did NOT close cleanly — a turn was still open, a process "
        "recycle or destroy tore it down, or its lifecycle could not be "
        "read: treat it as lost with the process that ran it and "
        "re-dispatch it), or `unknown` (birth metadata records that you "
        "created it, but neither a live session nor an attested crew-log "
        "edge exists — it was created and its fate is not recorded, so "
        "read it before you re-dispatch it). A row with "
        "`pending_approval: true` is parked on a tool approval a person "
        "must answer (`pending_approval_tool` names the tool when known): "
        "it still reads `working`, but waiting will not move it. `closed` "
        "and `lost` are the reason to use this instead of "
        "reading sessions one at a time: a worker that vanished is absent "
        "from any live list, so a live list cannot tell a worker that "
        "finished from one lost mid-task from one you never dispatched. "
        "Read both quality fields before "
        "trusting the count: `tree` describes the crew-log roster and "
        "`history` describes transcript birth metadata. For either one, "
        "`readable` means that source was read completely, `incomplete` "
        "means its rows may be missing, and `unreadable` means that "
        "durable source was unavailable. `roster_omitted` is separate "
        "again: it counts rows this reply dropped because the three "
        "sources' union exceeded the row bound, which no source's quality "
        "field describes. The result caveats each gap "
        "under its own source name. READ-only.",
        "schema": {"type": "object", "properties": {}},
    },
    {
        "name": "session_adopt",
        "description": "Take another session UNDER yours, so the sidebar shows it nested "
        "beneath this one and you are recorded as the session that holds "
        "it. The sessions THEY opened come with it, because the tree hangs "
        "on the session and not on a path. A session that already has a "
        "parent can be adopted, and the parent it had is kept in the "
        "record. You can adopt only a session you already manage: one you "
        "created and did not hand away, one that was handed to you, or, "
        "with `agent.session_manager_chain` on, one managed by a session "
        "you manage. Any other target is refused `not_creator`, including "
        "a session another conductor opened. To take that over, the "
        "session that manages it (or, with the chain on, a manager above "
        "it) must first hand it to you with session_handoff; if its "
        "manager is no longer open, no fenced caller can adopt it. An "
        "agent in a person's own tab, which no session created, is not "
        "held to this reach rule, except the Conductor while "
        "`agent.session_control` is off. Refused if the target is already "
        "above you in the tree, which would make a loop. Nothing about the "
        "target's work changes: it keeps its own conversation, its turns "
        "and its tools. session_release undoes it.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Session key from list_sessions, or its exact title.",
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_handoff",
        "description": "Hand a session you manage to ANOTHER session, which manages it from "
        "then on. Use it when the session that should run a worker is not the "
        "one that opened it: open a conductor, then hand each worker to it, and "
        "the conductor can send to, read, stop and close them. With "
        "`agent.session_manager_chain` off (the default), a fenced caller "
        "(see below) can no longer do those on a session it handed away; "
        "with it on, it keeps that reach while it still manages the new "
        "manager. Only the session that manages the target now may hand it "
        "over, and the recipient must be a session you also manage. The new "
        "manager cannot hand it back to you, because you manage the new "
        "manager and it does not manage you; that call is refused "
        "`not_creator`. A fenced caller takes direct management back only "
        "with the chain on, by handing the session to itself while it still "
        "manages the new manager; with it off, no fenced caller can. "
        "Fenced means a session an agent created, a Bot, a scheduled "
        "run, a channel session, or the Conductor while "
        "`agent.session_control` is off. An agent in a person's own tab is "
        "not fenced for send, read, stop, close and adopt; "
        "session_handoff still needs it to manage the target and the "
        "recipient, or it is refused `not_manager`. Who CREATED the session "
        "stays on the record, so the new manager cannot fork it or open "
        "sessions against your memory. With `bind` true it also moves the "
        "right to bind the session to work-ledger items; only the session "
        "that holds that right may pass it, and your own open item for that "
        "session is closed as abandoned unless it waits on a person.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Session key from list_sessions, or its exact title.",
                },
                "to": {
                    "type": "string",
                    "description": "The session that will manage the target: its key or exact title.",
                },
                "bind": {
                    "type": "boolean",
                    "description": "Also give the recipient the right to bind the target to its work-ledger items. Default false.",
                },
            },
            "required": ["target", "to"],
        },
    },
    {
        "name": "session_release",
        "description": "Let a session out from under its parent, so it stands on its own "
        "in the sidebar again. The counterpart of session_adopt, and the "
        "only way to undo one. You may release a session you hold, and you "
        "may release YOURSELF from whoever holds you — so a session whose "
        "conductor has stopped running is not stuck under it. Refused for a "
        "session that has no parent, and for one that hangs under somebody "
        "else. Sessions the released one holds stay with it: it keeps its "
        "own subtree and only its own edge upward goes.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": (
                        "Session key from list_sessions, or its exact title. Your "
                        "own key releases you from your parent."
                    ),
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_read_message",
        "description": "Read the tail of another session's transcript, plus whether it is still "
        "working. Use it to watch a peer session's progress: `wait`, then read — "
        "pass the ``next_since`` from the previous read back as ``since`` "
        "and you get only what arrived in between, so a poll loop does not re-read "
        "the same messages. ``running: false`` with nothing new means the target "
        "finished and is idle, which is the difference between 'not done yet' and "
        "'done'. ``pending_approval: true`` means the target is parked on a "
        "tool approval a person must answer (``pending_approval_tool`` names "
        "the tool when known); it stays ``running`` but will not progress "
        "until someone decides. READ-only: it never sends anything or changes "
        "the target's state.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": _FENCED_TARGET_DESC,
                },
                "limit": {
                    "type": "integer",
                    "description": "Max messages to return (default 20, max 100).",
                    "default": 20,
                },
                "since": {
                    "type": "integer",
                    "description": (
                        "Return messages from this index onward — pass the ``next_since`` from "
                        "your previous read to get only new ones. Omit for the newest tail."
                    ),
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_summary",
        "description": "Read another session's intent summary: the short digest the dashboard's "
        "summary panel shows (each goal with its status, progress and next steps, "
        "plus recurring project notes), and whether the session is still working. "
        "Use it on a patrol cycle to learn what a peer is doing without paging its "
        "transcript with session_read_message. It is a CACHED read and never spends "
        "a model call: the dashboard writes the summary at turn end, only when the "
        "operator has turned session summaries on, so it can be absent or `stale` "
        "(older than the latest turns). Fall back to session_read_message for "
        "anything newer or more exact. Authorized exactly as session_read_message "
        "is. READ-only.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Session key from list_sessions, or its exact title.",
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "session_queue",
        "description": "See and reorder the messages waiting in the queue of a session YOU manage "
        "(one you created, one handed to you with session_handoff, or, with "
        "agent.session_manager_chain on, one managed by a session you manage). "
        "session_send to a busy session queues the message (started: false); this is "
        "how you see where it sits and reorder your entries by priority. A correction to "
        "an earlier message should stay AFTER it, so the target reads it last. "
        "action=list returns the first 50 queued entries in run order (the "
        "rest are counted in `omitted`, not listed), each with its id, its position (0 "
        "runs next), a redacted excerpt and whether YOU queued it. action=move puts one "
        "entry at `position`; it applies ONLY to entries you queued with session_send: "
        "a person's queued message, or another session's, is never movable here. A "
        "move to an earlier position may pass only your own entries; a move later is "
        "always allowed. Entries queued before a gateway restart lose their sender "
        "stamp and list as not yours.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Session key from list_sessions, or its exact title.",
                },
                "action": {
                    "type": "string",
                    "enum": ["list", "move"],
                    "description": "list (default) or move.",
                    "default": "list",
                },
                "entry": {
                    "type": "string",
                    "description": "Queue entry id from action=list. Required for move.",
                },
                "position": {
                    "type": "integer",
                    "description": (
                        "move only: the 0-based position to put the entry at (0 runs next). "
                        "A position past the end moves it to the back."
                    ),
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "crew_list",
        "description": "Preview. List the remote crews registered on this hub: id, name, connection "
        "state, version match, a headroom snapshot (free memory and disk, load, "
        "open hub workers), its tags, and the crew's agent and model names. "
        "Read-only. Before your first crew or work_item call, read "
        "references/remote-dispatch.md in the goal-conductor skill's directory "
        "and follow it.",
        "schema": {
            "type": "object",
            "properties": {
                "logins": {
                    "type": "boolean",
                    "description": (
                        "Also show each crew's login states (gh, glab, az: valid, "
                        "expired or unknown), as requires.logins reads them. Slower: "
                        "each crew checks its logins first."
                    ),
                }
            },
        },
    },
    {
        "name": "worker_capabilities",
        "description": "Check, BEFORE you dispatch or tell the user something is unavailable, "
        "which MCP servers and skills the worker your next session_create or "
        "work_dispatch would open has. No query: its server names. query (a "
        "server, tool or skill name or keyword, e.g. 'slack'): yes or no for "
        "its servers and tools with the matches, the skills it can load, any "
        "this gateway has that the worker lacks, and how a missing skill is "
        "added. Read-only.",
        "schema": {
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": (
                        "The agent you will dispatch with, as you would pass it to "
                        "session_create. Omitted, the answer is for what session_create "
                        "with no agent opens: a Bot's chat or conducting worker gets "
                        "its Bot's worker, any other caller its own agent."
                    ),
                },
                "backend": {
                    "type": "string",
                    "description": "The worker's harness, as you would pass it to session_create.",
                },
                "query": {
                    "type": "string",
                    "description": "A server, tool or skill name or keyword to check for.",
                },
            },
        },
    },
    {
        "name": "work_grant_mcp",
        "description": "Add MCP servers to the worker an open item on your ledger is bound to, "
        "when that worker asked for them (a work_report question carrying "
        "mcp_request). Each name must be one [WORKER MCP] lists. It lands at the "
        "worker's turn boundary; the worker keeps its conversation and its item and "
        "is told. Closing the item takes the grant back.",
        "schema": {
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "description": "The worker's open item."},
                "servers": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 128},
                    "minItems": 1,
                    "maxItems": 16,
                    "description": "Server names to add, exactly as [WORKER MCP] lists them.",
                },
                "reason": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Why, kept in the audit record; the worker does not see it.",
                },
            },
            "required": ["item_id", "servers"],
        },
    },
    {
        "name": "session_run_queued",
        "description": "Run one of YOUR queued messages on a session you manage now, instead of "
        "after the turn in front of it: the queue card's Run now button. On a "
        "RUNNING target this STOPS the current turn, like session_stop: the turn's "
        "work is discarded, your message runs next (ahead of the rest of the queue, "
        "and even while the target's sub-agents are still out), and the rest of the "
        "queue is kept. On an IDLE target (one held by attached sub-agents) your "
        "message starts at once and nothing is stopped. `queue_id` is required: take "
        "it from session_queue's listing. Only an entry you queued with session_send "
        "qualifies; a person's queued message, or another session's, is refused. An "
        "idle target where a person is editing a queued message or a conversation "
        "reset is pending refuses it (queue_held); try again shortly. A "
        "stop card appears in the target's transcript. Safe to re-send: a repeat "
        "while the stop is still pending changes nothing and never hard-kills.",
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Session key from list_sessions, or its exact title.",
                },
                "queue_id": {
                    "type": "string",
                    "description": "Queue entry id from session_queue's listing.",
                },
            },
            "required": ["target", "queue_id"],
        },
    },
)

_BY_NAME: dict[str, dict[str, Any]] = {entry["name"]: entry for entry in _LISTINGS}


def listed(name: str) -> dict[str, Any]:
    """The ``name``, ``description`` and ``schema`` of the tool *name*, as ``Tool`` takes them.

    A row that names a tool with no entry here fails at import (``KeyError``).
    """
    entry = _BY_NAME[name]
    return {"name": entry["name"], "description": entry["description"], "schema": entry["schema"]}


def _tool_definitions() -> list[dict[str, Any]]:
    """The tool surface this server advertises, untitled; ``_list_tools`` titles it.

    The same entries ``Tool.descriptor`` builds for each row of the table.
    """
    return [
        {
            "name": entry["name"],
            "description": entry["description"],
            "inputSchema": copy.deepcopy(dict(entry["schema"])),
        }
        for entry in _LISTINGS
    ]


#: The runtime fabric's part of the surface. Off, each tool lists as main's: these
#: arguments and ``work_grant_mcp`` are left out, and work_dispatch's description is
#: main's (on, the trunk's, ``fabric_texts``).
_FABRIC_ARGS = {
    "session_create": ("mcp_servers",),
    "work_dispatch": ("items", "retry_unbound", "mcp_servers"),
}
_FABRIC_TOOLS = ("work_grant_mcp",)


def with_fabric_schema(tools: list[dict[str, Any]], on: bool) -> list[dict[str, Any]]:
    """*tools* as the runtime fabric's switch says (:data:`_FABRIC_ARGS`)."""
    for tool in tools:
        if on and tool["name"] == "work_dispatch":
            from kiro_crew import fabric_texts

            tool["description"] = fabric_texts.text("desc:work_dispatch", tool["description"])
        for name in () if on else _FABRIC_ARGS.get(tool["name"], ()):
            tool["inputSchema"]["properties"].pop(name, None)
    return [tool for tool in tools if on or tool["name"] not in _FABRIC_TOOLS]


def _list_tools() -> list[dict[str, Any]]:
    """The tool surface, unconditionally.

    Reaching this process at all means an agent spec referenced this server, so
    the assignment already happened; there is nothing left to gate here. The one
    conditional parts are the ``crew`` argument on the five session tools and the
    ``crew_list`` tool, advertised only while ``work_ledger.remote_dispatch`` is
    on, and ``backend`` on
    ``session_create`` / ``work_dispatch``, only while the ``session_harness``
    feature preview is on, ``guidance`` on ``work_dispatch``, only while the
    ``conductor_worker_guidance`` preview is on, and the runtime fabric's part
    (:func:`with_fabric_schema`), only while that switch is on.
    """
    from kiro_crew import worker_guidance
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.remote_dispatch import remote_dispatch_enabled
    from kiro_crew.session_harness_preview import session_harness_enabled, with_backend_schema

    crew = remote_dispatch_enabled()
    tools = with_crew_list(
        with_crew_schema(with_titles(SERVER_NAME, _tool_definitions()), crew), crew
    )
    tools = with_fabric_schema(tools, runtime_fabric_on())
    tools = with_backend_schema(tools, session_harness_enabled())
    return worker_guidance.with_guidance_schema(tools, worker_guidance.enabled())


def _redeem_pickup() -> None:
    """Redeem an enforced harness's one-time pickup, when this process carries one.

    As ``kirocrew-work`` does (``mcp_work_tool_list._redeem_pickup``): such a harness
    withholds the gateway secret, and listing the tools already reads this session's
    tool policy from the gateway.
    """
    from kiro_crew.agent_ipc_client import redeem_server_pickup

    redeem_server_pickup()


#: The server as ``initialize`` describes it. ``kiro_crew.mcp_dashboard.run_mcp_server``
#: passes the loop these same values, so the answers written before the handlers load
#: and the ones the loop writes after cannot differ.
SERVER = StdioServer(
    name=SERVER_NAME,
    version=SERVER_VERSION,
    list_tools=_list_tools,
    advertise_caller_identity=True,
    instructions=SESSION_CONTROL,
    # One backend serves every session: each call runs off the tool thread.
    reports_inflight=True,
    offload_calls=True,
    before_first_request=_redeem_pickup,
)
