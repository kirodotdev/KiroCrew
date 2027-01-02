# API Reference — Kiro Crew Gateway API & Client

Reference for the Kiro Crew Gateway HTTP and WebSocket APIs, and how apps consume
them.

How you talk to the Gateway depends on where your code runs:

- **Dashboard UI pages (TypeScript/React)** — use the `@kirocrew/app-sdk` hooks
  (`useAppApi`, `useAppEvents`, …). You do **not** `npm install` this package;
  the dashboard host provides it at runtime through its import map (the bare
  specifier `@kirocrew/app-sdk` resolves to the host's vendored copy via
  `window.__kirocrew_modules`). See
  [getting-started.md](getting-started.md) and the [App SDK Hooks](#app-sdk-hooks-dashboard-ui)
  section below.
- **Python apps / external CLI tools / services** — use the standalone
  `kirocrew-client` package, carried in this repository under
  `packages/kirocrew-client-py/`. Its App Kit client is async (`aiohttp`), it also
  carries a preview Crew API client, and it has no dependency on
  the Kiro Crew main package. It is released to PyPI as a pre-release
  (`pip install kirocrew-client==1.0.0a2`). See the [Python Client](#python-client) section.
- **Node.js / Electron apps** — call the Gateway REST/WS endpoints directly via
  `fetch()` / a WebSocket. Selected endpoint paths are in
  [Gateway REST API Endpoints](#gateway-rest-api-endpoints).

There is no published TypeScript gateway-client npm package, and none is planned
here — the camelCase names used throughout the sections below are **labels for
Gateway endpoints**, not callable methods. Read them as endpoint identifiers.
The `@kirocrew/app-sdk` hooks are real and callable — see the next section; they
resolve from the host import map. The `kirocrew-client` Python package lives in
this repository under `packages/kirocrew-client-py/`, is outside the installed
distribution, and is released to PyPI as a pre-release: `pip install
kirocrew-client==1.0.0a2`. You can also call the endpoints directly with `fetch` or
`aiohttp`. Its method list is in [Python Client](#python-client).

## App SDK Hooks (dashboard UI)

Dashboard UI pages import permission-scoped hooks from `@kirocrew/app-sdk`,
resolved at runtime via the host import map:

```tsx
import { useAppApi, useAppEvents } from '@kirocrew/app-sdk'

function MyPage() {
  const api = useAppApi()        // permission-scoped GET/POST/PUT/PATCH/DELETE
  useAppEvents('my-app:changed', (data) => console.log(data))
  // ...
}
```

For type checking, the dashboard serves the declarations of both
`@kirocrew/app-sdk` and `@kirocrew/app-sdk/ui` at `/vendor/kirocrew-app-sdk.d.ts`
(see [getting-started.md](getting-started.md#ui-page--react-component)).

`useAppEvents(event, cb)` hears two kinds of events on a page:

- **What your own backend published.** `ctx.events.publish("my-app:changed", {...})` calls
  `cb` with that payload on every open page and desktop window of
  your app. Declare the event in `permissions.events`. No other app's page is called. The
  gateway takes out strings that look like a known kind of credential and nothing else, so
  never put a secret into a payload. Seam level
  124: a page in an older host is never called, so read the state again there now and then.
- **`slots`**: the session list changed. It carries nothing; read the list again.

An event is not kept for a page that is not open. Read your state once when the page mounts.

`useAppApi()` returns a client whose methods (`raw`, `request`, `get`, `post`,
`put`, `patch`, `del`) call the Gateway endpoints listed below, scoped to the
`permissions.api` paths your `app.json` declares. JSON methods parse a JSON
response; an empty successful response returns `undefined`.

- `raw(path, init?)` returns a successful `Response` without consuming its body.
  Use it for binary downloads, text or streamed responses and response headers.
  Non-success responses still throw `AppApiError`. Supply an `AbortSignal` for
  long-lived streams and abort or cancel the reader when the component unmounts;
  the method does not implement EventSource reconnect or SSE parsing.

- `request<T>(path, init?)` accepts `RequestInit`, including raw bodies such as
  `FormData`, headers and an abort signal. It does not set a content type for you.
- `get<T>(path, init?)` and `del<T>(path, init?)` fix the HTTP method.
- `post<T>(path, body?, init?)`, `put<T>(path, body?, init?)` and
  `patch<T>(path, body?, init?)` serialize the body argument as JSON. Their method
  and body arguments take precedence over `init.method` and `init.body`. Headers
  are merged with a default `Content-Type: application/json` unless you specify
  another media type. `post('/api/chat/slots', ...)` adds `embed_app: <your app id>`
  to the body (see [Native Chat Panel](#native-chat-panel)).

The host owns `X-Session-Key`: chat surfaces use their bound session and routed
app pages use the core dashboard-page identity, `dashboard:ui`. A host-provided
key overrides a caller-supplied one. If a host has no binding, supplying that
header is rejected before a request is sent; callers of this scoped client
cannot choose a session. This is a frontend guardrail, not isolation from other
JavaScript in the dashboard document; backend authorization remains authoritative.
The path check applies to the initial URL. Browser redirect behavior remains
controlled by `RequestInit.redirect` (default `follow`); use `redirect: 'error'`
when the call must not follow redirects. Redirect targets are not rechecked by
this client.

HTTP failures are `Error` objects with the message `API <status>: <body>`. They
also carry `name: 'AppApiError'`, numeric `status` and string `body`. Import
`AppApiError` as a **type**, not a runtime constructor. The body is unparsed, so
parse it only when the endpoint promises JSON (for example, a conflict response).
Network, abort and successful-response JSON parsing failures retain their original
error types. Stale-owner reauthentication signaling still runs before an HTTP
failure is thrown.

The path matcher uses the backend's declared-pattern semantics: `/api/example`
matches itself and slash-delimited children; `/api/example/*` also includes the
base path; `/api/example*` includes any string prefix match; `=/api/example`
matches that one path and no child, and reads no wildcard (seam level 7: an older
host matches such an entry to nothing, so the request is refused there); a `*` part
before the entry's last part stands for exactly one non-empty segment, so
`/api/crons/*/enable` admits `/api/crons/<id>/enable` and refuses `/api/crons/<id>`
and `/api/crons/<id>/run` (seam level 23: an older host reads that `*` as a literal,
so the request is refused there); such an entry also refuses a path with an
escaped `/` (`%2F`) in a segment. Blank
entries match nothing, surrounding whitespace is stripped, and request paths are
normalized before matching. A bare trailing slash is literal, not shorthand for `/*`.

An explicit authentication-expiry response (`403`, `X-Auth-Required: true`)
notifies the dashboard's existing recovery handler. It does not turn ordinary
permission denials into refresh attempts or automatically replay writes.

For the full hook list see [getting-started.md](getting-started.md#app-sdk-hooks).

`useChatLauncher().openChat(options)` also accepts two options for a NEW session,
both ignored when `slotKey` is set:

- `memoryMode`: `'persistent'`, `'incognito'` or `'temporary'`, in place of the
  owner's default. An unknown value is ignored.
- `sessionFolder: false`: keep the session out of a per-chat session folder even when
  the owner turned those on.

Either one opens a new draft session, as `autoSend: false` does: the `message` is
staged in the composer for the user to send. A host older than these options opens an
ordinary new chat instead.

A new draft session the user leaves without having typed, clicked or changed anything
in it (for example, they read the staged message and go back to your app) is discarded
by the host, so it leaves nothing behind in the sidebar or History. A later `openChat`
creates a new session as usual.

With `slotKey` naming a session your app created moments earlier (for example through
`POST /api/chat/slots`), the chat page waits up to five seconds for its session list to
show it before opening it, so an immediate `openChat` after the create lands on the new
session. A session the user opens during that wait wins, and a `message` the launch
carried comes back to the user in the "send cancelled" notice. An older host may open the
session before its list has it and stay on the previous chat; an app that must also
run there can keep a short wait of its own before opening a just-created session.

`useChatLauncher().createChat(options)` creates, or reopens, a chat for the person
and resolves to its slot key, without your page declaring `/api/chat/slots` (App Kit
seam level 10; test that `createChat` exists rather than reading the level). It opens
only the chat your manifest's `permissions.chatLaunch` declares
([manifest-reference](manifest-reference.md)), and the gateway refuses anything else
with a `403` whose body carries `app_chat_launch_refused`:

- `slotKey`: your `keyPrefix` followed by 1 to 128 of `[A-Za-z0-9._-]`. The same key
  reopens the same chat. A key holding a slot another app owns, or a chat another app's
  page opened, is refused. A prefix is one installed app's: while another installed
  app, enabled or not, declares a prefix that overlaps yours (one starts with the
  other), every `createChat` of both apps is refused, so neither reaches the other's
  chats. Start yours with your app's name to keep it your own.
- `agent`: one of your declared `agents`.
- `title`: the sidebar title. Sent again on a reopen, it renames the chat, so send it
  only when you create one.
- `folderId`: the id of a folder named your declared `folder`, to file the chat in.
- `memoryMode`: one of your declared `memoryModes`; `'persistent'` when omitted.
- `resume` (level 40): the id your backend's
  [`ctx.chat_launch.prepare`](#chat-launch-ctxchat_launch) answered, so the NEW chat
  starts from that pooled turn of your app's. It is applied only to a chat this create
  makes, in persistent memory, and a key that holds anything (a chat, a saved
  conversation, a running session) is refused; send it only when your backend got one,
  since an older host refuses the field.

The chat is the person's: it records no owning app and runs under their own approval
rules, exactly like one they opened. `createChat` does not navigate; pass the key to
`openChat({ slotKey })`:

```ts
const { createChat, openChat } = useChatLauncher()
const slotKey = await createChat({ slotKey: 'notes-followup-42', agent: 'notes-reviewer', title: 'Follow-up #42' })
openChat({ slotKey })
```

`requestDelete({ slotKey })` (seam level 121, feature-detect it) asks the person to delete
such a chat with its whole history. The dashboard shows the question in its own dialog and
deletes only on the person's click; your page draws no question of its own. It resolves to
`'deleted'` (no history of the chat is left: also when there was none, and an open chat
without a message then stays open) or `'kept'` (the person said no, or was not asked:
another question is open, your page left the screen, or it asked from a desktop window that is
no `panel`), and rejects with the gateway's refusal when the chat was not deleted, so
keep what you show until it resolves to `'deleted'`.

`useChatActivity(slotKey)` (seam level 125, feature-detect it) says what a chat your
`permissions.chatLaunch` covers is doing, as the dashboard's session list shows it, for a page or a [desktop window](manifest-reference.md) that shows it as a badge or a
figure instead of the chat:

```ts
const activity = sdk.useChatActivity?.('notes') ?? 'idle'
```

| Value | The chat |
|---|---|
| `'running'` | works on a turn, or an agent it started works |
| `'approval'` | waits until the person approves or rejects a tool, its own or one of an agent it started |
| `'question'` | waits for another answer: a question, an MCP server's form, or a choice its last reply offers |
| `'failed'` | its last turn ended without a reply, and nothing newer runs |
| `'idle'` | none of these, also while a turn waits to be admitted or a loop sleeps between its turns |

It carries no text and no tool name; show the chat with `ChatPanel` for those. A page that
opens in the middle of a turn is right with the dashboard's first session list, and again
after a reconnect. A key your declaration does not cover, one whose prefix another installed
app's prefix overlaps, a chat that does not exist and one this person may not see all read
`'idle'`.

Level-1 additions to the SDK, each also re-exported by the vendor stub an app's bundle
resolves through:

| Export | From | What |
|---|---|---|
| `fmtCurrency(value, currency = 'USD', options?)` | `@kirocrew/app-sdk` | Money in the host's locale. |
| `APP_SDK_LEVEL` | `@kirocrew/app-sdk` | The seam level, equal to the gateway's `ctx.sdk_level`. |
| `appWebOrigin(name)` | `@kirocrew/app-sdk` | The app's own origin on the dashboard's port, `http://<name>.apps.localhost:<port>`, for a backend with `backend.webOrigin: true`; available when the dashboard uses http on `localhost`, `127.0.0.1` or `kirocrew.localhost`, which includes a Remote Crew pane, and `null` on IPv6 or any other dashboard host. The answer reads the dashboard's host name only, not whether this browser reaches the name, so probe the origin first (a `no-cors` fetch, which the dashboard CSP admits) and keep the app's own loopback frame when the probe fails. Level 8. |
| `appWebOriginStatus(name)` | `@kirocrew/app-sdk` | `{ origin, reason }`: `origin` is what `appWebOrigin(name)` answers, and `reason` is `'loopback'` when there is one, else `'remote-front-door'` (https, a tunnel, the relay, a published host or a phone link: open the app's upstream page in a new tab instead of framing a loopback port, which on this viewer's device is the viewer's own machine), `'ipv6'` or `'invalid-name'`. Level 11. |
| `Select` | `@kirocrew/app-sdk/ui` | A themed inline dropdown: `options`, `optionLabels?`, `value`, `onChange`, `clearLabel?`, `disabled?`, `aria-label?`, `title?`, `className?`. Native list on touch devices. |
| `guideCaution` | `@kirocrew/app-sdk/ui` | Spread onto a control that removes something (`<Btn {...guideCaution}>`), so a dashboard guide shows its caution line before a press there. |

A bundle that must also load on an older host reads these through a namespace import
(`import * as sdk from '@kirocrew/app-sdk'`) and falls back when one is `undefined`. A
named import of a name the host lacks fails the whole bundle at load time.

### Bots (`permissions.bots`, from your backend)

Level 9. An app's backend can see and wake the owner's Bots, but only the ones the
owner ticks for it in the app's detail page, under "Bots this app can reach". A fresh
install reaches none. Declaring a scope is not enough: the owner approves each one on
the app's detail page, and installing approves none. Declare both of these in the
manifest:

```json
"permissions": { "api": ["/api/members"], "bots": ["read", "wake"] }
```

The calls are made from your backend with your app's own token. The dashboard SDK has
no Bot hooks: a dashboard page holds the owner's session, not an app token, and these
routes answer only an app token.

| Route | Scope | Returns |
|---|---|---|
| `GET /api/members` | `read` | `{ object: 'list', data: Bot[], has_more, first_id, last_id }`: the ticked Bots, in the owner's order. |
| `GET /api/members/{id}/goals` | `read` | `BotGoals`: one Bot's goals and key results. |
| `POST /api/members/{id}/wake` | `wake` | 202 `{ status: 'started' \| 'queued' }`. The body is `{ "ref": "<id>" }` and nothing else. |

A `Bot` is `{ id, object: 'bot', name, description, avatar_url, status: 'busy' | 'idle',
has_goal }`; `id` is the Bot's member slug. `BotGoals` is `{ bot, goals: [{ id, number,
text }], key_results: [{ id, text, target, current, updated_at, goal_ids, history }] }`.

A wake sends no text. `ref` is an opaque id your app minted (1 to 64 of
`A-Z a-z 0-9 _ . : -`). The Bot reads a line the gateway writes, naming your app and
the ref, and fetches the message through your app's own tools if it has them. A busy
Bot gets the wake when its current turn ends. A Bot a person stopped in its chat answers
`queued` and gets the wake after the next turn that starts in that chat, for instance
the person's next message. Each app may wake one Bot at most 20 times in 5 minutes,
and at most 10 refs from one app wait on a busy Bot; past either limit the call fails
with a 429 and a `Retry-After` header.

No scope reaches a Bot's chats, briefing or rules. A Bot that is not ticked answers 404,
the same as one that does not exist.

Example, from a backend the gateway spawned (see
[Backend Environment Variables](#backend-environment-variables)): trade the app secret
for an app token, then call the routes with it as the gateway's session cookie. The exchange
answers `{"token": ..., "expires_in": ...}`: `expires_in` is the seconds the token is
accepted as a `?token=` query parameter, the shorter of its two windows (as the session
cookie it lasts an hour). A long-running backend exchanges again before `expires_in` runs
out, or after a 401 or 403. Hooks that
run in the gateway process have no secret: they get the same app token from
[`ctx.app_token()`](#app-token-ctxapp_token).

```python
import os
from urllib.parse import urlsplit

import aiohttp

name = os.environ["KIROCREW_APP_NAME"]
origin = os.environ["KIROCREW_GATEWAY_ORIGIN"]  # verify KIROCREW_GATEWAY_ORIGIN_PROOF first
secret = os.environ["KIROCREW_PROXY_SECRET"]  # the app secret the gateway hands its backend

async def wake_first_bot(ref: str) -> None:
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{origin}/api/apps/{name}/token", headers={"X-App-Secret": secret}) as r:
            app_token = (await r.json())["token"]
        cookie = {f"mc_token_{urlsplit(origin).port}": app_token}
        async with http.get(f"{origin}/api/members", cookies=cookie) as r:
            bots = (await r.json())["data"]  # only the Bots the owner ticked
        if bots:
            async with http.post(
                f"{origin}/api/members/{bots[0]['id']}/wake", json={"ref": ref}, cookies=cookie
            ) as r:
                print(r.status, await r.json())  # 202 {"status": "started"} or "queued"
```

The gateway's internal secret is not a credential for a backend. A call that carries it
(`X-Internal-Secret`) answers `403 app_token_required` on every path outside
`/api/apps/<name>/`, for a read as for a write, whatever `X-Session-Key` it names. This
holds for a process the backend started too. Your own paths need the app token too: use
the one above for every call.

### Kiro calls

Level 12. Your app can call Kiro BFF operations as the signed-in person without ever
holding their Kiro token. Name each operation in the manifest:

```json
"permissions": { "kiroOperations": ["GetWidget", "ListWidgets"] }
```

Installing approves none of them: the trust prompt lists the names, and the owner
approves them on the app's detail page (`/apps/detail/<name>`) while the app is enabled:
its notice lists the waiting names, and its button reads **Approve these Kiro
operations**. When other permissions an install leaves off wait too and nothing of
these kinds, Kiro operations included, is approved yet, it reads **Approve these
permissions**; when some are approved already, or an update widened another
permission, **Approve new permissions**. An
update that adds a name holds it there too;
the names already approved keep working. The gateway forwards only a name that is declared and approved, by exact match.

From your backend, with your app token (no `permissions.api` entry is needed):

```
POST /api/apps/<name>/kiro/<operation>
Content-Type: application/json

{ ...the operation's input... }
```

The answer is the operation's output map as JSON: a byte string is base64 text and a
timestamp is ISO-8601 text. The owner's own dashboard session may call the route too; any
other caller gets 403 `forbidden`. From an in-gateway hook:

```python
output = await ctx.kiro_call("GetWidget", {"widgetId": "w-1"})
```

It raises `KiroCallError` with the same `code`, `message` and `status` as the route.
An `agentTools` handler calls the seam the same way.

The gateway sends the call with the person's Kiro sign-in to the BFF of their profile's
region. Your app chooses no host, path or header. The input is at most 1 MiB and 32
levels deep, the reply at most 8 MiB, a call at most 30 seconds, and at most 8 calls of
one app run at once. An error body is `{"error": "<message>", "code": "<code>", "upstream":
null}`; `upstream` is `{status, type, message}` when the BFF answered an error:

| Case | Status | `code` |
|---|---|---|
| Not your app's token, nor the owner | 403 | `forbidden` |
| App not enabled | 403 | `app_disabled` |
| Name not declared | 404 | `unknown_operation` |
| Declared, not approved | 403 | `operation_not_approved` |
| Input too large or too deep | 413 | `body_too_large` |
| Input not a JSON object, or a value Kiro cannot take (an integer past 64 bits) | 400 | `invalid_json` |
| More than 8 calls running (with `Retry-After: 1`) | 429 | `too_many_calls` |
| Not signed in to Kiro | 409 | `kiro_sign_in_required` |
| Sign-in could not be read or renewed | 503 | `kiro_sign_in_unavailable` |
| The BFF answered 401 to the renewed sign-in | 409 | `kiro_sign_in_refused` |
| Profile region not served | 503 | `kiro_region_unsupported` |
| The BFF answered any other error, a 403 included | 502 | `kiro_operation_failed` |
| Timeout / network error | 504 / 502 | `kiro_unreachable` |
| Reply too large or not RPC v2 CBOR | 502 | `kiro_bad_reply` |

Show the sign-in codes to the person as they are: the message already says to sign in
to Kiro in Settings. None of them is a 401, so your client's app-token renewal does not
fire on them.

**Moving from your own `/kiro/` routes.** Before level 12 an app could serve `/kiro/...`
from its own `backend.hooks.routes`. From level 12 the gateway answers every
`POST /api/apps/<name>/kiro/<operation>` itself, so an app's own POST routes there are
no longer reached at that path, and the gateway logs a warning naming each one when it
wires the app up.
Declare the operations in `permissions.kiroOperations` and have the owner approve them,
then read the gateway's error body: `error` is the message text and `code` sits beside
it, not inside an `error` object.

### Connection calls

Level 127. Your app can call tools on a Connection the person already has (Settings →
Connections), with the sign-in Kiro Crew holds for it, without ever holding the token.
Name each tool on each Connection in the manifest:

```json
"permissions": { "connectionCalls": { "atlassian": ["getJiraIssue", "searchJiraIssuesUsingJql"] } }
```

Installing approves none of them: the trust prompt lists each `<connection>/<tool>` entry,
and the owner approves them on the app's detail page. They tick the tools they want, so
expect some approved and others not: a tool left out answers `connection_call_not_approved`
until they approve it there later. An approval is standing: an approved
tool runs without a prompt, a tool that changes data included, until the app is
uninstalled or the Connection's sign-in ends (a Disconnect, an expired sign-in that
cannot be renewed, or a new sign-in), which withdraws the approval. Turning the app off
stops its calls; turning it on again under the same sign-in brings the approved tools back.
An update that adds a tool holds it there; the approved ones keep working.

From your backend, with your app token (no `permissions.api` entry is needed):

```
POST /api/apps/<name>/connections/<connection>/call
Content-Type: application/json

{ "tool": "getJiraIssue", "arguments": { "cloudId": "...", "issueIdOrKey": "PROJ-1" } }
```

The answer is the tool's MCP `CallToolResult`: `content`, `structuredContent` and
`isError`. `content` is always a list, empty when the tool sent only `structuredContent`.
A tool's own `isError: true` is still a 200. From an in-gateway hook:

```python
result = await ctx.connection_call("atlassian", "getJiraIssue", {"issueIdOrKey": "PROJ-1"})
```

It raises `ConnectionCallError` with the same `code`, `message` and `status` as the route.
Only your backend's own app token may call the route.
The gateway checks the arguments against the tool's own `inputSchema` before it sends
anything, and treats a vendor result as untrusted data: mark it so if you hand it to an
agent.

| `code` | Status | When |
|---|---|---|
| `forbidden` | 403 | Not your app's own token (the owner's dashboard session is refused too) |
| `app_disabled` | 403 | The app is off |
| `unknown_connection_call` | 404 | Your manifest does not declare the entry |
| `connection_call_not_approved` | 403 | Declared, not approved yet |
| `invalid_json` / `body_too_large` | 400 / 413 | The body is not `{tool, arguments}`, or past 1 MiB or 32 levels. The limit counts the body as you send it: write non-ASCII text as UTF-8, since `\uXXXX` escapes can double it |
| `too_many_calls` | 429 | 8 calls of your app are running (`Retry-After: 1`) |
| `connection_unavailable` | 409 | Kiro Crew does not hold this Connection's sign-in and Connect would not give it one (the message names the person's step), or its OAuth app is not configured or was rejected by the provider. Retrying does not help |
| `connection_sign_in_required` | 409 | Not connected, or the vendor refused the renewed sign-in: the person connects it in Settings → Connections |
| `connection_grant_changed` | 409 | The person signed in again since approving the tool; nothing was sent, and the tool waits for their approval on the app's page |
| `connection_governance_denied` | 403 | The governance policy forbids the tool |
| `connection_tool_missing` | 404 | The Connection's server does not offer the tool |
| `credential_in_answer` | 502 | The answer holds a credential and none of it is handed over; the tool may have run. A signed download link counts as a credential, so a tool that returns one does not work for apps |
| `redaction_unavailable` | 502 | The answer could not be checked for credentials, so it is not handed over; the tool may have run |
| `connection_tool_list_truncated` | 502 | The tool is not on the 10 pages of tools the gateway reads, and the server lists more |
| `connection_permission_denied` | 403 | The vendor answered HTTP 403: the account that signed in lacks access to the tool, so signing in again does not help |
| `connection_invalid_arguments` | 400 | The arguments do not fit the tool's `inputSchema` |
| `connection_tool_schema_unsupported` | 502 | The tool's `inputSchema` uses a rule Kiro Crew cannot check, so the tool was not called; other arguments may not help |
| `connection_call_failed` | 502 | The vendor answered an error; `upstream` has `{status, type, message}`. With an `upstream.status` of 200 (an MCP error) or of 500 or more the tool may have run when the message says so: check before you call again |
| `connection_unreachable` | 502 / 504 | The tool was not called: a network error before it, the 60 seconds ended before it (they start with your request, its upload included), or the sign-in could not be read or renewed right now. It says nothing about the sign-in: try again later |
| `connection_bad_reply` | 502 / 504 | The tool was called and its reply was lost or did not come within the 60 seconds (504), or the reply is past 8 MiB, nested too deep, not JSON-RPC, holds a number JSON cannot carry (`NaN`, `Infinity`, `1e400`), ended with no answer, or holds a result that is not a valid `CallToolResult`. The tool may have run, so check before you call again |
| `connection_call_internal_error` | 500 | The call failed inside Kiro Crew. The message says so when the tool may have run |

## Embedded Chat

`ChatEmbed` mounts Kiro Crew's native transcript and compact composer for an
existing session. The required `slotKey` selects the session.

```tsx
import { ChatEmbed } from '@kirocrew/app-sdk'

<ChatEmbed slotKey="coder-abc123" />
```

Unless `frameless` is set, a header strip shows the session's title. Without a
title it shows a label in the user's language: "Loading session…" until the
first read arrives, "New session" for a session with no history, and "Untitled
session" for one that has messages. The slot key is never
shown as text, only as the header's hover tooltip.

A conversation the embed's own send begins (no `onSend`) is recorded as begun on your
app's page, so uninstalling the app gives it a fresh start: the agent does not resume
it. Its transcript stays, as for every conversation an app leaves behind, and the
session stays the person's: the record grants your app nothing.

While the embed is on screen in a focused window, the rows it shows count as
read, so the session's unread badge clears on every device up to the newest of
those rows. A newer row, such as a tool approval the embed has not loaded yet,
keeps its badge. An embed out of sight (`display: none`, collapsed,
scrolled out of view, or in a host tab that is not active) reads nothing.

| Prop | Type | Default | What it does |
|---|---|---|---|
| `slotKey` | `string` | required | The chat slot (session) the embed reads and sends to. |
| `agent` | `string` | unset (sent as `''`) | Agent name sent with each `POST /api/chat`, and shown in the title strip when set. Ignored by `onSend`. |
| `placeholder` | `string` | localized "Message..." (`appSdk.chatEmbed.message`) | Composer placeholder while the session is idle. While a turn runs the composer shows its own "agent is working" text instead. |
| `frameless` | `boolean` | `false` | Drops the outer border, rounding, background and title strip, and makes the input row transparent, so a host card can hold the chat flush. |
| `startAtBottom` | `boolean` | `false` | Opens scrolled to the newest row and stays pinned there as rows arrive, until the user scrolls up; shows a jump-to-bottom button while unpinned. Sending a message pins it again so the reply stays in view (Settings > Chat > "Jump to the bottom when you send" turns that off). Without it the embed opens at the top and smooth-scrolls to each new message. |
| `onSend` | `(message: string, meta?: ChatEmbedSendMeta) => Promise<unknown> \| void` | none | Replaces `POST /api/chat` as the send path. Use it when the app owns its slots: the generic endpoint creates a missing slot with no app ownership and no project. Every send passes `meta` (`{ sendId?: string; files?: string[]; pastes?: PasteBlock[] }`): `sendId` always, `files` and `pastes` when the send has non-image attachments or a collapsed paste. Forward it as `meta` on your own chat POST (see [Attachments](#attachments) and [Long pastes](#long-pastes)); forwarding `meta.sendId` lets the embed prove a send landed even when `onSend` rejects. While a turn runs, a send through `onSend` is labelled Queue, because the embed cannot know what your endpoint does with it. Without `onSend`, the embed's own send steers or queues as the person's busy-send choice says, so do not set `onSend` only to steer. |
| `aboveComposer` | `ReactNode` | none | Content placed in normal flow directly above the composer, such as a docked quote bar. |
| `composerMaxHeight` | `number` (px) | `240` | Cap for the composer's auto-grow (see below). |
| `onFileOpen` | `(path: string, opts?: { line?: number; endLine?: number }) => void` | none | Opens a file the transcript names; without it the tool-row file chip is hidden and path links stay plain (see below). |
| `onArtifactOpen` | `(slug: string) => void` | none | Opens a saved artifact from a link in a reply; without it artifact links follow their href. |
| `hide` | `readonly ChatEmbedHideKey[]` | none | Parts of the embed not to mount (see [Hiding parts](#hiding-parts)). |
| `renderers` | `readonly MessageRenderer[]` | none | Transcript row renderers, handed to the embed's `ChatMessageList` and merged over the built-ins (see [Restyling rows](#restyling-rows)). |
| `proseFences` | `readonly string[]` | none | Fence tags the transcript draws wrapped, as it draws `markdown` and `text` fences. The tag is the first word of the info string, matched without regard to case. Use it for a fence your app defines for prose or a record, such as a proposed reply. Other fences keep their horizontal scroll. |
| `onRead` | `(read: ChatEmbedRead) => void` | none | Called once for each read of the session that lands, from a push signal or a poll, and never for a failed read (see [Knowing a read landed](#knowing-a-read-landed)). |
| `onStatus` | `(status: ChatPanelStatus) => void` | none | Told what the embed's chat shows, with the same states as [`ChatPanel`'s `onStatus`](#native-chat-panel): `opening` until a page for the slot has loaded, `shown` with the `meta.mid` of each row handed to the transcript, `failed` with the load error the embed shows, `gone` when a first read answers 404 or a held page's active query, including a wider history read, has answered 404 for the embed's stall window (`EMBED_STALL_MS`). `failed` and `gone` hold while the next read is out, until one succeeds. Reported from an effect, so the rows have committed. A host before `APP_SDK_LEVEL` 47 never calls it (level 47). |

### Knowing a read landed

A host that keeps embeds mounted but hidden, and shows one when a card opens,
can tell whether what the embed shows is newer than the moment the card opened.
`onRead` receives `{ at, running }` for each read that lands: `at` is when the
read landed, in epoch milliseconds, and `running` is that read's own running
flag. A failed read reports nothing, so the last `at` stays the time of the
newest page on screen. A page the embed shows from cache when it mounts reports
that page's own, older `at`.

```tsx
const openedAt = useRef(Date.now())
const [fresh, setFresh] = useState(false)

<ChatEmbed
  slotKey={slotKey}
  onRead={({ at }) => { if (at >= openedAt.current) setFresh(true) }}
/>
```

The embed calls `onRead` once per read, whatever callback identity the host
passes on a later render.

### Restyling rows

`renderers` changes how transcript rows look while the embed keeps its
composer, Stop, queue, approvals and follow-up chips. It takes the same entries
as [`ChatMessageList`](#chat-transcript-rendering), merged by
`mergeRenderers`: kind-matched built-ins (stop events, sub-agent results)
first, then your entries, then the role-keyed built-ins. Renderers only draw
rows; to remove a part of the embed use `hide`.

Two things decide what an entry takes over:

- Reusing a built-in `id` removes that built-in entirely, with every role it
  drew. The built-in `assistant` entry draws both `assistant` and the live
  `streaming` tail, so an `id: 'assistant'` entry claiming only `assistant`
  leaves the reply invisible until the turn ends.
- A role claim without `match` outranks that role's role-keyed refinements. An
  entry claiming `assistant` with no `match` also takes the compaction and
  session-reload notices, which the built-ins fold into a card.

To restyle the reply, claim exactly the rows the built-in `assistant` entry
draws and wrap its own render, so the bubble content, the streaming caret and
the notice cards all stay as they are:

```tsx
import {
  ChatEmbed,
  defaultMessageRenderers,
  resolveRenderer,
  type MessageRenderer,
} from '@kirocrew/app-sdk'

const BUILTIN_ASSISTANT = defaultMessageRenderers.find(r => r.id === 'assistant')!

// A module constant (or a useMemo): the list merges the registry once per
// array identity, so a new array on every render redraws every row.
const RENDERERS: MessageRenderer[] = [{
  id: 'bubbled-assistant',
  roles: BUILTIN_ASSISTANT.roles,
  match: m => resolveRenderer(m, defaultMessageRenderers) === BUILTIN_ASSISTANT,
  render: (m, ctx) => BUILTIN_ASSISTANT.render(m, {
    ...ctx,
    wrapper: (children, isUser) => ctx.wrapper(
      <div className="flex gap-2"><AgentAvatar /><div className="bubble">{children}</div></div>,
      isUser,
    ),
  }),
}]

<ChatEmbed slotKey="coder-abc123" renderers={RENDERERS} />
```

### Hiding parts

`hide` removes parts of the embed. A hidden part is not mounted at all.

```tsx
import { ChatEmbed, type ChatEmbedHideKey } from '@kirocrew/app-sdk'

const HIDE: ChatEmbedHideKey[] = ['header', 'stop', 'toolDetails']

<ChatEmbed slotKey="coder-abc123" hide={HIDE} />
```

| Key | What goes away |
|---|---|
| `header` | The title strip. The same strip `frameless` drops, without changing the frame. |
| `attach` | The attach button. A pasted or dropped file is refused with the same notice an app without the upload grant shows, so nothing is uploaded. |
| `stop` | The Stop button and its hints. Send stays in its place: it is disabled while the draft is empty and queues a typed draft. The user then has no way to halt a running turn from the embed, so hide it only where the host offers its own stop or turns are short. |
| `queue` | The queued-message cards above the composer. A message sent while the agent works is still queued; it shows once the turn reaches it. Until then nothing in the embed shows it was kept, so a user may send it again; hide it only where the host shows its own pending state or sends while idle. The sub-agent delivery progress line ("N sub-agent results ready") sits in the same strip, so it goes away too. |
| `toolDetails` | The panel a tool row opens on click. Each tool row stays as a status pill. An open panel closes when the key is added and stays closed when the key is removed. |
| `followUps` | The follow-up suggestion chips above the composer, the note chip included. |
| `thinking` | The running turn's reasoning row (level 65). The slot read still carries `thinking`; the embed just does not draw it. |

Any other string is a type error. Hiding only removes: it never shows a part
the app has no grant for (`attach` still needs `/api/upload/file`, approvals
still need `/api/chat`), and voice input stays off either way. The transcript
and the message box cannot be hidden.

### Required permissions and limitations

The embed calls the Gateway through the host's scoped `useAppApi()` client, so
the app must grant `/api/chat` in its `permissions.api` (a builtin host passes it
in `AppApiProvider`'s `allowedApiPaths`). This entry satisfies the scoped client's
API-path check for each of these calls:

- `GET /api/chat/slots/{slot}?limit=N` — the transcript read (polled, and
  re-issued on each push signal; see below).
- `POST /api/chat` — sending, unless `onSend` is supplied.
- `POST /api/chat/slots/{slot}/approve` — Approve, Reject and Trust on a tool approval, naming the card row's target (`origin: "native"`, `request_id`, `request_mid`); a row with no `mid` sends nothing and shows as no longer pending.
- `GET /api/chat/slots/{slot}/question` — the slot's pending `ask_question` cards,
  polled every 1.5 s while a turn runs and every 10 s when idle.
- `POST /api/chat/slots/{slot}/question/answer` — answer or decline a blocking card
  (`{ask_id, answers}` or `{ask_id, dismissed: true}`).
- `POST /api/chat/slots/{slot}/question/steer` — answer a native mid-turn card
  (`native: true`, a `card_id`, no `ask_id`) by steering the answer into the
  slot's own running turn (`{card_id, message}`). Replies `{steered: true}` when
  it landed, or `{unavailable: true}` when no turn is running so the embed hands
  the answer back to the message box.
- `POST /api/chat/slots/{slot}/question/dismiss` — retire a native card's
  `needs_input` status without answering it (`{card_id}`).
- `POST /api/chat/slots/{slot}/note` — a reply's note chip ("Add to chat as a
  note"), with `optionAction: "note"`. It writes the label as the person's note
  and starts no turn, so it never calls `onSend`. A refused post (a 409, a missing
  grant, a network error) shows the chip's failure notice and keeps the offer.

File attachments upload to `POST /api/upload/file`, which `/api/chat` does not
cover: it is a separate, optional grant (see [Attachments](#attachments)).
The `/` command menu and the `@` file menu read `GET /api/slash-commands` and
`GET /api/file-search`; each is its own optional grant (see
[Command and file pickers](#command-and-file-pickers)).

Without the API-path grant the scoped client throws before any request is sent:
the transcript shows its load error, and sending and approving fail. Supplying
`onSend` removes only the send call; the poll and approvals still need the grant.

For app-token callers, approvals also require `permissions.sessionApproval`.
Without that permission, the Gateway returns 403 `session_approval_not_granted`,
even for the app's own slots. The body's `cause` says which part is missing:
`not_declared` (add `"sessionApproval": true` to `permissions` and install that
version with `kirocrew app update` or a new registration; the owner then clicks **Enable and allow chat control** on the app's page),
`consent_pending` (the owner clicks **Enable and allow chat control**),
`disabled` (the owner clicks **Enable**) or `unavailable` (retry). `error` says
the same and gives the steps. For every cause but `unavailable` it names the
app's page. The API-path grant alone does not authorize an
approval; the session ownership rules still apply. See **Ownership for app
callers** under [Approvals](#approvals).

The question card needs the same `permissions.sessionApproval`, and reaches only
slots the app owns: a question in any other session, a person's own sessions
included, is `404 slot_not_found`, grant or not. Without the grant the question
read answers 403 `session_approval_not_granted` and the embed shows no card; the
agent's question then still shows in the dashboard. The owner-wide
`/api/ask-question/*` routes refuse every app token, so they are not an
alternative. While a card is up the follow-up chips are not shown. When an answer
reaches a wait that has already ended, or a card ends while an answer is typed
into it, the typed answer is put back in the message box, unsent, with a notice.
A question read that keeps failing for another reason (offline, a server error)
shows a notice while the poll retries.

The embed shows both the blocking cards of the `ask_question` tool and the
kiro-cli native question raised mid-turn (`native: true`, a `card_id`, no
`ask_id`). A blocking card is answered through `/question/answer`; a native card
is answered by steering the chosen or typed answer into the slot's own running
turn (`/question/steer`), or retired without answering (`/question/dismiss`).
Both native routes need the same `permissions.sessionApproval` and reach only
slots the app owns, exactly like the question read. The answer carries the app's
own provenance, not the session human's, and the card is retired on delivery, so
a second steer of the same `card_id` is a `404`. A native answer that is requeued
(the turn ended as it arrived) drains as plain text, never a run command, so an
answer like `/clear` is sent as the literal words. When no turn is running the
steer replies `unavailable` and the typed answer is put back in the message box,
unsent, rather than dropped.

The embed cannot show or answer a change card, a guide offer or a browser `ask`
(sign-in, a code, taking over), and draws an MCP server's question read-only.
While the session waits on one, it shows one text notice above the composer.
While the transcript read's `needs_full_chat` is true (a change card the person
can still act on, a live guide offer, a browser `ask` or an open MCP question), it
reads "This session is waiting on something this view can't show or answer. Open
it in Sessions to respond." When the only wait is an MCP server's question the read
shows unanswered while a turn runs, it reads "This question can't be answered here. Answer it in
Sessions." The notice is text only, with no button or link; the person answers in
Sessions. The slot read (`GET /api/chat/slots/<key>`) carries `needs_full_chat`
as the slot list does.

What the embed does not do, one line each:

- No frame stream of its own. Every row comes from the transcript read, which
  returns the newest 200 rows; "load earlier" widens that by 200 rows a press,
  up to 500. Replies are displayed from that read, not from the send response.
  When the host passes `slotPush` (below), a change to the slot triggers the
  read at once; otherwise the embed polls every 1 s while a turn runs and every
  5 s when idle. After 10 s of failed reads it backs off, up to 30 s between
  attempts; after 10 s of reads answering 404 in a row it re-checks on a
  back-off counted from the first 404, up to 30 s apart, since a restarted
  gateway answers 404 for a tab it has not restored yet, and stops polling
  once the 404s have lasted 2 minutes.
- Reasoning shows only while its turn runs. The read carries the running turn's
  reasoning so far (`thinking`, level 65), and the embed draws it as one
  reasoning row in the turn's steps, where the dashboard's chat panes draw its
  newest burst. A turn's reasoning is not saved, so the row is gone once the turn ends,
  and a turn that reasoned across several tool calls shows it as one row. A host
  before level 65 draws none.
- Trust is a lasting grant, not a one-shot approval. Choosing Trust on an
  approval card approves the call and sets the session's approval policy to
  auto-approve, so later tool calls in that session run without asking until
  the policy is changed.
- No way to answer those waits in a hidden chat. A chat your app keeps out of
  the session lists (`permissions.hiddenSessions`) is not listed in Sessions, so
  an app whose hidden chats can hold these waits shows them with `ChatPanel`.

### Composer

The composer accepts multiple lines. `Enter` sends the draft, `Shift+Enter`
inserts a line break, and an Enter used to commit an input method editor (IME)
candidate does not send. The box grows with the draft up to 240 pixels, then
keeps its height and scrolls vertically. The embed's composer has no voice input:
dictation reads its settings outside the app's granted API paths.

A sent message appears at once, where the server's copy will appear. On an idle
slot that is a row at the end of the transcript. On a busy slot it is a queued
card in the queue strip above the composer, and a `queued` receipt moves it
there too. The embed keeps it until a poll returns this send: its own `user`
row by `sendId`, or its queue entry by the receipt's `queue_id` (the server
entry then takes over the same card). Once seen, it does not come back. Each
send is held on its own, so a second send made before the poll shows the first
leaves the first's copy in place. A send
whose text goes back to the composer (refused, or delivery not confirmed) drops
the row. An `onSend` handler posts on its own endpoint. If it forwards
`meta.sendId`, the server copy is found by id as for a default send. If not,
the server copy is a new `user` row with the same text, one that was not in
the transcript at send time.

A host that boxes the embed at a fixed height passes `composerMaxHeight` (in
pixels) to lower that cap, so a long draft cannot take most of the box from the
transcript. The resting (empty) size of the composer is unchanged; only the cap
moves. Omitted, the 240-pixel default applies.

While the agent is working and the draft is empty, a Stop button takes the send
button's place. It is the dashboard composer's own Stop control. The first press
asks the agent to stop, and the header then reads "Stopping…". A
second press made while that stop is still pending forces the stop: it ends the
turn at once and drops any queued messages, and a hint above the composer says
so before the press. If the forced stop itself stalls, the button comes back
after 15 seconds and the hint says to press it again. The hint shows only while
the Stop button does: typing a draft brings Send back, and Send queues the
draft. A failed stop shows an error above the composer. While the session is
compacting its context, a first press stops nothing: the header does not change
to "Stopping…", and for the next 60 seconds the hint warns that Stop will
restart the session: the chat history stays, but work in progress and queued
messages are dropped. A stop belongs to the turn it was pressed in: when the
next queued turn starts, the embed shows an unpressed Stop again. The embed's Stop is not
the dashboard guide's `composer.stop` target, which stays on the chat page. Stop calls
`POST /api/chat/slots/{slot}/stop` (`?force=true` for the second press), which
the `/api/chat` entry the embed already needs in `allowedApiPaths` covers. The
embed reads the stop phase from the `stop_state` field of
`GET /api/chat/slots/{slot}` (`idle`, `soft_pending` or `killing`), and from
its `stop_declined` field whether the next press restarts the session, so an
embed opened during that window warns before the first press. Its `turn` and
`turn_gen` fields tell it when a new turn has started.

```tsx
<div style={{ height: 420 }}>
  <ChatEmbed slotKey="coder-abc123" composerMaxHeight={160} />
</div>
```

A message sent while the session is busy waits in the session's queue. While a
turn runs, typing a message turns the Send button into a **Queue** button, so
the button says the message will wait for the current work to finish. The embed
shows each waiting message as a card above the composer, the same card the
dashboard's chat shows, and the card leaves when the message is delivered. This
covers sends from the embed itself and from any other surface (another tab, a
scheduled job). The cards are read-only in the embed: to cancel or edit a queued
message, open the session in the dashboard. Finished sub-agent results waiting
for the same turn show as one progress line instead of cards.

#### Live updates (`slotPush`)

A host that holds a realtime event stream passes a `SlotPush` to
`AppScopedApiProvider` / `AppApiProvider` as `slotPush`. It tells the embed only
two things: that its slot changed, and whether the channel is up. The embed then
reads the session the moment it changes, so a streamed reply grows as it is
written. Changes that arrive while a read is in flight collapse into one more
read, at most one every 250 ms. While the channel is up and reads succeed, the
poll is only a backstop: every 5 seconds while the agent works and every 15
seconds otherwise. Each time the channel comes up, reconnects included, the
embed reads once, since a change made while it was down was never signalled.
While the page is hidden or the host tab is inactive (`active` is `false`), the
embed holds these push reads and sends one when both are visible again. The
poll is separate: it pauses while the page is hidden, but keeps its cadence in
an inactive host tab.
When the channel is down, or the host passes no `slotPush`, the embed polls as
described below.

The signal carries no rows and no text, so the transcript read stays the only
way content reaches the app and its `permissions.api` grant and the gateway's
slot checks still apply. The dashboard's hosts (`AppHost` and the builtin
pages) pass one that signals the slots the gateway sends the app's token slot
events for:

| Slot | Signalled when |
|---|---|
| One the app owns | always; no declaration needed |
| A person's own tab (origin `user`) | the app's approved `permissions.events` holds `slots:user` |
| Any listed slot | the approved events hold `slots:all` (or `*`) |

A `slots:*` entry an app update added counts only once the owner approves it.
`slots:app:<name>` is not signalled, because it also needs `<name>`'s
`exposeToApps` opt-in, which the dashboard page does not hold. Any slot not in
the table, such as one the generic `POST /api/chat` created for another app, is
not signalled, and the embed keeps polling it at the full pace:
`connected(slotKey)` is `false` for such a slot even while the socket is up.
An app needs no new permission for its own slots.

```ts
interface SlotPush {
  connected(slotKey: string): boolean
  watch(slotKey: string, watcher: {
    onChange(): void
    onConnection(connected: boolean): void
  }): () => void
}
```

#### Polling and outages

Without a live channel the embed polls the session about once a second while
the agent works and every five seconds otherwise. A failed read is retried at
that pace, whether or not a channel is up, and stays silent. Once polls have kept failing for 10 seconds, counted from the
first failure (the gateway restarted, the session was deleted, or access was
lost), the transcript stays on its last update, the header stops showing the
session as running and its dot turns muted, a half-written reply loses its live
caret, and a notice with a Reconnect button appears above the composer. The poll
then backs off, waiting as long as the outage has lasted, up to 30 seconds
between reads. Once reads have answered 404 for 10 seconds in a row (the gateway
does not list the session: it was removed, or a restarted gateway has not
restored it yet) the poll re-checks it on a back-off counted from the first
404, up to 30 seconds between reads, and stops once the 404s have lasted 2
minutes; another failure or a success in between starts that
count again. With a page shown and every failed
read a 404, that is the moment `onStatus` reports `gone`. A push signal, a reconnect of the
channel, Reconnect or a send still
reads, and the first one that succeeds starts the poll again. Reconnect reads
the session at once: the button is disabled and
marked busy while that read is in flight, and a read that fails announces the
notice again. The first successful read clears the notice. Sending stays
available during the outage, since the gateway may be back before the next
read; a send that is refused or unconfirmed hands its text back to the composer
as usual.

A file the agent sends with `file_send` appears in the transcript as the same
card the main chat shows: a file card, or an inline player or image for
audio, video and pictures. A non-media file card opens the file through the
renderer context's `onFileOpen` when the host supplies one, and is otherwise
the download link. The card links to `/api/outbox/<filename>` (its
Save adds `?download=1`, which the gateway answers as an attachment) as an
ordinary same-origin URL, so the browser fetches it with the viewer's dashboard
sign-in and the gateway's own download checks apply. It does not go through
`useAppApi`, so the app needs no `allowedApiPaths` entry for it. A `file` row
draws a card only when its content is a file record: JSON with a non-empty
string `filename`, plus optional string `content_type` and `description` and
a number `size`. Any other row draws nothing in the embed; the main chat runs
the same check and shows such a row's text as a message instead.

A host that can open files or artifacts itself passes `onFileOpen` and
`onArtifactOpen`. The embed hands both straight to the transcript, as in the
main chat: `onFileOpen(path, { line, endLine })` turns on a tool row's file chip
and opens path links in replies, and `onArtifactOpen(slug)` opens an
`/artifacts/<slug>` link instead of following it. Omitted, the file chip stays
hidden and both kinds of link behave as before.

Keep both handlers the same function between renders while their behaviour
does not change. The transcript re-renders its messages whenever either one
changes identity, so an inline arrow re-renders it on every render of the host.
Wrap each in `useCallback`, listing what it reads as dependencies, or pass a
function defined outside the component.

```tsx
import { useCallback } from 'react'
import { ChatEmbed } from '@kirocrew/app-sdk'

// Defined outside the component, so it is the same function on every render.
function openArtifactTab(slug: string) {
  myTabs.open({ kind: 'artifact', slug })
}

function CoderChat({ viewer }: { viewer: MyViewer }) {
  // Changes only when `viewer` does.
  const handleFileOpen = useCallback(
    (path: string, opts?: { line?: number; endLine?: number }) =>
      viewer.open(path, opts),
    [viewer],
  )
  return (
    <ChatEmbed
      slotKey="coder-abc123"
      onFileOpen={handleFileOpen}
      onArtifactOpen={openArtifactTab}
    />
  )
}
```

### Attachments

The composer attaches files the way the main chat does: paste a file or
screenshot, drop one on the box, or press the paperclip to pick files. Each file
uploads to `POST /api/upload/file` through the app's scoped client. While it
uploads, the file's name shows above the composer with an "Uploading files…"
status, and the paperclip and Send wait for it; once the upload returns, the
file shows as a chip, and a chip's remove button unstages it. An attachment
alone is a sendable turn, and queues like any other send while a turn runs. On
send, images become inline image lines and other files become
`[attached_file N]` markers whose paths ride `meta.files`, exactly as the main
chat sends them. A folder token such as `@src/utils/` stays in the text as
typed: the embed does not attach folders.

The upload writes to the gateway's disk, so it is an explicit grant. Declare it
in the manifest to turn attachments on; nothing grants it by default:

```json
"permissions": { "api": ["/api/chat", "/api/chat/slots", "/api/upload/file"] }
```

Without the grant the paperclip is not rendered, and a pasted or dropped file
shows "This app doesn't accept files. Attach them in Sessions instead." above the composer instead of uploading.
The page is named by its sidebar label (`nav.sessions`), in the user's language.
A server refusal (unsupported type, over the size cap) shows the same way with
the server's reason.

A host that passes `onSend` receives the meta as a second argument on a send
with non-image attachments, `onSend(message, { sendId, files })`, and forwards
it as `meta` on its own chat POST. A send without attachments calls
`onSend(message, { sendId })`.

### Command and file pickers

The composer offers the main chat's own `/` command menu and `@` file menu, the
same components with the same keys: arrows move, Enter or Tab accepts, Escape
closes. Each menu reads through the app's scoped client, and each is shown only
when the manifest declares its endpoint; nothing grants either by default:

```json
"permissions": { "api": ["/api/chat", "/api/chat/slots", "/api/slash-commands", "/api/file-search"] }
```

| Menu | Opens on | Reads | Without the grant |
|---|---|---|---|
| Commands | a `/` at the start of the text | `GET /api/slash-commands` | no menu; `/text` sends as typed |
| Files | an `@` token at the caret, two characters on | `GET /api/file-search?q=…` | no menu; `@text` sends as typed |

Accepting a command puts it in the composer; the send runs it, as in the main
chat. Each file row shows the folder it sits in, cut from the start, so files
with the same name stay distinguishable in a narrow embed. The menu leaves out `/side`, `/btw`, `/fork`, `/onboarding` and `/kb`: the main
chat runs those in the browser, and the embed has nothing to run them with.
Accepting a file writes its `@path` token and stages the file like an
attachment, so the send carries it in `meta.files`; removing the file's chip
takes its `@path` token out of the text as well. A folder writes only its
`@path/` token, which stays text (see [Attachments](#attachments)). Staging a
picked file uploads nothing, so it needs no `/api/upload/file` grant.

Both menus are opt-in: no host in this repository declares either path today,
so they appear only in a host that does. The gateway answers the file search
only for the dashboard owner's own requests. A builtin page mounted in the
dashboard gets results. An installed app does not: declaring
`/api/file-search` gives it no working `@` menu today, since its token is
refused and the menu reports a failed search, so an installed app should not
declare it.

The main chat's `./` path completion and `$` skill menu are not offered: path
completion resolves against a project directory the embed does not name, and
the skill list is resolved against the chat's session key, which the scoped
client does not let an app choose.

### Long pastes

A long paste collapses the way it does in the main chat. Text of three lines or
more, or 200 characters or more, goes into the draft as one
`[ Paste #N · M lines ]` chip instead of its full text. The chip moves and
deletes as one unit, hovering it (or putting the caret inside it) previews the
text, and a double-click (a tap on touch) expands it back into the draft.
Copy and cut of a selection that covers a chip copy the full text, and
Cmd/Ctrl+Z after deleting a chip brings it back with its text.
`Cmd/Ctrl+Shift+V` pastes in full once, and the user's **Show Pasted Text in
Full** chat setting turns collapsing off.

On send each chip is expanded in `message`, and its block rides
`meta.pastes`, the main chat's send shape, so the transcript folds the text
back into the same chip. A refused send hands the chip back with its block, so
pressing Send again still sends the full text. A host that passes `onSend`
receives that meta, `onSend(message, { sendId, pastes })`, and forwards it as `meta`
on its own chat POST. No permission is involved: nothing is uploaded.

## Native Chat Panel

`ChatPanel` mounts Kiro Crew's native chat experience for an existing session. The required
`slotKey` selects the session. By default, the component keeps the standard embedded ChatPage
behavior. A session the app has just created with `POST /api/chat/slots` can be passed straight
away: the panel shows it before the dashboard's session list has caught up. The chat appears only
once that session is open, so a session that cannot open never puts another conversation in its
place: a session that no longer exists says so, and any other failure shows the error with
**Try again**. A session your page begins with `api.post('/api/chat/slots', ...)`, or with
`useChatSession`, is recorded as begun on your app's page, like a conversation `ChatEmbed`
begins: uninstalling the app gives it a fresh start, and nothing changes in your code. A key
that already has a conversation is left as it is.

```tsx
import { ChatPanel } from '@kirocrew/app-sdk'

<ChatPanel slotKey="coder-abc123" />
```

Set `conversationOnly` when the host app already provides navigation and needs the conversation
without ChatPage's sessions rail. This mode keeps the native transcript, composer, and composer
controls, and it leaves the host page in charge of the browser URL. The panel stays on the
`slotKey` session (or the session a memory-mode pick replaces it with), switching back when
another session becomes active, so mount one `conversationOnly` panel at a time: two on
different sessions take it from each other until one gives up after a run of quick switch-backs,
logs a console warning and stops switching back, showing no chat, until it gets a different
`slotKey` or remounts. Without `conversationOnly`, a session the user picks in the rail is shown.

```tsx
<ChatPanel slotKey="coder-abc123" conversationOnly />
```

A mounted panel keeps its session from being badged unread only while the panel can be seen.
While your page keeps it hidden (for example under `display: none`, to load a chat ahead of
time), the session is badged for replies not yet read, as if the panel were not mounted.

Set `expandSteps` when the user watches a long run and the agent's work should be readable
without a click per row. The panel's transcript then reads as if the user had turned on **Show
Thinking Inline**, **Tool calls start expanded** and **Reasoning starts expanded** in Settings:
working steps show inline, and reasoning and tool-call rows open expanded. It applies to this
panel only and never changes the user's saved settings; a row the user opens or closes by hand
keeps that choice. As with those settings, a finished turn still gathers its tool calls behind
its steps toggle. An older host ignores the prop and keeps its rows collapsed.

```tsx
<ChatPanel slotKey="coder-abc123" conversationOnly expandSteps />
```

Set `hide` to remove parts of this panel's chat, for an app that draws them itself. It takes
`ChatPanelHideKey` values, the keys of [`ChatEmbed`'s `hide`](#hiding-parts) the full chat
honors; any other string is a type error. A hidden part is not mounted, and only this panel
changes: the chat page and other panels keep theirs.

| Key | What goes away |
|---|---|
| `followUps` | The follow-up option chips above the composer, and the grey suggestion of the first option that Tab writes into an empty box. The reply's options are unchanged, so the app can read them from the transcript and draw its own. |

An older host ignores `hide` and keeps showing the chips, so an app that draws its own options
checks the level before it does: a host at `APP_SDK_LEVEL` 42 or later honors `followUps`.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const ownOptions = sdk.APP_SDK_LEVEL >= 42
<sdk.ChatPanel slotKey="coder-abc123" conversationOnly hide={ownOptions ? ['followUps'] : undefined} />
{ownOptions && <MyOptionBar slotKey="coder-abc123" />}
```

Set `onStatus` to learn what the panel's chat shows, for an app that keeps its own cover up
until the chat has caught up with a session it read itself. It is called once the panel is on
screen and again whenever that changes, with a `ChatPanelStatus`:

| `state` | Meaning |
|---|---|
| `opening` | The panel's session is not on screen yet |
| `shown` | The chat drew the session; `mids` are the server row ids (`meta.mid`) of its transcript, oldest first |
| `failed` | The session failed to open; `error` is the message the panel shows |
| `gone` | The session no longer exists |

`shown` is reported after the chat page has committed and while no session switch is in
flight, so the ids describe what is on screen. Compare them with your own read's newest
`meta.mid` rather than matching the drawn text, which differs from the source for markdown,
tables and diff cards. A host before `APP_SDK_LEVEL` 45 never calls it.

```tsx
const [caughtUp, setCaughtUp] = useState(sdk.APP_SDK_LEVEL < 45)
<sdk.ChatPanel
  slotKey="coder-abc123"
  conversationOnly
  onStatus={s => setCaughtUp(s.state !== 'opening' && (s.state !== 'shown' || s.mids.includes(newestMid)))}
/>
```

Set `attachRef` to put files into the panel's composer, a screenshot your app took for
example. The ref is filled while the panel's chat is on screen and `null` otherwise. The files
go the way of a drop: the chat checks their number and size, uploads them and shows them as
chips. The person writes, sends or takes them off; nothing is sent for them. A host before
`APP_SDK_LEVEL` 122 never fills the ref.

```tsx
const attachRef = useRef(null)
<sdk.ChatPanel slotKey="coder-abc123" conversationOnly attachRef={attachRef} />
<button onClick={() => attachRef.current?.([new File([png], 'capture.png', { type: 'image/png' })])}>Add</button>
```

| Prop | Type | Required | Purpose |
|---|---|---|---|
| `slotKey` | `string` | yes | Select the Kiro Crew session rendered by the panel |
| `conversationOnly` | `boolean` | no | Hide ChatPage's sessions rail and disable ChatPage URL synchronization |
| `expandSteps` | `boolean` | no | Show the transcript's reasoning and tool steps expanded in this panel, without changing the user's settings |
| `hide` | `readonly ChatPanelHideKey[]` | no | Parts of this panel's chat not to mount (level 42) |
| `onStatus` | `(status: ChatPanelStatus) => void` | no | Told what the panel's chat shows: opening, shown with its row ids, failed or gone (level 45) |
| `attachRef` | `{ current: ((files: readonly File[]) => void) \| null }` | no | Filled while the chat is on screen: puts files into its composer (level 122) |

## Pull Request Panel

`PullRequestPanel` is the dashboard's own pull-request view, the one the chat window's
**Changes** side panel draws: description, checks, review threads, the file diff and the
commit list, with the same provider wording and caching. An app that shows a pull request
renders it instead of restating it. It needs `APP_SDK_LEVEL >= 2`.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const link = { url, provider: 'github', number: 42, repo: 'widgets', kind: 'change' }
sdk.APP_SDK_LEVEL >= 2 && sdk.PullRequestPanel
  ? <sdk.PullRequestPanel sources={[link]} selectedUrl={url} onSelect={() => {}} />
  : <a href={url}>Open on GitHub</a>
```

Import the SDK as a namespace when you also support an older host: a named import of an
export the host does not provide fails your whole bundle at load time.

The panel reads and writes through your app's scoped client, and needs
`/api/source/pull-request` in your manifest's `permissions.api`. Without it the panel
renders the refusal "This app can't show pull requests. Only its developer can turn this
on. Developer: add `/api/source/pull-request` to the app's permissions.", with the
**Ask the agent to explain this** hand-off, and sends nothing. The hand-off opens a chat
whose draft asks the agent to explain the refusal and change nothing; the `IssueList`
and `SessionChanges` refusals offer the same one.
With it, the panel uses every endpoint below:

| Endpoint | What it backs |
|---|---|
| `/api/source/pull-request` | The pull request itself |
| `.../checks` | The live checks poll |
| `.../status` | The status glyphs on the strip's tabs |
| `.../ready`, `.../auto-merge` | **Ready for review**, **Auto-merge** |
| `.../reply`, `.../comment`, `.../resolve`, `.../unresolve` | The review-thread writes |

The matcher is the one `useAppApi()` uses and the gateway's token check uses, and a bare
path covers its children at a slash boundary. Every endpoint above is a child of the read,
so declaring `/api/source/pull-request` declares the whole family, and no manifest can
declare the read without the writes: there is no read-only panel. Declaring the read is a
real grant: the panel's writes act on the pull request through the gateway's own provider
sign-in. An app that must not hold those writes links out to the pull request instead of
rendering the panel. A built-in page keeps the dashboard's client. The panel draws no
"Add to chat" hand-off and no close control on its tabs: those write into the dashboard's
composer and source strip, which an app page does not have.

| Prop | Type | Required | Purpose |
|---|---|---|---|
| `sources` | `PullRequestLink[]` | yes | The pull requests the strip offers |
| `selectedUrl` | `string` | yes | The url of the one shown |
| `onSelect` | `(url: string) => void` | yes | Called when the user picks another tab |

## Session Changes and Diff View

`SessionChanges` is the chat window's list of the files a chat session created or
changed, the **Edited** view of its **Files** tab, with the diff of the file you pick
shown beside it. `DiffView` is the diff viewer the chat window's diff tabs draw. An
app page that embeds a chat (`ChatEmbed`, `ChatPanel`) renders them to show what that
chat changed, instead of restating either. Both need `APP_SDK_LEVEL >= 12`.

```tsx
import * as sdk from '@kirocrew/app-sdk'

sdk.APP_SDK_LEVEL >= 12 && sdk.SessionChanges
  ? <sdk.SessionChanges slotKey={slotKey} projectDir={projectDir} />
  : null

sdk.DiffView && <sdk.DiffView filePath="src/app.ts" original={before} modified={after} />
```

`DiffView` takes both texts and sends no request, so it needs nothing declared.
`SessionChanges` reads through your app's scoped client and needs two paths in your
manifest's `permissions.api`:

| Endpoint | What it backs |
|---|---|
| `/api/project/session-files` | The list of files the session changed |
| `/api/project/session-file-diff` | The diff of the file picked in the list |

The two are siblings, not parent and child, so declaring one does not declare the
other. Without the list's path, or outside an app, `SessionChanges` renders the refusal
"This app can't show this chat's changes. Only its developer can turn this on.
Developer: add `/api/project/session-files` to the app's permissions.", with the
**Ask the agent to explain this** hand-off, and sends nothing. With the list's path
alone, the list shows and picking a file renders "This app can't show this file's
changes." with the diff's path in the diff's place, with the same hand-off, sending
nothing. The diff is the change the session recorded; when
its record holds no whole before-and-after copy, the pane says so. Both reads are
read-only. A built-in page keeps the dashboard's client. The list draws no **Browse**
hand-off and picking a row does not open the file in a tab: those belong to the chat
window's side panel, which an app page does not have.

| `SessionChanges` prop | Type | Required | Purpose |
|---|---|---|---|
| `slotKey` | `string` | yes | The chat session whose changes are shown, as `ChatEmbed` takes it |
| `projectDir` | `string` | no | The session's project folder: each row names its folder relative to it, else the absolute folder |

| `DiffView` prop | Type | Required | Purpose |
|---|---|---|---|
| `filePath` | `string` | yes | Shown in the footer (click to copy) and used for highlighting |
| `original` | `string` | yes | The text before the change; empty for a new file |
| `modified` | `string` | yes | The text after the change; empty for a deleted file |
| `sideBySide` | `boolean` | no | Side by side (default) or one unified column |
| `lineNumbers` | `boolean` | no | Show line numbers (default off) |

## Issue Search

`POST /api/source/issues` lists or searches the issues of one GitHub repository
(`owner/repo`), GitLab project (`group/sub/project`), Jira project (`PROJ`), Linear
team (`ENG`) or ServiceNow table (`incident`), through the gateway's own `gh`/`glab`
sign-in, the Jira API token in `dashboard.jira_auth` (the one the Issues panel reads
Jira with), a Linear personal API key stored in Settings > Secrets as `LINEAR_API_KEY`,
or a ServiceNow API key (see [ServiceNow](#servicenow); without a stored key, either
answer is a 503 `provider_error` that says to add it). It answers the owner's dashboard session only: an app token is
refused (403) whatever its manifest declares, as for `/api/source/pull-request`. On an
app page, `useAppApi()` allows the path only when the manifest declares
`/api/source/issues` in `permissions.api`. The grant is separate from
`/api/source/issue` (one issue by URL): a bare path covers itself and its children at
a slash boundary, so neither declares the other. The owner gate, audit and error
shape are the ones `/api/source/issue` uses.

The request and response types are `IssueSearchRequest` and `IssueSearchResponse` in
`website/src/types/index.sources.ts`. In short:

| Field | Meaning |
|---|---|
| `provider`, `scope` | Required. `github`, `gitlab`, `jira`, `linear` or `servicenow` |
| `host` | A GitHub Enterprise or self-managed GitLab host on the gateway's allowlist (`dashboard.github_hosts`, `dashboard.gitlab_hosts`); defaults to github.com / gitlab.com. Required for Jira: a `*.atlassian.net` site or a `dashboard.jira_hosts` entry, with credentials in `dashboard.jira_auth` (a Jira served under a context path such as `/jira` is not searchable yet). Omitted for Linear. Required for ServiceNow: the instance its stored key belongs to |
| `state`, `assignee`, `author`, `labels`, `text` | Structured filters; `assignee: 'me'` is the signed-in user. A Jira `assignee`/`author` is an account ID on Cloud and a username on Server/Data Center. A Linear person is `me`, an email address or a display name, and a ServiceNow one `me` (the user the stored API key runs as), a user name or an email address. ServiceNow refuses `labels` (400): its records have none |
| `raw` | GitHub search qualifiers, a GitLab filter string (`labels=bug&milestone=v1`), Jira JQL or a Linear `IssueFilter` JSON object (`{"priority":{"eq":1}}`). Replaces the structured filters. GitHub's cannot name another repo, org, user or owner, or use `OR`/`AND`/`NOT` or parentheses; GitLab's cannot set paging, ordering or `scope`; JQL is ANDed, in parentheses, with `project = <scope>`, so its parentheses must balance, and it cannot use `ORDER BY`. A Linear filter may use `or`/`and`, and is ANDed under the team, so nothing in it can reach another team. A ServiceNow encoded query is ANDed after the structured filters instead of replacing them (see [ServiceNow](#servicenow)) |
| `sort`, `order`, `limit`, `cursor`, `refresh` | `updated`/`created`, `desc`/`asc`, 1 to 100 (25), the previous page's `nextCursor`, and a cache bypass (results are kept 30 seconds) |

Each `IssueSummary` carries a url built from the validated scope, a display `key`,
labels, people, counts, a plain-text `excerpt` and `linkedChanges` (`[]` from every list
API). GitHub pull requests never appear. `total` is `null` when the provider does not
report one (Jira Cloud and Linear never do); GitHub search and Linear stop at a
1,000-result window. Jira fills `priority` and reports `commentCount` as 0, because its
search API returns no count, and a Linear `commentCount` is `0` because its list API
reports none.

### ServiceNow

The gateway reads ServiceNow's Table API itself, read-only, with an inbound REST API
key (ServiceNow's Washington DC release and later) sent as the `x-sn-apikey` header.
The owner stores the key in Settings > Secrets as `SERVICENOW_API_KEY` and the
instance it belongs to as `SERVICENOW_INSTANCE` (`acme.service-now.com`, or that host
after `https://`). Both are vault-only: never read from `.env` or the environment,
never logged or returned. No other sign-in is supported. An access policy on the
instance can limit the key to the Table API and `GET`.

- **One instance.** `host` must be a `<name>.service-now.com` host (no port, path or
  userinfo; letter case and a trailing dot are ignored), and exactly the stored
  `SERVICENOW_INSTANCE`. Any other host is refused (400) before any call, so an app
  cannot send the key to another instance, and a redirect is never followed. Only
  standard `*.service-now.com` instance domains are supported: a custom domain in
  front of an instance, or another ServiceNow cloud's domain, is refused.
- **One table.** `scope` is `incident`, `problem`, `change_request`, `sc_req_item` or
  `sc_task`; anything else is refused. The gateway fixes the field list, ordering
  (`sort`, `order`, then `sys_id` in the same direction, so records with the same time
  keep one order across pages) and paging.
- **`raw`** is an encoded query, ANDed after the structured filters (including the
  default `state: 'open'`; send `state: 'all'` for closed records too). Each term is
  `<field><operator><value>` with a lower-case column of the table itself (no
  dot-walking, which would filter on another table's records) and one of
  `=`, `!=`, `<`, `<=`, `>`, `>=`, `LIKE`, `NOT LIKE` (or `NOTLIKE`), `STARTSWITH`, `ENDSWITH`, `IN`,
  `NOT IN`, `ISEMPTY`, `ISNOTEMPTY`, `BETWEEN`. It cannot use `^OR` (use `IN`),
  `^NQ`, `^EQ`, `ORDERBY`, `GROUPBY`, related-list or sub-queries, `DYNAMIC`, a
  `javascript:` value (also spelled with HTML entities, such as `javascript&colon;`),
  `%`, or an empty term; a field starting with `or`, `nq`,
  `eq`, `ir_` or `goto` (such as `order`) is refused for the same reason.
- **Rows.** `key` is the record number (`INC0010001`) and `number` its digits;
  `title` is `short_description`; open or closed is `active`, which means the same
  on all five tables, and `statusLabel` is the `state` display value; `priority`
  is its display value; `assignees` is `assigned_to`, `author` is `opened_by`;
  `excerpt` is from `description`. `labels` is always `[]`, `commentCount` is `0`
  (the Table API reports none) and `total` comes from `X-Total-Count`. The `url` is
  `https://<instance>/<table>.do?sys_id=<sys_id>`, built by the gateway.
- **One record.** `POST /api/source/issue` reads that same URL form. Other forms
  (`nav_to.do?uri=...`, `/now/nav/ui/classic/...`, Workspace and Service Portal
  links, extra query parameters) are not supported. Its comments section is empty
  and listed in `partialSections`: comments and work notes are not read.
- **Errors** are the gateway's own text, never ServiceNow's.
- **Validation.** This provider is tested against a mocked Table API only, not
  yet against a live instance.

## Issue List

`useIssues`, `IssueList` and `IssueCard` show the issues [Issue Search](#issue-search)
returns, through one query (`IssueSearchRequest`) and one result shape
(`IssueSummary`). The views draw all five providers the route serves (GitHub, GitLab,
Jira, Linear and ServiceNow) from that shape. They need
`APP_SDK_LEVEL >= 6` and `/api/source/issues` in your manifest's `permissions.api`.
Without the declaration, or outside an app, the components render the refusal "This app
can't show issues. Only its developer can turn this on. Developer: add
`/api/source/issues` to the app's permissions.", with the **Ask the agent to explain
this** hand-off, and send nothing; the hook reports an `AppApiPermissionError` with the same text. Declaring
`/api/source/issue` (one issue) does not cover the list. A built-in page keeps the
dashboard's client. [issues-guide.md](issues-guide.md) walks through a first list.

```tsx
import * as sdk from '@kirocrew/app-sdk'

sdk.APP_SDK_LEVEL >= 6 && sdk.IssueList
  ? <sdk.IssueList query={{ provider: 'github', scope: 'acme/widgets', state: 'open' }} view="expanded" showFilters />
  : <a href="https://github.com/acme/widgets/issues">Open the issues on GitHub</a>
```

The query is the request body [Issue Search](#issue-search) describes.

`useIssues(query, { enabled? })` pages through the response's `nextCursor`. The query
minus its cursor is the cache key, so a changed query starts again from the first
page.

| Returns | Type | Purpose |
|---|---|---|
| `issues` | `IssueSummary[]` | Every page loaded so far |
| `isLoading` | `boolean` | The first page is loading |
| `error` | `Error \| null` | The last failure, or the refusal |
| `hasNextPage`, `fetchNextPage` | `boolean`, `() => void` | Paging |
| `isFetchingNextPage` | `boolean` | A next page is loading |
| `isFetchNextPageError` | `boolean` | The last failure was a next-page read; absent on an older host |
| `refetch` | `() => void` | Read every loaded page again |

| `IssueList` prop | Type | Required | Purpose |
|---|---|---|---|
| `query` | `IssueSearchRequest` | yes | What to list; a new query replaces the filter bar's edits |
| `view` | `'condensed' \| 'expanded'` | no | One row per issue (default) or one card |
| `showFilters` | `boolean` | no | State, assignee (`me` included), labels and search text; hidden while `query.raw` is set, since a raw query replaces those filters, except on ServiceNow, where `raw` is ANDed with them; the labels box is left out for ServiceNow |
| `onSelect` | `(issue: IssueSummary) => void` | no | Makes each row a button; without it a row links out |
| `emptyText` | `string` | no | Replaces the empty-state text |

`IssueCard` takes `issue`, `view` and `onSelect` and renders one issue on its own.
The condensed row shows the provider mark (a neutral link mark for ServiceNow, which
has no bundled logo), the key (`#4821`, `CREW-142`), the title,
up to two labels (hidden when narrow), the provider's `statusLabel` and the updated
time. The expanded card adds the project, a three-line excerpt, priority, every
label, the first assignee, the author, the comment count (left out for Jira, Linear and ServiceNow, whose searches return none) and linked-change count, and an
**Open in &lt;provider&gt;** link. Every provider string is rendered as text, links
open only `http(s)` urls in a new tab with `rel="noopener noreferrer"`, and an avatar
loads only from an `http(s)` url.

## Project Picker

`ProjectPicker` is the dashboard's own project-directory picker, the one the chat
sidebar's folder settings and the composer's project chooser open: **Favorites**,
**Recent**, **Browse**, the system folder picker in the desktop app, and **New folder**.
An app that asks for a project directory opens it instead of restating it, so a
directory reachable there is reachable in your page, spelled the same way. It needs
`APP_SDK_LEVEL >= 7`.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const [open, setOpen] = useState(false)
const browse = useRef<HTMLButtonElement>(null)

sdk.APP_SDK_LEVEL >= 7 && sdk.ProjectPicker
  ? <sdk.ProjectPicker open={open} onOpenChange={setOpen} anchorRef={browse} startPath={dir} onSelect={setDir} />
  : null
```

The picker needs every path it sends in your manifest's `permissions.api`:
`/api/browse-dirs` (the listing), `/api/browse-dirs/create` (**New folder**),
`/api/recent-projects` and `/api/favorite-projects` (the list, and adding or removing
a favourite). Declare the three bare families `/api/browse-dirs`,
`/api/recent-projects` and `/api/favorite-projects`: a bare entry covers its children,
while an exact `=/api/browse-dirs` leaves **New folder** out and the picker refuses.
With any path missing, or outside an app, it renders the refusal "This app can't show
the project picker. Only its developer can turn this on. Developer: add `<path>` to the
app's permissions." naming the first
missing path, with no **Ask the agent** hand-off (it would leave your page and lose
what the form had not saved), and sends nothing. Declaring them is a real
grant: **New folder** creates a directory on the gateway's disk, and a favourite is
written to the user's settings. A built-in page keeps the picker as the dashboard has
it.

| Prop | Type | Required | Purpose |
|---|---|---|---|
| `open` | `boolean` | yes | Whether the picker is shown; closed, it renders nothing |
| `onOpenChange` | `(open: boolean) => void` | yes | Called with `false` when the picker asks to close |
| `onSelect` | `(path: string) => void` | yes | Called with the absolute directory chosen |
| `anchorRef` | `RefObject<HTMLElement \| null>` | no | The element the popover hangs from |
| `anchorRect` | `DOMRect \| null` | no | An anchor rectangle, when there is no element |
| `startPath` | `string` | no | Where **Browse** opens; empty opens at the gateway user's home |

## File Tree

`FileTree` is the dashboard's own project file tree, the one the chat window's **Files**
rail draws: expandable folders read one level at a time, changed files coloured, and a
filter over the names it has listed. An app that shows a project's files renders it
instead of restating it. It needs `APP_SDK_LEVEL >= 19`.

```tsx
import * as sdk from '@kirocrew/app-sdk'

sdk.APP_SDK_LEVEL >= 19 && sdk.FileTree
  ? <sdk.FileTree projectDir={dir} onOpenFile={openInMyViewer} searchQuery={filter} />
  : null
```

The tree reads through your app's scoped client and needs `/api/project/tree` in your
manifest's `permissions.api`. Without it, or outside an app, the tree renders a refusal
naming the path and sends nothing. `/api/project/git/status` is a separate entry:
declare it to colour changed files, or leave it out and the rows are drawn plain and no
status request is sent. Left out, nothing says the marks are missing: the tree looks the
same as one where nothing changed, so tell your users if your page relies on them. Declare the two exact entries; the `/api/project` prefix would cover
both, but it also grants the diff, log and session file reads. When a declared status read
fails, a notice above the rows says why the colours are missing. A failed tree read takes the
tree's place only before anything is listed; a failed refresh keeps the listed tree, its open
folders and selection under an inline "Couldn't refresh the file list; showing the last one."
with a Retry beside it. A failed status read's notice carries a Retry too. No notice in your app's tree
offers **Ask the agent**, including the tree's own notices for unreadable or failed folders: it
would leave your page and lose what the page had not saved. The
`permissions.api` check runs in the page, like every scoped request: it is a frontend
guardrail, not a server boundary, and the gateway's own checks below are what confine the
read.

The gateway lists only a directory it knows as a project (a chat's project folder), and
keeps its sensitive-path refusals: any other `projectDir` shows "Folder not found",
and a refused one "No access to this folder". Pick one with [`ProjectPicker`](#project-picker) or take it from a chat you
show. The tree reads no file contents: clicking a file hands its absolute path to
`onOpenFile`, and showing it is your page's job; reading the file through your scoped
client needs `/api/file-read` declared too. The person's **Show hidden files** setting
in the Files rail carries over, so with it on the tree also lists the names (never the
contents) of git-ignored dot-files, still behind the sensitive-path refusals. The row menu's **Add to chat**,
**Upload files…**, **New file…** and **Download**, the drag onto the composer, and the
rows other installed apps contribute are not offered, so the rows carry no menu: those
act on the dashboard's composer and dialogs, or send requests outside the tree's two
reads. A built-in page
keeps the tree as the dashboard has it.

| Prop | Type | Required | Purpose |
|---|---|---|---|
| `projectDir` | `string` | yes | The project directory listed; empty renders nothing |
| `onOpenFile` | `(path: string) => void` | no | Called with a file's absolute path once each time the opened file changes (see below) |
| `selectedPath` | `string \| null` | no | Absolute path of the file your page shows, echoed as the selection; a project file you set here becomes the opened file |
| `searchQuery` | `string \| null` | no | Shows only the rows whose names match; empty shows all. Opening a match closes the filter and shows the file in place, as the Files rail does; a new query filters again |

`onOpenFile` fires once per change of the opened file: the first file the user opens, then
each different one. The opened file is the last one the tree reported, or a project file
you set as `selectedPath`. A listing refresh, a filter change, the second notification of a
click on a filtered row, a multi-selection, re-clicking the opened file and the tree
adjusting its rows to a `selectedPath` you set never fire it.
Limits: setting `selectedPath` to `null` or to a file outside the project leaves the tree's
row selected, as in the Files rail, so picking the file you just closed fires only after
another file has been opened. A refresh that leaves exactly one file of a multi-selection
(the others were deleted) reports that file as opened, as the Files rail does.

## Host Sessions

`useHostSessions()` gives your page the person's own sessions as the dashboard's session
list holds them, live, and the acts a person takes on one from there: reply or steer it,
approve or reject the tool it waits on, and start a new session without leaving your page.
Each session reads as its sidebar row does (title, agent, running, message count, newest
message, a pending approval). `needsFullChat` is true while the session waits on something
`ChatEmbed` cannot show or answer: a change card, a guide offer, a browser sign-in or
other `ask`, or an MCP server's question (a form or link the server asks first). Send the person to the session for those, with
`useChatLauncher().openChat({ slotKey })`. A page reading `/api/chat/slots` itself finds the
same answer in each slot's `needs_full_chat`. It turns false soon after the wait ends,
also when a card, offer or `ask` expires with nobody acting. It needs `APP_SDK_LEVEL >= 8`, and since a host can report 8
before it has this hook, read it off a namespace import:

```tsx
import * as sdk from '@kirocrew/app-sdk'

// Absent on an older host: mount the view that calls it only when it is there.
const hasHostSessions = typeof (sdk as Record<string, unknown>).useHostSessions === 'function'

// Inside that view:
const { sessions, can, send, decide, create } = sdk.useHostSessions()

await send(session.key, 'Check the failing test first', { steer: session.running })
const result = await decide(session.pendingApproval!, 'approve')
if (result.outcome !== 'decided') showNotice(result.message)
```

| Member | Sends | Declare |
|---|---|---|
| `sessions` | the list, and the default agent an agent-less session is labelled with | `/api/chat/slots`, `=/api/config/default-agent` |
| `send(key, message, { steer })` | `POST /api/chat` | `=/api/chat` |
| `decide(approval, action)` | `POST /api/chat/slots/<key>/approve` for a session's own request, `POST /api/approvals/<id>/<action>` for a background one | `/api/chat/slots`, `/api/approvals` |
| `create()` | `POST /api/chat/slots`, and the default memory mode a new session starts with | `/api/chat/slots`, `=/api/dashboard/config` |

Each member checks its own paths. One you have not declared sends nothing: `sessions` is
`null`, and `send`, `decide` and `create` reject with an `AppApiPermissionError`. `can`
says which members you may use, so you can hide a control that would refuse. Declaring
them is a real grant: your page can then write in the person's sessions in their name,
and the install prompt says so.

- `send` resolves to `{ status, reason? }`: `dispatched` or `queued` when it was accepted,
  `refused` with the server's reason, `unknown` when it was accepted but its answer could
  not be read (it may be running, so do not resend), `response-late` when no answer came in
  time (check the session before sending again) and `transport-error` when it never left.
  The message shows at once in every dashboard tab that has the session open, as one typed
  in the composer does. Its text is your app's, not words the person typed, so it goes out
  as context: a picture path it names reaches the model as its path, naming an MCP server
  offers no sign-in, and a steer leaves a pending approval open for `decide`.
- `decide` takes the `pendingApproval` object from `sessions` and resolves to
  `{ outcome: 'decided' }`, or `settled` (someone else decided it first), `gone` (it is no
  longer pending) or `failed`, each with the sentence the dashboard's approval card shows.
  An approval object you built yourself decides nothing.
- A `pendingApproval` with `rejectOnly: true` is a first-use AWS card, whose account and
  role only the chat's own card shows, or a call that Kiro's safety check flagged. Offer Reject only, and send the person to the
  session to approve it: an approve sends nothing and resolves to `reject-only`, with a
  sentence that says so, while a reject is sent as usual. An older host's approval has no
  `rejectOnly`, so test `rejectOnly === true`.
- `create` resolves to `{ key }`; the new session is the person's, as **New session** in
  the sidebar makes it, and appears in `sessions` when the list updates.

Open a session in the chat with `useChatLauncher().openChat({ slotKey })`. Read a
session's messages, the cron list or the subagent list through `useAppApi()`
(`GET /api/chat/slots/<key>?limit=N`, `GET /api/crons`, `GET /api/spawn`), declaring each.
A built-in page gets every member as the dashboard has it; outside an app every member
refuses.

## Composer Spot

`useComposerSpots()` gives your [startup component](manifest-reference.md) (`ui.startup`)
its own box just right of the send button in the main chat page's docked composer, and
tells it which session that composer shows, whether the draft is empty and whether the
composer is offering a send. It needs `APP_SDK_LEVEL >= 99` and no `permissions.api`
entry. It grants nothing: it cannot send, change the draft or read what is in it. The box
is display-only, because an app never sends for the person from beside send. While
your startup component that calls the hook is mounted, its `useAppApi()` client may
read anything it declares but may write only to your app's own `/api/apps/<name>/`
routes; any other `POST`, `PUT`, `PATCH` or `DELETE` rejects with
`AppApiPermissionError`. [`useHostSessions()`](#host-sessions) `send`, `decide` and
`create` reject the same way (`can.send`, `can.decide` and `can.create` are `false`),
and so do `useChatLauncher().createChat` and an `openChat` that would send. A draft-only `openChat` (`autoSend: false`, a `memoryMode` or
`sessionFolder: false`) still works. This is an SDK guardrail, not a server boundary:
a raw `fetch` from the same origin is outside what the SDK can stop.

```tsx
import * as sdk from '@kirocrew/app-sdk'
import { createPortal } from 'react-dom'

const spots = sdk.useComposerSpots?.() ?? []
// One entry per docked composer on screen; today zero or one.
return <>{spots.map(spot => spot.box && spot.canSend && spot.empty
  && createPortal(<QuickPromptsList />, spot.box))}</>
```

| Field | Meaning |
|---|---|
| `box` | Your own `HTMLElement`, or `null` when the cap dropped your app (and for the moment before the host has drawn it). Render into it with `createPortal`. |
| `dropped` | `'cap'` when two other apps hold the boxes; absent otherwise. |
| `sessionKey` | The session the composer shows: the `key` `useHostSessions` lists it under. |
| `empty` | No text, files, session references or quote in the draft, and no IME composition open. |
| `canSend` | The send slot offers send, Resume, Stop or steer. False while a terminal command is in the composer, another tab holds the typing lock or a compaction holds the session: hide your content then. |

The hook returns `[]` everywhere but a startup component, and wherever the main chat page
draws no dock: an embedded or pop-out chat page, Split View, a new chat with no session
yet, and the phone layout. No other composer (a split pane, the side chat, a crew chat
window, a Bot thread) has a box. Your component re-renders when a composer appears or
goes, when it switches session, and when `empty` or `canSend` changes.

- **At most two apps get a box**, the same cap session controls have. An app that holds
  a box keeps it until its startup component unmounts; a box left over goes to the other
  calling apps in the order they first called. Apps that first call in the same render
  are taken in name order.
- **A dropped app is told.** Its entry has `box: null` and `dropped: 'cap'`.
- **The host owns the box.** It is 32px square and clips what you draw
  (`overflow: hidden; contain: layout paint`), so a `position: fixed` layer or anything
  larger stays inside it. The host names it "&lt;your app&gt; controls" for assistive
  technology and shows your app's name on hover and focus; nothing you draw changes
  either. Put one control in it.
- **Keys stay in the box.** A key or IME event inside it reaches your own handlers and
  never the editor or the composer's shortcuts. After your control acts, the host puts
  focus back in the editor only when the editor had it before and focus would otherwise
  be lost, so your open menu keeps its focus.
- Turning your app off, or the owner withdrawing its startup approval, unmounts your
  startup component and its box goes with it.

## Browser Sites

`useBrowserSites()` reads the pages your app's own agent may browse and lets your page
ask the owner to change that list. It needs `APP_SDK_LEVEL >= 13` and no
`permissions.api` entry: it reads and writes your app's own
`/api/apps/<name>/browser-sites`.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const { sites, active, loading, error, refresh, requestAdd, requestRemove, requestDisable } = sdk.useBrowserSites()
// sites:  [{ site: 'https://music.example.net/song/*', source: 'owner', status: 'approved' }, ...]
// active: the sites the agent may open right now
const result = await requestAdd('https://music.example.net/song/*')
if (!result.ok && result.code === 'declined') { /* the owner pressed Cancel */ }
```

Each row has `site`, `source` (`app`: your manifest's `permissions.browserSites`
declares it; `owner`: the owner added it) and `status` (`approved`, `pending`: declared
and not yet approved, `disabled`: the owner turned it off, or `removed`: a declared site
the owner removed, listed so it can be added back and never in force).

- `requestAdd(site)` widens the list: a new site, a turned-off or removed one back on, or a
  declared one still waiting. The dashboard shows its own dialog with the site and what the agent
  may then do, and sends the change only when the owner presses **Allow site**. A new
  site follows the `permissions.browserSites` entry rules: an `https://` origin with a
  path pattern; no bare `*`, wildcard host, IP, `localhost`, port or public suffix.
- `requestRemove(site)` and `requestDisable(site)` only shrink the list, so they apply at
  once. The agent's next browser step is refused on that site, and a tab on it is blanked.
  Neither acts on a `removed` row (`not_listed`).

Each resolves `{ ok: true, sites, active }`, or `{ ok: false, code, error }` with `code`
one of `declined`, `bad_site`, `too_many`, `not_listed`, `bad_action`, `not_found`,
`app_token_forbidden`, `dashboard_session_required`, `owner_only` or `request_failed`.

Your backend and your agent read the same list with
`GET /api/apps/<name>/browser-sites` (the app token reaches it), which answers
`{ sites, active }`. Only the owner's dashboard may change it: the `POST` refuses your
app token, an agent's tools and every other session. A browser step your agent takes off
the list is refused with `site_not_allowed`, and the message names the sites in force.

The dialog is a guardrail, not a security boundary: your page runs in the dashboard's
document with the owner's session, and a backend that mints an owner token through the
local owner mint reaches the `POST` too, as it reaches `/enable` (see the
[trust model](../architecture/app-platform-trust-model.md)).

## Keep Alive

`useKeepAlive(busy)` keeps your routed page running, hidden, when the person opens
another dashboard page, for as long as `busy` is true: a recording, an upload, anything
that must not stop when the page closes. It needs `APP_SDK_LEVEL >= 16` and no
`permissions.api` entry.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const status = sdk.useKeepAlive?.(recording) ?? 'unsupported'
// 'off' | 'on' | 'refused' | 'unsupported'
```

It is never on by default. Set `busy` true only while the work runs, and back to false
as soon as it ends: a hidden page closes once no caller is busy.

You may call it from several components. The page stays while any of them passes
`busy` true; one caller going false, or unmounting, ends only its own hold.

- While your page is hidden, every dashboard page shows a bar naming your app, with
  **Open** (back to your page, the same instance) and **Stop** (the page closes, as it
  would without keep-alive). `useAppInfo().active` is `false` while hidden.
- At most two apps hold a keep-alive at once. A third gets `refused`; ask again by
  setting `busy` false and then true.
- A hidden page also closes when your app throws, or is turned off or uninstalled from
  this dashboard.
- `unsupported` means the surface cannot keep the page: a side-panel tab, a desktop
  window, or a popped-out page.
- Moving the page in and out of view moves its elements, so an `<iframe>` in it
  reloads each time.
- While hidden, the SDK leaves the dashboard the person is using alone: `useNavigate`
  and `useChatLauncher().openChat` do nothing (a console warning says so), and a
  `ChatPanel` neither opens its session nor shows its chat until the page is shown
  again. Your own timers, sockets and microphone keep running. Read
  `useAppInfo().active` to hold back anything else of yours that touches the page
  around it.

## Claim Chat Links

`useClaimChatLinks(claim)` lets your routed page show a chat itself when the person
clicks a chat link (`/chat?sid=<key>`) in a hover card, for example in your own
`ChatEmbed`, instead of the dashboard moving to `/chat`. It needs
`APP_SDK_LEVEL >= 86` and no `permissions.api` entry of its own. From level 108 it
also gets a chat link clicked in a chat message's text, such as a reply in your
`ChatPanel`.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const [shown, setShown] = useState<string | null>(null)
const claiming = sdk.useClaimChatLinks?.((sessionKey) => {
  setShown(sessionKey)
  return true          // handled: the dashboard stays on this page
}) ?? false
```

- `claim` gets the link's session key, never its URL. Return `true` when you showed the
  chat. Return anything else, or throw, and the link opens as it does today. Pass
  `null` to stop claiming.
- It returns whether the claim is registered. It is only on the routed page while it is
  on screen: never on a side-panel tab, a startup module or a desktop window, and not
  while a kept page is hidden (`useKeepAlive`). It ends when the page unmounts.
- Only a card's links and, from level 108, a message's links reach it, and only links
  the dashboard would open in place as a chat. A middle or modified click, which asks for
  a new tab, skips it. The click checks that guard every card link still run first, so a
  card cannot call it without the person's own click. In a message it is asked before
  the chat's own session switcher, so a link to an open chat reaches it too; a link to a closed chat does not. A link
  outside chat message text, such as one in a notification, never does.
- Several components may call it. The newest registration is asked first; the first one
  that returns `true` takes the link.
- Showing the chat still needs your declared chat paths, as for any `ChatEmbed`.

## Guide on Your Page

Show people around your own page. You name the controls and write the steps; the
dashboard draws the outline, the arrow and the card beside each control, scrolls to it,
and handles phones, dark mode and screen readers. It needs `APP_SDK_LEVEL >= 128` and no
`permissions.api` entry. Use the namespace import: an older host lacks these names, and a
named import of a missing one stops your whole app from loading.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const STEPS = [
  { target: 'filter', text: 'Pick a month here.' },
  { target: 'export', text: 'Export sends that month as a file.' },
]

function Reports() {
  const [step, setStep] = useState<number | null>(null)
  const filterRef = sdk.useGuideTarget?.('filter')
  const exportRef = sdk.useGuideTarget?.('export')
  return (
    <>
      {sdk.AppGuide && <button onClick={() => setStep(0)}>Show me around</button>}
      <select ref={filterRef}>…</select>
      <button ref={exportRef}>Export</button>
      {sdk.AppGuide && <sdk.AppGuide steps={STEPS} step={step} onStep={setStep} />}
    </>
  )
}
```

| `AppGuide` prop | Meaning |
|---|---|
| `steps` | Each step's `target` (the id you gave `useGuideTarget`) and `text` (one or two short sentences, in the person's language). Add `caution: true` when the control removes data: the step then says so |
| `step` | The index of the step shown; `null` is closed. Your page holds it |
| `onStep(next, finished)` | The person pressed Next (`next` is the next index), or the guide ended (`next` is `null`). `finished` is true only when they reached the end; Close and Escape give `false` |

- **Start it from a press.** The person asks for the guide; do not open it by itself over
  their work.
- To wait for the person to do something, leave `step` as it is and set the next one when
  they have done it. Pressing the control itself does not move the guide on.
- A step whose control is not on screen still shows its text, with Next and Close, and
  keeps looking for the control. The console says when no single one is shown.
- It hides while a modal dialog is open, while the dashboard's own guide is showing and
  while your kept page is hidden, then returns at the same step. It is drawn at your page's
  level, above your content: whatever the dashboard puts over your page covers it.
- It works on your routed page only, not in a side-panel tab, a startup component or a
  desktop window. It cannot point into a frame, or into a dialog that is outside your page.

### Your own look

Give the dashboard your components and it draws with them, for `AppGuide` and for an
agent's [`app.show`](manifest-reference.md) guide on your page alike:

```tsx
import type { GuideStepProps } from '@kirocrew/app-sdk'

const Circle = ({ rect }: GuideStepProps) => (
  <div style={{ position: 'absolute', ...rect, borderRadius: '50%', outline: '3px solid var(--accent)' }} />
)
const Bubble = ({ text, step, total, next }: GuideStepProps) => (
  <div className="my-bubble">
    <p>{text}</p>
    <button onClick={next}>{step === total ? 'Done' : 'Next'}</button>
  </div>
)

sdk.useGuideUi?.({ highlight: Circle, showStep: Bubble })
```

Call it in your routed page. It holds until that component unmounts. Leave a part out and
the dashboard draws that part.

| Prop both components get | Meaning |
|---|---|
| `source` | `'page'` for your `AppGuide`, `'agent'` for an agent's guide |
| `app`, `target`, `text` | Your app's display name, the control's id and the step's line |
| `rect` | The control's box, in pixels from the corner of the layer `highlight` draws in |
| `step`, `total` | 1-based, over the whole guide |
| `caution` | The control removes something. The dashboard shows its warning above your drawing |
| `next()` | The person went on. On the last step this finishes the guide. It does nothing once another step is shown |
| `close()` | The person ended it early |

- **Define the components at module level.** One made while rendering is a new component
  each time, so React remounts it.
- `highlight` draws over the page area only and takes no clicks. `showStep` draws in a box
  beside the control. Each box clips what you draw, `position: fixed` included.
- The dashboard always draws "From &lt;your app&gt;" and a Close button above `showStep`,
  so you need no close button of your own.
- Label the button that calls `next()` Next, and Done on the last step: the line of an
  agent's guide names them.
- Call `next()` only from the person's press. A step that moves on by itself skips lines
  the person never read, and on an agent's guide it skips the agent's steps too.
- When a component throws while drawing, the dashboard draws that part itself, at the same
  step, until the page is loaded again. An error in your click handler is yours to catch.
- Your look appears only while the control is on screen; otherwise the dashboard's card
  says what is going on.
- Follow `useTheme()` and the person's reduced-motion setting. Never make a step look like
  an approval: no Allow, Approve or Trust button.

## Drafts

An app send to `POST /api/chat` that sets `"hold_for_draft": true` is answered
`409 {"code": "owner_drafting", "retry_after"}` while a person has an open draft in that
session, and nothing is queued; retry after `retry_after` seconds. Without the field a
send is never held.

`ChatEmbed` reports its own composer for its `slotKey`, as the chat page does: open from
the person's first edit until the draft is sent or emptied, and for at most 60 seconds
after the last key press. It reports only while your page is shown. You write no code
for it. When the Gateway is full and does not hold that draft, the embed tells the
person above the composer that app messages may arrive while they type.

`useDraftReport()` is for drafts your page keeps for sessions whose embed is not
mounted, such as a queue of cards that each keep an unsent reply. It needs
`APP_SDK_LEVEL >= 95` and no `permissions.api` entry.

```tsx
import { useEffect } from 'react'
import * as sdk from '@kirocrew/app-sdk'

const reportDraft = sdk.useDraftReport?.()
const hasDraft = keptText.trim() !== ''
useEffect(() => {
  if (!reportDraft || !hasDraft) return
  reportDraft(sessionKey, true)
  return () => reportDraft(sessionKey, false)
}, [reportDraft, sessionKey, hasDraft])
```

- Call it from an effect or an event handler, never while rendering: a render that
  never commits would leave its hold with nothing to clear it.
- A session you report open stays open, with no idle lapse, until you report it
  `false`, the component that called the hook unmounts, the tab's connection to the
  Gateway closes, or 4 hours pass since the tab last sent it open. A reconnect reports
  it again and starts a new 4 hours.
- Report `false` as soon as the person sends that reply or discards it. Until you do,
  for up to those 4 hours, every `hold_for_draft` send to that session, from any app,
  gets the 409. A sender should bound its retries and give up or tell the person after
  a few.
- To hold one draft past 4 hours, report it `false` and then `true` again. Reporting
  `true` again while it is still held sends nothing to the Gateway.
- You may hold several sessions at once, up to 64 per tab. A session the Gateway does
  not have open holds nothing until it opens.
- When the Gateway is full it does not hold a session you report open, and
  `useDraftReport(onRefused)` calls `onRefused(sessionKey)`. Tell the person that sends
  there will not wait. The tab sends that session again when you clear another kept
  draft, report it open again, or the tab reconnects.
- Only the session key and the open flag leave the browser, never the draft.

## Session Title Ready

A [`contributes.sessionCreateItems`](manifest-reference.md) row whose route answers
without a `title` leaves the session to be named from the person's first message. To
hear that name, declare `backend.hooks.on_session_title_ready` and list
`session_title_ready` in `permissions.events`. The gateway calls the hook once for each
session one of your rows created, and only while the owner has approved that entry (`"*"`
counts too). An update that adds the entry waits for the owner's approval, like every new
permission.

```json
{ "backend": { "hooks": { "routes": "backend.routes:register_routes",
                          "on_session_title_ready": "backend.routes:on_title_ready" } },
  "permissions": { "events": ["session_title_ready"] } }
```

```python
async def on_title_ready(ctx, event):
    # event == {"event": "session_title_ready", "item_id": "new-workspace",
    #           "project_dir": "/home/me/ws/feature-x", "title": "Fix the flaky upload test"}
    await asyncio.to_thread(label_workspace, event["project_dir"], event["title"])
```

| Field | Value |
|---|---|
| `event` | always `"session_title_ready"` |
| `item_id` | the `id` of your row that created the session |
| `project_dir` | the directory the session was created on: your route's `project_dir` as the gateway resolved it, so compare a symlinked path through its `realpath` |
| `title` | the session's automatic title, with credentials masked |

**Which title.** The automatic title that stands once the first turn's titling has
finished. When that title only echoes a link, a ticket key or the start of the first
message, its immediate refresh may rename it first, and what stands after that refresh
is sent. A later refresh is never sent. No call is made when, before that moment, the
person or the agent renamed the session or its title was regenerated, when the title
stayed the "New Session" placeholder, or when the session was moved to another project.
A title call paused under a rate limit waits for a later turn, and a restart keeps a
call that is still owed.

**Once.** The gateway saves that the call is spent before it makes it, so it never
comes twice, also across a restart. When that save does not land, no call is made then
and a later turn checks again. A fork of the session is never called for.

**Redacted.** The title can quote the start of the person's first message, so it runs
through the credential pass every text the gateway hands an app gets, whatever the
owner's redaction setting.

**Async.** The hook runs on the gateway's event loop with the same `ctx` as your other
hooks, as `on_browser_media_ended` does: declare it `async def` and move slow or
blocking work to `asyncio.to_thread`. Nothing waits for it: the session and its title
are final by then, a hook that fails or hangs changes neither, and an app that is turned
off, uninstalled or untrusted is not called. A host that predates the hook ignores the
key, so a manifest that declares it still installs there.

### Read-only browsing

From seam level 131, an app that declares `permissions.browserReadOnly: true` (see [manifest-reference.md](manifest-reference.md#permissions)) gets a browser its agent can only read with. Opening a page on your sites, scrolling, reading, `snapshot`, `screenshot`, the waits and listing tabs run; every op that presses, types, picks, uploads, goes back, switches or closes a tab, or runs a script answers `{ok: false, code: "read_only_app"}`, for your agent's `browser` tool and your backend's `ctx.browser` alike, and no approval card is shown for it. This holds for every session of your app: its chat slots, a subagent it spawned, and a `ctx.turns` or cron session spelled under its prefix (`<app>-...`), which also get its `browserSites` confinement and the bare context. A page's own script still runs after a page opens (a form that submits itself on load does), in a tab with no sign-ins. Each new card turn opens a fresh browser context without edition sign-ins or the previous turn's tabs, cookies or storage. Subagents cannot browse, and no page is allowed until a site is approved; send the person to the page in their own browser for anything that needs one. Take over, the card's open-in-browser and Open live answer 403 `read_only_app`, and so does every `useBrowserMedia` action but its state read. The live card and your `BrowserView` offer none of those controls for such a chat (the live event carries `read_only: true`), whatever `interactive` or `stayLive` you pass. Sites the owner approves or adds while your app is read-only stay read-only approvals: a version that drops the flag needs fresh approval for those sites. An undeclared owner-added site from the other mode appears as disabled. Turn on approves it in the current mode; Remove deletes it without granting access. If the mode cannot be read or changes while a call waits for the window, the call returns `read_only_app`; retry to use the current grants and context. Gate on `ctx.sdk_level >= 131` (`APP_SDK_LEVEL` on the page) before you turn the browser on; an older host does not know the flag and would let your agent click on approved sites.

## Browser Media

`useBrowserMedia(sessionKey, { pollMs })` gives your page play, pause, seek and volume
buttons for the browser tab your app's own agent works in, answered at once and without an
agent turn. It needs `APP_SDK_LEVEL >= 10`, an approved
[`permissions.browserSites`](manifest-reference.md), and `/api/browser/media`
(`BROWSER_MEDIA_PATH`) in `permissions.api`. `sessionKey` is a session your app owns,
the one whose agent opened the page with the `browser` tool.

```tsx
import * as sdk from '@kirocrew/app-sdk'

const { media, error, busy, play, pause, seek, setVolume } = sdk.useBrowserMedia(sessionKey, { pollMs: 1000 })

<button disabled={busy} onClick={() => (media?.paused ? play() : pause())}>…</button>
```

| Member | Does |
|---|---|
| `media` | the playing element's state: `kind`, `paused`, `ended` (true once the tab counted an ending, also one the site answered by taking the source away, until something plays), `currentTime`, `duration` (null when unknown), `volume` (0 to 1), `muted`; null before the first answer |
| `error` | the last refusal's code: `no_tab` (no tab open for that session yet), `no_media` (no `<video>` or `<audio>` on the page), `redirect_refused` (the page left your approved sites; it was moved to `about:blank`), `not_app_browser`, `not_declared`, `policy_denied` |
| `play()`, `pause()`, `seek(seconds)`, `setVolume(0..1)`, `refresh()` | one request each: a `POST` per button; `refresh`, the first read and each poll are a `GET` that changes nothing |
| `onEnded(media)` (option) | called once for each ending the tab counted; again only after something plays and ends anew. A song that has already ended when the page mounts counts once |

For continuous play, poll and let the ending pick the next song:

```tsx
sdk.useBrowserMedia(sessionKey, {
  pollMs: 2000,
  onEnded: () => chat.send('That song ended. Find and play the next one.'),
})
```

`pollMs` is the read interval in milliseconds: anything below 500 is raised to 500,
because every read takes the browser lock your agent's ops wait on. A value that is not
a finite number above 0 (`0`, `-1`, `NaN`, `Infinity`) reads once.

`onEnded` is derived from the state your page reads, so it only exists while your page is
mounted and polling. To keep playing with the page closed, let your backend hear the
ending instead: declare `backend.hooks.on_browser_media_ended` in your manifest.

```json
{ "backend": { "hooks": { "routes": "backend.routes:register_routes",
                          "on_browser_media_ended": "backend.routes:on_media_ended" } } }
```

```python
async def on_media_ended(ctx, event):
    # event == {"event": "browser_media_ended", "session_key": "mood-music-dj-1",
    #           "origin": "https://www.youtube.com", "duration": 213.4}
    slots = getattr(ctx, "chat_slots", None)
    ...  # e.g. send "That song ended. Play the next one." to the slot event["session_key"] names
```

| Field | Value |
|---|---|
| `event` | always `"browser_media_ended"` |
| `session_key` | your app's own slot whose tab played (the one its agent browsed in) |
| `origin` | the page's `scheme://host[:port]`, `""` when the tab reported none |
| `duration` | the element's length in seconds, `null` when it did not know |

The gateway calls it once per ending, whether or not your page is open: after your
agent's first successful `browser` op in a slot, it reads that tab's media state every 3
seconds (the read `useBrowserMedia` makes, skipped while the browser is busy or the
person has taken the tab over) and calls your hook for each new ending the tab counted.
The same ending is not reported twice; a new song that plays and ends is a new call.

The tab counts an ending as it happens, so neither the page nor the gateway has to read
at that moment: the element's `ended` event, or its source going away within 2 seconds
of the end (YouTube removes the source when a song ends, leaving the element paused at
0 with no duration, and `duration` in the event is then `null`). An ending counts once
nothing plays on the same page for 3 seconds after it, so an advert that hands over to
the video on the same page is not one, and the reports arrive up to that much later.
The page moving on to another address and playing there (the site's own autoplay) counts
at once. Only the page's largest media element is followed, so a small preview ending
is not one, and media already ended when the tab is first read counts once. The hook runs in the gateway like your other hooks, with the same `ctx`; an async
hook gets 30 seconds before the gateway stops waiting for it. Keep it short: turning
your app off or uninstalling it waits for a hook that is still running, and
withdrawing its trust fails until the hook returns. Nothing of the page is
passed beyond its origin, and no agent is woken: what happens next is your hook's.

Only your app hears of its own slots, never another app's and never a person's chat.
The watch stops when the tab closes, when your app is turned off, uninstalled or loses
its trust or its approved `browserSites`, or when the manifest drops the hook; your
agent's next op starts it again. A host that predates the hook ignores the key, so a
manifest that declares it still installs there.

The route acts on the element that is playing, else the largest one shown, in the page's
top document. It reads no page text. A play may be refused by the
browser's autoplay rule; the route then clicks the element once, which counts as the tab's
gesture. The hook draws nothing, so the buttons are yours. Only the dashboard owner's own
page can call it: the agent's tools and app tokens are refused.

### Browser recipes

`runRecipe(name)` (`APP_SDK_LEVEL >= 15`) runs one of your approved
[`permissions.browserRecipes`](manifest-reference.md) on the same tab: fixed clicks on
CSS selectors, with no agent turn and no guessed wait. It resolves to `{ ok: true }`, or
`{ ok: false, code, step }` naming the step that failed (from 0), so your page can ask its
agent instead. A click is `el.click()` on the matched element (`"click": "script"` in the
answer): the site sees `isTrusted` false, and one that ignores such clicks does nothing
while the answer is still `ok: true`. Check the effect (for play, `state`) and fall back to
your agent then too.

```tsx
const { runRecipe } = sdk.useBrowserMedia(sessionKey)
const played = await runRecipe('play')
if (!played.ok) chat.send('The play button did not work. Press play on the video.')
```

The route is the same `POST /api/browser/media`, with every gate above, and body
`{"session_key", "action": "recipe", "recipe": "<name>"}` (success adds `"click":
"script"`). Recipes sit behind the
`app_browser_sdk` Feature Preview (Settings > Developer > Feature previews), off by
default. Answers: `{"ok": true, "session_key", "recipe", "steps"}`; HTTP 403
`preview_off` while that preview is off; HTTP 403 `recipe_not_approved` for a name that is
not an approved recipe (undeclared, waiting for the owner, or changed since approval); or
`{"ok": false, "code", "error", "recipe", "step"}` with `code` one of `not_found` (no
element matches), `hidden` (it matches but is not shown in the viewport), `covered` (something else is
drawn over it),
`wait_timeout`, `bad_selector`, `password_field`, `wrong_site` (the page is not the
recipe's `site`) or `redirect_refused` (the page left your approved sites).

A recipe with `"watch": true` can also run by itself, once the owner turns on its own
"runs by itself" switch on your app's page (approving the recipe alone lets your page run
it, nothing more). The owner can turn that switch off again; the recipe then runs only
when your page asks. Then, while the gateway watches your agent's
tab (above), each 3-second tick while the media plays (never while it is paused or has ended) runs it when its first click's element is shown, so
`{"name": "skip_ad", "watch": true, "steps": [{"click": "button.ytp-skip-ad-button"}]}`
presses "Skip ad" with nobody in a turn. Each run writes an audit row. It is skipped while
the person has taken the tab over, and stops when the tab closes, the app is turned off or
untrusted, the preview is turned off, or the recipe is no longer approved. Every click lands in the owner's own
signed-in browser; it is bounded to the selectors the owner approved, on your approved
sites.

## Browser View

`BrowserView` shows the live browser of one of your app's own chat slots, and lets the
person take it over and hand it back. `useBrowserView(slot)` gives the same state and the
same two acts without the picture, and `useBrowserCoords(slot)` converts between the view's
coordinates and the page's. They need `APP_SDK_LEVEL >= 11` and the `App browser access`
feature preview (Settings > Developer > Feature previews, `app_browser_sdk`), and the
owner's approval of your `permissions.browser` `view` verb (install approves none; the
owner approves it on your app's page). With the preview off the view says so and sends
nothing; without `view` approved it says the owner has not approved it yet. The approved
verbs reach your page as `useAppInfo().permissions.browser`.
While your app is turned off, no one sees or drives the browser of its slots: the
gateway refuses every live-view route for them (`app_disabled`) and ends a takeover
and the stream still running, and a mounted view shows that the app is off as soon
as the gateway says so (its `app_state` frame, sent to every open dashboard when the
app is turned on or off), even while `useAppInfo().enabled` still holds the page's
first read.

```tsx
import * as sdk from '@kirocrew/app-sdk'

<sdk.BrowserView
  slot="myapp-123"
  aria-label="The page the Bot is on"
  onHandBack={(note) => console.log('handed back', note)}
  marks={[{ x: 120, y: 80, width: 200, height: 40, label: 'Price' }]}
/>
```

| Prop | Meaning |
|---|---|
| `slot` | required; one of your slot keys (`<app>-<id>`), a slot your app made with `ctx.chat_slots` |
| `aria-label` | required; the name of the view for a screen reader |
| `interactive` | may the person take over; default `true` |
| `stayLive` | keep the picture after the Bot's turn ends while its tab is still open (music still playing): the view streams that tab again by itself, once per turn while mounted and on screen. A closed tab stays folded, and a refused reopen shows its error and is not retried. Default `false`: the view folds to a "Show the live page" button. An older dashboard ignores it |
| `onTakeover()` | the person took over in this view, once the gateway accepted it |
| `onHandBack(note?)` | the person handed back, with their note or chosen reply if they gave one |
| `onNavigate({ url, title })` | the page changed address or title |
| `marks` | `{ x, y, width?, height?, label? }` in view coordinates (CSS pixels from the view's top left); a box when both sizes are given, else a dot. Drawn over the picture, never inside the page; `label` is plain text |

| `useBrowserView(slot)` member | Does |
|---|---|
| `access` | `off` (preview off), `app_off` (your app is turned off), `not_granted` (`view` not approved), `denied` (not your slot), `ok` |
| `state` | `idle` before the slot has browsed, else `live`, `in_control`, `waiting_allow`, `login_needed`, `done` or `error` |
| `url`, `title` | the page's address and title |
| `claim()`, `release(note?)` | take over, hand back; `false` when refused or not allowed |

Below the picture the view lists what the Bot did this turn (the chat card's step
strip): the latest five actions, newest last, behind a toggle that counts them all
and that the person may fold. It needs no prop and no change in your app.

`useBrowserCoords(slot)` answers `toPage(x, y)` (view point to frame pixels, `null` outside
the picture) and `toView(x, y)` (frame pixels to view point), for the `BrowserView` of that
slot on screen; both are `null` until a frame is drawn.

The view is the dashboard's own live view. It reads the state your dashboard already
receives and uses the owner routes the chat card uses, so the person's takeover, Esc to hand
back and the password-field mask work exactly as in chat. It adds no channel and no route.
A hand-back note the Bot was not waiting for becomes the person's next message in that slot,
as it does in chat, sent once even when the chat page is open too.

A slot counts as yours when the gateway stamped it with your app's name, which it does only
for a slot your app opened through `ctx.chat_slots`; the key's prefix proves nothing, so `foo`
does not get `foo-bar-1`. Any other slot shows "denied". The check
helps an honest app; it is not a security boundary, because your page runs in the owner's
dashboard. Reading, clicking and typing from your backend are `ctx.browser`, with their own
checks in the gateway.

## Chat Marker Protocol

An agent encodes UI affordances inline in the prose it streams. A surface that renders a transcript
has to interpret them, because the backend deliberately leaves the complete marker in the stream for
a frontend consumer to extract:

| Marker | Meaning |
|---|---|
| `[OPTIONS: a \| b]` | follow-up choices, several may be picked |
| `[OPTION: a \| b]` | follow-up choices, one only |
| `[STEERING steer-<id>: …]` | the agent acknowledging a mid-turn steer |
| `[GRILL: {json}]` | a conductor's proposed worker discussion, drawn by the dashboard as an editable card (one line of its own; invalid JSON, a field over its cap or a second marker leaves the line as prose) |

`|` separates choices. A marker with no `|` splits at its commas only when every part starts
with a capital letter and has at most 8 words: `[OPTIONS: Merge, Rebase, Hold]` gives three
choices, and `[OPTIONS: Updated it, check the install]` gives one.

A marker line inside a closed code fence is a sample shown as code: `parseOptions` leaves it in
`text` and offers no choices from it, as the gateway reads a finished reply. One in an unclosed
fence, or after a line that leaves the pairing in doubt (such as a fence on a list line), counts.

Two failure modes matter, and both are the consumer's responsibility. Render the text unparsed and
the user reads machine syntax. Strip the marker without offering the choices and the user's options
are **deleted** — worse than leaving them visible, because the text is gone too.

The parsers live in one React-free module so every surface reads the protocol from the same place:

```
website/src/app-sdk/protocol/
  optionMarker.ts   the marker pattern (in-tree only) + stripPartialOptionMarker
  options.ts        parseOptions, deriveFollowUpOptions
  steering.ts       extractSteeringAcks
  statusRow.ts      isStatusRow
  grillMarker.ts    the `[GRILL:]` card parser (in-tree only, not exported from the package)
```

The same directory holds four more in-tree helpers the package does not export:
`grillWireValues.ts` (the `[GRILL:]` card's wire strings), `keepVisibleMarker.ts`
(the `<!-- keep-visible -->` tag that keeps a mid-turn report out of the collapsed
steps), `inlineThinking.ts` (splits an inline `<thinking>` block out of a reply) and
`dispatchShape.ts` (whether a chip's text would run a command when sent).

### Using it from an app

Apps resolve `@kirocrew/app-sdk` through the host import map, the same way they get the hooks:

```tsx
import { parseOptions, extractSteeringAcks, deriveFollowUpOptions } from '@kirocrew/app-sdk'
import type { ChatMessage, ParsedOptions } from '@kirocrew/app-sdk'

function AgentTurn({ message }: { message: ChatMessage }) {
  // Strip the steer acknowledgement first, then the option marker: the text you render is
  // whatever is left, and the pieces you pulled out become your own affordances.
  const { cleaned, acks } = extractSteeringAcks(message.content ?? '')
  const { text, options, multi }: ParsedOptions = parseOptions(cleaned)

  return (
    <>
      <p>{text}</p>
      {acks.map(a => <SteeredChip key={a} summary={a} />)}
      {options.length > 0 && <MyChoiceButtons options={options} multi={multi} />}
    </>
  )
}
```

To decide whether choices still apply to the *conversation* rather than to one message, use
`deriveFollowUpOptions(messages, isStreaming)`. It walks back to the most recent real assistant turn
and returns none while streaming, after a user reply, after a queued send, or when that turn
carries a valid `[GRILL:]` card (the card holds the choice) — so stale buttons do not linger:

```tsx
const { followUpOptions } = deriveFollowUpOptions(messages, running)
```

When nothing is on offer, every call returns the same shared empty array, so identity comparison works for that case; non-empty results are fresh arrays. Treat it as read-only and copy it before mutating.

`followUpNotes` holds the label of the zero-turn note chip the reply offers. From seam level 85
it is exactly the label the gateway takes when you post that note with `optionAction: "note"`,
so the post is not refused with `409 option_action_stale`; on an older host, read the level
before you draw it. Both sides are held to one table, `test/fixtures/note_offer_parity.json`.

To find the agent's last reply in a transcript you read yourself, skip the rows the gateway wrote
with `isStatusRow(message)`. It is true for a system notice (compaction, session reload and the
like), a workflow completion whose header parses, and a sub-agent completion envelope, in every role
the gateway writes them under. A malformed envelope is false, because the chat draws it as text.
The crewmate chat uses the same verdict, so an app that calls it follows new notice kinds without a
copy of its own. It does not skip an empty reply (the invisible one a quiet turn ends on); check the
text yourself when that matters:

```tsx
const lastReply = [...messages].reverse().find(m => m.role === 'assistant' && !isStatusRow(m))
```

The module imports no React and no dashboard component, so it is also usable from a worker, a test,
or a non-React renderer.

### Using it from a core dashboard page

A page inside `website/src/` imports the same barrel by relative path — there is no second
implementation and no dashboard-only variant:

```tsx
import { parseOptions, stripPartialOptionMarker } from '../../app-sdk/protocol'
```

`stripPartialOptionMarker` exists for the streaming case: mid-stream the text can end with a
half-arrived `[OPTIONS: …` that the full-marker regex cannot match yet, and showing it would let raw
syntax type itself out in front of the user. Apply it to the parsed text while a turn is streaming.

The regex itself is **not** part of the app surface. It carries the global-flag `lastIndex` state, so
handing it out lets an app's `.test()` call make this module's own scan start mid-string and miss the
marker — the exact failure the module exists to prevent. Apps get functions; the pattern stays in-tree.

### Exports

| Export | Kind | Purpose |
|---|---|---|
| `parseOptions(content)` | function | split prose from choices; returns `ParsedOptions` |
| `deriveFollowUpOptions(messages, isStreaming)` | function | the choices that still apply to the conversation |
| `extractSteeringAcks(content, { hidePartial }?)` | function | pull `[STEERING …]` out, returning `{ cleaned, acks }`. Pass `hidePartial: true` while the reply streams, so the part of one still arriving is left out too. A credential that a note stood inside is covered |
| `stripPartialOptionMarker(text)` | function | hide a half-streamed marker |
| `isStatusRow(message)` | function | true for a row the gateway wrote (a notice or a completion envelope), not the agent; seam level 15 |
| `ParsedOptions` | type | `{ text, options, multi }` |
| `FollowUpDerivation` | type | `{ followUpOptions, followUpSourceKey }`; `followUpSourceKey` names the row the options came from, or `null` when none are on offer |
| `ChatMessage` | type | the message shape `deriveFollowUpOptions` consumes |

The module must stay free of React and of anything under `pages/` or `components/`: a parser that
lives in a component is only available to surfaces that render that component, which is what made a
transcript print raw marker text. `website/src/test/chatProtocolBoundary.test.ts` asserts that, and
also that no other non-test source defines the markers a second time.

## Chat Transcript Rendering

`ChatMessageList` renders a transcript. Which component draws a given row is a **registry** keyed by
the message's `role`, so you add a row type or replace one instead of forking the list.

```jsx
import { ChatMessageList } from '@kirocrew/app-sdk'

<ChatMessageList messages={messages} running={running} />
```

That renders the built-in rows. To change one, pass `renderers`.

To show a running turn's reasoning, pass the slot read's `thinking` as
`liveThinking` (level 65). The list draws it as one reasoning row in the turn's
steps: above the turn's open reply text, or after the rows when the turn has none
yet or has called a tool since:

```jsx
<ChatMessageList messages={read.messages} running={read.running} liveThinking={read.thinking} />
```

### Adding a row the transcript does not draw

Four roles are deliberately undrawn — `thinking`, `system`, `done` and `queued` — because the
dashboard shows them through other affordances. Claim one and it is yours:

```jsx
const renderers = [{
  id: 'queued-card',
  roles: ['queued'],
  render: (m, ctx) => ctx.row(<div className="queued">{m.content}</div>),
}]

<ChatMessageList messages={messages} running={running} renderers={renderers} />
```

### Limitation: two roles are grouped before your entry is consulted

`thinking` and `permission` (exported as `GROUPED_ROLES`, a frozen array) are assembled into one
collapsible "worked through N steps" group **before** rows are resolved. An entry claiming either is
still consulted, but it renders **inside** that group, and the group keeps its own summary and
approval affordance — so you cannot yet use the registry to replace the built-in approval UI with
your own. Substituting the group itself is not an extension point.

### Replacing a built-in row

Reuse the built-in's `id`:

```jsx
const renderers = [{
  id: 'error',                       // replaces the built-in error row
  roles: ['error'],
  render: (m, ctx) => ctx.row(<MyErrorCard text={m.content} />),
}]
```

Import `defaultMessageRenderers` if you need to read what the built-ins do, and `resolveRenderer` /
`mergeRenderers` if you are composing a registry yourself rather than handing one to
`ChatMessageList`.

### What a renderer is handed

| Field | Purpose |
|---|---|
| `index`, `messages` | position and the whole transcript, for a row that must look ahead |
| `running` | whether the session is producing output |
| `key` | the row's stable React key |
| `wrapper(children, isUser)` | bubble layout; `isUser` right-aligns |
| `row(children, tight)` | full-width layout for cards, pills and banners |
| `onFileOpen` | open a path, when the host supports it |
| `autoDeniedIds` | tool calls a policy or hook blocked |
| `renderTool` | the host's tool row, if it passed one |
| `handOff` | whether a row's error notice may offer "Ask the agent"; absent means yes |

Three rules the registry relies on:

- **Look ahead at roles, not at streaming text.** A renderer may read any neighbour off `messages`,
  but not the text of a `streaming` row other than its own. When the list owns its scroller (the
  `transcript` mount `ChatEmbed` uses), a row is drawn again when its own messages, the host's props
  or any other row change, except one change: a streaming row's text growing, which redraws that row
  alone. Every built-in rule that looks ahead (the reply footer, the steer chip, a retry notice's
  tense) reads a streaming row by its role.
- **Shape beats role.** Resolution is first-match, and your entries sit between the built-ins
  recognised by message *shape* — a stop event, a sub-agent completion, and a gateway-authored
  `inject` row (`recovery_inject`, `automation_notice_inject`), which claim `'*'` and gate on a
  `match` predicate — and the role-keyed ones. So an entry of yours that claims `inject` draws only
  the rows those two leave, such as a cron delivery. This matters because a stop event reaches the
  transcript as role `system`, which is also a role you are invited to claim: were a role claim
  allowed to outrank a `kind` check, claiming `system` would swallow the stop card and pressing Stop
  would draw your row instead. A role claim cannot know about `kind`, so it does not outrank one.
  Replacing a shape-matched row is still possible and stays explicit — reuse its `id`.
- **Returning `null` is different from not claiming a role.** An entry that exists and draws nothing
  says "no row by design"; no entry at all says "nothing handles this". Both look identical on
  screen, so `website/src/test/messageRenderers.test.ts` pins which is which.

### Error hand-off inside the list

A failed approval decision, a refused tool-output copy and a failed MCP sign-in banner render an
`ErrorNotice` with the "Ask the agent" hand-off, which navigates to the main chat. A host holding unsaved local state that the
navigation would drop passes `handOff={false}` to `ChatMessageList`: those notices then render
without the button, and renderers see `ctx.handOff === false`. The failed sign-in banner then
names where to sign in again (MCP Servers) as plain text, not a link,
so it still offers a next step without navigating away. `ChatEmbed` does this because staged
files live only in the embed (its draft text and paste chips are parked per slot in the same
stores the full chat uses, so `ChatPanel` or a re-mounted embed on that slot shows them);
`ChatPane` does too, for its staged message quote. `ToolCallPill` takes the same switch as `askAgent`.
Default is `true`, so a host with nothing to lose keeps the hand-off.

### Exports

| Export | Kind | Purpose |
|---|---|---|
| `ChatMessageList` | component | the transcript |
| `defaultMessageRenderers` | value | the built-in registry, in resolution order |
| `mergeRenderers(extra)` | function | shape-matched defaults, then host entries, then the rest |
| `resolveRenderer(message, renderers)` | function | first entry that claims the message |
| `ToolCallPill` | component | the store-free tool row the default registry uses; expanded, it shows the persisted `meta.input` / `meta.output` in the main chat's Input/Output panel, and falls back to the row's `content` only when both are empty; with a payload, its Copy control copies input and output together whichever tab is showing, and says so in a visible "Copy input and output" label, while a fallback row keeps the icon-only Copy; the panel's left rail takes its colour from `toolRailColor` (`utils/toolRailColor.ts`), the one store-free mapping the main chat's tool row also uses (rejected > auto-denied > done > awaiting approval > running, at a 70% `color-mix`), while each row derives its own status flags |
| `GROUPED_ROLES` | value | frozen array of the roles grouped before per-row resolution (see the limitation above) |
| `MessageRenderer` | type | `{ id, roles, match?, render }` |
| `MessageRenderContext` | type | what `render` is handed |

The registry takes no store and no router dependency, and reads live state only through the context
it is handed — an app runs outside the dashboard's React root and has no store to select from. A row
that genuinely needs live app state is supplied by the host as an entry.

## Gateway API Surface

The sections below name the Gateway API surface by the method of the
`kirocrew-client` Python package that wraps each route.
[Method Reference](#method-reference) gives the route each method calls. From
any other language, call the route directly — the paths are in
[Gateway REST API Endpoints](#gateway-rest-api-endpoints).

The `Returns` column describes what the Python method returns: the decoded JSON
answer (a `dict`, or a `list` of dicts) unless the row says otherwise. No
TypeScript client ships, so `GatewayStatus`, `CronJob` and their siblings are
response-shape names rather than importable types.

When `app_name` is set and no explicit auth or `app_secret` is provided, the Python
client uses the app secret the Gateway gave its backend at spawn
(`KIROCREW_PROXY_SECRET`, when `KIROCREW_APP_NAME` names the same app). Only with a
Gateway older than that does it fall back to `~/.kiro/crew/apps/{name}/.app_secret`.
A self-managed app passes the secret its registration returned as `app_secret=`.
Code that runs in the Gateway
process, an app's `backend.hooks`, has no secret: pass `base_url=ctx.gateway_origin()`,
`token=await ctx.app_token()` and `on_auth_expired=ctx.app_token`, and build no client
when `ctx.gateway_origin()` returns `""` (see
[App token](#app-token-ctxapp_token)). For a remote Gateway,
call `await client.authenticate()` before the first request; the context manager
does not exchange the secret automatically. The same exchange refreshes a token
after a 401/403 response.

The Gateway names its authentication cookie from the Host header it receives,
falling back to its own listen port. The Python client normally derives that name
from `base_url`. For a port-less URL or a reverse proxy that strips or rewrites
Host, pass `cookie_port=<gateway listen port>` to `KiroCrewClient`; the override
applies to both HTTP requests and WebSocket handshakes created by `create_ws()`.

### Authentication

| Method | Returns | Description |
|--------|---------|-------------|
| `authenticate()` | `bool` | Exchange the app secret for a token; call explicitly before the first remote request |
| `token` | `str` | The token the client sends; pass `token=` to the `KiroCrewClient` constructor |

### Connection

| Method | Returns | Description |
|--------|---------|-------------|
| `ping()` | `bool` | Check if Gateway is reachable |
| `get_status()` | `GatewayStatus` | Gateway health (version, uptime, slots, provider) |
| `get_system_info()` | a `dict` of metrics | CPU (`cpu_pct`), memory (`mem_used_gb`, `mem_total_gb`, `proc_mem_mb`), disk (`disk_free_gb`, `disk_total_gb`) and network metrics |

### Chat Slots

| Method | Returns | Description |
|--------|---------|-------------|
| `create_slot(name, agent="")` | the slot's row (`dict`) | Create a new chat session |
| `list_slots()` | a `list` of slot rows | List all active sessions |
| `delete_slot(slot_id)` | `—` (no body) | Remove a session |
| `get_slot_history(slot_id, limit=50)` | the slot read (`dict`: `messages`, `total`, `running`, `activity`, ...) | Get slot message history and state |
| `send_message(slot_id, message)` | `—` (no body) | Send a message (validates length, auto-flushes pending context) |

`get_slot_history` returns the slot read (`GET /api/chat/slots/{slot}`). Its
`running` is `true` while a turn of the session is in flight, a turn still waiting
to start (`admission_queued` in Shared Crew fair admission, `background_queued` for
a background-turn permit) and a linked channel's turn included. A turn can end
while the sub-agents it started keep working, so the read also carries `activity`,
the list of work the session still owns that the `session_status` agent tool
returns for it (its kinds are in `docs/system-specs/modules/session-control.md`;
`subagents` includes a finished sub-agent whose report has not reached the
session yet). With `running` false, the session is not finished while `activity`
holds any kind but `automation` (a loop between its checks), `unknown` (a probe
that could not answer) included, or `queue` holds an entry without `meta.held`
(a held entry waits for a person). Limits: the queued kind follows the queue depth
the Gateway last published, so it can trail a start or a cancel by a moment; a
sub-agent spawn parked on a person's approval is not in `activity`; a sub-agent
counts on the session that started it, so a cron job's tab does not count one that
a stateless or sequence run of the job started under the run's own key;
`activity` names only the work `session_status` reports, so neither the agents of
a Claude Code Workflow run (the backend's own tool) nor a Crew workflow's result
between the end of its run and its delivery is in it; and the rows are read before
`running` and `activity`, so read once more when a read first looks finished, in
case the last reply landed in between. An older Gateway omits `activity`.

A turn whose retries run out on a throttle (the model provider's, or Kiro's per-user
request limit) ends on an `error` row reading `Error: …` whose `meta.error_kind` is
`throttle`, so an app that resumes throttled turns does not need to match the row's
text. The Gateway sets it only from the throttle tag of the backend's error, so a
missing `error_kind` does not prove the turn failed for another reason: a row with a
`kind` of its own (a sign-in, a refused model), a turn a Stop ended, a turn the
agent started on its own, and an older Gateway carry none. When a fallback model
(`agent.fallback_model`, `auto` by default) also failed, the row reads that model's
error. A throttle retry cut short (a Stop during the wait, for example) can end
instead on a row whose `meta.notice` is `transient_throttle_give_up`, or on no error
row of its own. Look for the row between the row that opened the turn you are
resuming and the row that opens the next turn: a later turn leaves it in place,
where it can still be the last `error` row. It is not always the last row either:
rows that report on the ended turn can follow it, such as a `notice` row or, when
the turn recorded file changes and wrote no reply row to carry them, an `assistant`
row with empty `content` and `meta.file_changes`.

While a turn of the session runs, the read also carries `thinking`, the turn's
reasoning so far (level 65). It is accumulated from the text the full chat
receives as `chat_thinking` events, but is always redacted before every reader
receives the same copy and then cut to its newest 50,000 characters or so, as a
background run's `thinking` is bounded. The read omits it
when the turn has not reasoned and once the turn ends: reasoning is not saved as
a row, so a finished turn's reasoning is not in the read.

### WebSocket Events

These are methods of the `WsClient` that `create_ws()` returns.

| Method | Returns | Description |
|--------|---------|-------------|
| `connect()` | `None` | Open WebSocket connection |
| `disconnect()` | `None` | Close WebSocket connection |
| `connected` | `bool` | Current connection state |
| `on_slot(slot_id, "chat_chunk", cb)` | an unsubscribe function | Stream response chunks for a slot |
| `on_slot(slot_id, "chat_done", cb)` | an unsubscribe function | Response complete for a slot |
| `on_slot(slot_id, "chat.turn.completed", cb)` | an unsubscribe function | One turn ended in a slot, and how |
| `on("notification", cb)` | an unsubscribe function | Receive notifications |
| `on("tool_call", cb)` | an unsubscribe function | Receive tool call events |
| `on_connection_change(cb)` | an unsubscribe function | Connection state changes |
| `on_raw(cb)` | an unsubscribe function | All parsed WebSocket events |

All `on*` methods return an unsubscribe function.

The Python client's `on_slot(slot_id, event_type, callback)` dispatches by
`data.slot` for ordinary slot-bound frames. `slot_title` and `session_summary`
instead carry the slot identifier as `data.key`; slot-scoped listeners handle
both wire shapes.

WebSocket event types include `chat_chunk`, `chat_thinking`, `chat_status`,
`chat_message`, `chat_done`, `chat.turn.completed`, `tool_call`, `tool_result`, `notification`, `slots`,
`slot_title`, `dashboard`, `log`, `refresh`, `approval`, `approval_resolved` and
`subagent_done`. `src/kiro_crew/dashboard/ws_event_scope.py` owns the full set of
emitted types and how each is scoped to an app; read it rather than this list
when you need every type.

A `chat.turn.completed` frame says one turn ended in a chat you can see. Its
`data` carries only `slot`, `turn` and `result`, never text. `turn` is the
slot's turn generation, the same number `chat_done` and
`GET /api/chat/slots/{slot}` call `turn`. `result` is `completed`, `cancelled`,
`failed` or `incomplete` (the reply was cut at a limit); treat a word you do not
know as a turn that ended for a reason you cannot name. It is sent once for every
turn that started, after the turn's reply is in the chat, so a read you make
through the Gateway on the frame returns it. For a stopped or failed turn that
is the part of the reply written before it ended, and a turn stopped before it
wrote anything has none. The promise is about a read through the Gateway, not
about the Gateway's files on disk. A turn has started once the Gateway opened it in the chat's
crew log, just before it sent the prompt to the agent. A message the Gateway
refused, expired, cancelled or dropped before its turn started sends no frame:
your send call already told you so, and `chat_done` still marks the end of the
chat's cycle. Waiting on a tool approval does not end a turn. A turn that a Gateway shutdown or a crash cuts
off sends nothing, because its reply may not be saved; after the restart the
slot reads `interrupted`, so reread it when your socket reconnects. You receive it for
exactly the slots whose `chat_done` you receive. It arrives from level 84: check
`SDK_LEVEL >= 84` before you wait for it.

`chat_done` and `chat.turn.completed` differ: `chat_done` says the chat went
idle, once per queue cycle; `chat.turn.completed` says one turn ended, with how,
including a turn a queued message follows straight away.

An `approval_resolved` frame says a pending approval is no longer waiting. Its
`data` carries:

- `id`: the approval id. The id is the requester's and can recur, so it alone
  does not name one request.
- `approved`: `true` when the request was approved. `false` covers a
  rejection and an expiry alike, so read `decision` before reporting a
  rejection.
- `slot`: the owning session, on an expiry of an approval that has one and on
  a slot-level decision. A decided coordinator approval's frame carries no
  `slot`, so match those by `id` and `instance`.
- `instance`: present on a coordinator approval. It names the one request that
  ended, so a card raised for a later request under the same id stays live.
- `decision`: absent for an ordinary decision. `"expired"` means the wait timed
  out and the request was denied.

A request that takes over a live request's id raises its own `approval` frame
with a new `instance`; no `approval_resolved` frame retires the request it
replaced. A decide that names the old `instance` is refused, so a card kept for
the replaced request cannot decide the new one.

The app `slots` event (`mc:app:slots`) fires after the dashboard applies each
`slots` or `slot_patch` frame. Its `detail` is `null`: the event says the slot
list changed, not what it now holds. Re-read slots through your own scoped
client when it fires.

### Subagents

| Method | Returns | Description |
|--------|---------|-------------|
| `spawn(task, agent="")` | `str` | Spawn a background subagent |
| `spawn_many(tasks, agents=None)` | `list[str]` | Spawn multiple subagents in parallel |
| `list_subagents()` | `SubagentInfo[]` | List all subagents |
| `get_subagent_status(agent_id)` | the run's status (`dict`: `id`, `task`, `done`, `result`, …) | Get subagent output |

> **Subagent records on disk.** `sessions/subagent_<id>.jsonl` currently stores
> metadata only (not turn or tool-call rows). To locate a subagent's underlying
> harness session, read `harness` and `harness_session_id` (alongside `provider`
> and `session_id`) from `subagents/<id>/state.json` while running or
> `subagents/<id>/tombstone.json` after it ends.

### Cron Jobs

| Method | Returns | Description |
|--------|---------|-------------|
| `add_cron(name, **options)` | `CronJob` | Create a scheduled job |
| `list_crons()` | `CronJob[]` | List all cron jobs, each `last_result` and `last_error` cut to a preview (`GET /api/crons/{job_id}` reads one whole) |
| `update_cron(job_id, **options)` | `CronJob` | Update a cron job |
| `remove_cron(job_id)` | `—` (no body) | Delete a cron job |
| `pause_cron(job_id)` | `—` (no body) | Pause without deleting |
| `resume_cron(job_id)` | `—` (no body) | Resume a paused job |

**Ownership for app tokens.** `POST /api/crons` from an app token stamps the
job's `created_by` as `app:<name>` from the token. An app token may update,
delete, enable, run, cancel or acknowledge only jobs that carry its own stamp.
Any other id, foreign or missing, answers 403 `owner_only`. A job without an
app stamp is owner-only. A create whose `agent` or `member_id` names one of the
owner's Bots that has memory of its own or a chat of its own answers the same
403 and stores nothing; the `cron_add` tool answers an agent in your app's
sessions with an error for the same create. Name an agent of your own instead.
A job that runs a model turn must also name an agent; name one of your app's
own agents. A create with no `agent`, or with `kirocrew` (the template a job with
no agent runs on), answers 400
`app_cron_agent_required` and stores nothing, and so does an update that clears
the agent of such a job. Without an agent the job would run on the owner's default
agent with all of the owner's tools. `ctx.cron.add_job` and `ctx.cron.update_job`
raise `ValueError` for the same job. A `cron_add` call that names no agent uses
the agent the app session runs on, and is refused if that is `kirocrew`;
name one of your app's own agents for the session or the job. The `cron_update`
tool refuses an update that clears the agent of a model-turn job.
A `command` or `script` job or a `notify_only` reminder runs no agent and needs
none. Only the `cron_add` tool accepts `notify_only`; `POST /api/crons`, the App
Kit SDK and the manifest do not expose it. A model-turn job your app stored
before this rule is refused when it fires until you give it an agent.
`POST /api/spawn` holds the same rule: `crew` or `target_member` naming such a
Bot answers 404 `unknown_member`, and a `parent_session` that is such a Bot's
answers 409 `member_identity_unavailable`. An acknowledgement's `ts` must name a cron
notification of that same job.

**Runs for app tokens.** `POST /api/spawn` from an app token starts one of your
app's own agents, as `sdk.spawn` does. Pass `agent` (`spawn(task, agent)`): a
request without one answers 400 `spawn_rejected`, and a name that is not one of
your app's agents is refused with a 400 that carries the reason. A
`parent_session` must be one of your app's own sessions; any other answers 409
`member_identity_unavailable`. The run is recorded under your app, and that
record is what the other routes read: `GET /api/spawn` lists, and
`GET`/`DELETE /api/spawn/{agent_id}` with `retry`, `continue`, `steer` and
`release` reach, only the runs your app started. Any other run id answers 404
`task_scope_denied`, the same answer a run id that does not exist gets.

#### Calling your own backend on a schedule (`hook`, level 129)

Level 129. A cron job with `hook="on_schedule"` calls your app's own `backend.hooks.on_schedule(ctx, event)` in the Gateway on its schedule, with no model turn, command or script. Gate on `getattr(ctx, "sdk_level", 0) >= 129`. Declare the hook in `app.json` (`"backend": {"hooks": {"on_schedule": "backend.watch:on_schedule"}}`) and `"cron": true` under `permissions`.

Make one from `app.json` (a `crons` entry with `"hook": "on_schedule"`, see [manifest-reference.md](manifest-reference.md#crons--cron-job-definitions)) or at runtime:

```python
await ctx.cron.add_job_if_absent_async(  # None when the job already exists
    "evening-mix", "", cron_expr="0 19 * * *", timezone="America/Los_Angeles",
    strict_schedule=True, hook="on_schedule", timeout_secs=180, enabled=False,
)
jobs = await ctx.cron.list_jobs_async(include_disabled=True)  # enabled reads the pause back
job = next(j for j in jobs if j.name == "evening-mix")
await ctx.cron.set_enabled_async(job.id, True)  # only when the person turns it on
await ctx.cron.update_job_async(job.id, cron_expr="30 19 * * *")
await ctx.cron.remove_job_async(job.id)
```

`add_job`, `add_job_async` and `add_job_if_absent_async` take `hook`. Pass `message=""` and no `agent`, `agent_sequence`, `command`, `script`, `env`, `approval_mode` or `timeout`, and leave `persistent_session` at its default; each of those raises `ValueError`, and so does any hook other than `"on_schedule"`. The schedule is `every_secs` or `cron_expr` (no one-time `at`), with `timezone`, `skip_dates`, `strict_schedule`, `enabled`, the two failure limits and `timeout_secs` as on any job. An update cannot change `hook` or set one of the refused fields.

Only an app makes a hook job, for itself: the job is stamped `created_by: app:<name>` and runs that app's hook. The owner's `kirocrew cron add`, the `cron_add` tool and `POST /api/crons` (with or without an app token, answering 400 `hook_job_app_only`) refuse one.

Each run calls the hook with this event, times in ISO 8601 UTC:

```json
{"event": "schedule", "job_id": "3f2a9c1d", "job_name": "evening-mix",
 "scheduled_at": "2026-12-30T03:00:00Z", "fired_at": "2026-12-30T03:00:00Z",
 "run_id": "9b1e...", "trigger": "schedule"}
```

`scheduled_at` is when the scheduler took the run (at its slot, up to one timer pass late, or when Run was pressed), `fired_at` when the run asked for the hook after any start delay (the hook itself may start up to 10 seconds later, while the app is being changed); `trigger` is `"schedule"` or `"manual"`; `run_id` is the run's id in the job's history.

- **Timeout.** The hook gets `timeout_secs`: 1 to 600 seconds, 60 when unset. Past it the hook is cancelled and the run fails. Other app events keep their 30 seconds.
- **Keep `on_schedule` well under `timeout_secs`.** A hook that overruns is cancelled, and your app is then marked as possibly still running code, because work the hook handed to a thread cannot be proven stopped: until Kiro Crew restarts, the owner cannot turn the app off, update it or uninstall it. A sync hook runs in a worker thread; while that thread is still running, the job's next run fails without calling the hook.
- **Success** is the hook returning. **Failure** is the hook raising, timing out, or the app not being enabled, trusted or loaded. Like every job, the run first passes the fire-time gate (the app enabled, `capabilities.cron` on); a denial is filed without calling the hook. On a failure the run is filed failed and counts toward `alert_after_failures` and `auto_pause_after_failures`; a disabled or untrusted app's hook is not called. Nothing is delivered on success: write what the run made into your own store and push a [bell note](#backend-environment-variables) if the person should hear of it.
- **Gateway only.** A hook job runs in the Gateway's scheduler. Run it from the Schedule page, `ctx.cron.run_job_async` or `kirocrew cron trigger`, which goes through the Gateway; a run in any other process fails, saying it runs in the Gateway.
- **The owner's pause wins.** A job your manifest ships with `"enabled": false` starts paused; once the owner pauses or resumes it on the Schedule page, an update of your app does not change that.

#### Watching something without paying for a model call (`kiro_crew.irq`)

> **Provisional surface.** `kiro_crew.irq` has two in-tree probes: `gh_pr`
> (`PrWatchProbe`) and `work_ledger` (`WorkLedgerProbe`). Script crons and the
> in-process autonudge loop both drive it. Treat the shapes below as subject
> to change: build on them, but expect `Observation` / `Tick` to gain fields,
> and pin the Kiro Crew version your app was tested against.

An app that needs to keep an eye on an external thing — a deploy, a ticket, a
queue depth — should not schedule an **agent** cron to go look. That spends a
full model turn per check, and on a quiet subject every one of those turns says
"nothing changed".

Schedule a **script** cron instead and build it on `kiro_crew.irq`, the
interrupt controller. The script runs in a subprocess with no model call at
all; a quiet tick is free. Only an unexpected observation raises a wake, and the
wake is delivered into the session that armed the cron as a real agent turn.
Full design: `docs/system-specs/modules/agent-interrupt-controller.md`.

You write the two things that are your domain knowledge — what to poll, and
what counts as an anomaly — and the module owns masking (so one condition wakes
once), coalescing (so several anomalies arrive as one wake), epoch resets (so a
re-triggered subject forgets stale alerts), atomic per-watch state, and a
consecutive-error backstop (so a broken probe says so instead of skipping
quietly forever). Those are the four things a hand-rolled poller gets wrong,
and each failure looks like success.

```python
import json

from kiro_crew.irq import Observation, Probe, Severity, Tick, run


class DeployProbe(Probe):
    def identity(self, ctx):
        """Return (subject_kind, subject_id); raise ValueError to self-remove."""
        self.env = (json.loads(ctx.message or "{}") or {}).get("env") or ""
        if not self.env:
            raise ValueError('needs {"env": "..."}')
        return ("deploy", self.env)

    def observe(self, ctx):
        """One bounded call per tick. Never raise Skip/Report/Done."""
        status = read_deploy_status(self.env)
        if status is None:
            return Tick(fetch_ok=False)          # the kernel owns the backstop
        if status.finished:
            return Tick(epoch=status.id, observations=[
                Observation("done", Severity.TERMINAL, f"{self.env} deployed."),
            ])
        obs = []
        if status.rolled_back:
            # Nothing improves by waiting -> IMMEDIATE bypasses coalescing.
            obs.append(Observation("rollback", Severity.IMMEDIATE,
                                   f"{self.env} rolled back."))
        for stage in status.failed_stages:
            obs.append(Observation(f"stage:{stage}", Severity.WAKE,
                                   f"{self.env}: stage {stage} failed."))
        return Tick(epoch=status.id, observations=obs,
                    pending=status.running_stages)


def watch(ctx):                                   # cron entry point
    run(ctx, DeployProbe())
```

Register it as a **script** cron. Two paths create one:

- From an app hook, call `ctx.cron.add_job(name, message, every_secs=300,
  script="your_probe.py:watch")` (or `add_job_async` on the event loop). A
  relative script path resolves against your app's own bundle.
- From the session that should receive the wake, use the `cron_add` MCP tool
  with its `script` and `timeout` arguments. The script must live under the
  config directory's `crons/`. The cron system captures the calling session at
  creation time, which is why this call must come from that session.

Pass the probe's settings as the cron `message`, for example
`json.dumps({"env": "prod"})`. Do not use `add_cron` / `POST /api/crons` for
this: that route reads neither `script` nor `timeout`, so it creates an
**agent** cron that pays a model turn on every tick.

Rules:

- **Never raise `Skip` / `Report` / `Done`.** Return data; the kernel decides.
  It is the only place a verdict is raised.
- A failed observation returns `Tick(fetch_ok=False)`, never an empty `Tick` —
  an empty tick reads as "nothing is wrong".
- Use `Severity.IMMEDIATE` only for what genuinely cannot improve by waiting.
  Using it to mean "important" defeats coalescing.
- Supply an `epoch` when the subject has an identity token. Without one there
  are no resets, so a re-triggered subject inherits the previous run's masks.
- Filter out conditions the operator already knows about (a check red on the
  base branch, a known-degraded dependency) in your own `observe()` — do not
  return them. There is no flag that marks an observation as expected.
- Keep `observe()` to one bounded call. This half must stay fast and cheap.
- `coalesce_secs=0` turns coalescing off — pass it to `run()`, or return it from
  your probe's `tuning()` when it should come from the cron message. Do that when
  you would rather be woken early than woken once: coalescing costs at least one
  cron interval of latency, because a window cannot open and fire within the
  same tick.

### Content Scrubbing (`ctx.scrub`)

Before your app sends content anywhere off the machine — an external document
store, a ticket, a wiki — run it through `ctx.scrub`. It applies the same
credential and exfiltration-URL redaction the gateway applies on its own
boundaries, by reference rather than by copy, so a pattern tightened in a later
release reaches your app with the wheel.

```python
result = ctx.scrub.outbound(body)          # may raise; see below
if result.redacted:
    ctx.logger.info("scrub removed %d credential(s), %d url(s)",
                    result.credentials_removed, result.urls_removed)
publish(result.text)          # only the scrubbed text may leave
```

`outbound(text) -> ScrubResult` carries `text`, `credentials_removed`,
`urls_removed` and `redacted`.

A credential is masked at its value, inside a URL too. A link the dashboard would
draw as a Blocked link chip (its query carries data out, and its host is not one the
owner allowed) is replaced whole with `[REDACTED: suspicious URL to <host>]` and
counted in `urls_removed`, because your page has no chip to hold it back. A fixed
reason for the rule that blocked it follows in parentheses, such as `(credential)`
or `(long query)`; it never carries URL text. Every other link leaves as written.

You get **counts, not descriptions**, and there is deliberately no way to learn
which value was removed. That is not an omission to be filled in later: the
gateway's internal exfiltration warning includes the offending domain and the
start of the query string, so handing those through would move a secret out of
your published text and into your logs. Report the fact — "we removed something
before sending" — rather than rewriting the user's content silently.

Use `redacted` rather than comparing against the original. It can be `True` with
both counts at zero: on a host running an edition companion, extra patterns apply
that the base counts do not include. It is never `False` when something was
removed.

**`outbound` can raise, and you must not swallow it.** On a host whose companion
fails to compose, it propagates rather than quietly falling back to weaker
redaction. Abandon the publish when that happens — publishing unredacted is worse
than not publishing.

`outbound` is the only method, on purpose: neither single pass is exposed alone,
because an app that wants half a redaction wants something this seam should not
make easy.

`ctx.scrub` needs **no permission** and is always present: it only removes data, so
there is nothing to withhold and no `None` branch that could become a silent
no-redaction path. **Do not copy these patterns into your app** — a set that drifts
from the gateway's is a control that looks present and is not.

### Audit Events (`ctx.audit`)

When your app acts on the user's behalf against something outside the machine,
record the decision in the same append-only security event log the gateway's own
decisions land in — otherwise "who changed what, and what was refused" is
answerable for the gateway and unanswerable for your half of the same operation.

```python
ctx.audit.record("publish", "success", resources=doc_id)
ctx.audit.record("publish", "denied", resources=doc_id, error="no edit access")
```

`record(operation, outcome, *, resources="", error="")` **never raises** — an audit
sink that is unwritable must not fail the user's publish. A failed write is logged
at warning level.

In a spawned backend that has a route to the gateway (the gateway is bound to the
loopback address, and the app is enabled), the row is sent to the gateway, which signs
it as `app:<your-app>`. The route decides where the row is written. Whether the backend
can read the signing key is a separate question, which the sandbox mask decides: the
spawn hides the key from the backend's sandbox, so with a sandbox in force the backend
cannot read it. With the sandbox off, or on a host with no sandbox backend, the command
runs unconfined and the key stays readable even though the rows go through the gateway.
`operation` is normalized on the route path and the row is kept: every
character outside letters, digits and `_ . -` becomes `_`, the result is clipped to 64
characters, and an empty one is stored as `unnamed` (`Publish Doc` is stored as
`Publish_Doc`). A backend with no route (a gateway bound to a specific interface, or an
app not yet enabled) keeps the key readable and signs its own rows, as before, and logs
a warning.

`record_or_raise(operation, outcome, *, resources="", error="")` (level 17) is the
fail-closed form, for an action that must not run unrecorded (an unattended agent
launch, a tool call no person sees): it writes the same row synchronously and raises
when it did not land, so write it first and refuse the action when it raises. It
blocks on the write, so call it with `asyncio.to_thread` from a handler. It is a level
17 method, so look it up with `getattr(ctx.audit, "record_or_raise", None)` and refuse
the action when it is `None`.

`record_tool_invocation(tool, outcome, *, server, tool_kind="", request_id="",
error="", critical=False)` (level 92) is the row for one call to your app's own MCP
server, for a server that runs its own stdio loop instead of `serve_mcp_tools`: the
`tool_invocation` row `serve_mcp_tools` writes, with caller `app:<name>`, source `mcp`,
`tool` as the operation and `<name>:<server>` as the downstream service. Every field you
pass is redacted before it is written, and `error` is also clipped. It writes only under
the name the Gateway gave your app (`ctx.audit`, or `audit_log()` with no name); a
writer you named yourself writes no row, and with `critical=True` raises `LookupError`
before writing. With `critical=True` it is audit-or-deny: it writes synchronously and
raises when the row did not land, or when `tool`, `outcome` or `server` is not a
non-empty string, so write it before the call runs and refuse the call when it raises.
Without it the method never raises. Look it up with
`getattr(writer, "record_tool_invocation", None)` and refuse a critical call when it is
`None`.

`outcome` is a short verb you choose (`success`, `denied`, `error`, `completed`, …).
It is not checked against a vocabulary — a spelling of your own is kept, because
rewriting it would record something other than what happened. It is redacted and
length-clipped like `resources` and `error`, so a credential that reaches it by
accident is not written; that is a no-op for any real outcome value. This log is
append-only and readable by the dashboard OWNER over `/api/sel/events` — that
endpoint is owner-gated, so no non-owner dashboard user reads it. In-process app
code is NOT isolated from it, though: as the next paragraph says, hook code runs
inside the gateway and can reach the log directly, so treat anything you write
here as readable by a co-resident app. Nothing put in it can be taken back:
don't route free-form remote output through these fields.

There is no `caller=` argument. Attribution is minted from your app name
(`app:<name>`, the same tag `ctx.cron` uses for ownership), so there is no
parameter to pass the wrong value into. It is **cooperative, not unforgeable**: hook
code runs inside the gateway process and can construct another app's SDK or reach
the log directly, so treat `app:<name>` as "which app said this", not as proof.
`operation` is namespaced the same way, so two apps cannot collide on a bare
`"publish"`. No permission gates it: an app cannot obtain anything with it, only
state what it did.

**From a spawned backend.** A backend process does not run your hooks and never holds
the log's signing key, so it asks the gateway to write the row:
`POST /api/apps/<name>/_sel` with your app token (from `POST /api/apps/<name>/token`)
and a JSON body of `{"method": "log_api_access", "kwargs": {...}}`, with an optional
`"id"` (a 32-character lowercase hex row id, so a retried row is written once) and an
optional `"relative": true`. `kwargs`
takes `operation` and `outcome` (both required strings), and optionally `resources`
and `error` (strings) and `critical` (a boolean); any other field, including
`caller`, `source` or `session_key`, is a 400. The gateway writes the row as
`app:<name>` with source `app`. With `"relative": true` (the shipped Python client always
sends it) the gateway always prefixes `operation` with `<name>.`, even when it already
starts with the name: `docs.publish` from app `docs` is stored as `docs.docs.publish`, so
it stays apart from `publish`. Without it an `operation` that already starts with `<name>.`
is kept as it is (`docs.publish` is stored as `docs.publish`), and any other is prefixed.
A longer `operation` than 200
characters, counted as you send it and before the prefix is added, is refused with a
`400`; the stored name is normalized (every character outside letters, digits and
`_ . -` becomes `_`) and clipped to 64 characters before the prefix. The route is in your own namespace, so it needs no
`permissions.api` entry, and a token for another app gets `403 app_token_required`.
A success is `204` with no body. A refusal is a fixed `{"error", "code"}` that never
echoes your body: `sel_invalid_body` (400, a wrong shape or an `operation` over 200
characters, not counting the prefix), `sel_body_too_large` (413, over 16 KiB), `sel_rate_limited` (429, past
50 rows a second with a burst of 200, per app), `sel_busy` (503 with `Retry-After: 1`, while 200 writes
are still running across all apps; the shipped client retries it) or `sel_write_failed` (500).

**While the gateway is starting.** The gateway spawns app backends before it serves HTTP, so a
backend that audits during its first seconds finds the route not answering yet. The shipped
client keeps retrying a queued row (once a second) for 60 seconds after it is built, instead
of dropping it after two retries. A `critical` write is never retried that way: it raises at
once and the action it guards is refused until the gateway serves. Do not make a critical
audited call from a startup path that must succeed at boot.

### Background agents (`ctx.spawn`)

Present when the manifest declares `permissions.spawn`, and `None` otherwise.
Every call names one of the app's own agents (`<app>--*`), runs auto-approved,
and is checked against the app's governance profile and its
`capabilities.spawn` scopes.

```python
from kiro_crew.apps.spawn_sdk import CONVERSATION_BUSY, CONVERSATION_GONE, SpawnError

run_id = await ctx.spawn.run("implement the plan", "coder", silent=True, keep=True)
...
try:
    follow_up = await ctx.spawn.continue_(run_id, "fix these review findings: ...")
except SpawnError as exc:
    if exc.code not in (CONVERSATION_GONE, CONVERSATION_BUSY):
        raise
    follow_up = await ctx.spawn.run("fix these findings; earlier result: ...", "coder")
```

| Call | Returns | What it does |
|------|---------|--------------|
| `run(task, agent, *, silent=False, model="", keep=False, require=())` | run id | Start a background agent. With no `model`, the user's `apps.<name>.model` setting applies unless the agent pins one. `keep=True` gives the run its own process and keeps its conversation for hours instead of about one. `require` (level 64) names harness guarantees the run must have; see [Required harness guarantees](#required-harness-guarantees) |
| `await can_require(require, agent)` | `"ok"` or a code | Level 64. Whether `run` with this `require` and `agent` would start now. Starts nothing |
| `continue_(spawn_id, task, *, model="", silent=False)` | new run id | Send a follow-up task to a finished run's conversation, so the agent keeps the context of the earlier run |
| `is_done(run_id)` | bool | True once the run has finished, whatever the outcome |

`continue_` takes the id `run` returned. That id stays the conversation's id, so
pass it again for every later follow-up; the new id is only for `is_done`. The
conversation must be one this app started with one of its own agents, and that
agent must still exist. The follow-up keeps the run's model unless you name
another. A conversation is kept about an hour after its run finishes; a
`keep=True` run, or one you have continued, is kept for hours.

Both calls raise `SpawnError` instead of returning an empty id. `declined` is
`True` when the host had no room to start the run, so back off before you try
again. `code` is `CONVERSATION_GONE` when the conversation can no longer be
resumed, and `CONVERSATION_BUSY` when a run is still in flight on it. Answer
either one with a fresh `run` that carries a summary of the earlier result.
From level 22 the class is also the [backend SDK](#backend-sdk-kiro_crewappsbackend_sdk)'s
`SpawnError`, the same class under a spelling that does not move between releases.

#### Required harness guarantees

Level 64. A run that reads untrusted text (game moves, web pages, tool results) can ask
to start only on a harness that holds it to its agent's tool list:

```python
if await ctx.spawn.can_require(["tools_allowlist"], "player") == "ok":
    run_id = await ctx.spawn.run(task, "player", require=["tools_allowlist"])
```

The only guarantee today is `tools_allowlist`: the model is offered only the tools the
agent file lists, and no sub-agent tool. The manifest asks for it with
`"permissions": {"harnessRequirements": ["tools_allowlist"]}`, which an install does not
approve: it waits for the owner, as does a name an update adds. The install and update
screens say what the app may ask for, and the owner approves it on the app's page, with the
app's other waiting permissions. A name the host does not know is kept on disk and grants
nothing.

With `require`, the host checks the name, the owner's approval, and that the agent file is
bounded: it lists its tools by literal name, with no `"*"`, no pattern (`*`, `?` or `[`
anywhere in a row), no `use_subagent` or `tool_search`, and no `@` tag other than
`@builtin/<name>` or `@<server>` / `@<server>/<tool>` for a server the agent file's own
`mcpServers` declares; and it does not read `mcp.json` or powers. It then picks a harness that enforces every name and can start
now: your default harness when it qualifies, else the first that does. The run may use a
harness other than the owner's default. It is never moved to another harness later, by
failover or otherwise, and every cold start and every `continue_` checks the same harness
again. A refusal starts nothing and raises `SpawnError` whose `code` is one of:

| Code | Meaning |
|------|---------|
| `unknown_requirement` | A name is not a guarantee this host knows |
| `requirement_not_enabled` | The owner has not approved the name for your app |
| `spec_not_bounded` | The agent file is not bounded, or was widened before its session started |
| `no_enforcing_harness` | No harness that can start now enforces every name, or the run's own harness no longer does |

`can_require` returns the same code, or `"ok"`, and audits nothing. The reasons behind a
refusal go only to the owner's Security Event Log row; a started run's row records the
names, the harness, its route and its engine version. Without `require` a spawn is exactly
what it was before level 64. Check `ctx.sdk_level >= 64` first: on an older host
`run` has no `require` keyword, so `require=` raises `TypeError` before the host checks
anything, and `ctx.spawn.can_require` does not exist (`AttributeError`). Neither is a
`SpawnError`.

### Durable Jobs (`ctx.job`)

Present when the manifest declares `permissions.jobs`, and `None` otherwise.
Register a runner per job kind in `on_startup`, then start runs by kind:

```python
ctx.job.register("export", run_export, cancellable=True)

run_id = ctx.job.start("export", dedupe_key=doc_id, params={"doc": doc_id})
# or: run_id = await ctx.job.start_async("export", dedupe_key=..., params=...)


def run_export(handle):
    doc = handle.params.get("doc", "")
    ...
```

`start(kind, *, dedupe_key="", params=None)` returns the run id. A second start
with the same kind and `dedupe_key` while a run is in flight adopts that run
instead of starting another. The adopted run keeps the first caller's `params`;
a later caller's `params` are not merged in.

`params` names the work for the runner. It is a flat map of string keys to
string values: at most 16 entries, each key 1 to 64 characters, each value at
most 512 characters. A map that breaks these bounds is refused with an error,
not trimmed. A value that looks like a credential is refused too, because the
run record is durable; `params` is not a way to pass a runner a secret.

The runner reads `handle.params`, which returns a fresh copy on each read.
Editing that copy changes nothing on the record.

`params` and `dedupe_key` are never served in the run view the `_jobs/*` routes
return. Only the SDK call takes `params`: the HTTP start route
(`POST /api/apps/{app}/_jobs/{kind}/start`) accepts a `dedupe_key` and no
parameters.

A run's record stays on disk until the app is disabled. To bound how many a
kind keeps, pass `retention` when you register it:

```python
ctx.job.register("export", run_export, retention=50)
```

After each run of that kind finishes, the oldest finished runs past the newest
50 are removed, and `get`, `list_recent` and the `_jobs/*` routes no longer find
them. A run still in progress is never removed. The default, `0`, keeps every
record. The SDK treats a run as finished once its status is `done`, `failed`,
`cancelled` or `interrupted`, so do not set `retention` on a kind whose app
keeps working on a run after its runner returns, such as posting its results
later. A capped kind refuses a `dedupe_key` longer than 512 characters: `start`
raises `ValueError` and the start route answers 400 `invalid_dedupe_key`. A host
older than this option raises `TypeError` on the unknown keyword.

A refused start raises `JobError`, and a kind with no registered runner raises
`UnknownJobKind`, a `JobError`. From level 22 both are
[backend SDK](#backend-sdk-kiro_crewappsbackend_sdk) names, the same classes under a
spelling that does not move between releases.

### Bot proposals (`ctx.crewmate`)

> **Preview, switched off.** `ctx.crewmate` is `None` for every app, even one that declares the permission, until the dashboard view that lists an app's cards ships. The calls below describe the contract that view will switch on (`apps/crewmate_sdk.py::PREVIEW_ENABLED`).

Once switched on, present when the manifest declares `permissions.proposeCrewmate: true`, and `None` otherwise. The app hands core one parsed `.crewmate` bundle ([rfc-crewmate-share.md](../request-for-change/rfc-crewmate-share.md) §5.2). Core checks it and raises one `crewmate.import` change card for the owner. The app creates nothing: only the owner's press creates the crewmate.

```python
card_id = await ctx.crewmate.propose(bundle)   # raises CrewmateProposalError(code, message)
state = await ctx.crewmate.status(card_id)     # {"status": "pending"} ... {"status": "applied", "crew": "<key>"}
```

`bundle` is `{"crewmate": <crewmate.json>, "agent": <agent.json>, "goals"?: {"longTerm", "keyResults"}, "rules"?: {"rules"}, "crons"?: [...], "avatar"?: {"type", "size"}}`. Core refuses it before any card exists when:

| Code | Cause |
|---|---|
| `unknown_param` | an unknown key in the bundle, `crewmate`, `agent`, `goals`, `rules`, `sender`, `avatar` (`{"type", "size"}`) or a cron |
| `invalid_bundle` | not `format: "kirocrew.crewmate"`, a bad shape, or a `dashboardTemplate` that is not a `builtin:` id |
| `newer_format` | a `formatVersion` this version does not read |
| `grant_in_bundle` | `allowedTools`, `autoApprove` or `permissions` in `agent.json` |
| `needs_mate_config` | any `mcpServers` or `skills` entry, until the mate-owned agent file exists (RFC §5.7) |
| `user_template` | a `user:` `dashboardTemplate`, which stays with its sender |

The card creates the Bot from the `kirocrew` template with a fresh member id, its own empty memory and workspace, and `approval_mode: "normal"` in the create. It writes the long-term goal and the rules when the bundle has them, and creates each cron paused. It lists the key results, a reasoning-effort hint without a model hint, and the dashboard template a bundle carries under "Not brought over", as codes the dashboard words, and memory, history, credentials and the sender's approval settings under "Stays with the sender". A taken name becomes the first free `<name> 2` to `<name> 9`, and the owner can edit it.

The card is stored under the key `app:<name>` with no conversation, so an app's open cards count against one per-app cap. `status` reads only this app's own cards. The dashboard view where the owner presses an app card is not built yet.

### Gateway Application (`ctx.http_app`)

The gateway's own aiohttp `Application`, for background work that must be anchored
on it — a poller that has to read the same dashboard state your request handlers
read, and stash its running service where those handlers look it up.

```python
async def on_startup(ctx):
    if ctx.http_app is None:
        ctx.health.mark_degraded("poller not started: no gateway application on this host")
        return
    await start_my_poller(ctx.http_app)


async def on_shutdown(ctx):
    if ctx.http_app is None:
        return
    await stop_my_poller(ctx.http_app)
```

Present **only if your manifest declares a `routes` hook**, and `None` otherwise.
That gate is not a permission you can ask for: an app with routes is dispatched the
real `web.Request`, so `request.app` is already this exact object and the field adds
no reach. An app with lifecycle hooks and no routes has no request path either, so
handing it the Application would be a genuinely new grant.

Read it with `getattr(ctx, "http_app", None)` if your app must also run on a gateway
older than this field, and **report the gap** — `ctx.health.mark_degraded` with the
user-visible consequence — rather than returning quietly. Background work that
silently never starts is indistinguishable from having nothing to do.

Your `on_startup` and `on_shutdown` contexts are built by different code paths and
are guaranteed to agree about this field, so work you start with it can always be
stopped with it. That holds across a version bump too: teardown reuses the answer
recorded when the app was enabled, so dropping your `routes` hook in a later release
does not strand the work an earlier one started — your `on_shutdown` still receives
the Application it was given. The same rule runs the other way, so adding a `routes`
hook does not hand the object to a teardown whose startup never held it. Declare
`on_shutdown` whenever you declare `on_startup`: anything you spawn outlives the
startup call, and teardown is the only thing that stops it.

### Owner gate (`ctx.require_owner`)

Refuses a write to anyone but the dashboard owner, with the host's own refusal:

```python
async def save_item(request, ctx):
    denied = await ctx.require_owner(request, "save_item")
    if denied is not None:
        return denied          # the host's 403 owner_only, or 401 for a stale session
    ...
```

It returns `None` when the caller is the dashboard owner and the response to return
otherwise. That response is the one the host's own owner-only routes send: a 403 with
code `owner_only`, or a 401 when a pre-owner session is stale. A denial is audited
with operation `<app>.<operation>`. The app half comes from the context, so a row
cannot be attributed to another app. An `operation` that is not a short identifier
(letters, digits, `_ . : -`, at most 64 characters) is recorded as `<app>.unnamed`;
the request is still denied.

The gate is strict: an app token is not the owner, so it is refused too. To keep an
app token (which the token middleware already confines to your `permissions.api`)
on its existing path, call the gate only for dashboard callers, which carry no app
claim:

```python
if not request.get("app"):
    denied = await ctx.require_owner(request, "save_item")
```

On a Shared Crew a teammate has the owner's rights, so the gate lets them pass. Level 115
adds `host_only=True`, which refuses them too. Use it for two reasons only, the ones Kiro
Crew has for its own routes: the action is a security setting (who reaches the Crew, what
an agent may do, credentials, the account a host runs with), or it destroys something of
the owner's that nothing can restore. An important or a costly action is no reason. An
older host raises `TypeError` for the argument, and without it the gate lets a teammate
pass, so refuse the action there:

```python
if getattr(ctx, "sdk_level", 0) < 115:
    return web.json_response({"error": "owner authorization required", "code": "owner_only"}, status=403)
denied = await ctx.require_owner(request, "register_account", host_only=True)
```

Your page should not offer a teammate a control that is then refused.

No permission gates it, because it only removes access. On a host without it, refuse
the write (fail closed) rather than allow it:

```python
gate = getattr(ctx, "require_owner", None)
if gate is None:
    return web.json_response({"error": "owner authorization required", "code": "owner_only"}, status=403)
```

### Restricted session (`ctx.is_restricted_session`)

Level 22. A coroutine: whether a request's session must not leave a durable trace. It
runs the host's own memory write check, both halves in its order. First the session must
be one the host recognises: a request with no `X-Session-Key`, or a key no live chat,
session, channel conversation or saved transcript owns, answers `True`. Then its mode: an
incognito or guest chat, one that inherited a non-persistent memory mode, a restricted
slot, or a channel conversation marked private answers `True` too.

```python
async def save_note(request, ctx):
    restricted = getattr(ctx, "is_restricted_session", None)
    if restricted is None or await restricted(request):
        return web.json_response({"error": "not saved from this session"}, status=403)
    ...
```

A request with no dashboard state, and a check that fails, answer `True`. Each answer is
recorded in the Security Event Log as operation `<app>.session_check`, and every `True`
leaves a denial row, as the host's own memory routes record theirs. No permission gates
it, because it only removes access. On a host without it, refuse the write, as above.

### Local internal caller (`ctx.is_local_internal_caller`)

Level 31. Whether a request to one of your in-process routes came from a local Kiro Crew
process, such as the gateway's MCP servers acting for an agent's tool call, and not from
a person or another app. It answers `True` only when the gateway itself verified the
caller's internal secret, the request did not come through a Session Manager port
forward, and it arrived on the dashboard's local socket or from a loopback address. A
loopback address alone is never enough, since anything on the machine can connect from
there. It reads what the gateway recorded on the request, never a header, so a caller
cannot claim it. A route that starts a
process or deletes data for an agent asks it first.

```python
async def handle_pod_up(request, ctx):
    local = getattr(ctx, "is_local_internal_caller", None)
    if local is None or not local(request):
        return web.json_response({"error": "local callers only"}, status=403)
    ...
```

Every `False` is recorded in the Security Event Log as a denial, operation
`<app>.local_internal_caller`, naming the path and which condition failed. A request it cannot
read answers `False`. No permission gates it, because it only refuses. A spawned backend
has no such check: the request it sees is the gateway's proxied copy, not the one the
gateway verified. On a host without it, refuse, as above.

### Agent refresh (`ctx.refresh_agents`)

Level 22. A coroutine that rewrites your app's own declared agents now, instead of at the
next restart. Call it after you change something those agents are built from, such as
your app's MCP reach policy.

```python
async def apply_policy(ctx):
    refresh = getattr(ctx, "refresh_agents", None)
    if refresh is None:
        return False  # an older host: the change applies at the next restart
    result = await refresh()
    return not result.refused and len(result.refreshed) == result.declared
```

The answer has `refreshed` (the agents rewritten, as `<app>/<agent>`), `declared` (how
many your manifest declares) and `refused`: `""` when the rewrite ran, `"not_enabled"`
when the owner has not enabled your app (or disabled it while the rewrite ran, in which
case the rewritten agents are removed again), or `"timed_out"` when it did not finish
within 30 seconds, which is also the answer from your `on_startup` when the owner turns your
app on, and from your `on_shutdown`. In the `on_startup` of a gateway start it runs at once. Each
refusal is recorded in the Security Event Log as an `app_execution_admission` denial
naming your app. A
rewrite that is still running at 30 seconds is not cut short: it finishes on its own, and a
disable of your app waits for it, so nothing it writes outlives the disable. Only your own
declared agents are rewritten. No permission gates it.

### MCP inventory (`ctx.mcp_inventory`)

Level 25. The person's MCP servers, as names, and a way to list one server's tools, for
an app that lets the person choose which servers its own agents may use. Declare
[`permissions.mcpInventory`](manifest-reference.md) as `true`; the trust prompt and the
CLI's install summary show it, and `ctx.mcp_inventory` is `None` without it. Every call
checks the declaration and the owner's enable again, so a disabled app or a manifest that
dropped it gets a refusal, never data.

```python
async def list_servers(request, ctx):
    inventory = getattr(ctx, "mcp_inventory", None)
    if inventory is None:
        return web.json_response({"servers": []})  # an older host, or not declared
    result = await inventory.servers()
    if result.refused:
        return web.json_response({"error": result.refused}, status=403)
    return web.json_response(
        {"servers": [{"name": s.name, "tools": list(s.tools)} for s in result.servers]}
    )
```

| Method | Returns | Description |
|---|---|---|
| `await servers()` | `McpInventory` | `servers`: one `McpServerNames` per MCP server the person configured, switched-off ones included, each with its `name` and the `tools` names the Gateway's last check of it found (none for a server never checked). A server's command, arguments, environment, URL and headers are never part of the answer. `refused`: `""`, or `"not_declared"`, `"not_enabled"` or `"inventory_unreadable"` with no servers |
| `await probe(name)` | `McpProbe` | Starts the server *name* to list its tools: `tools` (names) and `status` (`"ok"`, `"error"`, `"needs_auth"` and the Gateway's other probe words), never the server's own error text. Only a server the person turned on is started: `refused` is `"server_not_found"`, `"server_disabled"` (switched off anywhere), `"consent_unknown"` (an MCP config file that cannot be read, which may hold the switch), `"invalid_name"`, `"probe_in_progress"` (the same server is being checked), `"server_changed"` (its command changed while the probe waited its turn) or a grant refusal, and then nothing is started. Every check is made again right before the server starts. A probe also refreshes the tools `servers()` reports |

Every call writes one Security Event Log row under your app, a refusal as a denial. Call
both from a route the owner gate protects (`ctx.require_owner`), since the names are the
person's own configuration. On a host without the seam, show no MCP section rather than
read the Gateway's MCP files yourself.

### Slack (`ctx.slack`)

Level 50 (`link_thread` level 58). Your app's own messages in the team's Slack, through
the Gateway's Slack connection, so your app holds no Slack token: post one, edit it as
things change, reply under it, and link its thread to a chat of your own so a reply there
reaches that chat.
Declare [`permissions.slack`](manifest-reference.md) as `true`; the trust prompt and the
CLI's install summary show it, an update that adds it waits for the owner's approval on
your app's page, and `ctx.slack` is `None` without it. Every call checks the declaration,
the owner's approval and the owner's enable again.

```python
async def publish(ctx, channel, incident):
    slack = getattr(ctx, "slack", None)
    if slack is None:
        return ""  # an older host, or not declared
    if not await asyncio.to_thread(slack.allows_channel, channel):
        return ""  # ask the owner to add it in Settings → Messaging Channels → Slack
    if incident.ts:
        await slack.update(channel, incident.ts, text=incident.summary)
        return incident.ts
    return await slack.post(channel, incident.summary)
```

| Method | Returns | Description |
|---|---|---|
| `available()` | `bool` | Whether a post could go out now: the grant holds and the Gateway is connected to Slack. Blocking (it reads the grant): call it through `asyncio.to_thread` on the event loop |
| `allows_channel(channel)` | `bool` | Whether *channel* (a channel id such as `C0123456789`) is one the owner set up for Kiro Crew in Settings → Messaging Channels → Slack (a key of `slack.channels`). Blocking (it reads the config) |
| `await post(channel, text, *, blocks=None, thread_ts=None)` | `str` | Posts *text*, with Block Kit *blocks* when given, in *channel*, and returns the new message's timestamp (`""` when Slack answered with none). *thread_ts* replies under a thread, and must be one of your app's own messages. The Gateway redacts the text and every string in the blocks first |
| `await update(channel, ts, *, text, blocks=None)` | `None` | Edits *ts*, which must be a message your app posted through `post` |
| `await link_thread(slot_key, channel, thread_ts)` | `None` | Level 58. Routes replies in the thread under *thread_ts*, a message your app posted through `post` in *channel*, to your app's own live chat slot *slot_key* (one [`ctx.chat_slots`](#chat-slots-ctxchat_slots) opened), and mirrors that chat's turns into the thread. Feature-detect it with `getattr(ctx.slack, "link_thread", None)`. Linking a thread that already stands linked to that slot is a no-op |

A refused call raises `AppSlackRefused` (a `PermissionError`; import it from
`kiro_crew.apps.backend_sdk`) before anything reaches Slack, with `code`
`"channel_not_configured"`, `"not_own_message"`, `"channel_not_permitted"` (the owner's
policy denies your app's messaging or Slack as a channel), `"invalid_argument"`,
`"not_declared"`, `"not_approved"` or `"not_enabled"`, and from `link_thread` also
`"not_own_slot"` (no live chat slot of your app's has the key), `"thread_linked"` (another
conversation holds the thread, or the slot another thread: a link never takes one over),
`"channel_agent_mismatch"` (the channel is pinned to an agent the chat does not run) or
`"link_limit"` (your app has linked 4,096 threads). With no Slack connection a call
raises `AppSlackUnavailable` (a `RuntimeError`), and a Slack API failure raises what the
Slack client raised. A message that went out but that the Gateway could not record as your
app's own raises `AppSlackUnrecorded` (a `RuntimeError`), whose `ts` is the posted
message: it is in Slack, but you cannot edit it or reply under it. Only messages your app
posted through `post` count as its own, for 90 days and up to the newest 4,096; a message
your app posted some other way is not one, so post a new one. Every post and edit writes
one Security Event Log row under your app, a refusal as a denial, and so does every
link. A linked thread stays under your app's rules: every turn of the chat that would be
mirrored into it, and its approval prompts and notices, ask your app's grant and the
owner's policy again first, so a revocation after the link stops them, and the chat still
answers on the dashboard. The Gateway records which app linked a thread where no sandbox
can reach, so nothing an agent edits changes whose rules the thread is under. Text is at most 40,000
characters. *blocks* are plain JSON (a list; a tuple is sent as a list) from a fixed
subset the Gateway rebuilds: a `header` with a `plain_text` text, a `section` with a text
and up to 10 fields, a `context` with up to 10 text elements and a `divider`, each text a
`mrkdwn` (optional `verbatim`) or `plain_text` (optional `emoji`) object, at most 50
blocks. Any other block, key or type, such as `rich_text`, an accessory, an image, a
button, an `action_id` or a `block_id`, is `"invalid_argument"`. The Gateway, not your
app, answers clicks in Slack, and it never makes Slack fetch remote media (free-form Block
Kit is kirodotdev/KiroCrew#47525). The Gateway defangs every broadcast and mention in the
text and the blocks (`<!channel>`, `<!here>`, `@channel`, `<@U…>`), so a post notifies no
one; links and ordinary text are sent as they are.

### Pods (`ctx.pods`)

Level 79. Reads of a running pod's API, and a pod's sign-in token for the owner, for an
app that runs pods for checkouts of its own, so your app never mints a pod credential
itself.
Declare [`permissions.pods`](manifest-reference.md) as `true`; the trust prompt and the
CLI's install summary show it, an update that adds it waits for the owner's approval on
your app's page, and `ctx.pods` is `None` without it. On a Linux host without systemd the
same permission also covers `ctx.pods.cli` (level 107): listing pods, reading any pod's
status and logs, starting a pod for a checkout you name, and restarting and deleting a
pod pinned to the checkout you name; an approval given before level 107 does not, so those calls refuse with
`not_approved` until the owner approves it again on your app's page, while the reads go
on. Every call checks the declaration, the owner's approval and the owner's enable again. It is the Gateway's only: your backend
SDK has no pod name.

```python
async def pod_status(ctx, pod, checkout):
    pods = getattr(ctx, "pods", None)
    if pods is None:
        return None  # an older host, or not declared
    try:
        answer = await pods.api(pod, "GET", "/api/status", expected_checkout=checkout)
    except pods.Refused as exc:
        return {"refused": exc.code}  # e.g. "checkout_mismatch": not this checkout's pod
    return answer.body if answer.status == 200 else None
```

| Method | Returns | Description |
|---|---|---|
| `await api(name, method, path, body=None, *, expected_checkout)` | `PodApiAnswer(status, body)` | Sends one request to pod *name*'s API and returns its HTTP status and body text, a non-2xx answer included. *method* is exactly one of `"GET"`, `"HEAD"`, `"POST"`, `"PUT"`, `"PATCH"` or `"DELETE"`. Both reads reach the pod as `GET`, a `HEAD` answer has an empty body, and a read with a *body* is refused. A write is sent as named, with *body* (JSON text, or `None`) as its JSON body, and acts as the pod's owner, only to drive the pod's chats: `POST /api/chat` (`message`, `slot`; sent with `ws=1`, `launch_origin: "software"`, `turn_origin: "agent"` and a fresh `meta.sendId`, so the answer is its receipt and the pod's open tabs show the message; a new `slot` key opens the chat), `PATCH /api/chat/slots/{slot}/title` (`title`) and `POST /api/chat/mode` (`mode`, required, one of `normal`, `trust_reads`, `trust` or `yolo`; `slot`) and `POST /api/chat/yolo-scope` (`scope`, only `gateway`: YOLO for the whole pod, which `/api/chat/mode` refuses with `yolo_off` while YOLO is off in the pod's Settings). The path must be exactly that (no query, no other spelling) and the body a JSON object of strings naming only those fields; any other write or field is refused as `"write_not_allowed"`: a pod runs with its owner's home. A message that opens with `/` (a slash command) or `@` (a saved prompt) is refused too, and so is a message to a pod whose gateway is older than 0.15.0 or does not say its version: such a pod would run it with a person's rights or read a picture it names. Writes need level 106: read `ctx.sdk_level` first, since an older host refuses every write as `"write_not_allowed"`; reads need level 79. Approving `permissions.pods` is the owner's one consent; no click per write follows. No header of yours is sent. *path* is rooted under `/api` as `kirocrew pod api` roots it, and a `token` query parameter is refused, as is a route that mints, returns or manages a credential (a sign-in link, an invite, a secret, a terminal, a cron job) and a read whose answer no redaction can bound (a file's content, a channel's stored credential, an MCP server's stored values, the config's env maps). The Gateway mints the pod's credential, spends it on this one request over the pod's private socket and drops it, and the answer never carries it. Like every text the Gateway hands your app, the answer passes its credential redaction first. The whole answer must arrive within 60 seconds, so a route that streams (`/api/stream`, an events or log stream) cannot be read here: it raises `ctx.pods.Failed` |
| `await mint_token(name, *, expected_checkout, request)` | `PodSignIn(token, base_url)` | For the machine owner alone: a two-hour sign-in token for pod *name* and its link, `http://kc-pod-<port>.localhost:<port>`, to hand back in the one response to *request*, the dashboard request your app's route is answering. The Gateway runs the owner gate on *request* itself; a request with an app's token, a Shared Crew teammate's and a missing one are refused. The pod must answer within 60 seconds, or the call raises `ctx.pods.Failed`. Never store or log the token |

Both act only on a pod pinned to *expected_checkout*, the absolute real path of the
checkout your app checked, such as the `checkout` of the handle
`kirocrew pod up --json --checkout` printed. Under the pod's own lock the Gateway compares
the pod's pin with it, the compare `kirocrew pod down --expect-checkout` makes, and sends
the request or mints the token in the same hold, so another clone's pod of the same name
never answers and no `pod up` or `pod down` lands in between. That hold lasts at most 60
seconds, the mint included, however slowly the pod answers. Your app's grant is read
before the lock and again once it is held: disabling the app refuses every call still
waiting for the lock; a hold already running ends within the budget. Pass the real path,
never a link to it.

A refused call raises `ctx.pods.Refused` (a `PermissionError`) with nothing sent or
minted, with `code` `"checkout_mismatch"` (the pod is pinned elsewhere, or its pin is
absent or unreadable), `"invalid_argument"` (a read with a body, or a write body that
is not text, among them), `"write_not_allowed"` (any method but exactly one of the six
above, no case folding; or a write that does not only drive the pod's chats),
`"credential_route"` (the route mints, returns or manages a credential, or reads a file,
a stored credential or the config's env maps, or lists or searches the files of the pod's
computer, or reads the audit rows, the memory history, a chat's export, a picture
an answered decision card left in its chat, the knowledge export or a prompt as it was sent, or reads the prompts, the steering files, the agent
catalog, a project folder's tree or git state or anything under `/api/skills`, or a
cloud launch job or the decision model presets, or looks something up outside the pod
(an app store, MCP server or update check, a Discord or Slack app's status), which only
the owner reaches, through
`kirocrew pod api`), `"ownership_unproven"` (the Gateway could not prove which process holds the pod's port),
`"not_declared"`, `"not_approved"` or `"not_enabled"`, and from `mint_token` also
`"no_request"`, `"app_token"` or `"not_owner"`. A call that was made but did not
complete, such as a pod that is not running or one whose answer did not arrive in full
within the 60 seconds, raises `ctx.pods.Failed` (a `RuntimeError`, `code` `"pod_failed"`),
its message redacted. Every call writes one Security Event Log row
under your app: `pod.api` with the pod, the method, the path without its query and the
answer's status, or `pod.token` with the pod and the token's lifetime, never the
credential. There is no MCP tool for it; an agent reaches a pod through your app's own
tools or `kirocrew pod`.

### Pull requests (`ctx.source`)

Level 97. A pull request, and its checks, read through the dashboard's own provider
cache, so your app never runs `gh` or `glab` for it and never holds a code site
credential.
Declare [`permissions.pullRequests`](manifest-reference.md) as `true`; the trust prompt
and the CLI's install summary show it, an update that adds it waits for the owner's
approval on your app's page, and `ctx.source` is `None` without it. Every call checks the
declaration, the owner's approval and the owner's enable again. It is the Gateway's only:
your backend SDK has no pull request name. Await it on the Gateway's event loop.

```python
async def pr_state(ctx, url):
    source = getattr(ctx, "source", None)
    if source is None:
        return None  # an older host, or not declared
    try:
        pr = await source.pull_request(url)
    except source.Refused as exc:
        return {"refused": exc.code}  # e.g. "invalid_request": not a pull request URL
    except source.Failed as exc:
        return {"failed": exc.code}  # e.g. "source_busy": try again shortly
    return pr.get("state")
```

| Method | Returns | Description |
|---|---|---|
| `await pull_request(url, *, refresh=False)` | `dict` | The pull request at *url*, normalized as the dashboard's pull request card reads it: its state, draft flag, mergeability, branches, size, checks and review comments. The dashboard's cache may answer, up to 30 seconds old for an open pull request and longer for a closed or merged one; `refresh=True` reads it again. *refresh* must be a `bool` |
| `await pull_request_checks(url)` | `list[dict]` | The checks of the pull request at *url*, read live from the lighter checks endpoint |

*url* is an `https` pull request or merge request URL on GitHub, gitlab.com, or a GitHub
Enterprise, GitLab, Bitbucket Server or Gerrit host the owner added. A refused call
raises `ctx.source.Refused` (a `PermissionError`), with `code` `"invalid_request"` (not
such a URL, an issue URL, a *url* that is not a `str` or a *refresh* that is not a
`bool`), `"not_declared"`, `"not_approved"` or `"not_enabled"`. A read that was made but
did not complete raises `ctx.source.Failed` (a `RuntimeError`) with `code`
`"provider_error"` (the code site refused or failed; the message says why, redacted and
at most 300 characters), `"source_busy"` (the Gateway is at its fetch ceiling: retry
later) or `"redaction_unavailable"`. What you get back passes the Gateway's credential
redaction first and is your own copy: changing it changes nothing the dashboard shows.
Every call writes one Security Event Log row under your app, without the URL. There is
no MCP tool for it.

### Owner actions (`ctx.owner_actions`)

Level 113. An owner action is something only the machine's owner may do: attach a
machine, forget a host, lend this computer's sign-in to pods, restart the Gateway, or one
of your app's own actions your manifest declares. Your agent tool asks for one by
returning an envelope; Kiro Crew decides who may answer, asks the owner in the chat that
called the tool (a card in a dashboard chat, the channel's own prompt on Telegram or
Discord), performs the action as the owner and puts the outcome where the envelope was.
Declare the kinds in [`ownerActions`](manifest-reference.md); a kind the owner did not
approve is refused `kind_not_declared`.

| Member | Returns | Notes |
|---|---|---|
| `ask(kind, args=None, *, wait=True)` | `dict` | `{"owner_action": {"kind", "args", "wait"}}`: return it from your tool, or as one key of a larger answer. Raises `ValueError` for a kind that is not an id, an argument named like a secret (`key`, `token`, `password`...) or an envelope over 4096 bytes. With `wait=False` the answer is `asked` at once |
| `await grants()` | `list[dict]` | Your app's standing grants, `{"id", "kind", "scope", "uses_left", "created_at", "expires_at"}`. Read only: the owner makes and ends them |
| `await call_of(request)` | `dict \| None` | For a route your `ownerActions.own` declares: the `owner_action` body of Kiro Crew's own call (`{"phase", "kind", "args", ...}`), `None` for any other request |

The outcome your tool's caller reads:

| `state` | Meaning |
|---|---|
| `done` | Performed. `result` is the action's answer (`{"saved": true}` only, for a secret) |
| `approved` | The owner said yes and the end is not known. With no `code` it is still being done and the chat's next turn reads how it ended; if nothing comes (no chat shows the session, as for a sub-agent with no tab), check before you ask again. With `code` `outcome_unknown` it may or may not have been done: your route took the call and did not answer within 60 seconds, redirected or was cancelled, or Kiro Crew was stopped. Check before you ask again |
| `asked` | The owner was asked and the tool did not wait (`wait=False`). Carries `request_id` |
| `declined` | The owner said no. Do not ask again in this turn |
| `owner_no_answer` | The wait ended (your tool's timeout less 15 s, at most the tool approval timeout). A card stays an hour and a later yes still acts; a channel's prompt expires after a few minutes and nothing acts after that. With `code` `card_closed` the card closed with no answer. Carries `request_id`, unless Kiro Crew itself did not answer |
| `owner_absent` | No owner to ask here: a sub-agent, a scheduled run, a background turn. `message` says which grant would cover it, or that none can |
| `refused` | Not done. `code` says why: `unknown_kind`, `kind_not_declared`, `not_owner_chat`, `caller_unattributable`, `invalid_argument` (an argument the kind does not take, or a value of the wrong shape), `no_approval_surface`, `needs_dashboard`, `facts_changed`, `facts_not_in_time` (your check outlasted the tool's remaining time, so nobody was asked), `app_not_enabled`, or the action's own code (`target_not_granted`, `not_this_app`, `unknown_host`, `launch_job_kept`...) |

`via` says how the yes was given: `card`, `channel:<name>`, `grant:<id>`, `mode:trust`,
`mode:yolo`, or `tool` for a read with no question (`host.check`, `host.sign_in_code`).
A live YOLO and an owner-set "Trust all tools" answer every owner action for the owner
with no card, whatever its class, as they answer any confirm-only ask (both also for a
sub-agent's call and the chat's background turns).
No mode answers `pod_sign_in.set_key` (the owner types the key) or the creation of a
standing grant. The core kinds, who answers each and what a grant may cover are in
[owner-actions](../system-specs/modules/owner-actions.md#who-may-answer).

`host.attached_for_others` (no arguments, no question, allowed by the same
`=/api/hosts/attached` entry) answers the hosts your tools attached for another app,
attached or since detached: `{"hosts": [{"job_id", "for_app", "destination", "label",
"state", "detached_at"}]}`, `state` `attached` or `detached`. Read it to learn whether a
detach happened rather than trusting an agent's word.

`host.sign_in_code` takes `{job_id, renew?}`: with `renew: true` the host's sign-in starts
again, as the page's "Show a new code" does, and the answer is the new code
(`{"signin": {"url", "code", "shown_at"}, "renewed": true}`), or `renewed` with `code`
`signin_starting` when the code is not up within 30 s: ask again without `renew`.

`host.attach`, `host.detach` and `host.check` take an optional `for_app`: the host is for
that installed app, which must hold the hosts grant. Your app needs the approved exact
`permissions.api` entry `=/api/hosts/attached` for it; nothing else.

Your own kind's route receives `POST` with `{"owner_action": {"phase": "check", "kind",
"args"}}` before the owner is asked: answer `{"facts": {...}}` with the facts you declared
(a string, or a list the card shows as at most 20 names and a count), or a 4xx with
`{"code", "error"}` to refuse. On the owner's yes, timely or late, it receives `{"phase":
"perform", "kind", "args", "facts", "request_id", "via"}`: do the action and answer its
result (at most 4096 bytes kept). A late yes runs `check` again first and performs only on
the same facts. A `backend.routes` handler tells this call from a page by `call_of`; a
backend process by the signed principal kind `owner-action`.

```python
# backend.routes handlers, each (request, ctx).
async def discard_tool(request, ctx):  # the agentTools route
    body = await request.json()
    worktree = body["arguments"]["worktree"]
    return web.json_response(ctx.owner_actions.ask("worktree.discard", {"worktree": worktree}))

async def discard_route(request, ctx):  # ownerActions.own[].route
    call = await ctx.owner_actions.call_of(request)
    if call is None:
        return web.json_response({"code": "owner_action_only"}, status=403)
    worktree = call["args"]["worktree"]
    if call["phase"] == "check":
        return web.json_response({"facts": {"worktree": worktree, "files": changed_files(worktree)}})
    remove_worktree(worktree)
    return web.json_response({"ok": True})
```

### Remote hosts (`ctx.hosts`)

Level 105. Remote hosts your app launches and removes through Kiro Crew's own cloud
launcher, in the owner's AWS account, so your app's agent tools can add a machine for a
real-machine check and take it away again. Declare
[`permissions.hosts`](manifest-reference.md) as `true`; the trust prompt and the CLI's
install summary show it, an update that adds it waits for the owner's approval on your
app's page, and `ctx.hosts` is `None` without it. Every call checks the declaration, the
owner's approval and the owner's enable again. It is the Gateway's only: your backend SDK
has no host name. Await it on the Gateway's event loop.

The owner's limits hold whatever you pass: at most `app_hosts.max_live_per_app` hosts at
once (2 by default), each removed by the Gateway once `app_hosts.lifetime_hours` (4 by
default) has passed, even if your app is disabled by then, and only a size in
`app_hosts.sizes` (the two cheapest EC2 tiers by default; `limits()` answers one list for
every lane, so a key another lane does not know is refused when that lane provisions).
Launches run one at a time
across the whole Gateway, the owner's own included. You see and remove only hosts your
app launched; the owner's machines are not listed and cannot be named.

```python
async def add_host(ctx, profile):
    hosts = getattr(ctx, "hosts", None)
    if hosts is None:
        return None  # an older host, or not declared
    try:
        host = await hosts.launch("aws_ec2", profile, size_key="light", label="verify")
    except hosts.Refused as exc:
        return {"refused": exc.code}  # e.g. "host_limit_reached"
    except hosts.Failed as exc:
        return {"failed": exc.code}
    return host["job_id"]
```

| Method | Returns | Description |
|---|---|---|
| `await overview()` | `dict` | `{"providers", "limits", "hosts"}`: the answers of `providers()`, `limits()` and `list()` in one read and one audit row. A view that polls uses this, not the three calls |
| `await providers()` | `list[dict]` | The lanes your app may launch on, `[{"id", "kind", "label", "short_label", "pods", "bills", "sizes", "attach", "removal", "profile", "api_key_sign_in"}]`. `profile` says what the launch's *profile* is there: `{"kind": "aws_profile"}` (a profile in the owner's registry). The list holds every lane the deployment offers, less one that asks the owner to confirm a credential recipient, one whose crews core does not delete, and on Windows one that needs a POSIX host. From level 111 each row carries `api_key_sign_in`: `true` when `launch(..., sign_in="api_key")` on that lane is not refused `"api_key_sign_in_unsupported"`. From level 109 each row also says enough to draw a launch dialog for a lane your app does not know: `short_label` (a few words, `label` when the lane gives none); `pods`, what the lane's hosts offer the pod calls below (`false`, or `{"send", "open"}`, each true when `up` may send a bundle there and `pod_open` may open a pod there; the lane carries pods when it is not `false`); `bills`, whether a machine of the lane is billed to the owner (`false` when the lane does not say); and `sizes`, the owner's `app_hosts.sizes` in the owner's order, the first of them the default (empty for none). All of it is read from the lane's descriptor; none of it changes what a call does. From level 110 the list also holds the `ssh_attach` lane on every POSIX gateway (a machine the owner already has; no sizes, never billed), and each row carries `attach` (`false`, or `{"notice", "notice_id"}`: the one line to show before the owner attaches, with `{user}` the `remote_user` the attach route answers; from level 114 also `key_notice` and `key_notice_id`, that line while pods sign in with the Kiro API key saved for them, and the route's `notice` says which applies) and `removal` (`"detach"`: the machine stays, or `"delete"`) |
| `await limits()` | `dict` | `{"max_live_per_app", "lifetime_hours", "sizes", "live", "has_saved_key", "has_saved_pod_key", "max_attached_per_app", "attached", "max_pods_per_host", "max_bundle_bytes", "max_pod_phase_secs"}`: the owner's limits, how many of your hosts count against them now. From level 111 it also says whether the owner saved a usable Kiro API key on this computer (`has_saved_key`: `true` when `sign_in="api_key"` is not refused `"no_saved_key"`; nothing else about the key), and whether a `sign_in="api_key"` launch also hands the new host the key saved for pods (`has_saved_pod_key`: pods are set to sign in with a key and one is saved), the most machines the owner may attach for your app and how many stand attached now (level 110; an attached host never counts against `max_live_per_app`), and the pod limits (level 109) |
| `await list()` | `list[dict]` | Your hosts that are not removed, newest first, each as `status` shows it. A launch that failed and left nothing stays here with `status` `"failed"`, `live` false and its one-line `error`, until you remove it or a day after it ended; it counts against no limit. A failed launch that may have left a machine stays `live` and counts until you remove it |
| `await launch(provider_id, profile="", region="", size_key="", *, label="", ttl_hours=None, skip_signin=True, sign_in=None)` | `dict` | Starts a host and returns it. *profile* is a profile in the owner's profile registry (`""` is its default) and *region* overrides the profile's region; *size_key* is one of the owner's `app_hosts.sizes`, *label* is one printable line of at most 80 characters, *ttl_hours* is at most `app_hosts.lifetime_hours` (the default). The launch runs in the background: poll `status`. With *skip_signin* `False` the host waits for the owner to sign it in to Kiro on its Remote Crew card; you see `awaiting_signin`, never the code. *sign_in* (level 111) takes only `"api_key"`, whatever *skip_signin* says: it signs the host in with the Kiro API key the owner saved on this computer, with no person in the loop. You never see the key. When the key does not land, the host still runs, its `signin` step reads `failed` and `error` says why |
| `await status(job_id)` | `dict` | `{"job_id", "provider_id", "profile", "region", "size_key", "label", "status", "steps", "tag", "instance_id", "signin_skipped", "sign_in", "signed_in", "awaiting_owner_signin", "signin_waiting_since", "pod_key_sent", "created_at", "expires_at", "removed_at", "removing", "removal_requested_at", "removal_failures", "created_nothing", "counts_against_limit", "error_detail", "error_source", "forget_allowed_at", "live", "error", "pods", "pods_offered", "removal", "attach"}`. `profile` is always `""`: the names in the owner's registry are the owner's, even the default a launch with `""` used. `counts_against_limit` is false while the launch is still in preflight (nothing can exist yet) and once nothing is left; a host counts from its provision step on, and `limits()["live"]` counts those. `created_nothing` is true when the launch provably made nothing in the cloud (it failed before its create call, or that call was refused); such a host is not live, counts against nothing and `remove` drops it at once. A host whose launch failed after the cloud accepted it keeps counting until `remove` succeeds or the owner forgets it; `forget_allowed_at` is the time from which the owner may (`0` while not). `status` is `pending`, `running`, `awaiting_signin`, `done`, `failed` or `cancelled`; `steps` is `[{"key", "label", "state"}]`; `live` is false once nothing is left running; `error` is one line and `error_detail` the whole text AWS gave, both redacted, with the account id, who signed in (an assumed role's session name, an IAM user's or a federated user's name) and a secret key's shape masked (`""` when there is none). `error_source` says which failure they carry: `"removal"` while a removal of the host has failed and the host is not yet confirmed gone (the reason to show under a failed removal), else `"launch"` for the launch's own error, or `""`. From level 111 it also carries `sign_in` (`"skip"`, `"device_code"` or `"api_key"`: how the launch signs the host in), `signed_in` (whether the host is signed in to Kiro, whichever way), `awaiting_owner_signin` (the launch waits for the owner to approve a device code) with `signin_waiting_since` (when that code was shown, `0` when none waits), and `pod_key_sent` (the host saved the pods' key that went along with the `api_key` sign-in and set its `pods.sign_in` to `api_key`; it does not say a pod is signed in, since a pod built from older code than the host's can still boot signed out); never a credential. `pods` names your pods there and `pods_offered` is its lane's `pods` (level 109). `removal` is `"detach"` for an attached host and `"delete"` for a launch; `attach` is `false` for a launch, else `{"port", "remote_user", "hostname", "host_key_checked", "via_proxy", "attached_at", "preflight"}` with the preflight's `driver` and `driver_reason` (level 110); an attached host has no `steps` |
| `await remove(job_id)` | `dict` | Removes one of your hosts: a launch still running is cancelled (its rollback deletes what it made), and a host that runs is deleted. `removed_at` is set only once the lane confirms the host gone; until then `removing` is true, `removal_requested_at` says when it was asked, `live` stays true and the host counts against your limit. The Gateway checks again about 30, 60 and 120 seconds after the request and then every 5 minutes, and `status`, `list` and `overview` run a due check before they answer, so polling one of them shows the host gone soon after the cloud confirms it. If the lane's teardown fails, the call raises `ctx.hosts.Failed`, the host stays live and counts against your limit, `removal_failures` goes up, and the Gateway retries it after a backoff of 5 minutes doubling up to an hour. Removing a removed host answers it again. On an attached host (`removal` `"detach"`) remove detaches it and leaves the machine as it is (level 110); its answer also carries the detach's `left_behind` (one sentence on what stays on the host, such as "Nothing was made on the host: this product never reached it."), `pods_stopped`, `pods_left` (pods it could not stop, which may still run there) and `cleaned`, and from level 114 `key_left` (true when the pods' Kiro API key may still be on the host; `left_behind` then names the file). It is refused `"pod_busy"` when an `up` or `down` there does not end in time; the host is then `removing` and is detached once that ends |

A refused call raises `ctx.hosts.Refused` (a `PermissionError`) with nothing started, its
`code` one of `"not_declared"`, `"not_approved"`, `"not_enabled"`, `"invalid_argument"`,
`"hosts_unavailable"` (no cloud launcher in this Gateway), `"unknown_provider"`,
`"unknown_profile"`, `"size_not_allowed"`, `"size_not_on_lane"` (the lane lists its own sizes and that key is not one of them; `providers()` row `sizes` names the ones it takes), `"lifetime_too_long"`, `"host_limit_reached"`,
`"launch_already_running"` (another launch is running, and one runs at a time across the Gateway: the reason says whose, and what you can do, which is to wait, or `remove` it when it is your own host),
`"launch_record_unreadable"`, `"limits_unreadable"` (a config layer of the owner's could not be read, so no new host starts until it is fixed; `limits()` answers 0 hosts and no sizes meanwhile; `remove` still works) `"install_unreadable"` (the app's own gateway secret cannot be read, so no new host starts: install the app again) `"unknown_host"` (no host of yours has that id),
`"no_saved_key"` (`sign_in="api_key"` and the owner saved no Kiro API key) and
`"api_key_sign_in_unsupported"` (that lane cannot hand a key to its host); a lane
that refuses the launch answers its own code (`"unknown_provisioner"`,
`"invalid_launch_request"`, `"launch_worker_unavailable"` when the Gateway could not start
the launch: try again). A call that was made but did not complete raises
`ctx.hosts.Failed` (a `RuntimeError`) with `code` `"host_failed"` and a redacted reason.
Every call writes one Security Event Log row under your app, naming the host id, lane and
size, never the profile. There is no MCP tool for it: your app's own agent tools call it.

Only the owner can forget a host whose removal keeps failing, and your page can offer
the button. Declare `/api/cloud/launch/*/forget` in `permissions.api` (the `*` is one
host id; the entry admits no other launch route) and call
`POST /api/cloud/launch/<job_id>/forget` from the page with `useAppApi()`. It passes on
the owner's own dashboard session; your backend and agent tokens are refused
`403 cloud_owner_only` whatever you declare. Before `forget_allowed_at` it answers
`409 launch_job_kept` with that time; after, `{"deleted", "forgotten": true,
"may_remain"}`, where `may_remain` names what the owner should check in the cloud
account by hand.

#### Pods on your hosts

Level 109. Run a pod of a commit on a host your app launched, read it, and let the
person open it. Same grant, same `Refused` and `Failed`.

```python
async def verify(ctx, job_id: str, checkout: str, commit: str) -> dict:
    hosts = ctx.hosts
    if hosts is None or ctx.sdk_level < 109:
        return {"error": "pods on hosts are not available"}
    await hosts.pod(job_id, "up", "fix-login", checkout=checkout, commit=commit)
    # poll until phase is "up" or "failed"
    seen = await hosts.pod(job_id, "status", "fix-login")
    if seen["phase"] == "up":
        return await hosts.pod_api(job_id, "fix-login", "GET", "/api/health")
    return seen
```

| Call | Returns | What it does |
|---|---|---|
| `await pod(job_id, "up", name, *, checkout, commit, fetch_bases=False)` | `dict` | *checkout* is the absolute path of a git checkout and *commit* its `HEAD`, 40 hex. The host fetches from the checkout's upstream, read from the checkout's own git config (you pass no URL): a remote for the public Kiro Crew repository with a fetched `main` when it has one, else the remote its branch tracks, else `origin`, else another, with its default branch fetched; the URL must be `https://host/path` with no user or token, `ssh://[user@]host/path` or `user@host:path`. The commits that branch lacks (64 MiB at most) go to the host, which fetches the rest from the upstream with its own git config and credentials, checks the commit out and runs `kirocrew pod up`. Uncommitted changes do not travel. Returns `{"job_id", "name", "commit", "mode", "pack", "sent_bytes", "cut_against", "pack_note", "timings", "phase", "upstream", "branch", "outcome"}` (`upstream` is the upstream's host and path only). `outcome` is `already_running` when the pod is already up on that commit (nothing is sent or restarted, and an open `pod_open` link stays open; the answer carries its `status`, `port` and `health`), `rebuilding` with `previous_commit` when it was up on another commit and is now rebuilt, or `starting`: `mode` is `bundle`, `github` (the upstream's default branch has the commit) or `present` (the host holds it from an earlier `up`); a later `up` on the same host sends only the commits since what it already holds (`cut_against`); `pack` is `thin` or `whole`, and `pack_note` says why a bundle went whole (a partial clone that lacks earlier file versions), with its size, how many versions and roughly how many bytes are missing, and one command that fetches them all, whose parts also come as data in `fill` (only when the note carries that command: `{"checkout", "head", "boundary": [...], "remote", "remotes": [...]}`, each id 40 or 64 lowercase hex, `remote` a plain remote name and `remotes` every remote the command asks in turn, `remote` first, all from the gateway's own git reads and not passed through redaction, so a page can rebuild the command when the note's text has ids masked); `fetch_bases=True` (off by default, pass it once the person agrees) has this call fetch them from the upstream first, at most 20,000 objects, 512 MiB received (the estimate from the current versions is checked first, and the fetch stops once git has received that much), 180 seconds; `timings` gives the seconds of `build`, `start` and `send`. On an attached host (level 110) it also carries `key_delivered: false`, `sign_in_code` and `sign_in_note`; the pod never uses the machine's own sign-in. `sign_in_code` is `pod_key_not_carried` (no Kiro API key goes to that machine, so the pod starts signed out); from level 114 it is `pod_key_pending` when the Kiro API key saved for pods goes to the machine (pods sign in with it, and the owner acknowledged for that host the sentence that says the pod receives it: the host waits in the phase `key_wait`, at most 90 seconds, and `status` says whether it arrived), or `pod_key_not_acknowledged` when pods sign in with the key but the owner has not acknowledged that sentence for the host (the note names `host.check` with `acknowledged: true`). An `up` is refused `pod_key_remove_failed` while a pending removal of the key from that host fails. Provisioning takes minutes, so poll `status` |
| `await pod(job_id, "status", name)` | `dict` | `{"job_id", "name", "phase", "commit", "job_running", "error", "log_tail", "phase_since", "updated_at", "status", "port", "health"}`, plus `sign_in`, `sign_in_problem`, `backend`, `not_enforced` and `process` when the host's build reports them. `phase` is `starting`, `receiving`, `fetching`, `provisioning`, `key_wait` (level 114: an attached host waiting for the pods' key), `up` or `failed`; on an attached host from level 114 it also carries `key_delivered`, `sign_in_code`, `sign_in_note` and, when the key did not arrive, `key_error` (`key_wait_timed_out`, `key_pack_refused`, ...); a phase whose job on the host has ended, or that ran past its deadline, reads `failed`, with `error` starting `job_gone:` or `phase_timed_out:` and the job's last log lines in `log_tail`. `phase_since` is when the current phase began and `updated_at` when the host last wrote the job's state (epoch seconds, `0.0` when not known). On a `job_gone:` failure `phase_since` is when the job's process exited, when the host can tell, and `updated_at` when the failure was found. A job that has stopped reads `failed` in the first status call after it stops. A pod recorded `up` whose host says it no longer runs reads `failed` too, with `error` starting `host_restarted:` (the host booted again since the `up`, where the host can tell) or `pod_stopped:`. `status` is the pod's `up` or `down` |
| `await pod(job_id, "restart", name)` | `dict` | Restarts the pod with its home kept and waits for it to answer: `{"job_id", "name", "status", "port", "health"}`; `status` is `"starting"` when it is not yet healthy. Like `up`, it refuses `pod_key_remove_failed` while the attached host cannot remove its key |
| `await pod(job_id, "logs", name, *, lines=50)` | `dict` | `{"job_id", "name", "pod_log", "job_log"}`, redacted; *lines* 1 to 500 |
| `await pod(job_id, "down", name)` | `dict` | Stops the pod, deletes its home and checkout on the host, and frees its slot: `{"job_id", "name", "outcome"}` |
| `await pod_api(job_id, name, method, path, body=None)` | `dict` | One `"GET"` or `"HEAD"` to the pod's API: `{"status", "body"}`, the body redacted. The pod is asked with `GET` for either, as `ctx.pods.api` asks it; a `HEAD` answer keeps the status and has an empty body. Routes that hand back a credential are refused. The answer must fit in 24,000 characters |
| `await pod_open(job_id, name, *, request)` | `dict` | For the machine owner's own dashboard *request* only, from a browser on the gateway machine (a loopback request whose `Host` names the port it arrived on, or one on the dashboard's own unix socket, with no forwarding header; otherwise `"pod_open_not_local"`, before any token exists, since the link leads to the gateway's own loopback): `{"url", "local_port", "expires_at"}`, a `http://kc-pod-<port>-<job_id>.localhost:<port>/?kc_open=…` link for that one response, which the gateway's end of the forward redirects to the pod's sign-in (the token never goes into the link, so a browser that opens it elsewhere sends that computer nothing of use; a pod of a commit that predates tagged links opens at `kc-pod-<port>.localhost`), on the pod's own browser origin and never the dashboard's host, so the browser sends the pod no dashboard cookie, and named for the host, so the same pod name on another host has a cookie jar of its own; *port* is the pod's own, and a port taken on this computer refuses the open. The forward closes after 2 hours, and when your app is turned off; opening an open pod again keeps its forward and gives it 2 hours from then |
| `await pod_close(job_id, name)` | `dict` | Closes that forward: `{"closed": bool}` |

`name` is 1 to 40 of `a-z`, `0-9` and `-`. A `down` the host does not report stopped keeps the pod and its name. So does an `up` that fails after the host may have started the pod (its answer was lost, say): call `down`, or `up` again. A `down` that finds nothing of the pod on the host answers the outcome `"nothing_found"` and frees the name. At most 3 pods per host and 4 forwards per app,
including opens in progress. The added refusal codes are `"unknown_verb"`, `"unknown_pod"` (no pod of yours on that host has
that name), `"host_not_ready"` (the host is not up yet, or is `removing`), `"pods_unsupported"` (the host's lane carries no pods; from
level 109 any lane whose `providers()` row has `pods` may), `"pod_send_unsupported"` (the
lane has no forward: it cannot send a bundle, so `up` a commit the host can fetch, whose
`mode` is `github` or `present`, and it answers no `status`, `logs` or `pod_api`), `"pod_open_unsupported"` (the lane cannot open a pod), `"pod_open_not_local"` (the owner's browser is not on the gateway machine),
`"host_cannot_run_pods"` (level 110: an attached host whose last preflight did not pass,
nothing sent; every host view carries `can_run_pods`),
`"pod_limit_reached"`, `"pod_busy"` (an `up` of that pod still runs), `"pod_not_up"`,
`"forward_limit_reached"`, `"write_not_allowed"`, `"credential_route"`, `"no_request"`,
`"app_token"`, `"not_owner"`, and for `up` `"checkout_not_git"`, `"commit_mismatch"`,
`"no_public_base"` (no upstream remote with a fetched default branch), `"upstream_not_allowed"` (the upstream's URL is off the rules above), `"bundle_too_large"` (only once the host said it keeps neither the commit nor a base that makes it smaller), `"shallow_checkout"` (the checkout is shallow and its commits reach its shallow cut: deepen it), `"git_unavailable"` and `"partial_clone_missing"` (a
partial clone lacks objects its commits need and fetches them from a remote that is not
its upstream; the detail names the `git fetch` that fills them). A host that cannot fetch
from the upstream fails `Failed` with `fetch_failed`, its reason led by `cannot reach` or
`not allowed` when git says which. A host where
lingering cannot be turned on fails `Failed` with `no_linger`, one without `base64`,
`gunzip` or `git` with `no_tools`, one without a Python 3.7 or later with `no_python`, and
a call the host's lane did not answer in time with `transport_timed_out`. `limits()` also returns
`max_pods_per_host`, `max_bundle_bytes` and `max_pod_phase_secs` (1800: the longest any phase may last before the host fails it), and each host carries `pods`. `remove()` closes the
host's forwards at once; once the lane confirms the host gone its `pods` list is empty.

### GitHub CLI (`ctx.github_cli`)

Level 32. The Gateway runs `gh` for your app with the person's `gh` login, so your app
never holds the GitHub token. Only the commands of the Gateway's frozen catalog run, and
only the ones your manifest lists in [`permissions.githubCli`](manifest-reference.md): an
id is the command's shape, such as `GET repos/{owner}/{repo}/pulls/{number}` or `POST
repos/{owner}/{repo}/issues/{number}/comments`. The trust prompt and the CLI's install
summary list them, an update that adds one waits for the owner's approval on your app's
page, and `ctx.github_cli` is `None` when you list none. Every call checks the declaration,
the owner's approval and the owner's enable again.

```python
def pull(ctx, owner, repo, number):
    gh = getattr(ctx, "github_cli", None)
    if gh is None:
        raise RuntimeError("this host cannot run gh for the app")  # older host, or undeclared
    result = gh.run(["api", f"repos/{owner}/{repo}/pulls/{int(number)}"], timeout=45)
    if result.refused or result.error:
        raise RuntimeError(result.refused or result.error)
    if result.returncode != 0:
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)
```

`run` is blocking: from a route on the event loop, call it through `asyncio.to_thread`.

| Method | Returns | Description |
|---|---|---|
| `run(args, *, timeout=45.0, input_text=None, pin_host="")` | `GithubCliResult` | Runs `gh <args>` (the words after `gh`, as a list). The argv must match one of your listed commands whole: the endpoint's shape, and every flag and value the catalog holds for it (each `--jq` filter is one of the catalog's own, `--input` is only `-`, a `-F` value never starts with `@`). `input_text` is stdin for a command that reads `--input -`, required there and refused elsewhere, at most 1 MiB. A `--hostname`, or `pin_host` for an argv without one, must be `github.com` or a GitHub Enterprise host the operator listed in `dashboard.github_hosts`; with neither, the call goes to `github.com`. `timeout` is cut to 600 seconds. Never raises: `refused` is `"not_declared"`, `"not_enabled"`, `"command_not_allowed"`, `"command_not_approved"`, `"host_not_allowed"`, `"invalid_arguments"`, or for a pull request write `"branch_prefix_missing"`, `"branch_not_owned"` or `"ownership_unverified"`, and then the command does not run; `error` is `"gh_unavailable"`, `"timeout"`, `"not_started"`, `"undecodable_output"` or `"audit_unavailable"`. Otherwise `returncode`, `stdout` and `stderr`, with every credential the Gateway recognizes replaced, and `command`, the id the argv matched. `ok` is true for exit 0 |
| `commands()` | `tuple[str, ...]` | The ids you may run now: listed, approved, and the app enabled. Blocking |

**Your own pull requests.** Three commands write a pull request and run only on your
app's own: `POST repos/{owner}/{repo}/pulls` (open one; `draft` is allowed),
`GRAPHQL mutation markPullRequestReadyForReview` and
`POST repos/{owner}/{repo}/pulls/{number}/requested_reviewers`. Your manifest names the
branches you own with one more `permissions.githubCli` entry, `branches <prefix>*` (for
example `branches factory/*`: one to four lowercase segments of letters, digits, `_` and
`-`, each ending in `/`, the first not `refs`, `heads` or `tags`). The owner sees it at the trust prompt with the commands, and an
update that adds or changes it waits for the owner's approval like a command. The Gateway
checks every call itself:

- With no approved prefix, the three refuse with `refused` `"branch_prefix_missing"`.
- An open's JSON body must name a `head` branch under the prefix in the same repository
  (no `owner:branch` form) and a `base` branch outside it, both short names (never
  `refs/heads/...`), carry only `title`, `body`, `head`, `base`, `draft` and
  `maintainer_can_modify`, and name no key twice; otherwise `"branch_not_owned"`.
- For mark ready and re-request review, the Gateway first reads the pull request itself
  and refuses with `"branch_not_owned"` unless its head branch is under the prefix and its
  head repository is the pull request's own repository, or with `"ownership_unverified"`
  when that read fails. That read is recorded under the write's command id.
- With an approved prefix, `PATCH repos/{owner}/{repo}/pulls/{number}` (edit a pull
  request) is read and refused the same way, so it reaches only your own. Without a
  prefix it is not held.

A branch is under the prefix when it starts with it exactly (case counts) and is a plain
ref name after it: no `..`, no empty or `.`-led segment, no `.lock` end. `commands()` lists
the commands only, never the `branches` entry.

Every call writes a Security Event Log row under your app naming the command id, never your
arguments or input; a refusal is a denial. The Gateway uses its own trusted `gh`
(`KIROCREW_GH_BIN` overrides it), so an app-specific override variable no longer applies.
### AWS CLI (`ctx.aws_cli`)

Level 33. The AWS CLI with the person's own AWS profiles, run by the Gateway, for an app
whose routes run in the Gateway. Declare each operation you run in
[`permissions.awsCli`](manifest-reference.md) (for example
`["sts get-caller-identity", "s3api list-objects-v2", "s3api put-object"]`); the trust
prompt and the CLI's install summary list them, and `ctx.aws_cli` is `None` without one.
Every call checks the declaration (that call's own operation) and the owner's enable again.

```python
async def list_drive(request, ctx):
    aws = getattr(ctx, "aws_cli", None)
    if aws is None:
        return web.json_response({"error": "unavailable"}, status=503)
    ticket = await aws.authorize("s3", profile=profile, region=region)
    if ticket is None:  # the person has not confirmed S3 for this account
        return web.json_response({"code": "aws_consent_required"}, status=409)
    out = await asyncio.to_thread(
        aws.checked,
        ["s3api", "list-objects-v2", "--bucket", bucket, "--output", "json",
         "--expected-bucket-owner", ticket.account],
        profile,
        action="s3:ListBucket",
        consent=ticket,
    )
    return web.json_response(json.loads(out))
```

| Member | Description |
|---|---|
| `run(args, profile, timeout=30, *, region="", staging=None, consent=None)` | Runs `aws <args>` and answers `(returncode, stdout, stderr)`, both redacted (an `s3 presign` answer, the share link itself, is handed over whole). Blocking: call it through `asyncio.to_thread`. *args* is one declared operation with only that operation's own flags (`aws_cli_operations.OPERATION_FLAGS`), each given once, and no value may begin with `-`; never pass `--profile`, `--region` or any other global option: the Gateway appends *profile* (`""` for the CLI's default chain) and *region* (`""` for the profile's own), and a paid call runs in its ticket's region. An operation whose flags include `--expected-bucket-owner` must pass it as the ticket's `account` (and `copy-object` its `--expected-source-bucket-owner` too), so S3 refuses a bucket name another account now holds. A local file (`--body`, `get-object`'s output file) must be inside *staging*; the Gateway opens an upload body itself |
| `checked(args, profile, *, action, timeout=30, region="", staging=None, consent=None)` | `run`, answering the stdout and raising `AWSError` for a non-zero exit, with the CLI's error redacted and trimmed and an IAM hint for an authorization error |
| `with staging(prefix="aws-") as folder:` | A private folder the Gateway cuts under its masked staging root, removed when the block ends. Pass it as `staging=folder`; it is the only folder the CLI is shown, and every other folder under that root stays hidden |
| `await authorize(service, *, profile, region)` | A `ConsentTicket` for `"s3"` or `"ce"`, or `None` when the person has not confirmed that service for that account and region (the refusal is logged). Pass it as `consent=` to every `s3`, `s3api` and `ce` call; it lasts 15 minutes, a changed or withdrawn confirmation voids it at once, and before each such call the Gateway checks the account again (one free STS call), refusing and withdrawing the confirmation if the profile now bills another account |
| `await probe_identity(profile, region, *, refresh=False)` | Which account the profile resolves to (the free `sts:GetCallerIdentity` probe), as the consent cards show it; needs `sts get-caller-identity` declared |
| `harden_bucket(bucket)` | Level 51. Locks down a bucket your `s3api create-bucket` call through this `ctx.aws_cli` made in the last five minutes, once (a create of a name that already had a bucket does not count: the Gateway checks the name is free right before the create): the Gateway turns versioning on, then sets the public access block (all four settings), ownership controls (ACLs off) and default encryption, and last tags it `kirocrew:managed=true` and `kirocrew:drive=default`. You pass the bucket name and nothing else; every setting is the Gateway's, and it runs under the create's profile, region and consent ticket. Answers the steps run, each named by its IAM action. Blocking: call it through `asyncio.to_thread`. The bucket-setting commands themselves stay refused by `run` |
| `AWSError`, `Refused`, `HardeningFailed` | The engine's error type, `AwsCliRefused` (its `reason` is the refusal code), and the `AWSError` that `harden_bucket` raises when a step fails: its `step` names the step, `completed` the steps before it, and no step after it ran |

A refusal raises `AwsCliRefused` before anything runs: `not_declared`, `not_approved` (an
update added the operation and the owner has not approved it yet), `not_enabled`,
`operation_not_allowed`, `option_not_allowed`, `file_not_allowed`, `region_mismatch`,
`bucket_owner_required`, `account_changed`, `account_unverified`, `invalid_args`, `invalid_profile`,
`invalid_region`, `consent_required`, `consent_changed`, `staging_not_owned`,
`staging_shadowed`, `invalid_prefix` or, from `harden_bucket`, `not_just_created` (a
bucket this `ctx.aws_cli` did not just create new, or one it already hardened). Every call
writes one Security Event Log row under your app, a refusal as a denial, and
`harden_bucket` one per step. The person's confirmation itself is recorded only on the
Gateway's own consent card; an app cannot write it.

```python
def create_and_harden(aws, profile, region, ticket):
    bucket = f"my-app-{secrets.token_hex(6)}"
    create = ["s3api", "create-bucket", "--bucket", bucket]
    if region != "us-east-1":
        create += ["--create-bucket-configuration", f"LocationConstraint={region}"]
    aws.checked(create, profile, action="s3:CreateBucket", consent=ticket)
    if getattr(aws, "harden_bucket", None) is None:  # a host below level 51
        raise RuntimeError("this host cannot harden the bucket")
    aws.harden_bucket(bucket)  # raises aws.HardeningFailed naming the step that failed
    return bucket
```

### Workflows (`ctx.workflows`)

Level 35. Your app runs the Dynamic Workflows it ships, as itself. Put each script at
`workflows/<id>.py` beside your `app.json` and list the ids in
[`permissions.workflows`](manifest-reference.md); the Gateway reads the script from your
app's folder, so a source your code builds at run time cannot be started. The trust prompt
and the CLI's install summary list the ids, an update that adds one waits for the owner's
approval on your app's page, and `ctx.workflows` is `None` when you list none. Every start
checks the declaration, the owner's approval and the owner's enable again, so an id the
owner approves later runs with no restart.

```python
async def start(ctx, campaign):
    workflows = getattr(ctx, "workflows", None)
    if workflows is None:
        raise RuntimeError("this host cannot run the app's workflows")  # older host
    run = await workflows.run("research", args={"question": campaign.question}, name=campaign.key)
    if run.refused:
        raise RuntimeError(run.error or run.refused)
    return run.run_id
```

A run goes through the Gateway's workflow service as any run does: the engine's checks and
ceilings, Shared Crew admission (charged to your app), the task queue and the audit. Its
agents' tool calls are judged under your app's limits, and its agents get none of the
Gateway's own tools (memory, skills, sessions, crons, sub-agents, other runs), so nothing a
step starts runs outside your app's limits. A run has no chat to report to: read its state
with `status` or `result`.

| Method | Returns | Description |
|---|---|---|
| `await run(workflow, *, args=None, name="")` | `AppWorkflowRun` | Starts the script `workflows/<workflow>.py` as a background run. `args` is the script's `ctx.args`, a JSON object of at most 256 KiB; `name` names the run (its `META["name"]` when empty), at most 200 printable characters. Answers `run_id`. Never raises: `refused` is `"invalid_arguments"`, `"not_declared"`, `"not_enabled"`, `"not_approved"`, `"workflow_unavailable"` (no readable script at that path), `"service_unavailable"`, `"admission_refused"` (`error` names the reason) or `"start_failed"` (`error` says why, for example the script's validation errors), and then nothing runs |
| `await status(run_id)` | `AppWorkflowRun` | `snapshot` is the run as the Workflows page lists it: status, phase, last log line and error, without its events |
| `await result(run_id)` | `AppWorkflowRun` | `snapshot` is the whole run: its events and, once it finished, its `result` |
| `await cancel(run_id)` | `AppWorkflowRun` | Cancels the run; `cancelled` is whether a running run stopped |
| `await workflows()` | `tuple[str, ...]` | The ids you may run now: listed, approved, and the app enabled |

`status`, `result` and `cancel` answer only for a run your app started: another app's run
and a person's run (a rerun the person started from one of yours included) are refused as
`"not_own_run"`, a run whose owner cannot be read as
`"ownership_unknown"` and an unknown id as `"run_not_found"`. Every snapshot is a copy with
credentials removed. Every refusal writes a Security Event Log row under your app; a start
and a cancel write one naming the run, never your `args`.

### Bots of your own (`ctx.members`)

Level 36. Bots your app adds to the person's crew, gives work and removes: a standing team
your app keeps, each an ordinary Bot made as the dashboard makes one, with its own memory and
workspace, chatting on the same conductor every Bot uses. Declare
[`permissions.members`](manifest-reference.md) as `true`; the trust prompt and the CLI's
install summary show it, and `ctx.members` is `None` without it. An install approves it; an
update of your app that newly declares it gets nothing until the owner approves it on your
app's page. Every call checks the declaration, that approval and the owner's enable again.

A turn you run (`run`) is the Bot's work, so it runs on the Bot's worker, the agent its
scheduled turns run on, with the Bot's own tools, limits and memory. It runs on a session of
your app's own for that Bot, never the thread the person chats with it in, starting fresh
for each turn and ending when the turn ends; turns for one Bot run one at a time. That
session cannot start other work: it has no session control, sub-agent, task, workflow,
monitor, webhook or scheduling tool, so do the work in the turn. Each tool call is judged
under your app, the Bot's name and the agent it runs, the strictest answer holding, and a
call nothing approves asks the person. From level 118, a call on your App's own
`turns.unattended` list ([`permissions.crewApi`](manifest-reference.md), the tools the
owner approved at install) runs without asking once the owner approved it for work you give
your own Bots, which an install shows and approves and an App installed earlier waits for on
its page. It runs with the same checks a Crew API turn of
your App's grant uses: the owner turning your App off, pausing or revoking its Crew API
access stops it on the next call. Your text is the whole prompt, so
put the Bot's role in it. A Bot whose worker runs on a harness that cannot hold those tools
off runs no turn (`harness_unsupported`).

From level 63, `create(..., agent="<your agent's name>")` makes the Bot on one of your own
agents, by the `name` its spec in `agents/` declares: the Bot is made as above and then
given that agent's abilities the way a person gives a Bot another agent's abilities in its
editor (Add abilities). Its servers, skills and resources join the Bot's own file and its
prompt fills the Bot's directions, which its worker appends to its own; its limits join the
Bot's, and its `hooks`, `permissions` and `toolsSettings` apply to the Bot's worker only,
never its chat. So `run` turns on that Bot run with your agent's servers and directions,
and your text can carry only the task. Your agent's `tools` list is read only for the MCP
servers it selects: the Bot's worker keeps its own built-in tools, so an agent that lists
fewer built-in tools does not narrow the Bot. Any agent but your own is `not_own_agent`, and no Bot is
made. An add the Bot's worker cannot carry exactly, one on a harness that applies none of
those fields, and one that would grant anything (an approval the Bot does not already
hold, in `allowedTools`, a server's `autoApprove` or a `permissions` allow, even on a tool
the Bot already has, or a tool setting that lets a tool run unasked) are `agent_uncarried`,
and the Bot made for it is deleted again. A create cut off by a cancellation finishes
first: you get a whole Bot on your agent or none. Read `ctx.sdk_level` first: an older host has no `agent` keyword.

```python
async def ensure_scout(ctx, known_id: str | None) -> str:
    members = getattr(ctx, "members", None)
    if members is None:
        raise RuntimeError("this host cannot make Bots for the app")  # older host
    if known_id and any(m.member_id == known_id for m in await members.list()):
        return known_id
    scout = await members.create("Scout", description="Finds work")
    return scout.member_id


async def scout_once(ctx, scout_id: str) -> str:
    return await ctx.members.run(
        scout_id, "You are the Scout. List three concrete fixes in this repo.", timeout_secs=900
    )
```

| Method | Returns | Description |
|---|---|---|
| `await list()` | `tuple[AppMember, ...]` | Your app's own Bots still in the crew, in roster order: `member_id` (the Bot's immutable identity), `name` (its key, which the person may rename), `display_name`, `description`. A Bot the person deleted is left out |
| `await create(name, *, description="", agent="")` | `AppMember` | Creates a Bot of your own, as the dashboard's create makes one: its own agent file, a private memory store and workspace. *name* follows the rules of that create: no credential-shaped text, no line breaks, tabs or edge whitespace; a name that is not a plain id becomes the label of an id derived from it. A name another Bot already has or shows is refused, and that Bot is never changed. `description` follows the rule every Bot description follows: at most 4,000 characters, never credential-shaped, control characters dropped. `agent` (level 63) names one of your own agents whose abilities the new Bot is given |
| `await run(member_id, text, *, timeout_secs=None, cancel_ack_secs=5.0)` | `MemberTurnReply` (a `str`) | Runs one turn of your own Bot *member_id* on *text* and returns its reply, on the Bot's worker model and reasoning effort (else its own). From level 104 the reply is a `str` that also carries `response_id` (the turn's id, carried in the `allowed` Security Event Log row written as the turn opens) and `usage` (the Crew API `Usage` object, holding only what the engine reported: `input_tokens` with the prompt tokens read from or written to the engine's cache, `output_tokens` and `total_tokens` when it counted tokens, `credits` when it bills in credits, and `cost_usd`, not part of the Crew API object, when it reported a dollar cost; `None` when it reported none of them). Read `ctx.sdk_level` first: an older host returns a plain `str`. Past *timeout_secs* the turn is cancelled and `asyncio.TimeoutError` raised. The turn also raises what a `ctx.turns` turn raises for its own refusals: `AgentTurnRefused` (the person's spawn settings refuse it) and `TurnRefused` (Crew is too busy) |
| `await retire(member_id)` | `bool` | Deletes your own Bot *member_id* as the dashboard's delete does: its thread sessions and a turn of yours in flight end, and its memory store is kept. `True` once deleted, `False` when the person already deleted it. A Bot renamed by the person is still found by its id |

Every refusal raises `AppMemberRefused` (a `PermissionError`) with a `code`, and writes a
Security Event Log row under your app: `not_declared`, `not_approved` (an update added the
grant and the owner has not approved it yet), `not_enabled`, `reserved_name` (your app is
named like a source the Gateway writes on a person's Bot, such as `kirocrew`), and
`roster_unreadable` (nothing can be read safely, so nothing is done), `invalid_name`,
`name_taken`, `name_is_an_agent` (the name is an agent's: one in the person's agents folder,
the Bot template's, or the conductor's or worker's), `invalid_description`,
`too_many_members` (64 Bots at a time), `invalid_member`, `invalid_text`,
`harness_unsupported`, `not_own_agent` and `agent_uncarried` (level 63, above),
`member_unavailable` (the Bot has no private store, or its file is gone), `session_not_member` (the turn's session is not the Bot's worker), `not_owned` (any Bot but your own:
a person's, another app's, or a Bot no longer yours), `member_changed` (it was re-made under
its name while you retired it), `member_is_default` and `write_failed`. A Bot is yours while
its roster record names your app as its source, so keep the `member_id`s you get back. An
uninstall leaves your Bots in the crew under your app's name, and a reinstall of your app
finds them again.

### Profile registry (`ctx.aws_profiles`)

Level 39. The person's deploy profile registry, the list of AWS profiles they work with
(names, regions, the account each last resolved to, and the default; never a key), read and
edited by the Gateway. Declare `"awsProfiles.read"` and, to edit, `"awsProfiles.edit"` in
[`permissions.hostData`](manifest-reference.md); `ctx.aws_profiles` is `None` without either.
Every member is blocking: call it through `asyncio.to_thread`.

| Member | Description |
|---|---|
| `registry()` | The registry as the trust prompt names it: `{"profiles": [{"name", "region", "account"}], "default"}`, `account` being the AWS account id the profile was last verified against; a stored note is not handed over, and an unreadable file reads as empty. Needs `awsProfiles.read` |
| `resolve(name="")` | `(name, region)` of a registered profile, the default's for `""`, or `None`. Needs `awsProfiles.read` |
| `discover()` | The profile names `aws configure list-profiles` reports (never a file read), or `None` when the Gateway cannot ask (AWS CLI v1, Windows). Needs `awsProfiles.read` |
| `drive_policy()` | The drive-tier IAM policy JSON the person pastes into their account. Needs `awsProfiles.read`. To ask whether the Gateway's `aws` is AWS CLI v1, run `--version` through [`ctx.aws_cli`](#aws-cli-ctxaws_cli) |
| `add(names, regions=None)` | Registers each name, with its region from *regions* (`""` for the default region), inside the registry's lock, and answers `{"added", "skipped"}`. Each name must be one the AWS CLI reports on this machine; a registered name, or one past 50 entries, is skipped. Needs `awsProfiles.edit` |
| `remove(names)` | Drops each name, inside the registry's lock, after withdrawing every paid-service confirmation that names it, and answers `{"removed", "skipped", "consentWithdrawn"}`. `~/.aws` is never touched. Needs `awsProfiles.edit` |

A refusal raises `HostDataRefused` (`reason`) having read or written nothing:
`not_declared`, `not_approved` (an update added the entry and the owner has not approved
it yet), `not_enabled`, `invalid_names`, `invalid_region`, `unknown_profile`,
`profiles_unavailable`, `registry_unreadable`, `registry_unwritable` or
`consent_unwritable`. Every call writes one Security Event Log row under your app, naming a
count and never a profile name.

### Artifact library (`ctx.artifact_library`)

Level 39. The person's whole artifact library, every artifact in it and not only ones your
app made, listed and read, never written; the trust prompt tells the person so. Declare
`"artifacts.read"` in [`permissions.hostData`](manifest-reference.md); `ctx.artifact_library`
is `None` without it. Every read goes through a pinned, no-follow open of the store's own
files, and only the current version is read. Blocking: call it through `asyncio.to_thread`.

| Member | Description |
|---|---|
| `list()` | Every artifact's record (`slug`, `name`, `kind`, `version`, `description`, `tags`, `createdAt`, `updatedAt`), newest first, without content |
| `read(slug)` | One record with its current `content` (for a file-backed artifact, its live source file when that read is allowed, else the stored snapshot with `sourceMissing: true`); an image's binary asset is not read |
| `is_slug(slug)` | Whether *slug* has a shape the store could have produced; reads nothing |
| `NotFound`, `Invalid` | The store's `ArtifactNotFoundError` and `ArtifactValidationError`, which `read` raises for a missing artifact and a malformed slug |

A refusal raises `HostDataRefused`: `not_declared`, `not_approved`, `not_enabled`,
`link_refused` (a link or junction at the slug) or `unreadable`. Every call writes one
Security Event Log row under your app, a read of a missing artifact included. The content
is the person's own, handed over as the store holds it, so scan it yourself before it
leaves the machine.

### Host exports (`ctx.host_exports`)

Level 41. Redacted copies of the person's data, made by the Gateway and written into your
app's own `exports` folder under `ctx.data_dir`. Declare `"export.snapshot"`,
`"export.sessions"`, for kiro-cli's conversations `"export.conversations"` and, from level
67, for the pictures shared in chat `"export.sessions.attachments"` in
[`permissions.hostData`](manifest-reference.md); `ctx.host_exports` is `None` without one.
You name no path: the Gateway builds each archive in its own masked staging folder, redacts
it with the same credential pass every text your app is handed goes through (a credential
policy the person runs is applied too), and creates the file in `exports/` itself. Every member is blocking and can take minutes:
call it through `asyncio.to_thread`.

| Member | Description |
|---|---|
| `snapshot()` | A redacted data-home snapshot (`kirocrew snapshot` without any app's data folder, then the snapshot format's own egress redaction, always). Answers `{"name", "path", "size", "sha256", "redactions", "leftOut", "leftOutNames"}`. A file that cannot be read, or cannot be shown free of credentials, such as a picture, is left out. `leftOut` counts their paths, and `leftOutNames` holds the first 200. A folder that cannot be read is one path and stands for everything in it, so `leftOut` is not a number of files. When it is not 0 the backup is not complete: say so, with the paths (a host before 0.19.0 refuses the whole export instead). A Replace from such a copy stops while the home still has a file at one of those paths in a folder that it clears, because it would remove it. Needs `export.snapshot` |
| `sessions(cli=False, conversations=False, attachments=False)` | A redacted sessions archive: `crew/` (the Gateway's chat transcripts), `cli/` with *cli* (kiro-cli's session files) and `conversations/` with *conversations* (kiro-cli's conversation tables, which needs `export.conversations`). Every file is redacted; a link, a hard link, a file that is not UTF-8 text (text in another encoding such as UTF-16 included, even without a byte order mark) or past 64 MiB (when looked at or when read), and a folder that cannot be opened or listed are left out and counted in `leftOut`. A chat's pictures folder (`crew/<session>.attachments/`) is never read as text: without *attachments* every file in it is left out and counted. With *attachments* (level 67, which needs `export.sessions.attachments`) a picture that opens as a PNG, JPEG, GIF, WebP or BMP image is carried byte for byte and its image data is **not redacted** (one whose bytes also read as UTF-8 text goes only when redaction would change nothing in it, and is left out otherwise, so no picture arrives cut short), a file among them that reads as UTF-8 text (such as an SVG) is redacted like a transcript, and anything else (text in another encoding such as UTF-16, or bytes of no image format) is left out and counted; all of this only for a session whose transcript this archive carries and whose chat is not incognito or temporary, only the folder's own picture files (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.bmp`, `.svg`), and each at most 25 MiB with 4 GiB in all; a link, a hard link, a subfolder, another file type and a picture past either bound are left out and counted. Answers `{"name", "path", "size", "sha256", "files", "leftOut", "attachments", "conversationRows", "conversationsSkipped"}`, where `attachments` counts the pictures carried. Needs `export.sessions` |

A refusal raises `HostDataRefused` having written nothing: `not_declared`, `not_approved`,
`not_enabled`, `snapshot_failed` (the snapshot build failed; on Windows it always does, since
it will not stage without descriptor-relative opens), `redaction_failed` (a database
the snapshot exists to carry cannot be shown free of credentials, or a file or folder name holds
one; its message names them, with the credential masked, and nothing else), `unsupported_platform` (the sessions walk needs descriptor-relative opens, which
Windows does not have), `build_failed` (the sessions archive could not be built),
`nothing_to_export` or `write_failed`. `conversationsSkipped` is not a refusal: it names why the conversation tables
were not carried (`store_absent`, `store_relocated_outside_fence`, `store_rejected_link`,
`store_unreadable`, `no_conversation_table`, `credential_audit_unavailable` and the like) so
you can record it. `store_rejected_link` means the store's path holds a link the Gateway
does not follow: one below the home, a home link that leads nowhere or links to itself or, on Windows, any link. Every call writes one Security Event Log row under your app. Delete an
export once you have used it; the Gateway does not.

### Data home (`ctx.data_home`)

Level 26. The absolute path of the Gateway's data home (`~/.kiro/crew`, or the
`KIROCREW_HOME` it runs under), the folder your `ctx.data_dir` sits in: the in-process
spelling of the `KIROCREW_HOME` a spawned backend gets. Reading it creates nothing and
grants nothing. On a host without it, `getattr(ctx, "data_home", None)` is `None`.

### Sealed record (`ctx.sealed_record`)

Level 54. One JSON record of your app's own that no agent can write: the Gateway keeps it
in a folder of the data home that every sandbox mounts read-only, your backend's own
included, and only the Gateway process writes it. Use it for a fact your app's own
security decision rests on, such as which folder the owner registered before your app
runs code from it outside the sandbox. Anything in `ctx.data_dir` can be rewritten by a
sandboxed process, so it is no place for such a fact. It needs no permission: it is your
app's own record, and only your in-process hooks, which already run in the Gateway, can
write it.

```python
import asyncio

async def registered_folder(ctx) -> str | None:
    record = getattr(ctx, "sealed_record", None)
    if record is None:
        return None  # an older host: nothing is registered
    try:
        data = await asyncio.to_thread(record.read)
    except OSError:  # SealedRecordUnreadable, an OSError: trust nothing
        return None
    folder = (data or {}).get("folder")
    return folder if isinstance(folder, str) else None

async def register_folder(ctx, folder: str) -> None:
    await asyncio.to_thread(ctx.sealed_record.write, {"folder": folder})
```

- `ctx.sealed_record.read()` returns the record as a `dict`, or `None` when your app has
  none. It raises `SealedRecordUnreadable` (an `OSError`, from the backend SDK) when the
  record exists and cannot be read as one: a link, a hard-linked or non-regular file,
  more than 64 KiB, not a JSON object, or any error reading it. Treat that as "trust
  nothing", never as "no record yet".
- `ctx.sealed_record.write(record)` replaces the whole record with `record`, a `dict`
  whose JSON is at most 64 KiB (NaN and infinities are refused). It raises `TypeError`
  or `ValueError` for a refused record before anything is written, and `OSError` when the
  record did not land. The new record is written to a temporary file and renamed into
  place, in a folder opened without following a link, so a reader never sees half of
  it and a link at the folder refuses the write.
- Every write leaves one row in the Security Event Log under `<your-app>.sealed_record.write`:
  `allowed`, written before the record is published (a write whose row cannot be recorded
  is not published), `denied` for a refused record, or `failed`.
- Both block on the disk: call them through `asyncio.to_thread`.
- Your app has exactly one record, named after the app. The seam names no other app's
  record and has no delete: the record outlives an uninstall, so a reinstall reads it
  again.

A spawned backend reads the same record with the
[backend SDK](#backend-sdk-kiro_crewappsbackend_sdk)'s `read_sealed_record()`, and cannot
write it.

### Core seams (`ctx.seams`)

Level 66, in-process apps only. Some core features ask an app for something only the app
can answer, and some of those answers need your app's context: which AWS profile and
region an account-level paid service bills (`aws_account_policy`). Its provider
protocol is in `kiro_crew.apps.seams`. `ctx.seams.register(seam, provider)` makes your
provider the answer, so the provider can run through your context (`ctx.aws_cli`, say):

```python
class AccountPolicy:
    def __init__(self, ctx):
        self._ctx = ctx

    async def resolve_consent_target(self):
        ...  # (profile, region) your paid calls run under, or None

    async def configured_region(self, profile):
        ...

    async def is_sso_profile(self, profile):
        ...

async def on_startup(ctx):
    seams = getattr(ctx, "seams", None)
    if seams is None:
        return  # an older host: the core feature answers as with no provider
    try:
        seams.register("aws_account_policy", AccountPolicy(ctx))
    except PermissionError:
        pass  # another holder answers; yours is not used
```

- `seam` is `aws_account_policy`, the one seam core declares for a context; any other
  name, and a `None` provider, raise `ValueError`.
- It registers under your app's own name. There is no app id to pass.
- One holder per seam, never replaced: when another app holds it, or a provider your app's
  shipped copy or adopted tree registered for core holds it, the call raises
  `PermissionError` and that holder keeps answering. Registering again from your own
  context replaces your own provider, so a retried `on_startup` does not fail.
- Your provider answers while your app's code is loaded. A disable, an update or an
  uninstall removes it, and the core feature then answers as with no provider. A context
  from before that unload cannot register again: it raises `PermissionError`, and the next
  `on_startup` registers with its new context.
- Each call leaves one row in the Security Event Log under `<your-app>.seams.register`,
  `granted` or `denied`.
- It needs no permission and serves no route.

### Model list and agent roster (`ctx.model_list`, `ctx.agent_roster`)

Level 26. Coroutines that answer your own route with what the dashboard's pickers show:
`model_list(request)` is the Gateway's `GET /api/models` (the configured harness's
models, narrowed to what the signed-in account is served, `auto` first), and
`agent_roster(request)` its `GET /api/agents/catalog` (the Bots and the agent templates,
in their separate namespaces). *request* is the aiohttp request your route is answering,
handed to the Gateway's handler unchanged, query included (`?backend=` picks another
harness's list); anything else raises `TypeError`. The answer is that handler's
`web.Response`, a 503 with a `code` for a signed-out or still-starting harness included,
so return it as is:

```python
async def models(request, ctx):
    model_list = getattr(ctx, "model_list", None)
    if model_list is None:  # an older host
        return web.json_response([{"name": "auto", "description": ""}])
    return await model_list(request)
```

No model id is named by your app or by the call: the list is the one the dashboard
builds. To check the shape of an id a person picked from it before you store it, use the
backend SDK's `is_model_picker_id`. No permission gates either call.

### Plugin admission (`ctx.entry_point_admission`)

Level 26. Whether the fleet admits a separately installed package that plugs into your
app through an entry-point group of your own, before you load any of its code. Pass the
`importlib.metadata.EntryPoint` you found; the answer is an
`EntryPointAdmission(admitted, reason)` from the Gateway's plugin admission policy (its
ban list, allowlist, signature rule and capability ceiling), the same decision the
Gateway makes for its own platform plugins.

```python
for ep in importlib.metadata.entry_points(group="my-app.providers"):
    answer = await asyncio.to_thread(ctx.entry_point_admission, ep)
    if not answer.admitted:
        log.warning("skipping %s: %s", ep.name, answer.reason)
        continue
    ep.load()(registry)
```

It only reads: the policy is never created or changed by the call (the Gateway seeds
it on its first run), and the entry point is never loaded. It fails closed: with no
policy file, an unreadable one, a check that fails, or a decision the security event log
cannot record, the answer is not admitted, and so is any entry point in the Gateway's
own platform group (`kirocrew.plugins`). Every answer is recorded as
`<app>.entry_point_admission`. **Blocking**: call it through `asyncio.to_thread`. Anything
but an `EntryPoint` raises `TypeError`. No permission gates it.

### Agent MCP policy (`agent_mcp_policy.json`)

Which MCP servers each of your agents may reach, written by your backend as
`agent_mcp_policy.json` in your data directory and applied each time the Gateway writes
your agents (enable, update, start, or [`ctx.refresh_agents`](#agent-refresh-ctxrefresh_agents)):

```json
{"agents": {"my-agent": {
  "servers": {"some-server": {"autoApprove": ["read"], "disabledTools": []}},
  "neutralize": {"other-server": ["write"]},
  "neutralizeAmbient": true
}}}
```

`servers` gives the agent a server the person configured, `neutralize` declares a server
switched off for it, and `neutralizeAmbient` (level 28) switches off every server of the
person's global MCP config that `servers` does not name, so you need no list of their
servers; a list under `neutralize` is still used for its server. It never takes away a
server you grant or one your agent declares itself, and any value but `false` turns it
on. A file that is there but cannot be read, or an `agents`, entry, `servers` or
`neutralize` value, or a grant under `servers`, that is present and not an object (`null` and `[]` included), gives the
agent no server and switches off every one it could inherit; leave a key out to declare
nothing. When the person's global MCP config is there but cannot be read,
`neutralizeAmbient` cannot name the servers it covers, so the Gateway does not write that
agent: it keeps the version written last, or stays unwritten, until a later write of your
agents can read that file. A Gateway below level 28
ignores `neutralizeAmbient`, so check `ctx.sdk_level` and list the servers under
`neutralize` there.

### Skills folder (`ctx.skills_dir`)

Level 22. The absolute path of the folder your app's skills are registered in, under the
data home. Read it when your backend writes its agent's prompt at runtime and must tell
the agent where its skills are: an agent file shipped inside your app cannot name a
data-home path. Reading it creates nothing. On a host without it
(`getattr(ctx, "skills_dir", None)` is `None`), point the agent at the `skills/` folder in
your own tree instead.

### Shared embedder (`ctx.embed`)

The model the host's own memory embeds with, and the bounded pool its embedding work
runs on. Use it so your stored vectors share the host's model and width, and so your
app does not load a second copy of the model.

```python
def _index(store, text):            # runs on the embed pool, off the event loop
    vector = ctx.embed.embed_sync(text)   # None: no model can serve; use keywords
    store.save(text, vector, model=ctx.embed.model_id)

async def add_item(request, ctx):
    await ctx.embed.run(_index, store, text)
```

| Member | Returns |
|---|---|
| `available()` | `True` when the model is loaded, or can load on demand. May read model metadata, so call it off the loop. |
| `model_id` | The vector space's model id, or `""` with no backend. Store it with each vector; a different value later means old vectors are not comparable. |
| `embed_sync(text)` | A `list[float]`, or `None` when no model can serve or the embed failed. **Blocking**: call it only inside `run()` or another worker. Called on the event loop it returns `None`. |
| `await run(func, *args, **kwargs)` | `func(*args, **kwargs)`, run on the host's bounded embed pool. |
| `await embed_batch(texts, *, instruction=None)` | An `EmbedBatchResult` for up to 64 texts, embedded on the host's background memory pool, one app batch at a time. Seam level 10. |
| `embed_batch_sync(texts, *, instruction=None)` | The same, **blocking**, for a worker thread of your own; not inside `run()`, whose pool the host's chat turns wait on. Seam level 10. |

The batch members answer with an `EmbedBatchResult`:
`ready`, `vectors` (one per text, in input order), `model_id`, `dim`,
`space_signature` and `reason`. Store `space_signature` with your vectors: a model
change or a custom model gives a different signature, and vectors from different
signatures are not comparable, so re-embed. When `ready` is `False`, `vectors` is
empty and `reason` says why:

| `reason` | Meaning |
|---|---|
| `invalid_input` | `texts` is not a non-empty list of non-blank strings, or `instruction` is blank. |
| `too_many_texts` | More than 64 texts. Split the work across calls. |
| `on_event_loop` | `embed_batch_sync` was called on the event loop. Use `await embed_batch(...)`. |
| `not_ready` | No embedding is available right now: the model is downloading, loading, being swapped or absent, or the host's bulk queue is full. Fall back (keyword search) and retry later. |
| `failed` | The embed raised or returned malformed vectors. Logged once per process. |

Batch work needs no manifest permission. It runs at the shared model's bulk
priority, behind the host's memory recall and explicit memory writes and level
with its own bulk work such as consolidation (the Ollama provider
does not order by priority), and it is paced like the host's own bulk work, so a
full batch can take minutes. Each text is cut at the host's per-text limit.
`instruction` is prefixed to every text as `Instruct: <instruction>\nQuery:`, the
form the bundled instruction-tuned model expects: embed stored documents without it
and queries with it. With a custom model or an `ollama:` model, leave it out.

It never raises into your code: a missing embedding extra, a model that cannot load
and a failing embed all read as `None`, and the first failure is logged once per
process. It is always present, like `ctx.scrub`, because it adds no reach your
in-gateway code lacks. On an older host, `getattr(ctx, "embed", None)` is `None`;
fall back to `asyncio.to_thread` and keyword search.

### App lifecycle (`ctx.lifecycle`)

Your app's own on/off switch, and a way to start work that cannot race the
operator switching the app off. A plain enabled check can say yes while a disable is
between your `on_shutdown` hook and its `enabled` write, and work started then keeps
running after the hook that should have stopped it. `admit` reads the switch under
the same lock the disable holds, so either it sees the app off or your `on_shutdown`
runs after it and stops the work.

```python
async def start_run(request, ctx):
    admission = await ctx.lifecycle.admit(lambda: runner.stop_seq())
    if not admission.admitted:
        code = "busy" if admission.timed_out else "app_disabled"
        return web.json_response({"code": code}, status=409 if admission.timed_out else 403)
    runner.start(admitted_at=admission.value)
```

| Member | Returns |
|---|---|
| `is_enabled()` | `True` when this app is installed and switched on. A **blocking** file read: call it through `asyncio.to_thread` from the event loop. No install record reads as `False`. |
| `host_exec_granted()` | Level 26. `True` while the owner's enable of this app stands, read from the marker only the Gateway writes (on the owner's enable or registration, removed on every disable and on uninstall), in a folder the sandbox seals, so code inside the sandbox cannot forge it the way it can rewrite the install record `is_enabled` reads. Check it before host-side work the owner must have switched on. **Blocking** (a stat): call it through `asyncio.to_thread`. A missing marker and any error read as `False`. |
| `await admit(check=None, *, timeout=10.0)` | An `Admission(admitted, value, timed_out)`. Under this app's lifecycle lock it reads the switch and, when the app is on, runs `check()` on a worker thread; `value` is what `check` returned. An exception `check` raises propagates. |
| `await request_host_exec_grant(request, *, text, purpose, wait_secs=20)` | Level 74. For an install that turned your app on before the grant existed (`is_enabled()` says yes, `host_exec_granted()` says no): asks the owner on one dashboard card, shown in the tab of the request's `X-Session-Key` session, and writes the grant only on the owner's own Allow. `text` is the card's question and `purpose` its detail line, each a non-empty string of at most 2,000 characters (`TypeError` or `ValueError` otherwise); the Gateway writes the title and adds to the detail line a sentence telling the owner to reject if they never turned your app on. Returns `"granted"` when the grant stands now, `"asked"` when the owner has not answered within `wait_secs` (at most 30; the card stays open, so ask the caller to try again), or `""` when nobody is asked or the owner did not allow it. Pass the aiohttp request your in-process route is answering. |

It answers for your app only: the name comes from the context, and no member takes
one. `admit` never hands you the lock. `timeout` (seconds, at most 30; anything
else falls back to 10) covers both the wait for the lock and the check. Past it you
get `Admission(False, timed_out=True)`, the lock is released, and a check still
running finishes on its own with its answer discarded. So keep `check` to a short
read: it runs while the operator's disable, update or uninstall of your app waits.
Do not call `admit` from your `on_shutdown` hook: the disable holds the lock around
that hook, so the call only waits out its timeout. Awaited on the gateway's event
loop only. It needs no permission and is present on every context the gateway
builds; on an older host `getattr(ctx, "lifecycle", None)` is `None` and
`ctx.sdk_level` is below 2.

`request_host_exec_grant` asks only for your own app, and only while your app is on and
the operator's policy lets it run. One card per app is open at a time: a second call
while it is open waits on the same card. An answer that is not the owner's own (a
teammate's, an app token's, a Trust or YOLO sweep, a channel button) writes nothing.
The owner's Reject is remembered until the Gateway restarts, so later calls answer `""`
without a new card; turning the app off and on in the App Store still records the grant.
Every decision is a Security Event Log row under `<your-app>.host_exec_grant`. Check
`getattr(ctx.lifecycle, "request_host_exec_grant", None)` before calling it on an older
host.

### Agent turns (`ctx.turns`)

Present when the manifest declares `permissions.agentTurns` and `None` otherwise.
A host below seam level 2 has no `turns` attribute at all, so read it with
`getattr(ctx, "turns", None)`. It runs turns of agents on sessions your app
owns, through the host's session manager, tool gate and fair admission:

```python
await ctx.turns.run(f"{ctx.name}-notes-{meeting_id}", batch, agent="my-app-note-taker")
line = await ctx.turns.run_oneshot(prompt, label="translate")
```

| Call | Returns | What it does |
|------|---------|--------------|
| `run(key, text, *, agent="", timeout_secs=None, cancel_ack_secs=5.0)` | reply text | Send *text* to the session *key*, created on first use as *agent*, one of your app's own agents, and kept for the next call. Past `timeout_secs` the turn is cancelled (the session is reset if the agent does not acknowledge within `cancel_ack_secs`) and `asyncio.TimeoutError` is raised; the budget starts after the session is acquired |
| `run_oneshot(prompt, *, label="oneshot", on_behalf_of=None)` | reply text | One call on a throwaway `<app>-<label>-<hex>` session running the tool-less `kirocrew-lite` agent, destroyed afterwards. `label` is 1-32 of `a-z 0-9 _ -`, starting with a letter or digit. `on_behalf_of` (level 26) is the aiohttp request your route is answering, for a call a person's click waits on: the turn is then charged to the person who made that request, and its session starts at the priority the dashboard gives that request (ahead of background work for the owner's own request, never for an app token). Anything else raises `TypeError`; an older host raises `TypeError` for the keyword. *prompt* is sent as text only: a picture path in it reaches the model as its path |
| `has_session(key)` | bool | Whether a live session exists for *key* |

A key is `<app>-<id>`, where *id* is 1 to 400 of `A-Z a-z 0-9 . _ -`; any other key
raises `ValueError` before anything runs. A key's conversation belongs to the app that
opened it: `run`, and every pooled task, on a key whose saved conversation another app
opened raises `AgentTurnRefused` (an app named `review` can spell `review-followup-x`, a key of an app
named `review-followup`, but cannot resume it). A conversation saved before the host
recorded this is yours only when your app is the longest installed app name the key
starts with. You choose neither the identity nor the
approval: every tool `run` asks for is decided by the host's tool gate with your
app's name, so the operator's profile for your app applies, and a call the gate
neither denies nor grants goes to the owner's approval prompt, as a cron job's
does (Slack DM and dashboard, denied after the short unattended window when
nobody answers). When the owner runs the gateway in the `auto` approval mode
(Settings, `agent.approval_mode`), that call runs without a prompt, as a channel
chat's does, unless a host policy denies `trust`. Before all of that,
on a backend where the host runs the agent spec's own `hooks` (KAS, goose, opencode,
strands), the running agent's `preToolUse` hooks (on KAS also the owner's own
`preToolUse` hook files) are asked first: one that exits 2 refuses the call, and an
agent spec the host cannot read refuses every call.
`run_oneshot` rejects every tool. `run` runs only your app's own agents, the ones
your manifest's `agents` list ships (named by the `name` in each agent file), as
`ctx.spawn` does: any other agent, a person's Bot, another app's agent or the host's
default agent (what `agent=""` names), raises `AgentTurnRefused` (a `PermissionError`)
before any session opens. `run_oneshot` runs the host's tool-less `kirocrew-lite`,
which you do not name. The operator's `capabilities.spawn` row for your app bounds
which agents you may run, as it does for `ctx.spawn`: when spawning is off for your
app, or the agent (for `run_oneshot`, `kirocrew-lite`) is outside its `agents` scope,
the call raises `AgentTurnRefused` the same way. A session starts as the agent that
was checked, by name, and never as a Bot that shares that name. A session keeps the
agent it started as: a `run` on a key whose session runs another agent than the one you
pass now (for `agent=""`, today's default) raises `AgentTurnRefused` and leaves that
session as it is, so call each agent on keys of its own. The tool gate judges each tool
call by the agent the session runs.
`run` and every pooled task run your agent's registered spec, read by its path, on
the KAS or Kiro backend only: on Kiro the turn runs your agent's launch copy from an
empty directory, on KAS it runs the spec as you wrote it, `skill://` resources
included, so an agent file in the session's directory (its `.kiro/agents`) never
stands in for yours; any other backend raises `AgentTurnRefused`.
Every turn is admitted as Crew
automation; a refused one raises `TurnRefused` and never runs. No session manager (a bare test host) raises
`RuntimeError`.
The reply `run`, `run_oneshot` and a pooled task return has every credential the host recognises,
inside a link too, replaced by a `[REDACTED: ...]` placeholder, whatever the owner's
redaction setting, so an agent that repeats a secret it read hands your app the
placeholder, never the value. Other text comes back as the model wrote it. A host that
cannot run its redactor raises instead of returning the reply.
The error a failed turn raises (`ctx.members.run` too) is a copy of the host's own: the
same type, so your `except` clauses work, with the same placeholders in its message and
text attributes; a dict, list, tuple or set is `None`, and another object is `None` as an
attribute and its masked text in the message. It has no `__cause__` or `__context__`, and
its traceback ends at the call; the
gateway log has the full error (a cancelled call's at debug level).

#### A bounded pool of tasks (`ctx.turns.pool`, level 38)

`ctx.turns.pool(max_concurrent=0)` returns your app's pool of one-session-per-task
turns; read it with `getattr(ctx.turns, "pool", None)`, since an older host has none.
Each task runs on a session of its own, `<app>-<label>-<hex>`, ended when the task
ends, and passes the same spawn ceiling, own-agent rule, tool gate and admission as
`run`, and runs your agent's registered spec as `run` does:

```python
pool = ctx.turns.pool(max_concurrent=4)
done = await pool.run(
    prompt,
    agent="reviewer",
    label="review",
    work_dir=ctx.data_dir / "runs" / run_id,
    model=settings.get("model", ""),
    effort=settings.get("effort", ""),
    on_event=lambda event: progress.note(event.title, event.step),
)
print(done.reply)
```

| Argument | What it does |
|----------|--------------|
| `max_concurrent` | How many of your app's tasks may run at once, across every pool and context of your app: at most 30, whatever you ask; `0` keeps what you last set (5 at first). A task's arguments are checked first; it then waits for a place before it asks the spawn ceiling or opens a session |
| `agent`, `timeout_secs`, `cancel_ack_secs` | As for `run`: `agent` is one of your app's own agents, and a person's Bot, another app's agent or the host's default raises `AgentTurnRefused` before the task's session opens |
| `label` | 1-32 of `a-z 0-9 _ -`, the middle of the session key |
| `work_dir` | The session's directory: your `ctx.data_dir` or a directory under it (a relative path is taken under it), existing, and reached through no link or junction from `ctx.data_dir` down. Anything else raises `AgentTurnRefused`. `None` keeps the session's default |
| `model` | `""` (the session's default) or a model id the person chose, in the shape every spawn surface accepts; never pick a model id yourself |
| `effort` | `""` (the default) or one of `low`, `medium`, `high`, `xhigh`, `max` |
| `on_event` | Called with a `TurnEvent(kind="tool", title, step)` for each tool the agent calls: the title through the credential redactor and cut to 200 characters, never the tool's input or output. An awaitable it returns is awaited for at most 5 seconds; an exception it raises is ignored |
| `keep_transcript` | Level 40. `True` keeps the task's transcript when it answers, and the gateway records it as your app's own turn: `PooledTurn.resume` is that record's id, for [`ctx.chat_launch.prepare`](#chat-launch-ctxchat_launch). Only a persistent Kiro CLI or KAS session is kept; anything else, or a failed record write, answers `resume=""` and never fails the task |

It returns a `PooledTurn(reply, resume, credits, turns, stopped)` (the last three from
level 43, below), `resume` being `""` unless the task kept its transcript. A malformed `label`, `model` or `effort`
raises `ValueError`, and a refused `work_dir` or agent `AgentTurnRefused`; each refusal
leaves a Security Event Log row.

#### A task's limits (level 43)

```python
done = await pool.run(
    prompt,
    agent="scout",
    work_dir=clone_dir,
    tools=["fs_read", "grep", "glob"],
    max_turns=40,
    max_credits=5.0,
)
spent += done.credits
if done.stopped:
    log.info("task stopped at its %s cap after %d steps", done.stopped, done.turns)
```

| Argument | What it does |
|----------|--------------|
| `tools` | An allowlist in your agent spec's vocabulary: a built-in (`fs_read`, or `read`, `@builtin/read`), one MCP tool (`@server/tool`) or a whole server (`@server`), never a wildcard, at most 64. It only narrows: it is intersected with the `tools` your agent's registered spec declares, a name the agent does not have is dropped, and nothing left raises `AgentTurnRefused`. A tool call off it is refused, and nobody is asked about it. Needs `agent` |
| `max_turns` | A positive int: the most tool calls the agent may make. The call past it stops the task |
| `max_credits` | A positive number: the most credits the task may be billed, every attempt of its turn counted (a retried or continued prompt's too). Kiro and KAS bill a prompt when it closes, so this stops a task there and no sooner; keep a total across tasks with `PooledTurn.credits` |

`PooledTurn.credits` is what the backend billed for the task, `turns` the tool calls the
agent made, and `stopped` is `""`, `"max_turns"` or `"max_credits"` when a cap stopped it
(the reply is what the agent had said by then). A task with an allowlist whose agent's
spec approves calls itself (`allowedTools`, a server's `autoApprove`, an allow rule under
`permissions`, a `toolsSettings` grant such as `allowedPaths` or `web_fetch.trusted`, any
`toolsSettings` key other than the ones that only narrow, or no `"includeMcpJson": false`)
raises `AgentTurnRefused`, since those calls never reach the gate that applies the
allowlist; leave them out of an agent you run this way. So does an allowlist that leaves
out a tool your agent has that runs without asking (`fs_read`, `grep`, `glob`, `code` and
the like read inside the session's folder unasked): name it in `tools`, or take it out of
the agent. Your app's own MCP server is `@<app>:<server>`. A malformed `tools`, `max_turns` or `max_credits` raises
`ValueError`. Each refusal leaves a Security Event Log row.

#### Unattended tasks (level 44)

```python
done = await pool.run(
    prompt,
    agent="engineer",
    work_dir=candidate_dir,
    tools=["fs_read", "fs_write", "grep", "glob"],
    unattended=True,
    max_turns=40,
)
```

`unattended=True` is for an app that declares `"unattended": true` under `permissions`
(shown at install; an update that adds it waits for the owner). A tool call is approved
without a prompt only when its tool is on `tools` (when given), every path it touches is
inside `work_dir` and your owner's policy does not deny it. `work_dir` is required: a
directory under `ctx.data_dir`, never `ctx.data_dir` itself, whose top holds your app's
own files the gateway reads (`agent_mcp_policy.json`). Any other call is refused and
nobody is asked: an MCP tool (its server decides what it touches), a shell command, a
web fetch or search, a tool whose files cannot be told from the call (`code` among them), a path outside
`work_dir` or through a link out of it, a call your owner's policy denies or that only a
person may approve, and a call whose task grant ended before its approval was sent. It needs `agent` and
the gateway's tool gate, and an agent whose spec approves no call itself; a task the
declaration, the owner's approval and enable, or the approval-mode policy does not back
raises `AgentTurnRefused` before its session opens. Every approval and refusal is written
to the Security Event Log, an approval before the call runs. A call that raises no
permission request would skip all of that, so the agent you run unattended may declare
only built-ins its harness asks about on every call, and no MCP tool: on KAS (the
default) `fs_read`, `grep`, `fs_write` and `execute_bash`, of which the shell is refused
unattended; on Kiro CLI, which reads and searches inside the session's folder without
asking, `fs_write` and the tools that always ask, so no reads. Anything else raises
`AgentTurnRefused` before the session opens. A `gh` command, a fetch, a script or any
other effect outside them runs from your app's own code: `gh` through
[`ctx.github_cli`](#github-cli-ctxgithub_cli), never as an agent's shell or MCP call.

### Chat launch (`ctx.chat_launch`)

Present (level 40) when your manifest declares a well-formed `permissions.chatLaunch`, and
`None` otherwise; read it with `getattr(ctx, "chat_launch", None)`. `await
ctx.chat_launch.prepare(key, resume="")` readies the chat your page's
[`createChat`](#app-sdk-hooks-dashboard-ui) is about to open, and writes nothing to any
conversation:

```python
done = await pool.run(prompt, agent="reviewer", keep_transcript=True)
...
prepared = await ctx.chat_launch.prepare(f"notes-followup-{run_id}", resume=done.resume)
# Hand prepared.key, prepared.agent, prepared.folder_id and prepared.resume to the page,
# which sends them to createChat({ slotKey, agent, folderId, resume }).
```

It checks the key as the create does (your `keyPrefix`, or your app's name with `ownKey`, slot-key form, held by no other
app), finds or makes your declared `folder` (never one in a Bot's home), and with `resume`
checks that the id names a turn the gateway recorded for your app, of one of your declared
agents, whose transcript is still on disk, and that the key holds nothing: no chat, saved
conversation or running session. It returns `PreparedLaunch(key, folder_id, agent,
resume)`, `agent` and `resume` the recorded turn's (empty without a resume). A refusal
raises `ChatLaunchRefused` (a `PermissionError` whose `code` is `not_declared`,
`prefix_shared`, `bad_key`, `key_taken`, `gateway_unavailable`, `agent_not_declared`,
`transcript_gone`, `harness_differs` (new chats run on another agent than the turn did; its
record stays), `not_recorded`, `ownership_unreadable` or `ownership_corrupt`) and
leaves a Security Event Log row. The create checks it all again and is the only step that
seeds the new chat, saved before the chat's first message can read it. A record resumes
one chat: the create that applies it uses it up, and a create that fails gives it back, so
to reopen that chat later send `createChat` with the same key and no `resume`. A session
id you or your agent name is never a resume: only the gateway's record of your own pooled
turn is.

### Chat slots (`ctx.chat_slots`)

Present when the manifest declares `permissions.chatSlots` and `None` otherwise. A
host without this seam has no `chat_slots` attribute at all, so read it with
`getattr(ctx, "chat_slots", None)`. It is a level-7 seam, and level 7 is shared by
several seams that land separately, so a host reporting level 7 can still lack it:
test for the attribute, never for the level alone. The level-24 methods (`slots`,
`status`, `set_model`, `revoke_trust`, `set_close_hooks`, `clear_close_hooks`,
`nudge_stop_reasons`), the level-30 ones (`append_log_entry`, `read_log`), the level-37
`update` on the `nudges()` view and the level-103 `set_hidden` are absent on an older host, so test for each with
`getattr(<object>, "<name>", None)`. `read_log`'s level-53 `legacy` keyword raises
`TypeError` on an older host, so ask for it only when `ctx.sdk_level` is at least 53. It opens and drives dashboard chat slots your app
owns: a visible conversation, listed under your app in the sidebar and shown by
[`ChatEmbed`](#embedded-chat), whose turns run through the host's own chat runner.
Every call takes the dashboard state the Gateway hands each route as
`request.app["state"]`:

```python
slots = ctx.chat_slots
state = request.app["state"]
key = f"{ctx.name}-{job_id}"
if slots.get(state, key) is None:
    await slots.restore(state, key, adopt_closed=True)
slot, created = await slots.open(state, key)
slot.project = project_dir
slots.set_title(state, slot, f"Job {job_id}", only_untitled=True)
slots.send(state, slot, "Start with the README.")
```

| Call | Returns | What it does |
|------|---------|--------------|
| `get(state, key)` | slot or `None` | The live slot under *key* when it is yours |
| `slots(state)` | list | Every live slot you own, in the Gateway's order (level 24). A slot whose key only starts with your prefix is not listed |
| `status(state, key)` | dict or `None` | Your live slot's state with none of its text (level 24): `running`, `admission_queued`, `queue_depth`, `stopping`, `compacting`, `pending_approval`, `needs_input`, `waiting_for_input`, `needs_full_chat`, `interrupted`, `created` and `last_activity_ts` as the sidebar row answers them, its `agent`, `workspace` and `model`, the `roles` of the rows it holds in memory (none while a restored row's rows are not read in, which `window_pending` says; a status never reads them in). Level 52 adds `model_pick_generation` (an `int` every deliberate model pick bumps, a person's in the picker and your own `set_model` alike, while the runtime respelling the pin it holds does not; `None` when the slot carries none), `model_pick_by_runtime` (`True` when the newest generation is the Gateway's own write, such as a provider switch clearing the model, which nobody picked), `model_withheld` (the backend's verdict on `model`: `True` the account cannot run it, `False` it can, `None` not known yet) and `retry_queued` (`True` while a retry of a message you sent with `on_consumed` or `on_irreversibly_consumed` waits in the slot's queue, so those callbacks are still to fire). Record the generation a `set_model` of yours left; a later one that is not the runtime's is a person's pick, so leave the model alone. Level 130 adds `sandbox_level` (the live process's wrap-reported tier: `"standard"`, `"cc"`, `"strict"`, or `"off"` for an off exit). Before launch, after exit, for a provider without this capability or when the wrap reports no tier (including a native Windows credential-mask launch), `sandbox_level` is `""`. Shared chats read their runtime's record. Status performs no IO or config reads; changing config cannot relabel a running process. `None` when no live slot under *key* is yours |
| `restore(state, key, *, adopt_closed)` | slot or `None` | Bring *key*'s saved transcript back into a cold slot (async). Pass `adopt_closed=True` for a slot whose lifecycle you own, never for a key you are creating anew. The slot is returned only when it is yours; a saved transcript another app or a person owns is never brought back. Right after a Gateway restart this call and `open` wait for a saved chat of yours that is still coming back, and raise `ValueError` when that takes too long: call again |
| `open(state, key, *, hidden=False, project=None, model=None, agent=None, workspace=None, memory_mode=None, sandbox=None)` | `(slot, created)` | Your slot under *key*, created when absent, with a restored sidebar row's rows read in off the event loop (async). A slot under *key* that is not yours, or a saved transcript under it that records another owner (where the chat has a sandbox floor, also one that names no owner), raises `ChatSlotRefused` and is left untouched. Read the key back from `slot.key`: the Gateway folds it to its session-file charset. `hidden=True` creates the slot under your app's own mode, out of the session lists, as [`permissions.hiddenSessions`](manifest-reference.md) describes; it still carries your app's name. Without that declaration, or while your app is disabled or untrusted, it raises `ChatSlotRefused` and creates nothing. An existing slot keeps the mode it has; `set_hidden` changes it. An older host's `open` takes no `hidden` and raises `TypeError`. `project` and `model` (level 21) are stamped on a new slot only, as `POST /api/chat/slots` stamps a create's: `project` passes the same check that route runs (a directory, not a sensitive path, not over the data home, no Windows share outside the Gateway's roots), and a refusal raises `ChatSlotProjectRefused` (a `ValueError` whose `code` is the route's: `not_a_directory`, `sensitive_path`, `workspace_overlaps_data_home`) and creates nothing; `model` must be a string, `""` the default. An existing slot keeps its project and model. A host below level 21 raises `TypeError` for either. `agent` and `workspace` (level 24) are stamped on a new slot only as well: `agent` is resolved as the route resolves a create's, and one that would run the session as a Bot's own raises `ChatSlotRefused` and creates nothing, as does an agent the Gateway could not check: a config that could not be loaded or read whole (`config.json` or `config.local.json` present but not valid JSON) refuses any agent you name, since its defaults cannot say the agent is not a Bot; with no `workspace`, the agent's own workspace is stamped. An existing slot keeps both. A host below level 24 raises `TypeError` for either. `memory_mode` (level 102) is stamped on a new slot only, as `POST /api/chat/slots` stamps a create's: `"persistent"` (`"normal"` is accepted for it), `"incognito"` or `"temporary"`; any other string raises `ValueError` and creates nothing, and `""` or `None` leaves the default, `persistent`. An existing slot keeps the mode it has, so the call never loosens a slot. A host below level 102 raises `TypeError`. `sandbox` (level 130) sets an immutable floor at chat creation: `"auto"`, `"standard"`, `"cc"`, `"strict"` or `"off"`. A new request must be at least the Gateway's tier; unknown and looser names raise `SandboxFloorRefused` with `unknown_sandbox` or `sandbox_looser_than_gateway`. A live slot, saved app metadata (even with no messages), or saved floor means the chat already exists. Its saved floor must cover the request; otherwise `sandbox_floor_fixed` changes no record, cache or slot. No record means no floor. Omitted sandbox (`None`) preserves ordinary behavior, and an empty string is an unknown name; legacy keys never create a record, and a key that equals a floored chat's up to letter case raises `ChatSlotRefused`. The floor is stored before slot publication in protected `vouched-executions`, outside the transcript. Failed writes raise `OSError`; corrupt or unreadable records refuse an open that asks for a floor or creates a slot, and every start. Every start restores it; a chat with a floor is never linked to another session, nor another chat to it; sub-agents snapshot the parent floor at start. A below-floor process is refused with `ChatBelowSandboxFloor` (`chat_below_sandbox_floor`) and “Open a new chat,” never restarted. A sufficient requested tier still honors the operator's unsandboxed opt-in; a floor is not proof of confinement, so an app requiring it checks the running `status.sandbox_level`. Open refuses during a delete window and rechecks ownership after awaited work. A losing birth removes only its own new record, never an older one. History-route deletion retires unowned floors off-loop; closing, archiving, compaction and vouch withdrawal retain them. No HTTP route accepts a floor. A host below level 130 raises `TypeError` |
| `set_title(state, slot, title, *, only_untitled=False)` | bool | Title the slot, redacted, push it to the sidebar and mark it for the next save. Withheld (`False`) when redaction fails |
| `set_model(state, slot, model)` | str | Point the slot's next turn at *model* (level 24); `""` once set. Between turns only: while a turn runs, a model pick is being applied, another tab on the same session is mid-turn, or a queued pick waits, nothing is written and the answer is why (`"turn running"`, `"pick pending"` or the Gateway's reason), so ask again later. Once set, the next turn resumes the conversation on the new model. A concrete pick also ends "Auto (decision model)" routing on the slot, as the dashboard's picker does. `""` is the default model; an id the slot's harness cannot run raises `ValueError`, and the "Auto (decision model)" entry raises `ChatSlotRefused`, since only the owner may arm it. A slot bound to a channel thread's session raises `ChatSlotRefused` too |
| `revoke_trust(state, slot)` | bool | Take auto-approval off the slot (level 24): its trust and that of every tab on the same session are cleared and the session asks again before its next tool call. Whether the slot held trust. It only removes: nothing is granted, no approval mode is set, and a read-only trust or a [`ctx.auto_approve`](#worker-auto-approve-ctxauto_approve) grant is left as it is. A slot bound to a channel thread's session raises `ChatSlotRefused`. Recorded in the security event log under your app when it took trust away |
| `set_hidden(state, slot, hidden)` | bool | Take your idle slot out of the session lists (`hidden=True`) or put it back (`False`) after it was opened (level 103, async), for a chat the owner watched while it worked that your page still opens by its key. `True` gives the slot your app's own mode, as `open(..., hidden=True)` does, and is taken only while [`permissions.hiddenSessions`](manifest-reference.md) holds for your app and only from a plain chat or one already in your mode; `False` makes it a plain chat. It answers `True` once switched and `False` while a turn or subagent work runs on the slot, with nothing changed, so ask again later. A slot that is not your live one or runs on a transcript that is not yours, or a member thread, raises `ChatSlotRefused`, and so does hiding a crew-bound slot, a chat in another mode, or any chat while your app may not hide; `False` makes any other chat plain. A `hidden` that is not a `bool` raises `ValueError`. Your app token reaches the same switch as `PATCH /api/chat/slots/{slot}/mode` with `{"mode": "<your app id>"}` |
| `send(state, slot, message, *, meta=None, append_user=True, user_origin=False, typed=True, on_consumed=None, on_irreversibly_consumed=None, reservation=None)` | task or `None` | Start a turn under the operator's unattended-turn cap, or queue *message* behind the running one (`None`, and the consumption callbacks are not attached). The user row a started turn adds is sent to a dashboard that has the chat open at once, not only after a reload. A turn that waited for a free slot under that cap and gave up shows the Gateway's own never-started card, localized for the reader, with nothing for you to write. `user_origin` says a person sent the text, `typed` that they typed it; both default to the cautious answer, and a queued message keeps `user_origin` only when `typed` is true. A send without `user_origin=True` is your app's own and its turn ends quietly, with no turn-done chime or completion notification; a person's send chimes. Pass the task `reserve` returned as `reservation` to start the turn in its place. A slot that did not come through `open` or `restore` and still has its rows unread raises `RuntimeError`. A `sendId` in `meta` is checked as the dashboard's own send checks it (level 21): one outside `A-Z a-z 0-9 _ -`, longer than 128, or carrying a credential is dropped, never rewritten |
| `reserve(state, slot)` | task or `None` | Mark an idle slot busy for the calling task while it validates, so other starters queue. Released when the task ends, and anything queued meanwhile is started |
| `discard_queued(slot)` | `None` | Drop queued messages, unconsumed steers, steers held for the turn's next tool call (each sender is told, as a hard stop tells it) and a pending synthesis |
| `stop_turn(state, slot)` | bool | Drop queued work, stop the running turn cooperatively (not while the session compacts), then cancel it (async). Whether a turn was running |
| `start_now(state, slot)` | dict | Start the turn Shared Crew's fair admission holds queued on your slot now, above the limit that holds it (async, level 116), as the owner's Start now button does. Answers the body `POST /api/chat/slots/{slot}/start-now` answers: `{"started": true, "forced", "start_now": {"in_use", "max"}, "work"}` (`forced: false` when fair admission admitted it first), or `{"error", "code"}` with `code` `not_queued` (nothing waits, the turn already started or is parked behind its own running turn, or admission is off), `start_now_limit` (two turns already started early host-wide, or another app's early start still runs: all apps together hold at most one), `memory_floor` or `runtime_error`. A slot that is not your live one answers `code: slot_not_found` and nothing is started. That route refuses your app token; this is the only way in |
| `archive(state, slot)` | bool | Close the slot the way a tab's close button does (async): its AutoNudge loop retired, its turn ended, its transcript saved as closed and its session torn down, by the Gateway's own close. `False` when that close did not commit; the Gateway has then put the slot back where it could. A running turn is cancelled and waited for first (level 21): one that outlives the wait, or a turn the queue started on the slot during it, keeps the slot registered and open, nothing is closed, and the answer is `False`, so retry once the turn ends. A slot-close hook your app registered runs |
| `transcript(state, key)` | list | The live slot's rows, else the saved ones when the saved transcript records your app as its owner (async). Raw: redact them (`ctx.scrub`) before you serve them |
| `append_log_entry(state, key, action, data)` | `SlotLogAppend` | Append one entry of your app's own to the crew log of your live slot *key* (async, level 30): the slot's append-only session record, kept beside its turns and out of the agent's reach. The entry's type is `app:<your app>/<action>` and it is signed with your app's name; you name only the *action*, a plain name (letters, digits, `.`, `_`, `-`) of at most 64 characters, and *data*, a JSON object. Answers from the writer's own completion of this one append, never by looking for an equal entry: `landed` with the `entry` the writer wrote (`action`, `data`, `time` in epoch milliseconds, `unit`, `seq`), or `landed=False` when the completion does not say (the writer had not started it after 5 seconds, when it is dropped and never lands, or it found no log to write to), so read before you append the same fact again. A slot that is not yours, one bound to a channel thread's session, or one whose live log belongs to another slot raises `ChatSlotRefused`, recorded in the security event log under your app. `ChatSlotLogError` names the rest in `code`: `crew_log_unavailable` (no live slot or session yet, or the crew log is off), `entry_too_large` (over one 64 KiB log line; nothing is written), `rate_limited` (your app's appends draw on one budget of 1 MiB, refilled at 16 KiB a second, each charged at least 512 bytes; `retry_after` is the seconds to wait, and the refusal is recorded too), `not_recorded` (the writer refused this append, so it is not in the log; send it again) and `crew_log_unreadable`. Every string key and value of *data* is redacted before it is written (credential- and exfiltration-URL-shaped text is replaced), and the size limit applies to the redacted entry. A bad *action* or *data*, including *data* nested deeper than 32 levels or keys that collide once redacted, raises `ValueError` |
| `read_log(state, key, *, since=None, limit=0, legacy=False)` | `SlotLogRead` | Your app's own entries in the crew log of your slot *key*, oldest first (sessions in the order each succeeded the last, not by their clock), across every session the slot ran under (async, level 30), and nothing else: not the turns, not another app's entries. *key* is yours when the live slot under it is, or, with none live, when its saved conversation records your app; any other raises `ChatSlotRefused`, recorded. Pass the `cursor` an earlier read returned as `since` to get only what landed after it; `restarted` is `True` when the entries start from the beginning instead (no cursor, or one that cannot continue in order), so drop what you folded from them. `limit` caps the entries (`0` is the most, 2,000), and a read it stopped answers `complete=False`: read again with its cursor. Fold the entries into your own record yourself; the Gateway keeps no fold of them. `ChatSlotLogError` with `crew_log_unreadable` when the slot's logs could not be listed or read. `legacy=True` (level 53) is for a former built-in whose adoption pin row names the core entry types its ledger appended before this seam (`legacyLogEntryTypes`): the read then also returns, from the same sessions and under the same ownership, the entries of those types the Gateway's own writer signed, each with its whole type in `legacy_type` (`""` on your own entries) and its `action` the part after the `/`. With no such row it reads what a read without it reads; a pin table or row that cannot be read raises `crew_log_unreadable`, recorded, rather than answering without them. A cursor from a read with another set of legacy types starts the read over. Nothing can be appended under a legacy type |
| `set_close_hooks(on_closed, on_undone)` | `None` | Be told, with the slot key, when one of your slots is closed (level 24): `on_closed` runs before a person's close of your tab, or your own `archive`, commits (for a tab closed before your app started, as you register the pair), and `on_undone` runs when a close that already told you fails after all, so take your stop back there. Either may be a coroutine function or a plain one. A hook that raises fails the close and the tab stays, so keep it to recording the stop. Only slots carrying your app's name reach them. Registering again replaces the pair; the Gateway forgets it on a restart and on uninstall, so register at startup |
| `clear_close_hooks()` | `None` | Drop the pair (level 24) |
| `track(state, task)` | `None` | Hold a follow-up task with the Gateway's background work, so shutdown cancels and awaits it |
| `nudges(state=None)` | view or `None` | The AutoNudge loops on live slots you own (`get_by_slot`, `list_all`, `remove`, `remove_on_slot`, `deactivate_and_wait`, `update`); `None` when AutoNudge is not running. Non-blocking |
| `nudges().update(loop_id, *, active, stopped_reason=None)` | loop or `None` | Pause or revive your own loop (async, level 37). `active=False` pauses it, and only while it is still running, so pausing a stopped loop changes nothing; a `stopped_reason` of your own (1 to 48 of `a-z 0-9 _`, starting with a letter) is stored as `app:<your app>:<reason>`, so read it back with that prefix, and a later stop of that loop never writes over it. `active=True` revives only a loop paused with no reason of its own (`manual`) or stopped when your app was disabled (`app_disabled`), only while your own live slot holds its key, and never resets a spent cycle cap or time budget; any other stopped loop stays stopped, so remove it and arm a new one. Answers the updated loop, or `None` when nothing was applied; a structured monitor on your slot is never changed here (`None`), use the monitor API for it. Audited under your app before it is written; a loop that is not yours raises `ChatSlotRefused`, and so does a call inside `nudge_maintenance`; a malformed call raises `ValueError`. Refusals are recorded in the security event log |
| `nudge_maintenance(state=None)` | async context manager | The same view over the AutoNudge store, serialized with startup, for recovery; it also lists loops whose slot is not live when the saved transcript records your app. A loop you pause there stays paused until you remove it or the block ends |
| `nudge_stop_reasons()` | dict | The `stopped_reason` values the Gateway writes on a loop it stopped (level 24): `stop_directive` (the session asked its own loop to stop), `session_start_failures` and `consecutive_failures` (the loop stood down after its cycles kept failing). Compare a loop's `stopped_reason` with these instead of copying the strings |
| `arm_nudge(state, slot, *, message, idle_secs, max_cycles, stop_sentinel_path="", caller="", max_runtime_secs=None)` | `(loop, error, status)` | Arm a loop through the same authorization `POST /api/autonudge` uses, with source `app:<your app>` (async). Armed only when `error` is `None`. `max_runtime_secs` is 1 up to the owner's `monitoring.max_runtime_secs` ceiling, and the ceiling when left out, so the loop always ends; out of range is `(None, <reason>, 400)`. `max_cycles=0` sets no cycle cap; the runtime bound still holds. The arm commits only while *slot* is still the live slot under its key, in its mode and not closing, so a slot replaced or closed meanwhile gets no loop and you need no check of your own. Disabling your app stops the loop |

A key is `<app>-<id>`, where *id* is 1 to 400 of `A-Z a-z 0-9 . _ -`, as for
`ctx.turns`, and the whole key is at most 193 characters, the length the Gateway folds a
long slot key to, so it is kept as spelled and its transcript file names fit; any other
key raises `ValueError`. A former built-in whose pin row carries a legacy key prefix
(level 24) may also spell a key under
that prefix, to reach the slots it opened there before this seam; `open` never creates a
new slot under it (it raises `ChatSlotRefused`), so new slots take `<app>-<id>`. A slot is yours when it carries your
app's name (the key prefix alone proves nothing: another app's name can extend
yours), and every call that acts on a slot raises
`ChatSlotRefused` (a `PermissionError`) for any other slot: a person's chat, a core
session, another app's slot, or an unscoped chat someone opened under your key.
`send`, `reserve`, `set_title`, `stop_turn` and `arm_nudge` also refuse a slot object
that is not the live slot under its key, such as one kept after `archive`. `start_now`
raises nothing: it answers `slot_not_found` for any slot that is not your live one. Each refusal
of a level-24 call (an agent that runs as a Bot or cannot be checked, a legacy key, a slot
or session that is not yours, the "Auto (decision model)" arm) is recorded once in the
security event log, as the matching dashboard route records it. A
turn runs under your app's name, recorded and admitted as the app's (actor `app`, as an
app's own `/api/chat` send), so the operator's profile for your app applies to
its tools, and through the same admission, approval and stop paths a typed message
takes. A queued message carries the containment stamp the queue drain re-checks, and
the `queued` row it adds is redacted (withheld when redaction fails), because every
connected dashboard receives it. The AutoNudge view never shows or touches a loop on
a slot you do not own. `state` for the AutoNudge calls defaults to the Gateway's own.

### Untrusted text (`ctx.untrusted`)

Always present on a level-2 host, like `ctx.scrub`. An older host has no
`untrusted` attribute, so read it with `getattr(ctx, "untrusted", None)`. Use it
for outside text you put into an agent's prompt, such as a calendar invite's title
or attendee list:

| Call | Returns | What it does |
|------|---------|--------------|
| `flagged(text)` | bool | Whether *text* matches the host's prompt-injection screen |
| `neutralize(text)` | str | *text* with every untrusted fence marker and prompt boundary marker scrubbed, so it cannot close or forge a fence |
| `fence(body, *, kind="calendar")` | str | *body*, neutralized, between the open and close markers of the fence *kind*, one per line |
| `fence_markers(kind="calendar")` | `(open, close)` | The markers themselves |
| `record_dropped(surface, *, session_key="", sample="")` | — | Record in the security event log that a field was withheld, as surface `<app>_<surface>` with your app as the agent |

The only fence kind is `"calendar"`; any other raises `ValueError`. A `surface` that
is not lowercase letters, digits and `_` (at most 64) is recorded as
`<app>_unnamed`. Withhold a flagged field yourself, then put a short line such as
`[withheld: failed content screening]` in its place.

### Worker auto-approve (`ctx.auto_approve`)

A bounded auto-approve grant on a worker slot your app owns, so an agent session you
run with nobody watching does not stall on a tool-approval prompt. The grant does not
cover the browser tool's `js`, `cdp` and `http_get`: on an app's slot they always ask a
person on their own card ([browser](../system-specs/modules/browser.md)). Present only when the
manifest declares `permissions.workerAutoApprove: true`; `None` otherwise and on an older
host, so feature-detect it:

```python
grants = getattr(ctx, "auto_approve", None)
if grants is None:
    ctx.health.mark_degraded("unattended runs need permissions.workerAutoApprove")
else:
    ok = grants.hold(slot, "job-42", ttl_secs=900)   # mint, or slide a live grant
    ...
    grants.release("job-42", slot)                   # end it when the job stops
```

| Method | Returns | Description |
|--------|---------|-------------|
| `hold(slot, name, *, ttl_secs)` | `bool` | Keep grant *name* live on *slot* for `ttl_secs` more (`0 < ttl_secs <= 86400`). Slides a live grant, mints an absent one. `False`, with nothing granted, when the slot is not your app's own, carries another holder's grant, the owner has not approved the permission, the app is off, the approval-mode policy denies auto-approve, or the audit could not be written. |
| `release(name, slot=None)` | `bool` | End grant *name* and clear it from *slot*. Whether anything was live. |
| `release_slot(slot)` | `bool` | Clear whatever grant your own *slot* carries. |
| `scope(name)` | `str` | The grant's key, always inside your app's own namespace. |
| `holds(slot, name)` | `bool` | Whether grant *name* is still live on your own *slot* (level 37; test for it with `getattr`). `False` once a person took the grant off the slot, your app was disabled, or the TTL or the 24h ceiling ran out, so a grant someone took away is not one you mint again. It only reads: nothing is granted, slid or recorded. |

*name* is 1-128 letters, digits, `_`, `.` or `-` (first a letter or digit); a malformed
name or TTL raises `ValueError`. A grant is one per *name*, not per slot: holding the same
name on two slots shares one grant, and releasing it ends it on both, so give each worker
slot its own name. The grant only skips the approval prompt: governance
still checks every tool call, and every grant is audited. It ends when your app is
disabled, uninstalled or loses trust, and the owner sees the permission at the trust
prompt. An update that adds it keeps running without it until the owner approves it on
the app's page.

### Webhook source (`ctx.webhook_source`)

The security policy's answer for deliveries your app takes from outside on its own
routes (a signed alert webhook). Present only when the manifest declares
`permissions.webhookSource: true`; `None` otherwise and on a host without the seam
(seam level 7, which other seams share), so feature-detect it and refuse the delivery
without it:

```python
async def handle_webhook(request, ctx):
    source = getattr(ctx, "webhook_source", None)
    refusal = await source.refusal_async() if source is not None else "no webhook seam"
    if refusal:
        return web.json_response({"error": refusal, "code": "webhook_refused"}, status=401)
    ...  # your own signature check, body cap and audit row, as before
```

| Member | Returns | Description |
|--------|---------|-------------|
| `source` | `str` | The source id a policy names to permit your webhook: your app's name. You do not choose it. |
| `refusal()` | `str` | Why the policy refuses your webhook, `""` when it permits. Blocking: call it from a worker thread. |
| `refusal_async()` | `str` | `refusal()` off the event loop. |

The policy's `webhooks` scope lists the sources it permits (`{"webhooks": {"mode":
"allow", "allow": ["<your app>"]}}`). With no policy the answer is `""` and your app's own
switch decides; an LTS build refuses until a policy names your app. The answer is
re-read on every call, so a manifest that drops the key refuses the next delivery, and an
app named like a core source (`agent`) is always refused. The seam grants nothing else:
the route, its gateway-token authentication, your signature check and your audit rows
stay yours. The owner sees the declaration, with the source id, at the trust prompt.

### Webhook connections (`ctx.webhook_connections`)

Level 112. A webhook connection is one token bound to one place: a program that holds it
sends plain text to `POST /api/hooks/send`, and the text arrives there as a message. Your
app can make one for a chat slot of its own ([`ctx.chat_slots`](#chat-slots-ctxchat_slots))
or a Bot of its own (`ctx.members`), so a script, a build job or a browser user script on
the same computer can reach it. This is not
[`ctx.webhook_source`](#webhook-source-ctxwebhook_source), which is for a route your app
serves itself.

Declare [`permissions.webhookConnections`](manifest-reference.md) as `true`; the trust
prompt and the CLI's install summary show it, an update that adds it waits for the owner's
approval on your app's page, and `ctx.webhook_connections` is `None` without it. A Bot
also needs `permissions.members`. Every call checks the declaration, the owner's approval
and the owner's enable again. It is the Gateway's only: your backend SDK has no such name.
Await it on the Gateway's event loop.

```python
async def connect_build_job(ctx, bot_id):
    connections = getattr(ctx, "webhook_connections", None)
    if connections is None:
        return None  # an older host, or not declared
    try:
        made = await connections.create(
            "Nightly build", bot=bot_id, instruction="Find out why the build failed."
        )
    except connections.Refused as exc:
        return {"refused": exc.code}  # e.g. "limit_reached"
    # Show both to the person once: the token is never readable again.
    return {"url": made["url"], "token": made["token"]}
```

The program then sends a message:

```bash
curl -X POST "$URL" -H "Authorization: Bearer $TOKEN" -d "The nightly build failed."
```

| Method | Returns | Description |
|---|---|---|
| `await create(label, *, chat=None, bot=None, instruction="", expires_in_hours=None, require_signature=False)` | `dict` | A new connection: `{"url", "token", "connection"}`, and `"signing_secret"` when *require_signature* is true. Name exactly one of *chat* (a slot key of yours) and *bot* (the `member_id` of a Bot of yours). *instruction* is sent with every message, at most 2,000 characters. *expires_in_hours* is 1 to 720; with `None` the connection lasts until you or the owner removes it. `url` is `""` when the Gateway listens on one specific network interface only |
| `await list()` | `list[dict]` | The connections your app made: `{"id", "label", "target", "instruction", "enabled", "require_signature", "created_at", "expires_at", "last_used_at", "rotated_at", "previous_until"}`, where `target` is `{"kind": "chat" or "bot", "id", "label"}`. Never a token |
| `await rotate(connection_id, *, overlap_seconds=0)` | `dict` | A new token in `create`'s shape. The old one stops at once, or keeps working for *overlap_seconds*, at most 3600 |
| `await remove(connection_id)` | `None` | Ends the connection. Its token stops at once |

A refused call raises `ctx.webhook_connections.Refused` (a `PermissionError`) with nothing
changed, its `code` one of `"not_declared"`, `"not_approved"`, `"not_enabled"`,
`"invalid_argument"` (the message says which), `"not_owned"` (not a chat or Bot of yours,
or no such one), `"target_unavailable"` (your chat is closed), `"unknown_connection"` (no
connection of yours has that id), `"expired"` (on `rotate`: its end has passed, so remove it
and create another), `"limit_reached"` (your app holds 5, or the Gateway is
full), `"locked_by_policy"` (the security policy turned webhooks off) or `"unavailable"`
(the store or the Bot list cannot be read, or the Gateway has no dashboard).

The owner sees your connections in Settings > Webhooks and can pause, rotate or remove
them there. Uninstalling your app removes them all. While your app is off or its
permission is not approved, the tokens stay and every message is refused with
`403 app_not_allowed`. Messages that still wait in a chat are dropped when their connection is
removed, paused or expired, or when your app loses the permission.

A message runs a turn in that chat that does not take the chat's Trust or YOLO: your app chose
to send there, not the owner, so a tool that needs approval waits for the owner's click, as in a
turn your app starts itself. The agent is told that your app wrote the *instruction*. Nothing of
the turn is saved to memory. Every call
writes one Security Event Log row under your app, naming the connection and never its
token. There is no MCP tool for it.

### Browser (`ctx.browser`)

The browser tabs of your app's own chat slots
([rfc-app-sdk-browser](../request-for-change/rfc-app-sdk-browser.md)). Present only
when the manifest declares `permissions.browser` and the owner turned on **App
browser access** (`dashboard.feature_previews.app_browser_sdk`) in Settings >
Developer > Feature previews; `None` otherwise, so feature-detect it:

```python
browser = getattr(ctx, "browser", None)
if browser is None or "read" not in browser.verbs():
    ...  # the owner has not turned the preview on, or not approved "read" yet
```

| Member | Returns | Description |
|--------|---------|-------------|
| `verbs()` | `tuple[str, ...]` | The verbs your app holds now: declared, approved by the owner on your app's page, the app turned on, and the preview on. Blocking: call it from a worker thread. Empty when any of these is missing; turning the app off keeps the approvals, and they apply again when it is turned on. |
| `page(slot, *, state=None)` | `PagePort` | The page of `slot`, one of your app's own live chat slots (opened through `ctx.chat_slots`). Pass the route's `request.app["state"]`; without it the SDK reads the Gateway's own, which only a `backend.hooks.routes` app is handed. Raises `BrowserRefused` (a `PermissionError` with a `code`: `not_your_slot`, `no_state`) when the slot is not yours: the key's prefix AND the Gateway's stamp must both match, so `foo` does not get `foo-bar-1`. |

Installing approves no verb: the owner approves them on your app's page, and an
update that adds a verb holds that verb back while the ones already approved keep
working. `ctx.browser` itself and the answer of `verbs()` are re-read at each use, so
an approval, a removed verb or the preview turned on or off applies at once, with no
restart.

**`PagePort`.** Every method is `async` and answers a dict, never an exception:
`{"ok": True, ...}`, or `{"ok": False, "code": ..., "error": ...}`. Each call checks
again that the slot is still yours, the preview is on, and the verb is approved and
your app is on, so a port you kept stops working the moment any of them changes.
`read` and `act` calls then go through the same Gateway function as the Bot's own
`browser` tool: the browse switch for the slot's session, the address check, your
`browserSites`, the takeover hold and the shared browser lock.

| Method | Verb | Answers (when `ok`) |
|--------|------|---------------------|
| `aim(x, y, label="")` | `view` | `shown`: whether a live view shows the cursor now (viewport CSS px) |
| `view_state()` | `view` | `state`, `url`, `title`, `user_holds`, `viewport` |
| `tabs()` | `read` | `tabs`: the slot's own tabs only |
| `outline(*, budget=6000)` | `read` | `snapshot`: the page outline the Bot reads, cut to `budget` characters (`truncated` when cut) |
| `screenshot(*, region=None)` | `read` | `png`: the image bytes, at most 8 MiB |
| `pick(x, y)` | `read` | `ref`, `tag`, `text`, `box` of the element drawn at that viewport point; the `ref` is one `click` and `type` take. `text` is the element's own drawn text (no form field value, secret-named element, hidden text or script; never a label or `aria-labelledby` target), else its own `aria-label`, `title`, `alt` or `placeholder`. A protected field (password, secret-named, one-time code, quick-ask), or a point inside one, answers `password_field`. An iframe answers as itself |
| `locate(texts)` | `read` | `found`: one `{text, boxes}` per text, in order, a box per visible occurrence in the page and its open shadow roots (at most 20 per text). Text inside a protected field, a form field or a script is never searched, and same-origin frames are not searched |
| `navigate(url)` | `act` | the `navigate` result |
| `click(ref)` | `act` | the `click` result; `ref` comes from `outline` |
| `type(ref, text)` | `act` | the `type` result |

Every refusal, from `page(slot)` or from a `PagePort` method, writes a `denied` row in
the Gateway's browser audit under your app's name, as the Bot's refusals do.

Every string you get back (outline text, a tab's address and title, an op's result or
error, `view_state`'s address and title, `pick`'s name) is redacted whole, as the Bot's
own tool redacts it, before anything is cut to a length.

`pick`, `locate` and `view_state` also answer `viewport`: the streamed viewport's
`{w, h}` in CSS px (`None` before the first frame). Boxes and points are viewport CSS
px; a live view draws frame pixels, whose width differs and changes, so scale by
`viewport.w / frame_width` to mark or point at what the person sees.

An app's call never uses up what the Bot in that slot is owed: a popup that opened
or closed is reported on your answer and still on the Bot's next one, and your calls
do not count against the chat's `browser.run` step limits. Until one of your answers
has reported such a move, a `click` or `type` by ref is refused (`popup_opened`,
`popup_closed`), since the ref belongs to the page that was left; take a fresh
`outline` and act again.

Refusal codes: `not_your_slot`, `preview_off`, `permission_denied` (the verb is not
approved, or your app is off), `policy_denied` (browsing is off for that slot),
`url_blocked`, `site_not_allowed`, `password_field`, `user_holds` (the person has
taken over the page; try again later, nothing waits), `browser_busy`, plus the
browser operation's own codes. A working app is
[examples/browser-reader](examples/browser-reader/README.md):

```python
async def outline(request, ctx):
    try:
        page = ctx.browser.page(request.match_info["slot"], state=request.app["state"])
    except PermissionError as exc:
        return web.json_response({"ok": False, "code": exc.code, "error": str(exc)})
    return web.json_response(await page.outline(budget=2000))
```

### App token (`ctx.app_token()`)

`await ctx.app_token()` returns an app token for your app, the same token
`POST /api/apps/<name>/token` issues, so the Gateway confines it to your
`permissions.api`. Your hooks run in the Gateway process, and the Gateway keeps your
app secret where no sandbox reads it, so this call is the one way your hooks
authenticate to the Gateway REST API. The token lasts an hour. Pass the method as the
Python client's `on_auth_expired`, and the client renews the token after a 401 or 403:

```python
from kirocrew_client import KiroCrewClient

async def on_startup(ctx):
    origin = ctx.gateway_origin()
    if not origin:
        ctx.health.mark_degraded("the gateway gives no loopback origin to call")
        return
    client = KiroCrewClient(
        base_url=origin,
        app_name=ctx.name,
        token=await ctx.app_token(),
        on_auth_expired=ctx.app_token,
    )
```

`ctx.gateway_origin()` returns the origin a spawned backend gets in
`KIROCREW_GATEWAY_ORIGIN`, read from the port the Gateway holds. It returns `""` when
the Gateway is bound to one specific interface, because every mutating call from this
host is then refused. Without `base_url`, or with `base_url=""`, the client uses
`KIROCREW_PORT` or port 5476, which can be another Gateway. So pass a non-empty origin,
and build no client when there is none.

`ctx.app_token()` returns `""` once the owner has disabled your app, so a background task that
outlives a disable gets nothing. Every call is audited as `app_token_exchange` with
source `app_context`. Do not read an `.app_secret` file in your app's folder: an older
version left it there, the Gateway never accepts it, and the first load of your hooks
removes it. Both methods need `ctx.sdk_level >= 5`.

The token reaches a Gateway route outside your namespace only through an entry your
manifest declares, so declare the narrowest one. To add a document to the person's
Knowledge Library, declare `=/api/knowledge/ingest` and post it as the multipart field
`file`; the route checks its type, content and size and answers `429` while the import
budget is spent. To save an artifact, declare `=/api/artifacts` and post it there; send
the same `source_path` to save a new version of the artifact made from that file, and
list with `?source_path=` to find it again. An artifact your token creates is recorded as
your app's: the answer and the listing carry `"created_by_app": "<your app>"`. Delete
one with `DELETE /api/apps/<name>/artifacts/<slug>` and your app token, with no
`permissions.api` entry. The Gateway deletes it as the library does, and only when the
artifact names your app: one the person made, another app's, one saved before the Gateway
recorded the creating app, or one whose record it cannot read answers `404` `not_found`
and is left alone, and every answer is audited. Skip a listed artifact without
`created_by_app` set to your app rather than asking to delete it. An older Gateway answers
no `created_by_app` and does not serve that path. The workflow routes refuse every app token,
and every cron job or subagent an app owns, whatever the manifest declares; run the
workflows your app ships through [`ctx.workflows`](#workflows-ctxworkflows) instead.

#### Live-target routes

Level 117 adds `POST /api/gateway/live-target/restore`, the owner's way back from a
cutover to the installed build (body `{dry_run?}`; an app's page calls it with the owner's
session, as it does the cutover, and no app token reaches it).

Level 34. The Gateway runs from one checkout, and can be pointed at a worktree of any
operator-owned Kiro Crew repository and restarted into it: the cutover. Three routes
expose it, and only through exact entries (an entry that starts with `=`): a broader
entry that matches the path admits your token past the scope check and is refused by the
route all the same.

- `GET /api/gateway/live-target`, declared as `=/api/gateway/live-target`, answers
  `{ok, live, staged, staged_cancel_available, previous, live_verified, pinned,
  restore_restart_pending, restorable, service}`: the
  checkout the Gateway runs from, the one a cutover has staged for its next start,
  whether that stage can be cancelled without a restart, the one-level undo target,
  `false` in `live_verified` when the Gateway cannot confirm the checkout it runs, and,
  from level 78, the Gateway as a service. Add `?fresh=1` to skip the pointer caches.
  From level 117, `pinned` is `true` while the pointer names any checkout, usable or not,
  and `restore_restart_pending` is `true` after a restore that could not restart the Gateway
  itself, until it restarts. An older host answers neither key: read a missing key as
  `false`. From level 123, `restorable` is `true` while Restore installed build has
  something to clear: the pointer is pinned, or the service definition a cutover staged
  still boots a checkout (a pointer cleared by hand, a drop-in a `service uninstall`
  left; on macOS, a launcher a checkout's own `service install` wrote counts only while a
  saved installer record exists, since without one Restore can only refuse). Gate a
  Restore control on it; on an older host, which does not send it, fall
  back to `pinned`. Paths and service facts only. `service` is `{manager, active, start_id, reason,
  manual_restart_command}`:
  - `manager`: `"systemd"`, `"launchd"` or `"foreground"`, what a restart from the
    Gateway runs through while one is automatic, else `null`. A Windows Gateway,
    a scheduled task's included, answers `null`.
  - `active`: whether a restart from the Gateway is automatic. A Gateway its manager
    runs can still answer `false` when that manager's definition needs refreshing
    first; `reason` says how.
  - `start_id`: a string of digits that changes when a replacement Gateway starts,
    whether or not the restart was automatic, or `null`.
  - `reason`: why a restart is manual, worded for the person; `null` while it is
    automatic.
  - `manual_restart_command`: `"kirocrew restart"`, the command the person runs instead,
    or `null` when it would restart another Gateway.

  The facts come from the Gateway's cached probes (up to 30 seconds old, the start
  identity up to 2), so `?fresh=1` does not refresh them. An older host answers no
  `service` key: test for the key, never the level alone.
- `/api/gateway/live-target/removal-lease`, declared as
  `=/api/gateway/live-target/removal-lease`, holds a cutover off while you remove a
  worktree: `POST {path}` answers `{ok, granted, token}`, `PUT {token}` renews it
  (`{ok, renewed}`; renew every 10 seconds, it lapses 30 seconds after the last), and
  `DELETE {token}` releases it. `granted: false` is a normal answer: a cutover is in
  flight or has committed, a restart of the Gateway is under way, or a start from that
  checkout runs. A lease delays a cutover and a restart of the Gateway (`POST
  /api/restart` answers `409 removal_in_progress` while one is live), and a `kirocrew
  stop` or `kirocrew restart` that ends the Gateway itself (not a service manager's stop,
  the desktop app's quit or its pinned `--expect-pid` stop); keep the token to yourself,
  since it is what renews and releases the lease.
- `ctx.checkout_start_reservation(path)`, level 57, in-process apps only, holds a checkout
  against removal leases while a start from it runs in the Gateway (a preview instance
  your in-process route brings up from a worktree, say): `async with
  ctx.checkout_start_reservation(path) as reserved:` gives `reserved` `False` while a
  removal lease names `path`, and otherwise keeps every new lease on it refused until the
  block ends. It needs the same declared and approved `=/api/gateway/live-target/removal-lease`
  entry as the lease route; without it `reserved` is `False`. `path` is a non-empty string
  without NUL bytes, at most 4,096 characters. Start nothing when `reserved` is `False`.
  A spawned backend has no such call: take a lease for its removals and serialize its own
  starts against them.
- `POST /api/gateway/live-target/cutover` is the cutover itself, with
  `{path, dry_run?, expected_staged?, undo?}`. It is the machine owner's alone: your
  page calls it with the person's session through a declared
  `=/api/gateway/live-target/cutover`, and your app's token, a Shared Crew teammate and
  every other caller are refused `403 owner_only`. The Gateway checks the target itself:
  a worktree root its own `git worktree list` names for the repository the path belongs
  to, a real directory the operator owns, holding the package. Show the person the full
  path before they confirm: any operator-owned checkout's worktree can be a target. Refusals come back as `ok: false`
  with a `code`; `dry_run` answers the `plan` without changing anything.

A page that restarts the Gateway on its own (to apply a build, say) calls the restart
Settings → About uses: declare `=/api/restart` and `POST /api/restart` with the person's
session. It answers `{ok: true, status: "restarting"}` before it restarts, refuses your
app's token whatever you declare, and admits the owner and a Shared Crew teammate, as it
always has. It names no start identity; the dashboard reloads the tab once the Gateway is
back. While a worktree removal holds a lease it answers `409` with `code:
"removal_in_progress"` and restarts nothing; show your own words for that code and let
the person try again once the removal finishes.

### Crew API token (`ctx.crew_api_token()`)

List the Crew API scopes your App needs in `permissions.crewApi`. When the owner turns
your App on, the Gateway gives it its own Crew API grant with the scopes the owner
approved (the Crew API RFC, "Installed Apps"), while the **Let installed Apps chat with your Bots**
feature preview (`installed_app_crew_api`) is on; it is on by default, and the owner can
turn it off. Your hooks call
`await ctx.crew_api_token()` for a 5-minute access token of that grant, and send it as
`Authorization: Bearer` to the `/v1` routes. Your backend posts `{"audience": "crew-api"}`
with its `X-App-Secret` to `POST /api/apps/<name>/token` for the same token, and asks
again before it runs out: there is no refresh token.

The token reaches only what your grant made: its own conversations and responses, and
with `bots:chat` or `bots:read`, the Bots the owner ticks on your App's page and, while it
also holds `bots:create`, the Bots your App made, read on every request. `bots:create`
alone makes Bots and reaches none of them. A turn it starts takes no automatic
approval. `ctx.crew_api_token()` returns `""`, and the exchange answers 403, when the
owner has not turned your App on, your App has no grant (one enabled before level 91
gets one when the owner turns it off and on), or the grant is paused. Turning your App
off pauses the grant, and removing it revokes it. Needs `ctx.sdk_level >= 91`.

### Verified download (`ctx.verified_download`)

Level 20. One file your app installs from the internet (a compiler, an engine archive),
fetched the way the Gateway fetches its own pinned downloads, into your app's own data
directory. It needs no permission. Feature-detect it with
`getattr(ctx, "verified_download", None)`. A spawned backend makes the same call through
the [backend SDK](#backend-sdk-kiro_crewappsbackend_sdk)'s `verified_download`.

```python
import asyncio

ENGINE_URL = "https://downloads.example.com/engine-1.4.2.tar.gz"
ENGINE_SHA256 = "<the file's 64 hex characters>"
ENGINE_SIZE = 18_403_112

async def install_engine(ctx) -> str | None:
    fetch = getattr(ctx, "verified_download", None)
    if fetch is None:
        return None  # an older host: refuse rather than fetch unverified
    # The folder must already exist; create it off the event loop.
    await asyncio.to_thread((ctx.data_dir / "vendor").mkdir, exist_ok=True)
    try:
        path = await asyncio.to_thread(
            fetch, ENGINE_URL, "vendor/engine.tar.gz", sha256=ENGINE_SHA256, size=ENGINE_SIZE
        )
    except (ValueError, OSError):  # a refused argument, or nothing was installed
        return None
    return str(path)
```

`ctx.verified_download(url, dest, *, sha256, size)` downloads `url` to `dest` and returns
the installed `Path`:

- `sha256` (64 hex characters) and `size` (the exact length in bytes) are required.
  Nothing appears at `dest` until the bytes match both; on a mismatch `dest` stays as it
  was. The file is owner-only.
- `dest` is a path relative to your data directory, and its folders must already exist
  (the call creates none). A link or a junction anywhere on the way to it refuses the
  download, and nothing is written. So does a folder that is moved, or turned into a
  junction, while the download runs: the lock, the staging file and the installed file
  must each be in the folder that was checked.
- `url` must be `https`. The certificate is always verified, and a redirect is followed
  only on the same host and port, with no option to allow another one. A GitHub release
  or `/archive/` url redirects to another host, so use a url that serves the file itself,
  such as the `codeload.github.com` tarball.
- One download runs in a folder at a time. A second one into the same folder, from
  anywhere, raises `VerifiedDownloadError` at once instead of running beside the first;
  try it again once the first ends, or give each file its own folder.
- No other file of yours is replaced or removed. The bytes go to a hidden staging file the
  call creates itself (`.<random>.kc-dl`, so a `<name>.part` of yours is left alone), which
  is gone when the call returns or raises. One left by a download whose process ended
  mid-transfer is removed by the next download into that folder; until then the folder's
  `.kc-dl.lock` file, the lock every download there takes, names it. Leave that file in
  place.

It raises `ValueError` or `TypeError` for a refused argument before anything is opened,
and `VerifiedDownloadError` (an `OSError`, from `kiro_crew.apps.backend_sdk`) when nothing
was installed; its message names hosts and local folders, never the url's path. It blocks
for the whole transfer and raises `RuntimeError` when called on the event loop, so run it
through `asyncio.to_thread`.

### Sandboxed children (`ctx.start_sandboxed_child`)

Level 29. A program your app keeps running while it reads the output, such as a build
or an agent runner: started in the Gateway's sandbox under the Gateway's own resource
limits, read a line at a time, and stopped with its whole process tree. Declare
`permissions.sandboxedChildren` (the trust prompt names it); the declaration and your
app's enable are checked on every start. Feature-detect it with
`getattr(ctx, "start_sandboxed_child", None)`. A spawned backend makes the same call
through the [backend SDK](#backend-sdk-kiro_crewappsbackend_sdk)'s
`start_sandboxed_child`.

```python
async def build(ctx, worktree: str) -> int | None:
    start = getattr(ctx, "start_sandboxed_child", None)
    if start is None:
        return None  # an older host: refuse rather than run it unsandboxed
    child = await start(["make", "build"], cwd=worktree, merge_stderr=True, timeout=1800)
    async for line in child:
        ctx.logger.info("build: %s", line.text)
    return await child.wait()
```

`await ctx.start_sandboxed_child(argv, **options)` returns a `SandboxedChild`:

- `argv` is a list of strings. Its first item is a name looked up on the program's
  `PATH`, or a path; a relative path (`./build.sh`) is taken from `cwd`, as
  `run_sandboxed_async` takes it. `mode` is `"standard"` (the default), `"strict"` or,
  from level 69, `INSTALL_SANDBOX_MODE`, the install's own tier; no option lifts a
  mask. `extra_hidden_dirs`, `hide_data_home_secrets`, `hide_data_home` (level 71;
  `True` or this `ctx`) and `hide_kiro_home` (level 94) hide more, as for
  `run_sandboxed_async`, and with `hide_data_home` the program starts in its `cwd` as
  resolved. `env` is the
  environment the sandbox scrubs, and defaults to
  `minimal_env()`, never your process's whole environment. `cwd` is the working folder.
  `input` (bytes) is written to the program's input, which is then closed; without it
  the input is empty.
- The resource limits are the ones your app's own backend runs under; you choose none.
- `await child.read_line()` returns the next `ChildLine` (`stream` is `"stdout"` or
  `"stderr"`, `text` the line without its line break, `truncated` when it was longer
  than `max_line_chars` and was cut), or `None` once the output has ended;
  `async for line in child` reads them all. Every line is redacted as tool output is;
  output that cannot be redacted is dropped and the program stopped (`stop_reason`
  `"redaction_failed"`). `merge_stderr=True` sends stderr into stdout.
- Up to `max_buffered_lines` lines wait for you; past that the program is held back
  until you read, so read while it runs. Past `max_output_bytes` in all, it is stopped
  (`stop_reason` `"output_limit"`). `max_line_chars` is at most 1,048,576,
  `max_buffered_lines` at most 4,096 and their product at most 16,777,216;
  `max_output_bytes` (64 MiB by default) at most 1 GiB.
- `await child.wait()` returns the exit code once the program has exited and its output
  has ended. `await child.stop()` ends its whole tree and returns the code, or `None`
  when the tree did not confirm it was gone; on Linux every process in the program's
  group gets SIGTERM, then SIGKILL after `stop_grace` seconds (5 by default, at most 30),
  and on Windows the program's Job is terminated. `timeout` (seconds) stops it for you
  (`stop_reason` `"timeout"`). `child.returncode` is `None` while it runs, and
  `child.stop_reason` says why the handle ended it (`""` when it exited on its own).
- When the program exits, whatever it left running is ended. When your app is disabled
  or removed, or the process that started the program exits for any reason, the program
  is ended too.
- The handle has no process id, no signal, no listening port and no port forward. A
  process the program moves out of its own process group with `setsid()` is not ended by
  a stop, so do not rely on that.

It raises `SandboxedChildRefused` (a `PermissionError`, from `kiro_crew.apps.backend_sdk`)
when the manifest does not declare the grant (`reason` `"not_declared"`), the owner has
not enabled your app (`"not_enabled"`), the grant cannot be read (`"grant_unreadable"`),
or the host cannot stop a program's tree safely (`"unsupported_host"`: macOS, a Linux
host that refuses `pidfd_open`, or a Windows host where no Job could hold it); each
refusal is in the Security Event Log, and so is each start, by your app's name and
never by the program, its arguments or its input. A host that cannot sandbox the program raises
`SandboxUnavailableError`, and a refused argument `ValueError` or `TypeError`, before
anything starts.

### Appearance packs (`ctx.appearance_packs`)

Level 21. The Gateway's own appearance-pack library (the art and sounds a crew or an avatar
wears), over your app's own data directory: the same store and the same bundle and PetDex
checks the dashboard's crew appearance library runs. It needs no permission. Feature-detect
it with `getattr(ctx, "appearance_packs", None)`. Take it once, in your startup hook, and
keep it: it holds the colour maps it read and the lock that keeps each recolour whole, and
each hook is handed a new context.

```python
import asyncio

packs = None  # module state the startup hook fills

async def on_startup(ctx) -> None:
    global packs
    library = getattr(ctx, "appearance_packs", None)
    if library is None:
        ctx.health.mark_degraded("This Kiro Crew version has no appearance library")
        return
    await asyncio.to_thread(library.load)
    packs = library

async def list_packs() -> list[dict]:
    return await asyncio.to_thread(packs.list_packs)
```

| Method | What it does |
|---|---|
| `load()` | Creates the packs folder, restores a pack an interrupted save left aside, and reads the saved colours. Call it once before the rest. |
| `list_packs()` | Every pack's metadata (`id`, `name`, `author`, `description`, `type`, `format`, `recoloured`), the built-in pack first. A pack that cannot be read is skipped. |
| `pack_detail(pack_id)` | One pack with its art inlined, or `None` when no pack has that id. |
| `save_pack(pack_id, manifest, files)` | Creates or replaces a custom pack. `files` maps a file name to its content (text, or base64 for a sprite sheet). `False` for input the library refuses. |
| `set_colour_map(pack_id, colours)` | Records a recolouring (`{"#from": "#to"}`). `False` when the input is unusable. |
| `delete_pack(pack_id)` | Deletes a custom pack. `False` for the built-in pack or an id that names no pack. |
| `export_bundle(pack_id)` | A portable JSON bundle of the pack as it is now, or `None`. |
| `import_bundle(bundle)` | Installs a pack from a bundle: `{"ok": True, "id": ...}` or `{"ok": False, "error": ...}`. An id that is already taken is refused, never overwritten. |
| `save_sprite_pack(pack_id, manifest, sprite_base64, filename="sprites.png")` | Saves a pack whose art is one sprite sheet. Same answer shape as `import_bundle`. |
| `fetch_petdex_pet(user_input)` | Looks a pet up on PetDex by slug or link and returns its sprite sheet as base64 (`spriteBase64`), or `{"ok": False, "error": ...}`. It contacts only PetDex, over https, and writes nothing: save the answer with `save_sprite_pack`. |

Every pack lives in `<data_dir>/appearances/`, and no method takes another directory. A
refused input is answered, never raised; `set_colour_map` raises `OSError` when the
colours cannot be written, and leaves the colours it had. Each method blocks on file or
network I/O, so run it through `asyncio.to_thread`.

### App Kit seam level (`ctx.sdk_level`)

An `int`, the App Kit seam level this host provides. Level 1 means the owner gate,
the shared embedder, structural routes (see `backend.hooks.routes` in
[manifest-reference.md](manifest-reference.md)) and the dashboard SDK additions
listed under [App SDK Hooks](#app-sdk-hooks-dashboard-ui) are all present. Level 2
adds [`ctx.lifecycle`](#app-lifecycle-ctxlifecycle), agent turns (`ctx.turns`),
the untrusted-text controls (`ctx.untrusted`), the manifest's `agentTools`
block (see [manifest-reference.md](manifest-reference.md)) and the dashboard's
[`PullRequestPanel`](#pull-request-panel) to everything level 1 has, level 3
adds the manifest's `credentialMasks` (see
[manifest-reference.md](manifest-reference.md#credential-masks)), level 4 adds the
`agentTools` keys `namespace`, `timeoutSeconds` and `result` and an app's own bell
notes (`/api/notifications/own` and the dashboard's `useAppNotifications()`, see
[Backend Environment Variables](#backend-environment-variables)), level 5 adds
[`ctx.app_token()` and `ctx.gateway_origin()`](#app-token-ctxapp_token), level 6
adds the dashboard's [issue list](#issue-list) (`useIssues`, `IssueList`, `IssueCard`),
level 7 adds the manifest's `agentReadOnlyDirs` (see
[manifest-reference.md](manifest-reference.md#agent-read-only-directories)), the
[backend SDK](#backend-sdk-kiro_crewappsbackend_sdk), the `desktop` block's
`displays: "all"`, `background` kind and `gutter` (see
[manifest-reference.md](manifest-reference.md#desktop-windows)), the exact
`permissions.api` entry (`=/api/example`, see the path matcher above),
[`ctx.chat_slots`](#chat-slots-ctxchat_slots), the manifest's
`permissions.desktopCapabilities`, the dashboard's
[project picker](#project-picker) (`ProjectPicker`) and
[`ctx.webhook_source`](#webhook-source-ctxwebhook_source), level 8 adds
directory entries in `credentialMasks` (`"state/"`), the dashboard's
[host sessions](#host-sessions) (`useHostSessions`), and the manifest's
`backend.webOrigin` with the dashboard's `appWebOrigin(name)`, level 9 adds
`permissions.bots`, which an app's backend uses with its app token
([Bots](#bots-permissionsbots-from-your-backend)), and level 10 refuses an
installed app's `credentialMasks` to the agent's file tools too and adds the manifest's
`permissions.chatLaunch` (see
[manifest-reference.md](manifest-reference.md#permissions)) with
[`useChatLauncher().createChat`](#app-sdk-hooks-dashboard-ui),
`permissions.browserSites` with the page's [`useBrowserMedia`](#browser-media), and the
shared embedder's batch members (`ctx.embed.embed_batch`, see
[Shared embedder](#shared-embedder-ctxembed)), and level 11
adds the page's [`BrowserView`, `useBrowserView` and `useBrowserCoords`](#browser-view) and the
dashboard's `appWebOriginStatus(name)`, level 12 adds
`permissions.kiroOperations` with its route and `ctx.kiro_call` ([Kiro calls](#kiro-calls)) and the dashboard's
[`SessionChanges` and `DiffView`](#session-changes-and-diff-view), level 13 adds
[`useBrowserSites`](#browser-sites) and `/api/apps/<name>/browser-sites`, level 14
adds the [backend SDK](#backend-sdk-kiro_crewappsbackend_sdk)'s `canonical_file_path`,
its outbound URL check (`vet_public_url`, `UrlRejectedError` and
`address_is_not_public`), its raster sniff (`sniff_raster_mime` and
`RASTER_SNIFF_BYTES`) and its pinned path walk and copy (`pin_parent`,
`copy_file_pinned` and their helpers), and level 15 adds `permissions.browserRecipes`
with [`runRecipe`](#browser-recipes) and the marker protocol's `isStatusRow`, and level 18 adds the backend SDK's trusted tool
lookups, host agent-template values, `address_covers_loopback` and `extra_hidden_dirs` on
its spawns, level 20 adds the [verified download](#verified-download-ctxverified_download)
(`ctx.verified_download` and the backend SDK's `verified_download`), level 21 adds a
batch of backend SDK names, each by reference (the Windows sharing-violation retries,
`restrict_to_owner`, `redact_local_paths`, `WINDOWS_DEVICE_STEMS`,
`worktree_probe_failure_is_empty_scope`, `open_file_no_reparse`, `rename_noreplace` with
`RENAME_NOREPLACE_AVAILABLE`, and `iter_fence_spans`) with `hide_data_home_secrets` on its
spawns, [`ctx.appearance_packs`](#appearance-packs-ctxappearance_packs), and the
[chat slots](#chat-slots-ctxchat_slots)' `open(..., project=, model=)`, an `archive` that
keeps a slot whose cancelled turn still runs and a `send` that checks `sendId`, with the
manifest's `ui.pages[].opensPathParam`, level 22 adds the backend SDK's owner-only and
lock-file helpers, Node search, Python child argv, suspend-aware clock, git pack reaper,
checkout filter refusal, sandbox tier reads, publish verdict, GitLab host list,
pre-publish credential verdict, JSON sanitizer and context errors, with
[`ctx.is_restricted_session`](#restricted-session-ctxis_restricted_session),
[`ctx.refresh_agents`](#agent-refresh-ctxrefresh_agents) and
[`ctx.skills_dir`](#skills-folder-ctxskills_dir), level 23 adds the `permissions.api`
entry whose inner `*` part stands for one path segment (see the path matcher above), and
level 24 extends the [chat slots](#chat-slots-ctxchat_slots) with
`open(..., agent=, workspace=)`, `slots`, `status`, a former built-in's legacy slot keys,
`set_model`, `revoke_trust`, `set_close_hooks` and `nudge_stop_reasons`, and level 25 adds
`permissions.mcpInventory` with the [MCP inventory](#mcp-inventory-ctxmcp_inventory), and level 26 adds
`on_behalf_of` on [`ctx.turns.run_oneshot`](#agent-turns-ctxturns),
[`ctx.lifecycle.host_exec_granted`](#app-lifecycle-ctxlifecycle),
[`ctx.data_home`](#data-home-ctxdata_home),
[`ctx.model_list` and `ctx.agent_roster`](#model-list-and-agent-roster-ctxmodel_list-ctxagent_roster),
[`ctx.entry_point_admission`](#plugin-admission-ctxentry_point_admission) and the backend
SDK's `ui_language`, `normalize_ui_language_tag` and `is_model_picker_id`, and level 27 adds
the backend SDK's `parent_dir_fd` on `atomic_write` with `pinned_parent_replace_supported`,
`current_process_identity`, `pid_identity_alive` and `CronStoreUnreadable`, and
`ctx.cron`'s `list_jobs_async` and `raise_if_store_unreadable`, and level 28 adds
the backend SDK's `serve_mcp_tools` and `neutralizeAmbient` in your
[agent MCP policy](#agent-mcp-policy-agent_mcp_policyjson), and level 29 adds
the [sandboxed children](#sandboxed-children-ctxstart_sandboxed_child)
(`ctx.start_sandboxed_child` and the backend SDK's `start_sandboxed_child`,
`SandboxedChild` and `SandboxedChildRefused`, behind `permissions.sandboxedChildren`), and level 30 adds
the chat slots' crew log (`append_log_entry` and `read_log`), and level 31 adds
[`ctx.is_local_internal_caller`](#local-internal-caller-ctxis_local_internal_caller) and one
JSON document from each of the `kirocrew pod` read verbs (`pod url --json` and
`pod logs --json`, and the service unit and home in `pod status --json`), level 32 adds
`permissions.githubCli` with the [GitHub CLI](#github-cli-ctxgithub_cli), level 33 adds
the [AWS CLI](#aws-cli-ctxaws_cli) (`ctx.aws_cli`, behind `permissions.awsCli`), level
34 adds the [live-target routes](#live-target-routes) under `/api/gateway/live-target`,
level 35 adds `permissions.workflows` with your app's own
[workflows](#workflows-ctxworkflows), and level 36 adds `permissions.members` with
[Bots of your own](#bots-of-your-own-ctxmembers) (`ctx.members`), and level 37 adds the pause and revival of your own
loops (`update` on the [chat slots'](#chat-slots-ctxchat_slots) `nudges()` view) and
[`ctx.auto_approve.holds`](#worker-auto-approve-ctxauto_approve), and level 38 adds
[`ctx.turns.pool`](#a-bounded-pool-of-tasks-ctxturnspool-level-38), and level 39 adds the
[profile registry](#profile-registry-ctxaws_profiles) and the
[artifact library](#artifact-library-ctxartifact_library) behind `permissions.hostData`, and level 40 adds
[`ctx.chat_launch`](#chat-launch-ctxchat_launch), the pool's `keep_transcript` and
`createChat`'s `resume`, and level 41 the [host exports](#host-exports-ctxhost_exports),
and level 42 adds `ChatPanel`'s [`hide`](#native-chat-panel), and level 43 adds
the pool's [tool allowlist and step and credit caps](#a-tasks-limits-level-43), and level 44 adds
[unattended tasks](#unattended-tasks-level-44), and level 45 adds
`ChatPanel`'s [`onStatus`](#native-chat-panel), and level 46 adds
the backend SDK's `read_prefix_nofollow` and `vetted_executable`, and level 48 adds the backend SDK's
`stricter_sandbox_mode`, and level 49 adds the checkout pin (`pin`, `checkout`) and build
state (`build`) to `pod status --json` and the service unit and home to each `pod ls --json`
row, and level 50 adds
`permissions.slack` with [Slack](#slack-ctxslack) and the backend SDK's `AppSlackRefused`,
`AppSlackUnavailable` and `AppSlackUnrecorded`, and level 52 adds
the backend SDK's `provider_executable_candidates` and `apply_session_bus_address` and the
model pick, withheld and retry fields of the [chat slots'](#chat-slots-ctxchat_slots) `status`, and level 53 adds
`legacy` on the [chat slots'](#chat-slots-ctxchat_slots) `read_log`, and level 54 adds
[`ctx.sealed_record`](#sealed-record-ctxsealed_record) with the backend SDK's
`read_sealed_record` and `SealedRecordUnreadable`, and level 55 adds the backend SDK's
pull-and-build reads (`locked_console_scripts`, `installed_package_origin`,
`venv_not_mapped_to`, `dep_sync_module_path` and `edition_configured`), and level 56 adds
`--expect-checkout` on `pod down`, and level 57 adds
[`ctx.checkout_start_reservation`](#live-target-routes), and level 58 adds Slack's
`link_thread`, and level 59 adds the manifest's
[`ownerCeilings`](manifest-reference.md#owner-ceilings), a setting only the owner changes
on your app's page, and level 60 adds the backend SDK's `is_sensitive_write_path` and
`aws_executable`, and level 61 adds the backend SDK's names for the classes the
[AWS CLI](#aws-cli-ctxaws_cli) and the artifact library raise, and level 62 adds the
backend SDK's `copy_file_nofollow`, and level 63 adds `agent` on
[`ctx.members.create`](#bots-of-your-own-ctxmembers), a Bot made on one of your own agents,
and level 64 adds [`require=`](#required-harness-guarantees) on
`ctx.spawn.run` and `ctx.spawn.can_require`;
and level 65 adds the running turn's reasoning to the slot read, which
[`ChatEmbed`](#embedded-chat) and `ChatMessageList` draw;
and level 66 adds [`ctx.seams`](#core-seams-ctxseams), your provider for a seam core
declares;
and level 67 adds the `export.sessions.attachments` entry and `attachments=True` on the
[host exports](#host-exports-ctxhost_exports)' `sessions`;
and level 68 adds the backend SDK's `blocking_pool`, a thread pool of your own whose
`submit` never waits on a thread start;
and level 69 adds the backend SDK's `INSTALL_SANDBOX_MODE`, a spawn `mode` that runs
your child at the install's own sandbox tier;
and level 70 adds `git=` to the backend SDK's `git_hook_disable_args`, the absolute path of
the git the hook listing runs;
and level 71 adds `hide_data_home` on the backend SDK's spawn names, which hides the
whole data home from a sandboxed child but the policy files and a working folder inside
your own `data_dir`;
and level 72 adds the backend SDK's `frontend_build_argv` and `running_package_dir`, and
`refresh=` on its `node_bin_dirs`, for a backend that drives the Kiro Crew install it runs
under;
and level 73 adds `backend_present` to `pod status --json`, the pod homes left with no pod
to `pod ls --json --orphans`, and `--checkout` on `pod up`, which boots and pins that
checkout's real path;
and level 74 adds [`ctx.lifecycle.request_host_exec_grant`](#app-lifecycle-ctxlifecycle),
the owner's card for your app's missing host-exec grant;
and level 75 adds the backend SDK's `spawn_limited`, which starts a plan from
`sandboxed_argv_async` under the Gateway's resource limits, and `tree=` on its
`kill_and_reap`, which also ends a descendant that left the child's process group;
and level 76 adds `--json` on `pod down`, one object naming whether the pod was stopped,
reclaimed, handed over to a new pod or not stopped, and `--expect-missing`, which refuses
while the expected checkout is still on disk, and `provisioned` on each `pod ls --json`
row with `--usage` for the unit's measured memory, CPU time and task count;
and level 77 adds the backend SDK's `run_git_isolated`, git in a repository you do not
trust, at the strict sandbox tier only;
and level 78 adds `service` to the [live-target](#live-target-routes) pointer read, the
Gateway's service manager, whether a restart is automatic, its start identity, why a
restart is manual and the command to run instead;
and level 79 adds [`ctx.pods`](#pods-ctxpods) and `permissions.pods`, reads of a pinned
pod's API and the owner's sign-in token for it, in the Gateway only;
and level 80 adds the page SDK's `useGuideTarget`, which marks a control your manifest
declares in `contributes.guideTargets` so an `app.show` guide can point at it (see the
manifest reference);
and level 81 adds the backend SDK's `nested_repo_driver_reason`, which names a driver a
nested repository's config declares, with every probe git sandboxed at your tier;
and level 82 adds `reap_group=True` on the backend SDK's `run_sandboxed_async`, which
kills the child's process group once the child exits, so nothing it left running there
outlives the call;
and level 84 adds the `chat.turn.completed` [WebSocket](#websocket-events) frame, sent
once for every turn that started in a chat your app sees;
and level 85 makes `deriveFollowUpOptions(...).followUpNotes` offer exactly the note chip
the gateway takes;
and level 87 adds the backend SDK's `spawn_python`, which starts your backend's own Python
on a file whose SHA-256 you pinned, where your backend runs, and whose tree
`kill_and_reap(tree=True)` ends;
and level 89 adds the backend SDK's `write_tier_home_paths` and `harness_permission_leaves`,
the Gateway's write-only tier and the harness permission files a mask of it leaves out;
and level 91 adds [`ctx.crew_api_token()`](#crew-api-token-ctxcrew_api_token) and
`permissions.crewApi`, your App's own Crew API grant;
and level 92 adds the backend SDK's `check_mcp_tool_arguments`, the Gateway's own check of
an MCP tool call's arguments, and `record_tool_invocation` on the audit writer, the row
for a call to your app's own MCP server;
and level 94 adds `hide_kiro_home=True` beside `hide_data_home` on the backend SDK's spawn
names, which hides kiro-cli's own folders from a sandboxed child as well;
and level 95 adds the page SDK's [`useDraftReport`](#drafts), and `ChatEmbed` reports
its composer's draft;
and level 96 adds the backend SDK's `redact_log_line`, the Gateway's own pass for
one of your backend's log lines;
and level 97 adds [`ctx.source`](#pull-requests-ctxsource) and `permissions.pullRequests`,
a pull request and its checks read through the dashboard's own provider cache;
and level 98 adds the backend SDK's `git_hook_disable_args_unsandboxed` and
`nested_repo_driver_reason_unsandboxed`, the hook overrides and the nested-repository check
for a git your backend runs outside the sandbox;
and level 99 adds [`useComposerSpots`](#composer-spot), a startup component's own box
beside the docked composer's send button;
and each level from 91 up is one file, `src/kiro_crew/apps/sdk_levels/<N>.txt` in the
Kiro Crew repository, whose second line says what that level adds; each level
includes every level below it. Several seams
share level 7, three share level 8, level 10 is shared by the seams of the batch it
opens, and levels 14, 17, 18, 21, 22, 24, 26, 27, 46, 52, 54, 55, 60, 61, 72, 75, 89 and 98 by the backend SDK names of their batches, so an app that needs one
feature-detects it, never the level alone. Read it
with `getattr(ctx, "sdk_level", 0)`. When it is lower than your app needs, call
`ctx.health.mark_degraded(...)` with the consequence and keep serving what you can.
The dashboard exports the same number as `APP_SDK_LEVEL`.

Level 16 adds the dashboard SDK's [`useKeepAlive`](#keep-alive). Level 19 adds the
dashboard's [`FileTree`](#file-tree).

### Backend SDK (`kiro_crew.apps.backend_sdk`)

The host controls your backend's own Python may call when no `ctx` seam fits: a
sensitive-path check, the file path gate, a no-follow read, an atomic write, an
owner-only file, folder or database, outbound and log-line redaction, a credential or exfiltration-URL
check on text you hold, an audit row, a sandboxed child process with its environment,
hidden paths, output cap and git hook overrides, the sandbox tier the agent runs under,
the cross-platform process, clock and lock helpers, the Windows sharing-violation
retries and an owner-only lockdown, the trusted location of a host tool, the
public-address check for a URL your backend fetches, a publish verdict, a verified
download, a media-type sniff, a descriptor-pinned path walk and copy with a no-reparse
open and a no-replace rename, a local-path redaction for an error body, a fenced-code
scan, the exceptions `ctx.job`, `ctx.spawn`, `ctx.aws_cli` and `ctx.artifact_library` raise, the stdio server for your
app's own MCP tools, a read of your app's sealed record, the venv checks a pull and
rebuild of a Kiro Crew checkout asks, a thread pool of your own for blocking calls,
the argv of a locked frontend build, with the running package's folder, a
resource-limited start of a child you stream yourself, with a stop of its whole tree,
git in a repository you do not trust, at the strict tier only, whether a nested
repository names a driver your git call would run, the same hook overrides and nested
check for a git you run outside the sandbox, and the check of an MCP tool call's
arguments against the schema your server lists. Each name calls the control the
Gateway itself enforces, so a check tightened in a later release reaches your app with
the upgrade. Use these instead of a private `kiro_crew` name: a private name moves
between releases, and these do not.

It works the same in a hooks backend (in the Gateway process) and in an `entryPoint`
backend the Gateway spawns on its own interpreter. A backend on its own venv
interpreter cannot import it. From level 21 a spawned backend does not boot the
platform itself: the spawn, git hook, `scrub_outbound` and `audit_log` names resolve
the edition's policy on their first call. On an edition host other than the open-source
one they resolve it again on the first call after one of its files changed; that call
blocks. On the open-source edition, a spawned backend whose Gateway's ceiling comes from
central policy distribution takes its policy from the Gateway's cache and reloads it the
same way. Any other spawned backend on the open-source edition, or one that boots the
platform itself, keeps its first ceiling until it restarts. So does a backend started
while its Gateway had no central ceiling: restart the app once the Gateway's ceiling
comes from the central source again. The names raise `PlatformCompositionError` when
the host's edition cannot be composed on their first call, so refuse the action when one
does; a later rebuild that fails keeps the policy already in force. On an older
Gateway, an edition host other than the open-source one raises that error from those
names unless your backend booted the platform first. Feature-detect the package, and
keep your own refusal when it is absent or older than level 7:

```python
import importlib

def backend_sdk():
    try:
        sdk = importlib.import_module("kiro_crew.apps.backend_sdk")
    except ImportError:
        return None
    return sdk if getattr(sdk, "SDK_LEVEL", 0) >= 7 else None

def read_attachment(path: str, root: str) -> bytes | None:
    sdk = backend_sdk()
    if sdk is None or sdk.is_sensitive_path(path):
        return None  # no gate to ask, or the gate refused: do not read it
    return sdk.read_bytes_nofollow(path, within_root=root, max_bytes=5_000_000)
```

A name added after level 7 is feature-detected by name as well, since the level alone
does not say which batch member a host has: `getattr(sdk, "copy_file_pinned", None)`
is `None` on a Gateway older than level 14. Keep your own refusal when it is. A keyword
added later, such as `max_output_bytes` (level 17), `extra_hidden_dirs` (level 18),
`hide_data_home_secrets` (level 21), `parent_dir_fd` on `atomic_write` (level 27),
`hide_data_home` (level 71), `reap_group` (level 82) or `hide_kiro_home` (level 94), is detected by the level: pass it only when `sdk.SDK_LEVEL` is at least that level, since an
older name raises `TypeError` for it.

To copy a whole file a person named into a private file, `copy_file_nofollow(path,
dest_dir)` (level 62) makes every check below for you, on Windows too. To copy it to a
name of your choosing, refuse when `supports_pinned_walk()` is
`False`, resolve the path once (`os.path.realpath`), check it with
`is_sensitive_path`, then pin its directory and copy through it:

```python
import os

def snapshot(sdk, path: str, into_dir: str, max_bytes: int) -> str | None:
    """Copy *path* into *into_dir*, a directory this request just created."""
    if not sdk.supports_pinned_walk() or sdk.is_reparse_point(path):
        return None  # no race-free open here, or a link at the name: refuse
    real = os.path.realpath(path)
    if sdk.is_sensitive_path(real):
        return None
    dst = os.path.join(into_dir, "copy" + os.path.splitext(real)[1])
    try:
        judged = os.stat(real)
        dir_fd = sdk.pin_parent(os.path.dirname(real), what="import source")
    except (sdk.PinnedPathRefusal, OSError):
        return None
    try:
        copied = sdk.copy_file_pinned(
            real,
            dst,
            dir_fd=dir_fd,
            name=os.path.basename(real),
            force_mode=0o600,
            max_bytes=max_bytes,
            expected_src_ident=(judged.st_dev, judged.st_ino),
        )
    except OSError:
        return None
    finally:
        os.close(dir_fd)
    return dst if copied else None
```

| Name | What it does |
|---|---|
| `is_sensitive_path(path)` | `True` when `path` is inside a location the Gateway never reads or writes (credential homes, its own policy files). Refuse on `True`. |
| `contains_sensitive_path(directory)` | `True` when such a location lies under `directory`. Check it before a bulk operation rooted there (`git add -A`, an archive, a recursive copy). |
| `is_sensitive_write_path(path)` | Level 60. `True` when `path` must not be written: every location `is_sensitive_path` refuses, plus the Gateway's runtime config files, which stay readable but are never written by tooling (its `config.json` among them). Ask it before you create or overwrite a file whose path someone else named, and refuse the write on `True`. |
| `write_tier_home_paths()` | Level 89. The Gateway's write-only tier: every path its file-edit gate refuses to write and leaves readable, as `$HOME`-relative rows with `/` separators (`.kiro/crew/config.json`, `.kiro/agents`), in the Gateway's order. It holds the Gateway's own rows, kiro-cli's permission-rule leaves while `mcp.protect_kiro_permission_rules` is on, and the rows the installed apps' declarations add: each `agentReadOnlyDirs` directory, the data directory of an app whose declaration does not read cleanly, and each manifest and retained record that holds an `agentReadOnlyDirs` or `credentialMasks` fence. A row under the data home is spelled at both default prefixes (`.kiro/crew` and `.kirocrew`) even when `KIROCREW_HOME` moves it. Use it to hide the folders of these rows from a sandboxed child that runs code you do not trust (`extra_hidden_dirs`), leaving out `harness_permission_leaves()`. Every row under the data home names a file your backend can already read there, and knowing a row lifts no fence. It reads what the write gate reads for the same answer (the owner's config and each installed manifest and record) and blocks, so call it off the event loop (`asyncio.to_thread`). Each call answers a new tuple of `str`. On a Gateway older than level 89, `getattr(sdk, "write_tier_home_paths", None)` is `None`. |
| `harness_permission_leaves()` | Level 89. The harness permission files on the write-only tier: each harness's `$HOME` permission files, then kiro-cli's permission-rule leaves, each row once, listed whether or not the rule-leaf fence is on. Leave these out of a mask you build from `write_tier_home_paths()`: their folders are whole harness config directories (`~/.claude`, `~/.kiro`), and hiding one hides the child's reads of it too. Each call answers a new tuple of `str`. On a Gateway older than level 89, `getattr(sdk, "harness_permission_leaves", None)` is `None`. |
| `WINDOWS_DEVICE_STEMS` | Level 21. The lowercase names Windows reserves for devices (`con`, `prn`, `aux`, `nul`, `com1` to `com9`, `lpt1` to `lpt9`), as a `frozenset`. A file or folder whose lowercased stem is one of them cannot be created on Windows, so refuse such a name. |
| `DENIED_ROOT_PARTS` | Level 17. The credential directory names (`.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker` today) the Gateway refuses as a component at any depth of a folder a person picks, as a `frozenset`. Check it on top of `is_sensitive_path`, which anchors these under the home directory, never instead of it. |
| `read_bytes_nofollow(path, *, within_root=None, max_bytes=None, within_root_is_canonical=False)` | The file's bytes, or `None` when refused. The path is resolved once, every link followed, and its real target is what is judged and read: a sensitive target, a link swapped in at the last component after that check, a hardlinked or non-regular file, or a file whose opened descriptor resolves outside `within_root` is refused. Raises `FileTooLargeError` past `max_bytes`. |
| `read_prefix_nofollow(path, n, *, within_root=None, within_root_is_canonical=False)` | Level 46. The first `n` bytes of the file, or `None` when refused, for the same reasons as `read_bytes_nofollow`: a sensitive real target, a link swapped in at the last component after the check, a hardlinked or non-regular file, or a file whose opened descriptor resolves outside `within_root`. A longer file is cut at `n` instead of raising `FileTooLargeError`, so it previews a file of any size; read `cap + 1` bytes to learn whether it was cut. A hardlinked file is refused whatever its length. `n` is an `int` of at least 0. Look it up with `getattr(sdk, "read_prefix_nofollow", None)` and refuse the preview when it is `None`. |
| `copy_file_nofollow(path, dest_dir)` | Level 62. Copies the file into a new owner-only file in `dest_dir` and returns its path, or `None` when refused, for the same reasons as `read_bytes_nofollow`: a link is followed and its real target is what is judged and copied, and the sensitive-path check is made on the opened file's own path, so a folder swapped for a link after that check cannot redirect it to a sensitive file. For media a library or a child process must read by name: nothing caps the size, the copy keeps the extension of the file opened, and the original is never opened again. It works on Windows too. Point `dest_dir` at a folder you own, delete the copy when done, and call it off the event loop. |
| `canonical_file_path(path)` | Level 14. The canonical path of `path`, every link followed, or `None` when the Gateway's file path gate refuses it: an empty path, a Windows UNC path outside the trusted roots, a Windows link the Gateway refuses, or a path whose real target is sensitive. It judges the name, not the file, so read the bytes with `read_bytes_nofollow` or through a descriptor you opened and checked, never a plain `open()` of the answer. It blocks: call it off the event loop. A host below level 14 has the package without this name, so look it up with `getattr(sdk, "canonical_file_path", None)` and refuse the path when it is `None`. |
| `atomic_write(path, content, *, fsync=False, mode=None, newline=None, restrict_to_owner=False, parent_dir_fd=None)` | Writes through a temp file and one rename, so a reader never sees a torn file. `restrict_to_owner=True` makes the file owner-only on every platform. `parent_dir_fd` (level 27) is a descriptor for `path`'s folder you pinned (`pin_parent`): the temp file is created and renamed relative to it, so a folder swapped in at the name after your check cannot redirect the write. Where `pinned_parent_replace_supported()` is `False`, or with `restrict_to_owner`, it raises `ValueError` instead of writing unpinned. |
| `ensure_owner_only_dir(path)` | `mkdir -p`, owner-only (`0700`) inside the data home and a plain `mkdir -p` elsewhere. |
| `restrict_to_owner(path)` | Level 21. Makes an existing file owner-only: `chmod 0600` on POSIX, an owner-only access list without inheritance on Windows. Raises `OSError` when that cannot be applied (on Windows, before anything is changed). For a new file, use `atomic_write(..., restrict_to_owner=True)`. On Windows a network path can block, so call it off the event loop. |
| `read_bytes_with_retry(path, *, max_bytes=None)` | Level 21. `Path.read_bytes()` that retries the Windows window where another program holds the file open for writing (`PermissionError`), off the event loop only. Any other error, `FileNotFoundError` included, is raised at once. At most `max_bytes` bytes are read, so pass your cap plus one and refuse a longer answer. It is a plain read of your own file and asks no gate: read a path a person named with `read_bytes_nofollow`. |
| `replace_with_retry(src, dst)`, `rename_with_retry(src, dst)` | Level 21. `os.replace` and `os.rename` with the same Windows retry, for a rename you stage yourself (`atomic_write` already uses it). On POSIX they are the plain calls. `rename_with_retry` keeps `os.rename`'s rules: Windows refuses an existing `dst` with `FileExistsError`, which is never retried, and POSIX replaces it, so use `rename_noreplace` when a move must never replace. |
| `mkdirs_owner_only(path)` | Level 22. `mkdir -p` where every directory it creates is owner-only (`0700`), wherever it is; an existing directory is left as it is. A plain `mkdir -p` on Windows. |
| `owner_only_opener_for(path)` | Level 22. An `opener` for `open(path, "a", opener=...)` that creates the file owner-only (`0600`) and refuses a link at the name, when `path` is inside the data home; `None` (a plain `open`) anywhere else. |
| `prepare_owner_only_sqlite(db_path)` | Level 22. Call it right before a write-capable `sqlite3.connect`: a missing database is created empty and owner-only, so SQLite's `-wal`, `-shm` and `-journal` files are owner-only too. Never raises; a no-op on Windows. Do not call it for a read-only open, since it creates the file. |
| `read_json_or(path, default, *, logger, what=None)` | Level 22. The parsed JSON of a small file, or `default` when it is absent or malformed. Any other read error also answers `default` and logs one warning on your `logger`, naming the error class and `what`, never the path or the content. |
| `supports_pinned_walk()` | Level 14. `True` when this platform can open a path relative to a directory descriptor without following a link. `False` on Windows: refuse a path the person named rather than open it by name. |
| `is_reparse_point(path)` | Level 14. `True` when `path` itself is a symlink or, on Windows, any reparse point (wider than `is_link_or_junction` there). A cheap first refusal at the name, not the guard. |
| `pin_parent(resolved_parent, *, what)` | Level 14. An open descriptor for an already-resolved directory, walked one component at a time without following a link. Raises `PinnedPathRefusal` for a component that is a link or not a directory. Close the descriptor yourself. Only when `supports_pinned_walk()` is `True`. |
| `copy_file_pinned(src, dst, *, dir_fd=None, name=None, force_mode=None, max_bytes=None, expected_src_ident=None, on_skip=None, on_created=None)` | Level 14. Copies one file from a descriptor judged before a byte is read, opened through `dir_fd` + `name` when given. `True` when copied; `False` when refused, with `on_skip(reason, src)` told `"symlink"`, `"not_regular"` (a hardlinked or non-regular file), `"identity_changed"` (not the inode `expected_src_ident` names, or a file renamed over on every open) or `"too_large"` (over `max_bytes`, checked before and while copying). `dst` is created exclusively and never overwritten (`FileExistsError`), so put it in a directory you just created. `on_created` gets the copy's `fstat`. Other `OSError`s propagate. It does not check sensitive paths: call `is_sensitive_path` first. |
| `fd_real_path(fd)` | Level 14. Where an open descriptor really is, from the kernel, or `None` when that cannot be read. Treat `None` as a refusal. |
| `PinnedPathRefusal` | Level 14. Raised by `pin_parent`. It subclasses `Exception`, not `OSError`. |
| `open_file_no_reparse(path, *, nonblocking=False)` | Level 21. A read-only descriptor for a regular file, refusing a link at its final name in the open itself (`O_NOFOLLOW` on POSIX; on Windows the link itself is opened and refused), with `OSError` (`ELOOP`). `nonblocking=True` adds `O_NONBLOCK` on POSIX, so you can refuse a FIFO with `fstat` before a read waits. It holds no policy: ask `is_sensitive_path` first. Close it with `os.close`. |
| `rename_noreplace(src, dst, *, src_dir_fd, dst_dir_fd)`, `RENAME_NOREPLACE_AVAILABLE` | Level 21. Renames `src` to `dst`, both relative to directory descriptors you opened (from `pin_parent`, say), and never replaces an existing `dst` (`FileExistsError`). Where the host or filesystem cannot do that atomically it raises `NotImplementedError`; `RENAME_NOREPLACE_AVAILABLE` is `False` on such a host (always on Windows). Never fall back to checking for `dst` and then renaming. |
| `scrub_outbound(text)` | The same pass as [`ctx.scrub.outbound`](#content-scrubbing-ctxscrub), with the same rules: send only `.text`, and do not send when it raises. |
| `redact_local_paths(text)` | Level 21. `(redacted, notes)`: `text` with every absolute host path (`/home/...`, `C:\...`, a UNC share) replaced by `[redacted-path]`, the pass the Gateway runs on an error before it reaches a browser. Each note counts one path's length and quotes none of it. It removes paths, not credentials, so text you send off the machine still goes through `scrub_outbound`. |
| `redact_log_line(text)` | Level 96. `text` redacted the way the Gateway redacts its own log lines: credentials and exfiltration URLs are masked in full whatever the owner's redaction setting. Cut the result to length, never the input, so a cut cannot leave part of a credential. The pass is the installed platform policy, an edition's extra patterns included, or the public pass when none is installed; when the policy cannot be composed it returns `<withheld: redaction unavailable>` instead of raising. For log lines only: text you send off the machine goes through `scrub_outbound`. On an older Gateway, `getattr(sdk, "redact_log_line", None)` is `None`. |
| `iter_fence_spans(text)` | Level 21. The `(start, end)` character spans of `text` inside fenced code blocks, delimiter lines included; a fence left open runs to the end. The Gateway's own fence rule, so you need no copy of it. |
| `iter_credential_matches(text)` | Level 17. Each credential-shaped run in `text`, as `re.Match` objects on `text`, from the Gateway's own credential scan; `any(iter_credential_matches(text))` is the yes-or-no answer. It matches more than redaction masks (an AWS access key ID, say), so use it to refuse serving or uploading content, and `scrub_outbound` for text you send. |
| `CREDENTIAL_PLACEHOLDER` | Level 17. The text the Gateway writes where it removed a credential (`"[REDACTED: credential]"` today). Write it where your app removes a credential itself, so the two read the same. |
| `contains_exfiltration_url(text)` | Level 17. `True` when a URL in `text` looks like it carries data out by the Gateway's rules (a long, encoded or random-looking query, or a credential in the URL), whatever its host. Only the answer is given, never which URL. It raises when the Gateway's policy cannot be read: refuse the text then. |
| `contains_credential_finding(text)` | Level 22. `True` when the Gateway's pre-publish scan finds a credential in `text` that no override clears: the check its own deploy blocks on. It catches more than `iter_credential_matches` (a private-key header, vendor API key shapes, a base64-encoded AWS key id), so use it before you publish or share content. Only the answer is given, never what matched. |
| `sanitize_json_values(value)` | Level 22. A copy of decoded JSON with every string, keys included, through the Gateway's hidden-character sanitizer. An escape such as `\u200b` only becomes a hidden character after `json.loads`, so pass a body a caller sent through this before you act on it. |
| `audit_log(app_name=None)` | The same writer as [`ctx.audit`](#audit-events-ctxaudit). Without a name it uses `KIROCREW_APP_NAME`, which a spawned backend always has; with neither it raises `LookupError`. `record(...)` never raises. Its `record_or_raise(...)` (level 17) writes only when the name is the one the Gateway set (no `app_name`, or the same as `KIROCREW_APP_NAME`) and raises `LookupError` otherwise. Its `record_tool_invocation(...)` (level 92) follows the same rule for every row: a writer for another name writes none, and raises `LookupError` for a critical one. |
| `run_sandboxed(argv, *, mode="standard", env=None, strip_python_env=False, **run_kwargs)` | Runs `argv` to completion in the Gateway's OS sandbox, with its resource limits and a scrubbed environment, and returns a `subprocess.CompletedProcess`. `run_kwargs` are the `subprocess.run` keywords that shape stdio, the working directory and the result (`input`, `capture_output`, `timeout`, `check`, `cwd`, `stdin`, `stdout`, `stderr`, `text`, `encoding`, `errors`, `universal_newlines`, `bufsize`); any other keyword raises `TypeError` and starts nothing. Past `timeout` the child is killed (its whole tree on Windows), but a POSIX descendant that outlives it is not: use `run_sandboxed_async` for a child that leaves work running in the background. `mode` is `"standard"`, `"strict"` or `INSTALL_SANDBOX_MODE` (level 69); anything else raises `ValueError`. Raises `SandboxUnavailableError` when the host cannot sandbox the child, and then no child starts. |
| `run_sandboxed_async(argv, *, mode="standard", env=None, strip_python_env=False, input=None, timeout=None, cwd=None, max_output_bytes=None, reap_group=False)` | The same for an event loop, with stdout and stderr captured as bytes. The child starts in its own process group, so past `timeout`, or on a cancel, the child and its descendants are killed, a descendant that outlived the child included (one that called `setsid()` is outside the group), and `subprocess.TimeoutExpired` (or the cancel) is raised. `max_output_bytes` (level 17) keeps at most that many bytes of each of stdout and stderr: once either passes it, the child is stopped the same way and `OutputLimitExceeded` is raised. While a capped run stops, on any of those exits, what is still written to its pipes (by a descendant that left the group, say) is read in bounded chunks and dropped, so the run keeps no more than the cap. It must be a positive `int` (anything else raises `ValueError` and starts nothing); `None` keeps everything. `reap_group=True` (level 82) kills the child's process group when the child exits normally too, before the call returns, so nothing the child left running in its group outlives the call: the pipes are read while the child runs, the group is killed at its exit, and what is left in the pipes is then read to their end under what remains of `timeout`, so a process left holding a pipe ends with the group rather than turning the run into a timeout. One that called `setsid()` is still outside the group. It must be a `bool` (anything else raises `TypeError`), and `True` raises `ValueError` on Windows, where the child has no process group of its own; both start nothing. |
| `OutputLimitExceeded` | Level 17. Raised by `run_sandboxed_async` past `max_output_bytes`, after the child was stopped. A `subprocess.SubprocessError` with `limit`, and `stdout` and `stderr` holding what was kept. |
| `minimal_env(**extra)` | Level 17. Your process's environment cut to location hints (`PATH`, `HOME`, the locale, temp and per-user directories, the SSH agent socket and a few tool homes), plus `extra`: the base environment the Gateway gives its own install and build children, without API keys, tokens or cloud credentials. Pass it as `env` to `run_sandboxed`. |
| `git_hook_disable_args(cwd, *, mode="standard", env=None, git=None)`, `git_hook_disable_args_async(...)` | Level 17. The `-c hook.<name>.enabled=false` entries for every hook a repository defines in its config (git 2.54 and later run these, and `core.hooksPath` does not stop them), its initialized submodules' included, then the pins that stop submodule recursion. Put them before the subcommand of a git you run with `run_sandboxed` at the same `mode` and `env`. The names are listed by a git that runs in the sandbox at that `mode`. `git` (level 70; check `SDK_LEVEL >= 70`, since an older Gateway raises `TypeError` for it) is the absolute path of the git your real call runs, and the listing runs that program, still in the sandbox at that `mode` and `env`; `None` runs `git` by name, and anything but the absolute path of an existing regular executable file raises `ValueError` before a git starts. Raises `GitHookScanError` when they cannot be listed safely, a listing the sandbox launcher did not start included (from level 70; before it such a listing read as no hooks), and `SandboxUnavailableError` when the host cannot sandbox the listing: refuse the git call on either. The sync form blocks, so call it off the event loop. |
| `GitHookScanError` | Level 17. Raised by the two above. `git_stderr` is the listing's own stderr when it ran and refused (git's, or from level 70 the sandbox launcher's when the launcher did not start git), else `None`. |
| `git_hook_disable_args_unsandboxed(cwd, *, env=None, git=None)` | Level 98. The same `-c hook.<name>.enabled=false` entries and submodule-recursion pins as `git_hook_disable_args`, for a git your backend runs in its own process rather than with `run_sandboxed`: the names are listed by a git started in your process with `env` (your process's own environment when `None`), never in the sandbox, so the listing reads what your git call reads. Pass the `env` and `git` your real call uses; `git` is checked as for `git_hook_disable_args`, and `None` runs `git` by name. There is no `mode`. Raises `GitHookScanError` when the names cannot be listed safely (git refused the listing of `cwd` or did not answer in time, a name cannot be passed as an override, or more than 256 names or nested repositories): refuse the git call on it. Returns the pins alone when `cwd` is not a directory or the program cannot be found, where your call cannot run either. It blocks, so call it off the event loop. On a Gateway older than level 98, `getattr(sdk, "git_hook_disable_args_unsandboxed", None)` is `None`. |
| `worktree_probe_failure_is_empty_scope(gitdir, base)` | Level 21. After a `git config --worktree ...` probe FAILED, whether it only met the empty worktree scope: `True` only when `config.worktree` is absent under `gitdir`, the raw, unstripped output of `git rev-parse --absolute-git-dir` (or `""` when that failed; `base` anchors a relative one). Anything else answers `False`, so keep your refusal. Run the probe first and ask this after, never the other way round. It runs one `lstat`: call it off the event loop. |
| `sandboxed_argv(...)`, `sandboxed_argv_async(...)` | Only the preparation, `(argv, env, cleanup)`, for a child whose output you stream yourself. Start the `sandboxed_argv_async` plan with `spawn_limited` (level 75), or run that argv with that env yourself, without the resource limits, and delete `cleanup`, when it is not `None`, after the child exits. |
| `spawn_limited(plan, *, profile="tool", stdin=DEVNULL, stdout=None, stderr=None, cwd=None, start_new_session=True)` | Level 75. A coroutine. Starts the child `plan` prepared, in its sandbox, under the Gateway's resource limits, and returns the `asyncio.subprocess.Process`, so you read its pipes yourself. `plan` is exactly what `sandboxed_argv_async` returned, started once and not changed: anything else (a list or tuple you built, the `sandboxed_argv` answer, a copy, a pickle, a subclass) raises `TypeError`, and a plan whose list or dict you changed, or one already started, raises `ValueError`; prepare again for a second child. `profile` is `"tool"` or `"build"` (a higher open-file limit for builds); any other name raises `ValueError`, and no limit is ever higher than your own process's. `stdin` is `DEVNULL`, `PIPE` or `None` (your own); `stdout` and `stderr` are `None`, `PIPE` or `DEVNULL`, and `stderr` may be `STDOUT`; a descriptor or a file raises `TypeError`. `start_new_session=True` starts the child in a process group of its own, which `kill_and_reap(proc, tree=True)` needs. Every argument is checked first, so a refused call leaves the plan usable, and nothing starts on any refusal. Delete the plan's `cleanup` after the child exits. Do your own work between `sandboxed_argv_async` and `spawn_limited` if you need to (renew a lease, say). On a Gateway older than level 75, `getattr(sdk, "spawn_limited", None)` is `None`. |
| `spawn_python(script, args, *, sha256, env=None, profile="tool", stdin=DEVNULL, stdout=None, stderr=None, cwd=None, start_new_session=True)` | Level 87. A coroutine. Starts your process's own Python (`sys.executable -I`) on the file `script` with `args` after it, and returns the `asyncio.subprocess.Process`, so you read its pipes yourself. The child reads the file once and runs it only if its SHA-256 is `sha256` (64 lowercase hexadecimal digits, as `hexdigest()` writes them); otherwise it exits with status 1 and one line on stderr, and none of the file runs, so write the file, hash what you wrote and pass that. The file runs as `python -I script` runs it, in the module registered as `sys.modules['__main__']`: the `if __name__ == "__main__":` guard holds and a top-level function or class pickles, so `multiprocessing` works under every start method. The hash covers the bytes the child starts from; a file the program reads later is read from disk, as its imports are: its own file, or a `multiprocessing` child under spawn or forkserver that re-runs it. A relative `script` is made absolute in your process first. The child runs at the calling process's own confinement: in a spawned backend, your backend's sandbox and limits, never above them; in any other process, that process's own. No Kiro Crew module calls it, and it is not prepared through the sandbox chokepoint. `profile`, `stdin`, `stdout`, `stderr`, `cwd` and `start_new_session` are checked as `spawn_limited` checks them; `env` is a dict of `str` to `str`, or `None` for `minimal_env()`. Every argument is checked first, and nothing starts on any refusal. `kill_and_reap(proc, tree=True)` takes the process. On a Gateway older than level 87, `getattr(sdk, "spawn_python", None)` is `None`. |
| `configured_sandbox_mode()` | Level 22. The sandbox tier the operator set for the agent (`agent.sandbox`: `"auto"`, `"standard"`, `"cc"`, `"strict"` or `"off"`), with the Gateway's safe fallback when the config cannot be read. It reads the config, so call it off the event loop. |
| `stricter_sandbox_mode(mode, floor)` | Level 48. The stricter of the tier `mode` and the tier `floor`, by the Gateway's own name for it: `mode` raised to `floor` when it is looser, in the Gateway's strictness order (`off`, `standard`, `cc`, `strict`), so a tier added there is ordered for you too. A `mode` the order does not know is raised to `floor`, `auto` reads as `standard`, and on a build that cannot run `off` an `off` reads as the shipped tier. The answer can be a tier the spawn names do not take by name: they take `standard` and `strict`, and `cc` lies between them, so run your child at `strict` for any answer stricter than `standard`, or pass `INSTALL_SANDBOX_MODE` (level 69), which runs it at the install's own tier, `cc` included. `floor` is a tier of that order or `auto`; anything else raises `ValueError`, and a non-`str` argument `TypeError`. To run a child at least as strictly as the agent, ask `stricter_sandbox_mode(effective_sandbox_mode(configured_sandbox_mode()), "standard")` and spawn at `standard` when that is the answer and at `strict` otherwise; from level 69, `mode=INSTALL_SANDBOX_MODE` does that resolution for you on each spawn, at `cc` when that is the answer. It reads nothing and starts nothing. |
| `INSTALL_SANDBOX_MODE` | Level 69. A `mode` for `sandboxed_argv`, `run_sandboxed`, their async forms, `start_sandboxed_child` and `git_hook_disable_args` that names no tier: on each spawn the Gateway runs the child at the install's own one, the operator's `agent.sandbox` raised to the governed minimum, and to `standard` when that is `off`. No argument of yours picks the tier, the hidden paths are checked against the tier that runs, and the environment is scrubbed as for a named tier. It raises as `effective_sandbox_mode` does when the policy of a governed host cannot be read, and starts nothing then. A child cannot leave the sandbox your process runs in: a spawned backend runs in one, at `standard` unless a governed minimum raises it, and a child it starts runs in that sandbox. When that sandbox's tier is looser than the install's (an install at `strict`, say), or is not known and the install's is above `standard`, the spawn raises `SandboxUnavailableError` and starts nothing, where a named `strict` would run the child in that looser sandbox with only the stricter tier's environment scrub added, not its `.aws` and `.kube` masks. The hook listing and your real git call each resolve the install mode when they spawn. Pass the constant, not its value, and feature-detect it with `getattr(sdk, "INSTALL_SANDBOX_MODE", None)`: an older Gateway refuses the mode. |
| `effective_sandbox_mode(mode)` | Level 22. The tier the Gateway really applies for `mode` on this host: `mode` raised to the governed minimum when there is one. Ask it when a refusal of yours depends on whether the agent is sandboxed, as `effective_sandbox_mode(configured_sandbox_mode())`. It raises when the policy of a governed host cannot be read: refuse then. Call it off the event loop. |
| `extra_hidden_dirs=[...]` on `run_sandboxed`, `run_sandboxed_async`, `sandboxed_argv` and `sandboxed_argv_async` | Level 18. More files and folders to hide from the child, on top of everything the sandbox mode already hides; nothing the mode hides can be shown by it. A relative path is resolved against your process's working directory. A path that is, holds or sits in one of the Gateway's policy files or the other data-home files sandboxed code must read (`security_policy.json`, `profiles`, the data home itself) raises `ValueError`, because hiding a policy file switches it off rather than protecting it. When the host cannot apply the paths to this child (no sandbox, or your backend is itself already sandboxed) it raises `SandboxUnavailableError`. On every refusal nothing starts. |
| `hide_data_home_secrets=True` on `run_sandboxed`, `run_sandboxed_async`, `sandboxed_argv` and `sandboxed_argv_async` | Level 21. Hides the Gateway's own secrets from the child: every path on the list the Gateway's file tools refuse to read or write (the credential folders such as `~/.aws` and `~/.ssh`, and the data home's secret files such as `.env`, `.local_secret` and `sel_hmac.key`), at the data home's default location and where it actually is, and every other data-home file sandboxed code reads, the ones holding a token among them. Only the four policy files (`security_policy.json`, `profiles`, `admission_policy.json`, `computer_use.json`) stay readable to the child, and are never writable. The list is the Gateway's, read when you spawn, so a path it adds later is hidden too. It only hides, and goes with `extra_hidden_dirs`. Pass a `bool`; anything else raises `TypeError`. When the host cannot apply the paths to this child it raises `SandboxUnavailableError`, as for `extra_hidden_dirs`. Use it for a child that reads files it did not choose, such as a compiler running a document from anywhere. |
| `hide_data_home=True` (or `ctx`) on `run_sandboxed`, `run_sandboxed_async`, `sandboxed_argv`, `sandboxed_argv_async` and `start_sandboxed_child` | Level 71. Hides the Gateway's whole data home from the child, everywhere it is reached (where it actually is, its `apps` folder, and the default `~/.kiro/crew` and `~/.kirocrew`), and everything `hide_data_home_secrets=True` hides, which it implies: the chats, the memory, the other apps and every secret. Only the four policy files stay readable to the child, and are never writable; on Linux the child reads them as they were when it started, so a long-lived child from `start_sandboxed_child` sees a policy change once it is started again. On a name that takes `cwd` (every one but `sandboxed_argv` and `sandboxed_argv_async`), the working folder stays readable and writable when it is strictly inside your own `data_dir` (`ctx.data_dir / "scratch"`, say), and the child starts in it as resolved; the rest of `data_dir`, its parents and its other folders included, stays hidden. Pass `ctx` from an in-process backend, or `True` from a spawned one, so the Gateway knows whose `data_dir` it is; a `ctx` whose `data_dir` is not the one the Gateway keeps for that app raises `ValueError`. A `cwd` that is `data_dir` itself or anywhere else in the data home, holds `..`, leaves `data_dir` through a link, holds or sits in a path the Gateway hides or keeps read-only, or is not a folder raises `ValueError`, and so does a folder replaced between the check and the start. A `cwd` outside the data home is used as resolved. When the host cannot apply the mask (no sandbox backend, as on Windows, or a data home reached through a link the sandbox masks by name) it raises `SandboxUnavailableError`. Nothing starts on any refusal. Pass a `bool` or your `ctx`; anything else raises `TypeError`. Use it for a child that runs commands you did not write, in a scratch folder of your own. |
| `hide_kiro_home=True` on `run_sandboxed`, `run_sandboxed_async`, `sandboxed_argv`, `sandboxed_argv_async` and `start_sandboxed_child` | Level 94. Goes with `hide_data_home`, and hides kiro-cli's own folders from the child as well: `~/.kiro`, and the folder `KIRO_HOME` names when it is set to one the Gateway accepts, each when it is a folder. Its settings, agents, sessions and everything else in them are hidden, programs installed there included, so the child cannot run one of them; run a program from another folder. The four policy files of every data home inside those folders stay readable to the child, and are never writable, as with `hide_data_home`. A `cwd` inside those folders is judged as one in the data home: it must sit strictly inside your own `data_dir`. A `KIRO_HOME` that is, or holds, your home folder raises `SandboxUnavailableError`, and so does a `~/.kiro/crew` that is a link to the Gateway's data home. Without `hide_data_home` it raises `ValueError`, and anything but a `bool` raises `TypeError`. Nothing starts on any refusal. A folder `extra_hidden_dirs` names is checked as before, so `extra_hidden_dirs=[~/.kiro]` is still refused; use this keyword instead. |
| `kill_and_reap(proc, *, timeout=None, tree=False, grace=None)` | A coroutine. Kills a child and its descendants and waits for it, for a `communicate()` you abandoned on a timeout or a cancel. On POSIX the descendants are reached through the child's own process group, so start it with `start_new_session=True`; a descendant that outlives an already-reaped child is not reached. `run_sandboxed_async` covers that case itself. `tree=True` (level 75) takes only a `Process` that `spawn_limited` returned, or from level 87 one `spawn_python` returned, and raises `TypeError` for anything else, a pid included, before it signals anything. On POSIX, while the child runs, it lists the child's descendants first, each tied to its start, and only from the child that start started (a pid that has since gone to another process is never walked into a kill), then kills each one only while its pid still names that process, then the child and its group, so a descendant that left the group (`setsid()`) is ended too and stops holding the pipes. A POSIX child already reaped is only reaped again, so call it while the child runs, on your timeout or cancel. On Windows it ends the child's whole tree through exact process handles, even after the child exited. A `tree` that is not a `bool` raises `TypeError`. The pin tool does not count the keyword, so check `sdk.SDK_LEVEL >= 75` before you pass it; an older Gateway raises `TypeError`. `grace` (level 101, seconds, with `tree=True` only) sends SIGTERM first, for a child that can clean up on it: on POSIX, for a child started with `start_new_session=True` and still running, the child's process group gets SIGTERM, the stop waits up to `grace` for the group to empty and the child's pipes to close, then sends SIGKILL to what is left of the group and to each descendant outside it, and reaps the child. It waits on the group, not the child, so a child that ends on SIGTERM does not leave a group member that ignored it running. A child not in a group of its own, one already reaped, and every child on Windows are stopped as without `grace`. The stop is shielded from a cancel, so a cancel waits for it. A `grace` that is not an `int` or `float`, or one without `tree=True`, raises `TypeError`, and a negative or non-finite one raises `ValueError`, before anything is signalled. The pin tool does not count `grace` either, so check `sdk.SDK_LEVEL >= 101` before you pass it. |
| `is_link_or_junction(path)`, `first_linked_ancestor(path)` | A symlink (or Windows junction) at `path`, or the first linked ancestor above it. |
| `rmtree_force(path)` | Removes a tree, read-only files included; `True` when it is gone. Never raises. |
| `file_lock(fd, *, exclusive=True, required=False, wait=True, timeout=None, win_offset=0)` | A lock for a `with` block. It raises rather than run the block unlocked, so call it from a worker thread when it may wait. On POSIX it is `flock`: advisory, on the whole file. On Windows it is mandatory on one byte, `win_offset` (byte 0 by default): while it is held, no other handle, in your process or another, can read or write that byte. So lock a dedicated lock file (`open_lock_file`), or, to lock a data file itself, pass a `win_offset` far past any byte the file will ever hold and any range a reader will ask for, since Windows checks a read against the range it asks for, past the end of the file included (the Gateway's own log appends use `1 << 30`); otherwise a read that reaches the locked byte, such as any read from the start of the file, fails with `PermissionError` while you hold it. Every holder of one file must pass the same `win_offset`. The Windows lock moves `fd`'s file position to that byte when it is taken and released, so seek before you read or write through `fd`, inside the block or after it. POSIX ignores `win_offset`. The pin tool counts `win_offset` at level 126; an older Gateway raises `TypeError`. |
| `open_lock_file(path, *, create=True)` | Level 22. A `with` block that yields a lock file's descriptor for `file_lock`, opened read-write and never truncated, and closes it after. A missing file is created owner-only; with `create=False` an absent one raises `FileNotFoundError`. The folder must exist. |
| `open_create_or_existing(path, flags, mode=0o600, *, dir_fd=None)` | Level 22. Opens `path`, creating it when absent, so two processes that race to create it both get the same file. `flags` carries everything but the create bits. Returns the raw descriptor; close it yourself. |
| `stat_owned_by_current_user(st)` | Level 22. `True` when the `os.stat_result` you hold (an `fstat` of an open descriptor) is owned by your process's user. Always `True` on Windows, which reports no owner there. |
| `IS_WINDOWS`, `IS_MACOS`, `IS_LINUX`, `IS_POSIX` | The platform flags. |
| `blocking_pool(max_workers, thread_name_prefix)` | Level 68. A new thread pool of your own (a `concurrent.futures.ThreadPoolExecutor`) for the blocking calls your backend hands off its event loop, such as a `git` or service-manager command: `await loop.run_in_executor(pool, fn, *args)`. It is the Gateway's own pool class: its `submit` only queues the call and never waits while a worker thread starts. The stdlib pool's `submit` holds one lock shared by every pool in the process while it starts a worker, and on a Windows host near its memory commit limit that start can take seconds, so a hooks backend that submits from the Gateway's event loop could stall the loop for that long and get the Gateway stopped by its stall watchdog. Each call builds a new pool, never one the Gateway uses itself, so while the Gateway runs a call of yours that hangs takes up only your own threads. Pass it to `run_in_executor` and never make it the loop's default executor (`loop.set_default_executor`): an in-process app runs on the Gateway's loop, and once your pool is shut down every `asyncio.to_thread` call and DNS lookup of the Gateway would be refused. Building it starts its first worker thread, so build it once when your backend loads, and shut it down when your app stops (`pool.shutdown(wait=False, cancel_futures=True)` in `on_shutdown`): a call already running finishes and one still queued is cancelled, and with `cancel_futures=False` the queued calls run first. Shutting down without `wait` does not let the process exit past a call still running: at exit the process waits for it, as it does for the Gateway's own pools, so a call that never returns holds the exit. Give each blocking call a timeout of its own. `max_workers` is an `int` from 1 to 32 and `thread_name_prefix` a non-empty printable `str` of at most 64 characters (your threads are named `<prefix>_<n>`); anything else raises `TypeError` or `ValueError` and builds nothing. On a Gateway older than level 68, `getattr(sdk, "blocking_pool", None)` is `None`. |
| `awake_now()` | Level 22. Now, in seconds, on a clock that stands still while the computer sleeps (`time.monotonic` counts the sleep on Windows). Measure a heartbeat gap on it, so a laptop that slept does not look like a stalled job. Only the difference between two readings means anything. |
| `address_covers_loopback(address)` | Level 18. `True` when a listener bound to `address` answers a connect to `127.0.0.1`: `127.0.0.1` (also in its `::ffff:` spelling) and the wildcards `0.0.0.0`, `*` and `::`. `::1` answers `False`. It only reads the string you pass. |
| `trusted_git_bin()` | Level 18. The `git` the Gateway itself runs, found only in the fixed system directories (and Git for Windows' install folders), never through `PATH`, or `None`. Treat `None` as "do not run git"; never fall back to a bare `"git"`. |
| `trusted_system_bin(name)` | Level 18. `name` found only in the fixed system directories, never through `PATH`, or `None` (unavailable). For system tools such as `lsof` or `osascript`. |
| `vetted_executable(path)` | Level 46. `None` when the Gateway would refuse to run the executable at `path`, the check its own file search runs on the `rg` it found: a path that is not absolute, missing, not a regular executable file, inside the project checkout or workspace the agent writes, or owned by another account or writable by every account (the file or a folder above it); a Gateway running as root on POSIX; or anything the operator's strict provider-binary mode refuses. In a spawned backend the check reads the Gateway's own strict mode and workspace, which it is started with; a process the Gateway started that was not told the mode gets the strict rule. In a backend inside the Linux sandbox, which maps only the Gateway's own account, root's files read as another account's, so it answers `None` for every path there. Otherwise the path the Gateway would launch the same file by. It only refuses: it searches no `PATH` (pass what `shutil.which` found), starts nothing, and has no option that relaxes the check, so run what it accepts through `run_sandboxed` as any child. It blocks: call it off the event loop. On a host without it (`getattr(sdk, "vetted_executable", None)` is `None`), do not run the binary. |
| `provider_executable_candidates(executable)` | Level 52. The absolute paths to try for a provider CLI such as `glab` or `az`, in the order the Gateway tries them for its own: the well-known install paths first (on POSIX listed whether or not a file is there), then each `PATH` folder that holds the name, and no `PATH` folder when the operator's strict provider-binary mode is on. It only lists: pass each path to `vetted_executable` and run the first it accepts, as the Gateway does. A name that is empty or holds a `/` or `\` lists nothing; a name that is not a `str` raises `TypeError`. It stats folders: call it off the event loop. Run `gh` through [`ctx.github_cli`](#github-cli-ctxgithub_cli) instead, which runs it for you with the person's login. |
| `apply_session_bus_address(env)` | Level 52. Sets `DBUS_SESSION_BUS_ADDRESS` on the environment `env` you built for a provider CLI (`minimal_env` plus the CLI's own variables) the way the Gateway sets it on its own: the user's bus socket when there is one, otherwise the inert `disabled:` address, so the CLI never starts a bus and keyring daemon of its own that outlive it; on Windows the variable is removed. A value already in `env` is replaced. `env` is changed in place and returned; one that is not a `dict` raises `TypeError`. Call it right before the spawn. |
| `aws_executable()` | Level 60. The absolute path of the `aws` CLI the Gateway's own `aws` spawns run (your `PATH` first, then the usual install folders, where a copy only those folders find must pass the Gateway's provenance check), or `None` when there is none it would run: treat `None` as "not installed" and never fall back to a bare `"aws"`. It runs nothing. |
| `uv_executable()` | Level 18. The absolute path of a usable `uv` (the copy installed with Kiro Crew first, then an absolute `PATH` hit), or `None`: the `uv` the Gateway puts in an agent template's `{UV_BIN}`. |
| `nvm_version_bin_dirs()` | Level 18. Every existing nvm Node version `bin` folder, newest first, from `~/.nvm` and the XDG config folder, as a tuple. |
| `node_bin_dirs(*, refresh=False)` | Level 22. Every folder that holds a Node the Gateway would use, best first, as a tuple: the operator's override, the folder the Gateway's own Node setup recorded, then the newest version under each version manager. It searches the disk once per process, so call it off the event loop. `refresh=True` (level 72) searches again, so a Node installed since the first search (such as by `ensure-node.sh`) is found without a restart; the new answer is the one every later call in your process gets, `find_node_tool` included, and in a hooks backend the Gateway's own lookups too. Pass it after you install Node, not on every call. A value that is not a `bool` raises `TypeError`. The pin tool does not count the keyword, so check `sdk.SDK_LEVEL >= 72` before you pass it; an older Gateway raises `TypeError`. |
| `find_node_tool(name, base_path=None)` | Level 22. The absolute path of `node`, `npm` or `npx` from those folders, then `base_path` (your `PATH` when `None`), or `None` when Node is not installed. Absolute, since on Windows `npm` is `npm.CMD`, which cannot be started by its bare name. |
| `frontend_build_argv(repo, *, npm, git)` | Level 72. The argv of a child that builds and stages the dashboard of the Kiro Crew checkout `repo`: the Gateway's interpreter running the Gateway's own build, `npm run build` in `<repo>/website` and the stage into `<repo>/src/kiro_crew/static/dist`, both under the one lock every build and stage the Gateway starts holds, so a peer staging the same checkout never copies half of each build. It exits `0` when the new bundle is staged and `1` otherwise, with the reason on its output. Pass the `npm` to run (`find_node_tool("npm")`) and the git (`trusted_git_bin()`), so the child searches no `PATH`; each of the three is a `str` or path that names one place (absolute, with a drive on Windows), or it raises `TypeError` or `ValueError`. It reads no file and starts nothing, and it carries no environment: run it through `run_sandboxed_async` with the environment you build. The build, `npm` scripts included, runs inside that sandbox. Install the checkout's packages (`npm ci --prefix website`) first, in a step of your own. On a Gateway older than level 72, `getattr(sdk, "frontend_build_argv", None)` is `None`. |
| `running_package_dir()` | Level 72. The folder of the `kiro_crew` package your process loaded, resolved, as a `Path`: `<checkout>/src/kiro_crew` for a checkout installed editable, so its parents name the checkout whose code is running, or the package folder in `site-packages` for a wheel. To ask where another venv's interpreter would import Kiro Crew from, use `installed_package_origin`. It opens and starts nothing. On a Gateway older than level 72, `getattr(sdk, "running_package_dir", None)` is `None`. |
| `isolated_python_argv(*args, executable=None, force_isolation=False)` | Level 22. The argv for a Python child of the Gateway's own interpreter, with `-s` so a package in the user's site folder cannot shadow an import, such as `isolated_python_argv("-m", "pip", "install", ...)`; run the list yourself. An argv that already has `-s` or `-I` is kept. Pass `force_isolation=True` only when the child finds its imports through `PYTHONPATH` or a script path. It starts nothing. To run the Gateway's own `kirocrew` CLI, pass `"-P", "-m", "kiro_crew"` and its arguments, such as `isolated_python_argv("-P", "-m", "kiro_crew", "pod", "ls", "--json")`: the argv the Gateway gives its own CLI children, never a `kirocrew` found on `PATH`, with `-P` keeping the working directory off the import path. Run it through `run_sandboxed_async` with the environment you build (`minimal_env()`), so the CLI runs inside your own sandbox with only what you give it. |
| `reap_stale_tmp_packs(clone)` | Level 22. Removes git's orphaned `tmp_pack_*` files, left by a fetch that was killed, from the object store of a clone you own, once they are older than the Gateway's own threshold. Call it after a fetch that runs on a timer. Never raises; returns the paths it removed. |
| `checkout_filter_reason(repo)` | Level 22. The Gateway's own check before it creates a worktree: the name of a content filter driver (`filter.<name>.process`, `.smudge` or `.clean`) the repository's own config defines, which a checkout would run, or `"unreadable git config"` when that config cannot be read, or `""` when there is none. Refuse a `git worktree add` or `git checkout` on any answer but `""`. Its git runs through the Gateway's sandbox at the strict tier, and it takes no git binary. On a host with no sandbox backend it goes the way the Gateway's own check does: its git runs unsandboxed when `agent.sandbox_allow_unsandboxed_exec` allows it, and only when that is off or `config.json` is absent does it raise `SandboxUnavailableError`, with no git run. It blocks, so call it off the event loop. |
| `run_git_isolated(args, cwd, *, env=None, stdin=None, scan_git_stderr=False)` | Level 77. Runs `git <args>` in `cwd` the way the Gateway's own worktree route runs git in a repository an agent picked, and returns the finished `subprocess.CompletedProcess` with `stdout` and `stderr` as UTF-8 text; a non-zero exit is git's answer and is not raised. The git is the one from the fixed system folders (`trusted_git_bin()`), run by its absolute path inside the sandbox at the strict tier, with `core.hooksPath` pointed at the null device and `core.fsmonitor` off ahead of your arguments, every hook the repository defines in its config listed by that same git in the same sandbox and switched off, the Gateway's resource limits, a 120-second timeout (`subprocess.TimeoutExpired`) and `GIT_TERMINAL_PROMPT=0`, so no hook and no filesystem monitor the repository names runs. A program the repository's config names for one command (a checkout filter, `diff.external`, a textconv driver) still runs, inside the sandbox: ask `checkout_filter_reason(repo)` before a `worktree add` or `checkout`, and pass `--no-ext-diff --no-textconv` to a diff or a log with patches. Pass `args` as a list of strings (global options first, as on a command line); a `-c` you pass there is your own setting and comes after the Gateway's. `env` is the environment the credential scrub starts from, your process's own when `None`, and either way it loses `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, every `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>`, `GIT_TERMINAL_PROMPT` and every `KIROCREW_` name, so it cannot outrank what the Gateway sets. It also loses `GIT_CONFIG`, `GIT_DIR`, `GIT_COMMON_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE`, so the hook listing reads the same repository and config as the call. The repository is always the one at `cwd`: a `-C` or `--git-dir` in `args` points git at a repository whose hooks were not listed. `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_SYSTEM` and `GIT_CONFIG_NOSYSTEM` stay: they choose your own config files, which the Gateway's settings outrank, and a hook such a file defines is switched off too. `stdin` is bytes written to git's input. When the hook listing fails the answer is exit 128 with the listing's one-line error, or with the listing git's own stderr under `scan_git_stderr=True`. There is no tier argument. It raises `SandboxUnavailableError` with no git run on a host with no sandbox backend, even where `agent.sandbox_allow_unsandboxed_exec` would let the Gateway's own call run git bare (every native Windows host), in a process already inside a sandbox below `strict` (a spawned backend, unless a governed floor makes it `strict`), and when the sandbox launcher refuses; `FileNotFoundError` when no git is in the fixed system folders; `TypeError` or `ValueError` for an argument of the wrong shape. It blocks, so call it off the event loop (`asyncio.to_thread`). On a Gateway older than level 77, `getattr(sdk, "run_git_isolated", None)` is `None`. |
| `nested_repo_driver_reason(repo, *, mode="standard", git=None)` | Level 81. The Gateway's own check for the nested repositories under `repo`: `git add`, `status` and a worktree `diff` start a child git in each initialized repository the index records as a gitlink, and that child runs any driver the nested repository's own config names (`filter.<name>.clean`, `diff.<name>.textconv`, `hook.<name>.command` and the rest), which no `-c` setting can switch off. It reads each nested repository's own config, includes followed, and any global or system `filter` or `diff` driver that repository's attributes bind, at most 8 levels and 256 repositories deep; the config of `repo` itself is not read, so vet it, and pin its attributes, yourself. Every git it runs is a read (`rev-parse`, `ls-files`, `config`, `check-attr`) inside the sandbox at `mode` (`"standard"`, `"strict"` or `INSTALL_SANDBOX_MODE`), with no hook, filesystem monitor or driver able to run. `git` is the git your real call runs, by its absolute path, as for `git_hook_disable_args`; `None` runs `git` by name. The answer is `""` only when every probe finished and found no driver. Otherwise it is a refusal: `repository declares <key>` (at most 120 characters, with any URL credential removed), `too many nested git repositories to check`, or `repository could not be fully checked for exec drivers` for a probe the sandbox did not start, a probe that timed out, a nested repository or an index of `repo` git cannot read, and a work tree your process cannot see. Refuse your git call on any answer but `""`. The answer holds only for a git call run at the same `mode` with the same `git`: `"strict"` hides folders `"standard"` shows, so the two can read different config. Its answer is for a git that runs in the sandbox at `mode`; a git started outside the sandbox can read files the sandbox hides. It raises `SandboxUnavailableError` with no git run on a host that cannot sandbox it unless `agent.sandbox_allow_unsandboxed_exec` allows unsandboxed git (every native Windows host needs that setting); `ValueError` for another `mode` or a `git` that is not the absolute path of an existing executable file, and `TypeError` for a `git` that is no path, before any git runs. It blocks, so call it off the event loop (`asyncio.to_thread`). On a Gateway older than level 81, `getattr(sdk, "nested_repo_driver_reason", None)` is `None`. |
| `nested_repo_driver_reason_unsandboxed(repo, *, git=None)` | Level 98. `nested_repo_driver_reason` for a git your backend runs in its own process rather than with `run_sandboxed`: the same walk, key table, bounds and refusals, with every probe git started in your process, never in the sandbox, so the answer is for the files your git call reads. `git` is checked as for `git_hook_disable_args`, and `None` runs `git` by name. There is no `mode`. The answer is `""` when every probe finished and found no driver, and also when git cannot list `repo` itself (not a repository, or an index git cannot read), since your call runs the same git there and starts no child. Otherwise it is a refusal, as for `nested_repo_driver_reason`: `repository declares <key>`, `too many nested git repositories to check`, or `repository could not be fully checked for exec drivers` for a probe that timed out and a nested repository git cannot read. Refuse your git call on any answer but `""`. A bad `git` raises `ValueError` (`TypeError` for a `git` that is no path) before any git runs. It blocks, so call it off the event loop (`asyncio.to_thread`). On a Gateway older than level 98, `getattr(sdk, "nested_repo_driver_reason_unsandboxed", None)` is `None`. |
| `locked_console_scripts(target_py)` | Level 55. For a Kiro Crew checkout you pull and rebuild: the venv's `kirocrew` console scripts beside the interpreter `target_py` that a reinstall cannot replace right now, as a list of paths. On Windows that is each `kirocrew*.exe` a running process holds; on every other platform it is `[]`. When it is not empty, `pip install -e .` would fail part way and leave the venv unable to import Kiro Crew, so sync the dependencies alone (`dep_sync_module_path`). It opens files: call it off the event loop. |
| `installed_package_origin(target_py)` | Level 55. Where the venv of the interpreter `target_py` imports Kiro Crew from, as an absolute path, or `None` when it cannot be found or the interpreter cannot be run. It runs `target_py` once, isolated, with a fixed probe that imports nothing of the package, in your own process: from a spawned backend it runs inside your backend's sandbox. It blocks: call it off the event loop. |
| `venv_not_mapped_to(origin, repo)` | Level 55. `None` when `origin` (the answer above) lies inside the checkout `repo`, else a sentence saying why that venv cannot be shown to serve it, `origin` of `None` included. Refuse the dependency install and show the sentence when it is not `None`: the venv serves another checkout, and installing into it would change what that checkout runs. |
| `dep_sync_module_path()` | Level 55. The path of the file the Gateway runs as its dependency-only sync, the step that stands in for `pip install -e .` when a console script is locked. Copy it into a fresh private folder before your merge, then run the copy by path, `[python, copy, repo, target_py]`, through your own sandboxed spawn (`run_sandboxed_async`); it imports only the standard library, so the copy needs no package around it, and it exits `0` when the dependencies are installed. Reading the path opens nothing. |
| `edition_configured()` | Level 55. `True` when this Gateway runs an edition's dashboard rather than the stock one. A rebuild you drive cannot recompose an edition, so on `True` skip the frontend build and its staging rather than replace the edition's dashboard with a stock one. A spawned backend gets the same answer as the Gateway. |
| `checkout_has_venv(checkout, *, require_stamp=True)` | Level 100. Whether the Kiro Crew checkout at `checkout` (a `str` or a path) has the venv `pod up` needs: its `kirocrew` program is present and, with `require_stamp=True`, was built from the `pyproject.toml` and `setup.cfg` at the checkout's `HEAD`. It is the same check `pod up`, `pod status --json` (`build`) and `pod ls --json` (`provisioned`) make, for any checkout you name, a worktree no pod runs from included. When git cannot answer (not a git checkout, an input not tracked at `HEAD`, no git in the fixed system folders) the answer is the presence check alone. Pass `require_stamp=False` for a venv you built yourself, which carries no stamp. It takes no pod name, unit or token and starts, stops or reads no pod. It reads files under the checkout and runs up to three read-only git commands in your own process, each bounded at 10 seconds, so call it off the event loop (`asyncio.to_thread`). A `checkout` that is not a `str` or a path, or a `require_stamp` that is not a `bool`, raises `TypeError`, and an empty path or one holding NUL raises `ValueError`. On a Gateway older than level 100, `getattr(sdk, "checkout_has_venv", None)` is `None`. |
| `checkout_has_dist(checkout)` | Level 100. Whether the Kiro Crew checkout at `checkout` has the dashboard bundle `pod up` needs: `src/kiro_crew/static/dist` is a folder whose build record names the `website/` tree at the checkout's `HEAD`, the same check `pod up`, `pod status --json` and `pod ls --json` make. With no build record, or when git cannot answer, the answer is the presence check alone. It takes no pod name, unit or token, runs one read-only git command in your own process, bounded at 10 seconds, so call it off the event loop, and raises as `checkout_has_venv` does for a `checkout` of the wrong shape. On a Gateway older than level 100, `getattr(sdk, "checkout_has_dist", None)` is `None`. |
| `agent_template_host_values()` | Level 18. `{"{UV_BIN}": ..., "{HOST_PATH}": ..., "{PATH_SEP}": ...}`: what the Gateway renders for the agent-template placeholders that name no app, from the same function its renderer calls, with a value it cannot compute left out. `{APP_ROOT}` and `{APP_DATA}` are your own checkout and `ctx.data_dir`. |
| `verified_download(url, dest, *, sha256, size)` | Level 20. In a spawned backend, the same call as [`ctx.verified_download`](#verified-download-ctxverified_download), into the data directory of the app the Gateway spawned (`KIROCREW_APP_NAME`). It takes no app name, and raises `LookupError` outside a spawned backend. |
| `VerifiedDownloadError` | Level 20. Raised by the verified download when nothing was installed. An `OSError`. |
| `start_sandboxed_child(argv, **options)` | Level 29. In a spawned backend, the same call as [`ctx.start_sandboxed_child`](#sandboxed-children-ctxstart_sandboxed_child), for the app the Gateway spawned (`KIROCREW_APP_NAME`): a long-lived program in the sandbox whose output you read a line at a time and whose `stop()` ends only its own tree. It takes no app name, and raises `LookupError` outside a spawned backend. |
| `SandboxedChild` | Level 29. What `start_sandboxed_child` returns: `read_line()`, `wait()`, `stop()`, `returncode`, `stop_reason` and `dropped_lines`, and nothing that names a process or a port. |
| `SandboxedChildRefused` | Level 29. Raised when the grant, your app's enable or the host refuses a start; `.reason` says which. A `PermissionError`. |
| `JobError`, `UnknownJobKind` | Level 22. The classes [`ctx.job`](#durable-jobs-ctxjob) raises: `JobError` for a refused start, `UnknownJobKind` (a `JobError`) for a kind with no runner. |
| `SpawnError` | Level 22. The class [`ctx.spawn`](#background-agents-ctxspawn) raises. Back off when `.declined` is `True`; any other refusal is a fault that waiting does not fix. |
| `AWSError` | Level 61. The class [`ctx.aws_cli`](#aws-cli-ctxaws_cli) raises for a call the AWS CLI failed, the same object as `ctx.aws_cli.AWSError`, importable before a hook hands you a context. It also catches `ctx.aws_cli.HardeningFailed`, its subclass. A refusal (`ctx.aws_cli.Refused`) is a `PermissionError`. |
| `ArtifactNotFoundError`, `ArtifactValidationError` | Level 61. The classes [`ctx.artifact_library`](#artifact-library-ctxartifact_library)'s read raises for a missing or malformed slug, the same objects as `ctx.artifact_library.NotFound` and `.Invalid`. A refusal from `ctx.aws_profiles`, `ctx.artifact_library` or `ctx.host_exports` is a `PermissionError`. |
| `publish_denied_reason(request, provider_name)` | Level 22. Why publishing to your own destination `provider_name` is denied for this request, or `None`: the same decision the Gateway's own publish routes take (the policy ceiling for the request's session, then the operator's allowed destinations). It fails closed, and a refusal is always a non-empty string, so stop on any answer that is not `None`. It reads the policy from disk, so call it off the event loop. |
| `gitlab_hosts()` | Level 22. The self-managed GitLab hosts the operator listed (`dashboard.gitlab_hosts`), as written (`host` or `host:port`), as a `frozenset`; empty when there are none. `gitlab.com` is never in it. Use it to recognise a link or word a refusal, never to admit a host. Call it off the event loop. |
| `gitlab_ambient_token_allowed(host)` | Level 22. `True` only when the Gateway would let the unscoped GitLab token variables (`GITLAB_TOKEN` and its siblings) reach `host`, which today means `gitlab.com`: they carry no host binding, so a self-managed host authenticates through `glab`'s own per-host config. Drop those variables from a `glab` environment whenever it is `False`. It answers from the host name alone, as a `bool`, and never reads or logs a token. |
| `ui_language()` | Level 26. The dashboard's UI language as a BCP-47 tag the dashboard ships (`"de"`, `"zh-CN"`), read from the operator's setting by the same resolver the Gateway's own prompts use, or `""` when it is not known: the "follow the browser" default, an unshipped language, or a config that cannot be read. `""` is never English: add no language instruction then. It reads the config file, so call it off the event loop. |
| `normalize_ui_language_tag(value)` | Level 26. `value` when it is a language tag the dashboard ships, else `""`: the gate `ui_language` applies to the setting, for a tag a request hands you (the language the browser resolved). Check every such tag with it before it reaches a prompt. |
| `is_model_picker_id(value)` | Level 26. `True` when `value` has the shape of a model id the dashboard's model picker accepts (an alphanumeric first character, then the punctuation provider ids carry, no whitespace). A shape check for an id a person picked from [`ctx.model_list`](#model-list-and-agent-roster-ctxmodel_list-ctxagent_roster): whether the account can run it is a question only a session answers. |
| `pinned_parent_replace_supported()` | Level 27. `True` when `atomic_write` can write through a pinned parent here: the platform has `O_NOFOLLOW` and a descriptor-relative open and rename (not Windows). Ask it before you pin a folder for `parent_dir_fd`, and on `False` keep the folder chain open by name yourself. |
| `current_process_identity()` | Level 27. `(pid_domain, start_id)` of your process, the key the Gateway records beside a PID in its own run markers: the domain the PID is meaningful in (host name, plus the PID namespace on Linux) and the process's start identity, or `None` where the platform cannot read one. Store both with `os.getpid()` in a record your app writes. |
| `pid_identity_alive(pid, pid_domain, start_id)` | Level 27. Whether the process such a record names is still running: `True` for your own process or a live one whose start identity matches (or cannot be compared), `False` when the PID is gone or was reused by another process, and `None` when it belongs to a domain your process cannot see, another host or PID namespace. It reads and answers, and signals no process. A PID that is not a positive `int`, or a key part that is not a `str` or `None`, raises before anything is probed. |
| `CronStoreUnreadable` | Level 27. The class `ctx.cron` raises when the cron store could not be read (`raise_if_store_unreadable`, or a write it refused so the store's records are not overwritten), a `ValueError`. |
| `read_sealed_record(app_name=None)` | Level 54. In a spawned backend, your app's [sealed record](#sealed-record-ctxsealed_record) as a `dict`, or `None` when it has none: the record `ctx.sealed_record` writes. It reads the record of the app the Gateway named when it started your backend; `app_name`, when you pass it, must be that same name, and any other name, or a process the Gateway did not start, raises `LookupError`. There is no writer: only your in-process hooks write the record. It blocks: call it off the event loop. |
| `SealedRecordUnreadable` | Level 54. Raised by `read_sealed_record` and `ctx.sealed_record` when the record exists and cannot be read as one. An `OSError`: trust nothing when you catch it. |
| `vet_public_url(url)` | Level 14. The Gateway's check for a URL your backend is about to fetch: `http` or `https`, no user name or password, port 80 or 443, a host that is not a `.onion` or `.local` name, and every address the name resolves to public (an alternate or tunnel spelling of an address is unwrapped first). Returns the vetted URL, whose attributes are `url` (normalized, fragment stripped), `scheme`, `host` (for TLS and the `Host` header), `wire_host` (the name your HTTP client hands its resolver), `port`, `ip` (the first address), `addresses` (every approved address, in resolver order, without repeats) and `domain` (`host` without a leading `www.`); its class is not an SDK name, so read the attributes and never import it. Raises `UrlRejectedError` otherwise, and when the name does not resolve. It performs one DNS lookup and opens no connection, so call it from a worker thread, never on the event loop. It pins nothing: connect only to `.addresses`, through a resolver keyed on `.wire_host` that answers with them, because resolving the name again at connect time would dial an address the check never saw. A host below level 14 has the package without this name, so look it up with `getattr(sdk, "vet_public_url", None)` and refuse the URL when it is `None`. |
| `UrlRejectedError` | Level 14. Raised by `vet_public_url`. `.code` is `"invalid_url"` (not an absolute `http(s)` URL, or one carrying credentials) or `"blocked_url"` (a well-formed URL the address, port or host rule refused, or one that did not resolve). |
| `address_is_not_public(address)` | Level 14. `True` when an address you resolved yourself (a redirect hop, say) must be refused: anything that is not a globally reachable unicast address, an IPv4-mapped or 6to4 spelling included. A value that is not an IP literal also answers `True`. |
| `serve_mcp_tools(server_name, version, tools, call_tool, *, app_name)` | Level 28. Runs your app's own stdio MCP server, the one your manifest's `mcpServers` entry starts, until the client closes the stream: the Gateway's own loop, with `tools` as the `tools/list` answer and `call_tool(name, arguments)` returning each call's text. `tools` is copied once, and every call is checked against that copy's `inputSchema` before `call_tool` runs: a tool you do not list, an unknown argument (unless the schema allows extra ones), a missing required one or a wrong type is answered `Error: ...` and never reaches your handler, and a tool with no `inputSchema` takes only empty arguments. A string argument a client sent as a number is turned back into its string first. An exception from `call_tool`, or an answer that is not a string, becomes `Error: <tool> failed: ...`. Every call is one row in the Security Event Log under `app:<name>`, with the shape of its arguments and none of their string values; an answer that starts with `Error:` is recorded as failed. `app_name` is required: your app's own name, the one in your manifest, which the rows name; one that is not a valid app name raises `LookupError`. It raises `TypeError` or `ValueError` for a tool list it cannot serve (a tool with no name, a name listed twice, a schema that is not JSON), all before it reads anything. Run it as the process's main loop, and keep stdout for the protocol. |
| `check_mcp_tool_arguments(arguments, input_schema)` | Level 92. The Gateway's own check of one tool call's arguments against the `inputSchema` your server lists, for a server that runs its own stdio loop: returns `None` when they fit and raises the Gateway's `ValidationError` (an `Exception`; catch `Exception`) when they do not. It is the check `serve_mcp_tools` runs, with the same fail-closed subset: a tool with no `inputSchema` takes only empty arguments, an unknown key is refused unless the schema allows extra ones, and a missing required key, a wrong type, a keyword the subset does not enforce (`allOf`, `not`, `patternProperties`, …) or a value past its bounds is refused. `$ref` inside the schema (`#/…`), `anyOf` and `oneOf` are enforced and `x-` keys ignored, in a schema with no `$schema` or one of Draft 7, 2019-09 or 2020-12; a Gateway from before that refuses a schema that uses them. Unlike `serve_mcp_tools`, it repairs nothing first: a number sent for a string argument is refused, and missing `arguments` (`None`) is refused as not an object, so pass `{}` yourself when your protocol allows an absent value. An integral float in an `integer`-only slot is rewritten to `int` in place inside `arguments`. Check the tool name against the tools you list yourself. On a Gateway older than level 92, `getattr(sdk, "check_mcp_tool_arguments", None)` is `None`; refuse the call then. |
| `sniff_raster_mime(head)`, `RASTER_SNIFF_BYTES` | Level 14. The raster type a file's leading bytes start with (`"image/png"`, `"image/jpeg"`, `"image/gif"`, `"image/webp"` or `"image/bmp"` today), or `None`. It decides from the bytes, never from a filename or a declared type: SVG is never an answer, and a RIFF file that is not WebP (a WAVE, say) is `None`. Pass at least `RASTER_SNIFF_BYTES` leading bytes; a longer buffer answers the same. The answer says what the bytes are, not what to accept: check it against your own allowlist, so a type the Gateway learns to sniff later does not widen what your app takes. On a gateway without it, refuse the file rather than trust its name. |

The sandbox has no option to show a hidden directory or open a sealed one for
writing (`extra_hidden_dirs`, `hide_data_home_secrets`, `hide_data_home` and
`hide_kiro_home` only hide more, and the working folder `hide_data_home` keeps is one the
child already reached), the URL check
has no option to allow
another port or a private address, and the verified download has no option to follow a
redirect to another host or skip its digest: those choices are the Gateway's. None of these names needs a permission, because none
of them adds reach. Your manifest declares nothing for them.

### Lessons

| Method | Returns | Description |
|--------|---------|-------------|
| `add_lesson(rule, category, scope="")` | `—` (no body) | Save a learned rule |
| `list_lessons()` | `Lesson[]` | List all lessons |
| `remove_lesson(query)` | `—` (no body) | Remove matching lessons |

### Notifications

| Method | Returns | Description |
|--------|---------|-------------|
| `send_notification(text, **options)` | `—` (no body) | Send via Slack or dashboard |
| `list_notifications()` | `{notifications, unread}` | List notifications |
| `ack_notification(ts)` | `—` (no body) | Acknowledge one notification |
| `ack_all_notifications()` | `—` (no body) | Acknowledge all notifications |

### Member records

An installed app can put a value on a Bot's Dashboard page by appending one
record to that Bot's own crew log. There is no client method; call the
endpoint with the app's token:

```
POST /api/member-records/{slug}
{ "type": "scan", "data": { "open": 3, "label": "ok" } }
-> 200 { "ok": true, "recorded": { "type": "<app>__scan", "writer": "app:<app>", "member": "<slug>" } }
```

- **Grant.** The manifest must declare `"permissions": { "api": ["/api/member-records/*"] }`.
  The owner approves it at install, or on the app's detail page when an update adds
  it; until then the token middleware denies the path like every undeclared one. The
  route is outside the app's own `/api/apps/<name>` namespace on purpose, so owning
  that namespace grants nothing here. The grant reaches any Bot the app names by
  slug; there is no per-crewmate form of it.
- **Who wrote it.** The gateway stamps `writer` from the token's app claim and `member`
  from the path. The body is read for `type`, `data` and the optional `max_age_s`
  (whole seconds, 60 to 30 days, after which the fold marks the row stale); a `writer`,
  `member`, `src`, `seq` or `time` in the body is ignored.
- **Where it lands.** The record is stored under the key `<app>__<type>`: your app id
  with each `-` written `_`, two underscores, your type (`github-pr` + `status` is
  `github_pr__status`). A page binds
  `{"fold": "custom", "path": "latest.<app>__<type>.data.<key>"}` and redraws on push
  with no model turn. The key is one path segment and splits one way, so two apps
  writing the same type never share it, and no cron can spell it (`__` is refused in
  every caller's type). The fold row carries `data`, `at`, `seq`, `writer` and `member`.
- **Caps.** Your `type` is letters, digits and `_` only (a path segment admits neither
  `.` nor `-`), and the whole `<app>__<type>` key is at most 64 characters; `data` is an
  object of at most 8 KiB serialized and 8 levels deep; 30 records a minute per app
  (`429 quota_exceeded`). Those caps refuse, never truncate.
- **64 types per Bot, shared.** The page keeps the 64 most recently written
  types across every writer on that Bot: your app, other apps and script crons.
  A 65th type is accepted and drops the least recently written type, whoever wrote
  it; the fold's `types_omitted` counts each drop. A value you wrote can therefore
  leave the page when other writers add types, so write it again if it must stay.
- **Refusals.** `403 app_token_required` (no app claim: the owner and internal callers
  have their own write paths), `403 crew_panel_disabled`, `404 member_not_found`,
  `409 ambiguous_slug` (two Bots share the slug), `409 crew_log_unavailable`
  (the Bot's chat has never started), `400 invalid_json` / `invalid_body` / `bad_max_age` /
  `bad_record_type` / `invalid_record` / `record_too_deep` / `record_too_large`,
  `503 crew_log_off` / `append_failed`.
- **What it is not.** The record is text a page draws. It is never read into an
  agent's context as an instruction; a Bot sees at most a one-line fold summary
  of it through `dashboard_fields`, marked as fold-sourced. It is the same door a
  script cron's `ctx.crew_log_append` uses, with the app as the writer.

### Approvals

| Method | Returns | Description |
|--------|---------|-------------|
| `resolve_approval(request_id, "approved", slot_id, pattern="")` | `—` (no body) | Approve a pending tool action; command/base trust requires the pending card pattern |
| `resolve_approval(request_id, "rejected", slot_id)` | `—` (no body) | Reject a pending tool action |
| `resolve_approval(request_id, action="approve", slot_id="", *, pattern="")` | `—` (no body) | Resolve an approval by ID; `trust_command` and `trust_base` require `pattern` |
| `get_gateway_config("kirocrew")` | a JSON object | Read the config setting `agent.approval_mode` (`'auto'` or `'interactive'`) from `GET /api/config/kirocrew` |
| `set_approval_mode(mode, slot_id="")` | `—` (no body) | Set the chat trust mode (`normal`, `trust_reads`, `trust`, `yolo`) through `POST /api/chat/mode`; a different setting from `agent.approval_mode` |

**Ownership for app callers** (a dashboard caller is unrestricted). The rule follows the request's app claim: an app token, and also an agent running in one of your app's sessions, whose internal calls carry your app's identity.
- `POST /api/approvals/{id}/{action}` needs `permissions.sessionApproval`, exactly like `POST /api/chat/slots/{slot}/approve`: without it both answer 403 `session_approval_not_granted` to an app-token caller, even for your own slots. An agent running in your app's sessions that calls over the internal secret is NOT exempt on these routes: a bare internal-secret caller is refused 403 like a non-owner on both `POST /api/approvals/{id}/{action}` and `POST /api/chat/slots/{slot}/approve`. The one internal path still admitted is a cron script's attested `cron:` key on `set_approval_mode`'s `POST /api/chat/mode`; see `docs/system-specs/modules/app-kit-platform.md`. With the grant, the id resolves a request on a slot you own or on a local user session, and with `permissions.memberThreads` declared beside it also on a Bot's pinned DM thread (`member-<slug>`), the one member-mode session the grant can reach ([manifest-reference](manifest-reference.md#permissionsmemberthreads--a-bots-own-thread)). Request ids can recur across sessions, so an id pending on more than one session you may control is refused; name the session with the slot route instead (`resolve_approval(id, action, slot_id)`). A background approval (cron, autonudge, subagent, task runner) is never resolvable by an app.
- `POST /api/channels/{id}/agents/{aid}/approve`, the route that answers a channel agent's pending tool request, refuses an app-token caller without `permissions.sessionApproval` with the same 403 `session_approval_not_granted`. With the grant, the app may send the route's standing answers as well as `approved` and `rejected`: `trust` (Trust for the channel), `trust_command` and `trust_base` (that command, or that program's commands, for that agent), under the same checks as any other caller. The install dialog, the app's page, the enable dialog and `kirocrew app enable` say so to the owner for an app whose declared `permissions.api` admits this route for a channel and an agent id the gateway issues.
- `POST /api/autonudge`, `PATCH /api/autonudge/{id}`, `DELETE /api/autonudge/{id}` and `POST /api/autonudge/{id}/fire` need `permissions.chatSlots` and your app enabled, and reach only a loop on a slot you own: without the grant they answer 403 `dashboard_owner_required` with a `cause` (`chat_slots_not_declared`, `disabled`, `unavailable`), and a slot or loop you do not own answers the uniform 404 `slot_not_found`. They follow the same rules as `ctx.chat_slots.arm_nudge`: `gate` and `judge` answer 400 `unknown_field`, `max_runtime_secs` is 1 up to the owner's ceiling (the ceiling when left out on start), and disabling your app stops its loops. A stopped loop keeps its record, so `DELETE` it before you arm the same slot again (a second `POST` answers 409). Each decision is audited under `app:<your app>`. The read routes are unchanged.
- `GET /api/approvals` lists only what the app could resolve. The list carries background approvals only, so for an app it is always empty. Read a slot's pending requests from its history instead.
- `GET /api/sessions`, `GET /api/sessions/search`, `GET /api/sessions/{key}`, `GET /api/sessions/{key}/meta`, `DELETE /api/sessions/{key}` and `POST /api/sessions/summarize` reach only transcripts that record the calling app as their owner. `total` counts only those, search ranks only those, and summarize skips any other key as if it were missing (so `list_sessions` with `summarize` from your app's agent returns summaries for your transcripts only). A delete is also refused when a live slot holding the transcript belongs to someone else.
- `DELETE /api/sessions` (bulk clear) and `GET /api/sessions/clearable/count` act on every closed transcript at once, so an app is always refused them.
- A new slot can only be opened on a fresh name or on a transcript your app already owns. `POST /api/chat/slots` with a `name`, `POST /api/chat` that would create its slot, and `POST /api/chat/slots/{slot}/resume` answer 404 for a transcript that belongs to someone else.
- Your app's sessions run agents of your own, never one of the owner's Bots. The one exception is outside App Kit: a program that holds a Crew API app credential whose grant holds `bots:chat` and lists a Bot can open its own conversations with that Bot. `POST /api/chat/slots`, `POST /api/chat` on a session of yours and `POST /api/chat/slots/{slot}/agent` answer the same 404 when `agent` names a Bot that has memory of its own or a chat of its own, and `POST /v1/chat/completions` answers 404 `not_found` for one as `model`. The reserved `default` name still works. A template that shares a Bot's name is picked with `agent_kind: "template"` when you create the session. A turn on a session of yours that names a Bot anyway ends on an error row and starts no agent.
- Apart from the missing-grant 403, every refusal returns the same body as a missing target, `{"error": "not found", "code": "slot_not_found"}`. The reason is recorded in the security-event log, and so is every access the ownership rule allows.
- `GET /api/sessions/{key}` can answer 503 `session_busy` when the transcript is being written at that moment. Retry it.
- Not narrowed yet: `/api/sessions/{id}/agents*`, `POST /api/sessions/restart`, and `/api/sessions/usage`, `/health` and `/memory`. Narrowing them to the app's own sessions is planned, so do not build on reaching other sessions there.

### Models

| Method | Returns | Description |
|--------|---------|-------------|
| `list_models()` | `ModelInfo[]` | List available LLM models |
| `set_slot_model(slot_id, model)` | a JSON object | Set model for a slot |

### MCP Servers

| Method | Returns | Description |
|--------|---------|-------------|
| `list_mcp_servers()` | `McpServerInfo[]` | List registered MCP servers |
| `register_mcp_server(name, command, args=None, env=None)` | `—` (no body) | Register an MCP server (requires name + command) |
| `remove_mcp_server(name)` | `—` (no body) | Remove an MCP server |

Apps declare their agents, skills and `mcpServers` in `app.json`, and
`kirocrew app install` installs them. For an ad-hoc MCP server, use
`register_mcp_server`.

### Agent Runtime

| Method | Returns | Description |
|--------|---------|-------------|
| `dispatch_agent(agent, prompt)` | the `POST /api/chat` answer (`dict`) | Run agent synchronously |
| `dispatch_agent_async(agent, prompt)` | `str` (the run id) | Run agent in background |
| `get_task_result(task_id)` | the run's status (`dict`: `id`, `task`, `done`, `result`, …) | Poll task status |

### Gateway Config

| Method | Returns | Description |
|--------|---------|-------------|
| `get_gateway_config(key)` | a JSON object | Read gateway config section |
| `set_gateway_config(key, value)` | a JSON object | Write gateway config section |

### App Storage

| Method | Returns | Description |
|--------|---------|-------------|
| `get_app_data_dir()` | `Path` | App-scoped data directory path |
| `get_app_config()` | a JSON object | Read app config via REST |
| `set_app_config(config)` | `—` (no body) | Write app config via REST |

### Memory

| Method | Returns | Description |
|--------|---------|-------------|
| `memory_search(query, top_k=8)` | a `list` of episodic memory entries (the route's `results`) | Semantic memory search |

### Memory provider routes

These are owner routes: the owner's own dashboard session reaches them, and every app
token and agent secret is refused (403 `owner_only`). They answer for whichever
provider is active (Crew's own memory included). `?store=<name>` names a configured
store; `?provider=builtin` reads Crew's own memory while another provider replaces it.
A provider app is reached only by the gateway, through the contract below.

| Route | What it does |
|---|---|
| `GET /api/memory/provider` | mode, active id, every installed provider with its `connect` answer, `mode_gaps`, consent, latency (`?probe=1` runs `connect` again and adds health) |
| `PUT /api/memory/provider` | switch: `{"mode", "id"?}` |
| `GET /api/memory/provider/items` | list (`?cursor=`, `?kinds=`, `?status=active\|draft\|retired\|all`, `?updated_after=`) or search (`?q=`) |
| `GET/PATCH/DELETE /api/memory/provider/items/{id}` | read, replace (`{"item": {...}, "expected_revision"?}`), delete one item |
| `GET /api/memory/provider/items/{id}/revisions` | one item's history; 404 `not_supported` without `history.revisions` |
| `POST /api/memory/provider/items` | add one item |
| `POST /api/memory/provider/migrations` | plan (`"dry_run": true`) or run a move: `{"from", "to", "store"?, "kinds"?, "include_retired"?, "preserve_timestamps"?}` |
| `GET /api/memory/provider/migrations`, `GET/DELETE /api/memory/provider/migrations/{id}` | list, follow, cancel |
| `POST /api/memory/provider/migrations/{id}/resume`, `.../rollback` | continue from the checkpoint; delete exactly what the move inserted |
| `GET /api/memory/provider/export` | JSONL `kirocrew-memory/1` with a header and a trailer (`?include=retired,revisions`) |
| `POST /api/memory/provider/import` | import a `kirocrew-memory/1` file (`?dry_run=1` plans it) |

### Memory provider benchmarks

Under `/api/memory/provider/bench`, the owner compares providers on public suites
(LoCoMo, LongMemEval, BEAM, MemoryAgentBench, PersonaMem v2, PrecisionMemBench) and on
Crew's own forget and isolation probes, or on an eval set drawn from a read-only copy
of their own memory. Every route is the owner's; no MCP tool and no CLI verb starts a
run.

| Route | What it does |
|---|---|
| `GET /api/memory/provider/bench/suites` | each suite's license, dimensions, ingest modes and whether its data is fetched |
| `POST /api/memory/provider/bench/suites/{id}/fetch` | download and pin a suite's data |
| `POST /api/memory/provider/bench/runs` | plan or start: `{"suite", "variant"?, "providers", "mode"?, "k"?, "budget_chars"?, "limit_instances"?, "max_llm_calls"?, "egress_ack"?, "dry_run"}` |
| `GET /api/memory/provider/bench/runs`, `GET/DELETE /api/memory/provider/bench/runs/{id}` | list, follow, cancel (a cancel resets every scratch store the run created) |
| `POST /api/memory/provider/bench/runs/{id}/resume` | continue at the next unit |
| `GET /api/memory/provider/bench/runs/{id}/report` | `kirocrew-bench-report/1` (`?format=md` for Markdown) |
| `GET /api/memory/provider/bench/compare?runs=a,b` | providers across runs; refuses runs with different suites, cut-offs or models |
| `POST/GET /api/memory/provider/bench/evalsets`, `GET/DELETE /api/memory/provider/bench/evalsets/{id}` | build (or plan) an own-memory eval set, list, read, delete |

A run writes only to stores named `bench/<run>/<unit>` with `scope.purpose: "bench"`.
To be measured fairly, a provider answers a `bench` section in `connect` and serves two
more ops:

| Op | Body | Result |
|---|---|---|
| `reset` | `{"scope"}` (a bench scope; refuse any other with `refused`) | `{"deleted", "derived_deleted", "empty"}` |
| `settle` | `{"scope"}` | `{"pending", "retry_after_secs"}`; Crew polls until `pending` is 0 |

```jsonc
"bench": {"scratch": true, "reset": true, "settle": true, "as_of": true, "usage": true,
          "deterministic": false, "max_scratch_stores": 50, "max_concurrency": 2}
```

`search` and `context` may carry `"as_of"` (epoch seconds): answer as of that moment.
`ingest` messages may carry `"at"` and the span `"session_at"`. Any answer may carry a
top-level `"usage": {"server_ms", "llm_calls", "llm_input_tokens", "llm_output_tokens",
"embed_tokens", "cost_usd"}`; an absent value is unknown, never zero. A provider without
a `bench` section is still run, with cleanup by one `delete` per item. A copy of the
owner's own memory goes only to a provider that says `egress: "local"` and `reset: true`,
unless the owner acknowledges that provider for that run alone.

### Memory provider contract

The gateway posts JSON to `POST /api/<route>/v1/<op>` on loopback, signed exactly like a
proxied request (verify `X-KiroCrew-Proxy-V2` with its nonce, as for any proxied
call). It answers `{"ok": true, "result": ...}` or
`{"ok": false, "error": {"code", "message", "retry_after_secs"}}` with a code of
`unavailable`, `refused`, `read_only`, `not_supported`, `conflict` or `invalid`.
The `/apps/<name>/api/...` proxy refuses every path under a declared provider route
with 403 `memory_provider_route`, so a signed call there always comes from the
gateway and its `scope` is the store Crew resolved for the caller.

| Op | Body | Result |
|---|---|---|
| `connect` (required) | `{"crew": {"api_versions": [1], "want_mode", "kinds"}, "scope"}` | the capabilities below |
| `health` (required) | `{}` | `{"ok", "detail"}` |
| `context` (required) | `{"scope", "query", "budget_chars"}` | `{"items": [...]}` |
| `search` | `{"scope", "query", "limit", "kinds"?}` | `{"items": [...]}` |
| `get` | `{"scope", "id"}` | `{"item": {...} or null}` |
| `list` | `{"scope", "cursor", "kinds"?, "status"?, "updated_after"?}` | `{"items": [...], "cursor"}` |
| `put` | `{"scope", "item", "idempotency_key", "id"?, "expected_revision"?, "dry_run"?}` | `{"outcome": "inserted"\|"enriched"\|"unchanged"\|"deduped"\|"refused", "id", "reason", "superseded", "winner", "replayed"?}`. A key you already applied answers that first outcome and id again with `"replayed": true` |
| `delete` | `{"scope", "id"}` | `{"outcome": "deleted"\|"unchanged", "id"}` |
| `put_batch` | `{"scope", "entries": [{"item", "idempotency_key"}]}` (at most `max_batch`) | `{"results": [<one put result per entry, in order>]}` |
| `changes` | `{"scope", "cursor"}` | `{"upserts": [...], "deletes": [ids], "cursor"}` |
| `revisions` | `{"scope", "id"}` | `{"revisions": [{"revision", "at", "op", "source"}]}` |
| `ingest` | `{"scope", "receipt_id", "messages", "span", "session_at"?}` | `{"accepted", "items"}` |
| `reset` | `{"scope"}` (bench scopes only) | `{"deleted", "derived_deleted", "empty"}` |
| `settle` | `{"scope"}` | `{"pending", "retry_after_secs"}` |

The `connect` answer:

```jsonc
{"api_version": 1, "provider": {"name", "version"}, "egress": "local" | "remote",
 "read_only": false, "ops": ["context", "search", "get", "list", "put", "delete", ...],
 "kinds": ["rule", "finding", "preference", "fact", ...],
 "search": {"lexical", "semantic", "filters": ["kind", "scope", "status", "updated_after"]},
 "writes": {"verbatim", "preserves_timestamps", "keeps_origin", "idempotent",
            "dry_run_put", "max_batch", "max_text"},
 "history": {"revisions", "retired", "changes"},
 "ingest": "none" | "raw" | "items",
 "isolation": {"multi_store", "principal_auth"},
 "documents": "none" | "read" | "readwrite", "steering": "none", "max_page": 50}
```

`verbatim` means `put` stores the text exactly as sent; replacing Crew's memory needs
it, `idempotent`, the ops `get`, `list`, `put`, `delete`, `search`, and the kinds
`rule`, `finding`, `preference`, `fact`. A Bot store needs `isolation.multi_store`; a
Shared Crew needs `isolation.principal_auth`. Global V1's `preferences.md` and
`projects.md` move only to `documents: "readwrite"`.

`scope` is `{"store_id", "member_id", "memory_mode", "session_id", "project",
"principal"}`, built by Crew: keep items per `store_id` (or state `multi_store: false`,
which limits the provider to the global store). An item is `{"id", "kind", "text",
"title", "scopes", "source", "created_at", "updated_at", "status", "score", "meta",
"origin", "revision"}` with `kind` one of `preference`, `fact`, `episode`, `summary`,
`rule`, `finding`, `index`, `note`, `document` (one whole Markdown document,
`meta["crew.doc"]` `preferences` or `projects`). A write carries `created_at`,
`updated_at` and `origin` (`{"provider", "store", "id"}`) too: keep them when you say
`preserves_timestamps` and `keeps_origin`. Return every `meta` key as written; the
`crew.*` keys and `negative` are Crew's (at most 50 pairs). An answer is capped at 200
items and 512 KB; text over 8,000 characters (64,000 for a `document`) is cut. A provider that keeps memory off the machine states
`egress: "remote"`, and the owner is asked once per app version. Check yours with
`python -m kiro_crew.memory_provider.conformance --app <app id>`; a complete stdlib
example is `test/fixtures/memory_provider_app/backend/server.py`.

### Context Injection

Silent background context for LLM — content appears in the next user-initiated turn without triggering a response or showing a visible message.

| Method | Returns | Description |
|--------|---------|-------------|
| `inject_context(slot_id, content, *, source=None, ephemeral=True, max_age=None)` | `—` (no body) | Inject context (`slot_id=None` = buffer locally) |
| `flush_pending_context(slot_id)` | `int` | Flush buffered entries to a slot; returns the count the Gateway refused for good and dropped. A `context_not_queued`, per-source `capacity_reached` or `context_secret_shaped` entry is dropped (not re-buffered) so it never blocks later sends; a transient failure is re-buffered and raised. An entry buffered with `max_age` is sent with the life it has left (the Gateway counts `maxAge` from the POST), and one whose life has run out is not sent |
| `set_default_slot(slot_id)` | `None` | Auto-flush pending context on `send_message` |
| `pending_context_count` | `int` | Number of buffered context entries |

The request body of `POST /api/chat/slots/{slot}/context` is
`{ content, source?, ephemeral?, maxAge? }`; the Python client sends its
`max_age` argument as `maxAge`.

**Constraints** (400 on violation):
- `source`: ≤64 chars, no control characters or newlines; whitespace-trimmed (a padded label and its bare form share one per-source cap bucket)
- `maxAge`: must be a finite positive number (rejects boolean, NaN, Infinity, ≤0); omit or pass null for no expiry
- `content`: must be a non-empty string, ≤40,000 chars

**Boundary: pending context is in-band, model-visible, and not confidential.** Context entries are prepended to the next user message as background text. The model reads them as ordinary prompt text, so "consume silently" is a request the model usually follows, not a guarantee, and anything in an entry can surface in a reply or in what that turn's output reaches. Never put a secret in pending context: pass the agent a reference it can resolve (a secret name, a file path, a tool), never the value. The Gateway enforces the credential part of this rule: a `content` the credential redactor would rewrite (an API token, a private key, a URL carrying credentials, a base64-encoded credential) is refused with `400` and body `{ error, code: "context_secret_shaped" }`, the queue is left unchanged, and the error never echoes the content. On `/note` the same check skips only the context half: the visible line is still written, redacted, and `contextSkipped` is true. The detectors are pattern-based, so the refusal does not make any other content safe to send.

**Ownership** (404 on refusal; applies to app callers — a dashboard caller is unrestricted):
- An app may only target a slot it owns, and a slot carrying no app scope is refused as well.
- Owning the slot is not sufficient: an app is refused when the slot's session is linked elsewhere — a cron result or workflow injection holding that binding — because both writes land in the linked session, so slot ownership alone would otherwise reach a conversation the app has no claim on.
- Every refusal returns the same body as a genuinely missing slot, so no response an unauthorized caller can reach distinguishes "not yours" from "does not exist". The specific reason is recorded in the security-event log instead.

**Full queue (429 `context_not_queued`).** A slot holds at most 50 pending context entries (held notes' context halves and merge-card contexts a running turn has taken count against that ceiling). When a `/context` POST would exceed the ceiling it is refused with `429` and body `{ error, code: "context_not_queued" }`; expired entries are reclaimed first, so a live entry the caller already holds a 200 for is never evicted to make room. The refusal is **not transient in the Retry-After sense**: only a user-initiated turn drains the queue, so a tight retry loop cannot clear it. The queue is drained on the next turn; retry the inject after a turn, or let a turn consume the backlog. (The per-source cap is separate: it answers `429 context_not_queued`'s sibling `capacity_reached` and only bounds one `source` bucket.) The shipped Python client surfaces this as the non-retried `CONTEXT_NOT_QUEUED` error code rather than `RATE_LIMITED`, and `flush_pending_context` drops a refused entry instead of blocking later sends — see the Python client section below.

### Notes

`POST /api/chat/slots/{slot}/note` drops a short declarative line into a chat that is both visible in the transcript immediately and known to the agent on the user's next message — without firing an LLM turn. Context injection alone is silent; a transcript append alone is invisible to the model, because a live provider forwards only the new user message. The note endpoint does both writes against one slot.

Body: `{ content, source?, maxAge?, ephemeral?, optionAction? }`. `optionAction` is `"note"` or absent; any other value is a 400 `invalid_option_action`. With it, the row carries `meta.optionAction: "note"`, and a note posted while a turn runs is a 409 `option_action_turn_running` rather than held, because a held row would land below that turn's newer reply. It is a 409 `option_action_stale` unless the newest reply's first `note=` tag carries `content`; a user row, a chip's note, a note with its own choices, a terminal error or a Stop card written after that reply makes the offer stale. `deriveFollowUpOptions(...).followUpNotes` offers exactly that label (seam level 85). The dashboard's follow-up note chip sends it, and the dashboard reads such a row as the person's answer to the chips above it, so it stops offering them. A note always asks for both writes -- there is no visible-only or context-only mode; the visible line is written alone only in the `contextSkipped` cases below. The visible line is appended as `role: "inject"` with `cls: "reconcile-note"`, and its content is redacted (credentials, inside URLs too) before it reaches the transcript. A credential-shaped `content` seats no context half, because the context half is model-visible pending context (see the boundary under Context Injection): the redacted visible line is still written and `contextSkipped` is true. The bubble's author pill comes from the authenticated app identity, never from the body's `source`. A dashboard user's note has no pill, and neither does a note from an app whose name is over 64 characters or contains a control character. The body's `source` is only the label of the context frame. `maxAge` defaults to 24h for the context half when the key is omitted, so a note nobody follows up on expires instead of attaching to an unrelated message later. An explicit null means no expiry, the same as it does on `/context` — the two endpoints share the field and do not give it opposite meanings. The same `source`/`maxAge`/`content` constraints above apply.

Returns `{ ok, appended, visibleDeferred, deliveryConditional, contextSkipped, pending }`. `contextSkipped` is true whenever the context half is refused but the visible line is still written: the source's per-source context cap is full, the whole 50-entry pending-context queue has no seat, the content is credential-shaped, **or** the session is linked or mirrored to a channel (a linked thread, an outbound mirror, the channel a conversation started in), even while that link is paused. That channel never shows the note's line, so the note is not queued for the agent's next turn, whose reply the channel would read. A later session reset that replays the transcript still carries the line, as it does for any note. The request is **not** rejected in any of these cases, because each of them guards the context half rather than the transcript. The full-queue refusal is checked at admission on both arms — an immediate note (`append_pending_context` returns false) and a note held during a running turn (`has_pending_context_seat()` is false) — so a held note never acknowledges a context half the turn-end flush would then drop. Merge-card contexts being read by a running turn count toward both the per-source cap and the 50-entry ceiling until that turn ends. If a turn is already running the note is held until that turn ends -- `appended` is false and `visibleDeferred` is true -- so that it lands on the next turn rather than the one it was written during. Ordering is preserved, and `deliveryConditional` is true whenever a note is held -- because a hold is delivered only if the slot still routes to the SAME session when the turn ends. An unbound slot can acquire a foreign binding while the note waits (a cron result or workflow injection claims an empty `linked_session_key` with no running gate), and both the transcript path and the next turn's session resolve that binding at flush time rather than at the POST. When that happens BOTH halves of the note are dropped rather than retargeted, because writing them would surface content authorized for one conversation inside another; the drop is recorded in the security-event log. So a 200 with `visibleDeferred: true` promises ordering against the running turn, not that the note will certainly be written. `pending` counts held entries as well as queued ones.

**A 200 for a held note is a durable acknowledgement — for a slot that has a durable identity.** The hold is persisted verbatim (both halves, the silent context included) into the slot's own session metadata *before* the 200 is returned and replayed by both slot-restore paths after a gateway restart. A plain note retires when the save commits its delivered row. A merge card's context is consumed once a turn has sent it in a prompt kiro-cli kept, whether or not that turn completes; a turn whose prompt never went out, was stopped before its reply finished, or was re-queued after an empty response puts that context back at the queue front. Consumption is not retirement: the card's hold is retired only by a later full save that proves its row, either because that save's window carries the row or because the entry carries the delivered mark described next. A consumed card whose row has left every live window and carries no delivered mark keeps its hold inert until a restart restores and re-flushes its row without replaying context; a later full save can then retire it. The card row and a delivered mark commit atomically, so a restart before the consumption stamp lands re-queues the context without writing a second card row even after the row rotates out of the live transcript. A note accepted with `visibleDeferred: true` therefore survives a restart and is delivered, unaltered, on the first turn after it. An immediate note posted to that slot before then delivers the restored hold first, so the older note keeps its place ahead of the newer one. Two edges keep the original gateway-lifetime meaning instead: a memory-only deployment (no conversation log at all), and a slot that has never been persisted (no metadata line to attach the hold to -- such a tab does not itself survive a restart, so there is no restored slot the note could outlive). Do **not** re-post a held note after a restart; the restored hold delivers it, and a re-post would put the same line in the transcript twice. Three boundary refusals protect that promise: a note posted during a running turn is capped at 4,000 characters (`413`, code `deferred_note_too_large` -- shorten it or wait for the turn to end), a slot whose durable hold is full answers `429 deferred_notes_full` until its rows are saved, and a slot that is rebound to another session while the hold is persisting answers the endpoint's uniform `404` -- the note was neither delivered nor made durable (a note the turn-end flush drops at that same rebind seam takes this `404` too; the 200 stands only when the note observably exists in a delivered row or the durable hold). The one retry-the-same-request signal is a `503` with code `deferred_note_persist_failed`, which means the durable write itself failed and the note was **not** accepted. The queued context of an *immediate* (non-held) note still behaves exactly as `/context`'s queue always has -- in memory, for this gateway lifetime. Note the retention consequence of durability: a HELD note's context half -- the trusted-caller channel, which is deliberately not redacted -- lives on disk in the session metadata until delivery or retirement, while an immediate note's context lives only in memory.

### Proxy Authentication (Server-side)

Verify that an incoming request was signed by the Kiro Crew Gateway reverse proxy.
Use these main-package helpers in Python app backends:

| Function | Returns | Description |
|----------|---------|-------------|
| `raw_request_target(request)` | `str` | Preserve the raw percent-encoded path and query that the Gateway signed |
| `proxy_secret()` | `str` | Read the injected `KIROCREW_PROXY_SECRET`, or an empty string |
| `verify_proxy_request(header, *, method, target, body, secret=None, now=None)` | `bool` | Verify the body-bound HMAC and fixed ±60-second freshness window; fail closed on malformed input |
| `verify_proxy_principal_claim(header, *, method, target, body, replay_cache, secret=None, now=None)` | `ProxyPrincipalClaim \| None` | Verify and consume one `X-KiroCrew-Principal` claim for an app that sets `backend.signedPrincipal`. Returns `None` for any malformed, stale, mismatched or replayed claim. See [Signed principal claim](#signed-principal-claim) |
| `verify_proxy_request_v2(header, nonce, *, method, target, body, replay_cache, secret=None, now=None)` | `bool` | Verify and consume one `X-KiroCrew-Proxy-V2` signature and its `X-KiroCrew-Proxy-Nonce`. Refuses a nonce it has already accepted. See [Replay-proof v2 signature](#replay-proof-v2-signature) |
| `ProxyPrincipalReplayCache(*, max_entries=4096)` | cache | The replay cache the verifiers need. Create one per backend process |

---

## Python Client

Standalone async client using `aiohttp`, carried in this repository under
`packages/kirocrew-client-py/`. It is not included in the main wheel. It covers
part of the Gateway API surface documented above. It is released to PyPI as
`kirocrew-client`, as a pre-release:

```bash
python -m pip install kirocrew-client==1.0.0a2
```

To use changes that are not released, install it from a source checkout:

```bash
python -m pip install -e /path/to/KiroCrew/packages/kirocrew-client-py
```

The same package also carries a **Crew API client (preview)** for the `/v1`
routes in the [Crew API reference](../reference/crew-api/README.md): `Crew`
(blocking) and `AsyncCrew` hold the address (default `http://127.0.0.1:5476`), the
token and the declared `Crew-API-Version` (`1.0`); `api` holds one generated
function per operation, `aio` the asyncio forms, and `models` the generated
pydantic types. It uses `httpx` and `pydantic`, and an App Kit app that imports
only `KiroCrewClient` never loads them. Names and shapes may change between
releases.

```python
from kirocrew_client import Crew, api

with Crew("http://127.0.0.1:5476", token=my_token) as crew:
    for model in api.list_models(crew).data:
        print(model.id)
```

```python
from kirocrew_client import KiroCrewClient

async with KiroCrewClient(app_name="my-app") as mc:
    ok = await mc.ping()
    slots = await mc.list_slots()
```

### Constructor

```python
KiroCrewClient(
    *,                        # every argument is keyword-only
    base_url="",              # default: http://localhost:{KIROCREW_PORT or 5476}
    token="",                 # optional for localhost
    app_name="",              # app-scoped storage and secret lookup
    app_secret="",            # the app's secret, used with app_name
    timeout=30,               # request timeout seconds
    max_retries=3,            # retry count
    retry_base_delay=1.0,     # base delay for backoff
    message_length_limit=40000,
    on_auth_expired=None,     # async callback returning new token
    cookie_port=None,         # gateway listen port for the auth cookie name
)
```

With `app_name` set and no `app_secret`, `token` or `on_auth_expired`, the client
takes the app secret from `KIROCREW_PROXY_SECRET` when `KIROCREW_APP_NAME` is that app (a
backend the Gateway started). An older Gateway kept it at
`$KIROCREW_HOME/apps/{name}/.app_secret`, which the client reads only as a fallback.
In an app's hooks, which run in the Gateway process, pass `base_url=ctx.gateway_origin()`,
`token=await ctx.app_token()` and `on_auth_expired=ctx.app_token`: the client calls the
last one after a 401 or 403,
which is how an expired token is renewed. When `ctx.gateway_origin()` returns `""`,
build no client, because an empty `base_url` falls back to `KIROCREW_PORT` or 5476.

A self-managed app passes the secret its registration returned as `app_secret=`,
together with the Gateway's `base_url`: the default dials `KIROCREW_PORT` or 5476,
which can be another Gateway. The client exchanges that secret for its token and
again after a 401 or 403. `app_secret` is ignored without `app_name`. An explicit
`on_auth_expired` still renews the token instead.

For a remote Gateway, pass `token=...` or call `await client.authenticate()`
after entering the context. Local loopback requests need no token. Setting
`app_name`, with or without `app_secret`, does not authenticate during
`__aenter__`. The client sends `token` as the session cookie, so
it must be an app token or a session the Gateway issued: a sign-in link
(`kirocrew token`) is refused there until it is traded for a session with one
`GET /api/status?token=<link>` (redirects off; keep the `mc_token_<port>`
`Set-Cookie` value).

When the Gateway refuses the app secret exchange with 401, 403 or 429, the client
waits before it asks again. The wait is the refusal's `Retry-After` in seconds, and at
least 1 s doubling to 30 s over refusals in a row, never more than 300 s. The client
reads only a number of seconds, so an HTTP date or another value adds no wait. Any other
failed answer, a 5xx included, holds nothing. An exchange that the client sends and the
Gateway refuses raises `AUTH_EXPIRED` for every status, as in earlier versions. Inside
the wait, `authenticate()` returns
`False` and a 401 or 403 is raised without a new exchange, so an app whose secret went
stale stops asking on every request. The wait is per Gateway, app and secret, so a
corrected secret is tried at once, and a new client in the same process shares it. A
refusal that arrives after a longer wait was set never shortens it. A grant does not
change any wait, so a grant that arrives late cannot clear the wait of a later
refusal. At each exchange and each refusal the client first forgets the waits that ended
300 s ago or more, so a replaced secret leaves no entry behind for long, also while its
replacement is refused, and it keeps at most 256 waits. Clients
on several threads share the waits, and one lock keeps each change whole. The Gateway answers every refusal
at the secret check with a 403 with `code` `missing_secret` or `invalid_secret`, `Retry-After: 60`, and
`retryAfter` 60 in the body. The answer is the same for a first refusal and a repeat,
so it does not show that another caller was refused.

Token authentication uses the Gateway's port-scoped `mc_token_<port>` cookie. If
`base_url` omits the port, the client uses the scheme default (443 for HTTPS/WSS,
80 for HTTP/WS). A Gateway receiving a Host header without a port instead keys
the cookie to its own listen port, so a port-less URL matches only when the
Gateway listens on the scheme-default port. Pass an explicit port when it listens
elsewhere, including behind a reverse proxy that removes the port from Host.

Core requests retry 429 responses for every HTTP method, with two carve-outs: a
`429` carrying code `context_not_queued` (a full pending-context queue) is **not**
retried — only a turn drains that queue, so backoff cannot clear it — and surfaces
as the `CONTEXT_NOT_QUEUED` error code. A `429` carrying code `capacity_reached`
from `POST /api/chat/slots/{slot}/context` (the entry's source already holds the
per-source maximum) is not retried either, for the same reason; it surfaces as
`RATE_LIMITED` with `body["code"] == "capacity_reached"`. They retry 5xx
responses and transport failures only for `GET`, `PUT`, and `DELETE`; `POST` and `PATCH` are not replayed
when the server may already have applied them. A 401/403 refusal may still refresh authentication
and replay once because the Gateway rejected the request before applying it.

### Method Reference

The left column is the Gateway route a method calls; the right column is the
shipped Python method named in the sections above. A route with no method here
is called directly with `aiohttp` (or any HTTP client), using the paths in
[Gateway REST API Endpoints](#gateway-rest-api-endpoints).

`create_ws()` returns a `WsClient` bound to `/api/ws` with this client's auth
cookie. Its listeners (`on(type, cb)`, `on_slot(slot, type, cb)`, `on_raw`, and
`on_connection_change`) each return an unsubscribe function;
`connect()` starts a background reconnect loop with exponential backoff and
`disconnect()` stops it for good. When the client can refresh its token, it
does so before each reconnect.

| Route | Python |
|-------|--------|
| `GET /api/status` | `ping()` |
| `GET /api/status` | `get_status()` |
| `GET /api/system` | `get_system_info()` |
| `POST /api/chat/slots` | `create_slot(name, agent="")` |
| `GET /api/chat/slots` | `list_slots()` |
| `DELETE /api/chat/slots/{slot}` | `delete_slot(id)` |
| `GET /api/chat/slots/{slot}?limit=` | `get_slot_history(id, limit=50)` |
| `POST /api/chat` | `send_message(id, msg)` |
| `POST /api/chat` (streamed) | `stream_chat(id, msg)` → async iterator of chunk dicts; an SSE response ends only at `[DONE]` (transport failure or earlier clean close raises `NETWORK_ERROR` without retry), while a successful JSON queue, steer, or orchestrator-control receipt is yielded once and ends the iterator |
| `POST /api/chat/slots/{slot}/stop` | `stop_slot(id, force=False)` |
| `POST /api/chat/slots/{slot}/edit-resend` | `edit_resend(id, content, *, index=None, ts=None)` |
| `POST /api/spawn` | `spawn(task, agent="")` |
| `POST /api/spawn`, once per task | `spawn_many(tasks, agents=None)` |
| `GET /api/spawn` | `list_subagents()` (reads `agents`) |
| `GET /api/spawn/{agent_id}` | `get_subagent_status(id)` |
| `POST /api/crons` | `add_cron(name, **opts)` |
| `GET /api/crons` | `list_crons()` (reads `jobs`) |
| `PATCH /api/crons/{job_id}` | `update_cron(id, **opts)` (`PATCH`) |
| `DELETE /api/crons/{job_id}` | `remove_cron(id)` |
| `POST /api/crons/{job_id}/enable` (`enabled: false`) | `pause_cron(id)` |
| `POST /api/crons/{job_id}/enable` (`enabled: true`) | `resume_cron(id)` |
| `POST /api/lessons` | `add_lesson(rule, cat, scope="")` |
| `GET /api/lessons` | `list_lessons()` (reads `lessons`) |
| `DELETE /api/lessons` | `remove_lesson(query)` |
| `POST /api/send-message` | `send_notification(text, **opts)` |
| `GET /api/notifications` | `list_notifications()` → `{notifications, unread}` |
| `POST /api/notifications/ack` / `POST /api/notifications/ack-all` | `ack_notification(ts)` / `ack_all_notifications()` |
| `POST /api/chat/slots/{slot}/approve` | `resolve_approval(request_id, "approved", slot_id=slot, pattern=pattern)`; command/base trust passes the pending card pattern |
| `POST /api/chat/slots/{slot}/approve` | `resolve_approval(request_id, "rejected", slot_id=slot)` |
| `POST /api/chat/slots/{slot}/approve` or `POST /api/approvals/{id}/{action}` | `resolve_approval(id, action="approve", slot_id="", *, pattern="", request_mid="", instance="")`; `request_mid` (a slot row's `meta.mid`, needs `slot_id`) sends the slot route's `origin: "native"` target, `instance` (with the record's `slot` as `slot_id`, from `list_approvals()`) sends `?origin=coordinator&slot=&instance=` on `/api/approvals/{id}/{action}`; one of them, never both; without either the bare id is sent, the form a later Gateway refuses; `approve`/`approved` and `reject`/`rejected` are aliases; without a slot, accepted actions are `approve`, `reject`, `reject_once`; with a slot, accepted actions are `approved`, `rejected`, `trust`, `trust_reads`, `trust_command`, `trust_base`, `yolo`; command/base trust requires `pattern` |
| `GET /api/approvals` | `list_approvals()`; pending background approvals only (cron, autonudge, subagent, task runner), never a slot's own tool prompts; empty for an app token |
| `GET /api/config/kirocrew` | `get_gateway_config("kirocrew")`, then read `agent.approval_mode` |
| `POST /api/chat/mode` | `set_approval_mode(mode, slot_id="")`; accepted modes are `normal`, `trust_reads`, `trust`, `yolo`; `normal`, `trust_reads`, and `trust` may target one slot, while `yolo` is process-global and rejects `slot_id` |
| `GET /api/models` | `list_models()` |
| `POST /api/chat/slots/{slot}/model` | `set_slot_model(slot, model)` |
| `GET /api/config/{key}` | `get_gateway_config(key)`; `key` is one of `GATEWAY_CONFIG_KEYS` (`kirocrew`, `stt`, `theme`, `default-agent`) |
| `PUT /api/config/{key}` | `set_gateway_config(key, val)` (`PUT`, same keys) |
| `GET /api/mcp` | `list_mcp_servers()` (`GET /api/mcp`) |
| `PUT /api/mcp/servers/{name}` | `register_mcp_server(name, cmd, args?, env?)` |
| `DELETE /api/mcp/servers/{name}` | `remove_mcp_server(name)` |
| `POST /api/chat` (with `agent`) | `dispatch_agent(agent, prompt)` |
| `POST /api/spawn` | `dispatch_agent_async(agent, prompt)` |
| `GET /api/spawn/{agent_id}` | `get_task_result(id)` |
| none (a local path) | `get_app_data_dir()` → `Path` |
| `GET /api/apps/{name}/config` | `get_app_config()` |
| `PUT /api/apps/{name}/config` | `set_app_config(cfg)` |
| `GET /api/memory/episodic/search` | `memory_search(q, top_k=8)` (sent as `limit`, capped at 50) |
| `POST /api/stt/transcribe` | `transcribe(audio_bytes, *, filename=, content_type=)` → text; transport failures raise `NETWORK_ERROR` without retry |
| `GET /api/ws` (WebSocket) | `create_ws()` → `WsClient` (see above) |
| `POST /api/chat/slots/{slot}/context` | `inject_context(slot, content, *, source?, ephemeral?, max_age?)` |
| `POST /api/chat/slots/{slot}/context`, once per entry | `flush_pending_context(slot)` |
| none (client-side) | `set_default_slot(slot)` |

When `send_message` targets the default slot it flushes buffered context first.
An entry the Gateway refuses for good (`context_not_queued`, the per-source
`capacity_reached` or `context_secret_shaped`) is dropped so it cannot block
the send, and the send still goes through. Read the `last_flush_dropped`
property after the call to see how many entries that send dropped:
`send_message` resets it to 0 before it sends, and a direct
`flush_pending_context` call sets it too, including when the flush raises on a
transient failure.

```python
await mc.send_message("slot-1", "hello")
if mc.last_flush_dropped:
    print(f"{mc.last_flush_dropped} context entries were dropped; the turn ran without them")
```

`last_flush_dropped` belongs to the client, not to one call, so it describes a
send only while sends on that client do not overlap; a later overlapping send or
flush overwrites it. When you send concurrently, flush first and read the count
that call returns, which is that call's alone:

```python
dropped = await mc.flush_pending_context("slot-1")
await mc.send_message("slot-1", "hello")
```

The standalone package exports `KiroCrewClient`, `KiroCrewError`, `ErrorCode`,
`WsClient`, `WsEvent` and `GATEWAY_CONFIG_KEYS`. It does not export
`AppManifest`, `AppLifecycleSDK`, `GatewayManager` or proxy-auth helpers. Validate
manifests through the main package's install path, manage the Gateway with the `kirocrew` CLI, and use
`kiro_crew.apps.proxy_auth` only from a backend that can import the main package.

### Host-local helpers

`kirocrew_client.host_local` holds the
[Backend SDK](#backend-sdk-kiro_crewappsbackend_sdk) helpers an app's own process can
run by itself, so an app that does not import `kiro_crew` keeps the same behaviour. It is standard library only: importing it loads none of the HTTP
clients' dependencies, and nothing in it calls the Gateway.

| Area | Names |
|---|---|
| Platform | `IS_POSIX`, `IS_WINDOWS`, `IS_MACOS`, `IS_LINUX` |
| Files | `is_link_or_junction` (a Windows junction counts as a link), `open_file_no_reparse` (`O_NOFOLLOW`; every reparse point refused on Windows) |
| Processes | `kill_and_reap`, `kill_process_tree`, `kill_process_tree_async`, `kill_popen_tree`, `process_descendants`, `run_killing_tree_on_timeout`, `REAP_TIMEOUT_SECS` |
| Liveness | `pid_identity_alive`, `current_process_identity`, `pid_exists` (none of them sends `os.kill(pid, 0)` on Windows, where it terminates the target) |
| Tools | `trusted_git_bin`, `trusted_system_bin`, `trusted_system_bin_quiet` (fixed system folders, never `PATH`) |
| Threads | `blocking_pool`, `EnqueueOnlyThreadPoolExecutor` (`submit` never waits on a thread start) |
| Git | `GitHookScanError`, `git_hook_disable_args_unsandboxed` and its `_async` form, `config_hook_disable_args`, `reap_stale_tmp_packs`, `TMP_PACK_MAX_AGE_S` |

```python
from kirocrew_client.host_local import kill_and_reap, trusted_git_bin
```

What needs the host's authority is not here. The Backend SDK's
`git_hook_disable_args` lists the hook names inside the Gateway's OS sandbox, so a
git call that runs in that sandbox keeps using it; `git_hook_disable_args_unsandboxed`
is for a git the app's process runs itself, and `config_hook_disable_args` takes the
caller's own runner. Each name copies the host's implementation, so a check the host
tightens later reaches an app only through a new release of this package.

---

## Error Handling

All `kirocrew-client` errors are `KiroCrewError` instances with `code`,
`status` and `body` attributes. The message is `str(e)`.

| Code | Trigger | Retried? |
|------|---------|----------|
| `AUTH_REQUIRED` | Remote connection without token | No |
| `AUTH_EXPIRED` | 401/403 response | No (calls on_auth_expired if set) |
| `VALIDATION_ERROR` | Invalid input | No |
| `NOT_FOUND` | 404 response | No |
| `RATE_LIMITED` | 429 response | Yes (Retry-After or backoff), except a pending-context 429 with code `capacity_reached` (per-source maximum): no, only a turn drains it |
| `CONTEXT_NOT_QUEUED` | 429 with code `context_not_queued` (pending-context queue full) | No (only a turn drains the queue) |
| `CONTEXT_SECRET_SHAPED` | 400 with code `context_secret_shaped` (credential-shaped pending context) | No (the same bytes are always refused) |
| `SERVER_ERROR` | 5xx response | `GET`/`PUT`/`DELETE`: yes; `POST`/`PATCH`: no |
| `NETWORK_ERROR` | Timeout, connection failure, or truncated chat stream | Core `GET`/`PUT`/`DELETE`: yes; core `POST`/`PATCH`, `stream_chat`, and `transcribe`: no |
| `WS_DISCONNECTED` | Reserved enum value; `WsClient` reconnects on its own and does not raise it | No |

```python
from kirocrew_client import KiroCrewError

try:
    await mc.send_message("slot-1", "hello")
except KiroCrewError as e:
    print(e.code, str(e), e.status)
```

### Permission refusals

An app token may call its own namespace (`/apps/<name>/...` and
`/api/apps/<name>/...`), `/api/ws`, `/api/notifications/push`, and the `/api/`
paths its approved `permissions.api` entries cover. Any other `/api/` path answers
403 with a body that names the cause and the fix, so `str(e)` is enough to act on:

| `code` | Cause | Fix |
|--------|-------|-----|
| `app_disabled` | The app is turned off, or was uninstalled, while its token is still valid. None of its entries apply. | The owner opens the app's page (`/apps/detail/<name>`) and clicks **Enable**. |
| `app_permission_not_approved` | The installed version declares an entry that covers the path, but the owner has not approved it yet. An update that adds an entry leaves it this way. | The owner opens the app's page (`/apps/detail/<name>`) and clicks **Approve new permissions**. The call works within 30 seconds of the approval. |
| `app_permission_not_declared` | No entry in the installed `app.json` covers the path. | Add the path, or a pattern covering it, to `permissions.api`, install that version (`kirocrew app update <name>`, or register the new manifest again for an app that registers itself), then have the owner approve the new entry. |
| `app_permission_unavailable` | The app's permissions could not be read, or an update of the app is in progress. | Retry. If it persists, check the app with `kirocrew app info <name>`. |

```json
{
  "error": "App \"Ledger Lens\" cannot call /api/memory/search yet. Its installed version asks for the new API permission \"/api/memory/*\", which the dashboard owner has not approved. To fix this, the dashboard owner opens the app's page (Apps, Library, then Details on Ledger Lens, or /apps/detail/ledger-lens) and clicks \"Approve new permissions\". ...",
  "code": "app_permission_not_approved",
  "pending_approval": ["/api/memory/*"]
}
```

`pending_approval` lists the held-back entries that cover the path and is empty
for the other two codes. A route can also refuse an app token for its own reasons
after this check passes, for example `403 owner_only`; a `permissions.api` entry
does not change those.

A few host routes exist only for an app's page, and they answer only while an
enabled app holds an approved `permissions.api` entry inside their namespace:
`POST /api/project-scaffold/scan` and `POST /api/project-scaffold/create`, in
`/api/project-scaffold`. Enabled means the owner turned the app on, the same rule your
app token follows; a record that only reads enabled is not enough. Until then they
answer every caller, the dashboard owner included, `403 app_not_enabled`. When the
app reads enabled but the host has no record of the owner's enable, which an app
enabled before version 0.12.1 can have, the `error` says so: turning the app off and on
again fixes it. Declare the namespace itself, or an exact `=` entry per route: a broad
entry such as `/api` or `/api/*` lets your token call the path, but it does not turn
the routes on.

---

## Gateway REST API Endpoints

The `useAppApi()` hook can call declared paths, while the Python
client wraps the subset named below. These API routes require the appropriate
dashboard, app, or internal credential; a bare `curl` request is not authenticated.

### Core endpoints used by the Python client

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/status` | Gateway status and connectivity check |
| GET | `/api/system` | System metrics |
| GET/POST | `/api/chat/slots` | List or create chat slots. Right after a gateway start the list is answered once every saved chat is back, so give that read 30 s or more |
| GET/DELETE | `/api/chat/slots/{slot}` | Read slot detail/history or delete a slot |
| POST | `/api/chat` | Send a chat turn |
| GET/POST | `/api/spawn` | List or start subagents |
| GET | `/api/spawn/{agent_id}` | Read subagent status |
| GET/POST | `/api/crons` | List or create cron jobs (the list cuts each job's `last_result` and `last_error` to a preview) |
| GET/PATCH/DELETE | `/api/crons/{job_id}` | Read, update or delete a cron job (the read carries `last_result` and `last_error` whole) |
| POST | `/api/crons/{job_id}/enable` | Pause or resume a cron job |
| POST | `/api/crons/{job_id}/run` | Run a cron job now |
| POST | `/api/crons/{job_id}/cancel` | Cancel a running cron job |
| POST | `/api/crons/{job_id}/ack` | Acknowledge a cron job's notification |
| GET/POST/DELETE | `/api/lessons` | List, add, or remove lessons |
| POST | `/api/send-message` | Send a notification/message |
| GET | `/api/mcp` | List MCP server configuration |
| PUT/DELETE | `/api/mcp/servers/{name}` | Register or remove an MCP server |
| GET | `/api/memory/episodic/search` | Search memory |
| POST | `/api/chat/slots/{slot}/context` | Inject silent context |
| GET | `/api/chat/slots/{slot}/question` | Read an owned slot's pending question cards (needs `permissions.sessionApproval`) |
| POST | `/api/chat/slots/{slot}/question/answer` | Answer or decline an owned slot's blocking question (needs `permissions.sessionApproval`) |
| POST | `/api/member-records/{slug}` | Append one record to a Bot's Dashboard fold (needs the `/api/member-records/*` grant; see [Member records](#member-records)) |

### App Management

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/apps` | List all installed apps, each with cached `update` state, `permissionsWaiting` (true while an enabled app has permissions waiting for approval on its page, Connection tools approved under an older sign-in included; absent when its read raises an error, or when nothing is found while a Crew API approval record or the owner's browser sites cannot be read) and, if declared, a `startup` row (`entry`, `state`, `reason`; `digest` only when admitted). The answer carries a weak `ETag` and `Cache-Control: private, no-cache`, so an unchanged list answers `If-None-Match` with a body-less 304 |
| GET | `/api/apps/registry` | List available apps from registry |
| GET | `/api/apps/blob?repo=&path=&ref=` | Proxy images from a registry app's git repo |
| POST | `/api/apps/install` | Install from local path (owner only) |
| POST | `/api/apps/register` | Register a self-managed app (owner only) |
| POST | `/api/apps/registry/install` | Install from registry (owner only) |
| POST | `/api/apps/registry/install-stream` | Install from registry with an SSE progress stream (owner only) |
| GET | `/api/apps/{name}` | Get app details, including cached `update` state |
| GET | `/api/apps/{name}/manifest` | Get app manifest |
| GET/PUT | `/api/apps/{name}/config` | Read/write app config (PUT from a dashboard subject: owner only). A GET carries the file's `ETag`, and a PUT with `If-Match` is written only while the file still has that tag, else 412 `config_changed` |
| POST | `/api/apps/{name}/update` | Update installed app (owner only) |
| POST | `/api/apps/{name}/uninstall` | Uninstall app (owner only) |
| POST | `/api/apps/{name}/enable` | Enable app (owner only) |
| POST | `/api/apps/{name}/disable` | Disable app (owner only) |
| POST | `/api/apps/{name}/dev` | Toggle dev mode (live reload) — body `{"enabled": bool}` |
| POST | `/api/apps/{name}/open` | Launch app via openCommand (owner only) |
| GET | `/apps/{name}/ui/{path}` | Serve app UI bundle files. A `startup:<digest>/` prefix (64 lower-case hex digits) requires a current matching startup approval and approved file bytes, otherwise 409 `app_startup_approval_required`. Relative imports inherit it. After stripping that prefix, `{path}` is a forward-slash relative path: one holding `..`, a backslash or a colon, or starting with `/`, answers 400 `invalid path` before any file-system call. Malformed prefixes return 400. Ordinary URLs retain their behavior; for an app that holds a startup approval each file is checked against its approved hash and answers the same 409 when it does not match |
| * | `/apps/{name}/api/{path}` | Reverse proxy to app backend (HMAC-signed). An ordinary response is bounded at 30s total. A `text/event-stream` response has no total, but must emit an event or a `:` comment at least every 60s, or it is cut |

"Owner only" routes answer 403 `owner_only` to a dashboard subject that is not
the owner, and to every app token, including an app calling its own
`/api/apps/<self>/...` path. A config `PUT` from an app token is scoped by the
token's own app permissions instead.

### Reverse Proxy Authentication

The gateway signs each proxied request with `X-KiroCrew-Proxy: <timestamp>:<hmac-sha256>`. The
HMAC is computed over the message `timestamp:method:/api/path[?query]:sha256(body)` using the
app secret as the key, where `sha256(body)` is the hex SHA-256 digest of the raw request body
(an empty body hashes the empty byte string, `e3b0c442...`). Binding the body hash means a
tampered body invalidates the signature. Backends verify with a constant-time comparison and
reject requests whose timestamp is not within ±60s of now.

The gateway forwards none of the caller's credentials. It drops the `Cookie` and
`Authorization` headers, and it removes every `token` field from the query string,
because the gateway reads `?token=` as the dashboard or app token. Every other
query field reaches the backend with its exact bytes, and the signature covers the
query the backend receives. Do not name one of your own API's query parameters
`token`: the gateway would read it as a credential and the backend would never see it.

A Python app backend whose environment can import `kiro_crew` (the built-in app backends run as child processes and still import it) verifies this with the gateway's own helper:

```python
from kiro_crew.apps.proxy_auth import raw_request_target, verify_proxy_request

body = await request.read()
if not verify_proxy_request(
    request.headers.get('X-KiroCrew-Proxy', ''),
    method=request.method,
    target=raw_request_target(request),
    body=body,
):
    return Response(status=401)
```

Every argument after the header value is keyword-only. Pass the target through
`raw_request_target`: the gateway signs the request-target exactly as it went on
the wire, and rebuilding it from a decoded path diverges from the signed bytes as
soon as a query parameter carries a space or a non-ASCII character.

A backend that cannot import `kiro_crew` (a different language, or a Python
environment without the package) computes the HMAC itself, exactly as the Node.js
paragraph below describes.

Node.js app backends can verify the signature directly: compute
`HMAC-SHA256(timestamp:method:/api/path[?query]:sha256(body), app_secret)` and compare against
the value in the `X-KiroCrew-Proxy` header (constant-time), rejecting stale timestamps.

> **Body-bound signature:** every verifier must bind `sha256(body)` while keeping the
> constant-time compare and the ±60s freshness window. A gateway that signs body-bound
> HMACs fails verification against any verifier that omits the body hash, so a
> backend that implements the HMAC itself has to be updated in lockstep with the gateway.

#### Replay-proof v2 signature

`X-KiroCrew-Proxy` has no nonce. Anyone who sees one signed request can send the
same bytes to the backend port again, and a v1 verifier accepts the copy until the
60-second window closes. To close that gap, the gateway also sends two more headers
on every proxied request, to every app, with no manifest change:

```text
X-KiroCrew-Proxy-Nonce: <32 lowercase hex characters, fresh per request>
X-KiroCrew-Proxy-V2: <timestamp>:<hmac-sha256>
```

The v2 HMAC uses the app secret as the key, over:

```text
v2:<timestamp>:<nonce>:<method>:<raw-target>:<sha256(body)>
```

`<timestamp>`, `<raw-target>` and `<sha256(body)>` are the same values v1 signs.
The `v2:` prefix keeps the two MACs apart, so neither header can stand in for the
other. A backend that accepts a request only once per nonce refuses a replay.

v1 still works. `X-KiroCrew-Proxy` keeps its name, its value and its signed string,
and a backend that does not know the new headers ignores them. Moving to v2 is
optional and adds replay protection. The gateway strips any copy of either new
header that the caller sent, so a page cannot pick its own nonce.

A Python backend that can import `kiro_crew` verifies v2 with the gateway's helper:

```python
from kiro_crew.apps.proxy_auth import (
    ProxyPrincipalReplayCache,
    raw_request_target,
    verify_proxy_request_v2,
)

proxy_replays = ProxyPrincipalReplayCache()  # one per process, not per request

body = await request.read()
if not verify_proxy_request_v2(
    request.headers.get('X-KiroCrew-Proxy-V2', ''),
    request.headers.get('X-KiroCrew-Proxy-Nonce', ''),
    method=request.method,
    target=raw_request_target(request),
    body=body,
    replay_cache=proxy_replays,
):
    return Response(status=401)
```

The cache keeps each accepted nonce until its 60-second window closes. When it is
full, it refuses new requests instead of evicting a live nonce, because an evicted
nonce could be replayed. Each nonce stays in the cache for 60 seconds, so the
default `max_entries=4096` holds about 68 requests a second. Above that rate the
verifier refuses real traffic with 401. A busier backend sets `max_entries` to at
least 60 times its peak requests per second.

A Node.js backend has no SDK package to import. This dependency-free reference
verifier does the same checks; copy it into the backend:

```js
import { createHash, createHmac, timingSafeEqual } from 'node:crypto';

const MAX_SKEW_SECONDS = 60;
const NONCE_RE = /^[0-9a-f]{32}$/;
const TIMESTAMP_RE = /^[0-9]{1,12}$/;

// Create one verifier per backend process, so its nonce cache outlives each request.
export function createProxyV2Verifier(secret, { maxEntries = 4096 } = {}) {
  const seen = new Map(); // nonce -> expiry, in epoch seconds

  // signature: the X-KiroCrew-Proxy-V2 header. nonce: X-KiroCrew-Proxy-Nonce.
  // target: req.url, which is the raw request-target. body: the raw body as a Buffer.
  return function verify({ method, target, body, signature, nonce, now = Date.now() / 1000 }) {
    if (!secret || typeof signature !== 'string' || typeof nonce !== 'string') return false;
    if (!NONCE_RE.test(nonce)) return false;
    const sep = signature.indexOf(':');
    if (sep < 0) return false;
    const ts = signature.slice(0, sep);
    const given = Buffer.from(signature.slice(sep + 1), 'utf8');
    if (!TIMESTAMP_RE.test(ts) || Math.abs(now - Number(ts)) > MAX_SKEW_SECONDS) return false;

    const bodyHash = createHash('sha256').update(body ?? Buffer.alloc(0)).digest('hex');
    const expected = Buffer.from(
      createHmac('sha256', secret)
        .update(`v2:${ts}:${nonce}:${method}:${target}:${bodyHash}`)
        .digest('hex'),
      'utf8',
    );
    if (given.length !== expected.length || !timingSafeEqual(given, expected)) return false;

    // Record the nonce last, so only a request that passed every check takes an entry.
    for (const [key, expiry] of seen) if (expiry < now) seen.delete(key);
    if (seen.has(nonce) || seen.size >= maxEntries) return false;
    seen.set(nonce, Number(ts) + MAX_SKEW_SECONDS);
    return true;
  };
}
```

Call it from the request handler after reading the whole body:

```js
const verifyProxy = createProxyV2Verifier(process.env.KIROCREW_PROXY_SECRET ?? '');

if (!verifyProxy({
  method: req.method,
  target: req.url,
  body: rawBody,
  signature: req.headers['x-kirocrew-proxy-v2'],
  nonce: req.headers['x-kirocrew-proxy-nonce'],
})) {
  res.writeHead(401).end();
  return;
}
```

#### Signed principal claim

`X-KiroCrew-Proxy` proves that the gateway forwarded a request. It does not say who
the gateway authenticated. An app that needs to know sets
[`backend.signedPrincipal: true`](manifest-reference.md) in its manifest. The gateway
then adds `X-KiroCrew-Principal` to every request it proxies to that backend. An app
without that exact opt-in receives no new header, and its `X-KiroCrew-Proxy` bytes
do not change. The gateway strips any `X-KiroCrew-Proxy`, `X-KiroCrew-Proxy-V2`,
`X-KiroCrew-Proxy-Nonce` or `X-KiroCrew-Principal` header the caller sent, so a
backend only ever sees the gateway's own values.

The header value is the encoded claim, a period, and an HMAC:

```text
<base64url-canonical-json>.<hmac-sha256>
```

The decoded claim has exactly these five fields:

```json
{
  "issuedAt": 1791589507,
  "kind": "owner-session",
  "ownerId": "demo-owner",
  "requestId": "0123456789abcdef0123456789abcdef",
  "version": 1
}
```

Canonical JSON sorts the keys and adds no whitespace. The base64url encoding has no
padding. The HMAC uses the app secret as the key, over these newline-separated lines:

```text
kirocrew-proxy-principal-v1
<issuedAt>
<method>
<raw-target>
<sha256(body)>
<base64url-canonical-json>
```

`<raw-target>` and `<sha256(body)>` are the same values `X-KiroCrew-Proxy` signs, so
the claim is bound to one method, target and body.

The gateway assigns the first kind that matches:

| Kind | Assigned when | `ownerId` |
|---|---|---|
| `agent-tool` | Internal authentication granted the call. MCP tools, agents, subagents and crons reach admitted gateway routes this way. | empty |
| `app-token` | The caller authenticated with an app token. | empty |
| `owner-action` | Kiro Crew itself calls a route your [`ownerActions.own`](manifest-reference.md) declares, because the owner said yes. Signed on every such call, with or without `backend.signedPrincipal`, and never for a request the proxy forwards. | empty |
| `owner-session` | A dashboard session cookie authenticated the request, the request is not a `?token=` link exchange, and the caller is the dashboard owner. The owner of a personal Crew reaching it through the Kiro relay is this kind too. | the owner's user id |
| `none` | Any other request, such as a `?token=` link exchange or an authenticated non-owner. | empty |

`agent-tool` is checked first, so an internal caller never becomes `owner-session`,
even when the same request also carries the owner's cookie.

A Python backend that can import `kiro_crew` verifies the claim with the gateway's
helper:

```python
from kiro_crew.apps.proxy_auth import (
    PRINCIPAL_OWNER_SESSION,
    ProxyPrincipalReplayCache,
    raw_request_target,
    verify_proxy_principal_claim,
)

principal_replays = ProxyPrincipalReplayCache()  # one per process, not per request

body = await request.read()
claim = verify_proxy_principal_claim(
    request.headers.get('X-KiroCrew-Principal', ''),
    method=request.method,
    target=raw_request_target(request),
    body=body,
    replay_cache=principal_replays,
)
if claim is None or claim.kind != PRINCIPAL_OWNER_SESSION:
    return Response(status=403)
```

The replay cache keeps each accepted `requestId` until its 60-second window closes,
and it rejects the same id a second time. When the cache is full, it rejects new
claims instead of evicting a live id.

A backend that cannot import `kiro_crew` verifies the claim in this order:

1. Require the header and the app secret.
2. Split the header at its last period.
3. Decode the claim. Reject malformed JSON and any missing or extra field.
4. Require `version` 1 and one of the four kinds.
5. Require a `requestId` of 32 lowercase hexadecimal characters.
6. Require a non-empty `ownerId` for `owner-session` and an empty one for every other kind.
7. Reject an `issuedAt` more than 60 seconds from the backend's clock.
8. Recompute the HMAC over the lines above and compare it in constant time.
9. Reject a `requestId` already accepted inside its window, and record the new one
   atomically before the request runs.

A valid claim proves which kind of caller the gateway authenticated for this exact
request. It does not grant an action or a resource. The backend still runs its own
checks on what the request asks to do and on which resource it touches.

### Backend Environment Variables

The gateway spawns each `backend.entryPoint` app as a sandboxed child and injects a fixed,
generic set of environment variables. No app-specific variables are ever injected.

| Variable | Always set | Meaning |
|---|---|---|
| `PORT` | yes | The loopback port your backend must bind (`127.0.0.1:$PORT`). |
| `HOST` | yes | `127.0.0.1`, the address to bind. Frameworks that read `HOST` bind loopback with no author work; a backend that ignores it must still pass `127.0.0.1` itself, because a listen on the port alone (Node's `listen(PORT)`) binds every interface. |
| `KIROCREW_APP_NAME` | yes | This app's installed name. |
| `KIROCREW_HOME` | yes | The gateway's resolved data home, so the backend reads the same app tree. |
| `KIROCREW_GATEWAY_ORIGIN` | only with bound-port evidence | The gateway's own origin, `http://<bound host>:<bound port>`, for calling back to the gateway (for example `POST /api/notifications/push`). It is set ONLY from the address the gateway ACTUALLY bound: its exported `KIROCREW_BOUND_PORT` (required to be numeric and in `1..65535`), with the host `127.0.0.1` for loopback and wildcard binds and `[::1]` for an IPv6-loopback bind. A gateway bound to one specific interface omits the variable entirely: backend callbacks carry no `Origin` header, which the gateway's CSRF barrier trusts only from a loopback peer, so a specific-interface origin would have every mutating callback refused. It is never your app's `PORT`, an inherited `KIROCREW_PORT`, a config value, a default, or a request-derived value, so a child can never be pointed at a sibling gateway. Without loopback bound-address evidence the variable is omitted entirely (see below). |
| `KIROCREW_PROXY_SECRET` | only if a secret exists | The per-app secret used to verify the `X-KiroCrew-Proxy` header (see above). |
| `KIROCREW_SPAWNED` | yes | `1`: a Kiro Crew gateway spawned this process. |
| `KIROCREW_SPAWN_INSTANCE` | yes | An id unique to this spawn. |
| `KIROCREW_GATEWAY_ORIGIN_PROOF` | only if a secret exists and the origin is set | `HMAC-SHA256(app_secret, KIROCREW_GATEWAY_ORIGIN)`, hex. Recompute it with your secret to confirm the injected origin was minted by this gateway, rather than an inherited or spoofed env value. Omitted whenever the origin is omitted (nothing to prove) or no secret exists (nothing to key it with). |

Security and lifecycle:

- When a backend's leader exits and leaves its process group behind, the gateway
  reaps that group by signalling only the members that carry both
  `KIROCREW_SPAWNED` and this spawn's `KIROCREW_SPAWN_INSTANCE`. A child process
  your backend starts must inherit both and stay in the backend's session group,
  or it is not reaped.
- On Windows every program your backend starts ends with the gateway, also when the gateway
  restarts itself or is killed. A program that must go on without the gateway has to ask to
  leave: in Python, start it with
  `creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW`.
  Without the second flag (`CREATE_NEW_CONSOLE` and `DETACHED_PROCESS` do as well) it shares
  your backend's console and ends with that. Node's `detached: true` does not ask to leave.
  A stop of your backend (the owner turns your app off or updates it, or the gateway stops in
  order) still ends such a program while the process that started it runs, so let a short
  helper process start it and exit.
- `KIROCREW_PROXY_SECRET` is the backend's only channel for its secret. The gateway keeps
  the secret where no sandbox can read it, the backend's own included, and never in the
  app's folder. An app installed before this keeps working once its secret is handed over
  again: the old `.app_secret` file is never accepted, the next backend start stores a NEW
  secret and passes it here, and a self-managed app gets one in the response of its next
  registration (pass it to the Python client as `app_secret=`). A backend left running
  across the upgrade has no secret until it restarts.
- A backend that runs in the gateway process (`backend.hooks`, no `entryPoint`) gets no
  secret and needs none: [`ctx.app_token()`](#app-token-ctxapp_token) returns its app
  token and `ctx.gateway_origin()` the origin to call. The first load of its hooks after the upgrade stores a new secret and removes
  the old file, as a spawn does.
- An app's agent MCP servers (the stdio `mcpServers` its agents declare, which kiro-cli
  starts in the agent sandbox) get neither a secret nor an app token, so they cannot
  call the app's own routes. From level 83 the stdio servers the app's manifest declares
  get the app's name and its data folder
  ([MCP Server Environment Variables](#mcp-server-environment-variables)).
- If the app has no secret, the gateway injects neither the secret nor anything derived from
  it (including the proof); a secret-less backend is otherwise unchanged.
- `KIROCREW_GATEWAY_ORIGIN` is fail-closed: it is present only when the gateway has real
  evidence of the port it bound. A gateway that has not exported a valid `KIROCREW_BOUND_PORT`
  hands the backend no origin, so a backend that needs a callback base stays dormant rather
  than trusting a guessed address.
- The origin and its proof are recomputed on every spawn, so a gateway restarted on a
  different bound port hands the backend the current origin. That freshness guarantee is
  scoped to SPAWNED instances: an externally managed backend the gateway ADOPTS (already
  healthy on its port) keeps the environment of the generation that started it, so its
  origin can be stale. A backend that keeps a long-lived callback base should treat
  persistent push failures as a stale origin and restart to pick up the current one.
- The proof is a SPAWN-TIME attestation, not a liveness or freshness signal: it says the
  origin value in your environment was planted by a gateway holding your app secret
  when your process started. Because the secret persists across gateway generations, a
  stale origin (the adopted case above) still carries a valid proof — verifying the proof
  tells you the origin was not planted by a secret-less spawner, and nothing about whether
  that gateway is still the one serving. Do not use it as origin-trust for a long-lived
  process; use the push-failure/restart guidance above for that.

Using the origin for notifications:

An entryPoint backend that declares `notifications.channels` in `app.json` pushes with
`POST {KIROCREW_GATEWAY_ORIGIN}/api/notifications/push`, authenticating with its app secret
(see App Notifications). Verify `KIROCREW_GATEWAY_ORIGIN_PROOF` before you trust the origin as
your callback base. If `KIROCREW_GATEWAY_ORIGIN` is unset the gateway did not publish a
bound-port origin, so the backend has no callback base and should not push.

To read and clear what it pushed, a backend that declares `/api/notifications/own` in
`permissions.api` calls `GET {KIROCREW_GATEWAY_ORIGIN}/api/notifications/own` (returns
`{notifications, unread}`) and `POST .../own/ack` with `{"ts": "<note ts>"}`. The
gateway answers only the notes it stamped with your app's name, so the list is exactly
the one behind your sidebar badge; another app's note reads as `404`. The dashboard page
gets the same list from `useAppNotifications()`. Both need `APP_SDK_LEVEL >= 4`: an
older host answers the routes with `404`, and a page that must also load there reads
the hook through a namespace import (`sdk.APP_SDK_LEVEL >= 4 && sdk.useAppNotifications`).

### MCP Server Environment Variables

Level 83. The gateway sets two variables on every stdio server your manifest's
`mcpServers` declares, except one whose `command` is `kirocrew` and a python one whose
`args` launch a `kiro_crew` module:

| Variable | Meaning |
|---|---|
| `KIROCREW_APP_NAME` | This app's installed name. |
| `KIROCREW_APP_DATA_DIR` | This app's own data folder, the one `ctx.data_dir` names in your backend. The gateway creates it, owner-only, when it registers the server. |

Your manifest cannot choose either value: the gateway's replaces any value the entry
declares. Nothing else is added: no `KIROCREW_HOME`, no app secret and no app token.

In a server whose data home is the gateway's, the backend SDK names that read
`KIROCREW_APP_NAME` (`audit_log`, `start_sandboxed_child`, `verified_download`,
`read_sealed_record`, and `hide_data_home=True`) act for your app, as they do in your
backend. Where the server's data home is another one, so `KIROCREW_APP_DATA_DIR` is not
your app's folder in it, they refuse with `LookupError`, as they do when the name is
unset. On a gateway that runs with `KIROCREW_HOME` set, the default agent engine (KAS)
starts your server without it, so the server's data home is the default one and these
names refuse there; the two variables still arrive. The same holds for
`record_tool_invocation` (level 92): where the server's data home is another one, no
writer acts for your app, so a non-critical row is not written and a critical one raises
`LookupError`.

A server that must also run on a gateway below level 83, or that a launch can start
without the entry's env, treats a missing variable as unknown.

## App Dev Mode (live reload)

Dev mode speeds up app-UI iteration: no manual copy-and-hard-refresh loop. When
an installed app is in dev mode the gateway serves its UI files with
`Cache-Control: no-store` and watches the app's `ui/` directory; on any file
change it broadcasts an `app_reload` WebSocket event and the dashboard reloads
the app so edits appear immediately.

The recommended setup symlinks the **whole `ui/` directory** —
`~/.kiro/crew/apps/<name>/ui` → your source tree — so the watcher sees edits at
the real files. Link the directory, **never individual files inside it**: the
UI route opens the final path component with `O_NOFOLLOW` (a swap-resistant
open), so a per-file symlink like `ln -s ~/src/app/dist/index.mjs ui/index.mjs`
answers `404` — indistinguishable from "not built yet". The directory link
works because the route resolves the ui root *through* the link before
validating files against it.

On Windows, make the link a **directory junction** instead: from `cmd`, keep
the installed `ui\` as a backup
(`ren "%USERPROFILE%\.kiro\crew\apps\<name>\ui" ui.bak`), run
`mklink /J "%USERPROFILE%\.kiro\crew\apps\<name>\ui" "<source>\ui"`, then re-run
`kirocrew app dev <name> --confirm-out-of-install-root` so the dev grant binds
to the link target. A junction needs no privilege; a directory symlink there needs Developer Mode or
an elevated shell (Windows PowerShell 5.1's `New-Item -ItemType SymbolicLink`
needs elevation even with Developer Mode on). The junction target must be a
local absolute path. The UI route and the dev watcher follow a junction the
same way they follow a symlink.

**Contract surface:**

- **`installed.json` field — `dev: bool`** (default `false`): persisted per-app
  flag. Tolerant on read (absent ⇒ `false`); reversible; no migration needed.
  Builtin apps cannot enter dev mode. This field controls **watching and
  `no-store` serving only** — it is app-writable metadata and never authorizes
  anything by itself (see the grant record below).
- **Endpoint — `POST /api/apps/{name}/dev`**, body `{"enabled": <bool>}`.
  Returns `{"name": <name>, "dev": <bool>}`. `400` for a non-boolean body,
  a builtin app, an unsafe app name, or a refused grant (see below); `404` if
  the app is not installed. Behind the standard gateway auth; emits an
  `app_dev_mode` SEL audit event. The endpoint deliberately has no field to
  confirm an out-of-install root — that confirmation is CLI-only (below).
- **WebSocket event — `app_reload`**, payload `{"app": <name>, "ts": <float>}`.
  Re-dispatched to the frontend as the `mc:app-reload` window CustomEvent; the
  AppHost triggers a full page reload for the matching app. The gateway sends the
  same event after any successful install or update of an app, dev mode or not,
  so an open dashboard does not keep running the old UI; a page that loaded the
  app earlier reloads when it next opens it.
- **CLI — `kirocrew app dev <name> [--off] [--confirm-out-of-install-root]`**:
  toggles the flag out-of-process; the gateway watcher picks up the change
  within one poll interval, so no gateway restart is needed.

### The operator grant record

Enabling dev mode also records an **operator grant**: a file at the apps root
(`~/.kiro/crew/apps/.dev-grants.json`) mapping the app name to the ui root's
**resolved path at toggle time** (`realpath` of `<install>/ui`). It is written
**only by the dev-mode toggle** (and revoked on disable/uninstall) — never by
the gateway's startup reconcile, and never derived from `installed.json`. The
UI route requires it before serving a ui root that resolves **outside the
app's install directory**: without a grant that exactly matches the current
resolved root, out-of-install files answer `400`.

Two files, two jobs: `installed.json` `dev` (plus an internal sentinel cache,
below) drives *watching and cache headers*; the grant record is the
*authorization*. An app can write `dev: true` into its own metadata, but it
cannot mint a grant — that separation is what stops an app from pointing `ui`
at an arbitrary directory and having the UI route serve it.

Because the grant binds one exact resolved root, it is **self-invalidating**:
repointing `ui` after the toggle (an app update, a swapped link, a reinstall
under the same name) yields a root that no longer equals the granted one, and
the route answers `400` for those files until the operator re-toggles.
**Re-toggle after re-pointing** is the workflow — run the toggle again (enable
while already enabled is fine) to bind the grant to the new root. The same
applies after upgrading from a gateway version that predates the grant record:
an app already in dev mode on an out-of-install root has no grant, so its UI
answers `400` until one re-toggle.

### Refused and confirmed grants

The toggle validates the resolved ui root **before writing anything** (a
refusal never disturbs existing state):

- **Sensitive roots are never grantable.** A root that resolves *into* a
  sensitive location (credential stores, key material) or *contains* sensitive
  leaves at toggle time is refused outright with `400` and an error naming the
  resolved root — no confirmation can override this. The screen is
  **point-in-time**: it inspects the tree as it exists when the toggle runs,
  and serving afterwards re-checks only that the resolved root still equals
  the granted one. Confirming a grant approves the *tree location*, not a
  permanent screen of its future contents.
- **Out-of-install roots are refused over HTTP; confirm from the host.**
  App UI bundles run as same-origin modules with the dashboard's own
  credentials, so a request-body flag can never prove operator intent — the
  endpoint therefore has no confirmation field at all. Enabling dev mode on a
  root outside the install directory always answers `400` with
  `code: "dev_mode_out_of_install_confirmation_required"` and an error naming
  the fix: run `kirocrew app dev <name> --confirm-out-of-install-root` on the
  gateway host. The CLI is the confirmation boundary because running it
  requires the operator's own process on the host — a boundary page code
  cannot cross. This gate is a fail-closed default that blocks self-granting
  and unwitting scripted callers; the load-bearing serving guarantees remain
  the resolved-root equality binding and the sensitivity screen. Roots inside
  the install directory need no confirmation.
- **The flag is operator-only on the agent side too — three tiers.** First,
  the builtin agent deny rule
  `self-protection-dev-mode-out-of-root-confirm` refuses any agent shell
  command carrying the flag — matched both as literal text and, via the
  rule's argv floor, on the shell-de-escaped command, so quote-splitting the
  token (`--confirm-out-of-install-'root'`) is denied the same as the plain
  spelling; the `dev` subparser is built with `allow_abbrev=False`, so
  argparse rejects abbreviated spellings (`--confirm`) that would otherwise
  reach the flag without its literal text ever appearing. Second — because a
  command can *synthesize* the flag at runtime (`$(printf ...)`) so that no
  command-text scan sees it — the flag's consumption point performs a
  runtime human-vs-agent check: a process showing evidence of agent-shell
  confinement (the launcher-set sandbox marker, or on macOS the kernel's own
  Seatbelt verdict) is refused with
  `code: "dev_mode_operator_attestation_required"`. Third — because an
  environment can be scrubbed — the grant record itself
  (`~/.kiro/crew/apps/.dev-grants.json`) is sealed read-only inside the
  agent OS sandbox (Seatbelt / mount namespaces, alongside the other
  keystone ceilings), so a sandboxed process cannot mint, extend, or rewrite
  a grant no matter how the toggle is spelled; the gateway materializes the
  record at startup so the seal always has a target, and any grant-touching
  toggle from a process that cannot write the record is refused up front
  (`code: "dev_mode_grant_record_readonly"`, SEL-audited) rather than
  half-applied — use the dashboard toggle from such a process. The
  confirmation must come from the operator's own terminal, which none of
  these tiers govern.
- **Both outcomes are audited.** The unconfirmed refusal and the confirmed
  grant each emit a security event log (SEL) entry
  (`operation: dev_mode_out_of_install_grant`, outcome `denied`/`granted`,
  naming the resolved root); the granted event is written only after the
  grant record lands.

**Cost model:** dev mode is off for essentially all gateways. The
authoritative per-app state is the `installed.json` `dev` field above; to keep
the steady-state cost negligible the gateway also maintains an **internal,
unstable cache** (a small sentinel file under `~/.kiro/crew/apps/`, plus an
in-memory mirror) listing the app names currently in dev mode. The watcher
`stat()`s only that one file each second and walks a `ui/` tree solely for apps
in the set — so a gateway with no dev apps pays one `stat()` per second and
never invokes the heavier `list_apps()` walk; the in-memory mirror lets the
UI-serving hot path decide the cache header with no per-request disk IO. This
sentinel is a derived cache and **not** part of the App Kit contract: its path,
name, and format are internal implementation details, may change without
notice, and must not be read or written by app or third-party tooling — treat
`installed.json` `dev` as the only supported source of truth for the flag, and
the grant record as gateway-owned (written only through the toggle, never
directly).
