# Owner actions from a chat

An owner action is something only the machine's owner may do: attach a machine, forget a
host record, lend this computer's sign-in to pods, restart the gateway, or one of an app's
own actions its manifest declares. An app's agent tool asks for one by returning an
envelope; core decides who may answer, asks the owner where the chat is, performs the
action as the owner and answers the tool with one outcome. The app never performs a core
action itself and never words the question.

## Module map

| Path | Owns |
|---|---|
| `src/kiro_crew/owner_actions/model.py` | `Actor` (how the yes was given: `via=page`, `card`, `channel:<ns>`, `grant:<id>`, `mode:<mode>`, `tool`; by whom: `caller`, `host_owner`), `Answerer` (who gave it), the session digest an audit row names. |
| `src/kiro_crew/owner_actions/executor.py` | `perform(state, kind, args, actor)` for core's kinds (`CORE_KINDS`): the one function a page route and a chat both reach. |
| `src/kiro_crew/owner_actions/kinds_hosts.py`, `kinds_pods.py`, `kinds_gateway.py` | The core kinds' actions and their audit rows. |
| `src/kiro_crew/owner_actions/request_kinds.py` | Each kind's argument check, facts, line and perform arguments (`REQUEST_KINDS`; `kind_for` / `spec_of` also find an app's own kinds). |
| `src/kiro_crew/owner_actions/app_kinds.py` | An app's own kinds, built from its manifest. |
| `src/kiro_crew/owner_actions/requests.py` | The flow (`handle`), the outcome shape, the deciders and carriers, the request registry. |
| `src/kiro_crew/owner_actions/callers.py` | The asking chat, read only from the attested session. |
| `src/kiro_crew/owner_actions/grants.py` | Standing grants: the MACed store, scopes, `covers`, the grant decider. |
| `src/kiro_crew/owner_actions/modes.py` | Risk classes and the approval-mode decider. |
| `src/kiro_crew/owner_actions/cards.py`, `channel_carrier.py` | The two carriers: an `owner.action` card in a dashboard chat, the channel's own owner prompt. |
| `src/kiro_crew/owner_actions/notes.py` | What the asking chat is told of a late yes, and the line kept across a restart. |
| `src/kiro_crew/change_card_owner_action.py`, `change_card_owner_action_grant.py`, `change_card_owner_kinds.py` | The `owner.action`, `owner.grant` and `owner.revoke` card kinds. |
| `src/kiro_crew/dashboard/handlers/owner_action_answer.py` | `action_response(status, body)`: the one sink of every route that sends an owner action's answer; an answer at or above 400 always carries a `code` (`action_failed` when the action gave none). |
| `src/kiro_crew/dashboard/handlers/owner_actions.py` | `POST /api/owner-actions/agent/request` (internal secret, strict session), `POST /api/owner-actions/perform` (a card step only), the grant list and revoke routes. |
| `src/kiro_crew/mcp_tools/app_tools_owner_actions.py` | `kirocrew-core`'s relay: replaces an envelope in a tool's answer with core's outcome. |
| `src/kiro_crew/apps/owner_actions_sdk.py` | `ctx.owner_actions`: `ask`, `grants()`, `call_of(request)`. |
| `src/kiro_crew/apps/owner_actions_manifest.py` | The manifest's `ownerActions` block and its grant family. |
| `src/kiro_crew/apps/owner_action_calls.py` | Core's call to an app's own route as the owner. |

## The seam

1. The tool returns `ctx.owner_actions.ask(kind, args)`:
   `{"owner_action": {"kind", "args", "wait"}}`, at most 4096 bytes, no argument named
   like a secret.
2. `kirocrew-core` posts it to `POST /api/owner-actions/agent/request` with the session key
   its strict gate verified (none when it verified none), the tool's name and a wait: the
   tool's own timeout less 15 s, never more than the tool approval timeout.
3. The flow, in order: the kind exists (`unknown_kind`); the app may ask for it
   (`kind_not_declared`); the asking chat is the owner's (`not_owner_chat`) and attested
   (`caller_unattributable`); the arguments pass (`invalid_argument` for an argument the kind does not take, a value of the wrong shape, or a key at any depth named like a secret, `owner_actions_sdk.check_secret_names`, whatever wrote the JSON); the raw arguments hold no credential (`invalid_argument`, `change_cards.check_param_text`, before the kind's check or resolver sees, runs or quotes them); the facts resolve
   (the kind's own refusal; an app kind's check answer whose declared fact holds a key named like a secret, or a credential in its complete text before it is cut to be shown, is `invalid_argument`); the arguments and facts hold no credential (`invalid_argument`, the card's own filter `change_cards.check_param_text`, before any grant, mode, carrier or action sees them); a no-question read runs at once (`via=tool`); a standing grant
   or the chat's approval mode may answer; a secret kind on a channel is
   `needs_dashboard`; with no owner present the answer is `owner_absent`, naming the grant
   that would cover it or saying none can; otherwise a carrier asks
   (`no_approval_surface` when none can) and the flow waits, then answers
   `owner_no_answer` with the request id. A tool that waits and has no time left hears that
   too; `asked` is only for one that does not wait. Every step before the question shares the
   tool's remaining time (`requests.handle`'s `deadline`): facts still being read then are
   refused `facts_not_in_time` and nobody is asked, and a yes no person gave acts within it.
4. The relay puts the outcome where the envelope was, before the tool's own output (the
   first line of a text tool's result, the first key of a JSON one), so the tool's result
   cap cuts the app's text, never the outcome.

Every outcome is `{"state", "kind", "request_id"?, "via"?, "code"?, "error"?, "result"?,
"card_id"?, "message"?}` with `state` one of `done`, `approved`, `asked`, `declined`,
`owner_no_answer`, `owner_absent`, `refused`. `asked` and `owner_no_answer` carry the
request id. A secret kind's `result` is `{"saved": bool}` and nothing else.

`approved` says that the yes was given and the end is not known, never that nothing was
done. With no code the action outlasted the tool's wait and goes on: a yes no person gave
(a grant, the chat's mode, a read with no question) runs beside the request for at most
the tool's remaining time (`requests._act`), and a press that is being acted on when the
wait ends is not `owner_no_answer`. With `outcome_unknown` it may or may not have been
done: an app's route took the `perform` call and did not answer it in time, or the action
raised (an app's `perform` handler included), whoever said yes and wherever. An app's own error answer still counts as not done:
only no answer is unknown. A card is then settled for review (`partial`, no Retry), and its
summary says to check. An answer over the size cap to an action that was done stays `done`
(`{"truncated": true}`). A relay whose post got no answer says `owner_no_answer` with a
sentence that both the question and the action are not known.

The same question asked again in a chat while its card is open or being acted on is that
card's: the second proposal is refused as any repeat is, which draws the waiting card again
at the end of the chat, and every tool that asked waits on the one answer
(`requests.ask_owner`, `CardCarrier.standing`). The two compare without the request id, as
JSON (`change_cards._proposal`). One question has one card that can act: the step that adds a
new card for it closes the older failed one, whose Retry would do the action a second time
(`CardStore.propose`); when the new card cannot be saved, the older one is put back. A card being applied is never closed,
and stays the question's card past its expiry.

The request registry keeps at most 256 requests; when it is full, the answered go first,
then the oldest. One a tool waits on, or whose yes is being acted on, is not dropped, for
its age or for the cap. A yes for an app that was disabled after the ask is refused
`app_not_enabled` (`requests.run_now`, read after the facts are read again).

The `owner_action.request` audit row's outcome is what was decided: `granted` for `done`
and `approved`, `denied` for `declined` and `refused`, and `no_decision` for
`asked`, `owner_no_answer` and `owner_absent`.

## Who may answer

Owner actions follow the repository's standing rule for confirm-only asks
(`AGENTS.md`, "YOLO and Trust stay unbound"; decisions 2026-12-08, 2026-12-12 and
2026-12-13, as the 2026-12-21 entry "Trust asks once a session, and YOLO asks only for
the class held for a person, in every kind of session" reads them now), with no decision
of their own: a live YOLO and an owner-set "Trust all
tools" answer every approval with no card and no limit, whatever its class.

| Kind | Performed by | Class | Normal, Reads, Approve for me | Trust all tools | YOLO | Standing grant |
|---|---|---|---|---|---|---|
| `host.attach` | core | `high` | asks | answers | answers | `destination` glob, optional `for_app` |
| `host.detach` (no clean) | core | `low` | asks | answers | answers | `destination` glob, `clean`, optional `for_app` |
| `host.detach` (clean) | core | `high` | asks | answers | answers | as above, `clean: true` |
| `host.forget` | core | `high` | asks | answers | answers | never |
| `host.check`, `host.sign_in_code`, `host.attached_for_others` | core | `no_question` | no question | no question | no question | not needed |
| `host.check` with `acknowledged: true` (the pods' key may go to the host) | core | `high` | asks | answers | answers | never |
| `pod_sign_in.set_mode` (a switch) | core | `low` | asks | answers | answers | `modes` |
| `pod_sign_in.set_mode` (the first lend) | core | `high` | asks | answers | answers | `modes` |
| `pod_sign_in.remove_key` | core | `high` | asks | answers | answers | never |
| `pod_sign_in.set_key` | core | `owner_types` | the owner types it | the owner types it | the owner types it | never |
| `gateway.restart` | core | `low` | asks | answers | answers | never |
| `gateway.cutover` | core | `high` | asks | answers | answers | never |
| an app kind | the app | as declared, `low` or `high` | asks | answers | answers | never |

The class is disclosure only: it tells the owner how much is at stake, and no mode reads
it. The install card and the app's page show it in words: "Low risk: approved for you
under “Trust all tools” or YOLO" (`low`), "High risk: approved for you under “Trust all
tools” or YOLO" (`high`), "You type it: no approval mode answers it for you"
(`owner_types`), "Runs without asking" (`no_question`, also for the
`ctx.hosts` calls `host.launch` and `host.remove`).

Two things are not approvals, so no mode answers them. `pod_sign_in.set_key` needs a value
only the owner can type into the card. Creating a standing grant stays the owner's click
on its `owner.grant` card: a mode that answers needs no grant.

Who a mode answers for is decided by one function, `grant_answers.owner_action_answered_by`,
which is `override_answered_by` at the stop `approve_for_me` (`OWNER_ACTION_STOP`), read on
the asking chat's running turn (`slot._running_turn`):

- a live YOLO that reaches the chat, and the chat's owner-set "Trust all tools", answer on
  every turn that follows the chat's mode: the owner's own turn, a sub-agent's call and
  the chat's own background turns. A sub-agent's run must be one a mode may answer for, by
  its own origin (`callers.run_follows_owner`, `answering_mode.run_takes_mode`): never a
  run a teammate's, a card's, an app's or a channel's turn started, whatever turn the chat
  runs now. Its mode is then the run's own (`answering_mode.of_run`, as its deny-rule
  refusals read it), from the chat its spawn tree started from, whether or not that chat
  runs a turn now: a sub-agent that outlives the turn that started it keeps the chat's
  Trust or YOLO. The yes is then the machine owner's; for any other run it is `system`'s;
- Normal, Reads and "Approve for me" answer nothing, as for a confirm-only ask;
- nothing answers on a card's turn, a held Bot limit or web ask (`_no_auto_approve`), a
  Bot's job turn, a turn a teammate, a cron or an app sent, a chat no person drives
  (app-, cron-, channel- or Slack-bound), a turn reading a channel run's end, or a
  channel conversation, which is asked on its channel.

No held rule applies under Trust: the held categories (a whole-disk or home wipe, `mkfs`,
`dd` onto a device, a refused protected-branch push, a reverse shell) name shell commands,
and no owner action runs one. Every answered action writes its audit row with
`via=mode:<mode>`; the late-yes, facts-changed and restart rules are the same for every
`via`. A standing grant answers wherever the request comes from, sub-agents included, and
is made only by the owner's press on an `owner.grant` card.

`host.sign_in_code` takes `{job_id, renew?}`. With `renew: true` it first starts the
host's sign-in again (`handlers_cloud.restart_signin`, the function behind the page's
"Show a new code"), waits up to 30 s for the new code and answers it with `renewed: true`,
or `signin_starting` when the code is not up yet. Either way the answer carries the URL,
the user code and when it was shown, never a token or the launch record.

## Carriers

- **Dashboard chat**: an `owner.action` card, raised by core only (an agent cannot propose
  the kind). Its title is core's line, except a `host.attach` card's: that title says what
  attaching does and what a pod is (`request_kinds.attach_title`, "Let <App> run a pod, a
  copy of Kiro Crew that does its work, on <host>"), its
  ssh facts are rows (`attach_rows`), and the body carries the risk sentence in the
  owner's language, so the card says it once; a channel and the audit keep the whole line.
  Its rows name the app, not the asking tool's id. Its yes reads "Allow" for a kind whose
  effect lasts (`host.attach`, `pod_sign_in.set_mode`, `pod_sign_in.set_key`) and
  "Allow once" otherwise. It expires after an hour. A secret kind's step
  carries a typed field (`user` fill); the value goes only into that step's body. The owner's
  no is a saved Decline or a dismiss; a card that closed by itself (it expired, its chat
  closed, the store dropped it) answers `owner_no_answer` with `card_closed`. A card that
  hands the pods' Kiro API key to pods names the attached machines that get a copy
  (`key_machines`), and an `owner.grant` card with a destination names the attached machines
  the glob matches now.
- **Channel**: the spawn-approval seam widened to an owner question
  (`messaging.spawn_approval_delivery.deliver_owner_question`). Telegram and Discord
  register it. Slack does not: its spawn approval goes to the Slack DM and dashboard gate
  in `slack/gateway_runtime/subagent_wiring.py`, so a Slack conversation answers
  `no_approval_surface`. A channel asks only where its owner can press: a private chat or private Topic whose peer
  is the owner (`_is_owner`), or a group Topic or thread on a channel that names an owner;
  anywhere else is `no_approval_surface`. So is a question longer than `channel_carrier.MAX_LINE_CHARS` (1,500 characters once HTML-escaped), which a channel would cut while keeping its buttons: the owner sees every fact before a button can approve it. A prompt whose wait elapsed with no press (the
  seam's `OWNER_NO_PRESS`, from `unpressed_wait_answer`) answers `owner_no_answer`, never
  `declined`: nobody said no. The request is asked once the prompt is posted
  (`on_posted`): a post that fails or is refused is `no_approval_surface`, for a tool that
  does not wait too. Only the owner's press answers an owner question, Deny too: another
  member's press leaves the prompt open. A channel conversation that resumed a dashboard
  session asks on the channel while its turn runs (`messaging.link.driving`).

The transcript line a finished card leaves is built from its saved title, not from the
kind read again.

## A late yes

The owner may answer after the tool stopped waiting, until the question expires. Core
resolves the facts again and acts only when they equal what the owner saw (`facts_changed`
otherwise, with a fresh card in the same chat; with that card posted the refusal tells the
tool a new question is in the chat and not to ask again). A press that was refused leaves
the question open, as its card's Retry says, unless a fresh card asks it. The asking chat learns the outcome without
a status tool: a card's result reaches its next turn through the card store's results
block; a channel's yes leaves a notice row and queues the line (`notes.leave`,
`[Owner action] ...`). With no tab showing the chat, the line is kept in memory for the
asking session's next turn. The arguments and facts never hold a credential (step 3 refuses
one), so neither does the line. A card's summary names who pressed it. A yes that restarts the gateway (`gateway.restart`,
`gateway.cutover`) ends the asking turn: its line is kept on disk under a MAC before the
action runs and queued again on the next start (`dashboard.restart_resume`) before the
cut chats resume. A cutover that could only stage the new checkout (`staged_only`, no
automatic restart) restarted nothing: the kept line is dropped, no restart line is told,
and the outcome's `result` carries the manual restart command. A late yes on it says the
checkout was staged and the gateway was not restarted, with that command (cut to one shown
line), in the chat's notice (`notes.text_for`) and in the card's summary (the card's
`outcome` result `{"staged_only": true, "manual_restart"}`), never "it was done". Only a
`gateway.cutover` result is read for `staged_only`: an app kind whose result carries it is
told "it was done", like any other result. Asking to make the running
checkout live while another is staged is the cancel of that stage: the question and the
yes read the dry run the same way (`kinds_gateway.plan_of`), the facts carry `cancels`
(the staged checkout), the line says nothing restarts, and the yes runs bound to that
stage (`expected_staged`) and tells no restart line (`cancelled`). Asking the same while a
Restore installed build waits on its restart takes that restore back: the facts carry
`cancels_restore`, the line says the pending restore is cancelled and nothing restarts,
and the yes runs on the facts' `target` and tells no restart line (`cancelled`). Any other cutover runs on
the facts' `target`, the resolved checkout the owner saw and the yes's dry run named again,
never on the selector the tool passed, so a link in that selector swapped after the yes
picks no other checkout.

An attach's facts carry `resolved_port`, the port `ssh -G` resolves for the destination
(an alias's configured one when the tool gave none). The line names it when it is not 22,
and a late yes refuses `facts_changed` when the configuration now reaches another. A grant's `user@` part matches
the account with case (two accounts can differ by case only), its host part without. A
glob with no `user@` part matches the host part of the destination only, never the
account (`lab*` covers `ops@lab-1`, not `lab-ops@prod-db`).

## App-owned kinds

The manifest block:

```json
"ownerActions": {
  "kinds": ["host.attach", "worktree.discard"],
  "own": [{"name": "worktree.discard", "verb": "discard", "object": "a worktree and its uncommitted work",
           "risk": "high", "route": "/owner-actions/discard", "args": ["worktree"], "facts": ["worktree", "files"]}]
}
```

- `kinds` lists every kind the app's tools may ask for; `own` declares the app's own. An
  app cannot declare a core kind or a name under `host.`, `pod_sign_in.`, `gateway.` or
  `owner.`.
- `verb` is one of `choose`, `allow`, `discard`, `build`, `start`, `stop`, `change`,
  `register`; the card's sentence is core's: `<App> asks to <verb words> <object>.` and
  the facts.
- Each kind is one entry `<kind>@<sha256 of its declaration>` of the `ownerActions` grant
  family (explicit only). Installing approves the entries the install card listed, which
  its click sends back in `grantsConsent.ownerActions` (`owner_actions_manifest.card_consent`,
  `approved_kinds_on_install`); an install no card preceded (the CLI, a folder, a registration)
  approves none, and they wait on the app's page. An update that adds a kind or changes one
  holds its entry back until the owner approves it on the app's page. Only approved kinds pass the flow's `kind_not_declared` check.
- The facts carry a digest of the declaration the line was worded from, so a yes after an
  update changed the kind refuses `facts_changed`. `for_app` names another app only for
  core's kinds: an app's own kind may take an argument of that name.
- A `perform` call that is redirected, cancelled by the app itself, or answered with a body
  core cannot read is an end nobody knows (`outcome_unknown`); one whose status arrived and
  whose body broke off keeps the status.
- Core calls the route with `POST {"owner_action": {"phase": "check", "kind", "args"}}`
  for the facts, and `{"phase": "perform", "kind", "args", "facts", "request_id", "via"}`
  on a yes. A list fact is kept as at most 20 names, a count and a digest of the whole
  list, so a late yes on a list that changed refuses.
- Core reads the route's answer to the end, up to 64 KiB (`app_answer_too_large` past
  it, before decoding, for an in-gateway route and a backend alike), so an answer that
  arrives in several pieces is read whole. A `perform` answer over 4096 bytes is kept as
  `{"ok", "truncated"}`. An in-gateway route that raises an HTTP
  error (such as a 409) answers with that status and JSON body, as a backend does, so a
  channel yes still settles with the app's refusal.
- A `verb` that is not a string (a list, an object) is a validation error, never a crash.
- The marker only core can set: an in-gateway route receives `OwnerActionCall`, which
  `ctx.owner_actions.call_of(request)` recognizes; a backend process receives the call
  signed as every proxied request plus `X-KiroCrew-Principal` of kind `owner-action`,
  which the proxy never signs for a request from outside. A disabled app is never called.

## The pods' key on an attached host

While pods sign in with the Kiro API key saved for them, the attach card's sentence is
`attach_engine.ATTACH_KEY_NOTICE` ("A pod there runs as {user}, can read and change that
user's files, and receives the pods' Kiro API key."), the fact `key` says so, and
`_attach_args` passes the sentence's id as `notice_id` (`attach_key_notice`; the plain
sentence is `attach_notice`, and the card's facts carry the id, so the `owner.action` card
shows the sentence in the dashboard's language): the attach records `key_acknowledged`
only when it is still the sentence that applies and the machine owner answered its question
(`Actor.answered_for_this`: their page, card or channel answer, or `mode:trust` /
`mode:yolo` on their own turn; a standing grant never). `host.check` with `acknowledged: true`
(`RequestKind.asks`; class `high`, `modes.risk_of`) asks with the line "{app} asks to let
{host} receive the Kiro API key saved for pods." and that sentence, and a mode answers it
as it answers every approval; it is refused `pod_key_not_used` while pods do not use the
key, and `owner_must_read` for a standing grant or a question-free read. An answer that is
not the machine owner's (see "Shared Crew teammates") runs the check, records nothing and
says `owner_must_read`. A plain check never sets it.
A `pod_sign_in.set_mode` or `remove_key` that leaves no key to send, or a `set_key` that
replaces the saved key, takes the key off the attached hosts once saved and names them in
`attached_hosts` (`cloud.md`, **Sign-in**); an actor that is not the machine owner gets only
their counts.

## Another app's host

`host.attach`, `host.detach` and `host.check` take an optional `for_app`. The one approval
that lets an app ask for another app's host is its own approved exact entry
`=/api/hosts/attached`, the attach lane's cross-app entry; its `ownerActions` need not list
the kind. The target must be installed and hold the hosts grant (`target_not_granted`);
its own attach limit applies; a host of any other app is `not_this_app`. The line names
both apps ("Fleet asks to attach b@box for Builder ..."), and the audit row names the
target (`for=`) and the caller (`app=`). A grant with `for_app` covers only that caller,
that target and its glob; one without it covers only the caller's own hosts. A
`destination` glob whose host part names no host, nothing but wildcards (`*`, `?`)
and dots however it is spelled (`**`, `?*`, `deploy@*`), is refused
`invalid_scope` (`grants._names_no_host`). The `owner.grant` card shows the destination
and `for_app` whole, never clipped.

`host.attached_for_others` (no arguments, no question) answers the calling app the hosts
its tools attached for another app, attached or since detached:
`{"hosts": [{"job_id", "for_app", "destination", "label", "state", "detached_at"}]}`,
`state` `attached` or `detached`. It reads `attach["asked_by"]`, which the attach writes
from the asking tool's app as core resolved it, and `attach["asked_install"]`, so an app
installed later under the name is told of none of its predecessor's; a page's own `page_app` claim never lists a
host, and neither does another app's attach. The same `=/api/hosts/attached` entry allows
it, or the kind in the app's `ownerActions`.

## Shared Crew teammates

A teammate reaches the owner's dashboard, so a teammate can press an owner action card.
Every action's audit rows and notices name who gave the yes (`Actor.caller`), never a flat
`owner`, and `via=` stays how it came: the person who pressed the card or clicked the page
(their dashboard user, as the Security Event Log names a card answer; the card's summary
says `The owner (<user>) said yes` or `Teammate <user> said yes`); the machine owner on a
channel prompt; for a grant, a mode or a question-free read, whoever sent the asking turn
(`callers.turn_sender`: the machine owner by their token subject on their own turn, a
teammate by the principal id on their row, `system` for a turn no person sent).
`Actor.host_owner` says whether that person is the machine owner; an action only the
machine owner may take reads it, never the caller's name.

- **Pressing an `owner.action` card**: in a session a teammate's press is an answer, named
  as theirs, except for a kind whose page route is the machine owner's alone
  (`cards.OWNER_ONLY_KINDS`: `host.attach`, `host.detach`, `gateway.cutover`), refused in
  every chat. In a Bot's chat (`background_tasks.is_bot_slot`; a chat it cannot find reads
  as a Bot's) the card hook refuses it `403 owner_only` before the step runs, as it refuses
  a `memory.send` card, and the card stays for the machine owner
  (`cards.teammate_refusal`). A Decline is an answer too: where a teammate's press is
  refused, so is their Decline (`POST /api/cards/{id}/cancel`, `403 owner_only`), for an
  `owner.grant` card in every chat.
- **Making a standing grant**: the machine owner only, in every chat. The card hook refuses
  a teammate's press of an `owner.grant` card `403 owner_only` ("Only the machine owner can
  make a standing grant.") before the grant route runs, and the card stays for the owner.
- **Reading and revoking grants**: a teammate may, as the owner gate admits them
  (`GET /api/owner-actions/grants`, `POST /api/owner-actions/grants/revoke`, an
  `owner.revoke` card): both only narrow what answers for the owner, and the revoke row
  names the teammate.
- **Typing the pods' key** (`pod_sign_in.set_key`): the machine owner only. A teammate's
  press on its card is refused `key_needs_owner` and saves nothing.
- **Acknowledging the pods' key** (`key_acknowledged`): only the machine owner's own answer
  (page, card, channel) or a mode's answer on their own turn. A teammate's card press, and a
  mode's answer on a teammate's turn, still attach or run the check, but record no
  acknowledgment: the answer carries `key_acknowledged: false`, `owner_must_read` (one
  sentence) and the `notice` to show the owner, and the row ends `key_acknowledged=no
  owner_must_read`.

The `owner_action.request` row of every request names the transport as its caller (`kirocrew-core`) and ends `sent_by=<who sent the asking turn> owner=yes|no`, by the same rule. A tool asking from a teammate's own turn is refused `not_owner_chat` before any decider
runs, and which turns a mode answers is `grant_answers.owner_action_answered_by`'s alone:
when that shared decider answers a teammate's turn, the attribution and acknowledgment rules
above already apply to it. `slot_is_owners` is unchanged.

## Invariants

- The asking chat is read only from the attested session; a non-strict call carries no
  key, so a sub-agent's call never lands on its parent's chat.
- A secret never reaches the request, the card's parameters, a channel, an answer, the
  audit log or a log line. A manifest that declares an argument or fact named like a
  secret (`owner_actions_sdk.SECRET_NAMES`) fails to parse.
- The grants are kept in the data home's `owner-action-grants` folder (`grants.json`), a directory hidden in every
  sandbox (`sandbox._CREW_HIDDEN_LEAVES`, pre-created), so no agent reads it or writes an
  older copy back to restore a revoked grant or spent uses. A store re-reads the file when
  another writer (an uninstall) changed it, and every change (a grant made, spent or
  dropped) re-reads and saves it under an exclusive lock on `grants.lock` beside it, so a
  change in another process or another store never saves over this one. Uninstalling an app drops every grant it holds or that names it
  as `for_app` (`GrantStore.revoke_app`), so an app later installed under the name starts
  with none.
- The grants and kept-notes files are MACed under vault subkeys; a record the gateway did
  not write is dropped. Grant creation, revocation and use-count changes take effect only
  after the write succeeds. Only a missing grants file starts empty. A failed read leaves
  the store untouched, and the app detail page reports the error instead of hiding the card.
- No mode answers a secret or a grant's creation; Trust all tools and YOLO answer an
  attach and a forget, as the table above says.
- The store keeps at most 200 grants: a new one drops expired grants, then the oldest.
- The `owner.revoke` card has its own header ("Stop allowing without asking"), its decline
  is "Keep allowing", and each row it stops is labelled "Stops".
- The `owner.grant` card's header asks ("Allow without asking?"), its decline is the
  `owner.action` card's "Don't allow", and its term row is labelled "Lasts".
- An `owner.action` card that hands over the Kiro API key saved for pods
  (`pod_sign_in.set_mode` to `api_key`, `pod_sign_in.set_key`) says that each new pod keeps
  a copy on its machine and signs in with it, and what a pod is.

## Tests

`test/test_owner_actions_*.py`: the executor, the request route and relay, the card, the
channel carrier, standing grants, modes and gateway kinds, the secret kind, app kinds and
the cross-app attach.

An attach grant for `user@host` matches the account part against the resolved SSH user
and the host part against the resolved host name. `ctx.owner_actions.grants()` reads the
gateway's grant file (`grants.shared_store`) for an app without a routes hook, which gets
no HTTP application.
