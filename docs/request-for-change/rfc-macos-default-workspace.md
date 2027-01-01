---
title: One macOS default workspace, with a one-time pin for installs on the old volume
summary: "Nothing built; it changes no code. Answers [#45254](https://github.com/kirodotdev/KiroCrew/issues/45254). Verified at `9d31010e63`: on macOS `_default_workspace_base()` (`config/paths.py`) returns `/Volumes/workplace` whenever that is a directory, so with no saved `workspace_dir` the workspace root depends on mount state, and the saved-root boot wait from #45648 does not cover it. Proposes `~/workplace` as the default on every platform, with a one-time no-clobber pin of `/Volumes/workplace/kirocrew-workspace` into `workspace_dir` for an install with no saved path where that folder exists. The pin holds only once a save succeeds. Until then the install stays unpinned and still moves to `~/workplace` on a boot where the volume is missing."
status: draft
author: neilieva
created: 2026-12-06
last-audited: 2026-12-07
audited-at: 9d31010e63
doc-pr: null
implementation-prs: []
tracking-issues: [45254]
supersedes: []
superseded-by: []
---

# RFC: One macOS default workspace, with a one-time pin for installs on the old volume

**Status:** draft. Nothing is built yet. Code references are at `9d31010e63`.

## Summary

On macOS the default workspace root depends on whether `/Volumes/workplace` is a
directory when it is resolved. This RFC makes `~/workplace/kirocrew-workspace`
the default on every platform. An install with no saved `workspace_dir` that has
`/Volumes/workplace/kirocrew-workspace` gets that path saved by the first call
that finds the folder and can save. From then on the volume folder is its saved
root, and a boot where the volume is missing gets the saved-root boot wait from
#45648 before the usual fallback.

## Motivation

`_default_workspace_base()` (`src/kiro_crew/config/paths.py`) returns
`/Volumes/workplace` on macOS when it is a directory and `~/workplace`
otherwise. `workspace_root()` (`config/loader_locations.py`) uses it whenever
`KIROCREW_WORKSPACE` is unset and no path is saved in `workspace_dir`.

Two things write `workspace_dir`. The full `kirocrew setup` wizard writes it
(`_setup_workspace_dir` in `cli_setup.py`). A full-replace archive import can
install the archive's saved path (`_plan_workspace_dir` and
`_workspace_dir_verdict` in `portability.py`), but only when it names a folder
inside the importing computer's home. A grep of `src/` and `website/` for
`_workspace_dir_file` and `"workspace_dir"` finds no other writer. The other
hits read the file, list it for export, or rewrite an archive's staged copy.
`install.sh` runs `setup --agent-only`, which skips the wizard's workspace step
(the agent-config step of `install.sh`, and `_setup_impl` in `cli_setup.py`),
and a grep of `website/electron/` finds no call to `kirocrew setup`. So a
desktop-app install, or an `install.sh` install, has no saved path unless
someone ran the full wizard or imported an archive that carried one.

On those Macs an unmounted or late-unlocking volume sends that boot's task
runner to `~/workplace/kirocrew-workspace`, and nothing logs it. #45648's boot
wait doesn't help, because it waits only for a saved root
(`pending_saved_workspace_root()` returns `None` when nothing is saved). A new
install also gets a default chosen by a volume name the user never picked.

## Goals

- One documented default on macOS that doesn't depend on mount state.
- An install whose volume folder exists keeps it as its saved root once a call
  has saved the pin, and gets the saved-root boot wait from then on.

## Non-goals

- Moving, copying or deleting any workspace data.
- Changing what happens when a saved root is still missing after the boot wait.
  `workspace_root()` falls back to the default with a warning
  and that stays as it is. A `~/workplace` link
  to an unmounted volume still stops that boot.
- Changing how a non-absolute saved path is handled. It still falls back to the
  default (`_resolve_workspace_root()`), whose base becomes `~/workplace`.
- Changing where dashboard chats start (`<data home>/workspace`). #41374 kept
  that folder separate from the setup folder on purpose.

## Design

1. `_default_workspace_base()` returns `~/workplace` on every platform.
2. A new helper, the legacy check, returns `/Volumes/workplace/kirocrew-workspace`
   on macOS when that path is a directory (`is_dir()`, as
   `_default_workspace_base()` checks today), and `None` otherwise.
3. In `workspace_root()`, on the branch with no override and no saved path, a
   path from the legacy check is saved first when `create=True`, in the same
   `path + "\n"` form setup writes. Then it is resolved like any saved root, so
   if the volume goes away between the check and the resolve, the usual
   saved-root fallback applies. A read-only caller (`create=False`, such as
   doctor) resolves the same path and saves nothing.
4. The save never replaces an existing file. It writes the path to a temporary
   file named `workspace_dir.<random>.tmp` in the same folder, flushes it and
   calls `os.fsync` on it so a crash after the link doesn't leave a blank pin,
   and hard-links it to `workspace_dir`. The temporary file is removed whether
   the link succeeds or fails. The link fails if `workspace_dir` exists, and a
   reader never sees a half-written pin. A crash can leave a temporary file
   holding at most the constant path. Nothing reads it, so it is harmless and
   stays until someone deletes it. If the link fails because the file exists,
   `workspace_root()` reads it again. A non-empty path, such as one
   `kirocrew setup` or an import finished writing in the meantime, is resolved
   and returned. A file that reads as blank or can't be read is left alone, the
   legacy path is returned without a save, and one warning per process names the
   file so the user can fix or delete it. Setup truncates the file before it
   writes (`write_text` in `_setup_workspace_dir`), so a call in that moment can
   warn about a file that is fine by the next call. The implementation PR may
   make setup write through a temporary file and a rename instead, which removes
   that case for setup. An install with a lasting blank file stays unpinned, as
   in step 5. A `create=False` caller never saves and never warns. An import
   that installs a path moves an existing `workspace_dir` file aside, a pin
   included, and creates the new one only if the name is free
   (`_backup_and_copy` in `snapshot_restore.py`, and its pinned branch in
   `snapshot_restore_files.py`). From then on `workspace_root()` reads the
   imported path from the saved branch, so the legacy check doesn't run and
   the install isn't pinned. If the legacy check saves a pin during the
   import, after the old file is moved and before the new one is created, the
   import's create finds the name taken, and the import stops with an error
   instead of writing over it.
5. Any other save failure, such as a read-only data home or one on a filesystem
   without hard links, logs one warning per process. `workspace_root()` still
   returns the legacy path and tries the save again on the next call. Such an
   install stays unpinned until a save works, so it still moves to `~/workplace`
   on a boot where the volume is missing.
6. When `~/workplace/kirocrew-workspace` also exists and is a different folder,
   the save logs one warning per process naming both folders. The two are
   compared by real path, so a `~/workplace` link to the volume doesn't count.
7. Once a non-empty path is saved, `workspace_root()` reads it from the saved
   branch and the legacy check no longer runs for that install.
8. `kirocrew setup` shows a saved path as its default, as it does now
   (`_setup_workspace_dir`). With no saved path it shows the legacy path when the
   legacy check finds one, so pressing Enter keeps the volume folder.
9. `_home_runs_file()` keeps `/Volumes/workplace` in its base set on macOS
   (`taskrunner_parts/run_registry.py`). Without it, a `KIROCREW_HOME`
   override home whose task runner folder is on the volume would switch from
   `runs-<id>.json` to the shared `runs.json` and stop reading its own runs.

The legacy check isn't tied to an upgrade. Any install with no saved path that
finds the volume folder and can save adopts it, because nothing on disk tells an
old install from a new one. When `/Volumes/workplace` exists but has no
`kirocrew-workspace` inside, there is no workspace folder at the old default path
to keep. No pin is saved, and the install uses `~/workplace` like a new one.

## Migration and rollback

The implementation ships as one PR after this RFC is accepted. Its exit
criteria are the assertions in the test plan.

The pin is the migration. If the volume is unmounted when the upgraded build
first runs, calls use `~/workplace` until one finds the volume folder and saves
the pin, which can happen later in the same boot. Work started before that stays
in `~/workplace/kirocrew-workspace`. Those runs aren't listed on boots that use
the pinned volume folder, and the warning from Design step 6 names both folders
so the user can find them.

After the pin, an unmounted volume at boot gets the 15-second wait the
maintainers approved for saved roots
([#45253 ruling](https://github.com/kirodotdev/KiroCrew/issues/45253#issuecomment-7309111720),
`docs/decisions/2026-12-01-the-gateway-boot-waits-briefly-for-a-saved-workspace-that-is-not-mounted-yet.md`).
`pending_saved_workspace_root()` treats a saved root as "not there yet" when an
ancestor can't be written (its docstring in `config/loader_locations.py`). On
the Mac this was checked on, `/Volumes` is owned by root with mode 755, so the
gateway user can't create `/Volumes/workplace`. If the volume is still missing
after the wait, the usual saved-root fallback applies, and that boot lists the
runs under `~/workplace`.

The legacy check and the run-registry literal stay. Removing them later would
move any install that skipped every release with the pin, so that is left for a
separate decision.

Rollback is a revert. A pinned path is the folder the old code picked with the
volume mounted, so a reverted install keeps it as its saved root. A user who
wants `~/workplace/kirocrew-workspace` reruns `kirocrew setup` and types that
path. Deleting `workspace_dir` doesn't work while the volume folder exists,
because the next call pins it again.

## Backward compatibility

Every caller that reads the configured workspace root goes through
`workspace_root()`, so the task runner, run folders, subagent continuation, the
MCP gateway work dir and the upload and terminal roots all get the pinned path.
The implementation PR must list each of those callers as a `Reader:` line with a
test, as `docs/system-specs/common/take-away-changes.md` requires. The readers
this RFC changes or depends on:

- `config/loader_locations.py:workspace_root` (chat, cron, subagent) returns the
  pinned path, or `~/workplace/...` with no legacy folder.
- `config/loader_locations.py:pending_saved_workspace_root` is unchanged. It
  returns a pinned root whose volume is missing, so the boot wait applies.
- `taskrunner_parts/run_registry.py:_home_runs_file` keeps the volume in its set.
- `cli_setup.py:_setup_workspace_dir` takes its default from the legacy check
  when nothing is saved.
- The scratch-root refusal in `config/paths.py`
  (`_validate_scratch_root_override`) is unaffected. It checks the default base
  and its parents only on Windows. On every other platform it refuses any
  override with "unsupported platform" before that check, so the macOS default
  never reaches it.

A grep of `docs/decisions/` for `Volumes`, `kirocrew-workspace` and "default
workspace" finds only the saved-root boot-wait entry, so no recorded decision
covers the macOS default.

## Security considerations

The saved path is a constant, not input. It goes to a file `kirocrew setup`
already writes, under the data home. Snapshots keep `workspace_dir` host-local
(`snapshot_components.py` lists it as host-local), so a restore never installs
it. A full-replace import installs the archive's saved path only when it names
a folder inside the importing computer's home (`_workspace_dir_verdict` in
`portability.py`). A `/Volumes` pin is outside the home, so the import doesn't
install it and leaves the importing install's `workspace_dir` as it was. A pin
isn't installed on another machine.

## Alternatives considered

- A doctor or startup warning that leaves config alone. The data-home move used
  this, but only because no supported install had old data to move
  (`docs/system-specs/modules/config.md`, "Data Home Location"). Here real
  installs keep their task runs and run folders under the old root. With the new
  default and only a warning, those runs drop out of the list on the first
  upgraded boot. The repo's practice for a changed default is to keep existing
  installs where they were (#18342, #41204).
- Pinning every install, `~/workplace` included. That turns a default into a
  stored value nobody chose, the ambiguity the
  `config/superseded_defaults.py` module docstring describes. A later default
  change would then need its own migration.
- Pinning only at gateway boot. CLI commands resolve the workspace without a boot,
  so one of them could resolve `~/workplace` first.
- Skipping the pin when both folders exist, which the issue first suggested.
  Today's code picks the volume in that case. With the probe gone, skipping the
  pin would move exactly those installs to `~/workplace`, away from their task
  runs.
- Putting the default beside `config_dir()`. `<data home>/workspace` is already
  the dashboard chat folder.

## Test plan

- `workspace_root()` with no saved path and no legacy folder returns
  `~/workplace/...` and saves nothing. With a legacy folder it saves the volume
  path and returns it. With `create=False` it returns that path and saves nothing.
- If the volume folder disappears between the check and the resolve, the saved
  pin falls back like any saved root.
- A failed save logs one warning per process, returns the path, and the next call
  retries.
- A path that setup or an import wrote before the link is never replaced, and
  that same call returns it. A blank `workspace_dir` is left alone,
  and the call returns the legacy path with one warning per process.
- With two different folders present, the save logs one warning naming both.
  With `~/workplace` a link to the volume, it logs nothing.
- `pending_saved_workspace_root()` returns a pinned root whose volume is missing,
  and after the wait `workspace_root()` falls back with a warning.
- Setup with no saved path and a legacy folder shows it as the default and saves
  it on Enter.
- `_home_runs_file()` still picks `runs-<id>.json` for an override home on the
  volume.
- One test per `Reader:` line in the implementation PR, showing that caller gets
  the pinned path.
- Update `test_macos_prefers_volumes_then_falls_back` and
  `test_macos_uses_volumes_when_present` in `test/test_config_paths.py`, and
  `test_a_volume_mounting_later_keeps_the_name_a_restart_reads` in
  `test/test_taskrunner_atomic_persistence.py`. Update the text that describes
  the old default: the comment above `_WORKSPACE_DIR_NAME` in `config/paths.py`,
  the `workspace_root()` docstring, the comments in `_home_runs_file` and
  `_load_runs`, the "Workspace Root" section of
  `docs/system-specs/modules/config.md` (its resolution order, where setup is no
  longer the only writer, and its macOS row), and the "Runs Persistence" section
  of `docs/system-specs/modules/taskrunner.md`.

## Open questions

None.
