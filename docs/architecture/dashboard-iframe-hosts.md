# Dashboard iframe hosts — which one to use

This note covers six core interactive iframe hosts. The dashboard also has
static renderers and app-specific frames, so this list is not exhaustive. These
six look interchangeable and are not: each has a different sandbox posture
(including no `sandbox` on remote-instance panes), and two make *opposite*
assumptions about whether the frame may talk back.

Pick a host from this table. **Do not widen an existing host's sandbox to make it fit a new use** — that is the failure mode this document exists to prevent.

| Host | `sandbox` | Content it is for | Frame → host messages |
|---|---|---|---|
| `WebPreviewPanel.tsx` (the **Browser** tab) | `allow-scripts allow-same-origin allow-forms allow-popups allow-modals allow-downloads` | An explicitly loaded loopback preview or the loopback Playwright CLI dashboard; Electron browsing can use a native Chromium view instead | none |
| `WidgetFrame.tsx` (`<mcwidget>`, inline and popped out), and the artifact frames `ArtifactBody.tsx`, `library/ArtifactThumbs.tsx`, `RemoteArtifactDetailPage.tsx` | `allow-scripts` (`AGENT_PAGE_SANDBOX`) | **LLM-emitted HTML**. `buildSrcdoc({ linkBridge: true })` injects a shim that turns a `_blank` or bare absolute `http(s)` link click, and `window.open`, into `kirocrew-dashboard:open {url}`; the mochi `WidgetFrame.tsx` passes `rewriteBareLinks: false` instead | **Defended against.** A malicious emitted `<script>` can `postMessage`, so the host treats inbound messages as hostile. A `mc-widget-action {action, payload}` heard by `WidgetFrame.tsx` or `ArtifactBody.tsx` from its own frame only pre-fills the composer of a chat on the page, capped, and never sends (`lib/widgetAction.ts`); `ArtifactBody.tsx` also needs a live user activation while that iframe holds focus (`hasGesture`). The one that opens anything is `kirocrew-dashboard:open` (`useFrameLinkBridge`): an `http(s)` URL with no user name or password, or a path resolved against the dashboard's origin, only from that host's own frame, only with a live user activation while that iframe holds focus, once per click (focus leaves the frame after it opens), via `window.open(url, '_blank', 'noopener,noreferrer')`, except that a dashboard page `utils/internalNav.ts` accepts opens in place through the main window's router unless the shim marked the click `tab: true` (a middle or modified click); no dialog. It opens at once only when the click is tied to that frame (`tiedToFrame`: focus came into it straight from the dashboard, the pointer is not over another frame, and no dashboard click or key and no sibling bridged frame's reported input, `kirocrew-dashboard:input`, is within 5 s); an in-place dashboard page is also tied (`pointerTiedToFrame`) when the dashboard's click or key came before the pointer entered that frame, which it is still over; otherwise an "Open <host>" button (`FrameLinkChip`) touching the frame's top right corner from outside, drawn one layer above the frame and every box holding it, opens it on the person's own click; for a link that would open in this window it reads "Open chat" or "Open <page>" (the page's own name, such as "Open Schedule", or "Open page" when the dashboard gives it none) instead, with no new-window icon. The shim decides a link click after the page's own handlers, so a click the page cancels posts nothing. The shim gives each web link its URL as a hover title. The popped-out tab is a `blob:` wrapper (`lib/widgetPopoutWindow.ts`) whose sandboxed frame loads the widget from its own single-use `/sandbox-doc/` URL, not srcdoc (a relayed crew pane's tab keeps srcdoc), and it carries the same check as a fixed same-origin script, `lib/popoutLinkBridge.js`. The artifact detail page's self-sized frame also posts `mc-widget-scroll-to {top}` after an in-page `#id` link (`lib/widgetFragmentScroll.ts`); `useFrameFragmentScroll` scrolls the page's container there, only from that host's own frame, with `top` clamped to the frame's height, so a page can move the view only within itself |
| `McpAppFrame.tsx` (the **App** tab) | `allow-scripts allow-forms` | **MCP-server-supplied HTML** (a minted `/sandbox-doc/` URL) | **Required and trusted-by-capability.** SEP-1865 JSON-RPC bridge; the host holds a `callback_secret` |
| `InstancesViewport.tsx` | none | another instance's dashboard | n/a |
| `CrewDynamicDashboard.tsx` (crew **Dashboard** tab and a root session's side-panel Overview) | `allow-scripts` (`CREW_DASHBOARD_SANDBOX`); empty (`CREW_DASHBOARD_SANDBOX_STATIC`) when the server answers `scripts: false`, for example under an admin ceiling that denies the agent egress, and the gateway then fills each bound cell as text (`dashboard_frame.fill_bindings_as_text`) | **Agent-written crew pages** (built-in templates) | **Three, all narrow.** `kirocrew-dashboard:act {text}` (Dashboard tab and session Overview) adds its text to the composer after any reply already there, so several cards are answered in one message, and never sends. `kirocrew-dashboard:send {text}` (Dashboard tab only; Overview treats it as `act`) asks the host to send the text as a turn into that crewmate's own thread, and is a **preview that is off by default** per crewmate (`dashboard_card_send`): only when the page's click is tied to its own frame (`tiedToFrame`, the same gate the link bridge uses, which a page's self-`focus()` does not pass), only to the tab's own confirmed slot (the page names no target), at most once per 3 s, tagged `[Dashboard card]`, and refused by the gateway (so the host falls back to `act`) when the crewmate's Profile switch is off, the preview is off, or the thread is busy or has an open approval or question (`dashboard/card_send.py`). `kirocrew-dashboard:open {url}` goes through the same `useFrameLinkBridge` as the artifact frames above: an `http(s)` URL with no user name or password, or a dashboard path, opens on a click tied to this frame (a dashboard page `utils/internalNav.ts` accepts in place, anything else in a new tab), and through the "Open <host>" button otherwise ("Open chat" or "Open <page>" for a link that would open in this window). On a Bot's Dashboard tab the Bots page claims two kinds of link first (`onOpenLink`, `pages/members/dashboardPanelLinks.ts`): a same-origin `/artifacts/<slug>` the library holds opens as an artifact tab in the Bot's side panel, and an absolute path inside the Bot's workspace (whole segments, no `.`, `..` or empty segment; a POSIX workspace only, so a Windows `C:\...` workspace claims no path) opens in the panel's file viewer; nothing is posted back to the frame |
| `SessionStatusFrame.tsx` (automatic session card) | empty sandbox | Sanitized gateway-composed card HTML/CSS/SVG; no model scripts or outbound links | none; answers and approvals use separate native controls |

## The two axes

Trust level and connectedness are **independent**, which is why no host can be reused for another's job:

- `WebPreviewPanel` has the most permissive iframe sandbox. `allow-same-origin`
  preserves the loaded page's real origin; it does not bypass the browser's
  same-origin policy. The host isolates a preview target that would otherwise
  match the dashboard origin, and external browsing uses the native or
  Playwright-dashboard transport instead. Never put server-supplied or
  model-supplied `srcDoc` HTML in this host.
- `McpAppFrame` is the **least** privileged (no `allow-same-origin`, no popups) *and* the **most** connected. It is the only host with a live bidirectional bridge, and it is null-origin precisely because it must be. Note this is a deliberate divergence from SEP-1865, which mandates a two-frame *sandbox proxy* whose outer frame carries `allow-same-origin`; the trade and what it costs an app are documented in [MCP Apps](../../src/kiro_crew/docs/mcp-apps.md#deviations-from-sep-1865). Do not "fix" the sandbox attribute to match the spec without reading that section.
- `WidgetFrame` is closest to `McpAppFrame` on content, but is built on the opposite bridge assumption. Reusing it for an MCP App would mean adopting a host that is designed to distrust exactly the messages the App protocol needs.
- `InstancesViewport` deliberately has no `sandbox` attribute: it embeds an
  authenticated remote Kiro Crew dashboard rather than emitted `srcDoc`.
  Browser origin isolation and the instance connection boundary, not iframe
  sandbox flags, separate it from the local dashboard. Do not reuse that
  posture for untrusted HTML.

## The rule that constrains all of them: an iframe cannot be moved

Per WHATWG HTML, removing an `iframe` from a document **destroys its child navigable** (and the loaded document); inserting it creates a fresh one and re-runs the load steps. `appendChild`/`insertBefore` into a *different parent* is defined as an atomic remove-then-insert, so **moving an iframe node reloads it**. There is no cross-browser way around this.

Two consequences that have already cost real debugging time here:

- **A React portal does not help.** `createPortal` changes the frame's *real* DOM parent, so switching portal targets is a reparent, and therefore a reload. See `McpAppFrame.tsx` — the fullscreen overlay is promoted **in place** (`position: fixed` on the same never-moved wrapper) rather than portaled, with the reason stated in-comment.
- **Unmount-to-hide loses state.** For a null-origin frame with no storage there is nothing to restore from, so an unmount discards the user's work. `InstancesViewport.tsx` and `SidePanel.tsx` both solve this the same way: keep the frame mounted and toggle `display`. Follow that precedent.

If a feature needs content to *appear* somewhere else, restyle the stable container — do not move the node.

## The other rule: a refused frame is indistinguishable from a healthy one

A cross-origin frame whose document was blocked by `X-Frame-Options` or CSP `frame-ancestors` is, from the embedding page, **not detectable**. It fires `load` exactly as a healthy frame does, and fires it *sooner*. Measured with the parent cross-origin to the target, which is the real configuration here (dashboard on one port, dev server on another):

| target | Chromium `load` | Firefox `load` | `error` | readable `contentDocument` | resource timing |
|---|---|---|---|---|---|
| healthy page | 7 ms | 21 ms | never | no | status 0 |
| `X-Frame-Options: DENY` | 4 ms | 127 ms | never | no | status 0 |
| `X-Frame-Options: SAMEORIGIN` | 4 ms | 55 ms | never | no | status 0 |
| CSP `frame-ancestors 'none'` | 4 ms | 56 ms | never | no | status 0 |
| healthy but slow server (3 s) | 3008 ms | 3012 ms | never | no | status 0 |

Comparing every field between a refused frame and a healthy one yields **no discriminating field, in either engine**. Two consequences:

- **A load-timeout heuristic is inverted, not merely unreliable.** A refusal reports `load` in 4 ms against 3008 ms for a healthy cold dev server, so any threshold that catches the refusal also fires on a slow start. The false positive is worse than the blank frame it was meant to explain.
- **`useSilentLoadWatch` cannot cover it.** Its verdict is "`load` never arrived", and here `load` always arrives.

The only signal that separates the two is a console CSP violation, which a page cannot read, and which `X-Frame-Options` does not emit at all. A server-side frameability probe would answer it exactly, at the cost of an outbound-fetch endpoint and its SSRF surface.

So `WebPreviewPanel.tsx` does not detect this state. It carries a standing note above every frame instead, and the note is worded and marked as a note rather than as a status, because it is shown over healthy previews too. Do not replace it with a timer.

## Adding a new panel tab kind

Tab kinds live in `website/src/hooks/usePanelTabs.ts` (`ViewKind` / `TabKind`), and the body is dispatched in `website/src/pages/chat/SidePanel.tsx` : category views, the Files home and the Dashboard tab inline; terminal, Browser and document (file, diff, folder, artifact) bodies through `TabBody`, and MCP app and app-contributed tabs from the cross-slot app list through `McpAppTabBody` / `AppPanelTabBody`, all three in `website/src/pages/chat/SidePanelTabBodies.tsx`. Two things to know before adding one:

- **Tab switch is safe only for non-category bodies.** Terminal, document, artifact, folder, Browser, and App bodies are kept mounted and hidden via `display` in `SidePanel.tsx`, so switching those tabs does not tear down a frame. Category views (the `VIEW_KINDS` set) are unmounted when inactive.
- **Category views unmount on switch** (`if (!isActive || panelHidden) return null`), so a stateful frame must not be registered as a category view.

Auto-opening a tab is a solved pattern: dispatch `openActivityPanel()` then call `tabsCtlRef.current.openView(<kind>)` — see the web-preview path in `website/src/pages/chat/page/eventBridges.ts` (`useChatEventBridges`).
