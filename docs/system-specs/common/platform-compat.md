# Cross-platform: route POSIX calls through `platform_compat`

Kiro Crew runs on macOS, Linux (x86_64 and ARM), and Windows (native). `fcntl`,
`termios`, `resource` and `pty` do not exist on Windows, and
**`os.kill(pid, 0)` TERMINATES the target there**: it is not a liveness probe.

`kiro_crew.platform_compat` owns one helper per POSIX call the codebase needs. Reach
for the helper, not the stdlib call, even in code you believe only runs on POSIX — the
import alone is enough to break a Windows install, and the failure lands at import time
in a module a Windows user cannot avoid.

`platform_compat` is the import and patch surface for every helper below; each of them
is defined in an owner module beside it. Import and patch every one as
`platform_compat.<name>`, and put new code for a family in the module that owns it.

- The cross-process file locks (`file_lock`, `flock_exclusive`, `acquire_lock` /
  `release_lock`, `try_acquire_lock`, `open_lock_file`, `open_create_or_existing`,
  `open_past_sharing_hold`, `probe_file_persistence`) live in `platform_lock_compat`,
  and the owner-only access
  helpers (`current_user_sid`, `process_owner_sid`, `local_user_id`, the two writability
  checks, `restrict_to_owner` / `restrict_dir_to_owner`, `make_owner_only_dir`,
  `mkdir_with_user_entry`) in
  `platform_owner_compat`. The facade forwards each of their names to that one owner, so
  a patch there lands on the owner. Those two read the platform flag, the lock modules,
  the clock, `ctypes`, the Win32 struct layouts and two shared constants from
  `platform_compat` when they run, so a patch of one of those there reaches them too.
- The rest is carved into `platform_compat_<role>` modules, each importing only the ones
  listed before it:
  - `platform_compat_bundle`: whether this process runs on the desktop app's bundled
    interpreter. It imports only what the interpreter has loaded, because the boot image
    asks it before any other module of the package;
  - `platform_compat_native`: the platform flags, the signal and process-creation
    constants, the Win32 struct layouts and the query-only process handle;
  - `platform_compat_proctable`: the kernel's process table read directly (macOS
    `libproc` and `sysctl`, Linux `/proc`): a pid's parent, state, argv, environment,
    CPU time and footprint, its children and group members, and who holds a file or
    its `flock`;
  - `platform_compat_runtime`: the UTF-8 environment and console, the re-exec and exit
    seams, the process alarm and the boot and awake clocks, the open-file limit,
    `strftime`, interpreter discovery and the launcher hops, the isolated argv a Python
    child is spawned with, Windows on Arm, and a saved command followed to the desktop
    app's current runtime (its lookup, `moved_bundle_command`, loads only when needed);
  - `platform_compat_links`: links and junctions, the first linked ancestor of a path,
    the extended-length prefix folded off a path before a containment comparison, the
    pinned directory that acts on its entries through its descriptor, and the opens that
    never follow a link at the final name;
  - `platform_compat_files`: permission changes that never raise, a tree removal that
    defeats Windows read-only files, the no-replace rename and directory publication, a
    path's mount identity, the log-tail and lock-sweep opens, owner access restored to
    every directory of a copied tree, the macOS TCC folders a home-rooted walk prunes,
    and the remote-volume, executable-file and read-only checks;
  - `platform_compat_trust`: system binaries resolved only from fixed directories, the
    environment allowlist, the Windows Known Folders and short names, whether another
    account can write a path, and launching the file manager or a default app (and
    whether the host can open one right now: its launcher, and on Linux a desktop
    session);
  - `platform_compat_liveness`: whether a pid is alive, a zombie or a thread-group
    leader, its process group, whether this process has a supervisor's child's
    shape, and its thread count, answered without a signal that acts on it;
  - `platform_compat_identity`: who a process is: its parent, image, command line and
    argv match, start identity and start time, owning user, the user at the other end
    of a unix socket, Linux namespaces and cgroups, and macOS sandbox;
  - `platform_compat_ancestry`: a process's whole chain of parents, other users'
    processes included, or an error where it cannot be read. Imported from its own path,
    not served by the facade;
  - `platform_compat_ports`: which process is behind a TCP endpoint: the peer of a
    loopback connection and the listeners on a port;
  - `platform_compat_descendants`: a process's descendants, walked from one snapshot of
    the parent map, with the bounds that keep a Windows Toolhelp snapshot finite;
  - `platform_compat_winproc`: exact Windows process handles, asyncio's handle
    duplicated for a tree anchor, the handles of a tree's descendants and the
    lineage-validated pid set they make (`windows_lineage_tree_pids`, read with those
    handles held so no member's PID is reused mid-read), closing a handle, and the Job
    object and main-thread resume a suspended child is bounded and started with;
  - `platform_compat_wintree`: the Windows process trees the gateway owns: the cleanup
    reservation, the owned spawn and its capture, the pending check, terminating an
    exact handle, the drains that retire a tree, and the members of the Job object a
    live tree keeps (`windows_tree_job_member_pids`: read under the registry lock,
    complete or None; `windows_tree_keeps_job` tells a failed read from no Job);
  - `platform_compat_kill`: ending processes: a pid, a group or a tree, the pinned
    variants, kill-and-reap and terminate-and-reap. It holds every public kill or reap
    helper and every call to `os.killpg`, `kill_pid` or `kill_process_tree` (pinned
    or not) in the family, the signal-0 group probe `pgroup_exists` included, because
    `test/test_kill_chokepoint_ratchet.py` exempts that one file;
  - `platform_compat_metrics`: resident and peak memory, heap trimming and the malloc
    arena cap, open descriptors, CPU time, process-subtree samples, and the host's
    memory, CPU load, memory pressure and power source (`power_source`).
    `proc_subtree_sample` reads `/proc` on Linux. On Windows it sums the members of
    the lineage-validated tree `descendant_termination_handles` returns (two Toolhelp
    snapshots, through `windows_lineage_tree_pids`), the walk
    `proc_rss_tree_mb_for_pid` reads too:
    `rss_kb` is the summed working sets in KiB, `jiffies` the summed
    `GetProcessTimes` in 100 Hz ticks. `procs`, `matched` and `pss_kb` stay at their
    sentinels there. A root that cannot be anchored, a recycled root PID or a failed
    enumeration measures the root alone, and no readable member reads `rss_kb=-1`.

  No carved module imports the facade. The facade installs `kiro_crew._facade_mirror`,
  so a write through it (`monkeypatch.setattr`, `mock.patch`) lands on every carved
  module that binds the same object, as it landed on the one module before the carve.
  Each of them that logs does so as `kiro_crew.platform_compat`.

The Cross-Platform Portability gate excludes `platform_compat.py` and the
`platform_compat_*.py` owners by name: they hold the POSIX primitives this layer exists
to name, so the gate's rules do not apply to them. Every other module directly under
`src/kiro_crew/` is scanned. Among its rules, an added UNINDENTED `import` of `fcntl`,
`termios`, `resource` or `pty` fails; an import behind a guard (`if
platform_compat.IS_POSIX:`, `try`/`except ImportError`, or inside a function) is
indented, so it passes.

This is the contract. The Windows install and runtime story a user follows is
[windows-install.md](../../guides/windows-install.md).

## Why a table rather than a rule

Half of these are not "the POSIX call is missing on Windows". They are cases where the
stdlib call **exists and answers wrongly**: it silently no-ops, it returns a
high-water mark where a live reading was wanted, its unit differs per platform, or it
follows a link planted at the name. A rule of the form "guard it with `IS_POSIX`"
produces exactly those silent failures, which is why the helper is named per call.

## The helper for each call

| Need | Use (`platform_compat`) | NOT |
|------|--------------------------|-----|
| Read a file another program may hold open | `open_file_for_shared_read(path)` returns a binary read descriptor (caller closes). A log reader uses it too, so the writer can rotate the log by rename during a read. Windows opens through `CreateFileW` granting read, write and delete sharing, so a file held with delete access (Word and Excel hold every open document that way) still opens, and this handle never blocks the holder's own rename or delete; a holder that does not share reading still refuses it with `winerror` 32 or 33, which the raised `OSError` carries. It follows a link at the name, as `os.open` does, so a caller that must refuse one checks the name first (the dashboard file viewer's `_open_rb_nofollow` keeps its `lstat` guard). Never use it to pin a path: the name can be renamed or deleted while the handle is held. On POSIX it is a plain read-only open. | `os.open` on Windows (the CRT omits `FILE_SHARE_DELETE`, so the open is a sharing violation while an Office app holds the file) |
| Tell a replace that failed because another program holds the destination open from one that is genuinely denied | `file_held_open_elsewhere(path)`, asked only after the replace failed, or after the open before it failed with `PermissionError`. On Windows a held destination fails `os.replace` with `winerror` 5, the same code an ACL or a read-only attribute gives, and a holder that shares nothing fails the open with no `winerror` at all. The helper opens the file once through `CreateFileW` with no sharing and closes it, and answers True only for `ERROR_SHARING_VIOLATION`. Anything else (it opened, access denied, not found, any error) is False. It writes nothing and never raises. Always False on POSIX, where an open handle never blocks a rename. A caller whose READ was refused passes `refuses_reads=True`: the probe then shares reads and writes as `open()` does, so a program that lets others read is no hold. The descriptor-pinned replace (`_pinned_replace`) uses it to answer `"busy"` instead of `"refused"` | reading every `winerror` 5 from a replace as busy (an ACL or read-only denial is persistent); an `os.open` probe (the CRT maps a sharing violation to `EACCES` and drops the `winerror`) |
| File lock | `file_lock(fd, exclusive=)` / `acquire_lock`+`release_lock` / `try_acquire_lock`, which reads every failure as not taken; `try_acquire_lock_or_raise` returns `False` only when another holder has the lock and raises the `OSError` of a filesystem that cannot lock, so a caller that retries on busy never retries forever. `GatewayLock.acquire` takes `gateway.lock` through `try_acquire_lock_or_raise`, so a home on a file system that cannot lock (a Windows `\\wsl.localhost` share answers `EINVAL`) refuses the start with a `LockFileError` that names the errno and asks for a local drive, while a lock another holder has keeps the held refusal. A bounded poll over `try_acquire_lock` (the panel, cron store, dashboard instance and session ledger locks) calls `lock_deadline_record.try_lock_at_deadline` once at its deadline, before it raises its "held" error: a refusal logs a WARNING `kind=cannot_lock` with the errno's name, a real holder a DEBUG `kind=held`, each naming only the lock file's name, and a lock taken on that last try is kept. Windows takes a byte-range lock on byte 0 (`msvcrt.locking`), acquired by spinning on the non-blocking code because msvcrt's own blocking code gives up with `EDEADLOCK`; the spin is bounded so a stuck holder is reported rather than waited on forever, and both platforms fail CLOSED past the ceiling. That range lock is MANDATORY, unlike POSIX advisory `flock`: while it is held, byte 0 is unreadable and unwritable through every other descriptor, including another descriptor of the holding process. So a lock descriptor is never written through — not even to place a byte for the range to cover, which a sibling's acquire turns into `EACCES` on the writer. A byte-range lock covers byte 0 of a ZERO-LENGTH file and still excludes every other descriptor and process, so a lock sidecar stays empty. On the event-loop thread the acquire is a single attempt on both platforms, and `flock` counts a sibling thread's descriptor as a competing holder, so a caller that must wait runs it through `asyncio.to_thread`; the refusal names the wait and the limit | `fcntl.flock`; writing a byte through a lock descriptor to make its range "lockable" |
| Open a lock file the sweep will lock AND unlink while held | `open_lock_file_for_sweep(path)`: `O_RDWR \| O_NOFOLLOW` on POSIX; on Windows it opens with `FILE_SHARE_DELETE`, so the held lock's file can still be unlinked | `os.open` (the Windows CRT omits `FILE_SHARE_DELETE`, so unlinking a held lock fails) |
| Create-or-open a lock sidecar race-safely | `open_create_or_existing(path, flags, mode, dir_fd=)` creates the name EXCLUSIVELY first and, when a sibling already made it, reopens WITHOUT `O_CREAT` so both hold the sibling's inode; never truncates; returns the raw fd the caller owns. `open_lock_file(path)` is the context-managed form for a plain lock file; `open_lock_file(path, create=False)` opens an existing one only and raises `FileNotFoundError` when it is absent, for a deleter that must not recreate what it locks. On Windows a `PermissionError` (another program holds the sidecar without write sharing) is retried off the event loop inside the budget `read_bytes_with_retry` uses, under half a second; a refusal that outlasts it raises as before, and POSIX makes one attempt. A leaf that vanishes between the two opens is a genuine `ENOENT` left to the caller. Every by-name lock-sidecar open under `src/kiro_crew` routes through it; the one standalone skill script that cannot import the package (`five-whys`) spells out the same two opens. `test/test_dir_fd_create_race_ratchet.py` refuses a new `dir_fd=` open whose flags carry `O_CREAT` without `O_EXCL`, and a by-name `os.open` of a lock-named path (the path expression or the enclosing function says `lock`) with the same flags; its `LOCK_ALLOWED` list carries a reason for each site left as it is | nonexclusive `O_CREAT`, which can return `ENOENT` on Darwin when two callers race to create the same absent name |
| Open a file you write AND lock, never through a link at the name | `open_create_no_reparse(path, mode)`: POSIX is `open_create_or_existing` with `O_RDWR \| O_NOFOLLOW` and no `O_NONBLOCK` (a lease break is waited out, as a plain open would); Windows is `win_open_no_reparse(path, directory=False, links_only=True)`, a `CreateFileW` read/write open-or-create with `FILE_FLAG_OPEN_REPARSE_POINT` and no `FILE_SHARE_DELETE`, refusing a link or junction with `ELOOP` (`win_fd_is_link` reads the name-surrogate bit of the opened handle's own reparse tag and fails closed), while a regular file carrying a non-link tag such as a cloud-files placeholder opens, and retrying a `PermissionError` as `open_create_or_existing` does (the decision-log append shares the open without `links_only`, refusing every reparse point). `win_open_no_reparse(..., append=True)` requests `FILE_APPEND_DATA \| FILE_READ_ATTRIBUTES \| SYNCHRONIZE` instead of `GENERIC_READ \| GENERIC_WRITE`, so the filesystem places every write at end-of-file: the kernel append the C runtime's `O_APPEND` only emulates with a seek then write; the exclude writer, the sub-agent cost log, the usage token shards and the injection receipts use it. `win_open_no_reparse(..., deny_write=True)` opens for reading and shares reads only, the hold that also stops an open for writing from WSL (`gateway_system_guard.py`). `open_file_no_reparse(path, links_only=True)` is the read-only counterpart. Never truncates; the caller still `fstat`s the descriptor for `S_ISREG`, since a directory, FIFO or socket at the name can open. To name who holds a lock on that file, pass the descriptor's `fstat` to `flock_owner_pid` / `pids_holding_file`, which accept an `os.stat_result` | `os.open(path, O_RDWR \| O_CREAT)` (follows a link at the name, and creates a dangling link's target); an `lstat` check before the open (a check-to-open window); `flock_owner_pid(path)` after a no-follow open (re-resolves the name, so it can name the holder of something else) |
| Liveness probe | `pid_exists(pid)` / `pid_liveness(pid)`; a PID outside the native range (an `OverflowError` on POSIX, wider than the Win32 DWORD on Windows) is unknown: `pid_exists` answers True and `pid_liveness` `PID_UNSIGNALABLE`. On Windows a failed `OpenProcess` reads dead only with `ERROR_INVALID_PARAMETER` (no process holds the PID) and alive with `ERROR_ACCESS_DENIED`; any other error code, and an exception from loading or calling `kernel32`, is unknown the same way | `os.kill(pid, 0)` (kills on Windows!); letting `OpenProcess` truncate an oversized stamp into another pid; reading every failed `OpenProcess` as a PID gone |
| Process-group liveness | `pgroup_exists(pgid)`; an out-of-native-range positive identity is unknown and therefore conservatively reads as alive, so persisted-state cleanup refuses it without aborting the rest of the sweep | `os.killpg(pgid, 0)` directly, or treating an oversized integer as a dead group |
| Whether this process runs as a supervisor's child (no terminal on stdin, inside its parent's process group, not its leader) | `supervision_shape_failure()`: `None` when it does, else `SUPERVISION_TERMINAL` (`os.tcgetpgrp(0)` answers), `SUPERVISION_OWN_GROUP` (it leads its group, or its parent's group differs or cannot be read) or, off POSIX, `SUPERVISION_NOT_POSIX` | `os.getpgrp()` / `os.tcgetpgrp()` / `os.getpgid()` outside the compatibility layer (absent on Windows) |
| Kill a process | `kill_pid(pid, sig)` | `os.kill(pid, sig)` |
| Send one signal to a captured identity, the caller owning the wait | `signal_pid_pinned(pid, start_id, sig)`: one signal through a pidfd held across the identity check; True when delivered, None when the target is gone or is another process now, False when refused, for pid 0, 1 or this process, and on every host but Linux. For a stop that gives a process its own shutdown budget before SIGKILL, which `terminate_pids_pinned` bundles into one grace: the detached pod backend (`pod/detached.py`) SIGTERMs a pod's gateway, waits the unit's `TimeoutStopSec`, then SIGKILLs it this way | `kill_pid` on a pid whose identity was read earlier; `terminate_pids_pinned` with the whole shutdown budget as its grace (a zombie the caller could reap holds it for the full budget) |
| Terminate a captured PID set without crossing PID reuse | `terminate_pids_pinned([(pid, start_id), ...], protected_pids=..., grace_secs=...)`; the caller supplies leaf-first identities, Linux opens a pidfd before each identity check and signals through it (the raw syscalls via `_process_group_supervisor` when the interpreter lacks the wrappers), every other host signals nothing, the filter drops protected and current PIDs, a call that delivered no SIGTERM returns 0 without the grace wait or SIGKILL, and the return value counts only confirmed exits or accepted SIGKILLs; a target that took the SIGTERM and that the SIGKILL attempt finds gone (`ESRCH` from the pidfd open or send, or its start id gone under the pin: exited but not yet reaped during the grace) counts as a confirmed exit | a bare PID list; checking an identity before opening its process handle; a numeric-PID fallback when pinning is unavailable; a raw Linux syscall number on any other kernel; waiting out the grace when no SIGTERM was delivered; counting SIGTERM delivery as confirmed termination; signalling a protected runtime |
| Kill a tree | `kill_process_tree(pid, sig)`; on Windows `taskkill /T /F` with the root's handle held; when the root could be opened and identified before it and taskkill exits 0 or 128 (no such process), the exact-handle drain then ends what that one-snapshot walk missed (a child started after it, the children of an exited root whose process object a caller still holds) or raises `OSError` saying what it could not confirm (a `TimeoutError` while the root itself still runs); a process whose parent below the root exited before the call is reached only through a tree Job: `assign_windows_tree_job` for an admitted tree, or `start_in_tree_job` for a child started in one, whose Job this call ends after taskkill and the drain, whatever they answered or raised, while the root's handle (which keeps the pid from naming another process) opened before taskkill holds the pid | `os.killpg(os.getpgid(pid), sig)`; `taskkill /T` alone |
| Stop a child whose TERM trap must run (an installer that restores what it moved aside) | `terminate_and_reap(proc, grace=…, reap_timeout=…)` — SIGTERM to the child's own group (read while its leader is alive), pipes drained for up to *grace*, then SIGKILL to whatever is left and `kill_and_reap`'s bounded reap; shielded against the caller's cancellation. A caller that walked the descendants first passes them leaf-first as `pinned=`: after the group SIGKILL each one still running gets SIGKILL by identity, and, when the stop falls back to `kill_and_reap` (the leader found reaped), before it. The group is read every 0.05 s from the SIGTERM on, and once it has read empty it is not signalled again. Windows, or a child that does not lead its own group: exactly `kill_and_reap`. `terminate_and_reap_sync(popen, grace=…)` is the blocking sibling for a `Popen` child writing to the caller's terminal (`kirocrew update`'s installer) | `kill_and_reap` (SIGKILL first, so the trap never runs) |
| Kill a group the caller CAPTURED | `kill_process_group(pgid, sig)` — group-addressed; the id must have been read while the group's leader was alive and identity-checked (`process_identity.isolated_group_of`), the broadcast/self guard refuses with `ValueError` instead of degrading to a pid, POSIX only | `os.getpgid(pid)` at signal time (a recycled pid names a stranger's group) |
| Kill a `Popen` child and its descendants | `kill_popen_tree(proc)` — for a child started in its own group (`start_new_session` / a new Windows process group); signals the group only while `proc` is unreaped, then `proc.kill()`, which polls first and so may itself reap a child that already exited; never raises. Collect the status through `Popen.wait()`/`poll()`, never a raw `waitpid` | `proc.kill()` alone (a grandchild survives); a group signal after `wait()` (the pid may name a stranger) |
| Stop a `Popen` child that shares the caller's process group, and its descendants | `terminate_popen_tree_pinned(proc, grace_secs=)` (POSIX) — reads the child's descendants first with `pinned_descendants(pid)` (each child's parent and start id from one kernel record, kept only while that parent is the process that listed it, so a pid recycled between the listing and the read drops out with its subtree; one `proc_child_map()` pass on Linux, `darwin_child_pids` per process on macOS; a child started in its parent's own clock tick is kept, which `process_descendant_identities` refuses as inconclusive); a child already reaped is left alone because its pid may name a stranger. It then calls `proc.terminate()` and stops the descendants leaf first: on Linux through `terminate_pids_pinned`, which holds a pidfd across each identity check and signal; a descendant that still matches its start id after that route (it could not be pinned: no pidfd), and every one on macOS, by pid right after its start id is re-read. One `grace_secs` bounds all of them; then `proc.kill()` for an unexited child (`TimeoutExpired` when it has not ended `REAP_TIMEOUT_SECS` later) and SIGKILL for a descendant whose start id still matches. A read that fails or raises stops the direct child alone. The script cron's MCP server stop (`cron_script_mcp.McpToolClient.close`) uses it: that server must stay in the run's group so the run's cancel and timeout reach it, which rules out `kill_popen_tree` | a group signal for a child without `start_new_session` (it reaches the caller's siblings); `proc.terminate()` alone (a launcher's child survives); reading descendants after the SIGTERM (orphans have lost their parent link); signalling a pid whose start id was not re-read |
| Run a child to completion with a `timeout` that bounds the call on Windows too | `run_killing_tree_on_timeout(argv, **run_kwargs)` — `subprocess.run` everywhere except Windows with a timeout and a piped stdout or stderr. There it spawns with `Popen`, and on `TimeoutExpired` kills the whole tree with `kill_popen_tree` (`taskkill /T` walks parent pids, so no new process group is needed), collects the output within `_POST_KILL_DRAIN_SECS` (5 s), and re-raises the same `TimeoutExpired`. Any other error out of `communicate` (a Ctrl-C, a read failure) kills the tree the same way before it propagates: killing only the direct child would leave a grandchild running. `run_limited`, `git_no_index_diff.no_index_diff`, the file panel's `api_file_diff` git calls and doctor's `kiro-cli --version` row spawn through it, as do the conductor's acceptance evaluator (`_exec` in both `accept_eval.py` copies) and the browser-recording skill's driver call (`_run_driver` in `record_browser.py`), each of which imports it lazily and falls back to `subprocess.run` when run standalone with no `kiro_crew` importable. Skill scripts that cannot import `kiro_crew` carry the same Windows arm themselves: the kirocrew-prepare-pr scripts' sibling `_bounded_run.run` (the timed runs of `preflight.py`, `prove.py`, `regen_shared.py`, `local_review.py`, `pre_push_gate.py`, `pr_status.py` and `_review_pushes.py`) and `check_fix_contract.py`'s `_run_captured`, each ending the tree with `taskkill /T /F` by absolute path. `stdlib_run_killing_tree_on_timeout` is the same call for a module that binds the stdlib's run once so another caller's stand-in for `subprocess.run` cannot answer it: `git_config_hooks`' hook-name scan, which every host-side git call over an agent-writable tree runs first | `subprocess.run(..., capture_output=True, timeout=N)` on Windows when the child can be a launcher (Git for Windows' `cmd\git.exe`, a `.cmd` or exe shim): the stdlib kills only the launcher, then waits with no bound until every descendant holding the pipes exits |
| Run a child to completion with a `timeout` that also ends its tree, while the child stays in the caller's process group | `run_stopping_own_tree_on_timeout(argv, **run_kwargs)` (POSIX) — `Popen` plus `communicate(timeout)` with the child left in the caller's group and session, so a terminal's Ctrl-C and hang-up and launchd ending the job's group reach it as they reach a `subprocess.run` child. On `TimeoutExpired`, or any other interruption of the wait, it stops the child's own tree with `terminate_popen_tree_pinned` and re-raises; the timed-out child's output is not collected. `capture_output` is taken; `input` and `check` are not. A set `stop=` (`threading.Event`) ends the wait the same way within `_STOP_POLL_SECS` (0.1 s): `cli_server._ensure_supported_node` sets it when its await of a node probe's worker thread is cancelled, because the cancel does not reach the thread and the interpreter's exit then waits for it. On Windows, and while `subprocess.run` is a stand-in, it is `run_killing_tree_on_timeout` and `stop` is not read. The node probes spawn through it: `cli._node_ok`'s and doctor's `node -v` (`host_probes._report_node`), and `cli._ensure_node`'s and `env.ensure_node`'s `bash ensure-node.sh` | `run_killing_tree_on_timeout(..., start_new_session=True)` for a child the terminal or the service manager must still stop: the new session cuts it off from Ctrl-C, hang-up and launchd's group stop, so a gateway that dies of one leaves the child running with no parent to time it out; `subprocess.run(..., timeout=N)` on POSIX, whose timeout kills only the direct child and orphans a shim's or script's descendants; `asyncio.to_thread` of the call with no `stop` set on cancel, which leaves a second Ctrl-C waiting out the child's timeout |
| Parent PID | `get_ppid(pid)` (Linux: `PPid:` through `read_proc_status_int`), or `parent_pid(pid)` from `read_proc_stat` where `None` must mean unknown. Every ancestor up to the top, or `OSError` for a gap: `platform_compat_ancestry.process_ancestry(pid)` (reads other users' processes on every platform, no depth limit) | a text read of `/proc/<pid>/status` (its `Name:` line is the raw comm) / libproc |
| Fields of `/proc/<pid>/stat` (parent, group, session, state, start ticks, RSS pages, CPU ticks) and `status` | `read_proc_stat(pid, proc_root=)` -> `ProcStat`, the reader new code uses: ONE bytes read, `comm` never decoded (any process may set it to arbitrary bytes through `prctl(PR_SET_NAME)`, and the kernel cuts a multibyte name at 15 bytes mid-character); `None` when the file is unreadable or the line has no `)`, otherwise each field is `None` on its own when its token is missing or not a number, and `ProcStat()` is the all-unknown reading. `cpu_ticks` is utime plus stime, so a caller differencing two reads takes the rate and the identity check (`start_ticks`) from one read. `process_age_secs(start_ticks, now=)` gives the age on the `boottime_now()` clock (`now` for a fixture's own `uptime`). `read_proc_status_int(pid, label)` reads one `status` number (`PPid`, `Threads`, `VmRSS`) from bytes. `linux_pgroup_members(pgid)` is a group's running members with each one's start ticks from the same read, and `linux_session_members(sid)` the same for a session (`darwin_session_pids(sid)` on macOS, which has no session listing: every process, filtered by `getsid`); `proc_child_map()` the whole host's parent edges; `linux_session_snapshot(sid)` a session's members and the host's parent edges from one pass, for a caller that needs both. Those host-wide passes read each `stat` through `_read_proc_file` (`os.open`, `os.read`, `os.close`): every syscall hands the GIL over, so on a gateway whose threads keep it busy the syscall count, not the kernel, sets the cost of a pass; `proc_child_map(session_members=True)` also lists each process under its session leader, for measuring a runtime whose leftover jobs were reparented to init (never for a signalling path). A caller that only measures (the RSS ceiling's map, the MCP footprint, the dashboard's session memory and its test-tree reading) asks `proc_walk_shared.measured_child_map` instead and takes a copy of a walk made under 2 s ago: each walked the whole host on its own, and on a 1161-process host that walk was on a busy thread in 5 of 13 event-loop stalls in a 2000-session run; a path that signals, the memory guard's included, always walks, and so does the footprint probe's search for the stub it has just started, which no earlier walk can contain. `_process_group_supervisor.py` runs as `python -I -S -c` and must stay stdlib-only, so it carries its own minimal bytes parse. The process-tree capture (`acp/runtime_process_tree.py` `_lean_start_id`) carries a second reader for one value, the start id: one bytes read of `/proc/<pid>/stat`, split and parsed by this module's own `_stat_tokens` and `_stat_token_int`, `None` unless the parent and start-ticks tokens both parse, as `get_process_start_identity` answers; it answers only while `get_process_start_id`, `get_process_start_identity` and `read_proc_stat` are the stock functions. `test/test_process_tree_lean_readers.py` (`test_start_id_lean_equals_stock`, `test_real_processes_read_the_same_both_ways`) goes red when the stock rule moves without it. `comm` is read as bytes and decoded with `surrogateescape` or `replace` (`linux_process_name`, the terminal title), and a `status` read that needs more than one number decodes with `errors="replace"`. `test/test_proc_bytes_reads_gate.py` rejects a strict text read of `stat`, `status` or `comm` in `src/kiro_crew` wherever it can follow the path (a literal, a join, or a name bound in the function, an enclosing one or the module; not a leaf passed in as an argument) | `read_text` on the stat or status file (a comm that is not UTF-8 raises `UnicodeDecodeError`, which an `except OSError` does not catch and an `except ValueError` reads as "gone"; a strict ASCII decode fails on any non-ASCII name); splitting before the LAST `)`; one read per field (a recycled pid can answer the second) |
| Session process identity | `get_process_start_id(pid)`; Windows uses query-only creation FILETIME, Linux start ticks, macOS libproc microseconds with a `sysctl KERN_PROC_PID` fallback for a zombie (libproc refuses one; the kernel's zombie list still carries the same `p_start` instant) | caller-supplied PID or a bare PID without its creation identity |
| Reboot-unique process identity | `process_incarnation_id(pid)`; Linux start ticks plus boot UUID, macOS libproc microseconds, Windows creation FILETIME; `None` when unavailable. `own_process_start_time()` caches this for the caller's lifetime. | bare boot-relative start ticks for a record that survives reboot |
| Listener-owner ancestry | `process_descendant_identities(pid, candidate_pids=...)` returns each PID, PPID, start token, and its `ATOMIC` or `LSTART` source. Rechecks use `process_start_id_for_source` and never fall across encodings; an unavailable capture source is inconclusive. Before the POSIX fallback filters stable rows, it derives the root subtree from the first `ps` snapshot and requires every one of those rows to be unchanged in the second; any missing, reparented, or re-identified subtree row returns `None`, while unrelated rows may churn. The shared tri-state process-start comparator accepts strictly later, excludes strictly earlier, and treats equal coarse or unparseable order as inconclusive. A discovered parent must keep the same identity across its child-list read. Every child named by that read must still have a readable identity and the same parent. A changed parent, vanished child, or reparented child makes the whole walk return `None` rather than a completed partial result. On Windows each candidate-to-root chain must also keep the same PIDs, creation IDs, and edges across two Toolhelp snapshots, while unrelated siblings may churn. `created_after` remains a numeric-only Boolean wrapper over that core for its pod and harness callers | requiring the whole process tree to remain unchanged, accepting a bare descendant PID, filtering unstable root-subtree rows into a completed partial result, comparing an `lstart` capture with atomic ticks or microtime, treating same-second fallback timestamps or a changed/vanished task as foreign, or maintaining a second comparison implementation |
| macOS zombie state | `darwin_pid_is_zombie(pid)` (`True` / `False` / `None` unreadable; a pid the kernel does not list reads `True`); `darwin_kinfo_proc(pid)` for the record with its start id; `darwin_pgroup_members(pgid)` lists a process group with each member's zombie flag | `pid_exists` as an exit oracle (a zombie is alive to it); `pgroup_exists` as an empty-group oracle (a retained zombie leader keeps it true); `proc_pidinfo` on a zombie |
| Zombie state, cross-platform | `pid_is_zombie(pid)` (`True` / `False` / `None`): Linux reads the state field of `/proc/<pid>/stat` after the last `)` (`Z`, or `X` for a process being torn down), macOS defers to `darwin_pid_is_zombie`, Windows and an unreadable pid answer `None` — the "is it still RUNNING" question a survivor check asks beside `pid_exists` (a signalled child sits in the zombie state until it is collected); never signals | `pid_exists` alone as a running-vs-exited oracle; reading the state before the first `)` (a comm may contain spaces and parentheses); treating `None` as "not a zombie" |
| Linux execution-boundary equality | `process_namespaces_match(pid, reference_pid)`; compares user and mount namespace inodes with incarnation checks; `None` on unreadable or unsupported platforms | absent current ancestry as proof that a process is unconfined |
| Linux owner check on a kernel without user namespaces | `process_mount_namespaces_match_without_user_namespaces(pid, reference_pid)`; only when `/proc/self/ns/user` is absent (`FileNotFoundError`: the kernel lacks `CONFIG_USER_NS`, so no process holds a private user namespace) it compares the two pids' mount namespace inodes in the same incarnation bracket; `None` off Linux, on any kernel with user namespaces, and on any unreadable or recycled process. Use it only as the fallback after `process_namespaces_match` answers `None` in the local-owner check (`member_memory_auth._verified_host_process`); `process_namespaces_match` stays the confinement predicate | calling it as a confinement verdict (`sandbox_spawn`); treating a `PermissionError` on `ns/user` as "no user namespaces" |
| Where a process's user namespace sits against this process's, before a server it listens for is used | `user_namespace_relation(pid)`: `UserNamespaceRelation.SAME` for this process's own user namespace, `DESCENDANT` for one nested below it, `OUTSIDE` for an ancestor or another branch (the kernel ends the `NS_GET_PARENT` walk with `EPERM` there), walked at most `USER_NAMESPACE_WALK_LIMIT` levels; `/proc/<pid>/ns/user` is read with the process pinned by a pidfd where the kernel has `pidfd_open` and by its start id either way, and `SAME` where the kernel has no user namespaces. A caller that already holds a pidfd of the process it means passes it (`pidfd=`, still the caller's to close) and the pin is that pidfd, so the number reads as that process or as unknown, never as another that took the number; `proof=` is asked inside the pin whether the process at the number is the one meant, and `False` is `None`. The kernel opens the namespace only for a caller allowed to ptrace the process; where that open fails with `EACCES` or `EPERM`, `/proc/<pid>/uid_map`, which has no ptrace check of its own (a `/proc` mounted with `hidepid=` puts it behind one for a reader outside the mount's `gid=` group, and the answer is `None`), is read inside the same pin instead: a map byte-identical to this process's own is `SAME_MAP` (this namespace, for a process that is not dumpable or holds capabilities this one lacks; where this namespace maps one uid to itself, another mapping it the same way reads so too, and so does one below whose map a writer holding `CAP_SETUID` over this namespace copied), one extent counting 4294967295 uids is `OUTSIDE` (the initial namespace, read from inside a container), and every other map is `None`. `None` off Linux, for a bad pid, and on any other read that fails, a walk past the limit, a process that ended or a pid reused while it was read: a caller must refuse on `None`. `desktop_peer` reads it for a listener of this uid and uses `SAME`, `OUTSIDE` and `SAME_MAP` by name | comparing `readlink` of two `ns/user` links to decide nesting (equal links prove only `SAME`); treating `None` as a match; treating a refused open as proof the process is outside this namespace's subtree |
| macOS inherited sandbox state | `process_is_sandboxed(pid)`; read-only Seatbelt query with an incarnation check; `None` on errors or other platforms | treating an unavailable query as unsandboxed |
| macOS sandbox file-read permission | `process_can_read_under_sandbox(pid, path)`, `path` a trusted absolute path; queries Seatbelt without opening the file, checks incarnation before and after, and returns `None` on unknown | treating all sandboxed processes as either private or Global; a query error as a grant |
| Loopback TCP caller PID | `get_tcp_peer_pid(sockname[:2], peername[:2])`; unique ESTABLISHED reverse IPv4/IPv6 tuple, failure is unknown. Linux maps the kernel socket inode to process FDs. It first asks the kernel to list the ESTABLISHED sockets between the two ports (`sock_diag.established_inode`) and takes the inode only when the list is whole and exactly one socket has both endpoints, a nonzero inode and no bound device. With no such answer it reads `/proc/net/tcp{,6}`, again (up to three passes in all) while a pass finds no matching row, because the kernel's page-by-page read can skip a live row; macOS uses trusted system lsof; Windows uses the owner-PID table. `get_tcp_peer_pids` takes the same endpoints and names every readable owner, for a caller whose socket is shared after a fork. Offload this probe; prefer Unix peer credentials where available. | HTTP headers, a listener's PID, or matching only a port |
| Match process cmdline | `process_matches(pid, needles)` | `/proc/<pid>/cmdline` / `ps` |
| Read Linux process name | `linux_process_name(pid)`; exact kernel `comm`, `None` off Linux or on an unreadable/empty value. Fixture tests may pass `proc_root=`. | reading `/proc/<pid>/comm` outside the compatibility layer |
| Compare process cgroups | `process_cgroups_match(pid, reference_pid)`; compares stable unified cgroup v2 membership and returns `None` off Linux, on cgroup v1, on unreadable/changing membership, or when identity is otherwise inconclusive. Fixture tests may pass `proc_root=`. | comparing one `/proc/<pid>/cgroup` read without stability rechecks |
| Process start time (PID-reuse guard) | `process_start_time(pid)` | `/proc/<pid>/stat` / `ps -o lstart=` (both answer `None` on Windows, so the guard silently never confirms) |
| This process's effective uid, to derive a per-user path from (`/run/user/<uid>/bus`) | `effective_uid()`: `os.geteuid()` on POSIX, `None` on Windows, which has no uid; a caller reads `None` as "no such path on this platform" (`github_runner._user_bus_socket_candidates` then offers no uid-derived candidate and the provider CLI child gets no `DBUS_SESSION_BUS_ADDRESS` at all; `unchanged_file.already_holds` compares it with a file's owner and reads `None` as "not this user's file", so the write goes ahead) | `os.geteuid()` / `os.getuid()` reached directly (neither exists on Windows, so the import-time or call-time `AttributeError` takes the whole builder down); formatting a guessed uid into the path |
| Build or split a path that names a place on the Linux desktop, in code a test or the setup document computes on every host: a compositor socket from `XDG_RUNTIME_DIR` and `WAYLAND_DISPLAY`, a program name cut from a Linux command line | `posixpath.join` / `posixpath.basename` (`linux_session._wayland_compositor` and `x11_discovery.discover` join one socket the same way, `linux_session.server_argvs` cuts the name); a file the code opens under a root the caller passes (`proc_root`, `socket_dir`, an X server's `-auth` file) keeps `os.path`, the spelling of the host that opens it | `os.path.join` on the Linux names (on Windows it joins with `\`, so a reader keyed by the socket path finds nothing there and the document that host computes differs); `os.path.basename` on a Linux command line (it also splits at `\`, which a Linux file name may hold); `posixpath` for a host file the code opens (a Windows `C:\...` path then reads as relative) |
| The uid at the other end of a connected unix socket, before anything is sent to a socket whose name any local user could have bound (an abstract name) | `unix_socket_peer_uid(sock)`: the effective uid `SO_PEERCRED` reports on Linux, recorded by the kernel when the peer connected or listened; `None` on every other platform and on a read that fails or comes back short. The caller decides what `None` means: `x11_wire.connect_socket` refuses an abstract listener it cannot read, `dbus_client.connect` keeps one | `getsockopt(SOL_SOCKET, SO_PEERCRED)` unpacked at a new call site (OpenBSD defines `SO_PEERCRED` with another struct layout, so the option existing does not make the layout Linux's). `mcp_gateway.socketsec` keeps its own read: the gateway's admission also needs the peer pid and macOS's `LOCAL_PEERCRED` |
| The pid and uid at the other end of a connected unix socket | `unix_socket_peer_credentials(sock)`: `(pid, uid)` as `SO_PEERCRED` reports them on Linux, recorded when the peer connected or listened, with the pid in this process's pid namespace; `None` on every other platform and on a read that fails or comes back short. `unix_socket_peer_uid` is its uid half. The pid is a number the kernel keeps reporting after that process has ended, which another process can then be given | the same unpacking at a new call site, for the reason in the row above; reading `/proc/<pid>` by that number as if it were still the peer |
| The process at the other end of a connected unix socket, held so its pid number cannot name another | `unix_socket_peer_pidfd(sock)`: a pidfd from `SO_PEERPIDFD` (Linux 6.5) for the process the kernel recorded when the peer connected or listened, which the caller closes; `-1` where the kernel has no such option or the architecture numbers it another way (parisc, sparc); `None` where it cannot be had, that process having ended included, and on every other platform. `unix_listener.namespace_relation` passes it to `user_namespace_relation(pid, pidfd=)` | `getsockopt(SOL_SOCKET, 77)` at a new call site |
| Whether the process a pidfd names still runs, under the pid you hold | `pidfd_is_running(pidfd, pid)`: `False` once it has exited, reaped or not, and when it cannot be read; Linux only, the pidfd stays the caller's to close. `member_memory_auth._unix_peer_unchanged` asks it about a unix socket's peer | `/proc/self/fdinfo` and `poll` at a new call site |
| Is this pid a PROCESS rather than a thread | `is_thread_group_leader(pid)` for one pid; `live_thread_group_leaders()` once for a whole sweep | `pid_exists(pid)` alone (Linux numbers threads from the pid space and POSIX permits signalling a tid, so a pid recycled as a THREAD of an unrelated process reads as alive forever). Both answer `None`, never `False`, when unknowable — treat `None` as "retain", never as licence to act |
| Signals | `platform_compat.SIGKILL` / `SIGTERM` | `signal.SIGKILL` (undefined on Windows) |
| Spawn isolation | `start_new_session=IS_POSIX` + `creationflags=CREATE_NEW_PROCESS_GROUP` | bare `start_new_session=True` |
| Spawn a console helper from the windowless gateway | `creationflags=_SUBPROCESS_NO_WINDOW` (`CREATE_NO_WINDOW` on Windows, `0` on POSIX) | no flag (each helper flashes a console window) |
| Hand a listening socket to a child, and to its replacement after it | `mcp_gateway.http_listener`: `spawn_args`, `launch`, `hand_over`, `adopt_handed` (a descriptor through `pass_fds`; on Windows `socket.share(pid)` on the child's stdin), and `http_front_accept.site` to serve on it (on Windows a thread accepts with `select`). Bind it with `SO_EXCLUSIVEADDRUSE` there | `pass_fds` on Windows (refused); `asyncio.start_server(sock=)` or an aiohttp `SockSite` on a socket several Windows processes share (its completion port belongs to the first of them, so each later one accepts nothing); `share(process.pid)` for a child started through a virtual environment's `python.exe` (that pid is the launcher's) |
| Give up the hidden console of a process that serves over pipes, and with it its `conhost.exe` (about 6 MB) | `leave_own_console()`: `FreeConsole` only when `GetConsoleProcessList` names this process alone; `False` for a shared console (a terminal's, or the one a virtual environment's launcher holds), with no console, and off Windows. Call it once the process starts no more console programs, or give each later spawn `_SUBPROCESS_NO_WINDOW`. The MCP relay calls it when it starts to bridge (Runtime Fabric on), after its last way to run the server itself | `FreeConsole` unconditionally (a Ctrl+C in a shared terminal then reaches only the others); `DETACHED_PROCESS` at a spawn whose child starts console programs (each opens a window) |
| Run a console program as a Task Scheduler action in the user's logon session (the pod's `.cmd` wrapper) | `pod._windows_launch.exec_action`, the action `pod.windows.render_task_xml` registers: `pythonw.exe -I -c` with `LAUNCHER_PROGRAM`, which starts the system `cmd.exe` on the wrapper with `CREATE_NO_WINDOW`; the processes under it inherit that hidden console. A `%` in either program's path falls back to the wrapper as the action, because Task Scheduler expands `%NAME%` there with no escape | the `.cmd` as the action (an `InteractiveToken` task shows its console window for the pod's whole life, and closing it sends `CTRL_CLOSE_EVENT` to every attached process, the gateway included) |
| Walk a tree without leaving it | skip entries where `lstat_is_name_surrogate(info)` is true (Windows junctions and other name-surrogate reparse points); remove a tree in a sweep with `rmtree_force(path)` | `S_ISDIR` alone on an `lstat` result (it reports a junction as a plain directory and walks into the target) |
| Tell two mounts of one directory apart (a bind mount shares its source's device and inode) | `mount_identity(path, dir_fd=)` -> `(mount id, device major, device minor, inode)` through `statx(STATX_MNT_ID)`, following symlinks and `/proc` magic links; with `dir_fd` and an empty path it names the descriptor. `None` off Linux, before Linux 5.8, or on any failure. Reached through `syscall()` where glibc has no `statx` wrapper, as `rename_noreplace` is | `os.stat` alone, which reports a bind and its source as one directory |
| Read when a file or directory was created | `birth_time(stat_result, path=, dir_fd=)` -> seconds or `None`: `st_birthtime` where `os.stat` has it (macOS, the BSDs, Windows on Python 3.12; `st_ctime` on earlier Windows), else on Linux `statx(STATX_BTIME)` through the same `_statx_call` as `mount_identity`, reading `path` without following a final symlink or the descriptor alone with `dir_fd`; `None` on a filesystem that records no birth time | `st_birthtime`, which Linux's `os.stat` never provides, or `st_ctime`, which is the inode change time there |
| Remove a tree git produced (a clone, a `--local` clone, a directory with a `.git`) | `rmtree_force(path)` from a thread, or `_rmtree_force_settled(path)` where a cancelled caller must not leave the delete running (`registry_pipeline`). It clears the read-only bit on a file Windows refuses to unlink and retries once, never raises, and returns whether the path is gone, so a caller that restores something into the same path checks the answer. On Windows it walks the tree through the extended-length (`\\?\`) spelling of the path, so an entry past 260 characters that git wrote under `core.longpaths` goes too, whether or not the machine turned long path support on. Its one warning names the first refusal, class and error (`[WinError 32]`: another process holds the file open). `_rmtree_force_settled` also waits out a held file: while an entry that stayed is held open elsewhere (`file_held_open_elsewhere`) it tries again for about three seconds, the `remove_with_retry` budget. A tree that survives (a file another process holds open) is set aside, not collided with: `_restore_moved_aside` renames it to a `.partial-*` sibling before the restore | `shutil.rmtree(path, ignore_errors=True)` (git writes `.git/objects/pack/*` read-only; Windows refuses the unlink, `ignore_errors` swallows it, and the tree stays on disk while the caller reports success). Keep `ignore_errors=True` only where the tree holds nothing git wrote: a copy that drops `.git` (`manager._COPY_IGNORE`), a scratch or staging directory, or a linked worktree whose `.git` is a file. `test/test_git_tree_removal_windows.py` pins every site that removes a git tree |
| Delete a file or tree a user's other program may hold open (an app uninstall, a meeting delete, an appearance pack delete) | `remove_with_retry(path, retry_hint=...)` from a thread. A Windows sharing or lock violation (`winerror` 32/33) is retried for about three seconds; a hold that outlasts it raises `PermissionError` naming the held file, followed by the caller's hint. Any other error, and every error on POSIX, raises at once. On the event loop it does not sleep. A caller that retries on its own next pass passes `attempts=1` (one try, no sleep: a browser recording eviction). A caller that only ever wrote a file there passes `file_only=True`, so a directory found at the path is refused, never removed (a cancelled upload). A caller that removes only the file it made passes `expect=(st_dev, st_ino)`, compared before every try, so another file that took the path meanwhile is kept (an upload the disk cut short). A caller whose path carries a secret passes `log_path=False`, so the retry log names no file; the raised `PermissionError` still names it, so that caller scrubs the error too (the pi MCP handoff). A delete that a retry must be able to finish removes its existence marker last (an app uninstall keeps `installed.json` until the rest is gone). On POSIX, app uninstall pins the chosen folder with `pin_directory`, checks its identity, and removes entries through descriptor-relative `unlink` and `rmtree` calls with the read-only handler. On Windows, an app tree runs `rmtree_force` on each entry first and `remove_with_retry` on what stays | `shutil.rmtree(path)` (the first held file fails the delete partway) |
| Resolve a path for a containment check | `resolve(strict=True)`, handling `FileNotFoundError` on its own and failing closed on any other error | non-strict `Path.resolve()` (on Windows it collapses a self-pointing reparse point lexically without raising, so the loop passes as contained) |
| Resolve a path non-strictly (it may not exist yet) where a symlink loop must still refuse | `resolve_refusing_loops(path)`: on Python 3.13+ it stat-checks the non-strict result and raises `RuntimeError("Symlink loop from ...")` on `ELOOP` (or Windows error 1921), ignoring any other stat error, exactly as 3.12's own `resolve()` did; below 3.13 it is plain `resolve()`, so 3.12 is unchanged. On Windows, a path *under* a self-linked folder (`loop\hooks`) is refused neither by 3.12's `resolve()` nor by the helper: the stat check gets `WinError 2`, which reads as absent and is ignored, so the path is returned and the loop first raises when the folder is read (`iterdir()`, `WinError 1921`); the folder itself (`loop`) is still refused (measured on 3.12.10). `is_symlink_loop_error(exc)` names that refusal on an `OSError` a strict resolve raised | bare non-strict `Path.resolve()` (3.13 stopped checking, so it returns a loop unresolved and a containment check that refused it on 3.12 passes it); `resolve(strict=True)` where the path may not exist yet (it refuses a scaffold target or a cache file not yet written, which 3.12's non-strict resolve allowed) |
| Ask whether a path exists or is a link where a refused or failed probe must not read as absent | `stat_unless_absent(path, follow_symlinks=...)`: `os.stat` that answers `None` for what Python 3.12 and 3.13's `Path.exists()`, `is_dir()` and `is_symlink()` read as absent (`ENOENT`, `ENOTDIR`, `EBADF`, `ELOOP`, Windows errors 21, 123 and 1921, and a path `os.stat` cannot take) and raises every other `OSError` (`EPERM`, `ESTALE`, `EIO`), as those probes did | `Path.exists()`, `is_dir()` or `is_symlink()` (from 3.14 they answer `False` for every `OSError`, so a refusal reads as a missing path) |
| Wait on a subprocess PIPE with a deadline | a daemon reader thread feeding a `queue.Queue`, consumed with a bounded `get` (`testing/harness.py`'s `_StdoutPump`) | `selectors.DefaultSelector()` on the pipe (select()-based on Windows, which accepts SOCKETS only, so registering a pipe RAISES there) |
| Wait until a descriptor is readable in a long-lived process (the gateway, a shared MCP server) | `platform_compat_fdwait.wait_readable(waits, timeout)`: the readable entries of *waits* (descriptors or objects with `fileno()`), `[]` on a timeout, `OSError` (`EBADF`) for a descriptor that is not open, as `select.select` answers. `select.poll` on POSIX, which takes any descriptor number; `select.select` on Windows, which has no `poll` (sockets only there, as before). Stdlib only and imported directly, not through the facade: the subprocess pool, which the facade imports through `executors`, is a caller | `select.select` in a process that can hold more than 1023 descriptors: it raises `ValueError: filedescriptor out of range in select()` for descriptor 1024 and above, which a gateway serving a thousand sessions passes (the path resolver then refused every path judgment). A short-lived or small process (the CLI login pty, the guest git proxy) may keep `select.select` |
| Re-enter an edition's stable gateway launcher | `reexec_launcher(launcher, args)` after `gateway_restart.resolve_restart_launcher()` validates it; keeps the dispatch pathname, original arguments and UTF-8 environment, cancels a managed-venv apply in flight (`cancel_wheel_applies_in_flight`), and puts every variable registered with `keep_for_reexec` back into `os.environ` right before `os.execv` | resolving the symlink basename away, passing Python `-m` flags to a launcher, or evaluating a shell command |
| Re-exec the current Python module | `reexec_python_module(module, args)`; like `reexec_launcher`, it cancels a managed-venv apply in flight, then restores the UTF-8 environment and the `keep_for_reexec` variables right before `os.execv` | `os.execv(sys.executable, [sys.executable, ...])` (breaks when the Windows interpreter path contains spaces) |
| Take a variable out of the environment for descendants while this process's own exec successor still gets it (the managed-service launch marker) | `keep_for_reexec(name, value)` after popping it; `kept_for_reexec()` reads what is held. Only the two reexec seams restore it, so a child spawned meanwhile does not inherit it, and if `execv` raises, `os.environ` keeps it until the process exits | re-setting it in `os.environ` by hand before an exec (every child spawned in between inherits it); an exec outside the two reexec seams (the successor loses it) |
| Collect the children an exec'd predecessor left (POSIX `execv` keeps the pid, so they stay this process's children with no `Popen` left to wait on them) | the two reexec seams name this image's direct children in `KIROCREW_REEXEC_CHILD_PIDS` right before `os.execv` (`_publish_children_for_successor`, in the compatibility layer itself so nothing else must still be loadable at exec time; dropped again if the exec fails), and the gateway entrypoint calls `reexec_children.adopt_inherited_children()`, which pops the variable and `waitpid(pid, WNOHANG)`s exactly those pids until each is collected. A listed pid cannot name a stranger while it is unreaped | `waitpid(-1, ...)` in the successor (it steals the exit status of a child a `Popen` in this image owns); importing a module not yet loaded at exec time (an update may already have removed the old image's tree) |
| End the process at once, other than the gateway's own final exit | `hard_exit(code)`: cancels a managed-venv apply in flight, then `os._exit` (the second-signal force exit, the owner's `/kirocrew restart`) | a bare `os._exit` (a managed-venv apply in flight keeps writing its tree after the process that supervised it is gone) |
| Stop a managed-venv apply at every exec, hard exit or shutdown | `cancel_wheel_applies_in_flight(reason)`: looks `kiro_crew.platform.wheel_apply` up in `sys.modules` (never imports it) and calls its `cancel_wheel_applies(reason)` when loaded; both exec seams and `hard_exit` call it, and a shutdown that wants the apply stopped before its own teardown calls it itself. Synchronous, quick, safe to call twice; a cancel that raises never stops the exit | an `atexit` handler (an exec and `os._exit` both skip it); a general exit-hook registry (it had one registrant, so it abstracted over nothing) |
| Launch a Kiro Crew-owned Python child | `isolated_python_argv(*args, executable=...)`; it adds `-s` for the bundle and parents whose user site is already unavailable, unless the option prefix carries `-s` or stronger `-I`. A self-launch through `-m kiro_crew...` also passes `-P` (safe path: the cwd is not on `sys.path`), pinned by `test/test_stdlib_shadow.py` | a raw `[sys.executable, ...]`, or an ad hoc `PYTHONNOUSERSITE` env that another spawn path can omit |
| Replace the current process with another program (a supervised service body) | spawn a child, record its pid + `process_start_time`, and `wait()` on it under `IS_WINDOWS` (see `pod.windows.supervise_gateway`) | `os.execve` (on Windows this SPAWNS and terminates the caller, so the pid changes and the service manager sees the unit exit while the real program keeps running orphaned) |
| Hand a one-shot command to another program and pass its exit code back (`kirocrew pod exec`) | `os.execve` on POSIX; under `IS_WINDOWS` a `subprocess.Popen` child with inherited stdio and cwd, `wait()`ed through any `KeyboardInterrupt` (Ctrl+C reaches the child too), whose return code the caller returns (see `pod.runtime_boot.exec_in_pod`) | `os.execve` on Windows (the caller exits 0 or crashes with `0xC0000005` instead of returning the command's code); `subprocess.run` (it kills the child on Ctrl+C, which ends a running `chat`) |
| Keep the CLI's symbols (`⚠️`, `→`, `✗`, `─`) readable in a Windows PowerShell capture or redirect, which decodes a native command with the OEM code page | `console_ascii.use_ascii_symbols_off_windows_terminal(args, argv)`, which `cli.main()` calls right after `parse_args()`: on Windows the process's own stderr (`sys.__stderr__`, never a stream a caller or a test capture swapped in) when it is not a terminal, and likewise the stdout of a status command (`doctor`, `security`, `setup`, `update`, ... in `_STATUS_COMMANDS`), write each of those status symbols in a plain ASCII spelling (`[!]`, `->`, `X`, `-`); any other command's stdout, which can carry stored content (`artifact show`, `memory show`, a chat reply), and the stored value `config get` prints, is left byte for byte; a symbol's own emoji selector (`✔️`) goes with it; an emoji of `_DECORATIONS` is dropped where the CLI puts one as decoration (at the start of a line, after a label it decorates (`config dir:`, `janitor:`, `ledgers:`, a withheld auto-approve), after the title `Kiro Crew ...` or `Bye!`), and stays everywhere else, so a path such as `C:\My 📁 Crew` is written unchanged; a capture shows it right only when it keeps the bytes (`cmd /d /c "kirocrew doctor > out.txt"`) or decodes UTF-8, because the OEM code page garbles any emoji; quotes, dashes and other punctuation are never rewritten, and a run that asks for an export (`--json*`, any `--format` but `text` or `md`, such as `json`, `jsonl` or `csv`, read from the parsed options so an abbreviation like `--js` counts) is not wrapped, so its contents reach a parser byte for byte; a Windows console, Linux and macOS keep the symbols. Pinned by `test/test_console_ascii.py` | an ASCII spelling at each `print()` (every new print has to remember it); emitting the OEM code page instead of UTF-8 (a Python or Hub reader decoding UTF-8 then breaks) |
| Make `print()` reach a non-terminal stdout as it is printed (the gateway's status lines under a service manager) | `ensure_line_buffered_stdout()` once at gateway start (and at `doctor`'s), before the first status print: a stdout that is not a tty is reconfigured to `line_buffering=True`; a tty is left untouched (already line-buffered), and a stream with no `reconfigure` (absent, closed, a `StringIO`, a plain object a launcher left behind) is left as it is. `sys.stderr` needs nothing: CPython line-buffers it on every attachment. Independent of `ensure_utf8_console()`, which keeps the encoding job and runs first. Contract: [cli](../modules/cli.md#gateway-and-doctor-stdout-is-line-buffered-off-a-terminal) | `flush=True` on each `print()` (every new print has to remember it); `PYTHONUNBUFFERED=1` in a generated unit (reaches that one launcher and no installed unit, launchd agent, Desktop supervisor or detached gateway); turning the prints into `logging` records (changes what the log carries) |
| Write terminal escape sequences (colour, a cursor or line reset) to stdout | emit them only when `stdout_renders_escapes()` is true, else plain text: stdout is a terminal, and on Windows its console has `ENABLE_VIRTUAL_TERMINAL_PROCESSING` and `ENABLE_PROCESSED_OUTPUT` on (VT processing acts only with processed output). `ensure_utf8_console()` turns both on for the stdout and stderr consoles (`GetConsoleMode`, then `SetConsoleMode` with both OR'd in, best effort), and the predicate tries again for a module that decides at import. A pipe, a file, `NUL` or a console older than Windows 10 1511 that refuses the flag answers False. Callers: the permission prompt's reset (`cli_chat._terminal_reset`) and the cloud wizard's colours and spinner (`cloud/ui.py`) | `sys.stdout.isatty()` alone (a new Windows console window starts with VT processing off, so the bytes print as characters); `colorama` (a dependency for one flag) |
| Open an exact Windows process object for later tree discovery/termination | `open_process_termination_handle(pid, expected_token)` validates the opened handle's creation identity before returning it (caller closes with `close_process_handle`); combine with `descendant_termination_handles` so the anchored root and each retained child receive a final post-exit snapshot | opening by PID and checking the token beforehand (PID reuse can occur between those operations) |
| Race-free Job object assignment | `creationflags \|= CREATE_SUSPENDED`, then `apply_job_limits`, then `resume_process_main_thread` | assigning a job to an already-running child (descendants it already spawned escape) |
| Start a child its caller may later end with a tree kill (a script cron's run, a script hook's shell, the frontend's `npm` build, and its `npm` install in `build_frontend_sync`) | `creationflags \|= CREATE_SUSPENDED`, then `start_in_tree_job(proc)`: on Windows a Job with no ceiling, `BREAKAWAY_OK` and no `KILL_ON_JOB_CLOSE` (`open_windows_tree_job`), which `kill_process_tree` on that pid ends after taskkill and the drain, while the root's handle opened before taskkill holds the pid, and `kill_process_tree_pinned` after its drain, for the registration it read while its pin held, and which closes with the `Popen`, so a tree nothing stops runs on; without a Job the child is resumed and runs as before; a child that cannot be resumed is killed when it is a confirmed child, else left suspended to its caller's timeout; nothing on POSIX | `taskkill /T` alone (a process whose own parent exited first is out of its reach); `KILL_ON_JOB_CLOSE` (a tree nothing stops would end with the handle) |
| A child tree whose whole lifetime belongs to the process that started it (an app's sandboxed child, the App Kit handle, a tree `supervised_tree.spawn_supervised` starts): ended by a stop and by its starter exiting | POSIX: the child under `_process_group_supervisor` in a session of its own with `--control-fd=<read end>` (`supervised_tree.supervisor_argv` runs its source copy `supervised_tree.SUPERVISOR_CODE` as `python -I -S -c` for `spawn_supervised`, so no `.pth` file of the interpreter's site folders runs in it, with `/proc/self/exe`, the program the starter runs, as that `python` on Linux and `sys.executable` where there is no `/proc` (`supervised_tree.supervisor_interpreter`); the App Kit child and handle keep their own copy, started the same way); the starter keeps the only write end (non-inheritable), and closing it, or the starter exiting for any reason, makes the supervisor end its own group, each member pinned by a pidfd before it is signalled, and repeat the SIGKILL sweep on every poll until the group is empty, so a member forked after one sweep's listing is ended by the next. Refused where `_process_group_supervisor.can_reap()` is False (`supervised_tree.can_stop_a_tree()` for `spawn_supervised`). Two opt-in flags: `--parent-death-signal` sets `PR_SET_PDEATHSIG` to SIGKILL in the supervisor's own forked child before it execs, so a supervisor that is killed takes the command with it (the single-threaded supervisor is the forking thread), and a parent other than the supervisor, read after the `prctl`, exits 127; Linux only, 127 elsewhere. It reaches the command alone, not what the command started, and the kernel drops it when the command's credentials change, as when it execs a set-user-ID, set-group-ID or file-capability program, so such a command outlives a killed supervisor. `--exec-path=<absolute path>` execs that program while the command keeps its own `argv[0]`, which may then be any non-empty name, so the options must end with `--` (`supervisor_argv` adds it) and a name that starts with `--` stays the command's; a relative path, a missing `--` or an empty name exits 127. Windows, for an app's sandboxed child and the App Kit handle only (`spawn_supervised` has no Windows path: it raises `ENOTSUP` there, as on any host where `can_stop_a_tree()` is False): `open_kill_on_close_job(pid, max_procs=…, max_memory_bytes=…)` on the `CREATE_SUSPENDED` child, then `resume_process_main_thread`; the returned handle is the only one, `KILL_ON_JOB_CLOSE` ends the Job when it closes, `TerminateJobObject` stops it, and no member may break away | a pid or group number signalled by the starter at stop time; `PR_SET_PDEATHSIG` in a child the gateway forks (it fires when the forking THREAD exits, and the gateway forks from many); a `PATH` lookup for a bare `argv[0]`; `KILL_ON_JOB_CLOSE` on an agent runtime's Job (it would end running agents at a gateway exit) |
| A Windows child tree that must end with this process however it ends, and that its own stop still ends alone (an app backend) | `windows_lifetime_job.end_with_this_process(proc)` on the `CREATE_SUSPENDED` child, before any other Job: one Job for all such trees with `KILL_ON_JOB_CLOSE` and `BREAKAWAY_OK`, whose only handle, not inheritable, the kernel closes when this process ends. The child is named by its `Popen` handle, never by pid. False off Windows and when Windows refuses, which is logged | `KILL_ON_JOB_CLOSE` on the tree's own Job (a refused pin leaves the tree without one); a stop at shutdown alone (a killed process runs none) |
| Start this Python program again outside the sandbox with the standard library only (a supervisor, the rlimit spawn shim, the namespace launcher or its probe) | `supervised_tree.supervisor_interpreter()` where this process execs the start itself: `/proc/self/exe` on Linux. `supervised_tree.running_interpreter_path()` where another program (`env`, `systemd-run`, a supervisor) execs it in turn: the target of `/proc/self/exe` while it still names the running file, else `/proc/<this pid>/exe`. Both are `sys.executable` only where there is no `/proc` (macOS, Windows). Where `/proc/self/exe` names the dynamic loader that started Python, every start takes `supervisor_interpreter_prefix()` or `running_interpreter_prefix()`: the loader (by `/proc/self/exe` for the self-exec'd ones, by `/proc/<this pid>/exe` for the launcher and its probe), its library options (`--argv0` dropped; only absolute, non-empty library-path entries, each root-owned down its whole path unless the program is the account's own file; no preload or audit library; no hwcaps-prepend name with a `/`; no value or program with a `$`) and the program resolved at import; with a value or program it does not carry, `sys.executable` with its symlinks resolved, as before | `sys.executable` on Linux, which in a virtual environment is its `bin/python`, with a `pyvenv.cfg` naming the standard library, both writable to the sandbox, including as the answer when the running file's path cannot be confirmed; `/proc/self/exe` in an argv another program execs, where it names that program |
| Fork-bomb / memory ceiling on a spawned tree | `sandbox.apply_windows_resource_ceiling(pid)` after the spawn, alongside `cgroup_scope_argv` | `cgroup_scope_argv` alone (a no-op on Windows, so no ceiling at all) |
| Mark a spawned tree as background work on Windows (opt-in `agent.windows_background_qos`) | `apply_windows_resource_ceiling(pid, background=True)` while the child is suspended: Job CPU weight, `BELOW_NORMAL` and EcoQoS from `windows_background_qos`, each failing soft. Only a runtime whose role is background passes it (a task run's own runtime, the sub-agent companion runtime), via `AcpRuntime(background_qos=True)` or `LLMProvider.background_qos` | deciding from a session key or `StartPriority.BACKGROUND` alone (a recycle of a person's own chat starts `BACKGROUND` too); hard affinity or CPU sets |
| Let a folder be deleted once its last user closed (Windows refuses to delete, or move, a running process's current directory) | key a long-lived process by its folder there and end it with the folder's last user: with the runtime fabric on a shared KAS engine keys `work_dir` on Windows (`KAS_PER_SESSION_FIELDS`) and no warm spare is kept for such a key (`runtime_spare._holds_folder`) | one process shared across folders, or one kept warm: it holds its founder's folder for as long as it runs |
| Size an `ActiveProcessLimit` as "this Python child and nothing else" | `1 + python_launcher_hops()` (`1` when `sys.executable` is a venv's `Scripts\python.exe`, the redirector that `CreateProcess`-es the base interpreter as its own child and stays alive as its parent; `0` for an interpreter and on POSIX); kill a timed-out child as a TREE (`kill_process_tree`) so the interpreter goes with its redirector | a literal `max_procs=1` (refuses the redirector's spawn: `Unable to create process using ...`, exit 101, so the child never runs from a venv); `proc.kill()` on the redirector alone |
| Start a one-per-session helper that needs only the standard library (`python -I -S <file>`) as ONE process | `isolated_python_argv("-I", "-S", path, executable=<base interpreter>)` when `python_launcher_hops()` is 1 (`acp.kas_mcp_lazy_launch.launcher_python`); such a helper holds its own child in a kill-on-close Job it keeps the only handle of (`kas_mcp_lazy._WindowsJob`: suspended, assigned, `NtResumeProcess`) | `sys.executable` of a Windows venv (two processes per helper, and the helper's parent is the redirector, not its starter) |
| File mode | `chmod_safe(path, mode)` / `fchmod_safe(fd, mode)` | `os.chmod` / `os.fchmod` (no `os.fchmod` on Windows) |
| Owner-only secret (fail-loud) | `restrict_to_owner(path)` | `os.chmod(path, 0o600)` under `if IS_POSIX` (silent no-op leaves secrets world-readable) |
| Owner-only secret file, best-effort (a write that must not fail on the lockdown) | `owner_only_files.restrict_file_to_owner_soft(path)` (`restrict_to_owner` with the `OSError` logged and swallowed; `0o600` on POSIX, owner-only DACL on Windows). `test/test_secret_file_owner_dacl.py` refuses any new `chmod_safe(path, 0o600)` outside its listed AF_UNIX socket sites | `chmod_safe(path, 0o600)` (a no-op on Windows, so the file keeps its inherited DACL) |
| Owner-only secret directory (fail-loud, inheritable) | `restrict_dir_to_owner(path)`; `make_owner_only_dir(path)` to also create it (its tighten step is best-effort), with `parents=False, exist_ok=False` to claim a fresh name | a bare `mkdir(mode=0o700)` (on Windows its access list has no entry for the user); `restrict_to_owner(path)` on a directory (its Windows grants carry no `(OI)(CI)`, so files created inside land on the default DACL, not owner-only; its `0o600` also drops the execute bit a directory needs) |
| One private folder that keeps the entries `mode=0o700` gives (a child process's temp folder, a folder in a workspace) | `mkdir_with_user_entry(path)`: `os.mkdir(path, 0o700)`; on Windows, from Python 3.12.4 (where that mode sets the list), the create itself also adds an inheritable entry for the user, and nothing rewrites the list afterwards | a bare `mkdir(mode=0o700)` (on Windows no entry for the user); `make_owner_only_dir(path)` there (its list drops SYSTEM and Administrators, and it rewrites the list after the create) |
| Create a file or directory in the data home | `kiro_crew.owner_only_files`: `open(path, mode, opener=owner_only_opener)` or `write_text_owner_only` for a file, `prepare_owner_only_sqlite(db)` immediately before a write-capable SQLite `connect` (SQLite gives `-wal`/`-shm`/`-journal` the database file's own mode), `mkdirs_owner_only(path)` for a directory chain, `ensure_directory(path)` / `owner_only_opener_for(path)` / `write_text_owner_only_in_home(path, text)` where the target is usually in the data home but may be configured elsewhere (outside the home each behaves exactly like the plain call); `atomic_write` already defaults to `0o600` (and `0o700` for directories it creates) for a target inside the data home. The policy -- every file there `0600`, every directory `0700`, set at creation -- and the once-per-start sweep that repairs older trees (`tighten_data_home`, run on a worker thread once the dashboard listener serves, touching only the fixed store list `STARTUP_SWEEP_STORES`, never following links and skipping hard-linked files) are stated in that module's docstring. POSIX only; on Windows each helper keeps the previous behaviour and the data home's inheritable DACL applies. `test/test_owner_only_creation_ratchet.py` holds every file under `src/kiro_crew` to its baselined count of four umask-mode creation shapes (a `touch()` with no `mode=`, a lock file opened for append or write with no `opener=`, a lock file `os.open`ed `0o644`, and `mkdir(parents=True, mode=...)`); a target outside the data home says so on its line with `# owner-only-ok: <reason>` | `open(path, "w")`, `Path.write_text`, `Path.mkdir(parents=True)`, `Path.touch()` with no `mode=` or `os.open(..., 0o644)` for a data-home path; `mkdir(parents=True, mode=0o700)` (the mode reaches the leaf only, so each parent it creates is `0755`) (the umask default, `0644`/`0755`, is readable by other local accounts); `chmod` after the write (a window in which the file is readable); `open` + `fchmod` + `close` to tighten an existing store file (closing any descriptor releases this process's POSIX record locks on it, which SQLite relies on; `prepare_owner_only_sqlite` and the sweep change the mode without opening the file); `os.umask(0o077)` (inherited by every child, so files agents write into the user's own repositories would come out `0600`) |
| Read a state file that a writer replaces atomically (a store's JSON; a record a request, a gate or an install depends on) | `kiro_crew.atomic_write.read_bytes_with_retry(path)`, then decode and parse. A Windows sharing violation (`PermissionError`, `WinError 32`, while the writer's replace is in flight) is retried inside a bounded budget. An absent file and a damaged one are not retried and reach the reader's own handling, and a hold that outlasts the budget raises as before, so a gate or refusal that fails closed stays closed. The retry runs only off the event loop: a reader reached from a coroutine is offloaded with `asyncio.to_thread` | `path.read_text()` / `path.read_bytes()` (POSIX permits the overlapping read, so only the Windows matrix and Windows hosts ever fail) |
| Publish a temp file over a state file by name (the last step of a hand-rolled tmp + rename writer) | `kiro_crew.atomic_write.replace_with_retry(tmp, path)`, or `atomic_write` itself, which already renames through it. A Windows sharing violation on either path (an AV scanner, the search indexer, a reader holding the destination) is retried inside a bounded budget, and a hold that outlasts it raises, so the caller still removes its temp. `publish_replacement`, which `atomic_write`'s by-name route and the transcript rewrite rename through, removes its staged file itself: on Windows a refused delete is retried inside the count-based window, on the default executor when the caller is on the event loop (one plain try instead once that executor is shut down), and a file it still cannot remove after the window stays, with one warning that names no path. A writer that re-checks the destination right before renaming (a compare-and-swap, a transcript repair) uses `replace_with_retry_checked(tmp, path, check)`, which runs the check before every attempt, because a save can land during the backoff. On POSIX and on the event loop it is one plain rename. A module that must stay importable without `kiro_crew` binds it in a guarded import with `os.replace` as the fallback. Directory swaps, `dir_fd`-relative renames and symlink swaps are other operations and keep their own primitives | `os.replace(tmp, path)` / `tmp.replace(path)` (the first sharing violation loses the write) |
| Publish a staged directory to an absent sibling name, never replacing (a workspace copy, a skill or engine install) | `publish_dir_noreplace(src, dst)`. On Windows it renames through `kiro_crew.atomic_write.rename_with_retry`, so a file inside the staged tree held by an editor, the search indexer or an AV scanner (`PermissionError`) is retried inside the same bounded budget, and a hold that outlasts it raises for the caller's handler. An existing destination raises `FileExistsError` on the first attempt, is never retried, and the staged tree is kept. On the event loop it does not sleep. On POSIX it is the no-replace rename, with its mkdir-claim fallback | `os.rename(src, dst)` (POSIX replaces an empty destination; on Windows the first sharing violation discards the staged copy) |
| Is a path on a NETWORK volume | `path_volume_is_remote(path)` (Windows: the volume ROOT's drive type through `windows_acl.volume_is_remote`, so a UNC path and a mapped drive both read remote, at no SMB round trip; `None` off Windows, where the caller has a mount table — `taskq.store.detect_network_filesystem` is the caller) | reading a failed query, `DRIVE_UNKNOWN` or a non-Windows host as "local" (`windows_acl.volume_is_local` collapses unknown onto `False` on purpose; that is the trust answer, not this one) |
| Confirm a Linux readonly filesystem | `is_readonly_filesystem(path)`; false for other platforms or probe failure. Used to reject a private-runtime diagnostic marker planted in the writable host home, and to send a memory store reader on a confirmed read-only mount straight to its read-only lock open (elsewhere the reader falls back on the refused write itself). | `os.statvfs` in a cross-platform consumer, or readonly file mode alone |
| Is this host on mains or battery | `power_source()` → `POWER_AC` / `POWER_BATTERY` / `POWER_UNKNOWN`. Linux reads `/sys/class/power_supply`: external power is any `type == "Mains"` supply or any `type == "USB"` supply whose `scope` is not `Device` (the USB-C port supplies, `ucsi-source-psy-*`), and ANY online one means mains, so a USB-C PD charger counts even when only its port reports it; a tree with no external supply is `UNKNOWN`, not battery, so a desktop with a peripheral's battery never reads as a laptop. Battery needs every external supply read offline: an unreadable one may be the charger, so with none online the answer is `UNKNOWN`. Battery also needs a system battery (`type == "Battery"`, `scope` not `Device`), so a desktop whose only external supply is an idle USB-C port reads `UNKNOWN`. Windows reads `GetSystemPowerStatus`, whose `ACLineStatus` 255 stays `UNKNOWN`. macOS has no reader yet and answers `UNKNOWN`, so it never throttles. Never raises, never cached: callers read it once per unit of work. Fixture tests pass `sysfs_root=` to `_linux_power_source` and patch `_windows_ac_line_status` | treating `POWER_UNKNOWN` as battery (every consumer MUST read it as mains: deferring optional work on an unreadable probe is a silent, permanent stoppage), reading `/sys/class/power_supply` outside this layer, requiring a supply name like `AC0`, or caching the answer across units of work |
| How full is this host's battery | `platform_compat_battery.battery_percent()` → an `int` 0-100, or `None`. Not a facade name: import and patch it in `platform_compat_battery`. The low-battery note's module imports it, and the heartbeat loads that module once the note is on; the `/api/system` collector (`dashboard/handlers_system.py`) imports it on its first collection, so the gateway's boot never loads it. Linux reads the same `/sys/class/power_supply` tree as `power_source()` and counts only system batteries (`type == "Battery"`, `scope` not `Device`, `present` not `0`), so a mouse or headset battery or an empty bay is never read. None is `None`; one answers its `capacity` when it is 0-100; several answer `round(100 * sum(energy_now) / sum(energy_full))` when every one has both and the sum is above 0, else the same with `charge_now`/`charge_full`, else `None` (a mean of `capacity` overstates a dual-battery laptop that drains one pack first). Windows reads `BatteryFlag` and `BatteryLifePercent` from `GetSystemPowerStatus`: `None` when the call fails, when `BatteryFlag` is 255 or has bit 128 set (no system battery), or when the percent is 255 or above 100. macOS and every other platform answer `None`. Never raises, never cached: callers read it once per check, after `power_source()`. Fixture tests pass `sysfs_root=` to `_linux_battery_percent` and patch `_windows_battery_status` | reading `/sys/class/power_supply` outside this layer, averaging `capacity` across several batteries, or reading a percent as "on battery" (only `power_source()` answers that) |
| Directory link | `symlink_or_junction(target, link)` | `os.symlink` (`WinError 1314` without elevation) |
| Detect/remove a dir link | `is_link_or_junction(path)` / `unlink_link_or_junction(path)`. On Windows the answer is one `lstat` (a link, or a reparse point tagged as a junction): `islink` and `isjunction` each open the path | `path.is_symlink()` (misses a Windows junction) |
| Read a Windows gateway start's files ahead | `kiro_crew.boot_prefetch.start()`, from `kiro_crew/__init__` for `gateway` on Windows only: six threads read the files `<package>/__pycache__/gateway-boot.<cache tag>.reads` lists (relative lines inside the install's own folders; the image's maker writes it) and drop the bytes, so the start's own opens of its DLLs, extensions and boot image find them in memory with their antivirus scan done. Nothing is loaded from what they read; `KIROCREW_BOOT_IMAGE=0` turns it off. `boot_prefetch.read_all()` reads the same list and returns when it is read: the Windows installer runs it in an update it unpacked beside the running app | the start opening them one after another, each waiting for the disk and the scanner |
| Screen many paths under shared folders for a linked ancestor in one pass | `first_linked_ancestor(path)` inside `kiro_crew.link_screen_memo.ancestor_link_memo()`: each ancestor's answer is kept until the block ends, the walk stays root-first and stops at the first link, so a link at a shared ancestor is still reported for every path beneath it. A context variable, so a thread outside the block's context tests every ancestor. The skills listing's agent annotation (`annotate_skills_with_agents`, around its glob expansion and skills-root screen) and its agent filter (`skill_rows_for_globs`) each open one per call | a memo kept past one pass, which would let a folder that later becomes a link pass the screen |
| Compare paths for identity (`==` / `!=`, `is_relative_to`, an "is this a link or redirect" guard) when either side came from `Path.resolve` / `os.path.realpath`, including two separate resolves | `strip_extended_length_prefix(path)` on BOTH sides before comparing; it folds `\\?\` and `\\?\UNC\` alike (`atomic_write._refuse_linked_parent` compares two resolves of one directory this way: unfolded, one can come back prefixed and two concurrent first saves answer 503). The skill-link roots (`skills_discovery._within_any`), the Bot worktree (`crewmate_worktree._contains`), the Bot cron export (`crewmate_bundle_export.read_cron_script`) and the system-program trust check (`name_grant_lookup._is_trusted_system_file`) fold both sides the same way, so a `\\?\` data home, project, cron spec or `COMSPEC` gets its plain spelling's answer; an outside path stays outside, and the last two refuse a verbatim-only name first. So do the AsciiDoc include fence (`knowledge.readers._AdocIncludes._allowed`, with the walk's include set and `unlisted_real` folded where `folder_watcher` builds them), the Steering tab's link listing (`handlers.steering._target_outside`) and the steering loader's gate (`context_assembly.agent_spec.steering_target_admissible`); none of the three opens a file by the folded path (the include record keeps it for the set compare only), so no verbatim-only refusal is needed there | comparing the two spellings as `Path.resolve` returns them (on Windows `ntpath.realpath` keeps the extended-length prefix when its prefix-strip re-check races a concurrent swap of the same file, so a prefixed child against an unprefixed parent reads as a path escape; the fold is LEXICAL and must not re-resolve, which would bless the redirect the caller is testing for) |
| Read, write or store a path after folding its extended-length prefix | refuse it first when `names_a_verbatim_only_file(path)` is True | using the folded path as-is (a component ending in a dot or a space, or a DOS device stem such as `CON`, is reachable only through the `\\?\` spelling; ordinary Win32 lookup trims or remaps it, so the folded path names a sibling or a device instead of the file that passed the checks) |
| Hold a directory in place while a child writes into it by path | `pin_directory(path)` (then `os.close`) | `os.open(dir, O_RDONLY)` (EACCES on Windows, and even where it opens it follows a link planted at the name) |
| Act on the ENTRIES of a directory you inspected (screen-then-remove, screen-then-descend) | `pinned_directory(path)` yielding `PinnedDirectory` (`names` / `is_link` / `is_dir` / `unlink` / `rmdir` / `child` / `child_if_real_dir` / `create_file` / `read_text` / `fileno`); `fileno()` is the pin's own directory descriptor, which the pin closes: on POSIX the `dir_fd` for a create or rename the methods do not cover (the App Kit verified download stages, locks and installs through it), on Windows the handle that holds the path still while the caller goes by path; `pinned_directory(path, links_only=True)` carries `pin_directory`'s `links_only` down the whole chain, so a cloud-files or dedup directory is pinned as the directory it is while a link or junction is still refused. On Windows `unlink` opens the entry itself, compares the kernel's final path of that handle with the pinned directory's, and deletes through the same handle, and `create_file` makes the same comparison before it hands over the new file: a same-user process holding `FILE_WRITE_ATTRIBUTES` can turn an EMPTY pinned directory into a junction in place, and no share mode refuses that access; a parent stays pinned while its child is in use, so a chain of them pins the whole path, and `child` refuses past `PINNED_TREE_MAX_DEPTH` (64) levels with `ENAMETOOLONG` so a planted chain cannot spend another frame or descriptor. **Descend with `child_if_real_dir`**, which answers None when what is at the name is no longer a real directory and RE-RAISES for one that is: it holds the errno-agnostic dispatch (a refused `O_DIRECTORY \| O_NOFOLLOW` open is ENOTDIR on some kernels, ELOOP on others, `NotADirectoryError` on Windows) in one place, and its callers supply the differing action: two remove the entry, one deliberately leaves it. Its re-raise is also how the depth refusal reaches a caller, so an over-deep tree fails the operation instead of being unlinked as though it were a link | screening a NAME and then operating on that name -- every stdlib walker re-resolves it in between, and `os.walk`'s own descent re-check is `os.path.islink`, which is False for a junction, while `rglob` descends one unconditionally. The two platforms need OPPOSITE routes, which is why this is a helper rather than an `IS_POSIX` branch per call site: `dir_fd`-relative calls on POSIX, where the pin does NOT block a rename, and by-path calls on Windows, where there are no `dir_fd` operations at all and the pin is what holds the path still. Also: hand-spelling the refused-open fallback at a call site, where a fourth copy gets the errno dispatch subtly wrong |
| READ a file you judged in the same traversal (screen-then-read) | `PinnedDirectory.read_text(name, max_bytes=…)` -- the open itself refuses a link at the name, the descriptor's own `fstat` rejects a non-regular entry, a hardlink and anything over `max_bytes`, and the open is non-blocking so a FIFO cannot stall the read. The size is asked of the OPEN DESCRIPTOR, not of a stat taken before it, and the read itself is bounded too, so a file that grows between the two stops at the cap. The layers under it are private on purpose: reaching for a raw descriptor would be operating outside the pin | screening a name and then reading that name -- the entry is re-resolved in between, and the screen only refuses a link that was PRESENT at check time, so a flip-flop serves a file of the adversary's choosing. Also: a pre-open `stat` for the size, which measures a different file than the one the read then opens |
| ENUMERATE a directory whose contents an agent writes | `PinnedDirectory.names_bounded(limit)`, which answers None when the directory holds more than *limit* entries | `names()` (or `sorted(os.listdir(...))`) on such a tree: the eager list IS the exhaustion, allocated in full before any budget the caller applies afterwards could refuse it. Returning the first *limit* names instead of None would be worse than either -- the caller acts on a partial directory while believing it saw all of it |
| A C function pointer native code may call without the interpreter lock (the embedding model's abort callback) | `c_strlen_address()`: the C runtime's `strlen`, from the process's own symbol namespace on POSIX and from `msvcrt` on Windows; 0 when it cannot be resolved | `ctypes.CDLL(None)` alone (it raises on Windows); a `ctypes.CFUNCTYPE` Python callback, which takes the interpreter lock on every call |
| Retain an opened file/directory identity across a rename | `opened_file_identity(fd)`; POSIX returns device/inode, Windows returns native volume plus 128-bit file ID with the established legacy fallback. `None` is unverifiable. | persisting CRT `st_dev`/`st_ino` on Windows, or reopening the old pathname after the rename |
| Match an already-open Windows file/directory to its current path spelling | `opened_path_identity_matches(fd, path)`; opens the path with no-reparse/non-delete-sharing semantics. It compares native IDs, and if only one handle supports `FileIdInfo`, re-reads both through `BY_HANDLE_FILE_INFORMATION` before comparing; an unreadable, reparse, share-denied, or differing identity is false. Thus 8.3 and long aliases agree without accepting a changed object. A synthetic `os.stat_result` can expose its Windows-only file-attribute extension as `None`; the no-reparse file opener treats that missing bitset as zero before its mask checks, while real reparse attributes still refuse. | `os.path.samefile`, normalized-string equality, or trusting the descriptor path spelling (all re-open or compare names rather than the held object) |
| Process RSS (live) / peak RSS / CPU | `proc_rss_bytes()` / `proc_peak_rss_bytes()` / `proc_cpu_seconds()` | `resource.getrusage` (`ru_maxrss` is a high-water mark, never a live reading, and its unit is KiB on Linux but bytes on macOS). The peak on Linux is NOT `ru_maxrss`: `execve` seeds it with the pre-exec image's peak, so a gateway started from a large parent would report that parent's number for life; Linux reads its own `/proc/self/status` `VmHWM` instead, monotonic across reads (the kernel folds live RSS into `hiwater_rss` lazily, so raw consecutive readings can dip a few hundred KiB), and an unreadable `/proc` is the documented 0, never the inherited figure. `pdf_extract_child` carries the same `VmHWM` parser rather than importing this module (its imports stay minimal under a capped address space) |
| One thread's CPU time on Windows | `kiro_crew.diag.thread_cpu.thread_times(native_id)`: kernel plus user milliseconds from `OpenThread(THREAD_QUERY_LIMITED_INFORMATION)` and `GetThreadTimes`, the creation time that tells a reused thread id apart, and when the counter was read with how loosely that is known; `None` off Windows or when either call fails. The thread ledger's `cpu_delta_ms` reads it on Windows, and the loop-stall `loop thread cpu:` line takes two readings 100 ms apart. A rate over readings timed too loosely (`MAX_SLACK_FRAC`) is not reported | `/proc/self/task/<tid>/stat` (Linux only) |
| Another process's macOS memory footprint | `proc_phys_footprint_bytes_for_pid(pid)` | `proc_pid_rusage(pid, RUSAGE_INFO_V2)` -> `ri_phys_footprint` through `libproc` (no subprocess, no entitlement for a same-uid pid); `None` off macOS or when unreadable. This is the figure jetsam acts on and Activity Monitor's "Memory" column shows: it counts compressed and swapped pages, which `ps` RSS omits, so an idle process that has grown can read a small fraction of its real cost through `ps` (16x measured). `acp/runtime_process_tree` measures each pid of a macOS tree by it, with `ps` RSS as the per-pid fallback, so the runtime ceilings and the Sessions panel read it there. `diag/procs` (`debug_processes`) fills each macOS node's `rss_kb` from it, floored to KiB, with no `ps` fallback: an unreadable pid leaves that node's `rss_kb` null and is counted in `degraded`, and the rest of the roster is unaffected |
| A deadline that survives a host suspend and needs no thread or GIL | `arm_process_alarm(seconds)` (`0` cancels), guarded by `process_alarm_available()`: the kernel's `setitimer(ITIMER_REAL)`, which Linux runs on `CLOCK_MONOTONIC` and macOS on the absolute mach timebase, so a pending deadline keeps its remaining time across a sleep instead of firing on resume; pair it with `faulthandler.register(SIGALRM, ...)` for a GIL-free stack dump, released with `faulthandler.unregister` and registered afresh on every arm (a repeat `register` reinstalls nothing while faulthandler believes it still holds the signal, so a temporary owner that handed `SIGALRM` back with `SIG_DFL` would otherwise leave the next alarm to end the process without a dump). `False` on Windows, which has no such timer — the caller falls back to a mechanism it names for that platform (the loop watchdog uses faulthandler's timer thread there). The timer belongs to the process image that armed it and to no successor: `execve` preserves `ITIMER_REAL` while it resets a caught `SIGALRM` to its default disposition, so `reexec_launcher` / `reexec_python_module` cancel it immediately before `os.execv`, and the gateway entrypoint clears any deadline that still arrived (`loop_watchdog.disarm_inherited_alarm`, only while `SIGALRM` is at its default disposition) | `faulthandler.dump_traceback_later` as a standing deadline (its wait is `CLOCK_REALTIME`-based on every macOS build and on any Linux build without `sem_clockwait`, so a suspend longer than the budget fires it on resume); `signal.setitimer` / `signal.SIGALRM` reached directly (neither exists on Windows); a bare repeat `faulthandler.register` as a way to re-install the handler; an `os.execv` outside the two reexec seams while a deadline is pending (the successor is ended by a signal it never armed) |
| Now on the suspend-inclusive clock (dating a process start, or measuring a sleep) | `boottime_now()`: `CLOCK_BOOTTIME` on Linux (it counts time the host spent suspended, as `/proc/uptime` and the `starttime` field of `/proc/<pid>/stat` do), `time.time()` on macOS (the clock libproc dates process starts on; it can step, so the liveness oracle pairs it with `acp/liveness_proc.steady_now`), `None` where neither exists — a caller reads `None` as "cannot say", never as a time. The liveness oracle stamps a tool dispatch on it, and the loop watchdog compares its advance against `time.monotonic()` across one poll to name a resume | `time.monotonic()` against a `/proc` process age (`CLOCK_MONOTONIC` stands still through a suspend, so a boot-clock age minus a monotonic stamp places a live child before its own dispatch); `time.clock_gettime(time.CLOCK_BOOTTIME)` outside the compatibility layer (absent on macOS and Windows); importing the reader from `kiro_crew.acp` in application code (the agent-SDK boundary gate refuses the edge) |
| Now on a clock a host suspend does not advance (how long a loop has been silent) | `awake_now()`: `time.monotonic()` on Linux (`CLOCK_MONOTONIC`) and macOS (the mach timebase); on Windows, whose `time.monotonic()` counts a sleep, the unbiased interrupt time (`QueryUnbiasedInterruptTime`), falling back to `time.monotonic()` only if that call fails. The loop watchdog's silence, the gateway heartbeat's lag and the diag probe's stall capture (`diag/threads.py`) read it, so a resume does not read as a stall | `time.monotonic()` for a silence that must not count a Windows sleep (it counts one there, so a resume reads as the whole sleep without a beat) |
| Now on a clock a host suspend advances, for a deadline that must end after its length of real time (an auto-approve grant, an approval, a single-use capability) | `deadline_now()`: `CLOCK_BOOTTIME` on Linux, `CLOCK_MONOTONIC` on macOS (it counts sleep, while `time.monotonic()` there does not), `time.monotonic()` on Windows (it counts a sleep there), anywhere else, and where that clock is missing. A change of the system time does not move it, and only the difference between two readings in one process means anything. The gateway and per-chat YOLO grants, the task-scoped grants, the AWS hand-out asks and approvals, the connection tools' approvals, the typed-reply tool approvals (WhatsApp), the mediated-request capabilities, the AWS CLI consent tickets and hardening window, the external-terminal grants, the WakaTime sign-in states, the instance-pane capabilities (a pane's and each document's), a scheduled job's allow-once of a deny rule, a connected desktop's consent and the remote Crew viewer's redeem window set and test their deadlines on it, and the dashboard's refresh-token grace window is aged on it | `time.monotonic()` for such a deadline (it stops in a Linux or macOS suspend, so the deadline outlives the sleep); `boottime_now()` for it (on macOS it reads the wall clock, which can step) |
| Total physical memory | `host_total_mib()` (0 = unknown): `sysconf` on Linux and macOS, `hw.memsize` through the cached `_darwin_sysctl_handle()` on a macOS build whose `os.sysconf` has no `SC_PHYS_PAGES`, `GlobalMemoryStatusEx` on Windows | `os.sysconf` alone (it does not exist on Windows, and some macOS builds lack the name) |
| Free disk on macOS, purgeable space included | `macos_volume_available_bytes(path)`: `kCFURLVolumeAvailableCapacityForImportantUsageKey` through CoreFoundation, in-process. `None` off macOS and on a failed read, and a caller keeps its `statvfs` or `shutil.disk_usage` reading then. The System panel and `temp_headroom` take the larger of the two | `statvfs` or `shutil.disk_usage` alone for a macOS free-space figure shown to a person or an agent (APFS counts purgeable space as used, so a disk macOS would free reads nearly full; the remote dispatch reservation and write preflights keep the raw figure on purpose); a `df` or `diskutil` subprocess |
| Available host memory | `host_available_mib()` (0 = unknown, never 0 = no memory) | `/proc/meminfo` directly (Linux-only, so the bound built on it silently vanishes on macOS and Windows) |
| macOS kernel memory pressure | `memory_pressure_level()`: `kern.memorystatus_vm_pressure_level` through `sysctlbyname` on the cached `_darwin_sysctl_handle()`, in-process (built once under a lock, both prototypes declared before the handle is published, so a concurrent first call never reads None). It answers `MEMORY_PRESSURE_NORMAL` (1), `MEMORY_PRESSURE_WARN` (2) or `MEMORY_PRESSURE_CRITICAL` (4): XNU's `NOTE_MEMORYSTATUS_PRESSURE_*`, the same values as libdispatch's `DISPATCH_MEMORYPRESSURE_*`, with the kernel's internal "urgent" level reported as WARN. `memory_pressure_name(level)` renders it. `None` off macOS and on any failure (no libc, a failed call, a wrong-size answer, an unknown value), and a caller fails open on `None`. The level is the kernel's lagging verdict (subagent.md, *macOS: the kernel memory-pressure hold*): use it as a backstop beside a figure, never as one, except to draw the dashboard's memory pill and word the advice that goes with it (`resource_status_advice`), which gate nothing | a `sysctl` subprocess (the app sandbox can deny the spawn, and callers run on the event loop); a fresh `CDLL` per read; treating the level as a measure of free memory, or a NORMAL reading as proof the host has room |
| FD soft limit | `raise_nofile_soft_limit(n)` | `resource.setrlimit` |
| Port to PID | `find_listening_pids(port)` / `listening_pid_tool_available()`; `find_port_listeners(port)` when ownership must be scoped to the local address actually probed; `probe_port_listeners(port)` when completed-empty must be distinguished from timeout or execution failure; `process_owns_loopback_listener(pid, port)` for per-process ownership through Linux procfs (listener inodes from a `NETLINK_SOCK_DIAG` LISTEN dump in `sock_diag.py` for the host's own `/proc`, `/proc/net/tcp{,6}` when that query fails; either source is read again, up to three passes in all, while no listener inode the pid holds is found, and an unreadable table or fd directory answers `None` at once), PID-scoped `lsof`, or Windows `GetExtendedTcpTable` owner-PID tables (on Linux `ipv4_only=True` leaves out a `::` socket, which may be `IPV6_V6ONLY`), and `process_owns_port_listener(pid, port)` for the same question without the loopback filter (any LISTEN socket the pid holds on the port; Windows answers `None`). Prefer them over `find_listening_pids` when the pid to prove is already known: it never runs a system-wide `lsof` | `lsof` or `netstat` directly |
| Whether the server end of a connected loopback TCP socket runs as this OS user, before a key is written on that connection | `loopback_peer_is_this_users(local, remote)`, given the socket's `getsockname()` and `getpeername()`: `True` when the server end of that connection belongs to this process's user, `False` when it belongs to another user, `None` when the lookup cannot tell, which the caller must refuse on. It reads that connection's own server end, never the port's listener, and on Linux the socket's owner, never the holder's descriptors, so a non-dumpable server still answers: Linux the uid of the ESTABLISHED `/proc/net/tcp{,6}` row whose endpoints are the connection's reversed and whose inode is not 0; macOS the process `get_tcp_peer_pid` finds through the trusted lsof (a non-root lsof shows another user's sockets as none) and its uid through libproc in-process (`darwin_uid_for_pid`: `proc_pidinfo(PROC_PIDT_SHORTBSDINFO)`, refused unless it fills the whole struct for that pid); Windows the process the owner-PID connection table names and its token user (`process_owner_sid` against `current_user_sid`). On Linux and macOS a connection still in the listener's queue has no socket of its own (inode 0 on Linux, no holder on macOS), so the lookup is made again every `_PEER_ACCEPT_POLL_SECS` until the server accepts, `_PEER_ACCEPT_WAIT_SECS` in all, then answers `None`; Windows already names the listening process for it, and that process's user is the answer. Inside a user namespace that does not map every uid, Linux shows an unmapped owner as the overflow uid (`/proc/sys/kernel/overflowuid`), so a match on this user's uid answers `None` when that uid is the overflow uid or the sysctl cannot be read. The channel host's readiness, its own MCP client (each new connection) and its bot facade ask it | a successful connect read as "my server is up" when the port was picked by one process and bound by another; reading the port's listener after a connect, since the port can change hands between the connect and that read; `process_owns_loopback_listener` or a `/proc/<pid>/fd` scan for a server that may be non-dumpable (its descriptors are closed to the caller); `ps` on macOS (setuid, so it cannot run in a sandbox that strips the elevation, which the bot facade runs in) |
| Spawn a system tool (`ps`, `lsof`, `netstat`, `taskkill`) | `trusted_system_bin(name)`, treating `None` as "unavailable". On Windows it searches `_windows_system_dirs()`: the `GetSystemDirectoryW` directory, then its `WindowsPowerShell\v1.0` and `OpenSSH` subdirectories (the inbox `ssh`, `scp`, `sftp`, `ssh-keygen`), all derived from that one API answer and never from `%SystemRoot%` unless the API fails. `test/test_host_introspection_trusted_bin.py` fails any gateway spawn of `ps`, `pgrep`, `sysctl`, `vm_stat` or `netstat` by bare name (skill scripts, which the agent runs in its sandbox, are outside it) | a bare argv name (resolved through a `PATH` that can lead with same-uid-writable dirs), or `shutil.which(name)` first with a fixed path as the fallback (the same `PATH` lookup) |
| Start Windows PowerShell 5.1 (`trusted_system_bin("powershell")`, the terminal's `powershell.exe`) | an environment from `windows_powershell_env(base, **extra)`: no `PSModulePath` in any letter case, so 5.1 builds its own module path from the registry. PowerShell 7 (`pwsh`) children keep it | the gateway's `PSModulePath` as is: a gateway started from a PowerShell 7 window carries 7's module path, and 5.1 then loads 7's copies of shared modules, which can fail (`Microsoft.PowerShell.Security`'s cmdlets do) |
| Spawn `git` | `trusted_git_bin()`: the quiet system-directory lookup, then on Windows the fixed Git for Windows roots (`_WINDOWS_GIT_DIRS`). The miss is logged only after both have missed, so a git the fallback finds is never reported as unavailable | `trusted_system_bin("git")` (git is never in `System32`, so every Windows host misses) or reading `%ProgramFiles%` (an environment variable can name an agent-writable directory) |
| Spawn `openssl` to verify a signed document (`platform/feed_trust.py`) | `feed_trust._trusted_openssl()`: on Windows first `usr\bin\openssl.exe` beside the `cmd` folder of each `_WINDOWS_GIT_DIRS` root (the copy Git for Windows installs in its default Program Files folder), then `trusted_system_bin("openssl")`, so the miss warning fires only when neither has one. A miss reads as unverified. The spawn names its files relative to its scratch `cwd` (that openssl parses its own command line, where `'` quotes) and passes `creationflags=_SUBPROCESS_NO_WINDOW` | `trusted_system_bin("openssl")` alone for this check (Windows has no openssl in `System32`, so every check fails there; `wheel_engine._openssl_bin`, the plain-pip upgrade command's own manifest check, still resolves it that way and fails closed on Windows), adding Git's `usr\bin` to the trusted system directories (it holds many tools besides openssl), or reading `%ProgramFiles%` |
| Resolve a system tool on the event loop (a periodically refreshed capability probe) | `trusted_system_bin_quiet(name)`: the same fixed-directory lookup with no miss diagnostic, reporting a miss in the caller's own words | `trusted_system_bin`, whose miss diagnostic walks `PATH` with `shutil.which` and can hang on an entry on a stalled mount |
| Decide whether an executable's PATH can be trusted (ownership, mode bits, writability by some account) | `traversed_components(path)` for the ENUMERATION, then the site's own predicate over every entry. It resolves the path COMPONENT BY COMPONENT, expanding each symlink it meets, and returns every directory the walk actually reads — the original spelling's side, each hop's side and the target's side — plus the final target, root-first, each once; `None` on `OSError` or past `_MAX_SYMLINK_HOPS`, which every caller treats as a refusal. `traversed_components_and_links(path)` is the same walk returning `(components, links)`, where `links` names each symlink it expanded, spelled under a directory `components` names: a question that admits a sticky directory needs their owners too, because an account that may write a sticky directory replaces only its own entries there. The trust QUESTION stays with the caller, because the sites ask different ones and must keep asking them: `_is_root_owned_path` (`trusted_aws_bin`: root's alone to change), `github_runner.validate_provider_executable` POSIX branch (not another uid's, not world-writable unless sticky; strict mode root-owned and unwritable; its multicall-link rule, Linux-only because elsewhere an ACL can grant write the mode bits do not show, reads `traversed_components_and_links`, since it admits sticky directories), `service.apparmor._substitutable_by_others` (no `0o022` bit, no third-account owner). Windows branches keep their ACL-driven lexical chains; the walker is `os.sep`-rooted and does not model drive anchors or junctions | `realpath` and then `.parents` / `os.path.dirname` (collapses the chain, so a hop through writable space — `gh -> /tmp/link -> /usr/bin/gh` — is never stat'd); a lexical `.parents` walk over the spelling as given (`os.stat` follows symlinks and `dirname` does not, so for `/usr/local/bin -> /opt/x/bin` the target's parent `/opt/x` is never visited); or walking BOTH endpoints' lexical chains (still names no hop in the middle). Adding another spelling of the walk for a new site |
| Decide whether a group write bit admits an account other than this one | `group_write_admits_another_account(path, gid)` with the path's `st_gid`: the one question every check crediting a group write bit to its owner asks, so one directory gets one answer (`cloud.source._first_replaceable` for the chain holding a staged source tarball, `github_runner._who_can_change` for what a provider CLI link's path reads). `None` means the bit admits this account alone. It reads the POSIX access ACL first (`_acl_admits_another_account`): with an extended ACL the group bits are its MASK, so a named entry can write behind a bit that looks private; only an EFFECTIVE write counts (entry AND mask), a named user that is this account or root is trusted, and a named group gets the membership question. No ACL API (macOS, BSD) or no ACL leaves the mode bits as the test; any other read failure or an unrecognised value fails closed. Then the membership (`_group_shared_with_another_account`): `gr_mem` of every group entry carrying the gid (`getgrgid` returns one, and a second entry from `groupadd -o` grants the gid to its own members), plus a passwd enumeration that must contain this account. Any other answer is a noun phrase naming whom the bit may admit, for an operator-facing message; anything unreadable is such an answer, never `None`. POSIX only: on Windows the staging walk reads the ACL instead, and the link rule runs only on Linux | counting every group write bit as a foreign writer (a user-private group's bit is the owner's own); reading the bit as the owning group's permission without reading the ACL; refusing every ACL (a read-only entry or a default-only ACL lets no one else write); trusting `gr_mem` alone (an account whose primary group it is never appears there), `getgrgid`'s one entry, or a passwd enumeration that does not contain this account; a check asking one half, or its own copy of the question |
| Spawn the AWS CLI (`aws`) | `trusted_aws_bin()` — `trusted_system_bin` plus a `/usr/local/bin` fallback (the installers' default `--bin-dir`), accepted only when `_is_root_owned_path` finds every entry of `traversed_components` (see the row above: every directory the walk reads, including the directories on a symlinked component's target side, plus the final target) root-owned, not group/world-writable, and (via `os.access(..., effective_ids=True)`, the only form that reads a POSIX ACL) not writable by the non-root account through an ACL entry `st_mode` cannot express. Running AS root DECLINES: there `os.access` answers True for everything, so the ACL arm has no signal, and the entry it would catch grants a NON-root user write — the one case root must not execute. Only the `/usr/local/bin` fallback is lost under root; `trusted_system_bin` does not route through this. The fallback also refuses a `#!` SCRIPT (`_is_native_program`): a shebang names its interpreter in the file's CONTENT, which the path walk never validated, and `sudo pip install awscli` against a pyenv Python produces exactly that — AWS CLI v2 ships a native executable, so the case this exists for is unaffected. Both conditions live in ONE predicate, `_local_aws_bin_is_trusted`, because the resolver and `aws_bin_declined_on_ownership` both ask and must never contradict each other about one file. Debian policy has `/usr/local` subdirectories `root:staff` mode `2775`, so the fallback DECLINES by default on stock Debian/Ubuntu: intended, because a `staff` member can replace the binary. A diagnostic must then report the decline with `aws_bin_declined_on_ownership()` rather than as absence | adding `/usr/local/bin` to `_TRUSTED_SYSTEM_BIN_DIRS` (Intel macOS Homebrew owns that directory as the console user, so membership alone would let a same-uid process supply `ps`, `lsof` and every other pinned tool); or validating the path with `realpath` (collapses a chain, so a hop through writable space vanishes) or a lexical `dirname` walk (`os.stat` follows symlinks and `dirname` does not, so a symlinked component's target ancestors are never seen) |
| Read a Windows system tool's ANSWER (`schtasks /Query`, `tasklist`, `sc query`) | the tool's **exit code**, or a fact the program under test recorded itself | parsing its stdout (column headers AND status words are translated by the UI language, so a match on `"Running"` reports every instance down on a non-English host — the fail-OPEN direction) |
| strftime no-pad | `strftime(dt, "%-I")` | bare `dt.strftime("%-I")` (`ValueError` on Windows) |

The shared POSIX process snapshot requests each column separately:
`ps -A -o pid= -o ppid= -o lstart=`. Some `ps` implementations parse the commas
after an empty header as part of that header, returning only PIDs. Separate
output options preserve the parent and start-time fields that descendant
discovery and PID-reuse checks need, even when the combined form exits successfully.

**Its relationship to `pinned_fs`.** That module owns this discipline and says so —
mechanism in one place, callers as thin consumers — and `PinnedDirectory` is the
cross-platform arm of it, not a second opinion. What decides the split is the import
direction: `pinned_fs` imports THIS module for its Windows no-reparse open, so nothing
here can import it back. The Windows arm has to live at this layer anyway, because it IS
platform mechanism (`CreateFileW`, a share mode omitting `FILE_SHARE_DELETE`,
`st_file_attributes`) rather than the `dir_fd` discipline `pinned_fs` is built from —
and `supports_pinned_walk()` means "`dir_fd` opens are available" to every one of its
existing consumers, which read it to DEGRADE on Windows, so a Windows-capable pin cannot
hide behind that boolean without changing what it promises them. The one thing genuinely
spelled twice is the POSIX open-flag triple (`pinned_dir_flags()` here,
`dir_flags()` there); `test_pinned_directory.py::TestItDoesNotDivergeFromPinnedFs`
asserts the two are equal and records the one place the modules deliberately differ (a
hardlinked file is refused on this read, where `pinned_fs.read_file_pinned` allows it),
so neither can drift without a red test.

## Internal Python child user-site isolation

Every Kiro Crew-owned Python service, helper, and runtime dependency installer that
can run under the bundled interpreter routes argv through `isolated_python_argv`.
The helper adds `-s` for the bundle and for parents whose user site is already
unavailable, removing the interpreter's user-site directory without dropping
`PYTHONPATH` or other required environment settings. A `-m kiro_crew...`
self-launch additionally passes `-P`, so the cwd is not imported from. A caller
that already carries `-I` stays unchanged; `-I` is stronger because it also ignores
Python environment variables and the cwd. A non-bundled parent that currently allows
the user site preserves that policy because Kiro Crew itself may be installed there.

A module-style child that imports `kiro_crew` from the parent's own user site
keeps the parent's user-site policy. Isolation is forced only when the parent's
own launch rewrite injects the child's import path, never because the child
inherited `PYTHONPATH`. A caller MUST therefore pass `force_isolation=True`
only for that launcher-injected path, such as the path-based dependency shim,
or for a script or entry path that does not import `kiro_crew` from the user
site. The explicit override keeps `-s` on non-bundled, user-site-enabled
interpreters only where removing the user site cannot remove the child target.

This contract does not apply to user-authored cron scripts, project test commands, or
other workloads whose documented environment may include `--user` packages. The
explicit inventory in `test/test_internal_python_isolation.py` names the internal
boundaries; any resident runtime worker's module launch follows the same unforced
parent-policy decision. Adding one requires routing it through the helper and adding it
to that inventory, so a later spawn cannot silently return to the user-site-dependent
behavior.

## TLS trust bootstrap across an in-app restart

`kiro_crew._ssl_compat._ensure_ssl_certs` runs in the startup prelude of every entry
point (`__main__`, `cli`, `gateway_entry`, `mcp_gateway.gatewayd`) before any HTTPS client caches an
SSL context. Its order is the clean-start order: an operator's `SSL_CERT_FILE` wins
outright (one warning when the file it names cannot be found, nothing else touched);
Windows injects CryptoAPI evaluation (`truststore`) for this process and exports nothing
(`rustls-native-certs` in the kiro-cli child treats `SSL_CERT_FILE` as a replacement for
the platform store, so a public-roots bundle would subtract every private CA); macOS
injects Security.framework evaluation for this process; then the interpreter's own
default cafile (nothing to export), then the Linux distribution bundles in
`_CA_CANDIDATES`, then certifi's bundle. The found bundle is exported as
`SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` for the children that cannot inherit a
process-local injection (kiro-cli, Node MCP servers).

`requests` reads neither `SSL_CERT_FILE` nor OpenSSL's default paths (`verify=True`
trusts `REQUESTS_CA_BUNDLE`, then `CURL_CA_BUNDLE`, then certifi), and the operator and
default-cafile branches above export nothing. So the in-process `requests` clients take
their CA file from `requests_trust_file()`: the file `ssl.get_default_verify_paths()`
names, which `ssl` clients load (the operator's `SSL_CERT_FILE`, else the default cafile,
which Windows skips). `requests` takes that file alone, without the default directory
(Debian, Ubuntu) or the Windows system store `ssl` clients also trust, so an operator's
`SSL_CERT_FILE` is the whole CA set for these clients, as `REQUESTS_CA_BUNDLE` is where
truststore is not injected. It is none when either `requests` variable is set, and while
truststore is injected (macOS, and Windows without `SSL_CERT_FILE`), which leaves system
trust to truststore: a file handed to its contexts would add every root in it as a
static anchor. The OTLP metric and span exporters pass it as `certificate_file` unless
an `OTEL_EXPORTER_OTLP_*CERTIFICATE` variable is set, and the Kiro telemetry session as
`verify`. No variable changes, so children see the same environment either way.

The injection does not load `urllib3` and `requests`. `truststore.inject_into_ssl()` gives
its class to `ssl` and then imports both only to hand it to them as well; one that loads
later takes it from `ssl` itself. `_inject_into_ssl` calls that function only when one of
the two is loaded already, or when the installed `requests` keeps a context of its own
from its import on (2.32.0 to 2.32.4), which only `truststore` replaces.

With truststore injected, every in-process HTTPS client verifies through the platform
first, and a CA file it loads (certifi's, `REQUESTS_CA_BUNDLE`, `AWS_CA_BUNDLE`, an
`OTEL_EXPORTER_OTLP_*CERTIFICATE` file) is tried after the platform, never instead of it.
`SSL_CERT_FILE` is the one exclusive override, because the prelude does not inject while
it is set.

The certifi export is **install-pinned**: `certifi.where()` is
`<prefix>/lib/pythonX.Y/site-packages/certifi/cacert.pem` inside the running install.
The in-app restart seams hand the successor this process's environment
(`platform_compat.reexec_launcher` / `reexec_python_module` behind the dashboard's
update and restart actions, `service.live_target.maybe_reexec` for a live-target
cutover), so a successor re-enters the prelude holding its predecessor's value.
Honoured as an operator override, that value keeps the successor pointing at the
previous install's bundle; once an upgrade or an installer re-run deletes that tree
every TLS handshake fails until a restart from a clean environment.

The rule is shared with the other install-pinned runtime export,
`LLAMA_CPP_LIB_PATH`: **a value the runtime exported is its own transitional value, not an
operator's, however it is inherited.** That variable reaches the rule by the opposite
route, because no child needs it: each entry prelude calls `drop_inherited_lib_path` to
REMOVE an inherited bundled-shaped or empty value outright (keeping it in
`dropped_inherited_lib_path` for `kirocrew doctor`), `operator_lib_path_override` is the
one classifier for what counts as an operator's value, and the loader hands this install's
directory to the vendored runtime through the process-local `sys.modules` seam
`_LIB_PATH_SEAM` rather than the environment — so nothing is left in the environment for a
marker to vouch for. Here the export must stay in the environment — the children need it — so the
runtime publishes its provenance beside it, **one marker per variable it assigns**:
`KIROCREW_EXPORTED_SSL_CERT_FILE` and `KIROCREW_EXPORTED_REQUESTS_CA_BUNDLE`, each holding
the value `_export_ca_bundle` wrote into that variable, and each published only when the
call assigned the variable — `REQUESTS_CA_BUNDLE` is only defaulted, so an operator's
value found there gets no marker, not even when it equals the bundle this install derives
(an operator who pinned `REQUESTS_CA_BUNDLE` to `$(python -m certifi)` of this very
install; one path marker shared by both variables would have vouched for theirs too).
`_inherited_export_reason` is the one classifier, and it answers yes in exactly one case:
the variable equals its own marker. A successor inherits a variable and its marker
together, so it reads its predecessor's export as what it is; an operator sets the
variable alone, so theirs never matches. **Nothing else is provenance** — not the path's
shape, and not the directory it lies in, Kiro Crew's own install trees included. An
operator who set `SSL_CERT_FILE` to a certifi bundle of their own (`$(python -m certifi)`,
or one they appended a private CA to) holds a working policy while the file exists and a
fail-closed one once it does not — every handshake fails until they repair the pin, as
they chose; an operator can place a restricted bundle inside this runtime's own venv, and
a tree the installers delete takes that pin with it, leaving a fail-closed state that is
theirs rather than a stale export to re-derive over; and on macOS an explicit bundle is
also an exclusion (it bypasses the Security.framework injection, so the Keychain's CAs are
not trusted). Re-deriving over any of these would widen trust past what the operator
chose, so the prelude infers nothing from a path. It reads no data home and does not load
the config package or the update engine; the test file pins its import set at `kiro_crew`
and `kiro_crew._ssl_compat`, the same on every platform.

The one value this leaves unrecognised, by design, is a predecessor's export from **before
the provenance existed**: it reads as an operator's and is kept. While its file exists it
works (the managed-venv update engine keeps the current tree and the previous one, so a
predecessor's bundle survives one update and is pruned after the next); once that tree is gone the successor fails closed, and the
existing missing-file `WARNING` names the file and the way out — "if an earlier Kiro Crew
install exported this value, start it from a clean environment". The producing case is
narrow and one-time: an installer re-run deletes the retired `<data home>/venv` under a
running gateway (`cli.sh` retires it without stopping the service), and the operator then
uses the in-app restart rather than a service restart. One clean start heals the lineage
for good, because this runtime publishes the provenance and every later restart is
recognised.

A runtime value in either variable is dropped before the operator check (so a stale
`REQUESTS_CA_BUNDLE` beside an operator's `SSL_CERT_FILE` does not survive either), the
inherited provenance is dropped with it, and trust is derived for this install in the
clean-start order above, so a successor behaves exactly as a fresh start on the same host
would: the system bundle wins where there is one, the same install re-exports the same
path with nothing logged, both entry points running the prelude in one process see their
own export and keep it silently, and an operator's `REQUESTS_CA_BUNDLE` beside the
runtime's `SSL_CERT_FILE` survives the restart untouched. One `WARNING` line names each
value that changed and the reason it was judged the runtime's — WARNING rather than INFO,
because this runs in the prelude before logging is configured and the last-resort handler
drops everything below WARNING. `LLAMA_CPP_LIB_PATH` answers that same constraint the
other way round: its prelude records the removal silently, and the embedding loader emits
the one INFO line later, once logging is in place. Not on Windows: the prelude
exports nothing there, so no Kiro Crew process can have left a value behind, and whatever
is set is an operator's. `test/test_ssl_certs.py::TestInheritedInstallPinnedBundle` pins
the rule, including the two-bootstrap restart with the first run's environment carried
into the second against a pruned bundle, a dead pin without provenance kept even inside a
former install tree (with the clean-environment clause in its warning), an operator's
`REQUESTS_CA_BUNDLE` at the derived path kept across an upgrade restart while the
runtime's `SSL_CERT_FILE` beside it is re-derived, the two-module import set of the
prelude, and the operator's certifi pin on macOS that keeps its exclusion.

## Confined decision-log append

`platform_log_append.append_line` owns the decision log's filesystem transaction.
The configured home is resolved once as the trusted anchor; the immediate log
subdirectory and daily file are never resolved through links. POSIX pins the
anchor with `pinned_fs.pin_parent`, creates the directory relative to that pin,
and opens the directory and leaf with no-follow flags. Windows opens the resolved
anchor and the log directory with `FILE_LIST_DIRECTORY` access and read-only
sharing (attribute-only access takes no part in Windows sharing, so it would pin
nothing), rejecting reparse attributes on both, so a data-write or delete open of
either directory is a sharing violation while the append runs. The leaf uses
`CreateFileW` read/write, open-or-create, without following reparse points, and
its `GetFinalPathNameByHandleW` path must equal the pinned directory plus the
leaf name; a swap that landed before the pins is refused rather than written
through. Every native handle or descriptor is closed on failure as well as success.

Fresh POSIX directories/files request 0700/0600; existing modes are untouched.
The leaf is created with `O_CREAT | O_EXCL`. If another creator won or the file
already exists, one non-creating open uses the same pinned directory and retains
`O_NOFOLLOW`, `O_APPEND` and `O_NONBLOCK`. This avoids Darwin's concurrent
nonexclusive-create `ENOENT` without re-resolving the parent or following a
swapped link. A leaf that disappears between that `EEXIST` and the open is one
more lost interleaving: the existing bounded create-directory retry runs the whole
pinned sequence again, so the record is still written, through the same exclusive
no-follow create, under the same resolved anchor. Each failed attempt closes its
descriptors. Exhaustion raises `FileNotFoundError` naming the full path.
Other open errors propagate. Windows keeps its native open-or-create path.
Windows uses inherited ACLs, not a claim that POSIX mode bits enforce privacy.
The open file must be regular and have exactly one hard link. The existing
cross-platform file lock spans EOF validation, short-write/EINTR retries and
rollback. File offsets are explicitly reset inside the lock, including on Windows.
Lock acquisition and retries share a finite deadline that starts once the log is
open, so the create-and-pin ahead of it never spends the budget it cannot be
cancelled by. The OPEN carries a second budget of the same length, spent only on
Windows and only on `ERROR_SHARING_VIOLATION`: another process holding a transient
handle with narrower sharing than the access asked for is what contention looks
like there before the lock is reached, so the open is retried for that one error
while the budget lasts and reports it unchanged afterwards. Two budgets rather
than one because a slow open must not reach the lock with nothing left; the retry
covers the open alone, so no partial write is ever replayed. No additional worker
is spawned; a stalled filesystem syscall itself is not cancellable by either
deadline.

A DELETE meets the same transient hold. When `pod down` removes a pod's Task
Scheduler `.cmd` wrapper, the pod's own processes are already drained, but a
process the backend does not own (the Task Scheduler service finishing with the
action file, an indexer or AV scanner) can still have it open, and the delete
fails with `[WinError 32]`. `pod.windows._unlink_waiting_out_sharing` retries that
one error under a bounded deadline and re-raises it unchanged once the deadline
passes, so a real leak still fails closed; every other error raises at once. The
startup rollback of a cancelled `pod up` deletes the same wrapper through the same
helper. A teardown that deletes a file another process may have just used follows
the same rule: retry `ERROR_SHARING_VIOLATION` only, with a deadline, never any
`PermissionError`.

On write failure, rollback removes only the bytes counted for that append when
the file has exactly the expected size. Existing bytes or unrelated growth are
never truncated. A pre-existing torn tail, including one left by failed rollback
or process death, is terminated with a newline before the next record is written,
so one torn row costs one unparseable line and never joins the record after it.
This is best-effort observation, not a
durable journal: no fsync or crash-atomic publication is promised. POSIX locks
serialize cooperating writers, not arbitrary same-user mutations or hostile
filesystem mounts. Descriptor pinning prevents redirected opens, not POSIX rename
of an already-open inode outside its original directory.

The retention sweep reuses the same pin: `pinned_log_dir` yields the no-follow directory descriptor on POSIX (names are listed with `scandir(fd)` and removed with `unlink(name, dir_fd=...)`) and holds the directory handle on Windows, so a swapped directory link cannot redirect a deletion. The decision caller catches append failures and warns without failing its turn.
`test/test_platform_log_append.py` exercises ordinary appends on every platform,
link refusal, short writes, rollback, concurrent writers, deadlines and cleanup.
Native Windows cases also require rename and directory-write-handle exclusion,
refusal of a redirected leaf handle, and release after failed CRT handle
conversion; Linux simulations do not verify these.

## Embedding threading and cancellation

Embedding cancellation uses `threading.Event` and monotonic deadlines on all
supported platforms. It cancels queued work, not a running native inference.
Executor admission follows the underlying future's completion, never the
cancelled asyncio waiter's lifetime. Cache stripes and dispatch locks never
cover native inference; store alignment holds only Python locks and performs
no model load or inference.

## Exact-handle descendant continuity on Windows

An open Windows process handle pins its process object and prevents PID reuse even
through exit; reuse is possible only after exit and the last handle closes
([Windows process-object lifetime](https://devblogs.microsoft.com/oldnewthing/20110107-00/?p=11803)).
Exact-handle tree discovery retains root/descendant handles through its scans;
retained PIDs cannot hide a replacement while their handles remain open.
Host-effect tests must attempt authoritative teardown in `finally`; OS refusal or
incomplete identity proof must fail loudly and preserve isolated HOME/service
evidence, never certify zero residue or invoke an unsafe duplicate cleanup authority.
Service-free, newly owned precondition cleanup is a separate case.

`windows.stop` requires a boot-contained Job descriptor or a generation-bound
kernel-zero receipt. The CLI reserves the run before scheduling; the supervisor
claims it under a separate short lock, assigns the initial child while suspended,
and atomically publishes its exact identities before resume. A legacy PID record,
marker, HOME or task without that protocol refuses reclamation.

Before `/End`, stop opens the existing Job and pins its publisher and available
initial process by exact identity. Access/query failures never mean death. After
retiring the publisher it requires a successful Job zero-count query and persists
a receipt. A publisher may also publish that receipt as its final action after
draining, with no further child creation or resume. Receipt consumers still retire
the publisher before cleanup. The receipt survives task-deletion, sidecar-deletion
or HOME-cleanup failure. Authoritative teardown must delete the handoff marker,
PID record and result sidecar successfully before consuming the receipt after the
full seven-sweep HOME cleanup. A retry uses the same generation's receipt even if
the Job has disappeared; supervisor-side diagnostic cleanup remains best-effort.
This covers unobserved restart branches without reconstructing dead intermediaries;
marker/PID record removal and polling history do not authorize reclamation.

`descendant_termination_handles` checks every first-snapshot edge against exact
handle creation/exit times, then rechecks identity and lifetime bounds after a
second snapshot. If an observed intermediary exits and disappears from Toolhelp,
its pinned handle preserves the first edge only when the second identity read
confirms the same PID/creation time and a published exit time. A surviving child's
PPID must still agree; its creation time must precede that intermediary's exit.
Changed parent links and positively disproven identities/lifetimes are excluded.
Unknown is not an exclusion: an unopenable candidate must be absent from a fresh,
successful full process snapshot, or be positively disproven by creation order,
or discovery raises `OSError`. Creation order disproves descent because a
descendant is created after the root it descends from: a chain node whose process
already existed before the root holds a recycled PID naming an unrelated process,
so it disqualifies itself and every observed PID whose only ancestry route to the
root runs through it, including a descendant whose own termination handle opened
successfully -- those handles are closed before discovery returns. That instant is
read through a validated query-only handle, which answers where a termination
handle is refused; a node already pinned by a handle is read from that handle
instead, whose object cannot have been recycled. The drop is abandoned wholesale,
and discovery raises, when any disqualified PID is a retained identity: dropping
it would discard authority an earlier scan already proved. Creation order
disproves nothing, and discovery raises, when the instant is unreadable, when the
query-only handle is itself refused, or when the instant is at or after the
root's. Absence alone
is insufficient when that same fresh snapshot contains an entry referencing the
observed, now-vanished unopened parent: discovery refuses even if the child and
its descendants first appeared after the initial snapshot. The one exception is a
referencing entry whose own creation instant predates the root: an orphan that
already existed before the root names an earlier holder of the recycled PID, not
the vanished candidate, so it neither blocks discovery nor joins the tree. Such
an orphan was already listed under the same parent by the initial snapshot, so
any other entry refuses without a query. Its children are strangers too, and
their handles are closed with the orphan's, but only when each of its children in
either snapshot is pinned by a termination handle opened in the same call, is
still listed under the orphan by the fresh snapshot, and has no child of its own
in either snapshot: an unpinned PID may hold a new process by the fresh
snapshot, a PID reused before its handle opened shows a different parent there,
and a grandchild's parent PID may have been recycled from a process of the tree.
Otherwise the referencing entry refuses. A console host that exits before its
handle opens leaves exactly this shape when its PID was recycled from a process
whose children outlived it. This exception is deliberately narrower than the
creation-order disproof above, which drops a disproven node's whole numeric
subtree. Skipping this refusal is sound only one level below a process proven
older than the root, and only for children pinned as described, so the two rules
must not be merged. This guard reports
only a total and at most three child/parent PID pairs, takes no extra snapshot,
and grants no identity or termination authority. A vanished unopened child with
no fresh descendant reference remains admissible.
A false `pid_exists` result does not replace the fresh snapshot: only the snapshot shows an entry that still references the vanished candidate.
Unreadable opened/retained identities, missing live objects, and a surviving
child whose vanished unpinned parent has no lifetime proof also raise, so callers
must preserve HOME/task state rather than certify a partial tree as drained.
For an unopenable candidate still present in the fresh snapshot, the refusal
includes failure-only diagnostics for at most three candidates and eight PIDs
per first/fresh ancestry chain. The opener captures the immediate native error
(or Python exception type only); the report includes the root identity at scan
start and current identity/lifetime observations from already-pinned relevant
handles. A separate query-only handle may observe the candidate for this report,
but is always closed and is explicitly unvalidated: no diagnostic observation
changes the refusal or provides kill authority, which is why the creation-order
disproof above is a distinct validated read taken before the refusal is decided.
Diagnostic failures leave the original refusal intact.
No command lines, environment, file contents, or unrelated process inventory
are emitted, and successful discovery does not collect or log this report.
All newly opened handles are closed on failure, including failures partway through
opening candidates; root and retained handles remain caller-owned. Positively
rejected newly opened handles are closed before returning the proven subset.

This covers an **already observed, handle-pinned** chain. An intermediary that died
before it was ever observed/pinned remains unverifiable; a single numeric snapshot
is not enough to recover that chain. The deterministic and self-owned native
regressions are in `test/test_platform_compat_process_tree.py`, `TestProcessDescendants`.

## Windows streaming spawns build their child off the event loop

On the Proactor loop, CPython runs `CreateProcess` inside the subprocess
transport's constructor (`_WindowsSubprocessTransport._start` ->
`windows_utils.Popen`), before the transport's first await. A host whose
endpoint protection holds `CreateProcess` for seconds therefore holds the
gateway loop for seconds: every MCP probe and heartbeat on it stalls, and the
loop-stall watchdog exits the gateway.

`platform_compat_offloop_spawn` splits the transport build in two:

1. A worker on `spawn_executor()` (a bounded `mc-spawn` pool whose `submit` only
   enqueues, see [below](#the-loops-thread-pools-never-wait-on-a-worker-start)) builds the `Popen`:
   `CreateProcess` plus the overlapped pipe handles. No loop state is touched.
2. On the calling loop, a subclass of the stock transport whose `_start` is the
   interpreter's own `_start` with its `windows_utils.Popen` lookup answered by
   that finished object binds it: the process-handle wait and `_connect_pipes`
   run unchanged.

The caller receives the same loop-bound `asyncio.subprocess.Process` a stock spawn
returns, so stdin/stdout/`wait()`, terminate paths and the cleanup reservation's
exact-handle capture (which still happens at `CreateProcess` return, now on the
worker) are untouched. A cancellation during step 1 cannot stop the worker: the
spawn waits for it, adopts any child it built and tears it down with `close()` then
`_wait()`, exactly as a cancellation at the stock `await waiter` does. When the
worker's build fails after such a cancellation, the spawn still raises
`CancelledError` (chained from the build error) so the caller's cancel is not
turned into an ordinary spawn failure; so does a cancelled spawn whose pool could
not start a worker for it (no child exists then).

Both gateway entry points (`gateway_entry.start` and `gatewayd.main`) pass
`gateway_loop_factory()` to `asyncio.run`. On Windows it returns
`OffLoopSpawnProactorEventLoop`, whose `_make_subprocess_transport` takes this path,
so every `create_subprocess_exec` / `create_subprocess_shell` on the gateway loop
(ACP agent start, MCP server start, the Windows script-hook shell arm) is covered
without a per-call-site change. The owned ACP spawn in `platform_compat_wintree`
calls `make_subprocess_transport_off_loop` with its capturing `Popen`. If an
interpreter's `_start` no longer spawns through `windows_utils.Popen`, the spawn
refuses before creation rather than silently spawning on the loop. The guards are in
`test/test_windows_spawn_off_loop.py`: a slow simulated build must leave a heartbeat
on the loop ticking, on POSIX through the same helper and on the Windows CI shards
through a real Proactor loop with `CreateProcess` delayed.

## POSIX gateway spawns build their child off the event loop

The Unix loop has the same shape: `_UnixSubprocessTransport._start` calls
`subprocess.Popen`, which returns only after the child forked and exec'd. Off
Windows, `gateway_loop_factory()` returns a factory for
`OffLoopSpawnUnixSelectorEventLoop`, which builds each child on the same worker
pool with `make_subprocess_transport_off_loop` and the stock Unix transport, then
registers it with the loop's child watcher (`after_init`). The watcher comes from
`_posix_child_watcher`: the loop's own on CPython 3.14, the policy's on 3.12 and
3.13. A `FastChildWatcher` (it reaps with `waitpid(-1)` and drops the exit of a pid
registered late) or an inactive watcher sends the spawn down the stock path, and
that fallback logs one warning per process. The factory calls `set_event_loop` on
the loop it builds, as `asyncio.run` does for its own loop; on 3.12 and 3.13 that is
what attaches the macOS kqueue watcher `_install_child_watcher` installs.

The worker removes the wait for the child's exec, not the fork itself: CPython holds
the GIL for the whole `fork()`, and on macOS (no `vfork`) a fork copies the gateway's
memory map. So the App Store's git children, which run in bursts, start without a
fork. Inside `sandbox_rlimit.fork_free_spawns()` -- opened per row by the manifest
fan-out `_gather_bounded` -- `create_subprocess_limited` passes `close_fds=False` and
no `cwd` / `start_new_session`, which lets `Popen` start the spawn shim with
`posix_spawn`, and the shim does those three jobs itself (`--setsid`, `--chdir=`,
`--close-fds`) before it execs the command. A spawn that needs `pass_fds`,
`process_group`, `umask`, `user`/`group`, or a `chdir_fd` keeps the fork start, as
does every spawn outside that scope (ACP sessions included). With a 3 GB heap and
`vfork` off, a `git --version` spawn held the loop 144 ms on the stock loop, 62 ms
built on the worker with a fork, and 0.5 ms with `posix_spawn`.

The guards are `test/test_spawn_off_loop.py` (a held `Popen` must leave the gateway
loop turning; cancellation reaps; the fallback logs once) and
`test/test_fork_free_spawn.py` (no fork start inside the scope; cwd, session and
inherited-descriptor closing match `Popen`'s; the scope is per task; the manifest
fan-out opens it).

## A thread's answer waits behind the calls it queued

`await asyncio.to_thread(f)` and `await loop.run_in_executor(pool, f)` resume their
caller after the calls `f`'s thread queued with `call_soon_threadsafe`, and after the
first step of every task created before the await. Code relies on that: a give-up hook
handed to the loop during `TaskStore.run` has run by the time the caller continues.
CPython 3.13.12 and 3.14.3 dropped it as a side effect of gh-105836: when the thread
has already ended by the time asyncio starts to watch it, the answer is set on the spot
and the caller resumes first. Both loop classes `gateway_loop_factory()` uses therefore
inherit `loop_thread_answers.QueuedThreadAnswers`, whose `run_in_executor` hands a
finished answer over through the loop's queue. On an interpreter without the change
the answer is never finished there, so nothing is added.

It covers `run_in_executor` and what is built on it (`asyncio.to_thread`,
`getaddrinfo`) on the gateway's loops. A direct `asyncio.wrap_future`, or a loop from
`asyncio.run` in a short CLI command, keeps the interpreter's own order, so code there
must not count on a queued call having run. `test/test_loop_thread_answers.py` pins
the order on every Python with a pool whose threads always end first.

## The loop's thread pools never wait on a worker start

CPython's `ThreadPoolExecutor.submit` holds `concurrent.futures.thread._global_shutdown_lock`,
one lock for every pool in the process, while it starts a worker, and `Thread.start()`
waits for the new thread to run. On a Windows host near its commit limit a start takes
seconds, so every other thread's `submit` waits on that lock, an idle worker
notwithstanding, and a pool with no idle worker starts the new one on the caller's
thread. The loop thread submits to the default executor (`asyncio.to_thread`,
`run_in_executor(None, ...)`, the loop's `getaddrinfo`), to `spawn_executor()` for
every child built off the loop as above, and to the thread pools `kiro_crew.executors`
builds (`subprocess_executor()`, `discovery_executor()`, `maintenance_executor()`,
`crew_log_executor()` and the rest), and to the task store's one-worker writer
(`TaskStore.run` / `post`, the `taskq-writer` thread). Each opener of a store the
loop reaches calls `taskq.start_writer` off the loop: `taskq.open_default_store`
(the manager's startup worker) and the shared-crew admission gate's opener (under
`asyncio.to_thread`). So the loop's first call only enqueues. A start the host
refuses there closes the store and raises `TaskStoreUnavailable`, which each opener
already handles off the loop as a store that cannot open (the manager's reopen
backoff), rather than leaving the start to the loop. A store built any other way
(the doctor's diagnostic reader, tests) builds its writer on first use.
`TaskStore.close()` shuts it down with `cancel_futures`. The loop also submits to two
more one-worker writers, built on first use: the notification log's
(`_notification_io_executor()`, the `notif-io` thread), where
`NotificationCoordinator.deliver` queues each stored notification with
`run_in_executor`, and the member event log's (`eventlog_hooks.io_executor()`, the
`eventlog-io` thread), where a loop-side member row queues its append through
`eventlog_hooks.submit`. Neither owner shuts its pool down; the exit hook below joins
their queued writes. The path resolver's `SubprocessPoolExecutor`
(`executors.path_resolve_executor()`) builds its two thread pools in its constructor:
its `submit` runs on the `-inline` pool, which has two workers more than the pool has
children, one per app-row listing kind (the app-rows listing submits there from the
loop on a cache miss), and where `select` cannot watch a pipe (Windows) a request with
a deadline is read on the `-read` pool while the caller, the loop for the path gate,
waits on it. Its `shutdown()` shuts both down. With Runtime Fabric on, the reaper of a pool
whose idle children it has stopped waits for the next request or the shutdown instead of
waking every half second. Seven more take the loop's work, and the
first call that needs one builds it on a `subprocess_executor()` worker, so the loop
starts none of their threads: `cron_tools_pool.cron_tools_executor()` (each
`POST /api/crons/tools` call, whose start wait covers the build),
`subagent_replay_scope.replay_executor()` (the reads behind a chat's sub-agent cards),
`acp.tool_commands.read_pool()` (the reads of the commands an engine runs),
`chat_history_cached._builds()`'s one worker (a search inside a chat starts its
cache build), `crew_log.slot_prime`'s one worker (a reader's request for a cold
fold), each open terminal's one reader (`read_pty` in `handlers/terminal.py`, every
read of the shell's output) and a state import's one upload writer
(`part_stream.stream_part_off_loop`). Feishu's two pools, for replies and for files, are
built with their client on a default-executor thread. The loop also submits to an
in-process app's own
pool: the backend SDK's `blocking_pool` (App Kit seam level 68,
[app-kit-platform](../modules/app-kit-platform.md) §40) builds a new one of the class
below on each call, which the app owns and shuts down. Other stdlib
pools outside `kiro_crew.executors` are still stdlib `ThreadPoolExecutor`s until each is
checked for a loop-thread submit. What a bounded call into a pool of `kiro_crew.executors`
raises when its time runs out is defined in `executor_timeouts.py` and imported from
`kiro_crew.executors`.

All of them are `enqueue_only_pool.EnqueueOnlyThreadPoolExecutor`
(`configure_default_executor` installs `start_lane.StartLanePool` as the default executor:
the same class, on which the steps of a start no person waits on take turns,
[subagent](../modules/subagent.md#starts-take-turns)). Its `submit` takes
only the pool's own lock, never one held across a `Thread.start()`, and puts the call
on `_work_queue`. Building a pool starts its first worker and then one grower thread,
both on the building thread (a shared pool's getter in `kiro_crew.executors` holds
`executors._lock` across them, once per pool; `memory_preparation_executor()` builds a
fresh pool per call), so a pool always has a worker and only growth waits on the
grower, which starts the rest up to the cap. A slow start therefore delays only work
waiting for a new worker, and the running workers keep taking work. A first worker the
host refuses to start (thread or commit exhaustion) raises its error to the builder,
so from the getter where the caller submits, as the stdlib's first `submit` raised it
to the same caller, and nothing of the pool is kept; the next getter call builds it
again. A refused growth start leaves the queue to the running workers, and the next
`submit` asks again. A worker finds the queue empty and marks itself idle (one
`_idle_semaphore` token) in one step under `submit`'s lock, the lock `submit` queues a call
and takes a token under, so a call that takes a token always has an idle worker to run it,
and one that finds none asks the grower. It subclasses `ThreadPoolExecutor` because
`loop.set_default_executor` accepts nothing else, and keeps `_work_queue` because
`turn_timing` and `cron_queue_depth()` read its depth. Its threads are daemons:
`shutdown()` stops them with one sentinel (and `cancel_futures` cancels queued work),
and a pool dropped without a shutdown stops them through a weak reference. A call
queued before `shutdown()` still runs. `shutdown(wait=True)` joins the grower before
the workers, so it returns only once every worker it started has finished.

Each queued item carries its `submit` time (`time.monotonic()`), and the worker reads
the clock when it takes the call and when the call returns. A call that waited 1 s or
more for a worker writes, once it returns, one WARNING
`pool queue wait: pool=<thread-name prefix> fn=<module.qualname> wait_ms=… run_ms=…
suppressed=…`, so a slow route can be told apart as a full pool or slow work. The name
is read from attributes, never `repr`, so no argument value reaches the log; an
`asyncio.to_thread` call is named by the function it runs, not `Context.run`. At most
one line per pool per 60 s is written; `suppressed` counts the slow calls since the
previous line. A call that never returns writes nothing here. The line names the call that
waited, not the ones that made it wait: `describe_running()` names those from the pool's
record of each busy worker's call, each with its innermost four Kiro Crew frames as
`<file>:<line> <function>`, outermost first, joined with ` > `, or `?` when the call
ended during the read. The watchdog logs it for the
default executor (`default executor busy: …`, *Default-executor liveness* in
`modules/slack-gateway.md`).

At interpreter exit every such pool's work is joined as the stdlib joins its own
pools', so queued and running work (an update apply, a crew-log or memory store write)
still finishes. One hook does it, registered at import through
`threading._register_atexit`, the private function the stdlib registers its own exit
hook (`_python_exit`) with. It makes every pool refuse new work from then on, as the
stdlib's pools refuse it after interpreter shutdown, shuts every pool registered by
then down behind its queued work, joins each grower, then puts a stop behind each
recorded worker's queue and joins every worker recorded by then: workers are recorded
with their queue, apart from their pool, as the stdlib records its own, so a pool
already shut down without `wait` and dropped (the default executor after
`loop.close()`, the per-pass memory-preparation pool) still has its running work
joined. A pool first built while the hook runs takes no work, so its idle daemon
threads end with the interpreter. A pool built with `join_at_exit=False` is left out
of the join: computer use's dispatch pool (`computer_use/dispatch_pool.py`) and its
capture pool (`computer_use/capture_bound.py`), whose calls wait on another program
that may never answer. Each refuses new work from then on like every other pool, and
its daemon workers end with the interpreter, so a call still stuck there cannot hold
the exit. Those hooks run in reverse order of registration and
this module registers after `concurrent.futures.thread`, so this hook runs just before
the stdlib's, while stdlib pools still accept work, and both run before the non-daemon
threads are joined and before `atexit`. `shutdown_maintenance_executor()`, the
`atexit` handler of the `kiro_crew.executors` pools, therefore still finds nothing
queued to cancel, as it did after the stdlib's hook. The gateway itself leaves through
`os._exit` (`slack/gateway_runtime/exit_path.py`; `platform_compat.hard_exit` on a
forced exit), which runs neither hook, so this governs the processes that exit
normally: CLI commands, child processes and tests.

Every other pool keeps the stdlib executor: those built outside `kiro_crew.executors`,
the spawn pool, the three one-worker writers and the pools named after them above aside.
A loop-thread `run_in_executor` on one of them still takes the process-wide lock.

The guards are `test/test_loop_thread_pool_lock.py` (with that lock held by another
thread, `asyncio.to_thread`, a gateway-loop `create_subprocess_exec` (the child's exit
status arrives, on the Windows CI shards through a real Proactor loop) and a
loop-thread `run_in_executor` on every `kiro_crew.executors` pool, a task-store call,
a notification write, a member event-log append, a resolver pool `submit`, a
resolver read where `select` cannot watch the pipe, and a cron tool call, a sub-agent
replay read, a chat search's cache build, a crew-log prime, a terminal's read, a state
import's upload and a Feishu reply, its pool's first one too, complete; a built
pool's getter returns while another thread holds `executors._lock`, as a first build
does across its starts), `test/test_executors.py` (a getter whose first worker cannot
start raises, and the next call builds the pool), `test/test_push_branch_gate.py`
(the push-allow audit is written inline when the maintenance pool cannot start a
worker) and `test/test_enqueue_only_pool.py` (`submit` returns while a growth start is
held; a refused first start raises where the pool is built; a refused growth start
leaves the call to the running worker; a spawn whose pool cannot be built raises the
start error; cap, results and errors; cancel and shutdown; a worker counts as idle
once; a call queued while the worker turns idle leaves one token per idle worker; a
dropped pool's threads stop; a call that waited 2 s logs its wait, run and name and no
argument, an `asyncio.to_thread` call logs the function it ran, one under
1 s logs nothing, and ten slow calls in a minute log
once with the next line's `suppressed=9`; at a normal interpreter exit a running call and a
queued call on a live pool, and a running call on a pool shut down without `wait` and
dropped, all finish, a pool built while the hook runs and a `join_at_exit=False` pool
both refuse their submit, and the process still exits while that pool holds a call
that never returns; one child interpreter checks all of it), and
`test/test_app_backend_sdk_blocking_pool.py` (an app pool's `submit` returns while
another thread holds the stdlib's lock, and starts no thread on the submitting thread).

## Windows session-tree teardown

Windows physical ACP starts reserve cleanup bookkeeping atomically before the
spawn await, across threads and event loops. Both transports use the same
process-wide admission set: `_WINDOWS_CLEANUP_ROOT_LIMIT` is 64 physical trees,
including starting, live, failed and manually quarantined trees. A tree that
`pin_windows_process_tree` admits (an app backend, one per app at most) is charged
only while its cleanup is pending, so running apps leave all 64 to session starts.
This is a separate internal cleanup limit, not a change to pool, RSS, Job or timeout
configuration.
A live tree keeps its reservation, so simultaneous failures cannot exhaust the
space needed to retain already-admitted roots. A cancelled launch settles its
spawn task and takes ownership of any returned child before attempting cleanup;
only an empty failed-launch reservation or a verified retired tree is refunded.
The suspended-resume worker also settles before cancellation initiates teardown.

The Windows factory capture boundary is the successful native `CreateProcess`
return, before CPython closes child-side pipe descriptors, publishes the Popen
handle, closes the initial thread handle, registers the process wait, or connects
async pipes. The cleanup reservation receives the exact native process handle
there; CPython and cleanup then share one reference-counted `subprocess.Handle`.
A post-creation exception publishes this owner for maintenance even without a
returned asyncio `Process`. Pre-creation exceptions refund the empty reservation.
The initial thread handle also has a per-call reference-counted owner so an early
pipe-descriptor failure cannot skip its release.

The reservation's exact handle is recorded before the tree's identity is read, and
that read runs on `subprocess_executor()` rather than the starting loop. The read
polls for an exit FILETIME the kernel publishes slightly after it reports the exit,
so a child that dies the moment it resumes makes it wait tenths of a second — on a
loop that is serving every other session. Recording the handle first is what makes
the hop safe: a cancellation arriving during the read still leaves this exact child
retained for maintenance instead of dropping it.

This narrowly reuses CPython functions with per-call substituted global bindings;
it does not replace asyncio/Popen globals or install methods on the live loop.
Only the standard CPython Proactor subprocess implementation is admitted; a
different loop implementation refuses before creation. The admission reads private
CPython shapes, so it is version-coupled and the coupling is measured rather than
assumed: the shipped predicate and its capture were exercised against a real child
process on stock Windows CPython 3.12, 3.13 and 3.14 — every minor `requires-python
= ">=3.12"` admits that exists to measure — and a non-Proactor loop was refused in
the same run. `requires-python` carries no upper bound, so a later minor is
unmeasured by construction: it either satisfies the predicate or refuses every
tracked Windows start rather than capturing nothing silently, which is the intended
direction of failure. Both refusals name the measured interpreters, so the remedy
reaches the operator without this file; re-running that measurement is the gate for
adopting a new minor, and the committed form of it is
`test/test_runtime_cleanup_windows.py::test_native_admission_and_owner_shutdown_refund_after_verified_drain`,
which spawns a real admitted tree through this capture on whichever interpreter is
running. It runs on the Windows CI shards, so a minor that reshapes these internals
turns the adoption question into a failing check rather than an archaeology exercise.
POSIX and untracked
Windows launches retain their original path. This is in-process ownership, not
protection against gateway death, interpreter failure or resource exhaustion
inside the native call/capture itself.

`_WINDOWS_CLEANUP_IDENTITY_LIMIT` is 4096 exact objects per tree (root included),
shared by retained handles, signalled identities and terminal-scan identities.
This gives generous build/browser fan-out headroom while bounding retention per
tree; the number of trees is separately bounded by the root reservation cap, so
the aggregate follows from those two named limits rather than a figure recorded
here that would drift when either constant moves. These are engineering
bookkeeping ceilings, not measurements of maximum workload size. Discovery checks
the retained/candidate union before opening new child handles. Its breadth-first
candidate stores share that limit. Toolhelp's unrelated-host input is separately
bounded at `_WINDOWS_CLEANUP_SNAPSHOT_LIMIT` (65536 entries) during enumeration,
not after allocating the complete process table. Snapshot overflow is incomplete
evidence, never an empty tree. Temporary unvalidated candidate handles are closed
on discovery failure; previously owned root/intermediary pins remain retained.

Any identity/snapshot overflow permanently marks the tree
`manual-handling-required` in this gateway process. It keeps its pins and tracking,
receives no automatic refund and is excluded from retries. A later shorter
snapshot cannot clear the mark. New Windows physical starts are refused while
any such mark exists; other already-admitted trees remain owned and can drain.
The transition emits an error with the root PID and retained count. This is
**bookkeeping quarantine, not OS isolation**: unobserved descendants may still
run. No API, eviction rule or successful numeric PID probe clears the condition.
Ordinary transient failures without overflow continue to retry automatically.

Operator recovery is manual: preserve the diagnostics and tracking, stop creating
new work, and use independently verified process ownership to account for and stop
the affected workload, including descendants not represented by the retained
pins. Do not kill a process merely because it reused a logged PID. If complete
ownership/absence cannot be established, a planned host reboot is the reliable
way to end surviving processes (save unrelated work first). Restart the gateway
only after that independent cleanup or host restart. A gateway restart alone
neither terminates all descendants nor proves they are gone; it loses this
process-local quarantine and its pins. Deleting tracking files is not recovery.

ACP runtime and direct-client teardown retain the original asyncio process
object and drain it through `terminate_windows_asyncio_tree`. The Windows
`kill_process_tree_pinned` path uses the same `terminate_windows_process_tree_owned`
operation after confirming the recorded creation identity. Neither path relies
on a still-running root PID or a successful `taskkill` return code.

The bounded worker discovers descendants through exact handles, terminates each
verified object and scans each parent again after confirmed exit. A successful
pass closes every acquired handle. A failed pass from an owning caller transfers
the original root and every already observed intermediary handle into
process-local pending state keyed by the exact root incarnation; it retains no
provider or client object. Repeated transfers deduplicate and close only the
redundant root handle. The existing off-loop
`session_pid.cleanup_orphaned_session_roots` maintenance entry advances a finite,
fair snapshot of that state before its ordinary PID-file orphan scan; a tree
already draining on another caller is skipped with a non-blocking lock and
rotated behind its peers, so one busy entry cannot hold up the sweep (caller-
initiated cleanup keeps its blocking serialization). A denied
tree remains retained and visible and moves behind its peers; only an
exact-handle-verified complete drain retires the state. On completion, a
synchronous maintenance callback retires the session layer's PID-file records
and protected-PID shield WHILE the state lock is held and the exact root handle
still pins the incarnation, BEFORE any handle is closed — so a recycled pid
cannot register fresh tracking between the close and the untrack. The handles are
closed only after that callback succeeds; a transient callback/write failure
leaves the state un-retired with its handles open, so its receipt survives for
the next tick rather than being lost, and an in-flight duplicate owner that has
already completed the same state contributes no second retirement. This is
same-process retry continuity, not crash recovery: the
maintenance path never reconstructs a missing original handle or gains cleanup
authority from a PID, a PID-file entry, or a successful `TerminateProcess`
return. Phase-one periodic PID identification remains non-destructive.

Caller cancellation is delivered after its current cleanup attempt settles.
Unknown identity/ancestry, denied access or a non-draining tree is a failure, not
an empty tree; ACP retains the original process and PID tracking when the owning
call does not complete, while the transferred exact handles remain independently
retryable after provider/client references are dropped.

A pass that runs out of its bounded budget (`_WINDOWS_TREE_REAP_TIMEOUT_SECS`)
before every member is confirmed raises `WindowsTreeDrainPending`. Members
discovered too late in the pass to be signalled count as pending too. It is an
`OSError`, so every caller that treats an unconfirmed drain as a failed kill keeps
doing so. It names the root and the number of members still pending. The tree is
not lost: its pins stay in the pending state, and the maintenance sweep resumes the
drain from the members already confirmed. A slow host meets this routinely,
because each member's pass costs two identity reads and two Toolhelp snapshots.
`AcpRuntime` therefore logs it as one WARNING line, not a traceback, and still
raises. The supervisors' reaper kill (`process_identity.kill_verified_process`)
logs it as one WARNING line too, not an ERROR, and still records the run's kill as
failed; every other drain failure there stays an ERROR. A failed kiro session
setup logs its original failure at WARNING before the cleanup kill, redacted and
folded to one bounded printable line, because that text can come from the
backend. Without that line, the cleanup's own output would be the only trace of a
repeating setup failure.

The pass that retires a tree, wherever it runs, writes one
`windows tree retired: root=… members_scanned=… members_signalled=… job_ended=…
earlier_failed_pass=…` line on the `kiro_crew.platform_compat` logger, carrying
only that pid, counts and booleans: at WARNING when an earlier pass on the same
tree ended without retiring it, so its close shows at the gateway's default
level, and at DEBUG otherwise. Regression:
`test/test_windows_tree_reap.py::test_a_retired_tree_writes_one_line_with_its_counts_and_earlier_failure`.

This does not reconstruct an intermediary that exited before any available
handle observed it, and the completeness a successful drain asserts is therefore
scoped to the members it retains: the pinned root plus every descendant some
snapshot reached through a still-certifiable chain. An ancestry chain that IS
observed but cannot be certified raises rather than certifying a subset — that
much is a refusal, never permission to signal numeric PIDs. A live grandchild
whose only edge to the root ran through an intermediary that exited before the
first scan is a different case and must not be read as covered by that refusal:
Toolhelp reports its parent as a vanished PID, so no walk from the root reaches
it, the drain confirms the exits it can see and reports success, and that
residue is ended by the tree's Job (below) when the resource ceiling installed
one. Pinning at spawn closes the window for the ROOT; it does not pin an
intermediary nobody has seen yet. POSIX teardown and Windows resource Job limits
are unchanged. Native small-process regressions live in
`test/test_runtime_cleanup_windows.py`; deterministic timing/error contracts
live in `test/test_windows_tree_reap.py`.

Reading a handle's identity has two callers with different needs, and the split
is load-bearing. A drain must certify that a member exited, so it asks for the
exit bound and accepts a short poll while the kernel publishes the exit
`FILETIME`. `get_process_start_id` answers a narrower question — which process
object a PID names — and publishes itself as non-blocking and safe to call
directly from the event loop, so its Windows arm asks for the creation half
alone: no liveness wait, no poll, and no sleep on a coroutine's thread. The
creation `FILETIME` is the whole identity, so answering without the exit half
costs the caller nothing.

`TerminateProcess` answers a process whose exit has begun with
`ERROR_ACCESS_DENIED`, the same code a genuine refusal carries, and a drain meets
that routinely: every member started with `CREATE_NO_WINDOW` owns a `conhost.exe`
that Toolhelp lists as its child, and that console host exits on its own once its
client is killed, so it can leave between the liveness read and the terminate. The
refusal can arrive before the object signals: an exit publishes the exit code, then
runs the process down (the terminate is refused from there on), and only then
signals the object. `terminate_process_handle` therefore reads that refusal as an
exit, and returns `False` as it does for any member that had already exited, when
`GetExitCodeProcess` no longer answers `STILL_ACTIVE` (a running process always
does), or when the object signals within a bounded wait
(`_WINDOWS_TERMINATE_REFUSAL_WAIT_MS`, a zero-time look on the event loop), which
covers a process whose exit code is 259. A refusal neither settles stays an
`OSError`: a genuine refusal of a process still running after that wait, or one on a
handle that cannot be waited on while its exit code reads `STILL_ACTIVE`. So does any
other error. Real-process regressions force both interleavings:
`test/test_runtime_cleanup_windows.py::test_a_member_exiting_inside_the_terminate_window_reads_as_exited`
and `test/test_runtime_cleanup_windows.py::test_a_member_refused_before_its_object_signals_reads_as_exited`;
`test/test_platform_compat_windows_tree.py::TestTerminateRefusedOnAnExitingMember` pins each
branch on a virtual clock. `pod._windows_job.retire_identity` meets the same refusal
when it ends a pod publisher, and judges it by its own bounded retirement wait.

The tree's Job finishes what the drain cannot reach. When `apply_job_limits`
installs the ceiling on the pinned root of an admitted tree, it hands the
anonymous Job handle to that tree's cleanup state (`adopt_windows_tree_job`)
instead of closing it. Once an exact-handle drain completes, the state calls
`TerminateJobObject` before it retires the tree's tracking, and closes the handle
at retirement. A refused terminate raises like an unconfirmed drain, so the tree
keeps its Job and pins for the sweep's next pass.
That ends every member the parent-PID walk could not reach, such as an MCP server
whose `cmd.exe` wrapper exited first: the Windows counterpart of the POSIX group
kill. The Job adds to the drain and does not replace it. Completion is still
certified from exact handles, a pending tree keeps its Job with its pins until it
retires, and a spawn whose fail-soft ceiling failed has no Job and tears down by
the drain alone, so reclamation never depends on the ceiling. `KILL_ON_JOB_CLOSE`
stays unset, so a gateway that exits only closes the handle and running agents
live on. A Job that no admitted tree pins (the PDF extractor's) is closed before
`apply_job_limits` returns. A tree with no ceiling to apply gets the same Job from
`assign_windows_tree_job`, which sets only `BREAKAWAY_OK`; its root is admitted
first with `pin_windows_process_tree`, which pins without signalling and without
queuing the live tree for maintenance retry. A Windows app backend is spawned that
way, inside the one Job that ends with the gateway
([app-kit-platform](../modules/app-kit-platform.md)). Regressions:
`test/test_runtime_cleanup_windows.py::test_runtime_kill_ends_a_member_whose_parent_already_exited`.

An exit `AcpRuntime` observes rather than causes (the reader's EOF branch or
`_exit_watch_loop`) runs the same drain on Windows once
`_retire_tracking_after_exit` has confirmed it, because the drain ends the whole tree at
once, its Job included, while a sweep ends by exact handle only the descendants the
runtime's `kiro_pids.txt` lines name, and only once their root is gone. The drain
retires the root's tracking under its pin; `WindowsTreeDrainPending` is one WARNING
line, and a drain that cannot confirm keeps its pins for the sweep. Regression:
`test/test_runtime_cleanup_windows.py::test_observed_root_exit_ends_the_tree_it_left_behind`.

## Pod lifetime Job primitives

`pod._windows_job.PodJob` owns pod-specific named Windows Job handles. Creation
uses a unique global name and an owner-only protected DACL, so the scheduler and
CLI can run in different Windows sessions; opening an
existing job never creates one. Assignment borrows the caller's original process
handle and requires a never-resumed `CREATE_SUSPENDED` child. Breakaway and
kill-on-close flags are refused. Membership and accounting errors raise rather
than reporting absence; termination succeeds only after a bounded kernel zero
count. Closing a handle does not terminate members. The shared resource-ceiling
helper and its configuration are unchanged.

The Task Scheduler backend uses these primitives with `pod._windows_run` durable
run identities and publisher retirement. Job emptiness alone is not reclamation
authority. Before attempting `/Run`, a failed start may cancel only its exact
unclaimed reservation under the claim lock. The durable `cancelled`
state refuses admission and survives task/wrapper/result cleanup errors; the next
`start` retries that cleanup before reserving a new generation. The claim lock
covers cancellation through receipt deletion. Claimed, malformed or changed-run
records and unexpected HOME/PID/handoff evidence refuse rollback. A failed or
raised `/Run` never grants cancellation, even if no publisher has claimed yet.
If cancellation itself cannot be persisted, the ordinary reservation remains
unresolved rather than being inferred safe on a later invocation.

The scheduled `pod _run` producer claims its reservation as its first act,
before the checkout, venv and dist checks, so the record (`preparing`) names it
by pid plus creation time. A producer whose own claim is refused writes nothing.
On every exit of a claimed boot the producer, not the task wrapper, writes
`.winresult`; the wrapper writes no sidecar. A boot that refuses without
spawning a gateway then publishes a `finished` receipt with its exit code,
under the claim lock and only over its own unchanged `preparing` record. An
escaped exception or an unproven Job drain withholds that receipt and leaves
`preparing`. `finished` certifies that no gateway was spawned; the boot starts
no agent child before the lifetime Job exists.

`stop` retires an unspawned (`preparing` or `finished`) generation only after
proving its producer gone. It opens the producer by pid and creation identity
(a recycled pid reads as gone and is never signalled) and refuses to retire its
own pid. A `preparing` producer is only waited for, never terminated: `stop`
refuses at its deadline. A `finished` producer is given the whole stop budget
through `wait_identity` to exit on its own, because the boot's failure audit is
written after the receipt, and is terminated only if it outlives that budget.
After the wait, `stop` re-reads the record and refuses unless the generation and
publisher are unchanged and the state is still unspawned. Then `/End` stops any
wrapper still unwinding. A supervised-pid record or handoff marker refuses, as
does a HOME under a `preparing` producer; an evidence path that cannot be
inspected counts as present. Only then is `retired` published, as a
compare-and-swap under the claim lock. `finish` consumes `drained` or `retired`
only once HOME is gone, so a HOME cleanup failure stays retryable. A `reserved`
record nobody claimed, and a `preparing` record whose dead producer left a HOME,
still need the manual retirement in `pod/README.md`.
Native tests exercise owner-only access, descendant containment,
nested resource jobs and breakaway refusal; injected failures run on all hosts.

## Windows program lookup

On Windows, a bare program name handed to `CreateProcess` (`subprocess.run(["git", ...])`)
and a `shutil.which` lookup both search the current directory before PATH, unless
`NoDefaultCurrentDirectoryInExePath` is present in the process's real environment.
Both read the real environment at call time, so a value set at runtime takes effect
at once (measured on Windows Server 2022, Python 3.12, issue #39483).

Principle: Kiro Crew's OWN program lookups skip the working folder; every
environment Kiro Crew hands to a program someone configured or chose (the user's
terminal, the agent harness and its hooks and MCP servers, cron scripts, the task
runner's test command, the user's editor) stays exactly what the user had.

`ensure_utf8_console()` does this on Windows. When `os.environ` holds the marker
value `_NO_CWD_LOOKUP_OURS` (inherited from a Kiro Crew parent), it deletes it, which
also unsets the real variable. When `os.environ` then holds no value (the user set
none), it calls `os.putenv` with the marker. `os.putenv` does not update `os.environ`,
so:

- `os.environ` stays the user's, and every environment built from it (`dict(os.environ)`,
  `scrub_env`, `scrub_agent_subprocess_env`, `without_python_env`, the terminal's
  `_pty_child_env`, cron's `_clean_cron_env`) keeps the user's own lookup;
- an `env=None` child of one of Kiro Crew's own tool starts inherits the real
  environment, so it gets the setting too, and a Kiro Crew entry point it starts
  sees the marker and moves it back out of `os.environ`;
- a value the user set themselves, in any letter case, is kept, and nothing is
  written.

Rule: start a program the user chose with an environment built from `os.environ`.

A bare name that resolves to a `.cmd` or `.bat` (the user's editor `code`, the task
runner's test command) is started by its absolute `shutil.which` hit
(`windows_programs.windows_batch_argv`), because `CreateProcess` appends only `.exe`.
`cmd.exe` runs a batch file and parses its command line again, so
`windows_programs.editor_launch` hands that argv, or an editor named with a folder, to
`deploy.engine.aws_spawn_command`, which starts a batch head through the system `cmd.exe` on
the line `shell_quoting.windows_batch_command_line` writes and hands the staged path on as
given. Any other bare editor name keeps its argv. An MCP server whose command resolves to a
`.cmd` or `.bat` starts the same way, from the gateway's pooled backend
(`mcp_gateway.backend._spawn_backend_process`, through
`platform_compat_offloop_spawn.create_subprocess_command_line`, which hands the line to the
loop's subprocess transport as written, whose debug log names only the program, as for an argv
start), from the stub's fallback child, from the discovery probe
(`mcp_discovery_probe.probe_server`, through the same function), from the channel host's copy
of a kit server (`channel_host.mcp_stdio.McpStdioClient._spawn`, through the same function) and
from a script cron's tool server whose command names the `.cmd` or `.bat` file
(`cron_script_mcp.McpToolClient`), so each argument reaches the server as written in its
config. An app backend whose program resolves to a `.cmd` or `.bat` (`apps.backend`, a `node`
that `PATH` finds as a batch file) starts the same way, so its entry path reaches it as
written. So does the MCP gateway's npm pre-resolve install (`mcp_gateway.resolve_once.install`,
through `create_subprocess_command_line`, an `npm` that `PATH` finds as `npm.cmd`), so the
package spec from an MCP server's `npx` arguments reaches npm as written.

`wsl.exe -d <distro> -- <command> <args>` hands what follows `--` to `/bin/bash -c` as one
line, so an apostrophe stops the start, `$VAR` and `~` expand and a backslash is dropped.
`deploy.engine.aws_spawn_command` therefore writes a `wsl` or `wsl.exe` head's `--` as `-e`
(`deploy.engine.wsl_exec_argv`), which runs the same argument list with no shell, and the
gateway's pooled backend, the stub's fallback child, the discovery probe and the channel host
start the argv it returns (the channel host puts an `env` program in front of that argv, not
the original one), and the KAS launch shim's Windows child (`kas_env_shim._spawn_child`) calls
`wsl_exec_argv` itself, so a chat's server starts as discovery probed it. Only a `--` that follows the head's known options (`-d`,
`--distribution`, `--distribution-id`, `-u`, `--user`, `--cd`, `--system`) and has a command
after it is rewritten; a bare command, an explicit `--shell-type` or an option the table does
not name keeps the argv. An entry that wants the shell runs `bash -c "<line>"` itself.

When a program the user chose goes through an OS opener that takes no environment, call
`startfile_with_user_lookup(os.startfile, target)` or
`browser_open_with_user_lookup(webbrowser.open, url, new=...)`. On Windows, when
`os.environ` holds no value, they run the opener in a short-lived child Python started
with `env=dict(os.environ)` as `isolated_python_argv("-I", "-c", <module constant>)` (the
browser's `new` after it), no shell and no console window, the target on its stdin and
never in its argv, so the running process's environment is never changed after startup;
`-I` keeps a `webbrowser.py` in the working folder off the child's `sys.path`. The
browser helper returns whether the child's `webbrowser.open` returned true; the
`os.startfile` helper raises `OSError` with the child's last error line. Off Windows the
browser helper always runs that child, and the child points its stderr at the null device
before the browser starts (its stdout already is): the launcher `webbrowser` starts
(`gio`, `xdg-open`, `open`) would otherwise write to the gateway's own streams, which go
to `gateway.log`, and one that cannot open prints the whole URL, sign-in token included.
The one exception is `in_terminal=True`, which `_open_browser` in `cloud/login.py` and
`cloud/connect.py` pass: those are CLI commands whose streams are the user's own terminal,
so off Windows the browser opener runs in-process there and a console browser
(`BROWSER=w3m`) still gets the terminal. `startfile_with_user_lookup` calls the opener it
is given in-process off Windows. Never start it with `env=None`. The
sites that follow it today: the user's editor (`kirocrew config edit`,
`cli_config._run_editor`), `kirocrew open` starting the desktop app
(`cli_open.open_url`), the browser Kiro Crew opens (the
gateway's dashboard auto-open in `dashboard/start_announcement.py`, the sign-in
page in `lts_signin_gateway.py`, and `_open_browser` in `cloud/login.py` and
`cloud/connect.py`), and the computer-use app launch
(`computer_use/launch_windows.spawn_detached`, which passes only the desktop
allowlist of `computer_use/desktop_env.py` taken from `os.environ`, plus its
`WINDOWS_LAUNCH_NAMES`, so the app keeps the user's `PATH` and `PATHEXT` lookup and a
`NoDefaultCurrentDirectoryInExePath` the user set themselves, in any letter case, and
never gets the gateway's other variables or Kiro Crew's marker).

The entry points that call `ensure_utf8_console()` first are `cli_prologue.py` (every
command), `__main__.py` and `mcp_entry.py`; `frontend.py`'s call is its `stage` command. gatewayd
(`mcp_gateway/gatewayd.py` `main()`) does not call it and keeps main's lookup. A
script an agent runs keeps the agent's own lookup by design, except the
security-conductor `check_fix_contract.py`, whose working folder can be the fix
worktree it checks: its `main()` sets the variable in its own `os.environ` (a value
already there is kept) before it starts git (pinned by
`test/test_security_conductor_fix_contract.py`). A script hook's environment is an
allowlist over `os.environ` (`_HOOK_BASE_ENV_KEYS`), which names the variable, so a
value the user set reaches the hook (pinned on a real `cmd.exe` by
`test/test_script_hooks.py`) and Kiro Crew's marker does not (pinned by
`test/test_windows_program_lookup.py`). The desktop update's installer helper
(`platform/desktop_installer_update._spawn_detached`) is one of Kiro Crew's own starts
with an environment copied from `os.environ`: it adds the marker when `os.environ`
holds no value, so the helper and the installer it starts skip the working folder as
an `env=None` start does (pinned by `test/test_desktop_installer_update_plumbing.py`).
The rest is pinned by
`test/test_windows_program_lookup.py`; the floor fixture in `conftest.py` also
`os.unsetenv`s the variable after a test when it was absent before, because a
`putenv` is invisible to `os.environ`.

## Verifying a change

`rename_noreplace` uses the Linux libc wrapper when available. On older glibc
without that symbol, it uses the same kernel operation through `syscall` with
an architecture-specific number. Unknown architectures remain unsupported,
and an occupied destination still refuses atomically. The fallback does not
replace the operation with a check-then-rename sequence.

CI holds all three platforms at the UNIT layer: the `backend-test` shards cover
Linux, `backend-test-windows` covers Windows, and `backend-test-macos` covers
macOS. All three run the whole suite, so a POSIX call that only works on Linux
goes red on the macOS shards rather than shipping — but the macOS shards are
NIGHTLY (`platform-tests.yml`, called by `nightly.yml`), not per-pull-request: a
`macos-15` runner took 176-213 minutes to arrive on the PR path, which is ~64% of a
pull request's CI wall clock, and the queue sat on the required check. So a
POSIX-but-not-Linux regression is caught within a day and before any nightly bytes
are published, rather than before merge. In front of a pull request there is
`macos-on-demand.yml` (the same full suite, called against the PR head, advisory;
runs on a darwin-sensitive path, on the `ci:macos` label, on a 1-in-50 SHA sample, or when an added
`*.py`/`*.sh` line uses a Linux-only primitive such as `/proc/` or GNU `stat -c`; the path, sample and
content switches are refused while the lane already holds `LANE_MAX_LIVE_RUNS` live runs of the hosted
macOS pool (the ceiling moves with the shard count, so the value lives in the workflow), the
label never is, and a `darwin_uncapped` path such as `.github/scripts/*.sh` queues instead) and the static side of
this table. A shard passing is still not
evidence that a gateway starts: files listed in
`test/windows-collect-ignore.txt` are excluded on Windows, with further node ids in
`test/windows-expected-failures.txt` and `test/macos-expected-failures.txt`. The
Windows full-suite shard run also deselects the `static_scan` mark, which
`test/static-scan-tests.txt` applies to tests that read the checkout as text and
assert nothing about the host; Linux and macOS run them, and
`test/test_static_scan_marks.py` holds each entry to that definition.
What runs a real gateway on macOS and Windows is `ci.yml`'s `e2e-boot-matrix`
job (`test/e2e/test_gateway_boot_matrix.py`), which boots one per test against
the packaged fake ACP backend and asserts a completed prompt turn. Point a
process or signal change at that job, not only at the shards. See
[../../ci/e2e-gate.md](../../ci/e2e-gate.md).

Still run process, signal, file-lock and metrics changes on macOS **and** Linux
locally where you can. A test that only ever runs on the author's platform is how
a silent no-op ships, and a CI red found after the push costs a round trip.

A test that cannot pass on macOS gets a precise
`skipif(sys.platform == "darwin", reason=...)` naming the capability, or its node
id in `test/macos-expected-failures.txt`, the burn-down list applied by the
rootdir `conftest.py`, same mechanism as `windows-expected-failures.txt`. Never
widen a platform assertion to make a red go away.

Frontend support is Chrome, Firefox, Safari and Edge, using standard Web APIs and
guarding the rest (`typeof Notification !== 'undefined'`).
