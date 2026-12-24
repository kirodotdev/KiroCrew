"""``kirocrew server runner-fork``: what the server runs in a cloud sandbox it copies.

A copied sandbox starts with everything the first one had: its disk, and with a
provider that copies memory too, its running processes. The disk is the point;
the rest belongs to the lease that was copied. The server's cloud loop
(:mod:`~kiro_crew.kirocrew_server.pools.cloud_forks`) runs, in the sandbox:

* ``freeze`` in the source before the copy: stops this user's other processes and
  writes files out, so the copy's files agree with each other and no copied
  process runs before ``adopt`` ends it. A watchdog resumes them after
  :data:`FREEZE_SECONDS` when the server does not.
* ``thaw`` in the source after it: resumes them.
* ``adopt --from <lease> --to <lease>`` in the copy, before anything else runs in
  it. It ends every process the copy came with, removes what lets the source be
  itself (the runner's identity, the chat's sign-in and own Kiro Crew under
  ``.kirocrew-host``, the member's secrets and their links, temporary files) and
  names the workspace for the new lease. The old path stays as a link, since
  installed tools keep absolute paths.

What the agent wrote in its workspace stays, whatever it is: that is what was
asked to be copied, for the same person. ``adopt`` can run again after a stop
half way. Sandboxes run Linux, so this does too. It prints nothing secret and
exits 1 with a reason when it could not finish; 2 is a verb or argument it does
not know.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess  # nosec B404 - this interpreter, argv only
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, rename_with_retry
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.sandboxes.lease_secrets import LeaseSecrets
from kiro_crew.kirocrew_server.sandboxes.runner_agent import DEFAULT_STATE_DIR
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_DIR, WORK_DIR
from kiro_crew.kirocrew_server.sandboxes.session_host import HOST_DIR
from kiro_crew.owner_only_files import mkdirs_owner_only

FROZEN_FILE = "fork-frozen.json"
RUNNER_LOG = Path("/tmp/kirocrew-runner.log")  # nosec B108 - cloud_sandboxes.runner_command's
#: The longest the source stays stopped: under the 90 s after which the server
#: takes a silent runner for gone, with its long poll to spare.
FREEZE_SECONDS = 30.0
#: How long ended processes get to go.
END_SECONDS = 10.0
_MODULE = "kiro_crew.kirocrew_server.sandboxes.fork_prepare"


class PrepareError(Exception):
    """Why the sandbox could not be made ready."""


def other_processes() -> list[int]:
    """This user's processes besides this one and the ones that started it."""
    leaders = platform_compat.live_thread_group_leaders()
    if leaders is None:
        raise PrepareError("the running processes cannot be read")
    mine: set[int] = {1}
    pid: Optional[int] = os.getpid()
    while pid and pid not in mine:
        mine.add(pid)
        pid = platform_compat.parent_pid(pid)
    uid = platform_compat.effective_uid()
    return sorted(
        p
        for p in leaders - mine
        if platform_compat.process_owner_uid(p) == uid
        and platform_compat.pid_is_zombie(p) is not True
    )


class ForkPrepare:
    """One verb's work on the runner's state directory ``state``.

    ``others`` lists the processes that are not this command's; a test narrows it
    to the ones it started.
    """

    def __init__(
        self,
        state: Path,
        *,
        others: Callable[[], Iterable[int]] = other_processes,
        log: Path = RUNNER_LOG,
    ) -> None:
        self.state = state
        self.others = others
        self.log = log
        self.frozen = state / FROZEN_FILE
        self.leases = state / LEASES_DIR

    # -- the source ----------------------------------------------------------------------
    def freeze(self, seconds: float = FREEZE_SECONDS) -> None:
        stopped = self._recorded("pids")
        self._end_watchdog()
        mark = os.urandom(8).hex()
        mkdirs_owner_only(self.state)
        # The watchdog first, and never among the stopped.
        watchdog = subprocess.Popen(  # nosec B603 - this interpreter and our own module
            [
                *platform_compat.isolated_python_argv("-P", "-m", _MODULE),
                "--state-dir",
                str(self.state),
                "watchdog",
                "--mark",
                mark,
                "--seconds",
                str(seconds),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        guard = {watchdog.pid: platform_compat.get_process_start_id(watchdog.pid) or ""}
        self._record(mark, stopped, guard)
        try:
            # A process may start another while it is being stopped: until none is new.
            seen = {watchdog.pid, *stopped}
            while new := [p for p in self.others() if p not in seen]:
                seen.update(new)
                for pid in new:
                    stat = platform_compat.read_proc_stat(pid)
                    started = platform_compat.get_process_start_id(pid)
                    if started and stat is not None and stat.state not in ("T", "t"):
                        # One already stopped was stopped by whoever wants it so.
                        stopped[pid] = started
                # Written before they stop, so a watchdog never misses one.
                self._record(mark, stopped, guard)
                platform_compat.set_pids_paused_pinned(
                    [(pid, stopped[pid]) for pid in new if pid in stopped], True
                )
            os.sync()
        except BaseException:
            self.thaw()
            raise

    def thaw(self, mark: str = "") -> None:
        """Resume what ``freeze`` stopped; with ``mark``, only that freeze's."""
        try:
            raw = json.loads(self.frozen.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if mark and raw.get("mark") != mark:
            return
        platform_compat.set_pids_paused_pinned(list(self._recorded("pids").items()), False)
        if not mark:
            self._end_watchdog()
        self.frozen.unlink(missing_ok=True)

    def watchdog(self, mark: str, seconds: float) -> None:
        time.sleep(seconds)
        self.thaw(mark)

    def _end_watchdog(self) -> None:
        platform_compat.terminate_pids_pinned(
            list(self._recorded("watchdog").items()), grace_secs=0
        )

    def _record(self, mark: str, stopped: dict[int, str], watchdog: dict[int, str]) -> None:
        # Each process by the time it started, so a number used again is never signalled.
        body = json.dumps({"mark": mark, "pids": stopped, "watchdog": watchdog})
        atomic_write(self.frozen, body.encode("utf-8"), mode=0o600, restrict_to_owner=True)

    def _recorded(self, what: str) -> dict[int, str]:
        try:
            pids = json.loads(self.frozen.read_text(encoding="utf-8"))[what]
            return {int(pid): str(started) for pid, started in pids.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    # -- the copy ------------------------------------------------------------------------
    def adopt(self, source: str, lease: str) -> None:
        if not (ids.LEASE_ID_RE.fullmatch(source) and ids.LEASE_ID_RE.fullmatch(lease)):
            raise PrepareError("--from and --to are lease ids")
        self.end_processes()
        old, new = self.leases / source, self.leases / lease
        if not new.is_dir():
            if old.is_symlink() or not old.is_dir():
                raise PrepareError("the copied sandbox has no workspace of the lease it copies")
            rename_with_retry(old, new)
        # The secrets were linked by the old path, so it leads here before they go.
        if not old.is_symlink():
            os.symlink(lease, old)
        LeaseSecrets(new / WORK_DIR, seen_as=str(old / "secrets")).clear()
        self._only(new, {WORK_DIR})
        self._remove(new / WORK_DIR / HOST_DIR)
        for entry in list(self.leases.iterdir()):
            if entry != new and (not entry.is_symlink() or not entry.exists()):
                self._remove(entry)
        self._only(self.state, {LEASES_DIR})
        self._remove(self.log)

    def end_processes(self) -> None:
        deadline = time.monotonic() + END_SECONDS
        while left := list(self.others()):
            if time.monotonic() > deadline:
                raise PrepareError(f"{len(left)} process(es) of the copy did not end")
            # No grace: a copied runner must not get to act as the one it came from.
            platform_compat.terminate_pids_pinned(
                [(pid, platform_compat.get_process_start_id(pid) or "") for pid in left],
                grace_secs=0,
            )
            time.sleep(0.05)

    def _only(self, folder: Path, keep: set[str]) -> None:
        for entry in list(folder.iterdir()):
            if entry.name not in keep:
                self._remove(entry)

    @staticmethod
    def _remove(path: Path) -> None:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.exists() and not platform_compat.rmtree_force(path):
            raise PrepareError(f"{path.name} could not be removed")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="kirocrew server runner-fork")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("freeze", help="Stop this sandbox's processes while it is copied")
    verbs.add_parser("thaw", help="Resume them")
    watchdog = verbs.add_parser("watchdog", help="Resume them after a while")
    watchdog.add_argument("--mark", required=True)
    watchdog.add_argument("--seconds", type=float, required=True)
    adopt = verbs.add_parser("adopt", help="Make a copied sandbox another lease's own")
    adopt.add_argument("--from", dest="source", required=True, metavar="LEASE")
    adopt.add_argument("--to", dest="lease", required=True, metavar="LEASE")
    args = parser.parse_args(argv)
    if not platform_compat.IS_LINUX:
        print("runner-fork works on Linux only", file=sys.stderr)
        return 1
    prepare = ForkPrepare(args.state_dir.expanduser())
    try:
        if args.verb == "freeze":
            prepare.freeze()
        elif args.verb == "thaw":
            prepare.thaw()
        elif args.verb == "watchdog":
            prepare.watchdog(args.mark, args.seconds)
        else:
            prepare.adopt(args.source, args.lease)
    except (PrepareError, OSError) as exc:
        print(f"runner-fork: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
