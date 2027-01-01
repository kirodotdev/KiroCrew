# MCP Apps

Kiro Crew renders **MCP Apps** natively: when an MCP tool returns a `ui://` resource
alongside its text, the dashboard mounts that resource as a live, interactive
component in the chat instead of showing you a wall of JSON. Ask for a diagram and
the excalidraw server gives you an editable Excalidraw canvas in the conversation;
other servers ship PDF viewers, forms, and dashboards the same way. This is the
[SEP-1865](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)
`ui` extension — Kiro Crew targets the **Stable 2026-01-26** revision — and it works with any conforming command-based stdio server: nothing is hardcoded per vendor.

If you just want it working: **MCP Servers → Sharing → the server's Share switch (Enable MCP sharing) → on**. That switch is what this page calls routing: it adds the server to `mcp_gateway.stub_servers`. The rest of this page explains what that changes and what to check when a render does not appear.

## Adding a server

Open **MCP Servers** and press **Add**. Find a server, or press **Add your own** and
paste its web address, command or JSON.
The search covers the official MCP registry, GitHub's MCP registry, Docker's MCP
catalog and any registry you added yourself.
Before you add one, the dialog shows what it runs or connects to and asks for the
keys it needs. Pressing **Add** there turns the server on; switch **Kiro Crew** off
first to add it without starting it. If its publisher changed the entry after you
opened it, nothing is added and the dialog shows the new launch.

To use a vault credential, save it under **Settings > Secrets** and use
`secret://KEY` as the environment value. Route the server through **MCP
Management**, approve the launch, and restart Crew before using it; only the
MCP gateway resolves that reference. Routing works for command-based stdio
servers, not URL-based HTTP/SSE servers. On an MCP registry-governed install
(`agent.mcp_registry_mode`), no `secret://` reference is resolved for your own
servers while that mode is on, routed or not: Kiro Crew does not start such a
server, and routing it does not change that. Only a server the organization's
MCP registry lists runs in that mode: remove the server, or ask the registry's
administrator to list it.

## Enabling it

Routing is the required gate: the gateway daemon intercepts a routed server's tool result and resolves its `ui://` resource. Backend sharing is a separate optional pool-wide setting; neither requires hand-editing config.

> **Platform:** the shared gateway is supported on macOS, Linux, and Windows. It uses a Unix-domain socket on POSIX and, on Windows, a named pipe that accepts local connections only.

### From the dashboard

Both live in **MCP Management**, on the **Sharing** view of **MCP Servers**:

1. **Route the server through the gateway**: turn on the server's **Share** switch (**Enable MCP sharing**). Turning it on approves the exact command, arguments and environment the server launches with; the row's **Details** shows them. This adds the server to `mcp_gateway.stub_servers`; applying the routing change rebuilds affected agent MCP toolsets, so do it between tasks.
2. **Turn on MCP server sharing**, the switch on the **Share MCP servers across chats** card at the top, is optional. `mcp_gateway.enabled` controls whether already routed stdio servers share backends across sessions; it is independent of whether their `ui://` resources render.

What each row's state and the **Pre-install npm servers** control mean: [Sharing MCP servers across chats](connections.md#sharing-mcp-servers-across-chats).

Routing needs that approval. The approval is tied to the server's launch
(command, arguments and environment), so a server listed in
`mcp_gateway.stub_servers` by hand-editing config, or one whose command changed
since you approved it, is refused: it is left unwrapped, runs directly inside each
session, and its results render as plain text. MCP Management lists it as needing
approval (`added_outside_dashboard`) or re-approval (`changed_needs_reapproval`).
The MCP Servers list names each refused server with a link to
MCP Management (`/mcp?view=sharing`, in
MCP Servers → Sharing), and `kirocrew doctor` reports it
as an issue. An approval takes effect for new
chats after the gateway restarts.

Only command-based stdio entries can be routed through a stub. On kiro-cli, URL-based HTTP/SSE entries remain direct and cannot render MCP Apps.

### On KAS: servers the engine connects

On the KAS backend, apps also render for the servers the engine starts and
connects itself: the ones in the agent's own MCP config, URL-based HTTP/SSE
servers included, and a Power's servers. Nothing needs turning on, and there is
no setting for it; the two off switches below (`KIROCREW_MCP_APPS` and a stored
`mcp_gateway.apps_enabled = false`) turn it off too, and take effect for agents
started after the change. A server you share through the gateway keeps rendering
through the gateway, exactly as above, and the same tool call never renders twice.
With an off switch set, a shared server is not told about apps when it next
starts, even by an agent that was already running.

An app's own calls back to its server go through the engine, with no permission
prompt, like a web page calling its own backend: the server decides which tools
an app may call (`_meta.ui.visibility`), and your organization's MCP policy still
applies. If the chat's agent is not running when an app calls its server, the app
is told to send a message in the chat to resume it.

When a sub-agent the engine runs (the **Kiro Agent sub-agents** feature preview) calls a
tool that has an app, the app appears in the chat among the turn's steps, above
the reply. Its header names the sub-agent before the server and tool, and the
app's own calls work as they do for the agent's.

When a server asks you something during an app's call (an MCP elicitation, such
as a form to fill in or a link to open), the question appears as a card at the
end of the chat, even when the agent is idle, and the app's call waits for your
answer. It names the server and the tool the app called. If the call ends first,
or you don't answer within the chat's approval window, the question is cancelled.
If the server needs you to sign in, its **Authorize** banner appears in the chat
the same way, and the app's call is retried once you have signed in.

Optionally, to render apps in the right side panel instead of inline, turn on
**Settings → Chat → Side panel → "MCP Apps in Side Panel."** No restart or refresh
needed.

### The same thing in config

For scripted or headless setups:

```json
{
  "mcp_gateway": { "stub_servers": ["excalidraw"] },
  "dashboard":   { "mcp_app_panel": true }
}
```

`stub_servers` is empty by default, so an untouched config renders no apps and runs no broker. Routing a server is the opt-in, and a name listed here still needs its launch approved in MCP Management before it is wrapped.
Backend sharing is a separate, opt-in decision:

```json
{ "mcp_gateway": { "enabled": true, "stub_servers": ["excalidraw"] } }
```

`mcp_gateway.stub_servers` is the only thing that gives a server a stub. A
`poolable: true` on the server's own MCP entry is ignored and stripped before the
entry reaches kiro-cli:

```json
{ "mcpServers": { "excalidraw": { "command": "...", "poolable": true } } }
```

List the server instead, from the config above or from MCP Management.

MCP Apps has no switch of its own. Capability follows THE STUB: the stub a
stubbed server gets is what carries the render and callback path, so stubbing the
server is what grants the feature. There is no way to *grant* Apps with a
preference, but two ways to say **no** hold:

| Condition | Result |
|---|---|
| `KIROCREW_MCP_APPS` = `0`/`false`/`no`/`off` | disabled (explicit kill-switch, wins over everything) |
| stored `mcp_gateway.apps_enabled` = `false` | disabled, even with `KIROCREW_MCP_APPS` on — a released opt-out is still honoured |
| config unreadable or not parseable, or a non-object `mcp_gateway` | disabled (fails closed — the stored preference cannot be confirmed) |
| `KIROCREW_MCP_APPS` = `1`/`true`/`yes`, no stored opt-out | enabled (explicit override — tests, e2e harness) |
| nothing set | enabled — reaching the gate already means the server was stubbed |

Nothing writes `apps_enabled`, MCP Management does not surface it, and a fresh
install never has it. It is read in exactly one direction: an operator-written
`false` withholds the feature. Absent defaults to on, so "not configured" is not
an opt-out.

Read live per call, so toggling the feature takes effect without restarting the
daemon. A file that does not parse keeps it off while it stays unparseable; a
non-object `mcp_gateway` keeps it off until Kiro Crew restarts.

### Worked example: excalidraw diagrams

The excalidraw MCP server ships a `ui://` app, so it is the quickest way to see
this working end to end:

1. Add the server to your MCP config as usual and confirm the agent can call it.
2. Ask for a diagram: *"draw me a sequence diagram of the login flow."*

You should get a live, editable Excalidraw canvas in the chat — hand-drawn shapes
that animate in as they stream, which you can then drag around and edit.

**If you get a wall of JSON-ish text instead:** nothing intercepted the result.
Check `KIROCREW_MCP_APPS` is not set to an off value and that
the server is stubbed — the stub is the only switch that governs
rendering. There is no error message when a result goes un-intercepted, which is
what makes it confusing: the tool still worked, you just got its text.

**Sharing is a separate question.** A shared backend serves several sessions from
one process, so a server that reads per-session credentials or env vars from its
own process environment should stay unshared. That choice does not affect whether
its apps render.

## Where apps render: inline or side panel

| | Inline (default) | Side panel (`mcp_app_panel: true`) |
|---|---|---|
| Where | in the chat bubble, capped to the content column | its own **MCP App** tab in the right panel |
| Width | `--mc-content-width` (follows your Chat content-width setting; 900px fallback) | the panel's own resizable width |
| Survives scrolling | the transcript is virtualized, so the row can unmount | the panel is not virtualized |
| Chat bubble shows | the app | `▸ Opened in the side panel` (click to focus/reopen) |

The flag picks the destination **at render time**, so flipping it does not move
diagrams already in your scrollback — render a new one.

A Bot's own chat follows the same setting. It hides tool calls, so there the app
appears by itself, or as the side panel control when the setting is on. An inline
app there keeps its state while you scroll away and back.

## The `app` panel tab — a docking type with its own rules

Side-panel hosting is not "the app, but in a tab." It is a **new tab kind** whose
lifecycle differs from every other tab in the panel, because of one constraint:

> An MCP App iframe is null-origin and sandboxed with no storage. **Unmounting it
> reloads the app.** The rendered diagram comes back (it is rebuilt from the stored
> payload) but anything the user drew on the canvas does not. Moving the iframe in
> the DOM counts as unmounting — an element cannot be re-parented without
> destroying its document, and a React portal is not an escape hatch, because it
> changes the real DOM parent too.

Every rule below exists to avoid that.

**It is a `TabKind`, deliberately not a `ViewKind`.** The panel's category views
(Files, Changes, Logs…) unmount when you switch away from them — that is fine for a
file list and fatal for a live app. App tabs take the keep-mounted path that
terminal and document tabs use, shown and hidden with `display`.

**It auto-opens, once.** A render opens the panel and focuses a new **MCP App**
tab. The claim is made at most once per (chat, tool call) and is held at module
scope, so returning to the chat does not re-open a tab you closed. If you close it,
the bubble's `▸ Opened in the side panel` control is the way back — it re-creates
and focuses the tab, rebuilding the frame from the stored payload.

**Closing the panel hides it; it does not unmount it.** So does opening the find
pane. A live app tab keeps the panel subtree mounted regardless of those, and only
visibility yields. With no app tab present, both behave exactly as before.

**Frames from other chats stay mounted.** All app frames across all chat slots are
rendered from one list, each keyed by *its own* slot plus tab id, with only the
active chat's active tab visible. Keying this way is what lets a frame survive a
chat switch: its key never changes, so React never remounts it. (Tool-call ids are
unique per session, not globally — hence the slot in the key.)

**App tabs are never persisted.** Unlike file or terminal tabs, they are stripped
from the saved tab strip, because the payload arrives only on a live render event
and is never written to storage — a restored tab could show nothing. A page reload
therefore starts clean, and auto-open re-arms. The inline app itself comes back: for
24 hours after the tool ran, a reloaded or reopened chat asks the gateway for the
app's render again and draws it at its tool call, including an app from a turn that
ran while no browser was open.

**The warm set is bounded.** Each app tab holds a live multi-MB iframe, so a chat
keeps at most three, evicting the least-recently-used one (never the tab you are
looking at). Eviction is recoverable: the payload survives, so the bubble control
rebuilds the frame — only in-canvas edits are lost.

### Known limits

Two paths still lose in-canvas edits, by design rather than oversight:

- **Crossing the mobile breakpoint.** The panel is portaled into the desktop
  activity-bar grid column and rendered inline on mobile — two different React
  trees, so the crossing remounts the frame.
- **Navigating away from Chat and back** (e.g. to Settings). The panel's tree is
  owned by the chat page, so leaving the route unmounts it.

In both cases the diagram returns; the canvas edits do not.



## What a server must do to get content rendered

Nothing specific to Kiro Crew. Conform to SEP-1865:

1. **Serve a `ui://` resource** — the app's HTML, returned from `resources/read`.
2. **Associate it with the tool.** Either form works:
   - on the **tool definition**: `_meta.ui.resourceUri` (SEP-1865's primary form —
     preferred, and what Kiro Crew harvests at backend spawn), or
   - on the **tool result**: `result._meta.ui.resourceUri` per call.

   The deprecated flat key `_meta["ui/resourceUri"]` is also read, for
   compatibility. Only a string beginning `ui://` is eligible.

The per-result `_meta` is optional and some servers omit it, which is why
Kiro Crew harvests declared URIs from `tools/list` when the backend starts — a
tool that declared a `ui://` resource renders even when its individual results
carry no `_meta`.

## Deviations from SEP-1865

Kiro Crew targets the Stable 2026-01-26 revision. Two things an app author should
know, because a spec-conforming app may otherwise wait for something that never
arrives.

**No sandbox proxy — the frame is null-origin instead.** The spec requires a web
host to wrap the view in an intermediate *sandbox proxy* at a different origin
(`allow-scripts allow-same-origin` on the outer frame) and to hand the HTML over
via a `ui/notifications/sandbox-proxy-ready` → `ui/notifications/sandbox-resource-ready`
handshake. Kiro Crew does not do this. It renders app HTML in a **single
null-origin iframe** — `sandbox="allow-scripts allow-forms"`, deliberately
without `allow-same-origin` — with the CSP injected as a `<meta>` element ahead
of any server-supplied byte.

This is a deliberate trade, not an oversight: the spec's proxy arrangement gives
the *inner* frame `allow-same-origin` relative to the proxy origin, whereas a
null-origin frame has no origin to share at all. The consequences for an app:

- The two `sandbox-*` notifications are never sent and never answered. Do not
  wait for them; the `ui/initialize` handshake is the only entry point.
- There is no stable per-app origin, so `_meta.ui.domain` has no effect. Anything
  keyed to an origin — OAuth callbacks, CORS allowlists, API-key origin pinning —
  will not work. Cookies and `localStorage` are unavailable for the same reason.
- Because the frame has no storage, unmounting it loses in-canvas state. That is
  why the panel goes to such lengths to keep frames mounted (see above).

**Methods this host does not implement yet.** A conforming app must tolerate
these being absent, per the spec's own graceful-degradation rule:

| Method | Status |
|---|---|
| `ui/update-model-context` | answered `-32601` |
| `ui/resource-teardown` | not sent |
| `ui/notifications/tool-cancelled` | not sent |
| app-initiated `resources/read`, `ping` | not answered |
| `pip` display mode | not offered (`availableDisplayModes` is `inline`, `fullscreen`) |

The `hostContext` reply carries `theme`, `displayMode`, `availableDisplayModes`,
`containerDimensions` and — when the dashboard palette resolves —
`styles.variables`. Kiro Crew resolves its own design tokens for the active
theme and mode, maps them onto the spec's `McpUiStyleVariableKey` set, and sends
them in `hostContext.styles.variables` both in the `ui/initialize` result and in
`ui/notifications/host-context-changed` when the theme changes under a mounted
app. An app on the SDK's `applyHostStyleVariables` / `useHostStyleVariables`
therefore paints in the user's active dashboard palette, and `theme` is still
sent alongside so `applyDocumentTheme` gets the right `color-scheme`.

The honest residue, so a spec-conforming app is not surprised:

- **`styles.css.fonts` is still not sent.** The default app CSP allows fonts only
  from `'self'` and `data:`, so a forwarded `@font-face` naming a dashboard-origin
  or remote URL would be blocked inside the frame anyway.
- **`--font-sans` / `--font-mono` usually do not survive sanitization.** The value
  filter rejects the quoted family names in Kiro Crew's font stacks, so those two
  keys are typically absent from the payload; they resolve only for a locally
  installed face named by a bare identifier.
- **`--color-background-info` arrives as a `color-mix()` expression**, not a flat
  color: the dashboard derives that one wash from its info hue rather than storing
  it, and the handoff passes the derivation through with the hue resolved
  (`color-mix(in srgb, #0891b2 12%, transparent)`). It paints identically, but if
  your app nests host variables inside a `color-mix()` of its own — which is what
  Tailwind's `/40`-style opacity modifiers compile to — that key is the one that
  will not survive the nesting. Consume it directly, or declare a fallback.
- **No typography scale is sent — keep your own.** `--font-weight-*`, every
  `--font-*-size` and `--font-*-line-height`, plus `--border-radius-xs`,
  `--border-radius-full`, `--border-width-regular` and `--shadow-hairline`, are
  never in the payload. Kiro Crew has no stored value for them, and sending an
  invented number would make your app paint a size the dashboard does not render.
  What you DO get is the palette, the two font families, `--border-radius-sm/md/lg/xl`
  and `--shadow-sm/md/lg`. Pair those with your own type scale.
- **Still declare your own fallbacks.** Colors arrive all-or-nothing and the
  non-color keys arrive independently, so any given variable may be absent. Declare
  a fallback for every CSS variable your app consumes, and keep keying off `theme`
  for light/dark.

Everything in the spec's `draft` revision — app-provided tools,
`sampling/createMessage`, `ui/download-file` — is out of scope until that revision
stabilises.

## How a render actually reaches your screen

Useful when something renders as text and you need to find where the chain broke:

For a server the KAS engine connects itself, steps 1-3 differ: the engine names
the app on the finished tool call, and the dashboard reads the `ui://` resource
through the engine, retrying a failed read for up to 20 seconds, then writes the
same spool file. There is no marker; steps 4 and 5 are the same.

1. The model calls the tool. The gateway sees the `tools/call` result.
2. If the result (or the tool's definition) names a `ui://` resource, the gateway
   issues its own out-of-band `resources/read` to fetch it. **Best-effort with a
   10s deadline** — on timeout the original tool result is delivered unmodified,
   so a slow app degrades to text rather than wedging the turn.
3. The gateway writes the payload to a spool file at
   `$KIROCREW_HOME/mcp-apps/<uuid4hex>.json` and injects an opaque marker
   `[kirocrew-mcp-app:<uuid4hex>]` at the START of the tool result *text*. It
   leads the text (rather than trailing it) so it survives the ACP result
   truncation cuts before the detector below runs — a long first text block
   would otherwise lose a trailing marker and the app would never mount.
4. That text reaches the dashboard backend as a tool result. `mcp_apps_render.py`
   detects the marker, loads the spooled payload, pushes an `mcp_app_render`
   websocket event to the chat slot, and strips the marker from the transcript.
5. The frontend mounts the payload's HTML in a sandboxed iframe and completes the
   `ui/initialize` handshake with the app.

## Security posture

Worth understanding before you point Kiro Crew at an unfamiliar server, because
app HTML is **server-controlled code running in your dashboard**.

- **The iframe is `sandbox="allow-scripts allow-forms"`** — deliberately *without*
  `allow-same-origin`. The app is null-origin: no access to your dashboard's DOM,
  cookies, or storage.
- **The spool id is validated `^[0-9a-f]{32}$`** and the path is built only from
  that validated id, so a malicious id cannot traverse the filesystem. The model
  never reads the payload file — only deterministic code does.
- **Missing, corrupt, or oversized spool files are tolerated**, so a bad payload
  cannot crash a turn.
- **The app document is served, not inline.** The dashboard stashes the app's HTML and loads it from a single-use `/sandbox-doc/` URL whose CSP header is the app's whole policy, built from the origins its `ui://` resource declares in `_meta.ui.csp` and nothing else. The dashboard's own policy is not added, so an app reaches every origin it declares (a CDN such as `https://esm.sh`, its own CloudFront bundle) and no other.
- **Per-app CSP is deny-by-default and checked.** Resource metadata can request `resourceDomains` (scripts, styles, images, fonts, media), `connectDomains` (fetch, XHR, WebSocket), `frameDomains` and `baseUriDomains`. Each entry must be an `https://` origin (`wss://` is also accepted in `connectDomains`); a wildcard is allowed only as one leading `*.` label over a real domain (`https://*.cloudfront.net`), and broader ones such as `https://*` or `https://*.com` are dropped. So is a local address (`localhost`, `127.0.0.1`, a `10.x`, `172.16-31.x`, `192.168.x` or `169.254.x` address): an app cannot reach the dashboard or another service on your machine or network. Web Workers created from `blob:` URLs are always allowed (`worker-src 'self' blob:`); remote worker scripts are not.
- **You can see what each server's apps reach.** The server's details on the MCP Servers page list the origins its apps were given and any declared entry that was dropped, with the reason. Nothing asks you to approve them: an app reaches what its server declares, as it would in any MCP Apps host.
- The host declares a limited capability set to the app (`serverTools`,
  `openLinks`, and `message` for text-only `ui/message`). Link opening is gated
  to `https://` only.

## Troubleshooting

| Symptom | Most likely cause |
|---|---|
| Tool output renders as plain text | the server has no stub in MCP Management (on kiro-cli), or `KIROCREW_MCP_APPS` is set to an off value. On KAS, also check the gateway log for `mcp-apps: no app for`, which names why the view could not be read |
| An app says the chat's agent isn't running | the agent behind that chat stopped or restarted; send a message in the chat, then use the app again |
| MCP Management says the server needs approval | it was listed in `mcp_gateway.stub_servers` outside the dashboard, so its launch was never approved and it runs unwrapped — check the command shown and approve it |
| MCP Management says the command changed | the server's command, arguments or environment differ from what you approved — review the new launch and approve it again |
| MCP Management says a new launch is waiting to be approved | the launch you approved did not change, but the server is also declared another way (for example by a second agent with its own arguments). Review the new launch in Details and press **Approve update** |
| Still text with all of those right | the broker did not start — check the gateway log for `mcp-gateway: broker ready`, which reports how many servers are stubbed and whether backend sharing is on |
| The gateway toggle is unavailable | confirm the gateway process and local IPC endpoint can start; the broker supports macOS, Linux, and Windows |
| A server cannot be routed | only command-based stdio entries can receive a stub; URL-based HTTP/SSE entries stay direct |
| Frame mounts but the canvas is blank | the app's scripts did not execute — check the browser console for CSP or network errors reaching its CDN |
| **MCP Apps in Side Panel** missing from Settings → Chat | stale frontend bundle — hard-refresh the dashboard |
| A new render appears inline despite `mcp_app_panel: true` | the flag is read at render time; diagrams already in scrollback do not move |
| Panel shows "This app render is no longer available" | the payload was evicted (bounded per slot) — ask the agent to render it again |
| A tool row says "An app from this step is not viewable here" | the app's record is more than 24 hours old, or the row was written before rebuilds existed — ask the agent to render it again |
| Agent sessions all restarted unexpectedly | expected: flipping backend sharing re-routes MCP and interrupts in-flight work. Routing one server restarts a chat only when its reply has ended |

For **which** iframe host a new dashboard feature should use, and why an iframe
can never be moved in the DOM without reloading it, see
[Dashboard iframe hosts](https://github.com/kirodotdev/KiroCrew/blob/main/docs/architecture/dashboard-iframe-hosts.md)
in the contributor documentation.
