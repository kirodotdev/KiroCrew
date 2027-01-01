---
title: Computer Use runs only its own drivers (Linux auto goes native, then the downloaded driver retires)
summary: "Accepted 2026-12-07 by maintainer bolichen97 in [the sign-off on #48588](https://github.com/kirodotdev/KiroCrew/pull/48588#issuecomment-7489554553); amended 2026-12-08 so prerequisites may share a pull request, and re-confirmed in [the re-confirmation on #48588](https://github.com/kirodotdev/KiroCrew/pull/48588#issuecomment-7534515540). Answers [#48560](https://github.com/kirodotdev/KiroCrew/issues/48560). F shipped in 0.17.0 ([#51977](https://github.com/kirodotdev/KiroCrew/pull/51977)) and X lands with the change that sets this row; Y is open. Verified at `8687283e38`: `select_default_backend` in `computer_use/backend.py` builds each OS's own driver whatever the keystone's `driver` holds, `src/kiro_crew/` has no `driver_runtime`, `setup.ACTIONS` is `verify`, `reset` and the private desktop's two actions, and `computer_use/driver_removal_migration.py` removes the old driver's files after bind. Licenses PR F (Linux `auto` to a native driver in release N, with `driver: upstream` as a hatch through N+1) and PR X (retire `computer_use/driver_runtime/`, the `driver` key and the `install`, `restart_driver` and `use_builtin_driver` setup actions in N+2, behind a link-safe cleanup); PR Y only removes that cleanup, in N+4."
status: partial
author: bolichen97
created: 2026-12-07
last-audited: 2026-12-25
audited-at: 8687283e38
doc-pr: 48588
implementation-prs: [51600, 51504, 51977]
tracking-issues: [48560]
supersedes: []
superseded-by: []
---

# RFC: Computer Use runs only its own drivers

**Status:** `partial`. F shipped in 0.17.0 (#51977) and X lands with the change that sets this
line; Y is open. Accepted 2026-12-07 by maintainer bolichen97 in
[the sign-off on #48588](https://github.com/kirodotdev/KiroCrew/pull/48588#issuecomment-7489554553), as written. Amended 2026-12-08 so prerequisites
may share a pull request, and re-confirmed 2026-12-08 in
[the re-confirmation on #48588](https://github.com/kirodotdev/KiroCrew/pull/48588#issuecomment-7534515540).
Measured against main `5ab31056ad`, when nothing was built; since then the shared session facts
and the Linux launch catalog have left `driver_runtime` ahead of X (Phase 2), and #51504 adds
F's Linux prerequisites behind `driver: native`: the Wayland classification, native Wayland
windows from AT-SPI frames, the observe-only XWayland lane with no capture, and the desktop
check. The acceptance counts for PR F once this document is on main, since the First Principles
lane reads the base. PR F was to set `partial` and shipped without it, so X sets it; PR Y sets
`implemented`. Checked at `8687283e38`: `select_default_backend` builds each OS's own driver
whatever `driver` holds, `src/kiro_crew/` has no `driver_runtime`, and
`computer_use/driver_removal_migration.py` removes the old files after bind. `setup.ACTIONS`
is `verify` and `reset` plus the private desktop's `start_private_desktop` and
`stop_private_desktop`, which landed after this document and are not the downloaded driver's.

## Summary

Computer Use runs Kiro Crew's own driver on macOS and Windows. On Linux, `auto` runs an
open-source driver binary that Kiro Crew downloads and supervises (`computer_use/driver_runtime/`),
and `driver: native` is a typed refusal; Windows runs it only after a hand edit of
`"driver": "upstream"`. This RFC licenses the steps that end that:

1. **Phase 1, PR F, release N.** Linux `auto` resolves to a native Linux driver once it is on
   main behind `driver: native` and passed real-machine proof; `upstream` is a hatch through N+1.
2. **Phase 2, PR X, release N+2.** `driver_runtime/`, the `driver` key and the downloaded
   driver's setup actions retire. A link-safe cleanup removes its files.
3. **Phase 3, PR Y, release N+4.** The cleanup code goes, after two stable releases carried it.

The end state: one driver per OS, all built here, no selector, no download. The native Linux
driver's design lands off by default behind `driver: native`, owned by the
[computer-use spec](../system-specs/modules/computer-use.md), not here.

**Terms.** *Downloaded driver*: the binary `driver_runtime/` installs (`upstream`). *Native
driver*: Kiro Crew's own ("built-in driver" in the product). *Keystone*: `computer_use.json` in
the data home (`~/.kiro/crew` by default), which the agent cannot write. *Floor*: a rule in
`computer_use/floors.py`; a *service floor* runs for every driver. *The leaf*:
`<data-home>/computer-use/`. *Apply*: under the Linux namespace sandbox a hand edit of the
keystone is pending until the owner applies it; elsewhere it takes effect at once. *N*: the minor
main carries when F merges; main is one minor ahead of the insider line
([version numbering](../build/release.md#version-numbering-policy)), so a PR merged after N's
stable ships reaches users in N+2.

## Motivation

### Current state

Paths are under `src/kiro_crew/` unless they start with `src/`, `test/` or `website/`.

- **Selection.** `select_default_backend` (`computer_use/backend.py`) builds the native driver on
  macOS and Windows for `auto` and `native`. Linux builds the downloaded driver for every choice
  but `native`, which builds the `LinuxBackend` refusal (`computer_use/linux_driver.py`,
  `LINUX_REASON`). Windows builds it only for `upstream`; macOS refuses it
  (`MACOS_UPSTREAM_REASON`). Setup agrees (`NATIVE_DRIVER_PLATFORMS`, `effective_driver` in
  `computer_use/setup.py`). Linux got it by default in 0.14.0 (that `CHANGELOG.md` section).
- **The key.** `STATE_KEY_DRIVER` and `DRIVER_CHOICES` (`computer_use/types.py`) put `driver` in
  the keystone; `enable_state.driver_choice` reads an unknown value as `auto`. The only
  in-product write is the `use_builtin_driver` action, writing `auto` through
  `setup.set_driver_choice`. The Settings PUT stores only `enabled` and the two app lists
  (`keystone_patch`, `dashboard/handlers/computer_use.py`) and keeps other keys, so `upstream`
  is a hand edit. `get_shared_backend` re-reads the key on every access and swaps on a change.
- **The runtime.** Nine files, 3,487 lines: a pin per OS and CPU (`ASSETS` in `pin.py`), an
  installer, an environment fence, a supervisor allowing 13 tools (`ALLOWED_TOOLS`), a backend,
  session detection, a Linux launch catalog and a lifecycle hook.
- **Setup actions.** All five in `setup.ACTIONS` serve the downloaded driver: `install`,
  `restart_driver` and `use_builtin_driver` exist only for it, `verify` runs its check (a no-op
  without an install), and `reset` stops and uninstalls it. No native check exists; the native
  branch of `build_status` reports ready without one.
- **Files.** The installer (`RUNTIME_LEAF` in `install.py`) writes `driver/<version>/`,
  `driver/.staging-*`, a private `home/`, `install.json` and `install.tmp`; setup keeps the check
  verdict in `setup-state.json` via `setup-state.tmp` (`save_progress`). The version is read-only
  on POSIX only (`_make_read_only`); `uninstall` keeps `home/`.
- **Six rows** name the leaf, against a swapped driver or a forged record or check: a file-tool
  fence (`_CREW_SECRET_LEAVES`, `security/paths_lists.py`), the read-only seal and a
  foreign-child withhold (`_CREW_READONLY_LEAVES`, `_CREW_CHILD_WITHHELD_LEAVES`,
  `sandbox_leaves.py`), and three precreate and delegated-guard rows in `sandbox_precreate.py`.
- **Shared facts in the wrong module.** At `5ab31056ad` setup read every OS's session from
  `detect` in `driver_runtime/session.py`, whose kinds are the wire set `_SESSION_KINDS`
  (`dashboard/handlers/computer_use_setup.py`); that `detect` and the Linux launch catalog have
  since moved out of `driver_runtime` (Phase 2). `floors.check_launch_query` and
  `floors.representative_window` have no product caller but the downloaded driver's backend.

### Problems

1. **Two owners per floor.** The floors see the downloaded driver's facts through a layer we
   cannot change: Windows secure fields are guessed from the control type, its tree having no
   `IsPassword` (`_WINDOWS_UNPROVEN_SECURE_ROLES`); Linux ones from a missing copy or cut action
   (`_LINUX_TEXT_ENTRY_ROLES`).
2. **A third-party binary.** A download, a pin to re-read on every bump, a supervised child, and
   endpoint security software that can stop it
   ([guide](../../src/kiro_crew/docs/computer-use.md#troubleshooting)).
3. **Two drivers per OS, no Linux fallback.** Setup states, proofs and docs are doubled; with the
   download blocked, `driver: native` only refuses.
4. **Native Wayland windows are invisible.** On Wayland the downloaded driver runs on XWayland
   only, and refuses a session with no X server (`detect_linux`).

## Goals

1. Every OS runs one driver Kiro Crew builds; no Computer Use path downloads, bundles or runs a
   third-party binary, and every floor runs in our code.
2. No Linux user with working Computer Use loses it at F without a two-release hatch, except
   one who skips N and N+1 (named in the N+2 note).
3. F reverts alone. After Y no file the product wrote is left unread for a user who ran N+2 or
   N+3 (anyone else gets the guide's manual removal line), and every row is owned by the native
   check's record.
4. Every loss is named before it ships: here, in the PRs' `Reader:` and `Breaking:` lines, and in
   the user note.

## Non-goals

- **No change to the 11 `computer_*` tools.** Our drivers serve whatever contract main carries;
  PRs that change it (#24203, #39766) are reviewed on their own.
- **No new `computer_use` scope or capability row.** The one on/off row stays `enabled` ANDed
  with `capabilities.computer_use` ([LTS RFC](rfc-crew-lts-edition.md#appendix-control-defaults)).
- **No Wayland portals**, which #25230 owns; compositor-private routes need a later RFC. **No
  remote driver**, which #40207 owns. **No native driver internals**, no macOS or Windows `auto`
  change, and no new sandbox row, mask or seal.

## Design

### Phase 1: Linux `auto` resolves to the native driver (PR F)

`select_default_backend` builds the native Linux driver for `auto` and `native`, the downloaded
one only for `upstream`. Linux joins `NATIVE_DRIVER_PLATFORMS`, `effective_driver` maps it, and
`LINUX_REASON` becomes the native load-failure reason. `verify` runs the effective driver's
check; `install` and `restart_driver` act only on the downloaded one. **Use the built-in driver**
shows on Linux too (`builtinBtn` in `ComputerUseSetupDialog.tsx` hides it today).
`MACOS_UPSTREAM_REASON` and the downloaded driver's limitations say it is leaving and what
changes. The guide, the skill and its refusal table, the tool text, the spec and the
packaged-docs test follow.

The table is the shape F makes the default; F updates a cell its proof changes. A Wayland signal
is `WAYLAND_DISPLAY` set or `XDG_SESSION_TYPE=wayland`; an XWayland server is proved from its
answer or the process table, never from a missing variable. A signal only turns a route off.

| Session | Today (downloaded driver) | After F (native driver) |
|---|---|---|
| X11: `DISPLAY` set, no Wayland signal, server not XWayland | Listed, read, captured. Element actions (click by element, type, set value, scroll) in the background. Keys and coordinate gestures only with a writable `/dev/uinput`. `global` refused. | Listed, read, captured. Element actions over AT-SPI. Text through AT-SPI first; the X input fallback and key presses take focus and say so. Coordinate clicks go to the window without moving the pointer. A scroll or drag with no window-scoped route refuses by name. Only a model-named `global` moves the real pointer. |
| X clients on XWayland: `DISPLAY` with a Wayland signal (an XWayland server with no Wayland variable reads as X11 today) | Listed, read, captured. Raw input claimed through `/dev/uinput`, very likely never delivered. | Listed, read, driven by element. Raw keys and coordinate gestures refuse by name. Screenshots only if a real machine showed each capture holds only that window's pixels; otherwise a typed no-capture note. |
| Native Wayland windows | Not listed or read. Wayland with no `DISPLAY` refused whole. | Listed from AT-SPI frames, merged by pid with X clients. Tree and element actions. No screenshot (the typed note), no raw input. |
| No session: no `DISPLAY`, no Wayland signal | Refused, naming the fix. | Refused, naming the same fix. |

"Supported" means a live, bounded probe of the accessibility bus. A nested X server started with
the Wayland variables is observe-only and names the fix (start the gateway without them); a TCP
display (`ssh -Y`) is refused; anything else the native driver lacks refuses by name.

**The hatch.** `driver: upstream` on Linux keeps the downloaded driver, with install, check and
restart, through N and N+1. Under `auto` an installed tree stays on disk, sealed and unused.

### Phase 2: retire `driver_runtime` and `driver: upstream` (PR X)

- **Code.** `driver_runtime/` and its tests go, with `STATE_KEY_DRIVER`, the `DRIVER_*` names,
  `enable_state.driver_choice`, `setup.effective_driver` and `set_driver_choice`, the swap in
  `get_shared_backend`, `_driver_choice`, `_upstream_backend`, the downloaded-driver branch of
  `_release`, `MACOS_UPSTREAM_REASON` and the lifecycle hook.
- **The fallback.** Dropping only `upstream` from `DRIVER_CHOICES` would read it as `auto` by
  accident, so X deletes the reader: each OS runs its one driver whatever the file holds. Old
  files keep the key (the PUT and Apply preserve it, a test pins both); the spec retires the name.
- **`detect()` keeps its kinds.** The shared facts left `driver_runtime` ahead of X:
  `detect(platform, linux=...)` is in `computer_use/desktop_session.py` and the Linux launch
  catalog in `computer_use/launch_linux.py`. Only the downloaded driver's own claim stays
  (`detect_session` in `driver_runtime/backend.py`, over `detect_linux`), and X deletes it with
  the package. `_SESSION_KINDS` (`x11`, `wayland`, `windows_interactive`, `session0`, `aqua`,
  `none`) does not change.
- **Setup actions.** `install`, `restart_driver` and `use_builtin_driver` leave `setup.ACTIONS`,
  `SETUP_ACTIONS`, the website and locales. `verify` stays as the native check, `not_applicable`
  where none exists; `reset` forgets only the check record. The setup document drops the
  `upstream` driver kind (`_DRIVER_KINDS`), the `install` step, the `installing` and
  `install_failed` states, and the `install_failed`, `install_blocked`, `launch_blocked` and
  `crash_loop` problems. The routes stay; a stale client posting a removed action gets
  `400 unknown_action`.
- **The floor helpers** become service floors before X, in a fix PR whose tests show the native
  drivers' launch refusals and window choices unchanged on each OS. If a native result would
  change, that change lands in X instead, named in its readers.
- **The leaf stays** as the home of the native check's record, which a write could forge into a
  passed check. The six rows keep their dispositions and their comments name the record; no row
  is added. Where no record is written the leaf is empty, and the rows keep a forged one out.
- **Installed files.** A new `computer_use/driver_removal_migration.py`, kicked once after bind
  from `dashboard/server_runtime/maintenance.py`, removes a closed list: `driver/` (with any
  `.staging-*`), `home/`, `install.json`, `install.tmp`, `setup-state.json`, `setup-state.tmp`.
  Nothing writes `setup-state.json` after X; the native check's own record is not on the list.
  It lstats every segment, refuses a link or junction, restores write bits without following
  links, logs one INFO line, retries next start if a file is held, and never touches the keystone.
- **Windows on `driver: upstream`** moves to the built-in driver: a key press takes focus and
  says so; a coordinate click resolves to the control under the point if that Windows work lands
  first, else refuses naming `element_index` or `global` (`_REFUSE_AUTO_POINT`); a drag needs a
  named `global` (`_REFUSE_DRAG_METHOD`). **macOS on `upstream`**, refused today, runs native.
- **NOTICE.** Its downloaded-driver paragraph becomes a credit for the techniques our drivers
  learned. No shipped code derives from the driver's code; a PR that ports any before X adds its
  MIT text under "Ported rule sets" in `THIRD-PARTY-NOTICES`, and X keeps it.
- **Decision record.** X adds a `docs/decisions` entry, as the rule is true only once X lands;
  a maintainer restates it on X's PR and the entry cites that ([rule 4](../decisions/README.md)).
  Proposed wording: "Computer Use runs only Kiro Crew's own drivers; it never downloads, bundles
  or runs a third-party driver binary."

## Migration plan

No proof step runs the downloaded driver; its behaviour comes from the spec and stand-ins.

**Prerequisites (on main before F, each off by default and updating the spec; several may share
a pull request).** For F: the native Linux driver behind `driver: native` (X11, the Wayland
classification, native Wayland windows from AT-SPI frames, the observe-only XWayland lane with
its pixel check) and its check, whose record in the leaf makes Ready mean a check passed. For X:
the floor-helper fix, and the Windows point-to-control work or a note naming its absence.

**F, release N.** Entry: this RFC is `accepted` and F's prerequisites are on main, and
real-machine proof passes, base and head, on Ubuntu 24.04 under Xvfb with openbox, an AT-SPI bus
and a calculator app, and on Amazon Linux 2023 and Amazon Linux 2 under Xvfb, plus one attempt at
a real Xorg desktop on Ubuntu 24.04 (open question 3). F writes Xvfb's gaps into the spec: no
`/dev/uinput` hotplug as X input; no compositor, so no obscured-window capture; no real input
seat (open question 2); no window manager and only dbus-daemon on Amazon Linux; depth-24
fixtures; no desktop shell, so its accessibility switch is untested. Exit:

- with no `driver` key, or `auto`, Linux selects native; with nothing installed the base reads
  Install and the head answers `computer_list_apps` on all three images;
- with a planted `install.json`, fake binary and passed check, the head runs native, `verify`
  leaves the tree alone, and on Amazon Linux 2023 with the namespace sandbox a sandboxed child's
  write into `computer-use/driver/` fails;
- `driver: upstream` on Linux still selects the downloaded driver (unit tests), and on Amazon
  Linux 2023 with the namespace sandbox a hand edit of it is pending until Apply;
- this RFC is `partial`, and its Status line and README row name F as shipped.

**The hatch, N and N+1.** Exit: a test pins `driver: upstream` on Linux and Windows, and nothing
in `src/kiro_crew/` writes `upstream`. Undo: F reverts alone onto the still-sealed trees;
reverting X restores code but not trees, so a native fix release is better; Y reverts alone.

**X, release N+2.** Entry: N's stable has shipped; X's prerequisites are on main; and neither
`gh issue list --repo kirodotdev/KiroCrew --state open --search '"computer use" linux'` nor the
same with `--label "platform: linux"` in place of `--search` returns an open issue where native
fails on a Linux desktop and `driver: upstream` works. The PR body quotes both. Exit:

- `src/kiro_crew/` has no `driver_runtime` and no reference to `STATE_KEY_DRIVER`,
  `DRIVER_CHOICES`, `driver_choice` or `effective_driver`; `setup.ACTIONS` is `("verify", "reset")`;
- a keystone with `driver: upstream`, or any value, loads, selects the OS's driver, and saves
  through the PUT and Apply with the key unchanged;
- on the three Linux images and a Windows machine, with a planted tree, the head runs native,
  the leaf loses only the listed files and stays sealed, the keystone is byte-identical, links
  and junctions at `home/` and `driver/` are refused, and a held Windows handle retries next start;
- on macOS, `driver: upstream` refuses on the base and runs native on the head;
- the decisions entry, NOTICE credit and `Reader:` lines are in; the RFC stays `partial`.

**Y, release N+4.** Entry: X's stable (N+2) has shipped, so N+2 and N+3 carry the cleanup
before Y reaches users. Exit: the migration, its kick and its test are gone; the six rows stay;
`TestTheReconciliationIsComplete` (`test/test_sandbox_governance_mask.py`) and the import-time
asserts in `sandbox_precreate.py` pass, and the gateway starts on Amazon Linux 2023 with the
namespace sandbox; the guide keeps a manual removal line; the RFC is `implemented`.

## Backward compatibility

**At F.** Linux `auto` users, including anyone who set nothing, move to native with the table's
gains. Losses: on X11, background key presses through `/dev/uinput` now take focus, and a scroll
or drag with no window-scoped route refuses; on XWayland, raw keys and coordinate gestures (very
likely never delivered) and, unless the pixel check passed, screenshots; raw input on a nested X
server started with the Wayland variables; a TCP display; and any gap the prerequisite PRs
record. The hatch covers every Linux loss. Windows and macOS see setup text only.

**At X.** Linux hatch users lose the hatch. Windows `driver: upstream` users lose background
delivery (Phase 2). macOS `driver: upstream` users get a working driver if `enabled` is true, as
their setup text said for two releases. The dialog loses Install, Restart driver and Use the
built-in driver. A user who skipped N and N+1 gets F and X at once.

**Readers**, grepped at `5ab31056ad`; F's and X's bodies restate each as a `Reader:` or
`Breaking:` line. X and Y trip `.github/scripts/take_away_check.py` (a new `*_migration.py`,
removed functions, a deleted migration), so `Removes nothing:` cannot stand in.

- `select_default_backend` and `effective_driver` (F changes Linux `auto`, X drops the choice;
  backend and setup tests pin each OS). `_computer_use_spec_gate` (`agent_parts/spec_build.py`)
  is unaffected.
- `LINUX_REASON` (`LinuxBackend`, setup's native branch, the refusal table, #40207), rewritten in
  F; the skill's "Open-source driver" section and refusal rows, reworded in F, deleted in X; the
  guide, the spec and the packaged-docs test, changed in F, X and Y.
- At X: `kirocrew computer setup` (`run_computer`, `computer_use/cli.py`) prints the smaller
  document; `ComputerUsePanel.tsx`, `computerUseSetup.ts` (`readinessFor`),
  `ComputerUseSetupStatus.tsx` (`canRestart`), `ComputerUseSetupDialog.tsx`, the
  `browserAndComputerUse.ts` types and `website/src/test/computerUseSetupFixtures.ts` lose their
  downloaded-driver branches; `keystone_patch` and Apply (`dashboard/handlers/config_pending.py`)
  keep the unvalidated key, as tested.

**User note.** No banner: setup texts change in N and N+1, the guide in F, X and Y, and the N
and N+2 announcements carry the note (the release PR writes the CHANGELOG). Bracketed text ships
only if true.

> **N.** Computer Use on Linux now uses Kiro Crew's own driver and no longer downloads the
> open-source driver. Native Wayland windows can now be read and used by control. Key presses
> take keyboard focus, only a click the agent names `global` moves your pointer, and apps under
> XWayland get no raw key presses or coordinate gestures [or screenshots]. If something stops
> working, set `"driver": "upstream"` in `computer_use.json` in Kiro Crew's data folder
> (`~/.kiro/crew` by default), apply it in Settings > Security if it shows as pending, and file
> an issue. That works in this release and the next.

> **N+2.** Kiro Crew no longer runs the open-source desktop driver or reads `driver` in
> `computer_use.json`. On Windows with `"driver": "upstream"`, a key press now takes focus and a
> coordinate click needs a control or a named `global`. The old driver's files under
> `computer-use/` are removed at the next start; nothing else is touched. If you skipped the last
> two releases, Linux also moved to the built-in driver.

## Security considerations

- **One owner per floor, no third-party binary.** After X every floor runs on facts our driver
  read, and no Computer Use path runs a file from the data home; the decisions entry keeps that
  true.
- **The seal holds while our files can exist.** The gateway hashes the binary, then runs it by
  path, safe only because the leaf is READONLY to the agent (`exec_ready_binary` in `install.py`).
  An older build beside the new one still does that, so the rows stay while a tree can exist,
  then guard the check record; `TestTheReconciliationIsComplete` keeps them pinned.
- **One narrow new writer.** The cleanup removes only the listed files, follows no link, never
  touches the keystone. Stripping `driver` from keystones was rejected: a second writer of a
  governed ceiling could clobber a pending edit.
- **No second switch.** A retired `upstream` does not keep macOS off; `enabled` is the one row.

## Alternatives considered

- **Keep both drivers and `driver` for good**: two owners per floor and a third-party binary
  forever. **Keep it only on Windows**: `auto` never selects it there and nothing writes
  `upstream`, so the runtime would stay for a hand edit. Both rejected.
- **Build on #25222 as is.** Its Python dependency and in-gateway ctypes Xlib calls let a native
  fault take the gateway down, unbounded. Our driver uses stdlib X11 and D-Bus wire clients; what
  #25222 learned carries over, credited. **Portals now**: a restore token needs a new hidden
  leaf, an unattended run has nobody to consent, and the design is #25230's. Not now.
- **Flip and retire in one PR** leaves no fallback on unproved desktops. **Leaving the files and
  rows** strands one or the other: a read-only tree defeats a plain delete, a held handle blocks
  one on Windows. Both rejected.

## Deferred alternatives

This RFC licenses nothing here; a proposal goes through its own review.

- **A menu bar in the macOS `computer_get_state` tree.** The tree stays window-scoped; the
  open-source project's macOS tree lists the bar and points to two verbs our contract lacks.
  Reopen only when an issue records a macOS task needing a menu command with no key equivalent
  or in-window control, and a run on macOS 15 and 26 with an AppKit, an Electron and a Catalyst
  app shows that pressing a bar item opens its menu, a re-walk lists its items under the bar
  without moving the window's indices, pressing an item by index runs it, and Escape closes it.

## Recorded elsewhere

Neither changes a default and this RFC licenses neither; the spec records each with its PR.

- **Wedged native calls.** No per-target single-flight gate: a dispatch pool of its own, and on
  Windows UI Automation's call timeouts if a real machine shows they apply, contain a stuck call.
- **macOS desktop session.** One module reads the window server's session dictionary; setup and
  one dispatch refusal (gated per verb on a base run) use it. `status()` and
  `kirocrew computer doctor` are unchanged, and no keep-awake code is added.

## Related work

- **#17514** stays as it is. Since a maintainer's comment of 2026-11-29 its scope is native
  Wayland windows' tree and the reason shown when the accessibility bridge is off; only PRs that
  deliver that declare it.
- **#25222 and #25230**, by another contributor, are prior art: a Linux AT-SPI and X11 driver
  (for #25221) and the Wayland portals RFC. Every Linux driver PR credits #25222 and its author;
  one that closely follows a function of theirs carries a `Co-authored-by` trailer. Neither PR
  is pushed to or closed here.
- **#40207** carries remote Computer Use. Its head of 2026-12-08 describes Linux as main has it,
  keys its `auto` rule on `detect()` in `driver_runtime/session.py` answering `none`, and adds
  `remote` to `DRIVER_CHOICES`. F changes the Linux answers; that `detect()` is now
  `desktop_session.detect(platform, linux=...)` with its kinds, `none` included, and X retires
  the key. This RFC decides nothing for remote; open question 1 holds a suggestion, and #40207
  owns the rule.

## Open questions

Acceptance settles each proposed answer unless the maintainer says otherwise; a phase waits for
the questions that block it.

1. **#40207's selector** (blocks X only if #40207 lands first with `remote`). Proposed: no key;
   an attached Mac wins while attached and the native driver answers otherwise. Failing that,
   remote gets a key that RFC names, never `driver`.
2. **A real input seat** (blocks F). No proof image has one. Proposed: the named loss plus the
   hatch is enough, and a real-seat measurement is not a gate.
3. **A real desktop** (blocks F). Proposed: a real Xorg desktop that will not install is a
   recorded gap, not a blocker.
4. **A standing issue** (blocks X). Proposed: while an issue shows a desktop native cannot serve
   and the hatch can, X waits a release at a time; a maintainer may instead ship X, loss named.
5. **The note's reach** (decides X's note). Proposed: two releases of setup text, the guide and
   the announcements reach Windows `driver: upstream` users; no banner.
