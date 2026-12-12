---
title: Computer Use on a locked Mac (a named refusal, then an owner opt-in that unlocks the session under a cover for one turn)
status: draft
author: inariku
created: 2026-12-12
last-audited: 2026-12-12
audited-at: 5a105371ba
doc-pr: 51661
implementation-prs: []
tracking-issues: [51618]
supersedes: []
superseded-by: []
---

# RFC: Computer Use on a locked Mac

**Status:** `draft`. Nothing is built. Acceptance and a governance ruling are requested from a
maintainer. Measured against main `5a105371ba`. It answers
[#51618](https://github.com/kirodotdev/KiroCrew/issues/51618) (`tier:T3`, parked). Maintainer
bolichen97's triage comment there says the request is a design change rather than a fix, because
an unattended unlock changes what a locked screen protects, an unlock secret would be kept on the
Mac, and Computer Use is governed by two on/off rows only. It says the request is not on the current
plan and points to this process. This document takes those three reasons as the points it has to
answer. Its neighbours are [#49337](https://github.com/kirodotdev/KiroCrew/issues/49337) (working
behind the user's app, [rfc-computer-use-background-operation](rfc-computer-use-background-operation.md))
and [#40197](https://github.com/kirodotdev/KiroCrew/issues/40197) (driving a connected Mac from
another machine, [rfc-remote-computer-use](rfc-remote-computer-use.md)).

## Summary

Kiro Crew starts turns while its owner is away: a cron job fires, a channel message arrives, a
sub-agent picks up work. On macOS, a turn that needs a desktop app after the screen has locked has
no supported path. Nothing in Computer Use reads whether the Mac is locked, so the run does not
even learn why it failed. **Keep the screen awake while Computer Use runs** holds off a lock only
during a run that is already going.

This RFC proposes three things, in this order:

1. **Say that the Mac is locked** (Phase 1, no new key). On macOS a call that cannot work on a
   locked Mac is refused with one named reason before any window is listed. A verb that works on a
   locked Mac keeps working. The owner gets one notification each time the Mac is found locked.
2. **An owner opt-in to unlock for one turn** (Phases 2 and 3). A new keystone switch,
   `unlock_for_computer_use`, off by default, ANDed with a new governance row
   `capabilities.unlock_for_computer_use` and with the two existing rows. The LTS baseline keeps it
   off. This needs a maintainer's ruling on a third on/off row (Design, section 2).
3. **One narrow mechanism.** macOS has no public API that unlocks a session. The owner installs,
   with an administrator password, an Apple authorization plug-in that takes part in the unlock of
   the screen saver lock, plus a small signed helper. Before any unlock the helper covers every
   display. The plug-in accepts an unlock only with a single-use ticket signed by a Secure Enclave
   key that only the helper can use. The helper signs only when the gateway asks from its dispatch
   path, and the gateway asks only for an authorized call from a verified session whose turn is live
   and was started by the owner, or by a cron job the owner made by hand. Every call made while the
   Mac is unlocked this way, in any process, passes the same checks or is refused. The Mac locks
   again when the turn ends, at `computer_end_turn`, after a short idle time, and at once on local
   keyboard or pointer input, after which automatic unlock pauses until the owner unlocks by hand.
   Nothing stores the owner's password.

A Phase 0 probe on a dedicated test Mac comes first, because the parts of macOS this design leans
on are not measured: what each Computer Use verb does on a locked Mac, which rule shape lets a
third-party mechanism take part in the lock-screen unlock on current macOS, what starts that unlock
with nobody present, and how to lock again from code. Phases 2 and 3 drop out, with their evidence
written down, if the probe says the mechanism cannot be built on public interfaces.

**Prior art.** The ChatGPT desktop app's Computer Use has a macOS "Locked use" setting with the
same shape: an Apple authorization plug-in that takes part in the unlock flow, an unlock only for
an active trusted Computer Use turn, every display covered while unlocked, a relock and a pause on
local keyboard or pointer input, and no general remote-unlock path
([Computer Use, "Locked use"](https://learn.chatgpt.com/docs/computer-use), read 2026-12-12). That
page does not say what it stores or how its unlock starts, so nothing below is taken from it beyond
that shape.

**Terms.** *Locked*: the macOS session is signed in and its screen is behind the lock screen (the
screen saver or display-sleep lock, not the login window after a restart or a logout). *Unlock
window*: the time between an unlock this design starts and the relock that ends it. *Lease*: one
session's claim on an open window. *Cover*: a window on every display, owned by the helper, above
every other window. *Ticket*: the signed, single-use permission the plug-in checks. *Helper*: the
signed native process that owns the cover, the input watch and the signing key. *Plug-in*: the
authorization plug-in bundle in `/Library/Security/SecurityAgentPlugins`. *Test Mac*: a Mac kept
for this probe, signed in to a test account, never an owner's daily Mac.

## Motivation

### Current state

Paths are under `src/kiro_crew/` unless they start with `src/`, `docs/`, `test/` or `website/`.

- **Unattended surfaces drive the desktop.** The spec's "What no longer refuses" lists cron,
  sub-agent, task runner, webhook, workflow and channel sessions as surfaces that all drive the
  desktop ([computer-use](../system-specs/modules/computer-use.md)). Those are the turns that start
  while nobody is at the Mac. `sel._infer_source` maps a session key to its surface (`dashboard:`,
  `cron:`, `subagent:`, `taskrunner` and others).
- **The screen hold covers only a run in progress.** With the keystone's `keep_screen_awake` on,
  `tools._run` takes a lease on `display_awake.DisplayAwakeHold` for the calling session on every
  authorized call except `computer_end_turn`, which releases it. A run that stops calling lets the
  lease expire `display_awake.LEASE_SECS` (300 s) after its last call. While a lease is live,
  `power.SleepInhibitor(keep_display_on=True)` runs `caffeinate -d -i -w <gateway pid>`, which also
  keeps the screen saver and the lock after it from starting. A turn that starts after the lock gets
  nothing from it, because the hold cannot undo a lock.
- **macOS reads no lock state.** `desktop_session.detect_macos` reads only the owner of
  `/dev/console`: root at the login window, the user otherwise. A locked screen and an unlocked one
  read the same. `MacOSBackend` (`computer_use/macos_driver.py`) keeps the default
  `ComputerUseBackend.session_refusal`, which takes no tool name and returns `None`, so
  `tools._dispatch` step 1b never refuses on macOS. Step 1b runs before step 3d, where `auto` is
  resolved into a concrete click method. No file under `src/`, `website/src/`, `native/` or
  `packaging/` names `CGSessionCopyCurrentDictionary`, a lock-state key, `authorizationdb`,
  `SecurityAgentPlugins`, `AuthorizationRightSet` or the Secure Enclave (`git grep`).
- **Windows has the read and the refusal.** `windows_desktop.input_desktop_reachable` compares the
  input desktop with the thread's desktop, and the Windows driver names a locked, disconnected or
  prompt-held session in its refusals, inside each verb that sends input ("A signed-in session can
  still take no input" in the spec). Pressing by element, setting a value, reading the tree and
  capturing were measured working while locked there; only sent key and pointer input fails, and
  the check never changes `status()`. The spec has no macOS counterpart, and what each verb does on
  a locked Mac is not measured.
- **The macOS input routes.** Keys and `app_post` clicks go to one process with `CGEventPostToPid`
  (`computer_use/macos_ffi.py`). A `global` click or drag is the one route that posts to the HID
  event tap (`post_mouse_global`, `CGEventPost` to `kCGHIDEventTap`). Capture is per window, through
  `CGWindowListCreateImage` in `computer_use/macos_ffi_window.py`. A launch runs `/usr/bin/open -a`
  with no `-g`, so the launched app becomes active (`spawn_detached` in
  `computer_use/launch_macos.py`). `policy.check_app` refuses every bundle id under `dev.kiro.crew`
  as Kiro Crew's own (`CATEGORY_KIROCREW_SELF`).
- **The CLI drives the desktop in its own process.** `kirocrew computer call` and `kirocrew
  computer apps` run `_run` in the CLI process (spec, "Keeping the display on during a run"), and
  the spec's "The CLI" says the agent can run it with bash. No session manager or turn exists there,
  and nothing the gateway holds in memory is visible to it.
- **Two on/off rows.** AGENTS.md says Computer Use is governed by two on/off rows only: the keystone
  `enabled` ANDed with `capabilities.computer_use`, and the keystone's `keep_screen_awake` ANDed with
  `capabilities.keep_screen_awake` "for the screen hold alone". The second row came from a
  maintainer's ruling on
  [#49818](https://github.com/kirodotdev/KiroCrew/pull/49818#issuecomment-7596222841): the hold
  holds off a lock that device management sets, and an admin had no way to forbid that. AGENTS.md
  then says never to add finer `computer_use.*` scopes or more capability rows.
  `enable_state.keep_screen_awake` and `enable_state.keep_screen_awake_locked_by_policy`, the
  `capabilities.keep_screen_awake` entry in `platform/governance_parts/catalog.py`
  (`ScopeSpec(CAPABILITY, capability_default=True)`, so a policy that does not name the row
  permits it), its `_CAPABILITY_OFF` row in `platform/governance_parts/baseline.py` and the
  `409 locked_by_policy` branch of `keystone_patch` in `dashboard/handlers/computer_use.py` are the
  pattern a new row would copy. The #49818 description says a policy naming that row aborted
  governance boot as an unknown scope before the row existed.
- **The keystone is readable by the agent.** AGENTS.md lists `computer_use.json` as a `READONLY`
  leaf: the agent cannot write it in any sandbox mode and can read it on purpose. It is in
  `_CREW_READONLY_LEAVES` in `sandbox_leaves.py`, and `_CREW_CHILD_WITHHELD_LEAVES` withholds it from
  an enforced harness as an input to an authorization decision. So no secret may ever be kept there,
  and the same holds for `config.json`, which every config writer reaches without an owner gate. The
  spec ("What still refuses", "The keystone is the whole security boundary") and `governance.md`
  still say the agent can neither read nor write the keystone.
- **What the dispatch knows about its caller.** `api_computer_use_invoke` admits only the loopback
  shim with `X-Internal-Secret`. The `session_key` in the body is the audit identity and the
  `SnapshotIndex` namespace, not a permit. An unresolvable key travels as the shim's `unresolved:`
  placeholder with no `X-Session-Key` header (`mcp_computer._declares_identity`). A declared
  `X-Session-Key` on the unix socket is kernel-checked by `token_auth_callers._verify_unix_peer`,
  which sets `request["peer_verified"]`, and which proceeds unverified when the caller's tenancy is
  unknown (its docstring names cron scripts and pooled MCP backends). The invoke handler passes
  neither the flag nor the header to `dispatch_tool`, and does not compare the header with the body's
  `session_key`. The session-pid sidecars the peer check trusts are MAC'd with a key derived from
  `sel_hmac.key` (`session_pid_sig`), which `_CREW_SANDBOX_VISIBLE_LEAVES` keeps readable and
  writable in the sandbox, next to `.local_secret`; AGENTS.md records that `sel_hmac.key` has no OS
  fence.
- **What the gateway knows about a turn.** `SessionManager.is_busy` (`session_parts/claims.py`)
  reads the session's turn lease through `session_allocation.SessionAllocationService.is_busy`, and
  `apps/auto_update.app_turn_running` already asks it on the loop. Who started work is the
  admission service's initiator principal; automation with no recorded initiator is charged to
  `shared_crew/admission_gate.AUTOMATION_PRINCIPAL`, a system principal, and
  `shared_crew/owner.is_owner_principal` answers false for every system principal.
- **What a cron job records about its maker.** `created_by` is free text: `app:<name>` for an app's
  job (`apps/cron_sdk.owner_tag`), which the same module says shares the field with a human
  creator's Slack user ID, and `import:<id>` from the onboarding import. The agent's `cron_add`
  (`mcp_cron.py`) does not set it. So no value today proves that the owner made a job by hand.
- **The audit trail.** Every permitted call is a SEL `log_tool_invocation` row with `tool_kind`
  `computer_use` (`gate._audit_allowed`), every refusal is recorded (`tools._refusal`,
  `tools._static_refusal`), and a real-pointer gesture has its own `tool_kind`,
  `computer_use_pointer` (`gate.audit_pointer_move`), so it is one filter over the log.
- **Signing.** `docs/build/signing-runbook.md` signs on an ubuntu job through the signing service,
  and its `validate_layout()` aborts the sign for a nested bundle under `Contents/Resources` (a
  `.bundle` or `.plugin` among them), a Mach-O under `Contents/PlugIns`, and a bare executable
  directly under `Contents/Frameworks`. It has no installer package.

### Problems

1. **Unattended automation stops at the first desktop step.** A turn that starts after the lock
   cannot reach the app it needs, so the run fails or waits for the owner.
2. **The failure is silent.** Nothing reads the lock, so the model meets whatever each verb does on
   a locked Mac, and neither the model nor the owner is told the cause.
3. **The only workaround weakens the Mac all day.** An owner who wants the work done has to keep
   the Mac unlocked and unattended, or turn off the lock, which is worse than any bounded unlock and
   is often forbidden by device management.
4. **The governance rule has no room for it.** A switch that unlocks a Mac is a bigger step than
   one that holds off a lock, and the AGENTS.md rule forbids a new row without a ruling.

## Goals

1. On macOS, a Computer Use call that cannot work on a locked Mac is refused with a reason that
   names the lock, before any window is listed, and the owner is told.
2. With the owner's opt-in and no policy against it, an authorized Computer Use call that needs the
   desktop reaches it on a locked Mac when it comes from a verified session whose turn is live and
   was started by the owner or by a cron job the owner made by hand.
3. While the Mac is unlocked by this design, nothing on any display is visible locally, local input
   reaches no app except in the short gap after another app takes activation (section 6), and any
   local keyboard, pointer or device input locks the Mac at once and pauses automatic unlock until
   the owner unlocks by hand.
4. The Mac locks again by construction: when the last lease ends, at the end of a maximum window,
   when the gateway or the helper stops, and when the switch or a policy turns the feature off.
5. Within Kiro Crew, nothing else unlocks the Mac or uses an open window: no route, tool, CLI verb
   or Settings control, no other process's Computer Use dispatch, no turn the owner did not start,
   and no call that fails the checks. Outside Kiro Crew, a process of the owner that runs outside
   the agent sandbox can still obtain a covered unlock through the helper; that residual is stated,
   detected after the fact, and put to the maintainer (Open question 13).
6. The owner's password is never stored. The one stored key that signs anything cannot be copied off
   the Mac; every other stored value is public or is not a secret against the owner's own processes.
7. An admin can forbid it with one policy row, and the LTS baseline forbids it.
8. Every unlock the gateway starts, and every relock, refusal and pause, is in the SEL audit trail
   under `tool_kind` `computer_use_unlock`; an unlock the gateway did not start is found in the
   plug-in's record and reported to the owner.

## Non-goals

- **Windows and Linux.** Windows already reads and names a locked session; unlocking it is not
  proposed. Linux has no lock read either and is out of scope.
- **A general remote unlock.** No "unlock my Mac" button, no tool, no API route and no CLI verb. An
  unlock exists only as a step of an authorized Computer Use call.
- **Signing in.** Logging in after a restart or a logout, FileVault unlock, the login window and
  fast user switching to another account. The plug-in takes part only in the screen saver unlock
  (`system.login.screensaver`).
- **Changing the owner's lock settings** (screen saver, the password delay, display sleep), or
  holding off the lock between turns.
- **Remote Computer Use.** This RFC decides nothing for an executor on another Mac
  ([rfc-remote-computer-use](rfc-remote-computer-use.md)); unlocking that Mac would need its own
  Mac-side switch.
- **Finer governance.** No per-app, per-action or per-surface unlock rule in policy. The new row is
  on/off; which turns may unlock is fixed in code (section 3).
- **A new Computer Use tool or parameter.** The 11 tools do not change. A result gains at most one
  sentence.
- **Installing anything silently.** The owner installs the component with an administrator
  password. Kiro Crew never writes the authorization database or `/Library` on its own.
- **More than one data home.** The component serves the one data home it was set up for (section 8).
- **Macs without a Secure Enclave**, and installs outside the signed desktop app (a pip or source
  install shows the switch as unavailable and names the desktop app).

## Design

### 1. The locked-screen refusal (Phase 1)

- **The read.** A new macOS reader in `computer_use/desktop_session.py` answers locked, unlocked or
  unknown for this process's session. The candidate is the public
  [`CGSessionCopyCurrentDictionary`](https://developer.apple.com/documentation/coregraphics/cgsessioncopycurrentdictionary())
  and the lock key in it, which Apple does not document, so Phase 0 (P1) confirms it or names
  another read. Unknown never reads as locked or unlocked: it keeps today's behaviour.
- **Per tool, at step 1b.** `ComputerUseBackend.session_refusal` gains an optional `tool_name`
  argument, and `ComputerUseService.session_refusal` passes it through. `WindowsBackend` accepts it
  and ignores it; the default stays `None`. `MacOSBackend.session_refusal` returns
  `REFUSAL_SCREEN_LOCKED` when the read says locked and the tool is in the refusal set. It runs at
  `tools._dispatch` step 1b, after the keystone enable and before any window list, tree walk,
  capture or input, and `computer_end_turn` still runs.
- **Per route, at step 3d.** Step 1b does not know the click method yet. If P2 shows a route failing
  where its tool works (for example `global` locked while an element click works), that refusal sits
  where the pointer request is shaped (step 3d), with the same text.
- **The refusal set is only what does not work.** It holds each tool and route that Phase 0's table
  (P2) shows failing or misbehaving on a locked Mac, and nothing else. A tool the table does not
  cover is not refused. So Phase 1 never takes away a verb that works on a locked Mac today.
- **The text** names the cause and the remedy: the Mac's screen is locked, nothing was sent, ask the
  owner to unlock it, and, once the switch exists, which section 3 condition kept it from unlocking.
  It is a static refusal, so its SEL row is an ordinary `computer_use` refusal row.
- **The owner is told once per locked spell.** The first locked-screen refusal after the read last
  said unlocked (or since the gateway started) sends one dashboard notification naming the chat.
  Later refusals send nothing until the read has said unlocked again. This needs no notion of a
  turn.
- **Doctor.** `kirocrew computer doctor` prints that the screen is locked now. `status().supported`
  and the setup state do not change, because a lock is temporary; the Windows input-desktop check
  makes the same choice.
- **Docs.** Phase 1 adds "A locked Mac" under Platform support in the spec, describing the read and
  the refusal set it ships, and the macOS sentence to the user guide's troubleshooting beside the
  Windows one. Phase 0's verdicts are recorded in this RFC, not in the spec.

### 2. The switch and the governance row

**What an existing row cannot express.** The unlock needs a policy switch an admin can pin off,
for the reason the second row was added on #49818: it weakens a lock device management may set,
here by reversing one that has already happened. With the AND proposed below (Open question 2),
pinning `capabilities.keep_screen_awake` off would forbid the unlock too. What no existing row can
say is "the hold yes, the unlock no": the admin who accepts the screen hold during a run, which
never undoes a lock, but not an unattended unlock through a system component installed for it. The
third row exists for that admin.

**What the ruling has to cover.** Two changes, not one:

- a third on/off row, `capabilities.unlock_for_computer_use`; and
- a wider meaning for `capabilities.keep_screen_awake`, which AGENTS.md today scopes to "the screen
  hold alone": with the AND it also gates the unlock, so pinning it off means "Kiro Crew never weakens
  the screen lock".

**Why it still fits the rule.** The row is on/off, like the other two. It grants no app, action,
target or approval; it is about the screen lock, the same class as `keep_screen_awake`, and the
dispatch still asks governance nothing about the desktop beyond on/off. The ruling replaces "two
on/off rows only" with "three on/off rows only" and names this RFC; the sentence that follows it
then forbids any row beyond those three, finer `computer_use.*` scopes, approval ordinals and
pointer permits, as it forbids them beyond two today. The Phase 3 pull request edits AGENTS.md,
`docs/system-specs/modules/governance.md` ("Computer use has one on/off row (deliberately)", and its
sentence that the agent cannot read its ceiling), `src/kiro_crew/docs/security-model.md` and the
spec (including the two sentences that say the agent cannot read the keystone), and adds the row to
the appendix of [rfc-crew-lts-edition](rfc-crew-lts-edition.md) only if the maintainer asks (#49818
did not add `keep_screen_awake` there).

**What a fleet gets by default.** Like the other two, the row is
`ScopeSpec(CAPABILITY, capability_default=True)`, so a policy that does not name it permits it. On a
managed fleet whose policy predates this RFC, nothing but the owner's switch (off by default) keeps
the unlock off; only the LTS baseline closes the row. Open question 1 compares a default-closed row.

The exact shape, mirroring `keep_screen_awake`:

| Item | Value |
|---|---|
| Keystone key | `unlock_for_computer_use` in `computer_use.json` (`STATE_KEY_UNLOCK_FOR_COMPUTER_USE` in `computer_use/types.py`). Only a JSON `true` turns it on. |
| Capability key | `capabilities.unlock_for_computer_use`, `ScopeSpec(CAPABILITY, capability_default=True)` in `platform/governance_parts/catalog.py` |
| Default | off: the key is absent from a fresh keystone |
| LTS baseline | `_CAPABILITY_OFF` in `platform/governance_parts/baseline.py` |
| Effective value | `enable_state.unlock_for_computer_use(state)`: the keystone key is `True`, AND `capabilities.unlock_for_computer_use` permits, AND `capabilities.keep_screen_awake` permits, AND `is_enabled` (which already ANDs `capabilities.computer_use`) |
| Policy lock | `enable_state.unlock_for_computer_use_locked_by_policy()` is true when any of `capabilities.unlock_for_computer_use`, `capabilities.keep_screen_awake` or `capabilities.computer_use` is pinned off. Then `GET /api/computer-use/config` reports `unlock_for_computer_use: false` and `unlock_for_computer_use_locked_by_policy: true`, the Settings switch shows the locked note, and `keystone_patch` refuses `unlock_for_computer_use: true` with `409 locked_by_policy`. Turning it off still saves. |
| Writer | the owner-only `PUT /api/computer-use/config`, as for the other keystone keys; an app token is refused as today |
| Settings | **Unlock a locked Mac for Computer Use**, Settings > Computer Use > More, macOS desktop app only, with its setup state (section 10) |

**Rollout on a mixed fleet.** A gateway that predates Phase 3 does not know the new row. An admin
who wants to forbid the unlock before every gateway runs Phase 3 pins
`capabilities.keep_screen_awake` off, which every gateway since #49818 knows, and names the new row
only once the whole fleet runs Phase 3.

The owner's own `keep_screen_awake` is not required: the unlock window takes its own display hold
(section 5).

### 3. Who may unlock, and who may use an open window

A new module, `computer_use/screen_unlock.py`, owns one step of `tools._dispatch`, between step 1
(the keystone enable) and step 1b (`session_refusal`), so a disabled feature still refuses first and
nothing is listed before the decision.

**The window is visible to every process.** While a window is open, the gateway keeps a marker in
`computer_use_unlock_state.json` (section 6), a data-home leaf that only the gateway writes and that
the agent can read but not write: the gateway's pid and start token, the window's opening time, and
the session keys holding leases. Every dispatch reads it, in whatever process it runs. A dispatch in
any process other than the gateway that owns the marker (the `kirocrew computer` CLI started from a
shell, a test, a second gateway) refuses every tool but `computer_end_turn` while the marker is
open. A marker whose gateway is gone keeps every dispatch out until a gateway confirms the Mac
locked and clears it.

**When the step runs.** For a tool in Phase 1's refusal set while the Mac reads locked, and for every
tool but `computer_end_turn` while a window is open. A tool that works on a locked Mac does not open
a window (Open question 5). Each such call must pass every condition:

1. **The gateway that owns the component.** The gateway registers a turn check with
   `screen_unlock` at boot, and only a gateway on the data home the component was set up for may
   unlock (section 8). A process that registered none cannot unlock, by construction.
2. **The switch is effective.** `enable_state.unlock_for_computer_use(state)` from the same keystone
   read the dispatch already makes.
3. **The caller is a verified session, and it is the session being dispatched.** The key is
   strictly resolved (not the shim's `unresolved:` placeholder), the request's `X-Session-Key`
   passed `_verify_unix_peer`, and that header equals the body's `session_key`.
   `api_computer_use_invoke` passes `identity_verified = request.get("peer_verified") is True and
   header == body key` to `dispatch_tool` as a new keyword, default `False`. A TCP fallback call, an
   unverified pid and a mismatched body cannot unlock. The call is not remote-bound, which
   `refuse_local_only_tool` already refuses earlier. Which surfaces arrive verified is P13.
4. **That session's turn is live.** The turn check asks `SessionManager.is_busy(session_key)` on the
   gateway's loop, with a 1 s bound; a timeout or an error refuses.
5. **The turn is the owner's.** Either its initiator passes `shared_crew/owner.is_owner_principal`,
   or it is a cron job the owner made by hand, or it is a sub-agent whose root turn passes this
   condition. "Made by hand" means the job was created, and last changed, through the owner's
   dashboard session on the Schedule page, which Phase 3 records on the job in a field only that
   route writes; an agent's `cron_add` or `cron_update`, an app's job (`created_by` `app:<name>`) and
   an imported job (`import:<id>`) never carry it, and an agent's change to a job clears it. So an
   agent in an owner's turn cannot schedule a later unlock for itself. Everything else refuses: a
   turn a Shared Crew teammate or another channel member started, a webhook, a workflow, a task
   runner, and any turn whose initiator is unknown or is `AUTOMATION_PRINCIPAL` without that mark.
   Content the turn reads (a channel thread, a web page, a file) can still steer it; that is the
   prompt-injected agent in Security considerations. The exact reads are Open question 7.
6. **Not paused** (section 6), **the component is installed and active** (section 10), and **the
   agent sandbox is not `off`** (section 8 and Open question 6).

When the Mac reads locked and every condition holds, the step starts an unlock (section 4) and the
call takes a lease. When a window is already open and every condition holds, the call takes or
extends its session's lease and starts nothing. When any condition fails on a locked Mac with no
window open, the call gets section 1's refusal, which names the condition. When any condition fails
while a window is open, the call is refused with `REFUSAL_SCREEN_LOCKED` and the condition, whatever
the tool, because the desktop it would reach is unlocked only for the sessions that hold leases. So
no Computer Use dispatch reaches a desktop this design unlocked unless it would have been allowed to
unlock it itself.

### 4. The unlock sequence

macOS offers no public call that unlocks a session. It does offer authorization plug-ins: a
bundle in `/Library/Security/SecurityAgentPlugins` whose mechanisms the authorization engine runs
when a right in the policy database names them, in a privileged host when the mechanism shows no
interface ([Extending authorization services with plug-ins](https://developer.apple.com/documentation/security/extending-authorization-services-with-plug-ins),
[`AuthorizationPluginCreate`](https://developer.apple.com/documentation/security/authorizationplugincreate)).
The lock screen's unlock evaluates the right `system.login.screensaver`. Apple's developer support
has said that its default rule, `use-login-window-ui`, runs a code path that takes no third-party
mechanism, and that a rule which does take one falls back to the older unlock panel, without Touch
ID ([Apple Developer Forums thread 110667](https://developer.apple.com/forums/thread/110667)). That
statement is from 2018, so Phase 0 measures it again (P4).

**The rule shape.** The same Apple page says a right made of mechanisms is granted only when every
mechanism allows, and is refused as soon as one denies. So "the ticket check, or else the owner's
own unlock" cannot be one list of mechanisms: an allow from the first mechanism only hands over to
the next one. It has to be a choice between two sub-rules, one holding only the plug-in's mechanism
and one holding the unlock macOS ships, granted when either grants. Whether such a rule exists, keeps
the lock screen working and falls through to the stock sub-rule when the plug-in denies, crashes or
hangs, is P3, the first question Phase 0 answers; some rule keys are defined in
`AuthorizationTagsPriv.h`, which the same page says is not public API. Without such a shape the
mechanism drops out.

The sequence, for one unlock window:

1. **The gateway asks.** `screen_unlock` writes the window marker (section 3) and sends the helper
   one request over the helper's inherited pipe: a request id, the SEL audit id and a digest of the
   session key.
2. **The helper covers every display.** One borderless window per display in `NSScreen.screens`,
   opaque, at the shielding level
   ([`CGShieldingWindowLevel`](https://developer.apple.com/documentation/coregraphics/cgshieldingwindowlevel())),
   the key window of the active app, showing a plain "Kiro Crew is using this Mac. Touch any key to
   lock it." It confirms that every display has its window on screen in the window list before it
   goes on. While locked, those windows sit below the lock screen, so the desktop is never shown
   between the unlock and the cover (P6).
3. **The helper arms the input watch** (section 6), before any ticket exists.
4. **The helper writes a ticket.** Version, a 32-byte random nonce, the console user's uid, the
   session digest, the audit id, `issued_at` and `not_after = issued_at + 10 s`, signed with the
   Secure Enclave key (section 8), written to the spool file in the `computer-use-unlock/` leaf of
   the recorded data home (section 8), owned by that user, mode `0600`, at most 4 KiB.
5. **The helper starts the unlock.** What starts the evaluation of `system.login.screensaver` with
   nobody at the keyboard is P5. A candidate is declaring user activity through IOKit power
   management, which wakes the display; a synthetic key event is not a candidate, because it is
   input. If P8 shows that the trigger itself moves the HID counters, the helper takes a fresh input
   baseline right after it fires the trigger.
6. **The plug-in decides, read-only.** Its mechanism opens the spool file at the path the installer
   recorded, with `O_NOFOLLOW_ANY` (no symbolic link anywhere in the path), checks on the open
   descriptor that it is a regular file with one link, owned by the recorded user, mode `0600` and
   at most 4 KiB, reads it within 200 ms, and never deletes, renames or writes anything in the
   owner's directories. It allows only when the signature verifies under the installed public key,
   `not_after` has not passed, `issued_at` is no more than 10 s old, the nonce is not in its replay
   set, and the uid is the owner of the session being unlocked. It then records the nonce in its
   root-owned replay set, which is what makes a ticket single-use, appends the unlock to its record
   (section 9) and returns `kAuthorizationResultAllow`. Anything else, an error or a timeout
   included, returns deny at once and the stock sub-rule runs, so the owner's own unlock is
   unchanged in kind. It never logs the file's content. P11 confirms each of these reads on the
   privileged host.
7. **The gateway confirms.** The helper removes the spool file as soon as the lock read says
   unlocked, and reports it; the gateway writes the `unlocked` SEL row and the dispatch goes on at
   step 1b. If the Mac does not unlock within 15 s, the helper removes the spool file, confirms that
   the Mac still reads locked, and only then drops the cover; the call is refused with
   `REFUSAL_UNLOCK_FAILED` and an `unlock_failed` row.

**Local input while a ticket is live.** The plug-in allows any evaluation of the right while the
ticket is valid, so a person who wakes the lock screen in those seconds could set off the unlock
themselves. The watch, armed in step 3, sees their input: the helper removes the spool file at
once, and if the Mac unlocks anyway it locks it again and the pause is set, as in section 6. What
the person gets is the cover and a relock.

### 5. The unlock window and the relock

`screen_unlock` keeps one lease per session on the open window, the way `DisplayAwakeHold` keeps
one per session. A session takes a lease only through section 3. The window takes its own display
hold (a reserved lease on the shared `DisplayAwakeHold`), so the idle timer does not lock the Mac in
the middle of a turn.

A session's lease ends at the first of: its turn ends (the turn check reads `is_busy` false,
checked every second); `computer_end_turn` from that session; no Computer Use call from that session
for `UNLOCK_IDLE_SECS` (60 s). The Mac locks again when the last lease ends, or at once on any of:

- the window has been open `UNLOCK_MAX_SECS` (900 s); the next call may open a new window, with a
  new cover check and a new ticket;
- local input, a display change or a new device (section 6);
- the helper's pipe closes, the helper exits, or the gateway exits (the helper watches its parent
  and treats the end of its pipe as a stop);
- the gateway stops: `driver_runtime/lifecycle.py`'s stop calls `screen_unlock.stop_shared()`
  first, before `display_awake.stop_shared()`;
- the owner turns the switch off, or a policy pins a row off (read on the next lease check).

**Relock order.** Lock, confirm locked with the lock read, then drop the cover and close the marker.
If the lock cannot be confirmed within 5 s, the cover stays up, the window's display hold is
released at once so the system's own idle lock (one device management sets included) can still act
as the backstop, the marker stays open so no dispatch uses the desktop, the helper keeps trying,
the owner gets a dashboard notification, and the gateway writes `relock_failed`. A covered,
unlocked Mac is the fail-closed state; an uncovered one is never chosen on purpose. Which call
locks the Mac, and whether the gateway can call it without the helper, is P7.

### 6. Local input and the pause

- **What counts.** Any keyboard, pointer or trackpad event from hardware, wired or Bluetooth, read
  from the HID system state
  ([`CGEventSource.secondsSinceLastEventType`](https://developer.apple.com/documentation/coregraphics/cgeventsource/secondssincelasteventtype(_:eventtype:)))
  at least every 100 ms; a change in the set of displays; and a new USB, Thunderbolt or Bluetooth
  device. Computer Use's own input goes to one process with `CGEventPostToPid`; whether that leaves
  the HID counters alone is P8, and the same question gates row F of
  [rfc-computer-use-background-operation](rfc-computer-use-background-operation.md).
- **Where it lands.** The cover is the key window of the active app and covers every display, so a
  local keystroke or click reaches the cover, not an app behind it. An app can take activation while
  a window is open, a launch included, because `spawn_detached` runs `open -a` with no `-g` (row B of
  the background-operation RFC would change that). The helper listens for any other app becoming
  active and makes itself active and its cover key again at once. A keystroke typed in that gap can
  reach the app that took activation; the watch still sees it and locks. P2 measures the gap.
- **What happens.** The helper locks at once (section 5's order), the gateway writes a `relocked`
  row with cause `local_input`, `display_change` or `device`, sets the pause and sends the owner a
  dashboard notification saying that someone used the Mac while Computer Use had it unlocked, that
  it is locked again, and that automatic unlock waits until they unlock it by hand.
- **The state file.** The pause and the window marker live in a new data-home leaf,
  `computer_use_unlock_state.json`, which joins `_CREW_READONLY_LEAVES` and
  `_CREW_CHILD_WITHHELD_LEAVES` in `sandbox_leaves.py`, so a sandboxed agent can read it but cannot
  clear it. Only the gateway writes it, and it survives a gateway restart.
- **Clearing the pause.** Only a manual unlock clears it, which the gateway recognises as a change
  from locked to unlocked that it observed itself, while no window of its own was open and no relock
  was pending. A Mac the gateway finds unlocked when it starts, or after a failed relock, does not
  clear it. There is no Settings button to clear it, because a button the dashboard can press from
  anywhere would be a remote way around it. While paused, a locked Mac refuses with
  `REFUSAL_UNLOCK_PAUSED`.

### 7. What Computer Use does under the cover

- **Refused while a window is open:** a `global` click or drag, which posts to the HID event tap,
  would hit the cover and would count as local input. `sky_click` refuses too until P2 says
  otherwise: it is the route built for a window behind others, so it may be the one click that
  works under the cover, but whether it reaches the cover or moves the HID counters is not measured.
  Both refuse with `REFUSAL_COVERED_POINTER` at step 3d, once the method is known, before anything
  is sent.
- **The cover is never a target.** The helper's bundle id sits under `dev.kiro.crew`, which
  `policy.check_app` already refuses as Kiro Crew's own (`CATEGORY_KIROCREW_SELF`), so the agent
  cannot list, read or drive the cover.
- **Known limits, recorded rather than fixed.** The target app is not the active app while the
  cover is, so a Cmd shortcut to it may be ignored, and an app whose renderer ignores posted clicks
  while another window is in front ignores `app_post` clicks too (the reason `sky_click` exists,
  per the spec's "`sky_click` — the private path"). P2 measures each verb under the cover.
- **The result.** The call that opened the window gains one sentence: the Mac was locked, and Kiro
  Crew unlocked it under a cover for this turn.

### 8. What is stored, where, and who can use it

Nothing stores the owner's password, a token that signs in, or anything reusable off this Mac.

| What | Where | Who can read it | Who can use it |
|---|---|---|---|
| The ticket-signing key: one NIST P-256 private key created inside the Secure Enclave by the helper | The data protection keychain, in a keychain access group only the helper is entitled to ([`keychain-access-groups`](https://developer.apple.com/documentation/bundleresources/entitlements/keychain-access-groups)), with [`kSecAttrTokenIDSecureEnclave`](https://developer.apple.com/documentation/security/ksecattrtokenidsecureenclave), [`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`](https://developer.apple.com/documentation/security/ksecattraccessibleafterfirstunlockthisdeviceonly) and the private-key-usage access control, and no user-presence flag | Nobody. The Secure Enclave creates the key and never releases it ([Protecting keys with the Secure Enclave](https://developer.apple.com/documentation/security/protecting-keys-with-the-secure-enclave)) | A process signed with Kiro Crew's team identifier that holds the access-group entitlement, which is the helper alone. The Python gateway cannot; it asks the helper |
| The matching public key, the recorded console user's uid and the recorded data home | `/Library/Application Support/Kiro Crew/unlock/`, owned by root, written by the installer | Anyone; none of it is a secret | The plug-in |
| The plug-in's replay set and its unlock record (section 9) | The same root-owned folder | root writes; anyone reads the record | The plug-in; the gateway reads the record |
| The original `system.login.screensaver` rule | The same root-owned folder | root | The uninstaller, to restore it |
| One ticket at a time, signed, valid 10 s | The spool file in a new data-home leaf, `computer-use-unlock/`, which joins `_CREW_HIDDEN_LEAVES` (masked in every sandbox mode) | The owner's processes outside the agent sandbox, and root | The plug-in, once (its replay set); the helper removes the file |
| The start check: 32 random bytes the gateway writes at every gateway start | The same `HIDDEN` leaf | The owner's processes outside the agent sandbox | The helper, which reads it and compares it with the first message on its pipe |
| The pause and the window marker | `computer_use_unlock_state.json`, `READONLY` to the agent | Anyone in the data home; the agent cannot write it | The gateway writes; every dispatch reads |

Never in the keystone, `config.json`, any other data-home file, an environment variable, a log or
a result. "After first unlock" is chosen over "when unlocked" because the key must work while the
screen is locked; Apple's guidance prefers "when unlocked" unless the app works in the background,
and this one does. "This device only" keeps it out of backups and out of iCloud Keychain. No
user-presence flag, because nobody is present. The page above names the Macs with a Secure Enclave
as those with Apple silicon and those with the Touch Bar and Touch ID; where
[`SecureEnclave.isAvailable`](https://developer.apple.com/documentation/cryptokit/secureenclave/isavailable)
reports false the switch refuses to turn on. P11 confirms that the key signs while the screen is
locked.

**The start check is not a secret.** Any process of the owner outside the agent sandbox can read
it. Its one job is to make a helper started from inside the agent sandbox, which cannot read the
`HIDDEN` leaf, refuse before it touches the keychain.

**The helper's two modes.** In serving mode it runs only as a child of the gateway, speaks only on
the pipe it inherited, refuses to start unless the first message on that pipe matches the start
check, covers before it signs, and signs only in that mode. In export mode it prints the public key
of its existing key, or of a new one on first setup, and exits; it covers nothing and signs nothing.
The installer uses export mode (below), and anyone may run it, because a public key is all it
gives.

**Where the public key comes from.** Never from a file a user process can write. The installer, as
root, verifies the helper's code signature against Kiro Crew's designated requirement, runs that
helper in export mode as the console user, and reads the public key from its standard output. A
process of the owner cannot write an item into the helper's access group, and the hardened runtime
keeps it from injecting into the helper, so the only key the plug-in ever trusts is one the Secure
Enclave made for the helper. That is what makes "the helper is the only signer" true.

**One data home.** The installer records the data home and the console user it was set up for. The
plug-in reads the spool only under that recorded path, and the helper refuses to serve a gateway
whose data home is another one. An isolated gateway on its own `KIROCREW_HOME` (a worktree pod, a
dev gateway, an `--approval yolo` gateway, which requires a non-default home) therefore cannot
unlock, and its setup state says the component belongs to another data home. If the recorded path
or one of its parents is a symbolic link, the plug-in's `O_NOFOLLOW_ANY` open would always fail, so
setup refuses to install there and says why.

**Why the helper and not the gateway holds the key.** The gateway runs on the bundled Python
interpreter, and so can any script the agent starts, so no code-signature check can tell the
gateway from an agent's process. A native helper can carry an entitlement the interpreter does not.

**Rotation and removal.** Turning the switch off, or a policy pinning a row off, stops the gateway
from asking for a ticket at once and keeps the key, so turning the switch on again needs no
administrator password. Removing the component (section 10) is the revocation: it deletes the
public key, the replay set and the spool and restores the rule, and the helper deletes the private
key. Deleting the desktop app without removing the component is not a revocation: the plug-in, the
rule, the public key and the private key all stay, and any copy of the signed helper (the deleted
app's, until the Trash is emptied, or an older version) can still sign tickets once it reads a start
check. The user guide says to remove the component first and gives the commands that remove it by
hand, and Open question 11 asks whether more is needed.

### 9. How the plug-in knows the unlock belongs to an active, authorized turn

The plug-in runs as root in the authorization host and cannot see the gateway, so it proves one
thing: the helper signed this ticket for this user within the last 10 s, and nobody has used it.
The chain of checks is:

1. **The gateway** starts an unlock only on its dispatch path, for a call that passed every
   condition in section 3, and lets a call use an open window only on the same conditions.
2. **The helper** signs only in serving mode, on its parent's pipe, only after its own cover is up
   on every display and its input watch is armed, and only once per request id.
3. **The plug-in** allows only a ticket whose signature, age, `not_after`, nonce and uid check out,
   under the one public key the installer read from the helper.

The ticket carries the SEL audit id and the session digest. Each allowed unlock is appended to the
plug-in's record in its root-owned folder (time, audit id, session digest, a hash of the nonce) and
to the unified log (subsystem `dev.kiro.crew.unlock`). The gateway reads the record at every relock
and at start, and matches each entry to an `unlocked` SEL row. An entry with no matching row is an
unlock the gateway did not start: the gateway sets the pause, writes an `unlock_unmatched` row and
notifies the owner. That does not prevent such an unlock, which is the residual in Goal 5; it makes
it visible and stops the gateway's own automatic unlock until the owner unlocks by hand. The
plug-in holds no state about turns: a ticket is the whole permission, and it lasts 10 s, so a
ticket written for one turn cannot be kept for a later one.

### 10. Installing and removing the component

- **Setup.** With the switch off, Settings shows **Set up**. Settings opens a signed, notarized
  installer package that ships inside the desktop app from the Phase 3 release on. macOS Installer
  asks for an administrator password.
- **The installer** refuses unless `system.login.screensaver` is the rule that macOS ships for the
  running release (P3 records it), so a rule an admin or another vendor wrote is never replaced, and
  refuses a data home whose path holds a symbolic link (section 8). It reads the public key from the
  verified helper in export mode, records the data home and the console user, saves the original
  rule, copies the plug-in bundle to `/Library/Security/SecurityAgentPlugins`, writes the
  two-sub-rule rule from section 4, and writes the public key to the root-owned folder.
- **Status without root.** The gateway reads the installed rule, the public key and the recorded data
  home, and setup reports one of: not installed; installed and active; installed for another data
  home; installed but the rule changed (a macOS update or an admin), with **Set up again**; key
  missing. Whether a standard user can read the rule is part of P3.
- **The switch** can be turned on only when setup reads "installed and active".
- **Removal.** Settings shows **Remove**, which runs the uninstaller with an administrator password:
  it restores the saved rule byte for byte and removes the bundle, the public key, the record, the
  replay set and the spool. The helper deletes its key, and the keystone key is set to false.
- **Where the artifacts live and who signs them.** `validate_layout()` refuses a nested bundle under
  `Contents/Resources`, anything under `Contents/PlugIns` and a bare executable directly under
  `Contents/Frameworks`, so neither the helper nor the plug-in bundle has a place in the app today;
  the installer package needs a Developer ID Installer identity, `productsign` and its own
  notarization, and the signing service runs on ubuntu. P12 settles the layout and whether the
  signing service can sign an installer package, and Phase 2 changes the runbook to match.
- **The cost to the owner.** If P4 confirms that a rule taking a third-party mechanism loses the
  Touch ID and Apple Watch unlock at the lock screen, Settings says so before the installer opens,
  and the owner unlocks with a password while the component is installed. Whether that cost is
  acceptable is Open question 3.

### 11. The audit trail

Every unlock step the gateway takes is a SEL `log_tool_invocation` row with its own `tool_kind`,
`computer_use_unlock`, so "when did Kiro Crew unlock my Mac, and why did it lock again?" is one
filter over the log, as `computer_use_pointer` is for the real pointer. Outcomes: `unlocked`,
`relocked` with its cause (`turn_end`, `end_turn`, `idle`, `max_window`, `local_input`,
`display_change`, `device`, `helper_exit`, `gateway_stop`, `switch_off`, `policy`), `unlock_refused`
with the failed condition from section 3, `unlock_failed`, `relock_failed`, `unlock_unmatched`,
`paused` and `pause_cleared`. A row about one call or one lease carries that session's key. A row
about the whole window (a relock, a pause) carries the key of the session that opened the window,
and lists the keys of every lease open at that moment in `resources`. Phase 1's locked-screen
refusal is not one of these: it is an ordinary `computer_use` refusal row.

## Migration plan

Four phases. Each waits for the open questions marked as blocking it and for the Phase 0 answers it
names, can ship or be dropped on its own, and updates the spec
([computer-use](../system-specs/modules/computer-use.md)) and the user guide
(`src/kiro_crew/docs/computer-use.md`) where it changes what they say.

### Phase 0: the probe

Run by a person on a test Mac, with its owner's OK for each step, because several steps change the
Mac's security state (the authorization database, `/Library`, a lock). Never on an owner's daily
Mac, never from an agent. The probe's code is throwaway and is not merged. One docs-only pull
request records the result as a dated amendment to this RFC, one verdict per question, with the raw
readings in that pull request's description; the spec changes only when code ships. Releases are the
current macOS and the oldest one the desktop app supports (its `LSMinimumSystemVersion`). P3 comes
first: a negative P3 ends the probe for Phases 2 and 3.

| Id | Question | Verdict needed for |
|---|---|---|
| P1 | Which call reads locked or unlocked for this session from a user process, and how fast it changes after a lock and an unlock | Phases 1 and 3 |
| P2 | What each of the 11 tools does on a locked Mac today, per route (`accessibility`, `app_post`, `global`, `sky_click`, keys, `set_value`, scroll, capture, launch); again under a cover on an unlocked Mac; and how long another app keeps activation before the helper takes it back | Phase 1's refusal set; sections 6 and 7 |
| P3 | The `system.login.screensaver` rule macOS ships; whether a standard user can read it; a rule shape that grants when either a sub-rule holding one third-party mechanism or the stock sub-rule grants; and that with that rule the stock unlock still runs when the mechanism denies, crashes, hangs, or reads a slow or missing spool file | Phases 2 and 3: without a shape both drop out |
| P4 | Whether Touch ID and Apple Watch still unlock the lock screen with that rule in place | Phase 2, through Open question 3 |
| P5 | What starts the evaluation of that right with nobody at the keyboard, on public interfaces, without a synthetic key event | Phases 2 and 3: without an answer both drop out |
| P6 | That no frame of the desktop is composited between the unlock and the cover, read with an external capture device on the display output, because a capture on the Mac cannot see what the lock screen hides | Phase 3 |
| P7 | Which call locks the session at once from a user process, how long it takes, how the helper confirms it, whether the gateway can make it without the helper, and how long a helper's death leaves the desktop uncovered before the gateway's relock; a private call needs a maintainer's OK and the quarantine `sky_click` has (`macos_skylight.py`) | Phases 2 and 3: without an answer both drop out |
| P8 | Whether `CGEventPostToPid` events, accessibility writes and the P5 trigger leave the HID idle counters alone, and whether display and device changes can be observed from the helper | Section 6; shared with row F of the background-operation RFC |
| P9 | That the owner can still unlock by hand with the plug-in bundle deleted and the rule left in place | Phase 2's install safety |
| P10 | Whether a macOS update resets the rule, and how device management (a configuration profile, Platform SSO) interacts with it | Section 10's status check |
| P11 | That the privileged plug-in host can open the spool file under the recorded data home with `O_NOFOLLOW_ANY` and check it on the descriptor, and that a Secure Enclave key with "after first unlock" signs while the screen is locked | Sections 4 and 8 |
| P12 | Where the helper and the plug-in bundle can sit in the app given `validate_layout()`; whether the signing service can sign and notarize an installer package; which entitlements and any provisioning profile the helper needs for its keychain access group under Developer ID | Phase 2's signing |
| P13 | For each surface (dashboard, cron, sub-agent, channel, task runner, webhook, workflow), whether its Computer Use calls arrive with a peer-verified `X-Session-Key` equal to the body key, read with a log line on a dev gateway; this one changes no security state and needs no test Mac | Section 3, condition 3; Phase 3 |

### Phase 1: say that the Mac is locked

Waits for P1 and P2, and for this document `accepted` on main or a maintainer's
`/ai-review override first-principles` on the Phase 1 pull request (Open question 10). Section 1. No
new key, no governance change.

Exit:

- unit tests over a fake lock read: locked, unlocked and unknown, and unknown behaves like base; a
  tool in the refusal set answers `REFUSAL_SCREEN_LOCKED` with a refusal SEL row, and the shipped fake
  backend records no call before it; a tool outside the set and `computer_end_turn` run as on base;
  a route refusal at step 3d leaves the same tool's other routes as on base;
- on an unlocked Mac, and with an unknown read, the dispatch makes the same backend calls as base for
  the same request, compared on the fake backend's call log;
- the notification: one for the first refusal of a locked spell, none for the second, and one again
  after the read has said unlocked;
- `WindowsBackend.session_refusal` with a tool name answers as it does without one;
- on the test Mac, base then head through an isolated gateway's `/api/computer-use/invoke`: every
  tool in the refusal set refuses on a locked Mac, every tool outside it behaves as on base, and
  `kirocrew computer doctor` names the locked session.

### Phase 2: the component, built and signed, not shipped

Waits for this document `accepted` on main, for Open question 3, and for P3, P4, P5, P7, P9, P11 and
P12. The helper, the plug-in, the installer and the uninstaller, built and signed by a release-lane
job whose artifacts are kept for testing and are not put into the desktop app, so no owner can
install them before Phase 3's ruling.

Exit:

- the job signs the helper and the plug-in, and signs and notarizes the installer package, and
  `docs/build/signing-runbook.md` describes the layout and the new steps;
- the plug-in's tests reject a bad signature, a ticket older than 10 s, one past `not_after`, a
  reused nonce, another uid, a malformed file, a file over 4 KiB, a symbolic link anywhere in the
  path, a file with another owner, mode or link count, and a read past 200 ms, and allow exactly one
  good ticket; the plug-in never writes outside its root-owned folder;
- on the test Mac the installer refuses a changed `system.login.screensaver` and a symlinked data
  home, takes its public key only from the verified helper in export mode, and after install then
  removal the rule reads back byte for byte as before;
- P3's fallback cases and P9 repeated on the installed build: with the plug-in crashing, hanging,
  given a slow or missing spool file, or deleted with the rule left, the owner unlocks by hand;
- a test-only launcher starts the helper in serving mode with a pipe, as the gateway will: the helper
  refuses without the start check, from inside the agent sandbox, and for another data home; it
  exits when the pipe closes; its cover appears on every display, and on a display added while it
  is up; in export mode it prints a public key and signs nothing.

### Phase 3: the switch, the row and the unlock

Waits for this document `accepted` on main with Open questions 1, 2, 6, 7 and 13 answered, Phase 2
on main, and P6, P7, P8, P10 and P13. Sections 2 to 11, plus the AGENTS.md, governance,
security-model and spec edits named in section 2, the "made by hand" mark on cron jobs (section 3,
condition 5), and the installer in the desktop app.

Exit, as tests:

- `GET` reads `unlock_for_computer_use` off by default; `PUT` writes it to the keystone only; a
  non-boolean is refused; an app token cannot turn it on; a `config.json` value does not turn it on;
- with any of the three rows pinned off, `GET` reports it locked and off, `PUT` of `true` is
  `409 locked_by_policy` and writes nothing, `PUT` of `false` saves, and no unlock starts; the LTS
  baseline keeps it off;
- over a fake helper and a fake lock read, each of these opens a window on a locked Mac: an owner's
  dashboard turn, a cron job the owner made by hand, and a sub-agent of an owner's turn;
- with the Mac locked (for a tool in the refusal set) and again with a window open for another
  session (for every tool), each of these refuses with `REFUSAL_SCREEN_LOCKED`, the failed condition
  and an `unlock_refused` row, and none starts an unlock or takes a lease: the CLI path, a second
  gateway, an `unresolved:` key, an unverified key, a body key that differs from the header, a
  session whose turn is not live, a teammate's turn, a channel turn another member started, a cron
  job an agent created or changed, an app's cron job, an imported job, a webhook, a workflow and a
  task runner turn, a paused Mac, a missing component, a component set up for another data home and
  the sandbox off; `computer_end_turn` never starts one;
- a lease ends on each cause in section 5, the window closes when the last lease ends, a second
  session's lease keeps it open when the first ends, and every window-wide cause closes it at once,
  each with its `relocked` row;
- on `relock_failed` the window's display hold is released and the marker stays open;
- the pause survives a gateway restart, a Mac found unlocked at start does not clear it, and an
  observed locked-to-unlocked change with no window open does;
- an entry in the plug-in's record with no `unlocked` row sets the pause and writes
  `unlock_unmatched`;
- `global` and `sky_click` refuse while a window is open, and the helper's windows are refused as a
  target.

Exit, on the test Mac, with the owner's OK and an external capture on the display: a cron job the
owner made by hand runs on a locked Mac, opens TextEdit by element and types into it; the capture
shows only the lock screen and the cover; the Mac locks when the turn ends; during a second run, a
key press on the Mac's keyboard locks it, with the lock confirmed within 1 s of the key press, and
pauses and notifies; `kirocrew computer call` from a shell during a window refuses; a manual unlock
clears the pause; the SEL shows each row.

**Undo.** Each phase reverts on its own. Reverting Phase 3 before it ships in a release leaves
nothing on any owner's Mac. Once a release has shipped the installer, the component on owners' Macs
is a one-way door for that code: a revert must keep the uninstaller in the app, and keep the setup
state that offers **Remove** for an installed component, for at least as long as releases with the
installer are supported, and the user guide's manual removal steps stay.

## Backward compatibility

- **Phase 1.** On a locked Mac, a call in the refusal set gets a named refusal instead of whatever
  that verb does today, and the set holds only what P2 shows failing, so nothing that works on a
  locked Mac is taken away. On an unlocked Mac, and whenever the lock read is unknown, nothing
  changes. `ComputerUseBackend.session_refusal` gains an optional argument, which takes nothing away.
  Readers at `5a105371ba`:
  - `computer_use/tools.py:_dispatch` (step 1b) -- every entry (chat, cron, sub-agent, app, CLI) --
    passes the tool name; a backend that ignores it answers as before.
  - `computer_use/service.py:ComputerUseService.session_refusal` -- every entry -- passes the
    argument through.
  - `computer_use/windows_driver.py:WindowsBackend.session_refusal` -- every entry on Windows --
    accepts and ignores it; a Phase 1 test pins that its answer does not change.
- **Phase 2.** Nothing ships to owners, so no behaviour changes.
- **Phase 3.** Adds a keystone key read only as a strict `true`, a `GET`/`PUT` field and its lock
  field, a governance scope, a `409` that applies only when one of the three rows is pinned off, a
  `dispatch_tool` keyword that defaults to `False` (so the CLI, tests and any other caller keep
  today's behaviour unless a window is open), two data-home leaves with their sandbox dispositions,
  a field on cron jobs that only the owner's Schedule page writes, a Settings switch, catalog
  strings, the installer and doc text. While a window is open, a Computer Use dispatch in a process
  other than the gateway refuses; that is new, and it only applies while the Mac would otherwise be
  locked. On the scope: a policy naming `capabilities.unlock_for_computer_use` is unknown to a
  gateway that predates Phase 3, so section 2's rollout order applies; the APPEND-ONLY note in
  `catalog.py` says a profile naming an unregistered `capabilities.*` child is skipped when it says
  `enabled: true` and fails closed when it says `enabled: false`. No document that does not name the
  row changes meaning. The two leaves have to join both pins AGENTS.md describes: the dispositions
  in `test_sandbox_governance_mask.py` and the crew-home half of `security.sensitive_home_dirs()`
  (`security/paths.py`). The AGENTS.md rule changes from two rows to three, and
  `capabilities.keep_screen_awake` gains the unlock in its meaning (section 2). Removes nothing: no
  path, key, record or validator is taken away.
- **The owner's Mac.** Installing the component replaces `system.login.screensaver` and, if P4
  confirms it, the lock screen loses the Touch ID and Apple Watch unlock while it is installed.
  Removal restores the saved rule. Once shipped, the component is a one-way door for the code that
  removes it (Phase 3's Undo).
- **Remote Computer Use.** Unchanged; see Non-goals.

## Security considerations

### What a locked screen protects, and what changes

A locked screen does three things: it hides what is on the displays, it refuses local input until
someone authenticates, and it tells apps the session is locked. This design keeps the first two
for the whole unlock window, with the activation gap of section 6 as the exception: the cover hides
every display, and the first local input locks the Mac again. It gives up the third: apps and
system services see the session as unlocked for the window and behave as they would for the owner,
behind the cover. Phase 0 records what it observes of that, and the list cannot be complete.
Outside an unlock window nothing changes.

It also changes who can reach the owner's apps while the owner is away. Today a locked Mac stops
every turn at the first desktop step, whoever started it. With the switch on, a turn the owner
started, or a cron job the owner made by hand, gets through. Section 3, condition 5, keeps every
other starter out.

### Threat model

- **Someone who can start a turn from outside.** A channel message, a webhook, a workflow, a Shared
  Crew teammate. Each can start a turn that calls Computer Use, and the spec says those surfaces
  drive the desktop. Section 3, condition 5, refuses an unlock, and the use of an open window, for
  every turn the owner did not start and every cron job the owner did not make by hand, so none of
  them can make a locked Mac unlock. What remains is content: a turn the owner started can read a
  message or a page someone else wrote, which is the next item.
- **A prompt-injected agent.** It holds Computer Use in a turn the owner started. On an unlocked Mac
  it can already drive every app the owner can (spec, "The keystone is the whole security
  boundary"). With the switch on, it gains the same on a locked Mac, behind the cover. It cannot
  start an unlock outside the dispatch path, because no route, tool or CLI verb mints one; cannot use
  an open window from a shell's `kirocrew computer call`, because a dispatch outside the gateway
  refuses while the marker is open; cannot schedule a later unlock, because a job it creates or
  changes loses the "made by hand" mark; cannot turn the switch on or clear the pause, because the
  keystone and the state file are read-only to it and Kiro Crew's own window is refused as a target;
  cannot reach the cover, which is refused as a target, or click through it, because `global`
  refuses while a window is open; and cannot touch the authorization database without an
  administrator password. It can keep a window open for as long as its turn keeps calling, up to the
  maximum window, and then open a new one; that is the feature, bounded by the turn.
  - **It can leave the sandbox through the desktop.** The spec already records that typing into a
    terminal window reaches a shell without passing the command deny floor. During a window, as on
    a Mac the owner left unlocked, the agent can type into Terminal and run code as the owner outside
    any sandbox, and plant something that stays (a login item, a launch agent). That code is then a
    process of the owner outside the agent sandbox, the residual in the "Another local process"
    item below, and can later obtain a covered unlock without a turn. The sandbox dispositions
    (`READONLY` for the keystone and the state file, `HIDDEN` for the start check) hold only against
    code that stays in the sandbox; against code an agent runs through the desktop they hold
    nothing. The plug-in's record (section 9) is what catches such an unlock afterwards.
  - **Session identity is only as strong as `sel_hmac.key`.** Condition 3 asks for a kernel-verified
    key whose header matches the body. The session-pid sidecars that check relies on are MAC'd with
    a key derived from `sel_hmac.key` (`session_pid_sig`), which `_CREW_SANDBOX_VISIBLE_LEAVES`
    keeps readable in the sandbox and which AGENTS.md records as having no OS fence; its reads are
    refused only by the tool gate, which a program's own `open()` does not pass through. So an agent
    can present another live session's identity. Condition 5 then judges that other session's turn,
    so borrowing gets the agent only what an owner turn already gives it.
  - **The shell plane.** While a window is open, `osascript` and the like reach the unlocked desktop
    too, which widens the spec's "The shell plane is a separate plane" residual from the times the
    owner leaves the Mac unlocked to the unlock windows as well.
- **A person at the Mac while it is unlocked.** They see the cover on every display. Their first key,
  click, trackpad touch, display change or new device locks the Mac, and the input lands on the
  cover, not on an app, except in the gap after another app takes activation (section 6). A person
  who wakes the lock screen while a ticket is live sets off the unlock at most, and their input then
  relocks it (section 4). Residuals: the activation gap, the time between the input and the lock
  (Phase 3's exit bounds it at 1 s), a helper that dies with the Mac unlocked, whose cover dies with
  it until the gateway relocks (P7 measures the gap), and a helper and gateway that die together,
  which leaves the Mac unlocked and uncovered until the system's own idle lock, whose delay the owner
  or device management set. Physical attacks on the hardware are out of scope, as they are for a Mac
  the owner left unlocked.
- **Theft of the stored secret.** The private key never leaves the Secure Enclave, so a disk image,
  a backup, a copied keychain file or iCloud Keychain holds nothing that signs a ticket. The public
  key is public, and the installer takes it only from the verified helper, so swapping a file before
  installation installs nothing. A ticket is single-use through the plug-in's replay set and expires
  in 10 s. Nothing here stores the password, so nothing here can leak it.
- **Theft of the Mac.** A Mac stolen after a restart or a shutdown boots into the login window, which
  this design never touches. A Mac stolen while powered on and locked stays signed in, the gateway
  keeps running, and an owner's cron job can still open a covered window in the thief's hands; the
  cover, the input watch and the relock apply, and the thief's first input locks it and pauses
  automatic unlock.
- **Another local process.** A process inside the agent sandbox cannot read the `HIDDEN` leaf, so a
  helper it starts in serving mode refuses, and it cannot write the keystone, the state file or
  `/Library`. Another account on the Mac cannot use the owner's keychain or spool, and the plug-in
  checks the ticket's uid against the recorded user. A symbolic link or a swapped file in the spool
  path gets the plug-in nothing: it follows no link, checks the file on its descriptor, and writes
  nothing there. A process of the owner outside any sandbox (other software the owner runs, malware
  running as the owner, code an agent ran through the desktop, or the agent with the sandbox `off`)
  can start the helper, read its start check and obtain an unlock without a turn. It still gets the
  helper's cover, its activation guard and its timers, because the helper is the only signer
  (section 8) and it covers first, and it cannot change the helper without breaking the code
  signature the keychain checks. The plug-in's record shows the unlock, and the gateway reports it.
  This is the main residual and Open question 13. It is the posture the spec already states ("This
  is a single-user-machine posture"): such a process can already read `.local_secret` and drive the
  invoke route. The sandbox `off` case is Open question 6.
- **An admin who must be able to forbid it.** Pinning `capabilities.unlock_for_computer_use`,
  `capabilities.keep_screen_awake` or `capabilities.computer_use` off stops Kiro Crew from ever
  writing a ticket, refuses turning the switch on with `409 locked_by_policy`, and shows the switch
  locked; the LTS baseline is off. A policy that does not name the row permits it (section 2). An
  installed plug-in then denies every unlock the gateway does not ask for, and the stock sub-rule
  runs, except for the helper residual above. The row does not uninstall the plug-in; on the machine
  itself the admin owns the authorization database and `/Library`, and the installer never replaces
  a rule it did not ship.

### Recorded residuals

Each one goes into the spec's "A locked Mac" subsection when Phase 3 lands. None is declared safe.

- Apps and services see the session as unlocked during a window.
- The activation gap, the gap between local input and the lock, the gap between a helper's death
  and the lock, and a helper and gateway that die together, which falls back to the system's idle
  lock.
- A process of the owner outside the agent sandbox, code an agent ran through the desktop included,
  can obtain a covered unlock without a turn; the plug-in's record makes it visible afterwards.
- Session identity on the invoke route rests on `sel_hmac.key`, which the sandbox can read.
- The shell plane reaches the desktop during a window.
- A Mac stolen while powered on and locked can still open a covered window for an owner's cron job.
- A person who wakes the lock screen while a ticket is live can set off the unlock, and then relocks
  it with their input.
- Deleting the desktop app without removing the component leaves it able to unlock with a copy of
  the signed helper (section 8).
- With the component installed, the lock screen may lose Touch ID and Apple Watch (P4).
- A macOS update or an admin may change the rule, and setup then reports the feature inactive until
  the owner sets it up again (P10).

## Alternatives considered

- **Do nothing and document it.** The spec and the guide would say that a locked Mac stops Computer
  Use. Taken as Phase 1, with the refusal that makes the cause visible. Rejected as the whole answer,
  because the root need in #51618 stays unmet: unattended work stops at the first desktop step.
- **`keep_screen_awake` plus a full-screen cover, never locking.** While the switch is on, hold the
  display around the clock, show a cover whenever the owner is idle, and lock on local input. No
  component, no secret. Rejected: the Mac would never lock by idle while Kiro Crew runs, which
  defeats a managed idle lock all the time instead of for one turn; a crash of the cover leaves an
  unlocked desktop with no lock behind it; and it turns the per-run lease that #49818 built on
  purpose into a permanent one. A policy that pins `capabilities.keep_screen_awake` off would forbid
  it anyway.
- **An authorization plug-in that stores the owner's password** and hands it to the stock
  authentication step, the usual shape of a third-party login plug-in. Rejected: it keeps a reusable
  secret, the account password, which also opens the login keychain and, for an administrator,
  `sudo`, and which has to sit where the root plug-in host can read it at the lock screen. A theft
  lasts until the owner changes the password.
- **An authorization plug-in that checks a single-use ticket signed in the Secure Enclave.** Chosen
  (Design, sections 4 and 8): the same macOS mechanism as the prior art, with nothing reusable
  stored.
- **Ask the owner to unlock, at the Mac or from their phone.** Kiro Crew refuses, notifies the owner,
  and the owner unlocks by hand or through macOS Screen Sharing from another device. No component,
  no secret, no row. Taken as Phase 1's notification. Rejected as the whole answer: the turn waits
  for a person, which is the problem the issue names, and an unlock through Screen Sharing leaves the
  Mac unlocked, with nothing covering its displays, until the owner locks it again.
- **Type the password into the lock screen with synthetic keys.** Stores the password, sends input
  the watch would have to ignore, and the lock screen may refuse posted events. Rejected.
- **A private call that dismisses the lock.** No admin step and no component, but no contract, and
  any macOS update can break or remove it. Apple's supported way into the unlock is the plug-in.
  Rejected. The relock may still need a private call if P7 finds no public one; that needs a
  maintainer's OK and the quarantine `sky_click` has (`macos_skylight.py`).
- **Turn off "require password" during a turn.** Changes a system setting the owner or device
  management chose, needs administrator rights each time, and a crash leaves the Mac with no lock.
  Rejected.
- **An agent-only session or display** (a second account, a virtual display). The owner's signed-in
  apps live in the owner's session, which is the target. Deferred to its own RFC on a maintainer
  request, as [rfc-computer-use-background-operation](rfc-computer-use-background-operation.md)
  deferred an agent-only screen.
- **Drive apps on another machine** ([rfc-remote-computer-use](rfc-remote-computer-use.md)). Useful,
  but it moves the target off the owner's Mac. Not this RFC.

## Open questions

Acceptance settles each proposed answer unless the maintainer says otherwise. Answers marked
"decided by the author" are choices this document made where nothing else decides them.

1. **A third on/off row** (blocks Phase 3). Proposed: `capabilities.unlock_for_computer_use`, its own
   row, with `capability_default=True` like the other two, for the admin who allows the hold and
   forbids the unlock (section 2). Two alternatives: no new row, the unlock governed by
   `capabilities.keep_screen_awake` alone and AGENTS.md kept at two rows, so that admin has to forbid
   both; or a default-closed row (`capability_default=False`), so a managed fleet whose policy
   predates this RFC forbids the unlock until its admin turns it on. Whether a default-closed row
   also closes the feature on an `oss` build with no policy at all is something the Phase 3 pull
   request would have to establish; if it does, an owner without a policy could not use the feature,
   which is why the proposal keeps the default open.
2. **Widening `capabilities.keep_screen_awake`** (blocks Phase 3). Proposed: yes, ANDed into the
   unlock, so that pinning the hold off means Kiro Crew never weakens the screen lock. This changes
   the row's meaning in AGENTS.md from "the screen hold alone", and the ruling covers that too.
3. **The Touch ID and Apple Watch cost** (blocks Phase 2, if P4 confirms it). Proposed: acceptable
   when Settings states it before the installer opens and the guide says how to remove the
   component. If not, Phases 2 and 3 drop out with P4's evidence in this RFC.
4. **The timers** (decided by the author): the ticket lives 10 s, an unlock waits 15 s, a lease
   ends after 60 s with no call from its session, a window closes after 900 s in all, the relock is
   confirmed within 5 s and within 1 s of local input, the plug-in reads within 200 ms, local input
   is read at least every 100 ms, and the turn check runs every second with a 1 s bound. Changing
   one is an amendment with its reason.
5. **Which tools open a window** (blocks Phase 3). Proposed: only the tools in Phase 1's refusal
   set, the ones P2 shows failing on a locked Mac. A tool that works locked, a read such as
   `computer_list_apps` perhaps, runs without unlocking, so the Mac is unlocked only when a call needs
   it. The other answer, every tool but `computer_end_turn`, is one rule with no table to keep, at
   the cost of more unlocked time.
6. **The agent sandbox `off`** (blocks Phase 3). Proposed: no ticket while the sandbox is `off`,
   because the `HIDDEN` start check is then no fence, and Settings says why the switch is unavailable.
7. **Which turns count as the owner's** (blocks Phase 3). Proposed: section 3, condition 5. A turn
   whose initiator passes `is_owner_principal`; a cron job the owner made by hand, which needs the
   new mark because no `created_by` value proves it today; a sub-agent whose root turn qualifies.
   Everything else refuses, `AUTOMATION_PRINCIPAL` without the mark included. A dashboard turn the
   owner starts from their phone counts, because the owner started it. Whether the owner's own
   messages on a channel count depends on whether that channel records the owner as the initiator;
   the Phase 3 pull request names the exact reads, and a surface it cannot prove refuses.
8. **Distribution** (decided by the author): the macOS desktop app only, because the helper and the
   plug-in are signed artifacts of its release lane. A pip or source install shows the switch as
   unavailable and names the desktop app.
9. **The notification** (decided by the author): a dashboard notification only, once per locked
   spell for a locked-screen refusal, once per relock on local input, and once per unmatched unlock.
   A channel message is a later change.
10. **Phase 1 before the rest.** `draft` is not a decision, and Phase 1 changes a backend contract
    and adds a notification, so the First Principles lane can hold it. Proposed: the maintainer
    accepts section 1 and Phase 1 on their own, recorded in this document, or records a
    `/ai-review override first-principles` on the Phase 1 pull request. Phase 1 refuses only what
    does not work, so it does not wait for the rest.
11. **Revocation when the app is deleted** (decided by the author, open to a better answer). Proposed:
    removal is the revocation, the guide says to remove the component before deleting the app, the
    plug-in's record shows any later unlock, and the residual is recorded. Two stronger answers were
    not taken: an expiry on the installed public key, which would ask the owner for an administrator
    password again on a schedule, and a check in the helper that it runs from the installed app
    bundle, which a copied bundle passes.
12. **The surface list before acceptance.** Section 3 does not yet list which surfaces arrive
    peer-verified, because that is a reading of a running gateway (P13), not something the code shows
    in one place: `_verify_unix_peer` proceeds unverified whenever a caller's tenancy is unknown,
    and which surfaces hit that branch depends on how each one starts its shim. Proposed: P13
    produces the list in Phase 0, and a surface that does not arrive verified cannot unlock until a
    later change makes it.
13. **Accepting the helper residual** (blocks Phase 3). A process of the owner outside the agent
    sandbox can run the signed helper and obtain a covered, input-guarded, time-bounded unlock with
    no turn, and an agent can become such a process by typing into a terminal during a window.
    Nothing in user space can tell the gateway's helper from that one, because the gateway runs on an
    interpreter any script can run. Proposed: accept it, with the plug-in's record and the gateway's
    report as the detection, because the same process can already read `.local_secret` and drive
    the invoke route. If the maintainer does not accept it, Phases 2 and 3 stop here, and a design
    that could close it (a signed native process that owns the whole dispatch, not only the key)
    needs its own RFC.
