"""The tool catalogue of the ``kirocrew-panel`` MCP server, and the server's declaration.

What ``tools/list`` returns and what ``initialize`` says about the server. Nothing here
imports a tool handler: an agent engine holds a session's first prompt until every MCP
server has listed its tools, so this is all the server loads before it answers
(``kiro_crew.mcp_shared_listing``), and what the gateway relays for it
(``kiro_crew.mcp_listing_relay``). The handlers stay in ``kiro_crew.mcp_panel``, which
reads every name here as its own.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import dashboard_agentic, mcp_panel_snapshot
from kiro_crew.dashboard_templates.page_look import PAGE_LOOK
from kiro_crew.mcp_shared_listing import StdioServer

SERVER_NAME = "kirocrew-panel"
SERVER_VERSION = "1.0.0"


def _tool_definitions() -> list[dict[str, Any]]:
    """The tool surface: publish a panel, and discover what can render it."""
    return [
        {
            "name": "panel_publish",
            "description": (
                "Publish what the human watching you should see for YOUR "
                "crew, stored for readers of GET /panel. The Dashboard tab "
                "shows it only if its page binds the published board; "
                "dashboard_fields says whether yours does. Send "
                "DATA, not layout: you "
                "pass a JSON object and name a template that renders it, so "
                "the panel keeps a stable shape across cycles and costs you a "
                "few hundred bytes instead of a screenful of markup. Call it "
                "once per cycle of long-running work, after you have decided "
                "what changed — a panel answers 'what is this agent holding, "
                "what is stuck, what needs me', so lead with the thing that "
                "needs a human and keep counters secondary. Each call REPLACES "
                "the whole panel: include everything still true, not just the "
                "delta. Use panel_templates first if you do not know which "
                "template ids exist; the `default` template renders any object "
                "without being told what the fields mean."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "data": {
                        "type": "object",
                        "description": (
                            "The state to render. Shape drives presentation in "
                            "the default template: a scalar becomes a stat "
                            "tile, an array of objects becomes a table, an "
                            "array of scalars a list, a nested object a "
                            "key/value block. Field names are shown to the "
                            "user, so name them for a reader "
                            "('waiting_on_you', not 'wf3')."
                        ),
                    },
                    "template": {
                        "type": "string",
                        "maxLength": 64,
                        "description": (
                            "Template id to render with. Defaults to "
                            "`default`, which handles any object. A bespoke "
                            "template exists for some agents — panel_templates "
                            "lists what is installed."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "maxLength": 200,
                        "description": (
                            "Short name for this panel (e.g. 'fleet — cycle "
                            "47'), used as the panel's heading when data carries "
                            "no title of its own."
                        ),
                    },
                },
                "required": ["data"],
            },
        },
        {
            "name": "panel_templates",
            "description": (
                "List the template ids panel_publish can render with, including "
                "any the operator installed themselves, and report which one "
                "your crew gets by default. Call it when you want a template "
                "other than your crew's own."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "dashboard_fields",
            "description": (
                "READ THIS BEFORE YOU WRITE. Lists every field of YOUR dashboard "
                "with its type and where its value comes from -- `fold` for a "
                "number the gateway reads out of your crew log, which you cannot "
                "write, and `agentic` for one you write yourself with "
                "dashboard_write. An agentic field shows its full shape (the keys "
                "each row must carry, the allowed values), its current value and, "
                "where this build marks out-of-date fields, its `stale_after_s`, "
                "which a page you save with dashboard_save can set on the field "
                "(`0` stops it being marked out of date); a "
                "fold field shows one summary line. It also returns your own MISTAKE BOOK: the "
                "writes of yours that were refused, grouped, with how many times "
                "you made each one and the field name that worked instead. Those "
                "are mistakes you made in earlier cycles and cannot remember, so "
                "reading them is the difference between fixing a wrong field name "
                "once and rediscovering it every cycle. Pass `names` to read only "
                "the fields you are about to write; the dashboard it describes is "
                "always your own."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "names": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 64,
                        "description": (
                            "Optional. Field names to read: only those fields and "
                            "the mistake-book rows about them come back. Leave it "
                            "out to read every field."
                        ),
                    },
                },
            },
        },
        {
            "name": "dashboard_types",
            "description": (
                "READ THIS BEFORE YOU COMPOSE A DASHBOARD. Lists every DATA TYPE "
                "you can bind a dashboard field to -- one per fold of your crew "
                "log -- and for each one: its name, the field shape inside it (so "
                "you can name a path instead of guessing one), which fold the "
                "value is folded from, and how far that fold has been folded for "
                "you right now. A field bound to a path this does not list draws "
                "nothing, so read the shape and copy the path out of it. Three "
                "things to read carefully: an `array` is where the shape STOPS, "
                "because a path cannot reach inside a list; an `opaque` object is "
                "keyed by an id nobody can list ahead of time (a model name, a "
                "subagent id), so a path below it may well work and this tool "
                "cannot promise it; and `folded_through: null` means that fold's "
                "position was NOT read, which is different from 0, meaning nothing "
                "has been folded yet. It is a pure read: nothing is written, "
                "staged or changed. Takes no arguments."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "dashboard_write",
            "description": (
                "Write ONE agentic field of your dashboard -- a number, phrase or "
                "series only you know, which the page then draws. Call "
                "dashboard_fields first if you do not know your field names and "
                "shapes; a write naming a field your template does not declare, a "
                "field the gateway fills from a fold, or a value of the wrong "
                "type or shape (an unknown key, a missing required key, a value "
                "outside an allowed list) is REFUSED, and the refusal names the "
                "fields or keys you could have used. Fix it from that list and call again; after "
                f"{dashboard_agentic.AGENTIC_RETRY_BUDGET} tries, ask the human "
                "instead of guessing further. Each write replaces that one field "
                "and leaves the others alone, so report the number you just "
                "learned rather than restating the whole dashboard. Every refusal "
                "is recorded in your mistake book, which dashboard_fields hands "
                "back -- so the same wrong guess next cycle is one you were "
                "already told about. To EMPTY an array or object field, pass "
                "`clear: true` and no `value`: an MCP client can drop `value: []` "
                "or `value: {}` from the call before it reaches this tool, while a "
                "boolean arrives intact."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "field": {
                        "type": "string",
                        "maxLength": 64,
                        "description": (
                            "The agentic field to fill, exactly as dashboard_fields " "names it."
                        ),
                    },
                    "value": {
                        "description": (
                            "The value, of the type the field declares. A `number` "
                            "field takes a number and not a string holding one; a "
                            "`boolean` field takes true or false and not 1; an "
                            "`array` field takes the whole series and the page's own "
                            "script walks it. Required unless `clear` is true."
                        ),
                    },
                    "clear": {
                        "type": "boolean",
                        "description": (
                            "true empties the field: an `array` field gets `[]` and "
                            "an `object` field gets `{}`. Use it instead of "
                            "`value: []` or `value: {}`, and leave `value` out."
                        ),
                    },
                },
                "required": ["field"],
            },
        },
        {
            "name": "dashboard_save",
            "description": (
                "SAVE a draft of your Bot's Dashboard page. dashboard_apply "
                "puts it live separately. A page has three declarations; this saves all "
                "three at once: a "
                "`model` naming the fields the page holds and where each value "
                "comes from, a `view` holding the page itself as inline HTML, and a "
                "`theme` of tokens. Read dashboard_fields first -- it tells you "
                "the page in force -- and tell the person what you are changing, "
                "because the page is theirs. A field reads either from a crew-log fold "
                '(`{"fold": <name>, "path": <dotted keys>}`, filled by the '
                'gateway) or from you (`{"agentic": true}`) -- never a number you '
                "type into the layout, which would be true only at the moment you "
                "typed it. The "
                "data types come from a CLOSED catalog, so a "
                "package naming one that does not exist is refused and the refusal "
                "lists the ones that do: recompose from that list. NAME YOUR FIELDS "
                "FOR A READER -- `open_prs`, not a token. A name a "
                "redactor would mask is refused, because a name is a key the page "
                "joins its cells by and cannot be rewritten on the way out; the "
                "refusal tells you which position to rename. Values never version "
                "and never belong in a package. This call STORES the page as your "
                "own dashboard package; dashboard_apply with no arguments then puts "
                "it live as a new version -- no preview step. Once live, "
                "dashboard_write keeps working on its agentic fields and "
                "dashboard_fields lists them. To go back, dashboard_rollback to the "
                "version you were on -- a template version brings the template "
                "page back."
                " A page you write as `view.html` is RUN once by the gateway over a "
                "SYNTHETIC copy of your Bot's current data (the same shape with "
                "invented values, so a page never sees the record; a key is kept only if "
                "your page spells it out or the dashboard type catalog lists it), and the "
                "reply carries a `verification` block: `passed`, `failed` with each script "
                "error and the `view.html` line and column it was thrown at, `timed_out` "
                "when the run hit its time limit, or `skipped` with the reason. Fix a "
                "failed page and save again BEFORE you dashboard_apply it. The run is "
                "offline: a library the page loads from the CDN allowlist is not fetched, "
                "and a page whose script stops at that library's name is `failed`: the "
                "Dashboard tab loads no CDN script either, so ship the library in "
                "`view.html` as inline script. "
                "The page is checked as the dashboard shows it: the gateway's "
                "secret filter rewrites text in a page that looks like a key (a long run "
                "of letters and digits can), and when it did the reply says how many "
                "places and which line the first is on. One page is checked at a time "
                "across the gateway, so a save that finds it busy, or a machine short of "
                "memory, is `skipped` and does not wait. The save waits for the run, "
                "usually about a second and never more than about twelve."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "model": {
                        "type": "object",
                        "description": (
                            "The fields the page holds, as "
                            '`{"types": {<field_name>: {...}}}`. Each field names '
                            "a data type (`number`, `text`, `bool`, `timestamp`, "
                            "`enum`, `array`, `object`) and a `source`, and may carry "
                            "a `label` and `description`. Read a whole array or object "
                            "in script; dashboard_types supplies row keys. A verified "
                            "project snapshot can use an agentic source, with its "
                            "source and observation time shown on the page. An agentic "
                            "field may carry `stale_after_s`: how many seconds a written "
                            "value stays current (a day when left out). Where this build "
                            "marks out-of-date fields, the page then marks it and a "
                            "running wake job can start a turn asking you to write it; "
                            "`0` never goes out of date, for a value whose work is "
                            "finished. Field names are lowercase letters, digits and "
                            "underscores."
                        ),
                    },
                    "view": {
                        "type": "object",
                        "description": (
                            'The page, as `{"html": "..."}`: inline HTML, CSS and script. '
                            + PAGE_LOOK
                            + " Text cells can use "
                            '`data-dashboard-field="<name>"`; drawings subscribe through '
                            "window.kirocrew.subscribe. Every field is declared in the "
                            "model, but a script-only field needs no text cell or hidden "
                            "sink. The dashboard skill covers the frame and design."
                        ),
                    },
                    "view_file": {
                        "type": "string",
                        "description": (
                            "Instead of `view`, an absolute path to the page's HTML "
                            "file, for a page too large to send in one call. The "
                            "file must be inside your working directory or your "
                            "$KIROCREW_SCRATCH directory; the gateway reads it and "
                            "saves it as view.html. Send `view` or `view_file`, not both."
                        ),
                    },
                    "theme": {
                        "type": "object",
                        "description": (
                            'Look, as `{"tokens": {"--name": "value"}}`, with an '
                            'optional `"css"` string. Host variables and custom '
                            "properties are both available; pair surfaces and text "
                            "for light and dark. A texture or wallpaper in `css` is an "
                            'inline data: URL (url("data:image/svg+xml,...")); an '
                            "address that needs the network is refused. Omitting theme or "
                            "tokens stores an empty tokens object. The page can still "
                            "define its own complete design in view.html."
                        ),
                    },
                    "refresh": {
                        "type": "array",
                        "maxItems": 4,
                        "items": {"type": "object"},
                        "description": (
                            "Optional refresh scripts that keep outside data (CI, "
                            "tickets) current with no model turn. Leave it out to "
                            "keep the stored ones; pass [] to remove them. Each is "
                            '`{"type", "every_min", "script"}`: `script` is Python '
                            "source defining `def refresh(ctx)` that calls "
                            "`ctx.crew_log_append(<type>, data, max_age_s=...)`; the "
                            "page binds `custom.latest.<type>`. It runs every "
                            "`every_min` minutes (5-1440) and on each Heartbeat, once "
                            "the page is applied and "
                            "its owner has turned it on in Schedule (a new or "
                            "changed script waits for that): it is versioned with "
                            "the page."
                        ),
                    },
                    "summaries": {
                        "type": "array",
                        "maxItems": 4,
                        "items": {"type": "object"},
                        "description": (
                            "Optional summaries of your refresh data; leave it out to "
                            "keep them, [] removes them. Each is "
                            '`{"name", "from": [refresh types], "prompt"}` (up to 400 '
                            "characters). Crew writes `custom.latest.<name>.data.text`, "
                            "calling a model only when that data changed, at most 24 "
                            "calls an hour for all of them, once your owner turns each on."
                        ),
                    },
                    "widgets": {
                        "type": "array",
                        "maxItems": 4,
                        "items": {"type": "object"},
                        "description": (
                            "Optional phone home-screen widgets for this page, shown "
                            "to the Bot's owner only. Leave it out to keep the stored "
                            "widgets; pass [] to remove them. Up to 4 widgets, each "
                            '`{"id", "title", "sizes", "blocks", "tap"}`: `id` is '
                            "lowercase letters, digits and '-' (at most 32, unique, "
                            "never `status`); `title` 1-40 characters; `sizes` a subset "
                            "of `small`, `medium`, `large`; `tap` only "
                            '`{"open": "bot"}` (the default); 1-6 `blocks`, most '
                            "important first (small draws 2, medium 4). A block's "
                            "`type` is `title` (`text` or `field`), `metric` (`label`, "
                            "`field`, `format`, `unit`, `warn_at`, `bad_at`, "
                            "`higher_is_worse`), `list` (`label`, `field`, `item_text`, "
                            "`item_detail`, `max_items` 1-5), `progress` (`label`, "
                            "`field`, `total` or `total_field`), `sparkline` (`label`, "
                            "`field`, `point`, `max_points` 2-48) or `status` (`label`, "
                            "`field`, `tones` mapping values to ok/warn/bad/idle). "
                            "`field` names a field of this `model.types`; a widget "
                            "holds no HTML and no values, and the phone shows every "
                            "string as plain text. An example and the block table "
                            "follow."
                        ),
                    },
                },
                "required": ["model"],
            },
        },
        {
            "name": "dashboard_templates",
            "description": (
                "List or SEARCH the dashboard pages this gateway can give your "
                "Bot, and say which one it is on now. Pass `query` to "
                "search; it matches a template's name and description AND the "
                "fold paths its fields read, so asking for `cost` finds the page "
                "that shows a usage number whether or not its author used that "
                "word. Omit `query` for all of them. This is the FIRST step of "
                "'show me another one': list, then dashboard_apply with the "
                "`template_id` that fits. dashboard_preview it first only when the "
                "person asks to look."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "maxLength": 200,
                        "description": (
                            "What the page should show, in the person's own words. "
                            "Every word must match somewhere in the template."
                        ),
                    },
                },
            },
        },
        {
            "name": "dashboard_preview",
            "description": (
                "Stage one of this gateway's templates for the person to LOOK at. "
                "NOTHING IS RECORDED: their current page is untouched, no version "
                "is written, and the answer carries a link they open to see it. "
                "Name a `template_id` from dashboard_templates -- that is the only "
                "argument. A preview is OPTIONAL, never a step before applying: use "
                "it only when the person asks to look first. dashboard_apply with "
                "the `template_id` puts it live. A page you composed yourself is "
                "saved with dashboard_save, not previewed here."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "template_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "A template id dashboard_templates listed.",
                    },
                },
                # NOT declared required, even though it is the only argument and an
                # absent one is refused. A schema-level requirement is reported as a
                # missing field, and the call this surface most needs to explain is the
                # one that sent a `manifest` and `html` instead -- that caller has to
                # read why its page cannot render, not which key it left out.
            },
        },
        {
            "name": "dashboard_apply",
            "description": (
                "Put a page live on your Bot's Dashboard, now, as a new "
                "version -- there is no preview step. Pass a `template_id` from "
                "dashboard_templates to use a shipped or operator page, or pass "
                "nothing to put live the page you saved with dashboard_save. Every "
                "earlier version stays on disk, so dashboard_rollback goes back in "
                "one call. Tell the person what you changed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "template_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": (
                            "A template id dashboard_templates listed. Omit it to "
                            "put live the page you saved with dashboard_save."
                        ),
                    },
                },
            },
        },
        {
            "name": "dashboard_rollback",
            "description": (
                "Go BACK to an earlier version of your Bot's page -- the "
                "answer to the person saying 'go back'. A version can be a template "
                "page or a page you saved with dashboard_save, and the one you "
                "restore is the one that draws. dashboard_fields lists the "
                "versions you can still reach; a version the store has dropped is "
                "refused, so read that list rather than guessing. A rollback moves "
                "FORWARD: restoring version 1 over version 2 writes version 3, so "
                "nothing is lost and you can roll back again."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "to_version": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            "The version to restore, from dashboard_fields' list of "
                            "the ones a rollback can reach."
                        ),
                    },
                },
                "required": ["to_version"],
            },
        },
        mcp_panel_snapshot.TOOL_DEFINITION,
    ]


def _list_tools() -> list[dict[str, Any]]:
    """The tool surface, with one conditional part.

    Reaching this process at all means an agent spec referenced the set, so the
    assignment already happened and there is nothing left to gate here, except
    ``widgets`` on ``dashboard_save``, advertised only while the ``widgets``
    feature preview is on (``widgets_preview``).
    """
    from kiro_crew.widgets_preview import widgets_enabled, with_widgets_schema

    return with_widgets_schema(_tool_definitions(), widgets_enabled())


def _redeem_pickup() -> None:
    """Redeem an enforced harness's one-time pickup, when this process carries one.

    As ``kirocrew-work`` does (``mcp_work_tool_list._redeem_pickup``): such a harness
    withholds the gateway secret, and listing the tools already reads this session's
    tool policy from the gateway.
    """
    from kiro_crew.agent_ipc_client import redeem_server_pickup

    redeem_server_pickup()


#: The server as ``initialize`` describes it. ``kiro_crew.mcp_panel.run_mcp_server``
#: passes the loop these same values, so the answers written before the handlers load
#: and the ones the loop writes after cannot differ.
SERVER = StdioServer(
    name=SERVER_NAME,
    version=SERVER_VERSION,
    list_tools=_list_tools,
    advertise_caller_identity=True,
    # One backend serves every session: each call runs off the tool thread.
    offload_calls=True,
    before_first_request=_redeem_pickup,
)
