"""The liveness oracle with the runtime fabric on: shared readings and shell owners.

Loaded only with the runtime fabric on: :class:`~kiro_crew.acp.liveness.LivenessOracle`
builds a :class:`SharingLivenessOracle` in its place (``LivenessOracle.__new__``), and a
session handle builds a :class:`DispatchLoopOracle`. With the switch off every oracle is
main's. What changes here:

- the unmatched shell check and the movement sample share one walk per runtime
  subtree (:mod:`kiro_crew.acp.fabric_liveness_proc`), and a tracked child's ancestry
  is read upward (``descends_from``);
- a matched shell child another session's ``KIRO_SESSION_ID`` names is never this
  call's (:mod:`kiro_crew.acp.fabric_liveness_owner`);
- a check records whether the tracked child's subtree has no input reader
  (``_input_reader_free``), which the dispatch loop reads to ask less often.

Helpers are read through :mod:`kiro_crew.acp.liveness` at call time, as main's
oracle reads them, so a patch through the facade reaches both.
"""

from __future__ import annotations

import os
import time
from copy import copy
from typing import TYPE_CHECKING, Any, Callable, Iterable

from kiro_crew.acp import liveness as _lv
from kiro_crew.acp.fabric_liveness_owner import own_candidates, read_shell_session_id
from kiro_crew.acp.fabric_liveness_proc import (
    WalkDone,
    descends_from,
    shared_shell_scan,
    shared_tree_sample,
)
from kiro_crew.acp.liveness import (
    _STUCK_INPUT_WCHANS,
    EVIDENCE_PLATFORM_LIMITED,
    EVIDENCE_SAMPLING,
    EVIDENCE_SHELL_CHILD_UNMATCHED,
    VERDICT_UNKNOWN,
    VERDICT_WORKING,
    LivenessOracle,
    ProcessRow,
    ToolCallState,
)

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle_class import AcpSessionHandle


class SharingLivenessOracle(LivenessOracle):
    """Main's oracle with the fabric's shared readings (see the module docstring)."""

    shares_readings = False  # takes others' shell scans; on only where acts are marked

    def __init__(
        self, *args: Any, session_id: Callable[[], str | None] | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        # Whether this check found the tracked child's subtree free of input readers.
        self._input_reader_free = False
        # The ACP id of the session this oracle judges, which its shell tool writes
        # into every command's environment (:mod:`fabric_liveness_owner`). It lets a scan
        # skip another session's same-text child. ``None`` reads no environment and
        # matches by cmdline alone.
        self._session_id = session_id

    def fresh(self) -> "LivenessOracle":
        """Main's :meth:`LivenessOracle.fresh`, of this class and with its session id."""
        return type(self)(
            self._proc,
            now=self._now,
            sample_min_secs=self._sample_min_secs,
            darwin_backend=self._darwin,
            wall_now=self._wall_now,
            steady_now_fn=self._steady_now,
            tenancy=self._tenancy,
            cleanup_tenancy=self._cleanup_tenancy,
            sandbox_wrapped_by_crew=self._sandbox_wrapped_by_crew,
            engine_is_child=self._engine_is_child,
            server_launches=self._server_launches,
            attribution_launches=self._attribution_launches,
            session_id=self._session_id,
        )

    def _check_tool(self, runtime_pid: int | None, tool: ToolCallState) -> tuple[str, str]:
        self._input_reader_free = False
        return super()._check_tool(runtime_pid, tool)

    def _check_shell_child(self, runtime_pid: int, tool: ToolCallState) -> tuple[str, str]:
        self._observe_cleanup_tenancy(tool)
        if self._darwin is not None:
            return self._check_shell_child_darwin(self._darwin, runtime_pid, tool)
        windows = self._windows()
        if windows is not None:
            return self._check_shell_child_windows(windows, runtime_pid, tool)
        if not self._tree_observable():
            # Neither procfs nor a tree backend: no child can be
            # matched, dated or watched for exit, so every shell verdict is
            # UNKNOWN. Tagged, so the caller's budget — not "alive, therefore
            # forever" — is visibly what bounds the call on this platform.
            return (
                VERDICT_UNKNOWN,
                f"{EVIDENCE_PLATFORM_LIMITED}: no process-tree backend on this platform",
            )
        # Exact exit detection once a child was matched. Its ancestry is read
        # upward, one stat per generation: walking the runtime's whole tree here
        # costs every session of a shared runtime a pass over every other one's
        # processes on each check.
        if self._tracked_child is not None:
            stat = _lv.read_pid_stat(self._proc, self._tracked_child)
            alive = (
                stat is not None
                and stat[0] != "Z"
                and descends_from(self._proc, self._tracked_child, runtime_pid)
            )
            return self._tracked_child_verdict(self._tracked_child, alive)
        # Not matched yet: scan for a live non-zombie descendant whose cmdline
        # matches this session's cached command. The same pass answers a second,
        # cmdline-INDEPENDENT question — is any live descendant young enough to
        # have been started by this dispatch — which is what separates "the
        # command already exited" from "the command is running unrecognized".
        # An oracle that ``shares_readings`` may take another's (``shared_shell_scan``).
        rows = shared_shell_scan(
            self._proc,
            runtime_pid,
            lambda: list(
                self._proc_rows(runtime_pid, _lv.iter_descendants(self._proc, runtime_pid))
            ),
            since=max(tool.dispatch_ts, getattr(self, "_scan_done_at", 0.0)) or None,
            clock=self._now if self.shares_readings else None,
            trusted=lambda r: (a := self._scan_for_child(r, copy(tool)))[::2] == (None, True) and a,
        )
        self._scan_done_at = self._now()
        found = WalkDone.take_answer() or self._scan_for_child(rows, tool)  # a shared reading's
        matched, live_descendants, possibly_running = found
        if matched is not None:
            return self._track_child(matched, tool, runtime_pid)
        if possibly_running:
            return VERDICT_UNKNOWN, EVIDENCE_SHELL_CHILD_UNMATCHED
        if not live_descendants and not _lv.children_interface_readable(self._proc, runtime_pid):
            # No live descendant AND no readable child list: the tree is not
            # observable (no procfs, no CONFIG_PROC_CHILDREN, a sandbox hiding
            # the subtree), which is indistinguishable from an empty one. Absence
            # is not assertable, so nothing narrows.
            return VERDICT_UNKNOWN, EVIDENCE_SHELL_CHILD_UNMATCHED
        return self._absent_child_verdict(live_descendants)

    def _scan_for_child(
        self, rows: Iterable[ProcessRow], tool: ToolCallState
    ) -> tuple[ProcessRow | None, int, bool]:
        """``(matched_row, live_descendants, possibly_running)`` over *rows*.

        ``matched_row`` is the first live descendant whose cmdline matches a
        liveness heuristic and that is young enough to be this dispatch's own,
        or the one topmost such match when the others sit in its tree (a shell
        and its matching exec child). Cleanup attribution is stricter: the
        selected root must also match the complete decoded command. Matches with
        no single root, such as two sibling commands under a shared runtime,
        still track that first match for liveness, but either sibling can be
        another session's, so the call loses cleanup authority for good: a
        sibling exiting later cannot restore it. A match another session's
        ``KIRO_SESSION_ID`` names is never the tracked one (:mod:`fabric_liveness_owner`).
        ``possibly_running`` is True
        when something that could be this command is running unrecognized; it
        vetoes the absent-child claim.
        """
        fragment = _lv.match_fragment(tool.command)
        program = _lv.first_program(tool.command)
        live_descendants = 0
        started_since_dispatch = False
        matched_but_older = False
        matched_rows: list[ProcessRow] = []
        non_authoritative_match_pids: set[int] = set()
        for row in rows:
            live_descendants += 1
            fresh = self._started_after_dispatch(row.started, tool)
            started_since_dispatch = started_since_dispatch or fresh
            if not row.cmdline:
                continue
            fragment_match = bool(fragment) and fragment in row.cmdline
            matched = fragment_match
            if not matched and program:
                base_tokens = {t.rsplit("/", 1)[-1] for t in row.cmdline.split()}
                matched = program in base_tokens
            if not matched:
                continue
            cleanup_attributable = (
                fragment_match
                and _lv.complete_command_match(row.cmdline, tool.command)
                and self._started_after_dispatch_for_cleanup(row.started, tool)
            )
            if not cleanup_attributable:
                non_authoritative_match_pids.add(row.pid)
            if not fresh:
                # Cmdline matches but the process predates the dispatch stamp by
                # more than the tolerance. Two causes the oracle cannot tell
                # apart: a coincidental pre-existing lookalike, or THIS command,
                # whose tool_call frame reached the dispatch loop late — the
                # stamp is taken when that frame is PROCESSED, and the consumer
                # can park for minutes on an approval, an IM send or a hook
                # (see ``_parked`` in the dispatch loop) while kiro-cli has
                # already spawned. So refuse the match, but let it veto the
                # absence claim: a live process that looks like this command is
                # not evidence that nothing is running.
                matched_but_older = True
                continue
            matched_rows.append(row)
        # Another session's same-text child is never this call's; the session's own
        # rows win over rows whose owner cannot be read. Cleanup still judges the
        # whole matched set, so excluding a row never grants authority.
        candidates, saw_other = own_candidates(
            matched_rows, self._own_session_id() if matched_rows else None, self._shell_owner_id
        )
        topmost = self._unique_topmost_shell_match(candidates)
        if topmost is not None:
            if topmost.pid in non_authoritative_match_pids or (
                candidates is not matched_rows
                and getattr(self._unique_topmost_shell_match(matched_rows), "pid", None)
                != topmost.pid
            ):
                tool.shell_cleanup_disqualified = True
            return topmost, live_descendants, True
        if candidates:
            # No single matching root: never cleanup authority, but still the
            # first fresh match as liveness evidence, as before cleanup existed.
            tool.shell_cleanup_disqualified = True
            return candidates[0], live_descendants, True
        # Only other sessions' lookalikes: not this call's, but a live one still
        # vetoes the absence claim.
        return None, live_descendants, started_since_dispatch or matched_but_older or saw_other

    def _own_session_id(self) -> str | None:
        try:
            value = self._session_id() if self._session_id is not None else None
        except Exception:
            return None
        return value if isinstance(value, str) and value else None

    def _shell_owner_id(self, pid: int) -> str | None:
        return WalkDone.owner(pid, lambda: read_shell_session_id(pid, self._proc, self._darwin))

    def _track_child(
        self, row: ProcessRow, tool: ToolCallState, runtime_pid: int
    ) -> tuple[str, str]:
        pid = row.pid
        self._tracked_child = pid
        self._tracked_tool = tool
        self._cleanup_lineage = None
        self._tracked_child_start_id = self._capture_tracked_child_start_id(row, tool, runtime_pid)
        if self._tracked_child_start_id is None:
            tool.shell_cleanup_disqualified = True
        self._child_gone_ts = None
        # Prime the stuck-detection movement baseline now so the NEXT check
        # can already compare deltas (otherwise stuck detection needs three
        # ticks: match, baseline, compare).
        self._tree_movement(pid, key_prefix="stuck")
        if self._darwin is None:
            self._input_reader(_lv.iter_descendants(self._proc, pid))
        return VERDICT_WORKING, f"shell child {pid} matched command"

    def _stuck_input_check(self, pid: int) -> str:
        """STUCK_INPUT evidence for a live child subtree, or "" when not stuck.

        Requires (a) the ENTIRE matched subtree flat on CPU+IO across two
        samples, and (b) at least one process blocked reading a tty or its
        stdin pipe. A socket-blocked read is a network wait (not stuck); a
        futex/lock wait is ambiguous — both return "".

        Returning "" for a LIVE child means the caller reports WORKING, and a
        WORKING verdict is NOT bounded by the UNKNOWN timeout class: the
        dispatch loop short-circuits on it (``session_handle`` defers WORKING
        unconditionally) BEFORE ``tool_stall_suspect_secs`` /
        ``tool_stall_hard_cap_secs`` are applied. So a genuinely ambiguous hang
        — a child alive but wedged on a futex, a socket read, or a hung mount —
        is deferred for as long as the turn's own wall-clock ceiling allows, not
        for a watchdog window. That is deliberate (a quiet long build must not
        be cancelled on a timer) but it is the only path with no window of its
        own, so it is logged with escalating severity rather than capped.
        """
        subtree = _lv.iter_descendants(self._proc, pid)
        moved, move_evidence = self._tree_movement(pid, key_prefix="stuck")
        blocked = self._input_reader(subtree)
        if moved or move_evidence == "sampling":
            # Moving, or no second sample yet — cannot claim a flat subtree.
            return ""
        if blocked is None:
            return ""
        return f"stuck_input: pid {blocked[0]} blocked reading {blocked[1]} with flat subtree"

    def _input_reader(self, subtree: list[int]) -> tuple[int, str] | None:
        """The first process in *subtree* blocked reading a tty or its stdin pipe.

        Reads no movement sample. Sets ``_input_reader_free`` to whether every
        process's wchan was read and none is such a reader, which is what lets
        the dispatch loop ask a tracked child less often.
        """
        self._input_reader_free = False
        read_all = bool(subtree)
        for p in subtree:
            raw = _lv._read_text(f"{self._proc}/{p}/wchan")
            read_all = read_all and raw is not None
            if (raw or "").strip() not in _STUCK_INPUT_WCHANS:
                continue
            fd = _lv.blocked_read_fd(self._proc, p)
            if fd is None:
                continue
            target = _lv.fd_target(self._proc, p, fd)
            if target.startswith(("/dev/tty", "/dev/pts")) or (
                fd == 0 and target.startswith("pipe:")
            ):
                # A live writer in the subtree (``producer | consumer``) means this
                # reader waits on a producer; keep scanning (the producer may be on a
                # tty). No procfs: keep the old verdict.
                if target.startswith("pipe:") and os.path.isdir(self._proc):
                    if _lv.pipe_writer_pid(self._proc, subtree, target, p) is not None:
                        continue
                return (p, target)
        self._input_reader_free = read_all
        return None

    def _tree_movement(self, root_pid: int, key_prefix: str = "") -> tuple[bool, str]:
        """(moved, evidence) for CPU+IO deltas of *root_pid*'s subtree.

        Deltas are computed against the previous sample when it is at least
        ``sample_min_secs`` old; the first call stores a baseline and reports
        ``(False, "sampling")``. Counters can only shrink when processes exit,
        which itself is movement — negative deltas count as moved.
        """
        if self._darwin is not None:
            return self._darwin_tree_movement(self._darwin, root_pid, key_prefix)

        def _walk() -> tuple[int, bool, int]:
            io_total, io_seen, cpu_total = 0, False, 0
            for pid in _lv.iter_descendants(self._proc, root_pid):
                io = _lv.read_io_bytes(self._proc, pid)
                if io is not None:
                    io_total += io
                    io_seen = True
                stat = _lv.read_pid_stat(self._proc, pid)
                if stat is not None:
                    cpu_total += stat[2]
            return io_total, io_seen, cpu_total

        io_key = f"{key_prefix}:io" if key_prefix else "io"
        cpu_key = f"{key_prefix}:cpu" if key_prefix else "cpu"
        prev_io = self._samples.get(io_key)
        prev_cpu = self._samples.get(cpu_key)
        # A walk shared on the host clock started a full sample interval after this
        # oracle's baseline started (both are stamped with when their walk started
        # reading), so it lands in the normal branch and the early branch walks for
        # itself. An injected clock (a test) always walks.
        if self._now is time.monotonic:
            now, (io_total, io_seen, cpu_total) = shared_tree_sample(
                self._proc,
                root_pid,
                _walk,
                newer_than=prev_io[0] + self._sample_min_secs if prev_io is not None else None,
                # A tracked shell child's own subtree is never shared, and its check
                # writes the tracked state before it samples: it never defers.
                may_defer=key_prefix != "stuck",
            )
        else:
            io_total, io_seen, cpu_total = _walk()
            now = self._now()
        if not io_seen and cpu_total == 0:
            return False, "no readable counters"
        if prev_io is None or prev_cpu is None:
            self._samples[io_key] = (now, io_total)
            self._samples[cpu_key] = (now, cpu_total)
            return False, EVIDENCE_SAMPLING
        if now - prev_io[0] < self._sample_min_secs:
            # Too soon for a fresh delta — report against the stored baseline
            # without advancing it.
            return (io_total != prev_io[1] or cpu_total != prev_cpu[1]), (
                f"io {io_total - prev_io[1]:+d}B cpu {cpu_total - prev_cpu[1]:+d}t (early)"
            )
        io_delta = io_total - prev_io[1]
        cpu_delta = cpu_total - prev_cpu[1]
        self._samples[io_key] = (now, io_total)
        self._samples[cpu_key] = (now, cpu_total)
        return (io_delta != 0 or cpu_delta != 0), f"io {io_delta:+d}B cpu {cpu_delta:+d}t"


class DispatchLoopOracle(SharingLivenessOracle):
    """The oracle a session handle's dispatch loop builds with the fabric on."""

    shares_readings = True  # its loop makes every consult that may act read fresh


def dispatch_loop_oracle(handle: AcpSessionHandle) -> DispatchLoopOracle:
    """*handle*'s oracle: main's arguments, and the session whose readings it shares."""
    return DispatchLoopOracle(
        sample_min_secs=handle._watchdog.wellness_sample_secs,
        cleanup_tenancy=lambda: handle._runtime.session_tenancy(handle._session_id),
        sandbox_wrapped_by_crew=lambda: handle._runtime.sandbox_wrapped_by_crew,
        engine_is_child=lambda: handle._runtime.engine_is_child,
        server_launches=handle._remote_flat_launches,
        attribution_launches=handle._mcp_attribution_launches,
        session_id=lambda: handle._session_id,
    )
