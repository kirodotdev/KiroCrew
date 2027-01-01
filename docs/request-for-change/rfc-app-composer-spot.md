---
title: A startup app may draw in its own box beside the docked composer's send button
summary: "Accepted 2026-12-12 by maintainer bolichen97 on [#50298](https://github.com/kirodotdev/KiroCrew/pull/50298#issuecomment-7656732349), with the box display-only: an app that calls the hook may not send for the person. Nothing on main. [#50298](https://github.com/kirodotdev/KiroCrew/pull/50298) builds the hook, the region and the two-app cap at seam level 99, first come, first served; the owner setting and its notice come in a follow-up PR. Answers [#46334](https://github.com/kirodotdev/KiroCrew/issues/46334). Verified at `c9e555fef4`: apps can already send into a person's session (`useHostSessions().send`), but `website/src/app-sdk/index.ts` exports no place to draw beside send, no docked-composer session key and no empty-draft state."
status: accepted
author: Wunders, with Kiro Crew
created: 2026-12-03
last-audited: 2026-12-14
audited-at: d3878a7329
doc-pr: 46875
implementation-prs: [50298]
tracking-issues: [46334]
supersedes: []
superseded-by: []
---

# RFC: A startup app may draw in its own box beside the docked composer's send button

Status: accepted by maintainer bolichen97 on 2026-12-12 ([decision](https://github.com/kirodotdev/KiroCrew/pull/50298#issuecomment-7656732349)), with one limit: the box is
display-only. An app that calls the hook may not send for the person, so the SDK lets
it write only to its own app routes. This landed ahead of any code because it adds a new App Kit
export and a new region to the composer, and the First Principles lane reads that kind
of decision from the base branch. Code references were read on main at `c9e555fef4`,
and this document doesn't change any code.

[#50298](https://github.com/kirodotdev/KiroCrew/pull/50298) builds the hook, the region
and the two-app cap at seam level 99. The owner setting in "Which apps get a box", its
Settings list and the notice for an app left out come in a follow-up PR. Until then the
first two apps that ask get the boxes, with ties broken by name.

## Summary

I want a dropdown of my saved prompts next to the send button, and I'd like to build it
as an app instead of a userscript. Apps can already send a message for the person, but
there's no supported place to draw next to send, so this adds one.

The new hook, `useComposerSpots`, is only available to startup components (an app's
`ui.startup` module). It hands the app an empty box of its own just right of the send
button in the docked composer, which is the message box at the bottom of the main chat
page. Along with the box it tells the app which session that composer is showing,
whether the draft is empty, and whether the composer is offering a send right now.

The hook can't send, change the draft or read what's in it, and the box is display-only.
A startup component that calls the hook can't send through the SDK either: its scoped
client writes only to its own `/api/apps/<name>/` routes, and `useHostSessions()`
`send`, `decide` and `create`, `useChatLauncher().createChat` and an `openChat` that
would send refuse it. At most two apps get a box, the same limit session
controls have. The owner picks which two in Settings, and the host tells them when an
app is left out. The host clips each box and labels it with the app's name so nothing
an app draws can leave the box or pass for a host control.

## Motivation

### What's on main today

A startup component is app code the owner approves once, after which it runs on every
dashboard page. Phase 1 of `rfc-app-startup-modules.md` shipped in
[#33832](https://github.com/kirodotdev/KiroCrew/pull/33832), and its §7 already accepts
that a startup component can change host UI. It also points out that dashboard routes
can't tell an app's page from the operator. `StartupModules.tsx` mounts each startup
component inside an `AppHost`, so it gets the same SDK hooks a page does.

Sending is already covered. `useHostSessions().send(sessionKey, message, { steer })`
has been exported since [#37426](https://github.com/kirodotdev/KiroCrew/pull/37426) and
sends "as the person typing it there would". The SDK only offers it when the manifest
lists `/api/chat` in `permissions.api`, and the trust dialog calls that out to the owner
(`callsChat`). Saved prompts are covered too. A file in `~/.kiro/prompts/` with
`slash_command: true` expands as `/<name>` when the dashboard sends it, and
`GET /api/slash-commands` lists them.

The + menu is the closest existing fit. `contributes.composerActions` adds a host-drawn
row that opens the app's sandboxed frame and puts the app's text into an empty
composer. It refuses any line starting with `/`, though, so it can't insert `/<name>`,
and it never sends.

What an app can't get is a place to draw beside send, the session the docked composer is
showing, whether the draft is empty, or whether send is offered. Nothing in
`website/src/app-sdk/index.ts` exposes any of those. Session controls do get the session
key, but only inside the dialog the host opens for them and in their `statusPath`
request. The send button does carry a `uiLocation('composer.send')` marker, but
`uiLocation.ts` says that's for tests, e2e selectors and debugging.

Session controls are also the precedent for app UI in the composer. They live in their
own region, the host draws at most two across all apps, sorted by key, and drops the
rest. The cap is two because the blocking AUTOSDE rule `max-two-buttons-per-row` allows
two action controls in a group. The host draws each chip with its manifest label, and
the session controls RFC calls its approach "Additive, not slot-replacing".

| What | Where |
|---|---|
| `useHostSessions` export | `website/src/app-sdk/index.ts` |
| `send` and `HOST_SESSIONS_PATHS` | `website/src/app-sdk/hostSessions.ts` |
| Trust dialog's chat warning (`callsChat`) | `website/src/components/appstore/TrustAppModal.tsx` |
| Saved prompt expansion (`user_quick_prompt`, `user_quick_prompt_menu`) | `src/kiro_crew/quick_prompts.py`, reached from `src/kiro_crew/dashboard/chat_turn/turn_admission.py` |
| + menu rows | `docs/app-kit/manifest-reference.md` |
| + menu's `/` refusal (`composerWouldResolve`) | `website/src/composerActions/literalInsert.ts` |
| Session controls get the key (`sessionControlContext`) | `website/src/hooks/composerSessionControls.ts`, `rfc-app-session-controls.md` |
| Send button marker | `website/src/components/ChatInput.tsx`, `website/src/uiLocations/uiLocation.ts` |
| Session controls cap (`MAX_INLINE_SESSION_CONTROLS`) | `website/src/hooks/useSessionControls.ts`, `rfc-app-session-controls.md` §4.2 |
| Two-button rule (`max-two-buttons-per-row`) | `website/AUTOSDE.yaml` |
| Host-drawn chip label | `website/src/components/chat-input/ContextShelf.tsx` |

### The problem

Without a supported spot, an app or userscript that wants a control by send has to find
the send button from the page's HTML and read the session off the page. That breaks
whenever the composer's markup changes, and it changes a lot. In the 31 days from
2026-11-03 to 2026-12-03, 81 commits touched `ChatInput.tsx`, and 129 touched it or
something under `components/chat-input/` or `chat-core/composer/`. The userscript I
wrote for #46334 already needs three fallback selectors just to find send.

## Goals

- A startup app can draw right of the docked composer's send button without touching
  host HTML.
- The app knows which session the composer is showing, whether the draft is empty and
  whether send is offered, and it re-renders when any of those change.
- There's no new way to send, change the draft or read the draft's text, and an app that
  draws beside send can't send at all.
- Nothing an app draws can leave its box or be mistaken for a host control.
- People who don't install an app that uses the hook see no change.

## Non-goals

- Changing who else can send. `useHostSessions().send` keeps its own rules for every app
  that doesn't call this hook.
- Reading what's in the draft. The hook only reports whether it's empty.
- Any composer other than the main chat page's dock, so not Split View, the side chat,
  a chat embedded in an app or artifact, a pop-out window, Bot threads or phones.
- A draft API for programs outside the dashboard, which is
  [#38377](https://github.com/kirodotdev/KiroCrew/issues/38377).
- Publishing `useComposerDraft`.

## Design

### The hook

```tsx
import * as sdk from '@kirocrew/app-sdk'

const spots = sdk.useComposerSpots?.() ?? []
// One entry per docked composer on screen. Today that's zero or one.
// spot.box         HTMLElement | null. The app's own box, or null if the cap dropped it.
// spot.dropped     'cap' | undefined. Set when the cap dropped this app.
// spot.sessionKey  string. The session that composer is showing.
// spot.empty       boolean. No text, files, session references or quote in the draft.
// spot.canSend     boolean. The send slot is offering send, Resume, Stop or steer.
```

Apps should feature-detect the export the way `docs/app-kit/api-reference.md`
shows for `useHostSessions`. The hook returns an empty list outside a startup
component, when the chat page is embedded or in a pop-out (`ChatPage`'s `embedded` and
`popout` props), in Split View where `SessionGridView` takes the dock's place, on a
new chat that has no session yet (`ChatEmptyState`), and on the phone layout (`useIsMobile`). The caller
re-renders when a composer shows up or goes away, when it switches session, and when
`empty` or `canSend` changes.

### The region

`ComposerDockView` passes the region into `ChatInput` as a prop, so the other places
that render `ChatInput` (`ChatPane`, `SideChat`, `CrewChatWindow` and `CrewComposer`)
are untouched. The region sits at the end of `ChatInput`'s right-hand cluster, after
the send slot, as its own group like the session control chips.

The send slot can hold send, Resume, Stop, steer or the compacting indicator, and it's
empty while a terminal command runs or another tab holds the typing lock. `canSend` is
false in those last two cases. The region stays drawn in every state so the boxes don't
jump around, and apps are expected to hide their content while `canSend` is false.

### Which apps get a box

This part comes in a follow-up PR to #50298, which gives boxes first come, first served.

The owner picks. A new setting, `dashboard.composer_spot_apps` in `DashboardConfig`,
is an ordered list of app names, empty by default. Settings shows it as "Apps beside
send" with the installed apps that use the hook, and the owner drags the two they want
to the top. The host gives boxes to the apps in that list first, in its order, up to
two. When fewer than two are listed, the rest go to other calling apps, first come,
first served, and once one of those has a box it keeps it until its startup component
unmounts. If two unlisted apps ask in the same render, the one whose name sorts first
wins.

Because the setting is config, every open tab reads the same list, so tabs agree on
which apps show whenever the owner has set it. Without a setting the result can still
depend on load order, which is the same as session controls today. Re-sorting unlisted
apps on every render isn't an option, because an app that loads late would take a box
away from one that's already showing.

A dropped app is never silent. Its entry from the hook has `box: null` and
`dropped: 'cap'`, so the app can say so itself if it wants. The host also says so in two
places it owns. The app's page in Apps shows "Not shown beside send. Two other apps
are using the spot," with a link to the setting. The first time an app is dropped in a
tab, the host shows one notice with the same words and link, and it doesn't repeat for
that app until the setting changes or the app is updated.

### What the host does to each box

The host draws the box and the app draws inside it. Each box is at most 32px wide, the
same as the send button, so two of them can't squeeze the text input. It clips its
contents (`overflow: hidden; contain: layout paint`), which stops a `position: fixed`
element or anything oversized from covering send. On hover and focus the host shows the
app's name, and the box's accessible name comes from a new catalog key,
`components.chatInput.appSpotLabel` ("{app} controls"), so the app's content can't
change either one. Each box holds one control, which keeps the region at two action
controls and inside `max-two-buttons-per-row`.

Keyboard order follows the box order. The region takes up no space when it's empty, so
with no app using the hook the composer lays out exactly as it does today.

### Events and focus

The app renders into its box with `createPortal`. React events from that content bubble
up the app's own tree to `StartupModules`, not to `ChatInput`. Native events still
bubble through the DOM, so the box stops key events from reaching `ChatInput`'s
handlers, like its `onKeyDownCapture`, and a key pressed in the
box never lands in the editor. After the app's control does something, focus only goes
back to the editor if that's where it was before, so the composer doesn't yank focus
away from an app's open menu.

### Example: a quick prompts dropdown

Here's roughly what an app can do with it. It reads my saved prompts from
`GET /api/slash-commands`, and while `spot.empty` and `spot.canSend` are both true it
draws a small dropdown into `spot.box` that lists them. The box is display-only, so the
app can't send a prompt from it. `useChatLauncher().openChat({ message, autoSend: false })`
still puts a prompt in the draft, and the person reads it and presses send.

The example doesn't put a prompt in the draft. `openChat({ slotKey, autoSend: false })`
can do that, but it navigates to the session, and when that session is already on
screen it reloads its messages and drops any older pages the person had loaded
(`website/src/app-sdk/index.ts`, `website/src/store/chat/slotSwitch.ts`).

### The whole-surface rule

The architecture overview says "Replacement is whole-surface, not per-widget"
(`docs/architecture/overview.md`), and Tenet 8 talks about replacing "a whole
surface at a time" (`TENETS.md`). Session controls are already an exception to that,
and this region follows the same one. The implementation pull request will add a
sentence to the overview saying so:

> A host region may also accept additive app controls under a host-enforced global cap,
> as session controls and the composer spot do; the host owns the region's layout.

### Version and file size

The hook ships at the next App Kit seam level after 46 (`APP_SDK_LEVEL`,
`src/kiro_crew/apps/app_sdk_level.py`). `ChatInput.tsx` is at 1,999 lines with a
2,000-line cap (`CAP` in `scripts/check_file_line_cap.py`), so the region goes in its own
file under `website/src/components/chat-input/` and `ChatInput` just renders the prop
it's given. That's one line of room, so the implementation may need to move an
existing piece of `ChatInput` into its own file first.

## Migration plan

One phase.

Exit criteria:

1. With no startup app calling the hook, the composer's HTML and layout match today's.
2. One calling app gets one box at the end of the right-hand cluster, and the hook never
   hands that app any other box.
3. With no setting and two apps already showing boxes, a third app that calls the hook
   later gets `box: null` and `dropped: 'cap'`, even if its name sorts first, and the
   first two keep theirs.
4. With `dashboard.composer_spot_apps` set to two apps, those two get boxes in that
   order whatever order the apps load in, and two open tabs show the same two.
5. A dropped app's page in Apps says it isn't shown beside send and links to the
   setting, and the tab shows the dropped notice once.
6. `sessionKey` follows a session switch. `empty` turns false after one typed character
   and true again after a send.
7. `empty` stays false while an IME composition is open.
8. `canSend` is true while the send slot holds send, Resume, Stop or steer, and false
   while a terminal command runs or the typing lock is held.
9. The hook returns an empty list outside a startup component, in an embedded or pop-out
   chat page, in Split View, on a new chat with no session and on the phone layout.
10. Content an app draws with `position: fixed`, or bigger than its box, doesn't show
    outside the box.
11. Each box shows its app's name on hover and focus, has an accessible name with the
    app's name in it, and is no wider than 32px.
12. A key pressed inside a box doesn't reach the editor or `ChatInput`'s key handlers.
13. `ChatPane`, `SideChat`, `CrewChatWindow` and `CrewComposer` don't render the region.
14. Disabling the app removes its box in that tab.

## Backward compatibility

Nothing is rejected, renamed or removed. The change is one new SDK export, one
new setting that's empty by default, a few new catalog keys and, in the implementation pull request, one sentence in the
architecture overview. Apps that don't call the hook won't notice anything, and an older
host just won't have it.

## Security considerations

The hook doesn't grant any permission. It can't send, change the draft or read what's
in it. What it does give an app is a host-approved spot in the composer, capped at two
boxes with one control each.

Trust is what actually protects the person here. A startup component runs in the
dashboard's own origin, and the server can't tell its requests apart from the owner's
(startup-modules §7). That means any approved startup app can post to `/api/chat` and
send into any of the person's sessions, whether or not it lists `/api/chat` in
`permissions.api`. That list only drives the SDK's own check and what the trust dialog
says. The agent then acts on that message with its tools.

The box is display-only, so while a startup component that calls `useComposerSpots` is
mounted, its scoped client (`useAppApi()`) may read anything it declares but may write
only to its own `/api/apps/<name>/` routes. The rule is an allowlist rather than a list
of routes that send, so a route added later can't be missed. It reads the
percent-decoded path, so an encoded `/api/chat` or an encoded `..` or `/` can't reach
another route. `useHostSessions()` `send`, `decide` and `create` refuse it and their
`can` flags read false, and `useChatLauncher().createChat` and an `openChat` that would
send refuse it too. A
draft-only `openChat` (`autoSend: false`, a `memoryMode` or `sessionFolder: false`)
still works. This is an SDK guardrail, not a server boundary. It keeps an app from speaking for the person through the SDK
([#27715](https://github.com/kirodotdev/KiroCrew/issues/27715)). A raw `fetch` to
`/api/chat` from the same origin is outside what the frontend can stop, the same as for
every startup app today, so people should still only approve a startup app they trust.

Since the box sits right next to the real send button, the host clips it and shows the
app's name on it. Without that, an app could draw a fake send or approve button, or
cover up the real one.

The app does learn a bit about the composer. The session key is already in the page's
`?sid=`, in `useHostSessions().sessions` and in what session controls receive. `empty`
tells the app when the person starts typing, which its code could already read off the
page. When the owner stops approving an app, its startup component unmounts and the box
goes with it. Other open tabs pick that up on their next app list read, which happens
on focus, on visibility change and on reconnect (startup-modules §4.5), or right away
once startup-modules Phase 2 ships. The hook doesn't add any delay to that.

A message sent through `useHostSessions().send` goes through the same checks and
approvals as one the person types, and the hook never hands an app another app's box or
any of the composer's own elements.

## Alternatives considered

1. Use the existing + menu rows (`contributes.composerActions`). They can't insert a
   saved prompt's `/<name>` because the host refuses lines starting with `/`, and they
   never send. Even if that rule were relaxed for the person's own saved prompts, every
   use would still be two clicks into the + menu.
2. Build a quick prompts menu into Kiro Crew. That only solves this one case, every
   other composer idea would need its own core change, and
   `docs/decisions/2026-11-01-kiro-crew-accepts-no-new-built-in-apps.md` rules out new
   built-ins anyway.
3. Add a declarative `contributes.composerButtons` point where the host draws a menu
   from manifest rows. It needs a new grant, signing changes and rules about which rows
   are allowed to send, and it only covers menus.
4. Give apps a composer handle with its own `send` and `insert`. Apps can already send
   with `useHostSessions`, and a second send path would need its own check. A check on
   the person's last click wouldn't help, since the browser's activation signal covers
   the whole page and can't say which box was clicked
   (`website/src/hooks/useFrameOpenLink.ts`).
5. Give one app a named slot beside send. Only one app could ever use it, and session
   controls already show two apps can share a region.
6. Promise that `uiLocation('composer.send')` won't change. That tells an app where send
   is, but not which session is showing or whether the draft is empty, and apps would
   still be editing host HTML.
7. Keep doing this with userscripts and startup components that edit the page. They
   break whenever the markup changes, and the host has no way to test them.

## Open questions

1. Should a startup app be allowed to send from a control it draws in the composer?
   No ([decision](https://github.com/kirodotdev/KiroCrew/pull/50298#issuecomment-7656732349)). The box may draw, but the app must not send a message for the person, by
   `useHostSessions().send` or any other path, which keeps
   [#27715](https://github.com/kirodotdev/KiroCrew/issues/27715) ("an app must never
   speak for the user"). The SDK's send paths refuse a startup component that calls the
   hook (see Security considerations). Owner: maintainers.
2. Session control chips have the same two gaps today: a dropped chip is silent and the
   owner can't pick which two show. Should a later change give them the same setting and
   notice? Owner: app-kit maintainers.
3. Should Split View panes (`website/src/components/SessionGridView.tsx`), new chats
   and the phone layout get a box in a later change? Owner: maintainers.
