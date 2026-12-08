#!/usr/bin/env python3
"""A2UI 1.0 sample MCP server that renders through MCP Apps.

A small stdio MCP server, Python standard library only. Its tools return A2UI
1.0 surfaces (JSON, from the basic catalog) and one `ui://` app that draws them
with the official A2UI web renderer. No agent HTML or script reaches the host:
the app is the fixed page below, and the tools only send data.

    a2ui_feedback_form   model tool   returns an interactive form surface
    a2ui_submit_feedback app-only     the form's Submit button calls this
    a2ui_read_feedback   model tool   reads the last submission back to the agent
    a2ui_status_card     model tool   returns a read-only status card surface

The server opens no listening socket and makes no network request. Only the
rendered page, inside the dashboard's sandboxed iframe, loads the renderer from
https://esm.sh at render time (pinned below). Nothing is vendored. The renderer
packages @a2ui/lit and @a2ui/web_core are Apache-2.0, https://a2ui.org.

Guide: docs/guides/a2ui-sample-mcp-server.md
"""

from __future__ import annotations

import json
import sys

PROTOCOL_VERSION = "2024-11-05"
APP_URI = "ui://a2ui-sample/app.html"
APP_MIME = "text/html;profile=mcp-app"
A2UI_MIME = "application/a2ui+json"
A2UI_VERSION = "1.0"
CATALOG_ID = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"

# The renderer the page loads from esm.sh. Bump both together, then re-run the
# guide's check: a floating version would change what renders under you.
RENDERER_VERSION = "0.17.0"
ESM = "https://esm.sh"

FORM_SURFACE = "feedback_form"
STATUS_SURFACE = "status_card"

RATINGS = ("great", "okay", "poor")
STATES = ("operational", "degraded", "outage")
MAX_TEXT = 2000
MAX_DETAILS = 10

# The last submission of each chat, read back by a2ui_read_feedback. In memory
# only: it is gone when the server stops, and nothing is written to disk.
#
# Kiro Crew can share one server process between chats, so a submission is kept
# under the chat that made it: the gateway names the chat on every tools/call in
# _meta["kirocrew.caller"].sessionKey once the server advertises the
# kirocrew.caller-identity capability (below). Without that block (another host,
# or a server run by hand) there is one client per process, keyed "".
CALLER_META_KEY = "kirocrew.caller"
CALLER_CAPABILITY_KEY = "kirocrew.caller-identity"
MAX_SESSIONS = 64
_submissions: dict[str, dict] = {}

APP_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  html { color-scheme: light dark; }
  body { margin: 0; padding: 12px; font-family: system-ui, sans-serif; }
  #notice { margin: 8px 0 0; font-size: 13px; color: #b3261e; }
  #notice:empty { display: none; }
</style>
</head>
<body>
<main id="surfaces"></main>
<p id="notice" role="alert"></p>
<script type="module">
import {MessageProcessor} from "@@ESM@@/@a2ui/web_core@@@VERSION@@";
import {basicCatalog} from "@@ESM@@/@a2ui/web_core@@@VERSION@@/catalogs/basic/v1";
import "@@ESM@@/@a2ui/lit@@@VERSION@@";

const A2UI_MIME = "@@A2UI_MIME@@";
const surfaces = document.getElementById("surfaces");
const notice = document.getElementById("notice");
const pending = new Map();
let nextId = 1;

// MCP Apps (SEP-1865) is JSON-RPC over postMessage to the host window.
function post(msg) { window.parent.postMessage({jsonrpc: "2.0", ...msg}, "*"); }
function request(method, params) {
  const id = nextId++;
  return new Promise((resolve, reject) => {
    pending.set(id, {resolve, reject});
    post({id, method, params});
  });
}

function applyResult(result) {
  for (const block of (result && result.content) || []) {
    const res = block.type === "resource" && block.resource;
    if (res && res.mimeType === A2UI_MIME && typeof res.text === "string") {
      processor.processMessages(JSON.parse(res.text));
    }
  }
}

const processor = new MessageProcessor([basicCatalog], async (action) => {
  notice.textContent = "";
  try {
    const result = await request("tools/call", {name: action.name, arguments: action.context});
    if (result.isError) {
      notice.textContent = (result.content || []).map((c) => c.text || "").join(" ");
    } else {
      applyResult(result);
    }
  } catch (err) {
    notice.textContent = (err && err.message) || "The call failed.";
  }
});

processor.onSurfaceCreated((surface) => {
  const el = document.createElement("a2ui-surface");
  el.surface = surface;
  surfaces.replaceChildren(el);
});

function applyTheme(theme) {
  document.documentElement.classList.toggle("a2ui-dark", theme === "dark");
  document.documentElement.classList.toggle("a2ui-light", theme === "light");
}

window.addEventListener("message", (event) => {
  if (event.source !== window.parent) return;
  const msg = event.data;
  if (!msg || msg.jsonrpc !== "2.0") return;
  if (msg.method === "ui/notifications/tool-result") {
    applyResult(msg.params);
  } else if (msg.method === "ui/notifications/host-context-changed") {
    applyTheme(msg.params && msg.params.theme);
  } else if (msg.id !== undefined && pending.has(msg.id)) {
    const {resolve, reject} = pending.get(msg.id);
    pending.delete(msg.id);
    if (msg.error) reject(new Error(msg.error.message)); else resolve(msg.result);
  }
});

new ResizeObserver(() => {
  post({method: "ui/notifications/size-changed",
        params: {width: document.body.scrollWidth, height: document.body.offsetHeight}});
}).observe(document.body);

const init = await request("ui/initialize", {
  protocolVersion: "2026-01-26",
  appInfo: {name: "a2ui-sample", version: "1.0.0"},
  appCapabilities: {},
});
applyTheme(init && init.hostContext && init.hostContext.theme);
post({method: "ui/notifications/initialized", params: {}});
</script>
</body>
</html>
""".replace("@@ESM@@", ESM).replace("@@VERSION@@", RENDERER_VERSION).replace("@@A2UI_MIME@@", A2UI_MIME)


def feedback_form_messages() -> list[dict]:
    """The form surface: three inputs, a checkbox and a Submit button.

    The Submit button's event name is the app-only tool's name, and its context
    binds the form fields, so the renderer sends their current values.
    """
    components = [
        {"id": "root", "component": "Card", "child": "form_column"},
        {
            "id": "form_column",
            "component": "Column",
            "children": [
                "form_title", "name_field", "rating_picker", "comment_field",
                "contact_box", "submit_button", "result_text",
            ],
        },
        {"id": "form_title", "component": "Text", "text": "Send feedback"},
        {"id": "name_field", "component": "TextField", "label": "Your name",
         "value": {"@path": "/form/name"}},
        {
            "id": "rating_picker", "component": "ChoicePicker",
            "label": "How was it?", "variant": "mutuallyExclusive", "displayStyle": "chips",
            "options": [{"label": r.capitalize(), "value": r} for r in RATINGS],
            "value": {"@path": "/form/rating"},
        },
        {"id": "comment_field", "component": "TextField", "label": "Comments",
         "variant": "longText", "value": {"@path": "/form/comment"}},
        {"id": "contact_box", "component": "CheckBox", "label": "You may contact me",
         "value": {"@path": "/form/contact"}},
        {"id": "submit_label", "component": "Text", "text": "Submit"},
        {
            "id": "submit_button", "component": "Button", "variant": "primary",
            "child": "submit_label",
            "action": {"event": {"name": "a2ui_submit_feedback", "context": {
                "name": {"@path": "/form/name"},
                "rating": {"@path": "/form/rating"},
                "comment": {"@path": "/form/comment"},
                "contact": {"@path": "/form/contact"},
            }}},
        },
        {"id": "result_text", "component": "Text", "text": {"@path": "/result"}},
    ]
    return [
        {"version": A2UI_VERSION,
         "createSurface": {"surfaceId": FORM_SURFACE, "catalogId": CATALOG_ID}},
        {"version": A2UI_VERSION,
         "updateComponents": {"surfaceId": FORM_SURFACE, "components": components}},
        {"version": A2UI_VERSION,
         "updateDataModel": {"surfaceId": FORM_SURFACE, "path": "/", "value": {
             "form": {"name": "", "rating": ["great"], "comment": "", "contact": False},
             "result": "",
         }}},
    ]


def status_card_messages(title: str, state: str, details: list[tuple[str, str]]) -> list[dict]:
    """A read-only card: a title, the state, then label/value rows.

    No Icon component: it draws with an icon font, and the MCP Apps CSP loads no
    fonts from outside the dashboard, so the icon name would show as plain text.
    """
    row_ids = []
    components = [
        {"id": "root", "component": "Card", "child": "card_column"},
        {"id": "header_title", "component": "Text", "text": title},
        {"id": "state_text", "component": "Text", "variant": "caption",
         "text": f"Status: {state}"},
        {"id": "divider", "component": "Divider"},
    ]
    for i, (label, value) in enumerate(details):
        components += [
            {"id": f"detail_{i}_label", "component": "Text", "variant": "caption", "text": label},
            {"id": f"detail_{i}_value", "component": "Text", "text": value},
            {"id": f"detail_{i}_row", "component": "Row", "justify": "spaceBetween",
             "children": [f"detail_{i}_label", f"detail_{i}_value"]},
        ]
        row_ids.append(f"detail_{i}_row")
    components.append({
        "id": "card_column", "component": "Column",
        "children": ["header_title", "state_text", "divider", *row_ids],
    })
    return [
        {"version": A2UI_VERSION,
         "createSurface": {"surfaceId": STATUS_SURFACE, "catalogId": CATALOG_ID}},
        {"version": A2UI_VERSION,
         "updateComponents": {"surfaceId": STATUS_SURFACE, "components": components}},
    ]


def _a2ui_block(uri: str, messages: list[dict]) -> dict:
    return {"type": "resource",
            "resource": {"uri": uri, "mimeType": A2UI_MIME, "text": json.dumps(messages)}}


def _clip(value, limit: int = MAX_TEXT) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _result_text(path_value: str) -> list[dict]:
    return [{"version": A2UI_VERSION,
             "updateDataModel": {"surfaceId": FORM_SURFACE, "path": "/result", "value": path_value}}]


# The result names the app as well as the tool definition: a host that did not read
# tools/list still renders it (SEP-1865 allows either).
_UI_META = {"ui": {"resourceUri": APP_URI}}


def _caller_session(params: dict) -> str:
    """The chat this call came from, as the gateway named it, or "" if none did."""
    meta = params.get("_meta")
    block = meta.get(CALLER_META_KEY) if isinstance(meta, dict) else None
    key = block.get("sessionKey") if isinstance(block, dict) else None
    return key if isinstance(key, str) else ""


def call_feedback_form(_args: dict, _session: str) -> dict:
    return {"_meta": _UI_META, "content": [
        {"type": "text", "text": "Showing the feedback form. The submission can be read "
                                 "with a2ui_read_feedback once the person has pressed Submit."},
        _a2ui_block("a2ui://feedback-form", feedback_form_messages()),
    ]}


def call_submit_feedback(args: dict, session: str) -> dict:
    """App-only: validate the submitted form values and keep them for this chat."""
    name = _clip(args.get("name"), 100).strip()
    rating = args.get("rating")
    rating = rating[0] if isinstance(rating, list) and rating else rating
    if not name:
        message = "Please enter your name."
    elif rating not in RATINGS:
        message = "Please pick a rating."
    else:
        message = ""
    if message:
        return {"content": [_a2ui_block("a2ui://feedback-form/result", _result_text(message))]}
    _submissions.pop(session, None)
    while len(_submissions) >= MAX_SESSIONS:
        _submissions.pop(next(iter(_submissions)))
    _submissions[session] = {
        "name": name,
        "rating": rating,
        "comment": _clip(args.get("comment")),
        "contact": args.get("contact") is True,
    }
    return {"content": [
        {"type": "text", "text": "Feedback saved."},
        _a2ui_block("a2ui://feedback-form/result", _result_text(f"Thanks, {name}. Feedback saved.")),
    ]}


def call_read_feedback(_args: dict, session: str) -> dict:
    submission = _submissions.get(session)
    if submission is None:
        return {"content": [{"type": "text", "text": "No feedback has been submitted yet."}]}
    return {
        "content": [{"type": "text", "text": json.dumps(submission)}],
        "structuredContent": submission,
    }


def call_status_card(args: dict, _session: str) -> dict:
    title = _clip(args.get("title"), 100) or "Build pipeline"
    state = args.get("state") if args.get("state") in STATES else "operational"
    raw = args.get("details")
    details = [
        (_clip(d.get("label"), 100), _clip(d.get("value"), 200))
        for d in (raw if isinstance(raw, list) else [])[:MAX_DETAILS]
        if isinstance(d, dict)
    ] or [("Region", "us-east-1"), ("Last deploy", "12 minutes ago"), ("Open incidents", "0")]
    return {"_meta": _UI_META, "content": [
        {"type": "text", "text": f"Showing the status card: {title} is {state}."},
        _a2ui_block("a2ui://status-card", status_card_messages(title, state, details)),
    ]}


def _tool(name: str, description: str, properties: dict, handler, visibility, ui: bool) -> dict:
    meta = {"visibility": visibility}
    if ui:
        meta["resourceUri"] = APP_URI
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties},
        "_meta": {"ui": meta},
        "_handler": handler,
    }


TOOLS = [
    _tool("a2ui_feedback_form",
          "Show an interactive feedback form to the person. Takes no arguments.",
          {}, call_feedback_form, ["model"], True),
    _tool("a2ui_submit_feedback",
          "App-only: called by the form's Submit button with the form values.",
          {"name": {"type": "string"},
           "rating": {"type": "array", "items": {"type": "string", "enum": list(RATINGS)}},
           "comment": {"type": "string"}, "contact": {"type": "boolean"}},
          call_submit_feedback, ["app"], False),
    _tool("a2ui_read_feedback",
          "Read back the last feedback the person submitted through the form.",
          {}, call_read_feedback, ["model"], False),
    _tool("a2ui_status_card",
          "Show a read-only status card. All arguments are optional.",
          {"title": {"type": "string"},
           "state": {"type": "string", "enum": list(STATES)},
           "details": {"type": "array", "items": {"type": "object", "properties": {
               "label": {"type": "string"}, "value": {"type": "string"}}}}},
          call_status_card, ["model"], True),
]
_HANDLERS = {t["name"]: t["_handler"] for t in TOOLS}


def _listed_tools() -> list[dict]:
    return [{k: v for k, v in t.items() if k != "_handler"} for t in TOOLS]


def handle(msg: dict) -> dict | None:
    """Answer one JSON-RPC message; None for a notification."""
    msg_id = msg.get("id")
    if msg_id is None:
        return None
    method = msg.get("method")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    def ok(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok({
            "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {}, "resources": {},
                             "experimental": {CALLER_CAPABILITY_KEY: {"schemaVersion": 1}}},
            "serverInfo": {"name": "a2ui-sample", "version": "1.0.0"},
        })
    if method == "tools/list":
        return ok({"tools": _listed_tools()})
    if method == "tools/call":
        name = params.get("name")
        handler = _HANDLERS.get(name) if isinstance(name, str) else None
        if handler is None:
            return err(-32602, f"unknown tool {name!r}")
        arguments = params.get("arguments")
        return ok(handler(arguments if isinstance(arguments, dict) else {}, _caller_session(params)))
    if method == "resources/list":
        return ok({"resources": [{"uri": APP_URI, "name": "A2UI sample app", "mimeType": APP_MIME}]})
    if method == "resources/read":
        if params.get("uri") != APP_URI:
            return err(-32002, f"unknown resource {params.get('uri')!r}")
        return ok({"contents": [{
            "uri": APP_URI, "mimeType": APP_MIME, "text": APP_HTML,
            "_meta": {"ui": {"csp": {"resourceDomains": [ESM], "connectDomains": [ESM]}}},
        }]})
    if method == "ping":
        return ok({})
    return err(-32601, f"method {method!r} not found")


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        reply = handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
