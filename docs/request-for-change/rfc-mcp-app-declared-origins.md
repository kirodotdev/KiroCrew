---
title: An MCP App frame reaches the origins its resource declares, and no others
summary: "Lands with its code in the same PR. Answers part 3 of [#39204](https://github.com/kirodotdev/KiroCrew/issues/39204); design sign-off requested from a maintainer. Measured at `ac95db4445`: `serve_sandbox_doc` adds the dashboard's policy to every MCP App document as a second policy (`_inherited_dashboard_policy`), so a declared origin the dashboard does not name stays blocked, and `_BASE_CSP` names `esm.sh` to work around it. The change serves the app's declared origins as its whole policy (`mcp_app_csp`), drops too-broad wildcards, removes `esm.sh` from `_BASE_CSP` and shows each server's app origins on the MCP Servers page, read-only."
status: draft
author: clareliguori, with Kiro
created: 2026-12-28
last-audited: 2026-12-28
audited-at: ac95db4445
doc-pr: null
implementation-prs: []
tracking-issues: [39204]
supersedes: []
superseded-by: []
---

# RFC: An MCP App frame reaches the origins its resource declares, and no others

Status: draft. The code ships in the same pull request as this document. Measured at
main `ac95db4445`. Answers part 3 of
[#39204](https://github.com/kirodotdev/KiroCrew/issues/39204), where a maintainer asked
for a design sign-off because the change moves how app frames are isolated. The design
follows the one liady proposed on that issue, without its per-server approval step.

## Summary

An MCP App's `ui://` resource declares the origins its view needs in `_meta.ui.csp`
(SEP-1865). The dashboard serves the app document from a single-use `/sandbox-doc/` URL
under a Content-Security-Policy header. Today that header carries two policies: the app's
own `connect-src` and `base-uri`, and a copy of the dashboard's own policy. A browser
enforces both, so an origin the app declares but the dashboard's policy does not name is
blocked, which is why the AWS MCP Server's visualizations, loaded from its own CloudFront
bundle, render blank. `esm.sh` is in the dashboard's policy only to work around this.

After this change the header is one policy, built from the app's declared origins alone:
SEP-1865's restrictive default plus each declared list in its own directives. A declared
origin is reached, an undeclared one is denied, and the dashboard's policy is no longer
involved. The frame's isolation does not change. Declared origins are checked, and a
wildcard too broad to name anything real is dropped. The MCP Servers page shows each
server's app origins, read-only. Nothing asks the owner to approve them.

## Motivation

### Current state on main

- `mcp_gateway/backend_mcp_apps.py` reads `_meta.ui.csp` from the `ui://` resource after
  the tool call and spools it with the app HTML. `mcp_apps_render.handle_tool_result`
  broadcasts it to the dashboard unchanged.
- `website/src/lib/mcpAppSrcdoc.ts` sanitizes the four lists and writes a `<meta>` CSP
  into the document from them (`buildMcpAppCsp`). `McpAppFrame` posts the sanitized
  `connectDomains` and `baseUriDomains` to `POST /api/sandbox-doc` as `mcp_app`.
- `handlers/sandbox_doc.py` serves the document with `sandbox allow-scripts allow-forms`,
  `connect-src` and `base-uri` from those lists, and, after a comma,
  `_inherited_dashboard_policy()`: the dashboard's `_BASE_CSP` without `frame-ancestors`.
  `test_a_stashed_mcp_app_is_capped_by_the_policy_its_inline_frame_inherits` pins it.

### Why the second policy is there

App documents used to render inline (`srcdoc`), and an inline document inherits the
embedding page's policy. When the relayed remote pane started stashing app documents, it
added the dashboard's policy to the stashed document's header so a stashed app reached no
further than the same app inline. When every pane moved to the stashed URL, the second
policy stayed, for the same parity. It was never a decision that apps should be capped by
the dashboard's policy; it kept a transport change from widening anything as a side
effect. The `esm.sh` entries in `_BASE_CSP` were added earlier so that the Excalidraw and
PDF apps, which load their module graph from `esm.sh`, could run under that inherited cap.

### The problem

The cap means a server's declaration does not work: only origins the dashboard happens
to name are reachable. Each new app host would need a hard-coded `_BASE_CSP` entry, which
also widens the dashboard document's own policy for a host only one app needs. The issue's
reporter confirmed that adding the AWS MCP Server's CloudFront origins to `_BASE_CSP` made
its visualizations render, and that is the pattern this design ends.

## Goals

- An app reaches every origin it declares in `_meta.ui.csp`, in the directives SEP-1865
  maps each list to, and nothing it did not declare.
- The frame's isolation is unchanged: opaque origin, no `allow-same-origin`, the same
  sandbox flags, no top-level navigation.
- A declaration that is malformed or too broad to mean anything is dropped, never trusted.
- The owner can see which origins each server's apps reach.
- Widgets, HTML previews, artifacts and every other `/sandbox-doc/` document keep exactly
  the header they have today.

## Non-goals

- A per-server approval of declared origins, or any new prompt or card. See
  [Alternatives considered](#alternatives-considered).
- Reading `_meta.ui` from the `resources/list` entry when the `resources/read` content
  item has none. SEP-1865 asks hosts to check both; the gateway reads only the content
  item today, and that is unchanged here.
- A declared origin on the owner's own machine or network. Local addresses are dropped
  (see [Checking declared origins](#checking-declared-origins)).
- Full exfiltration protection. CSP does not govern in-frame navigation or WebRTC, so an
  app that runs script can still send what it holds somewhere by navigating its own frame.
  That was true before this change and stays true.

## Design

### Checking declared origins

`kiro_crew/mcp_app_csp.py` holds the one rule, `check_source(field, value)`. An entry is
kept when it is:

- an `https://` origin, or a `wss://` origin in `connectDomains` (the field SEP-1865's own
  example gives a `wss://` entry): a DNS host or IPv4 address, an optional port, and
  nothing after it;
- optionally with one leading `*.` label wildcard, but only over a name that is more than
  a public suffix. `https://*.cloudfront.net` names one provider's hosts and is kept.
  `https://*`, `https://*.com` and `https://*.co.uk` name most of the web and are dropped
  as too broad.

A bare `*`, a scheme alone, a keyword such as `'self'` or `data:`, a path, a query,
userinfo, whitespace and the CSP separators `;` and `,` are all outside the grammar, so an
entry can never close its directive or open another. At most 32 entries are kept per
list, and 900 characters per list joined as the policy joins them; the rest are dropped as
too many. The character budget keeps the largest header under the 8,190-byte header limit
of the client that relays a remote crew's pane to the hub.

A local address is dropped too: a `localhost` name (or one ending `.localhost`), or an
IPv4 address in loopback (127.0.0.0/8), the unspecified block (0.0.0.0/8), a private
network (10/8, 172.16/12, 192.168/16) or link-local (169.254/16). The host is read the
way a browser reads it, so `127.1`, `0x7f.0.0.1` and `2130706433` are all 127.0.0.1. An
IPv6 literal is outside the grammar, so `::1`, `fc00::/7` and `fe80::/10` are dropped
with the rest. The dashboard itself listens on loopback, and the dashboard's own policy
used to keep an app away from it; with that policy gone, a declared app must reach neither
the dashboard nor another service on the owner's machine or network. An app under local
development that loads from its own dev server is the cost: it serves from a public name
instead.

The public-suffix check reads the ICANN section of the Public Suffix List, the copy the
`publicsuffixlist` wheel ships (a core dependency already), parsed on first use and never
fetched. A wildcard is too broad when what follows `*.` is itself an ICANN public suffix,
multi-label ones included: `*.com`, `*.co.uk`, `*.k12.ca.us` and `*.kawasaki.jp` are
dropped, and so is a wildcard over an unknown top-level name such as `*.internal`. The
private section (a hosting provider's own domain, such as `cloudfront.net` or
`github.io`) is one owner's names, so `*.cloudfront.net` is kept.

A declared DNS name can resolve to a private address, and no CSP can see where the browser
resolves a name. The rule drops what it can judge from the text, literal local addresses
and `localhost` names, and leaves resolution to the browser, as every MCP Apps host does.

`check_app_csp(raw)` runs that rule over the four lists and returns what is kept and,
for each dropped entry, its field, its value and the reason. The value is server-supplied
free text, so it goes through the active redaction policy
(`platform.context.redact_via_context`, which a companion edition extends) before it is
stored, and again whenever it is shown. A `csp` that is not an object declares nothing.
Nothing here raises: an app with a bad entry still renders, without that origin.

### Where the check runs

`mcp_apps_render.handle_tool_result` runs `check_app_csp` once, when it sends the
`mcp_app_render` frame, and the frame carries the kept lists under their SEP-1865 names.
So the frame, its mint and the server's details all see the same lists. `McpAppFrame`
posts all four to `POST /api/sandbox-doc` as `mcp_app` (`connect`, `resource`, `frame`,
`base_uri`). The mint checks each entry again with `check_source` and refuses the document
(`400 bad_mcp_app_policy`) when any fails, as it does today for a malformed policy: the
dashboard posts lists the broadcast already kept, so a failing entry means a caller skipped
the check, and refusing tells it so.

### The frame's policy

`serve_sandbox_doc` serves an MCP App document with one policy:

```
sandbox allow-scripts allow-forms;
default-src 'none';
script-src 'self' 'unsafe-inline' <resourceDomains>;
style-src 'self' 'unsafe-inline' <resourceDomains>;
img-src 'self' data: <resourceDomains>;
font-src 'self' data: <resourceDomains>;
media-src 'self' data: <resourceDomains>;
connect-src <connectDomains> | 'none';
frame-src <frameDomains> | 'none';
worker-src 'self' blob:;
object-src 'none';
base-uri 'self' <baseUriDomains>;
form-action 'none';
frame-ancestors <as today>
```

The defaults are SEP-1865's restrictive default for an app that declares nothing, with
three additions the dashboard already applied in the app's `<meta>` policy: `font-src`
keeps `data:` like images and media; `worker-src 'self' blob:` lets an app run a Web Worker
it built in the frame, which the browser would otherwise check against `script-src`; and
`form-action 'none'`, because `form-action` does not fall back to `default-src` and the
frame grants `allow-forms`. The sandbox flags and `frame-ancestors` are exactly today's.

The document no longer carries a `<meta>` policy. A header binds from the first byte, so
no author markup parses ahead of it, and a second policy could only narrow the header and
would have to track the server's rules. `buildMcpAppSrcdoc` now injects only the trusted
bridge guard ahead of the app's HTML.

Every other `/sandbox-doc/` document is untouched: a widget, preview or artifact still
gets `sandbox allow-scripts; connect-src 'none'; object-src 'none'; base-uri 'none';
form-action 'none'; frame-ancestors ...`, and its own `<meta>` policy as before.

### The dashboard's own policy

With no app document taking `_BASE_CSP`, its `esm.sh` entries in `script-src`,
`style-src`, `font-src` and `connect-src` serve nothing: no dashboard code loads from
`esm.sh` (Excalidraw's fonts are self-hosted under `/vendor/ex/`), no frame inherits the
policy any more, and no app in the official app registry uses `esm.sh`. They are removed.
An app that loads from `esm.sh`, such as the A2UI sample server, declares it in
`resourceDomains`.

### Showing the origins

`kiro_crew/mcp_app_origins.py` keeps a small report in the data home
(`mcp-app-origins.json`): for each server and tool, the origins the last app shown was
given and the entries that were dropped. The render writes it after it sends the frame,
off the event loop and best effort, so a failing write never delays or fails the app. The
dashboard process is the only writer and a lock serializes its writes; an unchanged record
is not rewritten, the oldest server goes first past 128 servers, and the oldest tool past 16
per server. `GET /api/mcp` puts the union for a server on its row as `appOrigins`.

The file is a report, never authority: nothing reads it to decide what a frame may reach.
Its reader re-checks every source and bounds every string, so a hand-edited file only
changes what the page shows.

The server's details on the MCP Servers page show an "Apps reach" line when a server's
apps declared any origin: one row each for "Connects to", "Loads from", "Embeds" and "Base
URL", and a "Not allowed" row naming each dropped entry with its reason. The line has no
control. It appears once one of the server's apps has been shown, and it survives a
restart.

## Backward compatibility

- An app that declares its origins gains every one the dashboard's policy did not name.
  An app loses no origin it did not declare: its own `<meta>` policy already blocked every
  undeclared resource and connection.
- An app declaring a wildcard over a public suffix, a local address, or a `wss://` entry
  outside `connectDomains`, loses that entry. The `<meta>` policy accepted the first two
  before; the dashboard's second policy blocked a local `https://` origin anyway.
- A dashboard tab loaded before this release posts only the `connect` and `base_uri`
  lists, and its document carries its own `<meta>` policy for resources the gateway never
  checked. Its document gets the header it got before: those two directives and the
  dashboard's own policy as a second one. An entry in its lists that this release refuses
  is dropped, not granted, and the rest of its app still opens. Reloading the tab moves it
  to the new policy. With `esm.sh` gone from the dashboard's policy, an app such a tab
  loads from `esm.sh` stays blank until that reload.
- A remote crew on an older release keeps serving its stashed apps with the second policy.
  The hub's document relay keeps every policy of a multi-policy header, so it is unaffected.
- The dashboard's own pages lose the `esm.sh` entries. A third-party app page that loaded
  a module from `esm.sh` into the dashboard document would stop loading it; none in the
  official registry does.
- `mcp-app-origins.json` is a new, disposable file. Deleting it only clears the page's
  line until the next render.

## Security considerations

- The isolation boundary is the null-origin sandbox, and it does not move: no
  `allow-same-origin`, no popups, no top-level navigation, the same `frame-ancestors`.
- What widens is network reach: an app can now reach origins its server declared that the
  dashboard's policy did not name. Those origins can receive whatever the app holds, which
  is what the tool call gave it. That is the reach SEP-1865 gives every host's apps, and the
  server that declares the origins is one the owner chose to run.
- What does not widen: an undeclared origin is denied in every directive, including the
  dashboard's CDNs and loopback sockets that the second policy used to admit for
  `connect-src`.
- A server cannot use its declaration to name most of the web: bare `*`, scheme-only
  sources and wildcards over public suffixes are dropped and shown as dropped.
- A server cannot use its declaration to reach the dashboard or another local service:
  loopback, private-network and link-local addresses and `localhost` names are dropped,
  in every spelling a browser accepts.
- CSP does not stop a frame from navigating itself, so this is not full exfiltration
  protection. That limit is unchanged.

## Alternatives considered

- **Approve each server's origins first, as liady's design proposed.** Until the owner
  approves, keep today's capped policy, and ask again when the origins change. Rejected
  for friction. The owner already chose to run the server, the origins come from that
  server, and an approval card each time a server ships a new bundle host trains people to
  click through it. SEP-1865 says a host SHOULD warn when an app needs external domains;
  the server's details show them instead, without a gate.
- **Keep the second policy and add each needed origin to `_BASE_CSP`.** This is the
  workaround the issue reports. It widens the dashboard document's own policy for every
  app host and never covers an app nobody has added yet.
- **Keep the `<meta>` policy and make it match the header.** Two copies of the same rule,
  in Python and TypeScript, that must agree entry for entry; where they disagree the
  stricter wins and an app breaks. The header alone carries the policy instead.

## Open questions

None.
