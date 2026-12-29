# Notes Module

## Overview

Notes (`md-notebook`, display name "Notes") keeps a markdown notebook inside a git
repository. Kiro Crew ships no copy of it: every host runs the tree its adoption pin names
(`apps/adoption-pins.json`, [app-kit-platform.md § 33](app-kit-platform.md#33-former-built-in-adoption)),
`KiroCrewCaptain/kirocrew-app-md-notebook`, installed under `<crew-home>/apps/md-notebook/`
like any app. The app's routes, save guard, git behaviour, page and tests are documented and
tested in that repository (its `README.md` and `PORTING.md`); its backend reaches Kiro Crew
only through the public backend SDK and the proxy signature check (app-kit-platform.md
§ 40), so its pin carries `minAppSdkLevel` 21. A fix to the app lands there.
From release 1.0.5 its manifest sets `backend.signedPrincipal`, and its backend serves
every route but the health probes only to a principal claim that verifies as
`owner-session` (app-kit-platform.md § 24), answering 403 `owner_required` otherwise.

The pin row carries the deleted copy frozen (`deletedCopy`: its `permissions`, `grants`
and `credentialMasks` `["state/"]`), so a host that never adopted adopts with the grants it
would have had, the tool gate and the sandbox keep fencing `data/state/` before and after
adoption, and the rail keeps `/md-notebook` with the `NotebookPen` glyph from the row's
`legacyNav`.

What stays in core, and is specified below, is core's own: the moves of the state out of
the layouts core created for the former built-in (`md_notebook_state`, through Notes' row in
`apps/legacy_state_moves`), and the sandbox masks, stubs and sweeps of those layouts. They go
when no supported upgrade path can still hold the old layouts.

## State Layout

The app keeps its vault clones under `<crew-home>/workspace/md-notebook/vaults/<id>/`
(attached vaults stay where the user has them). The state files live in
`<crew-home>/apps/md-notebook/data/state/`, the directory the app's manifest declares in
`credentialMasks` (`"state/"`, App Kit seam level 8,
[app-kit-platform §37](app-kit-platform.md#37-an-apps-credential-files-are-masked-by-its-own-manifest-seam-level-3)):

| Path | Contents |
| --- | --- |
| `vaults.json` | Vault descriptors. No secrets, but `localPath` is what sync runs git against, so the directory is masked and on the tool gate (through the pin row's frozen declaration and the installed one). |
| `pat` | GitHub token, chmod 0600, never echoed back to the UI (only a boolean is). 0600 alone does not isolate another process running as the same user, so the directory is masked and fenced. Cleared by writing an EMPTY file, never by `unlink`: the empty file is the reader's absent-equivalent. |
| `settings.json` | The auto-sync authorization bit, its cadence and the last-sync stamps. Written with `fsync`, so a rename from an unflushed page cache cannot discard an acknowledged toggle. |

The app's state writers stage their temp INSIDE this directory and rename it onto a name in
the same directory (`atomic_write(..., restrict_to_owner=True)` through the backend SDK), so
the publish never crosses a mount point. (An older layout kept the files
at `workspace/md-notebook/<name>`; under the Linux sandbox each was its own bind mount and
every state write failed with `EXDEV`.) The directory is masked as a whole, so a temp or
crash orphan holding PAT bytes is always covered, and a sandboxed child cannot rename
`apps/md-notebook/data` or any folder above it (the parent pins every hidden leaf gets,
`security.md`).

**The previous layout and its move.** The release before this one kept the same three
files in `<crew-home>/md-notebook-staging/`, a top-level directory core masked and handed
back to the then-shipped backend by name (`_APP_BACKEND_OWNED_LEAVES`, which is empty). That
directory stays masked and fenced and is handed back to no spawn.
`md_notebook_state.move_state_to_app_data` copies it into `data/state/` once, in the
gateway, after the legacy move below has sealed: each file's bytes there (or its
absent-equivalent) are written over whatever `data/state/` holds, so a file an agent
planted there before the directory was masked is replaced, never trusted; then the
directory is synced and `.moved-to-app-data` written in `md-notebook-staging/`, where no
agent can plant it, and only after that seal is the old PAT emptied in place, so a pass that
stops in between can never copy an emptied PAT over the moved one (a sealed pass empties a
PAT still left there). Every pass that reports the move done, a sealed one included, syncs
`md-notebook-staging/` first, so the backend starts only once the marker's name is durable;
a power loss can then never bring back an unsealed move that copies the old files over what
the backend saved since. The registry and settings copies stay, so an older build still
finds the vaults; what an older build does with the moved token is under **An older build
does not mask the moved token** below.

**This move waits for older sandboxes.** A sandbox's masks are fixed when it starts, and one
started by the previous build masks `md-notebook-staging/` but not `data/state/`, so it would
read the token the moment it landed there. The move therefore runs only in the gateway,
through Notes' row in `apps/legacy_state_moves` (`sealed_default_legacy_state`): at the
start of a record adopted from the wheel's pin, before adoption swaps the record (whether
or not Notes is enabled) and at every boot for a record adopted under pin trust; and only
while
`older_sandboxes.sandboxes_masking_only` names no live process that masks the old directory
and not the new one (or cannot read the process table). On Linux that is the kernel's own
record: each same-uid process's `/proc/<pid>/mountinfo` (each live thread's, when its main
thread has exited), which a confined process can neither
change nor hide, at every spelling of the data home. On macOS it is each same-uid process's
Seatbelt policy, asked through `sandbox_check` whether it may read each directory at the data
home's canonical spelling: one denied the old directory and not the new one, or whose answer is
unknown, holds the move. The policy is the kernel's and every child inherits it, so emptying an
environment or detaching does not shed it. On both, a process can exit between being listed and
being judged and leave a child the listing never saw, so each new snapshot is judged too, and a
scan answers "none" only once a snapshot shows nothing new it could not judge and every process the
previous one could not judge still there, unchanged; a table that keeps changing holds the move as
an unreadable one does. Windows
masks nothing in any build, so nothing waits there. While one is alive the token stays in
`md-notebook-staging/`, which every build masks, the gateway logs the pids, and Notes stays
off; every later start of the backend checks again. Spawn prep runs only the first move
(`sandbox_staging._migrate_md_notebook_legacy_state`) and, until the second seals, creates
the empty `data/state/` before each spawn so that every sandbox of this build masks it. It
never makes a `data/` while an install or keep-data uninstall holds the tree at
`apps/.md-notebook-data-tmp/` (the restore's rename would land inside it); the generic
materialiser makes `state/` inside the moved-aside tree then, and the move itself waits.
Adoption waits too: APPLY swaps the record onto its repository only once the move has
sealed, so an adopted backend never opens an empty `data/state/` while the state sits in
`md-notebook-staging/`, which it cannot read
([app-kit-platform §33](app-kit-platform.md#33-former-built-in-adoption), "A legacy state
move holds the swap"). A Notes backend that is not a record adopted under pin trust (a
third-party app under the name) gets neither the move nor the wait, so the token is never
written into its data directory.

**Legacy move.** `kiro_crew.md_notebook_state.migrate_legacy_state` moves real state from the
old bare names into this directory, in one pass. Sandbox spawn prep runs it first, the
adopted Notes backend's spawn runs it for a host with no sandbox wrap, and adoption runs it
before the second move through Notes' row (above). A failed pass in spawn prep is
logged and the spawn goes on: the stubs planted right after keep every bare name masked, so
no agent can plant state for a later pass to promote. The Notes backend does not start until
the pass is sealed, so no backend write can race it, and passes hold
a lock (`.migrating`) from the marker check to the marker write, so two spawns never run
one at once. The pass reads each source once (regular file, no link followed) and writes
those bytes with `atomic_write` only over an absent or stub destination. It syncs this
directory, and only then empties the legacy `pat` in place (truncated through an
`O_NOFOLLOW` descriptor, never unlinked, so a live namespace's mask stays on its inode); if
the sync fails nothing is emptied. A destination `pat` already holding the legacy bytes (a
pass stopped after copying it and before its seal) is not copied again, and the legacy `pat`
is emptied as after a copy, so the token does not stay at a second name. A legacy directory
reached through a link is sealed with nothing moved, because an agent could swap that link
for a directory of its own; Notes could not write state on that layout before either.
The pass ends by writing `.migrated`, which closes promotion for good. A copy that fails
stops the pass unsealed, so the next spawn copies it again (so does a source it cannot
read for a reason other than being absent), and a PAT with a second hard
link stops it unsealed too, so the hard-link check keeps refusing on it. Every unsealed
case is one where a data-home write is failing, the hard-link check refuses the spawn anyway,
or a concurrent pass is about to seal; until it seals, Notes stays off. The old bare names keep stubs where absent, so their masks always mount, and they
are not carved back.

**Rollback loses the PAT.** The move empties the legacy `pat` after copying it, so a build
from before this layout, which reads only the bare names, has no token; the user enters it
again. The registry and settings hold no secret and stay at their old names, so vaults and
settings survive the rollback. Deleting the PAT is deliberate: a copy left behind would keep
a token the user may later revoke on disk at a second name.

**An older build does not mask the moved token.** Every build before this one masks the bare
names and `md-notebook-staging/`, and none masks `apps/md-notebook/data/state/`: Notes'
manifest in those builds declares no `credentialMasks`, and builds from before that seam have
none to declare. Nothing of this build runs under an older one, so once the move to
`data/state/` has sealed, an older build installed over this one finds no token where it
reads one, and its agents can read `data/state/pat`. Kiro Crew ships no rollback
(`docs/build/release.md`, "Recovery: roll forward"). An operator who installs an older build
by hand deletes `<crew-home>/apps/md-notebook/data/state/pat` first, and revokes the token if
an agent of the older build ran before that.

**Re-upgrading does not move state again.** `.migrated` stays, so after upgrade, rollback
and upgrade again the build reads the state directory as it was at the first upgrade.
Vaults attached, settings changed or a PAT entered on the older build stay at the old bare
names (masked and fenced) and are not picked up; the user attaches them and enters the PAT
again.

## Sandbox

The app's manifest declares `"credentialMasks": ["state/"]`, so Kiro Crew's own sandbox
(the Linux namespace and macOS Seatbelt backends) masks `apps/md-notebook/data/state` as a directory at every tier, creates it before every Linux namespace
spawn when absent, and refuses a spawn when a link or a file sits at it; there, an agent's spawned
subprocesses cannot read the GitHub token or repoint a vault. The backend itself is a
sandboxed spawn and that directory's only reader, so exactly that one spawn gets it back:
`apps/backend.py` passes `app_declared_mask_targets()` as `extra_visible_dirs`, read from
the manifest of the code it executes (the installed tree's), the generic App Kit seam every
app uses. Every other spawn keeps the mask through the pin row's frozen `credentialMasks`
as well as the installed declaration. Core keeps no carve-out for Notes. `sandbox._CREW_HIDDEN_LEAVES` still masks the previous layout's
`md-notebook-staging` directory and the three old bare names under `workspace/md-notebook/`
(stubbed before every spawn), for a host that still holds them. A spelling that sits
beneath an independently masked directory is refused rather than carved, because carving it
would unmask that whole foreign tree.

Three properties keep the mask meaningful while the backend can create these files:

* **The masks are materialised before launch.** `mount(2)` cannot target an absent path and
  the launcher's hiding loops guard on existence, so an absent leaf would get no mask at
  all and a namespace spawned before the first vault attach would read the PAT saved after
  it. The declared `data/state` directory is created before every Linux spawn, with the
  folders above it, by the generic `_materialize_declared_mask_dirs`, which refuses the
  spawn when a link sits in its chain. The previous layout's directory is a direct child
  of the data home, so the shared `_materialize_maskable_dirs` creates it, and
  `_materialize_md_notebook_mask_targets()` puts each file's absent-equivalent document
  inside it (`pat` empty, `vaults.json` `[]`, `settings.json` `{}`), refusing the spawn for
  a non-regular file at a state name. A link at `workspace/md-notebook` (an
  operator who moved `workspace/` to another disk) DEGRADES instead of refusing: the whole
  `workspace/md-notebook` directory is masked (`_md_notebook_degraded_mask_dirs`), and
  `apps/backend.py` does not start the Notes backend (the row's start gate,
  `md_notebook_state.backend_start_refusal`), so nothing clones into the
  namespace-only stand-in and loses notes on restart.
* **Pre-upgrade orphans are swept.** Older writers staged beside the target, so a crash in
  that window could leave a PAT-bearing `*.tmp` at a name no mask covers. Every `*.tmp`
  direct child of `workspace/md-notebook` is such an orphan by construction — the app's
  writers stage in `apps/md-notebook/data/state/`, and note temps live beside their note
  under `vaults/<id>/` — so the sweep removes them. Because it DELETES, its guard is stronger
  than the materialiser's: the descent from the crew data home is ANCHORED and
  per-component, each step `open`ed `O_NOFOLLOW | O_DIRECTORY` relative to the descriptor
  above it, with every `lstat`/`unlink` issued against the pinned final descriptor. Opening
  the joined path would be unsound however carefully the chain was pre-checked, because
  `O_NOFOLLOW` constrains only the FINAL component: an intermediate directory swapped
  between check and open would redirect the whole descent and the sweep would unlink inside
  a tree the agent chose. A root whose descent fails is skipped, not escalated to a spawn
  refusal — skipping removes the hazard, while refusing would break every spawn on a host
  that merely symlinks its legacy home. It removes regular files only, exempts
  another spawn's `_CEILING_TEMP_PREFIX` in-flight temp, and refuses the spawn if an
  eligible orphan cannot be removed.
  Unlike materialisation this runs on BOTH launch paths, Linux and macOS: a Seatbelt deny
  covers the named leaves, never an arbitrary `*.tmp` sibling, so an orphan would otherwise
  stay readable on macOS forever. A removal is logged as a security event — the token in
  that file was readable by anything running as this user, so it should be rotated.
* **A skipped root has its whole `workspace/md-notebook` masked.** Skipping the sweep leaves
  the one thing the three bare-name masks cannot cover: an orphan whose name is neither `pat`
  nor a state file. So a linked chain adds the whole `workspace/md-notebook` DIRECTORY to
  the hidden set, on both launch paths, and a directory mask covers every name inside it.
  This is deliberately conditional rather than always-on: the directory also holds the
  vault clone data agents are MEANT to read, so masking it wholesale on a healthy host
  would hide the user's notes and defeat the app. Where it applies, `apps/backend.py`
  does not start the Notes backend, so the app is non-functional for that root and hiding the
  directory costs nothing that still works. The predicate is
  asked about a LEAF path, the same shape the carve-out filter passes, because it judges a
  path's parent chain: asking about the directory would miss a link at the directory itself,
  which is exactly the case the final-component refusal leaves unswept.

The agent-side file-tool gate (`security.is_sensitive_path`) fences the state directory and
the three bare names independently of the OS mask, so the agent's own reach through tool
calls is unchanged.

## Tests

`test/test_md_notebook_state.py` pins both moves, `test/test_md_notebook_real_sandbox.py`
runs the adopted tree's state writes and an agent's view inside the real Linux namespace
sandbox (the namespace-sandbox CI job), `test/test_sandbox_md_notebook_carveout.py` pins the
materialiser, the stubs and the orphan sweep and asks the lift an adopted backend gets
(`test/adopted_notes_helpers.py`), `test/test_legacy_state_moves.py` pins that adoption waits
for the state move (and runs it for a disabled app and for a record adopted under pin
trust), `test/test_app_backend_spawn_env.py` pins on which provenance the backend spawn
waits for it, and `test/test_core_md_notebook_decoupling.py` pins that no core module
imports the app and lists, with a reason each, the core strings that still name it.
