---
title: Computer Use on a locked Mac (a per-tool lock refusal, then an owner opt-in that unlocks the session under a cover for one turn)
summary: "Phase 1's dispatch seam (`session_refusal_for_tool` beside `session_refusal_for_call`, `session_macos.LockCheck`, [#57107](https://github.com/kirodotdev/KiroCrew/pull/57107)) and its note to the owner ([#57153](https://github.com/kirodotdev/KiroCrew/pull/57153)) are built with an empty refusal set, so no call is refused and no note is sent yet; nothing else is built. Answers [#51618](https://github.com/kirodotdev/KiroCrew/issues/51618) (`tier:T3`, parked); acceptance of Phase 1 on its own, and for Phases 2 and 3 a governance ruling on a third on/off row, requested from a maintainer. Verified at `7eba187a2e`: macOS already reads the lock (`session_macos.screen_locked()`) and names it for an empty window read (`snapshot_macos._no_window`) and in the live view (`live_capture_macos.live_frame`), but no tool call is refused on it; `MacOSBackend.session_refusal` refuses only a process the window server gives no session, and `tools._dispatch` step 1b calls `session_refusal_for_call`, which takes no tool name. Proposes Phase 1, a per-tool lock refusal at step 1b through `session_refusal_for_tool` beside `session_refusal_for_call` and the existing reader, for the tools a probe shows failing; then an owner switch `unlock_for_computer_use` (off), ANDed with a new `capabilities.unlock_for_computer_use` row, `capabilities.keep_screen_awake` and `capabilities.computer_use` (all off in LTS), that unlocks a locked Mac only for an attested call whose live turn the owner or the owner's hand-made cron job started, through an authorization plug-in and a single-use ticket a signed helper signs with a Secure Enclave key after covering every display, relocking at the last lease and at once on local input. A Phase 0 probe on a test Mac gates the mechanism."
status: draft
author: inariku
created: 2026-12-12
last-audited: 2026-12-22
audited-at: 7eba187a2e
doc-pr: 51661
implementation-prs: [57107, 57153]
tracking-issues: [51618]
supersedes: []
superseded-by: []
---

# RFC: Computer Use on a locked Mac

**Status:** `draft`. Phase 1's dispatch seam and its note to the owner are built with an empty
refusal set, so no call is refused and no note is sent yet; nothing else is built. Current state was measured before Phase 1, against main `7eba187a2e`. It answers
[#51618](https://github.com/kirodotdev/KiroCrew/issues/51618) (`tier:T3`, parked). Maintainer
bolichen97's triage there calls it a design change and names three points a design must answer: an
unattended unlock changes what a locked screen protects, an unlock secret would be kept on the Mac,
and Computer Use is governed by two on/off rows only.

**Two decisions, which can be taken apart.** Phase 1 (section 1) needs no new key and no governance
change, and can be accepted on its own (Open question 9). Phases 2 and 3 need a ruling on a third
on/off row and an explicit acceptance of one residual: a process of the owner outside the agent
sandbox, including code an agent typed into Terminal during an unlock, can obtain a covered unlock
without a turn. That is detected afterwards, not prevented (Open question 11).

## Summary

Kiro Crew starts turns while its owner is away: a cron job, a channel message, a sub-agent. On macOS
such a turn cannot reach desktop apps once the screen has locked. Main already reads the lock
(`session_macos.screen_locked()`) and names it for an empty window read (`snapshot_macos._no_window`)
and in the live view (`live_capture_macos.live_frame`), but refuses no tool call on it, and what each
verb does on a locked Mac is not measured. **Keep the screen awake while Computer Use runs** only holds off a lock during
a run already going.

1. **Phase 1, refuse per tool.** At dispatch step 1b, a tool that P2 shows failing on a locked Mac is
   refused with one sentence naming the lock, before anything is sent, using the existing reader.
   The owner gets one notification per locked spell. Tools that work locked keep working.
2. **Phases 2 and 3, an owner opt-in.** A keystone switch `unlock_for_computer_use` (off), ANDed with
   a new row `capabilities.unlock_for_computer_use`, `capabilities.keep_screen_awake` and
   `capabilities.computer_use`; all three are off in the LTS baseline.
3. **One mechanism.** The owner installs (administrator password) an Apple authorization plug-in for
   `system.login.screensaver` and a signed helper that covers every display, then signs a single-use
   10 s ticket with a Secure Enclave key. The gateway asks only for an attested call whose live turn
   the owner (or the owner's hand-made cron job) started. The Mac relocks when the last lease ends,
   after 900 s, and at once on local input, which pauses automatic unlock. No password is stored.

A Phase 0 probe on a test Mac comes first; Phases 2 and 3 drop out if it shows the mechanism cannot be
built on public interfaces. Prior art: the ChatGPT desktop app's macOS "Locked use" has the same shape
([Computer Use](https://learn.chatgpt.com/docs/computer-use), read 2026-12-12). A *window* is the time
between an unlock this design starts and its relock; a *lease* is one session's claim on it; the
*cover* is a helper-owned window above everything on every display.

## Motivation

### Current state

Paths are under `src/kiro_crew/` unless they start with `docs/`, `test/` or `AGENTS.md`.

- **The lock read exists.** `macos_ffi_window.session_screen_locked()` reads `CGSSessionScreenIsLocked`
  from `CGSessionCopyCurrentDictionary` (bound in `computer_use/macos_ffi_bind.py`), and
  `session_macos.screen_locked()` counts only a definite yes and never raises. Its readers are
  `snapshot_macos._no_window` (names the lock, `SCREEN_LOCKED_TEXT`, when a window read is empty) and
  `live_capture_macos.live_frame` (refuses a frame with `screen_locked`). The spec ("The macOS desktop
  session") says no verb refuses while the screen is locked until a base run shows a verb's input lost
  or misdirected there. That run is P2.
- **The dispatch seam.** `tools._dispatch` step 1b calls `ComputerUseService.session_refusal_for_call`,
  which returns the private desktop's offer or `backend.session_refusal_for_call()`. The default
  returns `session_refusal()`; `LinuxBackend` overrides it to start the private desktop.
  `MacOSBackend.session_refusal` refuses every tool only when the window server gives this process no
  session (`session_macos.dispatch_cause`, for example a gateway over SSH). None takes a tool name.
- **Elsewhere.** Windows names a locked session in its input refusals, never at the chokepoint
  (`windows_desktop.input_desktop_reachable`). The screen hold (`display_awake.DisplayAwakeHold`,
  `LEASE_SECS` 300 s, `caffeinate -d` through `power.SleepInhibitor`) cannot undo a lock. The spec's
  "What no longer refuses" lets cron, sub-agent, task runner, webhook, workflow and channel sessions
  drive the desktop.
- **Input routes.** Keys and `app_post` clicks use `CGEventPostToPid`; `global` alone posts to
  `kCGHIDEventTap` (`macos_ffi.post_mouse_global`). A launch runs `/usr/bin/open -g -a`
  (`launch_macos.spawn_detached`). `policy.check_app` refuses bundle ids under `dev.kiro.crew`
  (`CATEGORY_KIROCREW_SELF`). `kirocrew computer call` runs `tools.dispatch_tool` in the CLI's own
  process with no `attested` (`computer_use/cli.py`).
- **Caller identity.** `api_computer_use_invoke` refuses a body key that differs from `X-Session-Key`
  (403 `session_key_mismatch`) and passes `attested` (header present and `request["peer_verified"]`
  from `token_auth_callers._verify_unix_peer`) to `dispatch_tool`; only the desktop agent's checks read
  it today. The pid sidecars behind that check are MAC'd from `sel_hmac.key` (`session_pid_sig.py`),
  which is in `_CREW_SANDBOX_VISIBLE_LEAVES` (withheld only from an enforced harness); AGENTS.md
  records it has no OS fence.
- **Turns.** `SessionManager.is_busy` (`session_parts/claims.py`) reads the turn lease, as
  `apps/auto_update.app_turn_running` does. Automation with no initiator is
  `shared_crew/admission_gate.AUTOMATION_PRINCIPAL`; `shared_crew/owner.is_owner_principal` is false
  for every system principal. A cron job's `created_by` is free text (`app:<name>` from
  `apps/cron_sdk.owner_tag`, `import:<id>` from `onboarding_import.py`, and the Crew API's
  `OWNER_TAG` in `dashboard/crew_api_schedule_runs.py`, which names the credential, not a person's
  hand), and `mcp_cron.py` sets none, so no value proves the owner made a job by hand.
- **Governance.** AGENTS.md allows two on/off rows: keystone `enabled` with `capabilities.computer_use`,
  and `keep_screen_awake` with `capabilities.keep_screen_awake` "for the screen hold alone" (ruling on
  [#49818](https://github.com/kirodotdev/KiroCrew/pull/49818)). A third would copy
  `enable_state.keep_screen_awake` and `keep_screen_awake_locked_by_policy`, the
  `ScopeSpec(CAPABILITY, capability_default=True)` entry in `platform/governance_parts/catalog.py`,
  `_CAPABILITY_OFF` in `baseline.py`, and the `409 locked_by_policy` branch of `keystone_patch`
  (`dashboard/handlers/computer_use.py`). `computer_use.json` is in `_CREW_READONLY_LEAVES` and
  `_CREW_CHILD_WITHHELD_LEAVES` (`sandbox_leaves.py`): the agent can read it, so no secret lives there.
- **Signing.** `validate_layout()` (`docs/build/signing-runbook.md`) aborts on a nested `.bundle` or `.plugin` under
  `Contents/Resources` and on a Mach-O under `Contents/PlugIns`.

### Problems

1. Unattended automation stops at the first desktop step once the Mac has locked.
2. The failure is diagnosed only partly: an empty window read names the lock, other verbs give no
   such reason, and the owner is not told.
3. The only workaround, leaving the Mac unlocked or the lock off, weakens it all day and is often
   forbidden by device management.
4. The governance rule has no room for an unlock without a ruling.

## Goals

1. On macOS, a tool that cannot work locked is refused before anything is sent (step 1b, or step 3d
   for one route), naming the lock; the owner is told.
2. With the owner's opt-in and no policy against it, an authorized call from an attested session whose
   live turn the owner started reaches the desktop on a locked Mac.
3. While unlocked by this design nothing is visible locally, and local input relocks at once and
   pauses automatic unlock. The Mac relocks by construction (last lease, 900 s, process stop, switch
   or policy off).
4. Within Kiro Crew nothing else unlocks or uses an open window; the out-of-sandbox residual is stated
   and detected. The password is never stored, and the one signing key cannot leave the Mac.
5. Any of the three policy rows forbids it, the LTS baseline does, and every step is a SEL row.

**Non-goals:** Windows and Linux; a remote unlock button, route, tool or CLI verb; the login window
and FileVault; the owner's lock settings; Remote Computer Use; per-app unlock policy; a new tool; a
silent install; Macs without a Secure Enclave; installs outside the signed desktop app.

## Design

### 1. The per-tool lock refusal (Phase 1)

- **The read** is the one `session_macos.screen_locked()` makes, and that function's contract is
  unchanged: true only on a definite yes, and it never raises. The chokepoint makes the read through
  `session_macos._lock_read()`, which `screen_locked()` wraps, so it can tell an unlocked read from an
  unknown one. Only a definite yes refuses.
- **The seam.** `ComputerUseBackend` gains `session_refusal_for_tool(tool_name)`, whose default asks
  `session_refusal_for_call()`; that hook and its overrides keep their signature.
  `ComputerUseService.session_refusal_for_call` gains an optional `tool_name` and asks the new
  method; step 1b passes it. `MacOSBackend` overrides the new method: its `session_refusal_for_call`
  answer first, then `REFUSAL_SCREEN_LOCKED` when that read is a definite yes and the tool is in the
  refusal set. `session_refusal` stays tool-blind, because the live view asks it and already refuses
  on the lock. `computer_end_turn` still skips step 1b.
- **The refusal set** is each tool P2 shows failing or misdirected locked, and nothing else. A route
  that fails where its tool works (`global` versus an element click) is refused at step 3d instead.
- **The text** says the screen is locked, nothing was sent, and the owner should unlock it; once the
  switch exists it names the section 3 condition that failed. It is an ordinary static refusal row.
- **One notification per locked spell.** The spec's lock paragraph gains the set and its second
  reader, `live_frame`, which it does not list today.

### 2. The switch and the governance row

No existing row says "the hold yes, the unlock no", for an admin who accepts holding off a lock during
a run but not reversing one. The ruling covers a third on/off row, `capabilities.unlock_for_computer_use`,
and a wider `capabilities.keep_screen_awake`, ANDed into the unlock so that pinning it off means "Kiro
Crew never weakens the screen lock". The row grants no app, action or target, so AGENTS.md would read
"three on/off rows only" and keep forbidding the rest. The ruling is recorded as a `docs/decisions/`
entry, and the Phase 3 PR edits AGENTS.md, `docs/system-specs/modules/governance.md` ("Computer use has
one on/off row (deliberately)", including its sentence that the agent cannot read the keystone),
`src/kiro_crew/docs/security-model.md` and the spec.

| Item | Value |
|---|---|
| Keystone key | `unlock_for_computer_use` in `computer_use.json`; only JSON `true` turns it on; absent by default |
| Capability | `capabilities.unlock_for_computer_use`, `ScopeSpec(CAPABILITY, capability_default=True)`; `_CAPABILITY_OFF` in LTS |
| Effective | `enable_state.unlock_for_computer_use(state)`: key AND new row AND `capabilities.keep_screen_awake` AND `is_enabled` |
| Policy lock | any of the three rows pinned off: config `GET` reports off and locked, Settings shows the note, `keystone_patch` refuses `true` with `409 locked_by_policy`; `false` saves |
| Writer and UI | owner-only `PUT /api/computer-use/config`; **Unlock a locked Mac for Computer Use** under Settings > Computer Use > More, macOS desktop app only |

A policy that does not name the row permits it (Open question 1). A policy naming a `capabilities.*`
child a gateway does not know fails governance boot (`platform/governance_parts/parsing.py`), so an
admin names the new row only once every gateway runs Phase 3, and until then pins
`capabilities.keep_screen_awake` off. The owner's own `keep_screen_awake` key is not required.

### 3. Who may unlock, and who may use an open window

A new `computer_use/screen_unlock.py` owns a dispatch step right after step 1b's no-session check, in
place of Phase 1's lock refusal, and before step 1c, so an SSH gateway still refuses first. While a window
is open the gateway keeps a marker in a new leaf, `computer_use_unlock_state.json` (READONLY to the
agent; gateway pid and start token, opening time, leased keys). Every dispatch reads it, and one in
any other process (the CLI, a second gateway) refuses every tool but `computer_end_turn` while it is
open. A marker whose gateway is gone holds until a gateway confirms the Mac locked.

The step runs for a refusal-set tool while the Mac reads locked, and for every tool but
`computer_end_turn` while a window is open. A call must pass all of:

1. **The owning gateway**, on the data home the component was set up for (section 6).
2. **The switch is effective**, from the dispatch's one keystone read.
3. **The caller is attested**: `dispatch_tool`'s existing `attested`; which surfaces arrive so is P13.
4. **Its turn is live**: `SessionManager.is_busy(session_key)` on the gateway loop, 1 s bound.
5. **The turn is the owner's**: its initiator passes `is_owner_principal`, or it is a cron job the
   owner made by hand, or a sub-agent whose root turn qualifies. "By hand" is a new mark only the
   owner's Schedule page writes; an agent's `cron_add` or `cron_update`, an app's job and an imported
   job never carry it, and an agent's change clears it, so an agent cannot schedule its own unlock.
   Teammates, other channel members, webhooks, workflows, task runners and `AUTOMATION_PRINCIPAL`
   without the mark refuse. The Phase 3 PR names the initiator and root-turn reads (Open question 7).
6. **Not paused**, the component **installed and active**, and the sandbox **not `off`**.

All met on a locked Mac: the step unlocks (section 4) and takes a lease; with a window open, it takes
or extends the lease. Any failure refuses with `REFUSAL_SCREEN_LOCKED` and the condition, whatever the
tool while a window is open, so no dispatch reaches a desktop this design unlocked unless it could
have unlocked it itself.

### 4. The unlock sequence

Authorization plug-ins live in `/Library/Security/SecurityAgentPlugins`, and their mechanisms run when
a right names them ([Apple](https://developer.apple.com/documentation/security/extending-authorization-services-with-plug-ins)).
The lock screen evaluates `system.login.screensaver`; its default rule is reported to take no
third-party mechanism, and a rule that does to lose Touch ID
([forum thread 110667](https://developer.apple.com/forums/thread/110667), 2018). A mechanism list
needs every mechanism to allow, so the rule must choose between two sub-rules, the plug-in's and the
stock unlock, and grant when either grants. Whether that shape exists and falls through when the
plug-in denies, crashes or hangs is P3; without it Phases 2 and 3 drop out.

1. The gateway writes the marker and sends the helper, on its inherited pipe, a request id, the SEL
   audit id and a session digest.
2. The helper puts an opaque window at `CGShieldingWindowLevel` on every display ("Kiro Crew is using
   this Mac. Touch any key to lock it.") and confirms each is on screen, then arms the input watch.
3. It writes a ticket (version, 32-byte nonce, console uid, digest, audit id, `issued_at`, `not_after`
   10 s later), signed by the Secure Enclave key, to the spool in the `computer-use-unlock/` leaf,
   mode `0600`, at most 4 KiB.
4. It starts the evaluation with nobody present (P5; not a synthetic key event).
5. The plug-in opens the recorded path with `O_NOFOLLOW_ANY`, checks owner, mode, links and size on
   the descriptor, reads within 200 ms, writes nothing in the owner's directories, and allows only a
   valid signature, an unexpired ticket, an unseen nonce (its root-owned replay set) and the session
   owner's uid, then appends to its record. Anything else denies, and the stock sub-rule runs.
6. The helper removes the spool once the read says unlocked; the gateway writes `unlocked` and the
   call goes on. No unlock in 15 s: remove the spool, confirm still locked, drop the cover, refuse
   with `REFUSAL_UNLOCK_FAILED`.

### 5. The window, local input and the relock

One lease per session; the window takes its own display-hold lease so the idle timer does not lock
mid-turn. A lease ends when its turn ends (`is_busy` false, checked every second), at
`computer_end_turn`, or after 60 s with no call. The Mac relocks when the last lease ends, or at once
after 900 s, on local input, a display change or a new device, when the helper's pipe closes or either
process exits (`computer_use/lifecycle_hooks.py` stops `screen_unlock` before `display_awake`), or when the
switch or a policy turns it off. **Order:** lock, confirm, then drop the cover and close the marker.
Unconfirmed after 5 s: the cover stays, the display hold is released so the system idle lock can act,
the marker stays, the owner is notified (`relock_failed`). Which call locks is P7.

The helper reads HID idle times (`CGEventSource.secondsSinceLastEventType`) every 100 ms or faster and
watches displays and devices; whether posted events, AX writes and the P5 trigger leave those counters
alone is P8. Local keys and clicks land on the cover. An app can still activate itself; the helper
takes activation back at once, and input in that gap can reach that app, though the watch still
relocks (P2 measures the gap). On input the gateway writes `relocked` with the cause, sets the pause in
the state leaf and notifies the owner. Only a locked-to-unlocked change it observes with no window of
its own clears the pause; no button does, because one would be a remote way around it.

Under the cover, `global` and, until P2 says otherwise, `sky_click` refuse at step 3d with
`REFUSAL_COVERED_POINTER`. The helper's bundle id is under `dev.kiro.crew`, so `policy.check_app`
already refuses it as a target. The call that opened the window gains one sentence.

### 6. What is stored, and who can use it

| What | Where | Usable by |
|---|---|---|
| P-256 key made in the Secure Enclave, after-first-unlock, this-device-only, no user presence | Data-protection keychain, an access group only the helper holds | The helper alone |
| Public key, recorded uid and data home, saved rule, replay set, unlock record | `/Library/Application Support/Kiro Crew/unlock/`, root-owned | The plug-in; the gateway reads the record |
| One ticket and a per-start 32-byte start check | `computer-use-unlock/`, a new `_CREW_HIDDEN_LEAVES` leaf | Plug-in once; helper checks the first pipe message |
| Pause and window marker | `computer_use_unlock_state.json`, READONLY | Gateway writes; every dispatch reads |

Nothing goes in the keystone, `config.json`, the environment, a log or a result. The helper signs only
as the gateway's child, after the start check and the cover. In export mode it prints its public key
and signs nothing; the installer, as root, verifies the helper's signature, runs it in export mode and
takes the key from its output, so the plug-in trusts only a key the Secure Enclave made for the helper.
The helper holds the key because any script can run the bundled interpreter, while a native helper
carries an entitlement it lacks. One data home is recorded; a gateway on another `KIROCREW_HOME`
cannot unlock, and a symlinked data-home path is refused at setup.

**Tying an unlock to a turn.** The plug-in cannot see the gateway; it proves only that the helper
signed this ticket for this user within 10 s and nobody used it. Each unlock it allows goes to its
record and the unified log (`dev.kiro.crew.unlock`). The gateway matches entries to `unlocked` rows at
each relock and start; an unmatched one pauses, writes `unlock_unmatched` and notifies the owner.

**Install and removal.** Settings opens a signed, notarized installer (administrator password). It
refuses unless `system.login.screensaver` is the rule macOS ships, saves it, installs the plug-in and
the two-sub-rule rule, and records key, uid and data home. Setup reports not installed, active, another
data home, rule changed (P10) or key missing; the switch turns on only when active. **Remove** restores
the saved rule byte for byte and deletes the files, and the helper deletes its key; that is the
revocation. Deleting the app without removing the component is not (Open question 10). Layout and
installer signing are P12. If P4 confirms the Touch ID loss, Settings says so first.

**Audit.** `tool_kind` `computer_use_unlock`: `unlocked`, `relocked`, `unlock_refused`, `paused` and
the rest named above.

## Migration plan

Each phase ships or drops alone and updates the spec and the user guide.
### Phase 0: the probe

A person on a test Mac (never a daily Mac, never an agent), with its owner's OK per step. Throwaway
code; one docs-only PR adds a dated amendment with one verdict per question, on current macOS and the
app's `LSMinimumSystemVersion`. A negative P3 ends it for Phases 2 and 3.

| Id | Question | For |
|---|---|---|
| P1 | How fast `session_macos.screen_locked()` changes after a lock and an unlock | 1, 3 |
| P2 | What each of the 11 tools does locked, per route; again under a cover; the activation gap | 1, 3 |
| P3 | The shipped rule; whether a standard user can read it; a two-sub-rule shape that falls through on deny, crash, hang or a slow or missing spool | 2, 3 |
| P4 | Whether Touch ID and Apple Watch still unlock with that rule | 2 |
| P5 | What starts the evaluation with nobody present, on public interfaces | 2, 3 |
| P6 | No desktop frame between unlock and cover, on an external capture | 3 |
| P7 | Which call locks at once, how fast, how it is confirmed, the gap after a helper death | 2, 3 |
| P8 | Whether posted events, AX writes and the P5 trigger leave HID idle counters alone | 3 |
| P9 | Manual unlock works with the bundle deleted and the rule left | 2 |
| P10 | Whether a macOS update or device management resets the rule | 3 |
| P11 | The plug-in host opens the spool with `O_NOFOLLOW_ANY`; the key signs while locked | 2 |
| P12 | Bundle layout under `validate_layout()`; installer signing; helper entitlements | 2 |
| P13 | Per surface, whether calls arrive `attested` (a log line on a dev gateway) | 3 |

**Phase 1** waits for P1, P2 and section 1 accepted. Exit: over a fake lock read (locked, unlocked,
unknown), a refusal-set tool is refused with no backend call before it, and other tools,
`computer_end_turn` and unknown reads match base on the fake backend's call log; one notification per
locked spell; the default and `LinuxBackend` answer the same with and without a tool name; on the test
Mac each refusal-set tool refuses locked and the rest behave as on base.

**Phase 2** (built and signed, not shipped) waits for acceptance, Open question 3 and its P-rows. Exit:
the plug-in rejects every bad-ticket case; removal restores the rule; the helper needs the start check.

**Phase 3** waits for Open questions 1, 2, 5, 6, 7 and 11, Phase 2, and P6, P7, P8, P10, P13. Exit:
section 2's config cases; over a fake helper, an owner turn, a hand-made cron job and its sub-agent
open a window, and every starter or condition section 3 excludes refuses with no lease; each relock
cause writes its row. On the test Mac with an external capture, a hand-made cron job types into
TextEdit while locked, only the lock screen and cover are seen, and a key press relocks within 1 s.
**Undo:** once a release ships the installer, the uninstaller stays in the app while it is supported.

## Backward compatibility

- **Phase 1.** Locked, refusal-set tools get a named refusal instead of a failure; unlocked or unknown,
  nothing changes. Readers of the widened seam: `tools._dispatch` step 1b (every entry: chat, cron,
  sub-agent, app, CLI) passes the name; `ComputerUseService.session_refusal_for_call` passes it to
  `ComputerUseBackend.session_refusal_for_tool`, whose default asks `session_refusal_for_call()`
  without it; `MacOSBackend` overrides the new method. `session_refusal`, its live-view reader
  `ComputerUseService.live_frame`, `WindowsBackend`, and `session_refusal_for_call` with its
  overrides (`LinuxBackend`, and the test fakes in `test/test_computer_use_session_refusal.py` and
  `test/test_computer_use_private_desktop_wiring.py`) are unchanged.
- **Phase 3** adds a key, a scope, two leaves (joining the dispositions pinned by
  `test/test_sandbox_governance_mask.py`), a cron mark, a switch and the installer. Removes nothing.

## Security considerations

A locked screen hides the displays, refuses local input, and tells apps the session is locked. During
a window this design keeps the first two, except the activation gap, and gives up the third.

- **Turns started from outside** (channel, webhook, workflow, teammate) are refused by condition 5.
- **A prompt-injected agent in an owner turn** gains on a locked Mac what it has on an unlocked one,
  behind the cover. It cannot unlock outside dispatch, use a window from a shell, schedule an unlock,
  write the switch or the pause, target the cover, click through it, or touch the authorization
  database. It can hold a window while its turn runs, 900 s at a time. It **can leave the sandbox by
  typing into Terminal**, as on a Mac left unlocked, and plant code that later gets an unlock without
  a turn; the plug-in's record catches that afterwards. **Identity rests on `sel_hmac.key`**, which the
  sandbox can read, so an agent can present another live session's key; condition 5 then judges that
  turn, so it gains no more than an owner turn gives. `osascript` also reaches the desktop then.
- **A person at the Mac** sees the cover; their first input relocks. Residuals: the activation gap,
  input-to-lock time, a helper death before the relock (P7), both processes dying (system idle lock).
- **Theft.** The private key never leaves the Secure Enclave, a ticket is single-use for 10 s, and no
  password is stored. A Mac stolen while on and locked can still open a covered window for a cron job.
- **Another local process.** In the sandbox it cannot read the start check, so a helper it starts
  refuses. An owner process **outside** the sandbox can get a covered unlock without a turn: the main
  residual (Open question 11), within the spec's single-user-machine posture, since such a process can
  already read `.local_secret` and drive the invoke route.
- **An admin** pins any of the three rows off and Kiro Crew writes no ticket.

Every residual above goes into the spec when Phase 3 lands, none declared safe, with apps seeing the
session unlocked during a window, app deletion without removal, and a macOS update changing the rule.

## Alternatives considered

- **Document it, or ask the owner to unlock** (by hand or Screen Sharing): taken as Phase 1; not the
  whole answer, since the need stays unmet and Screen Sharing leaves the Mac uncovered.
- **Hold the display forever and cover when idle**, or **turn off "require password"**: defeats a
  managed lock, and a crash leaves no lock. Rejected.
- **Store the password**, **type it**, or **a private dismiss call**: a reusable secret, or no
  contract across macOS updates. Rejected. **A Secure Enclave-signed single-use ticket**: chosen.
- **An agent-only session or display**, or **another machine**: the target is the owner's own session.

## Open questions

1. **A third row** (blocks Phase 3). Proposed: `capabilities.unlock_for_computer_use`, default open like
   the others. Alternatives: no new row (`keep_screen_awake` governs it), or a default-closed row, which
   may close it for an owner with no policy at all.
2. **Widening `capabilities.keep_screen_awake`** into the unlock (blocks Phase 3). Proposed: yes.
3. **The Touch ID cost** (blocks Phase 2 if P4 confirms it). Proposed: acceptable when Settings says so.
4. **Timers** (decided by the author): ticket 10 s, unlock 15 s, lease idle 60 s, window 900 s.
5. **Which tools open a window** (blocks Phase 3). Proposed: only the refusal set.
6. **Sandbox `off`** (blocks Phase 3). Proposed: no ticket, because the start check is then no fence.
7. **Which turns are the owner's** (blocks Phase 3). Proposed: condition 5; unproven surfaces refuse.
8. **Notification and distribution** (decided by the author): dashboard only; the macOS desktop app only.
9. **Phase 1 alone.** Proposed: the maintainer accepts section 1 and Phase 1 on their own, recorded
   here, or records `/ai-review override first-principles` on the Phase 1 PR; it reuses reader and seam.
10. **Revocation on app deletion** (decided by the author): removal is the revocation, and the guide
    says to remove the component first.
11. **Accepting the helper residual** (blocks Phase 3). An owner process outside the sandbox can run
    the signed helper and get a covered unlock with no turn, and an agent can become one by typing into
    Terminal during a window. Proposed: accept it with detection, since such a process can already read
    `.local_secret`. Otherwise Phases 2 and 3 stop, and a design where a signed native process owns the
    whole dispatch needs its own RFC.
