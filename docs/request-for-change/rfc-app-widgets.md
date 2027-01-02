---
title: App widgets that any chat can draw (`contributes.widgets`)
summary: "Proposes app-declared widgets (`contributes.widgets`) that any chat draws with `<mcwidget use=\"<app>:<id>\">` and a JSON payload, in the shared app frame, each behind an owner grant. Nothing built; maintainer bolichen97 accepted the direction and the name `widgets` on 2026-12-20 ([decision](https://github.com/kirodotdev/KiroCrew/pull/42676#issuecomment-7891998723)), and sign-off waits on the Data boundary section."
status: draft
author: pearcekieser, with kirocrew-contributor
created: 2026-11-25
last-audited: 2026-12-20
audited-at: 3fc29f63b6
doc-pr:
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: App Widgets

> **Status:** `draft`. Nothing in this document is on main. The baseline was
> read at `3fc29f63b6`. This document specifies the "message cards" item of
> section 8 of
> [rfc-app-contribution-points.md](rfc-app-contribution-points.md) in full, as
> section 9 of that document asks of a new point. Maintainer bolichen97
> accepted the direction and the name `widgets` on 2026-12-20
> ([decision](https://github.com/kirodotdev/KiroCrew/pull/42676#issuecomment-7891998723)),
> and asked for the Data boundary section before sign-off. A prototype of
> Phase 1 follows as its own pull request against the same issue.

## Summary

An installed app can declare widgets in its manifest. A widget is a small view
that the app's own code draws from a JSON payload. Any session, in any chat,
can then draw that view inline in an answer with one tag:

```html
<mcwidget use="issue-radar:issue-card" title="Issue #40452">
{"number": 40452, "title": "Render chart fences", "state": "open", "labels": ["tier:T3"]}
</mcwidget>
```

The agent writes only the payload. The app's code runs in the shared sandboxed
app frame (`src/kiro_crew/apps/app_frame.py`), so it gets the same isolation as
a link-preview card or a message action. When the app is missing or the payload
is wrong, the host draws a fallback card instead of an empty frame.

## Motivation

### Current state

Inline UI in chat has three sources today, and none of them lets an app ship a
view that other sessions reuse.

| Source | Who writes the view | Where it draws | Limit |
|---|---|---|---|
| `<mcwidget>` with an HTML body | The agent, every time | Inline in the answer | The whole page costs output tokens on every draw, and each copy drifts |
| MCP Apps (`ui://` resources) | The MCP server | In the tool call row | Needs the server's Share switch first (`src/kiro_crew/docs/mcp-apps.md`), never in the answer text, no channel fallback |
| App contribution points | The app | Hover card, popover, side panel, composer | No point draws inside an answer (`docs/app-kit/manifest-reference.md`) |

Verified at `3fc29f63b6`:

- The widget tag parsers read only `title` and `slug`. See `parseWidgetAttrs` in
  `website/src/hooks/useBlockAssembler.ts` and `_parse_attrs` in
  `src/kiro_crew/widget_parse.py`. A `use` attribute is ignored.
- Every complete widget block renders as agent HTML through `WidgetFrame`, or
  as markdown through `MarkdownWidget`, in the `widget` case of `BlockRenderer`
  in `website/src/components/MarkdownRenderer.tsx`.
- Every widget body is registered as an artifact by `parse_widgets` and the
  registration loop in `src/kiro_crew/widget_artifacts.py`.
- `Contributes` in `src/kiro_crew/apps/manifest_contributes.py` has no widget
  list. The `register_frame_point` calls at the end of
  `src/kiro_crew/apps/app_frame.py` register `linkPreviews`, `messageActions`,
  `linkOpen`, `composerActions` and `selectionActions`.

### Problems

1. **Cost.** An agent that shows the same kind of view many times, such as an
   issue card in a daily digest, writes the full HTML each time. The data the
   view shows is a small part of that HTML.
2. **Drift.** Each session invents its own version of the view. A fix to the
   look reaches no earlier or parallel session.
3. **No reuse across sessions.** An app that knows its data best, such as Issue
   Radar for an issue, cannot give other sessions a view of that data. Its
   pages and panel tabs live outside the conversation.

## Goals

- An app declares widgets in `app.json`. Installing and enabling the app makes
  them available to every session on the host.
- An agent draws an app widget inline with one tag and a JSON payload.
- The app's code runs in the shared app frame with no capability and no
  network image source in Phase 1.
- A missing app, an unknown widget, a bad payload or a frame that fails draws a
  fallback card that says why.
- The tag is the existing `<mcwidget>` tag, so the streaming, fence and parity
  rules of both parsers stay as they are.

## Non-goals

- Live data in a widget. A widget that fetches from its app's backend needs a
  second grant entry, and Phase 3 designs it.
- Actions from a widget that change state, such as "close this issue". The
  roadmap's `card.action` stays out of this document.
- Replacing agent-written HTML widgets. They keep working unchanged.
- Replacing MCP Apps. A tool result that carries a `ui://` resource keeps
  rendering in its tool row.

## Design

### Manifest

```json
"contributes": {
  "widgets": [
    {
      "id": "issue-card",
      "title": "Issue card",
      "description": "One GitHub issue: number, title, state and labels.",
      "entry": "widgets/issue-card.mjs"
    }
  ]
}
```

| Field | Rule |
|---|---|
| `id` | Storage-safe slug, unique within the list (`_PANEL_TAB_ID_RE`, section 2.11 of the contribution-points RFC) |
| `title` | 1 to 40 UTF-16 units, measured with `_mirrored_len` |
| `description` | Optional, at most 200 UTF-16 units. Tells an agent what the payload holds |
| `entry` | ESM module relative to the app's `ui/` directory, refused by `_app_path_refusal` |

An app declares at most 16 widgets. A field with the wrong JSON type is
refused, never coerced. The list is signed with the rest of `contributes`, and
`widgets` joins `BROWSER_ONLY_CONTRIBUTIONS` in
`src/kiro_crew/apps/startup_modules.py`.

### Markup

```html
<mcwidget use="<app name>:<widget id>" title="<optional title>">
<one JSON object>
</mcwidget>
```

- `use` names an installed app and one of its widget ids. The app part is a
  kebab-case app name, and the id part matches the frame point id rule
  `[a-z][a-z0-9_-]{0,63}`, so neither part can carry a path.
- The body is one JSON object of at most 16,384 bytes after trimming. The host
  parses it once, and the frame gets the parsed object.
- The emitter writes each `<` in the body as `\u003c`. Both parsers end the tag
  at the first `</mcwidget>`, also inside a JSON string, so a raw `<` can close
  the tag early. A JSON parser turns `\u003c` back into `<`, so the module gets
  the same text. The `widgets` skill and the example app's skill state this
  rule.
- The payload lives in the body, not in an attribute. Both parsers accept only
  `name="value"` attributes with no `"` inside the value, so a JSON attribute
  would break on its first string. The body also keeps the existing streaming
  placeholder: an incomplete widget draws `WidgetPlaceholder` until its close
  tag arrives.

### Frame

`widgets` is a new frame point, registered with `register_frame_point` like
`composerActions` is. Its resolver returns the declared entry of an enabled
app, and only for a widget whose grant the owner approved (see Data boundary).
Its script defines this module contract:

```js
export function activate(ctx) {
  // ctx = { appName, point: 'widgets', theme() }
  return {
    render(props, view) {
      // props: the parsed payload. view: { widgetId, theme, resize({ height }) }
      document.body.textContent = `#${props.number} ${props.title}`;
      view.resize({ height: document.body.scrollHeight });
    },
    theme(next) {},
    dispose() {},
  };
}
```

The host side runs this sequence:

1. The block parser sees `use` and hands the block to `AppWidget` instead of
   `WidgetFrame`.
2. `AppWidget` resolves `use` against the app list the dashboard already loads
   (`api.listApps()`, the source every frame point reads).
3. It mints a frame for `widgets/<id>` and loads it with `loadMintedFrame`. The
   `init` message carries `capability: null`, and the host never renews one.
4. On `ready`, the host sends `widget.render { props, theme, widgetId }` once.
   A theme change sends `theme`, and unmount sends `dispose`.
5. The frame reports its height with `widget.resize`. The host clamps it to
   between 40 and 800 CSS pixels.

Item 5 of section 9 of the contribution-points RFC asks for the messages as a
protocol feature, with a deadline and a data rate. The shipped protocol has no
`init.features` list yet, because section 2.10 is only proposed. So this point
adds the messages above and no feature entry. The frame must say `ready` within
10 seconds. The host drops a message from the frame that is over 4 KB, or past
the frame's own burst allowance (`BURST_CAPACITY` 120, refilled at
`BURST_PER_SECOND` 60, in `website/src/appFrame/frameProtocol.ts`). Relay
messages are exempt from both limits, as at every point. The host sends
`widget.render` one time per frame, and `theme` only when the dashboard theme
changes.

### Data boundary

This section is the contract for the conversation data that an app's widget
code can read, who grants that access, and how the host refuses it. The
implementation must keep every rule in it.

#### What the widget code can read

The host gives a widget frame only these items:

| Item | How it arrives |
|---|---|
| `props`, the parsed JSON body of the one tag that names this widget, at most 16 KB | One `widget.render` message, after the frame says `ready` |
| The widget id and the app name, which the tag already holds | `widget.render` and `ctx` |
| The dashboard theme, `light` or `dark` | `init`, `widget.render` and `theme` |
| The files in its own app's `ui/` directory | A GET of `/apps/<app>/ui/`, sent directly or through the frame relay |

The agent writes `props`. The host adds no field to it, and it copies nothing
into it from the message, the transcript or a tool result. So `props` holds
conversation data only when the agent writes that data into the tag, such as a
line of the chat or part of a tool result. That is the only path, and the
owner's grant is for it.

The frame gets `props` one time, after the tag closes. A tag that is still
streaming draws `WidgetPlaceholder`, and no frame mounts for it.

#### What the widget code can never read

- The text around the tag, the other tags in the reply, and the tag's own
  `title` attribute.
- Other messages, the transcript, tool calls and tool results. The exception is
  what the agent wrote into `props`.
- Other chats, the session key, memory, files and settings.
- The dashboard page, its storage, the dashboard token and its cookies. The
  frame has `sandbox="allow-scripts"` with no `allow-same-origin`, so its
  origin is opaque (section 2.2 of the contribution-points RFC).
- The app's backend and every gateway route that needs a capability. The
  `widgets` point is offline. The mint returns `capability: null`, `ctx` has no
  `fetch`, and `/app-frame-fetch/<app>/` refuses each request from the frame.

A frame sends a request either directly, under `connect-src 'self'` and with
no cookie, or through the frame relay. The relay admits only the app's
`/app-frame-fetch/<app>/` routes and a GET of `/apps/<app>/ui/`. Either way,
`/app-frame-fetch/<app>/` needs the capability that the frame does not have. A
GET of `/apps/<app>/ui/` serves a static file and gives the app's backend
nothing.

#### Who grants it

The owner of the Kiro Crew host grants each widget on its own. The grant is the
entry `<id>:render` in a new staged family, `widgets`, in the app's
approved-grants file. It is registered in `apps/point_grants.py` like the other
point families, but explicit-only, like `frameSources`.

- An install approves the widgets that the manifest declares.
- A host from before this change installs an app without reading
  `contributes.widgets`, so its owner never sees them. A set stored then
  approves no widget, and each one waits on the app's page.
- An update that adds an id holds that widget back until the owner approves it
  on the app's page, under "Chat widgets". A title, description or entry change
  keeps the approval.
- The approval text says what the grant gives. The widget gets the data that
  the agent writes for it, which can include conversation text, and the app can
  send that data to other sites.
- The owner withdraws all widgets of an app when they turn the app off or
  remove it. Phase 1 has no control that withdraws one widget.

A grant lets one widget draw. It does not widen what the frame gets. More data,
such as the live data of Phase 3, needs a new effect in the family, and the
owner approves it as a widening.

#### How the host refuses

The gateway makes the decision. The dashboard check only picks the words of
the fallback card.

1. The `widgets` resolver returns no entry unless the app is enabled, declares
   the widget id, and has the owner's `<id>:render` grant. With no entry, the
   mint answers 404 and the frame route serves no document. The app's module
   never runs, and the host sends no payload.
2. The dashboard reads the approved ids from the app list. For a widget that is
   not approved, it asks for no mint. It draws the fallback card, which gives
   the reason and links to the app's page.
3. A mint that the gateway refuses for any other reason also draws the fallback
   card.

The fallback card is host code, not app code. It shows the payload as text in
a closed `<details>` block, and the payload is already in the reply. So the
card shows the reader no new data, and the app gets none.

#### Where the data can go

- The frame loads no network image. The `widgets` point's policy is `img-src
  'self' data: blob:`. Every other point allows `img-src https:` (`frame_csp`
  in `src/kiro_crew/apps/app_frame.py`), because a card shows avatars. An image
  URL that the app builds from the payload would carry the payload to any host.
- `connect-src 'self'` keeps fetches on the gateway. The frame holds no
  capability and no cookie for the gateway's authenticated routes, and the
  relay admits only the two kinds of request above.
- The host opens a link from the frame only on a user click, and only to a page
  of this dashboard. A link to another host opens nothing.
- The module can still navigate its own frame to another host with the payload
  in the address. No frame policy that a browser enforces refuses that, and the
  host's `onNavigatedAway` closes the frame only after the new document loads.

The last item is why each widget needs the owner's grant. Every other point
that gets conversation-derived text has the same gate: `linkPreviews`,
`messageActions`, `composerActions`, `selectionActions` and `linkOpen`.

#### Rules for the implementation

The implementation pull request keeps these rules, and a test shows each one:

1. The host posts to a widget frame only `init` with `capability: null`, one
   `widget.render { props, theme, widgetId }`, `theme`, `dispose`, and the
   relay's answers to the frame's own requests.
2. `props` is the parsed body of that one tag, with no field added.
3. The mint answers 404 for a widget that the owner has not approved, for an
   unknown widget id and for an app that is turned off.
4. The `widgets` point stays offline, with `img-src 'self' data: blob:` in the
   served policy and in the srcdoc policy.
5. A link from a widget frame opens only a page of this dashboard.

### Fallback card

The host draws a fallback card, never a blank frame, in each of these cases:

- No enabled app has the name in `use`.
- The owner has not approved the widget. The card links to the app's page.
- The app has no widget with that id.
- The body is not a JSON object, or is over 16 KB.
- The mint is refused, or the frame does not say `ready` within 10 seconds.

The card shows the title, the reason in one line, and the payload in a closed
`<details>` block. The reader keeps the data even when the view is gone.

### Artifacts

A widget with `use` is not registered as an artifact in Phase 1. Its body is a
payload, not a page, so the artifact page would show raw JSON. Phase 2 stores
the reference, the payload, the app version and a static snapshot together.

This is an accepted Phase 1 gap. Section 8 of the contribution-points RFC says
each message card stores a static fallback, so history stays readable after the
app is uninstalled. Phase 1 stores none. A transcript that holds a `use` widget
from an app that was later uninstalled draws only the fallback card, with the
raw payload under its `<details>` block. Phase 2's snapshot closes the gap.

### Discovery

An agent learns an app's widgets from the app's own skill. Apps already ship
skills, and every session finds them through the skills index. The `widgets`
skill documents the `use` form and says to read the app's skill first. Phase 3
adds a generated index of installed widgets, so an agent can find a widget with
no app skill.

### Channels

A channel such as Slack has no frame. Phase 1 changes no channel code. Phase 2
adds an optional `fallback` template per widget, which the host fills from the
payload and sends as text.

## Migration plan

### Phase 1: static widgets (the prototype pull request)

- Manifest field, validation, signing, entry path refusal.
- The `widgets` frame point with the image policy above.
- The `widgets` grant family, one `<id>:render` entry per widget, held back on
  an update that adds one.
- `use` in both tag parsers. A `use` widget is skipped by artifact
  registration.
- `AppWidget` with the fallback card, theme changes and height reports.
- Documentation in `docs/app-kit/manifest-reference.md`, the app-kit platform
  spec and the `widgets` skill. An example app under
  `docs/app-kit/examples/`.

Exit criteria:

- An app with a valid `widgets` entry installs, and a manifest with a bad
  entry is refused with a message that names the field.
- `<mcwidget use="app:id">{...}</mcwidget>` draws the app's module in a frame
  whose `sandbox` is `allow-scripts` and whose `init` carries no capability.
- The mint for an unknown widget id, a widget the owner has not approved or a
  disabled app answers 404.
- Each fallback case draws the fallback card with its reason.
- `parse_widgets` and `parseBlocks` agree on `use` for the shared fixtures.
- Each rule in "Rules for the implementation" under Data boundary has a test.

### Phase 2: payload schema, artifacts, channels

- Optional `propsSchema`, a bounded JSON Schema subset that the host checks
  before `widget.render`. A payload that fails gets the fallback card with the
  first failing path.
- Artifacts that store `{use, props, appVersion}` and a static HTML snapshot
  that the frame sends after its first render.
- The optional `fallback` text template for channels.

Exit criteria: a payload that breaks the schema never reaches the frame; an
artifact page for a `use` widget draws the live widget, or the snapshot when
the app is gone; a Slack reply carries the filled template.

### Phase 3: discovery index and live data

Blocked on open question 3.

- A generated index of installed widgets with their descriptions, read through
  the `widgets` skill.
- `ctx.fetch` to the app's own backend behind a second entry in the `widgets`
  family, `<id>:fetch` per widget, and the widening rule of section 2.7 of the
  contribution-points RFC.

## Backward compatibility

Additive. A manifest with no `widgets` key loads and signs as today. A
`<mcwidget>` with no `use` attribute renders as today.

Before Phase 1, a host that sees `use` ignores it. The emitter writes each `<`
as `\u003c` (see Markup), so the body holds no element tag. Thus
`isMarkdownWidgetBody` in `website/src/components/MarkdownRenderer.tsx` is
true, and the host draws the JSON as markdown under the widget's title. A
reader can still read that fallback. A body with a raw tag, such as `<br>`,
goes to `WidgetFrame` as HTML instead, which is the case the Markup rule
prevents. Such a host also saves the body as an artifact, as it does for every
widget.

## Security considerations

- **Trigger.** The host's block parser detects the tag in agent output. The
  user does not click anything, so the data given is kept small: one payload,
  bounded, with no reach out of the frame.
- **Untrusted payload.** The payload is agent output and can hold text that a
  tool result put there. The app's module must treat it as untrusted and set
  text with `textContent`, never `innerHTML`. The example app does this.
- **Isolation.** The frame has an opaque origin, no capability and no network
  image source. Its `connect-src 'self'` keeps fetches on the gateway, and the
  frame holds no capability and no cookie for the gateway's authenticated
  routes. The module can still navigate its own frame away with the payload.
- **Disclosure.** Because of that navigation, a widget draws only with the
  owner's `<id>:render` grant (see Data boundary). An update that adds a widget waits
  for the owner, as every other point handed conversation text does.
- **Admission.** A widget renders only for an app that is installed, enabled
  and admitted by Allow Third-Party Apps or `apps_trusted`. Disabling the app
  makes every later mint fail.
- **Volume.** Each widget is a frame. `AppWidget` does not mount its frame
  until the block comes near the viewport, so a long transcript does not start
  dozens of frames at load.

## Alternatives considered

1. **Use MCP Apps.** It renders in the tool row, not where the agent puts it in
   the answer. It needs the Share switch for each server, and a channel gets
   nothing. It stays the right tool for a view that is a tool's result.
2. **Inline the app's HTML into the agent widget frame.** It is less code, but it
   runs app code under the agent widget's policy, which allows script CDNs, with
   no per-app identity. The contribution-points RFC puts every frame-backed app
   point on one frame model.
3. **The agent copies HTML from the app's skill.** It works today, but it keeps
   problems 1 and 2.
4. **A host fence per view type, such as ```chart (#40452).** It is right for a
   few core types. It does not let an app ship its own view. Host-owned views
   stay host fences. Shipping them as widgets of a built-in app is ruled out by
   the `no-new-builtin-apps` rule in `AUTOSDE.yaml`.

## Open questions

1. **Name.** Decided. Section 8 of the contribution-points RFC calls this point
   `messageCards`. This document proposed `widgets`, because the tag and the
   artifact kind already say widget. Maintainer bolichen97 chose `widgets` on
   2026-12-20
   ([decision](https://github.com/kirodotdev/KiroCrew/pull/42676#issuecomment-7891998723)).
2. **Payload cap.** Is 16 KB the right cap, given a digest can hold many
   widgets?
3. **Live data.** Is a per-widget `fetch` grant the right shape, or does live
   data belong to the app's MCP tools only?
