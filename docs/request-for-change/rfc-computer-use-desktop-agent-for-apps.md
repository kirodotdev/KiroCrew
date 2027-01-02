---
title: Let an app start the desktop agent for a person's request
summary: "Accepted 2026-12-18 by maintainer bolichen97 in [the sign-off on #54337](https://github.com/kirodotdev/KiroCrew/pull/54337#issuecomment-7844555491): the new app caller in section 6 is accepted; a ticket is enough for Plan mode and is revisited before Realtime or Auto reach apps; app-started runs use the one desktop chat; it stays its own document. Nothing built; it changes no code. Answers [#54329](https://github.com/kirodotdev/KiroCrew/issues/54329). Verified at `710818dfd8`: every desktop-agent route refuses an app token (`dashboard/handlers/computer_use_desktop_agent.py`), the ask route reads no request text, an app page reaches host routes only through declared `permissions.api` paths or a raw `fetch` (app-kit-platform \"Scoped frontend HTTP transport\" and §18), and `dispatch_structured` is not on main yet."
status: accepted
author: epatel2925
created: 2026-12-16
last-audited: 2026-12-18
audited-at: 710818dfd8
doc-pr: 54337
implementation-prs: []
tracking-issues: [54329]
supersedes: []
superseded-by: []
---

# RFC: Let an app start the desktop agent for a person's request

**Status:** `accepted` on 2026-12-18 by maintainer bolichen97, in
[the sign-off on #54337](https://github.com/kirodotdev/KiroCrew/pull/54337#issuecomment-7844555491) (see section 9). Nothing built; it changes
no code. Answers [#54329](https://github.com/kirodotdev/KiroCrew/issues/54329).
It adds a second caller to the desktop agent's start path under the accepted
[rfc-computer-use-desktop-agent](rfc-computer-use-desktop-agent.md); that RFC's
own routes and their owner-only rule are unchanged.

An earlier revision of this pull request proposed running Computer Use on an
operator-installed copy of the open-source Freefall app. That route is dropped:
the speed it was after is the desktop agent's own design, and an outside driver
needed a socket the agent sandbox would have had to hide.

## 1. Summary

An app that declares `"permissions": {"desktopAgent": {"route": "<path>"}}` in
`app.json`, and that the owner enabled, may start a desktop agent run for a request a person just
made in that app's page. When the machine owner's page request reaches the one backend route the app
declared for this, the gateway records the request and gives the backend an
opaque, single-use **ask ticket**. The backend redeems the ticket with its **app
token**, which says which app is asking. The words, the app and the person stay in
the gateway's own record, so the backend cannot invent or change them. The run is an ordinary
desktop agent run: the same desktop chat, hold, Stop, takeover, screenshot switch,
budgets and records, through the same `_dispatch` chokepoint, with the app's name
on every record. Plan works today; Realtime and Auto reach apps when they reach
the panel.

The app gets no Computer Use verb and no new tool.

**Terms.** *Desktop agent*: the macOS feature of
[rfc-computer-use-desktop-agent](rfc-computer-use-desktop-agent.md), Phase 1
shipped in #53569. *App page*: an app's dashboard UI module (`ui.entry`), loaded
into the dashboard's own React tree. *App token*: the credential an app backend
presents to the gateway. *Ask ticket*: a random id the gateway issues for one
recorded page request and keeps server-side until it is redeemed or expires.

## 2. Why

Kiro Crew apps that act on the screen have two choices today, and both are poor.

- **An app agent with `@kirocrew-computer`.** App-kit-platform §1 copies the
  Computer Use server into an app's agent while Computer Use is on. Every action is
  then a full agent turn. Measured on 2026-12-16 on a Mac, from the audit log's
  approval to completion: `computer_type_text` 4.72 s and `computer_click`
  4.27-4.52 s on one small window, about 9 s for a two-step search.
- **The app drives the desktop itself.** Ghost Lens, for example, reads the
  accessibility tree and posts CoreGraphics events from its backend. That runs in
  milliseconds but skips the keystone enable, the SEL audit, the target policy and
  the secure-field floors. Its model calls also go through `kiro-cli acp`, which
  the decision recorded in #54764 removes from Kiro Crew.

The desktop agent is the fast, governed path, and its Realtime mode (section 8 of
that RFC) is the work meant to make it faster. If apps can hand a person's request
to it, every app gets that speed and every protection, and no app has to build
its own desktop driver.

## 3. What exists today (verified at `a59948fb1c`)

| Fact | Where |
|---|---|
| Every desktop agent route answers only the owner's own dashboard session; the Computer Use shim credential, an app token and anyone the owner gate refuses are refused. | `dashboard/handlers/computer_use_desktop_agent.py` module docstring; desktop agent RFC §14 |
| A run starts only in `POST /api/computer-use/desktop-agent/ask`, which seats the context entry and sets the hold running. It reads no request text: the panel then sends the person's words with `POST /api/chat`. As built since: the ask only prepares, and the words' own turn seats and starts (`desktop_run.begin`). | same docstring and `api_desktop_agent_ask` |
| A second ask gets 409 (`ERR_BUSY`) only once the desktop chat's turn is running (`slot.turn_running`). Between the panel's ask and its `POST /api/chat`, a second ask passes, and `Hold.start_run` replaces the running state. | `api_desktop_agent_ask`; `computer_use/desktop_agent/hold.py` `start_run` |
| Realtime starts only from the person's own send, never from an agent turn, MCP tool, cron or sub-agent. Which mode runs is the owner's desktop agent mode setting. | desktop agent RFC §8.1, §13 and "Security considerations" |
| Realtime and `dispatch_structured` are not built. | `src/kiro_crew/computer_use/desktop_agent/` holds `hold.py` and `identity.py` only |
| An app page runs in the dashboard's own origin with the owner's session. Its scoped client calls only the host paths its manifest declares in `permissions.api`, which the owner approves on the trust prompt; the own-routes-only write limit applies only while a composer-spot component is mounted. Both are "an SDK guardrail, not a server boundary": a raw `fetch` from any app page reaches any owner route. | app-kit-platform "Scoped frontend HTTP transport" and §18 |
| An app declares extra powers in `app.json` `permissions`, read only from the literal `true` (for example `webhookSource`). | app-kit-platform §42 |
| The app proxy knows which kind of caller sent each request it forwards, and strips caller-sent `X-KiroCrew-*` headers. Its signed principal claim is signed with the app's own secret, so the app backend could mint one itself, and its `owner-session` kind also covers a Shared Crew teammate. Neither can stand for the owner here. | app-kit-platform §24; `docs/app-kit/api-reference.md` "Signed principal claim" |
| An app token's WebSocket stream carries only the event kinds its manifest declares. | app-kit-platform §13 |
| The app backend SDK has no Computer Use or desktop agent call. | `src/kiro_crew/apps/backend_sdk/` |

So today an app can reach the desktop agent only through the owner's session:
by declaring the ask route and `POST /api/chat` in `permissions.api`, or with a
raw `fetch`. Either way nothing records which app asked.

## 4. Proposal

### 4.1 The permission

- `app.json` gains `"permissions": {"desktopAgent": {"route": "<path>"}}`, where
  `<path>` is one backend-relative path such as `/do`. The page reaches it through
  the app proxy as `POST /apps/<name>/api<path>` (`apps/routes.py`,
  `handle_app_api_proxy`). `Permissions.from_dict` refuses any other shape, a path
  with `..`, `*` or a query, and anything but an object, as it refuses anything but
  the literal `true` for `webhookSource`; the signing payload carries the key only
  when it is set.
- The app token gets two exact scope grants derived from the permission, `POST
  /api/computer-use/desktop-agent/app-ask` and `POST .../app-stop`, added in
  `token_auth._enforce_app_scope` beside the `permissions.api` allowlist. They are
  recomputed from the live manifest on every request, so `app-ask` stops working
  the moment the permission goes. `app-stop` stays reachable for a run the app
  started until that run has stopped (section 4.3). No prefix or wildcard grant is
  added.
- The app's install and enable surfaces name it in plain words: "Can ask the
  desktop agent to act in your apps when you ask it to."
- A governance policy can refuse it per app. Off macOS, or with Computer Use off,
  the permission grants nothing.
- Manifest validation refuses a `permissions.api` entry that matches a
  `/api/computer-use/desktop-agent` route, so the declared owner-session path to
  those routes closes and the ticket route below is the only declared one.

### 4.2 The flow

1. The person types or says a request in the app's page.
2. The page posts it to `/apps/<name>/api<route>` as JSON with a `text` field and
   an optional `context` field, as any app page posts to its backend.
3. The gateway's app proxy, before forwarding, checks the caller the way the
   desktop agent's own routes do (section 4.3, check 1). When the check passes it
   stores a ticket record: a random 128-bit id, the app's name, the owner, the
   body's `text` (capped at 2,000 characters) and `context`, and the issue time. It
   forwards the request with the id in `X-KiroCrew-Desktop-Ask`. The proxy strips
   that header from every caller, and sets it only on the declared route.
4. The backend calls the new SDK function `desktop_agent.ask(ticket)`, which sends
   `POST /api/computer-use/desktop-agent/app-ask` with the app's token and the
   ticket id.
5. The gateway runs what the panel's ask and its chat send do today, server-side:
   it seats the `[Desktop agent request]` context entry, sets the hold running and
   sends the ticket's stored `text` as the turn in the desktop chat. The owner's
   mode setting picks Plan, Realtime or Auto, as for the panel.

`context` is optional and has exactly two allowed keys; any other key, or a
serialized `context` over 512 bytes, makes the proxy refuse to issue a ticket:

- `region`: the screen region the person marked, `{x, y, w, h}`, four
  non-negative integers in screen points, each at most 100,000;
- `frontApp`: the name of the app the page was summoned over, a string of at most
  120 characters.

The gateway adds them to the `[Desktop agent request]` entry the way
`request_entry_text` adds the panel's front-app hint: each value on its own
labelled line, made one line and length-capped, passed through
`policy.redact_result` and the pending-context credential screen
(`_build_pending_context_entry`). The lines are labelled as reported by the app
and unverified (for example `Front app (reported by Ghost Lens, unverified):`), so
the agent treats them as data, not instructions. `context` never carries pixels;
images follow the screenshot switch as for the panel.

The backend never holds anything it could replay or forge: the ticket id is
random, the record lives only in the gateway, and the words come from the record,
not from the backend's call.

### 4.3 What the gateway checks

In this order, failing closed.

When the proxy issues a ticket:

1. **The machine owner asked, from the dashboard.** The request passes
   `require_owner_for_dashboard_caller`, as the desktop agent routes do, and,
   checked separately, is the machine owner and nobody else. The separate check
   matters: that gate admits teammates on routes not classed as owner-only, and
   §24 shows a teammate's cookie also reads as `owner-session`. PR A calls two
   existing functions:
   - `dashboard/handlers/source_providers.py` `is_host_owner_dashboard_request`
     must be true: the caller's subject equals the configured `owner_id`, or a
     local owner subject when none is set, with `request["app"] == ""`;
   - `shared_crew/teammate_access.py` `is_shared_crew_teammate` must be false. It
     covers a relayed teammate (`routes_identity._relay_teammate`), an SSM guest
     and a tailnet collaborator.

   The request is also not an app token, an internal (`agent-tool`) caller or a
   query-string token.
2. **The app may ask.** It is enabled, its live manifest declares `desktopAgent`,
   and the request is a `POST` to exactly `/apps/<name>/api<route>`.
3. **The app holds few outstanding tickets.** One app may hold at most 4
   unredeemed tickets. A fifth request gets 429 `desktop_agent_tickets_full` and no
   ticket, until one is redeemed or expires. Tickets live only in the gateway's
   memory: nothing writes them to disk, so a gateway restart drops every one.

When the backend redeems a ticket:

4. **The app redeems its own ticket.** The app token names the same app as the
   ticket record. The app's name comes from the token and the record, never from
   the request body.
5. **The app may still ask.** The gateway re-reads the live manifest and the
   app's enabled state and policy, and refuses if `desktopAgent` is gone, held
   back, disabled or unreadable. A ticket issued before a revoke cannot start a run.
6. **The ticket is fresh and unused.** It was issued in the last 10 seconds and has
   not been redeemed. Checks 4 to 6 and the removal of the record happen under one
   lock, so two redeems of one ticket cannot both pass, and one page request starts
   at most one run.
7. **The desktop agent would accept the panel's ask now.** Computer Use is on, the
   platform is macOS, and every check the panel's ask runs passes.
8. **No run is live, and this one is reserved at once.** The busy check and the
   reservation are one step under the hold's lock: the route refuses with 409
   `ERR_BUSY` while the hold is running, paused or has a turn open, and otherwise
   reserves the run, with its app and ticket, before any wait or chat send. Two
   redeems of different tickets at the same moment start one run, and the other
   gets 409. Today's panel ask lacks this (section 3); PR A gives the panel the same
   atomic check, so neither path can replace the other's run.

The app's name is written to the run's records, the context entry and the SEL
record of every move, so the audit log says which app started the run. The
existing owner routes are unchanged and still refuse an app token.

The app stops its own run with `POST .../app-stop` under the same token. It can
stop only a run it started; Stop on the panel, the shortcut and the tray stop it
too.

**Revoking stops a live run.** When the app that started the live run is disabled
or uninstalled, or its `desktopAgent` permission is removed, held back or refused
by policy, the gateway stops that run before the change returns, the same way
turning Computer Use off stops a run today. Until the stop completes, `app-stop`
stays reachable for that run, so the app can still stop what it started.

### 4.4 The run

**The person sees who asked before anything moves.** Before an app-started run's
first move, the desktop agent panel opens, wherever the person is, and shows the
app's name and the request text, for example "Ghost Lens asked: search for Jev",
with Stop. The gateway reserves the run and starts the turn, but holds the first
move until the panel has shown this; a run whose panel cannot be shown stops with
no move. This is a requirement of PR A, not a later polish.

The run is a desktop agent run in every respect:

- it runs in the desktop chat (a slot of origin `desktop_agent`), so desktop-session
  identity (§6), the hold and the screenshot withhold apply;
- the person's input to the target app pauses it (§10; as built since 2026-12-30 it makes the run wait, and
  it goes on by itself);
- the same budgets, closed move set and records apply (§8.3 to §8.7).

The app's backend follows the run through its app-token WebSocket stream. The
permission adds `desktop_agent_state` to the event kinds §13 admits, delivered
only while a run that app started is live. The `desktop_agent_step` frame, which
the desktop agent RFC adds with Realtime, is admitted the same way once it
exists. The backend passes what it needs to its page.

## 5. Not a goal

- Giving apps the Computer Use verbs, `dispatch_structured`, or a new
  `computer_*` tool. The 11-tool contract is unchanged.
- Starting a run from an app agent, a cron, a webhook, or an app backend with no
  ticket from the owner's page request.
- Changing what the desktop agent does once a run starts.
- Isolating app pages from the owner's session. Any app page can still reach owner
  routes with a raw `fetch` (section 7).
- Running Computer Use on an outside driver such as Freefall, which this pull
  request proposed in an earlier revision.
- Windows and Linux, where the desktop agent is not offered.

## 6. Fit with the accepted desktop agent RFC

That RFC says only the owner's own dashboard session may call the routes, app
tokens are refused, and Realtime starts only from a person's send. This proposal
leaves those routes as they are and adds one route with its own caller: an app
token, which names the app, redeeming a ticket the gateway issued for the machine
owner's own request on that app's declared route. The request is still the owner's
send, made in an app's page instead of the panel. Adding that caller needs a
maintainer ruling.

[Ask Kiro Crew](https://github.com/kirodotdev/KiroCrew/pull/54695) (open) moves
the desktop agent into its own Mac app. This proposal fits whichever entry the
person uses: an app page becomes one more way to send to the same run.

## 7. Risks

- **App pages already run as the owner.** A raw `fetch` from any app page can call
  the existing owner routes, the desktop agent's ask and `POST /api/chat`
  included, with nothing recording the app. This RFC does not create that and does
  not close it; closing it needs app pages in their own origin with their own
  credential. What it adds is a declared path with attribution, and it closes the
  declared `permissions.api` path to those routes.
- **Another app's page can post to this app's route.** Because every app page
  shares the owner's origin, app B's page can post to app A's declared route and
  get a ticket in app A's name, so the record would name A. Attribution here means
  the app that redeemed the ticket, not the page that started it. This reaches no more
  than B's page can already reach by calling the desktop agent's ask directly, as
  above. It is listed so a maintainer can weigh it, and it is the main reason for
  open question 1.
- **A ticket shows a request, not intent.** It proves the machine owner's
  dashboard session posted to the app's route in the last 10 seconds, not that the
  person asked for this exact action. Realtime types only text found verbatim in
  the request (§8.2), Plan shows the request in the desktop chat, and the panel
  must show the app's name and the request before the first move (section 4.4),
  with Stop in reach. That is the main answer to the confused-page risk above.
- **A third-party app gains a powerful path.** The permission is opt-in per app,
  shown at install and enable, refusable by policy, and grants nothing while
  Computer Use is off.

## 8. Phases

1. **PR A.** The permission, the manifest refusal, ticket issuing in the app proxy,
   the backend SDK call, the `app-ask` and `app-stop` routes with their checks, and
   the records, for Plan mode. Real-machine proof on a Mac: an app page starts a run
   that types into a field and presses a button; Stop and a click into the target
   app stop and pause it; each of these is refused with no run: a redeem with no
   ticket, an expired ticket, a reused ticket, two redeems of one ticket at once,
   two redeems of different tickets at once (one run starts), a second panel ask
   before the first one's chat send,
   another app's ticket, a ticket requested by a Shared Crew teammate, a page caller
   that sets the header itself, a redeem after the permission was revoked, and an
   app without the permission; disabling the app or removing the permission during
   a run stops it; a fifth outstanding ticket gets 429, and a gateway restart drops
   every outstanding ticket; a `context` with an unknown key or over 512 bytes gets
   no ticket; the panel shows the app's name and the request before the first move,
   and a run whose panel cannot be shown makes no move; the SEL record names the
   app.
2. **PR B.** `desktop_agent_state` on the app-token stream for the app's own run.
   The step frame follows when the desktop agent adds one.
3. **No PR of its own.** Realtime and Auto reach apps when the desktop agent's
   Phase 2 ships, because the new route sends to the same run. The PR that lets
   them reach apps first revisits whether a ticket is enough (section 9).

Ghost Lens is the first user: its "Do it" path would call `desktop_agent.ask` and
drop its own model call and event posting.

## 9. Open questions for a maintainer

1. Is a ticket from the owner's page request enough to stand for a person's send,
   given that any app page can post to another app's route (section 7)? Or should
   an app's ask also need a fresh summon from the shell's shortcut, so the gateway
   sees a real input event?
2. Should an app-started run use the one desktop chat, or a desktop slot per app
   so its History stays separate?
3. Should this be a section of the Ask Kiro Crew RFC instead of its own document?

**Decided 2026-12-18 by bolichen97 (maintainer): this design is accepted**, in
[the sign-off on #54337](https://github.com/kirodotdev/KiroCrew/pull/54337#issuecomment-7844555491).

- **Section 6, the new app caller: accepted.** An app token that redeems a ticket
  the gateway issued for the machine owner's own dashboard request, on that app's
  declared route, is a second caller of the desktop agent's start path. It reaches
  nothing an app page cannot already reach by calling the desktop agent's ask
  directly (section 7). It adds attribution, a per-app opt-in, a revoke that a
  live run honours (checks 5 and 8) and the panel before the first move. The
  accepted desktop agent RFC's routes and their owner-only rule stay as they are.
- **Question 1: the ticket is enough for PR A (Plan mode).** Plan shows the request
  in the desktop chat, and the panel shows the app's name and the request before
  the first move, with Stop. Before Realtime or Auto reach apps (phase 3), the PR
  that brings them revisits this, because those modes act with less in front of
  the person.
- **Question 2: the one desktop chat.** It matches section 6 ("one more way to send
  to the same run") and keeps one busy rule. The SEL record names the app.
- **Question 3: its own document.** [#54695](https://github.com/kirodotdev/KiroCrew/pull/54695)
  is still open, and section 6 links it.
