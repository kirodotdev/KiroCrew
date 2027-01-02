"""Per-session skill-read credit, shared by both ACP transports.

A skill body the model reads directly -- a file-read tool, or ``cat`` in a
shell -- bypasses the skills loader, so the usage ledger learns of it only from
the tool call itself. The ACP layer is the one place that sees every surface's
tool calls (dashboard, Slack, subagents, task runner), but a session reaches
that layer by one of two transports: ``AcpClient`` (one process per session)
or ``AcpSessionHandle`` (one session on the shared ``AcpRuntime`` process).
The ledger must not know which, so both own one :class:`SkillReadTracker` and
feed it the same events; the credit a backend earns cannot then depend on the
transport that serves it.

Two phases on purpose. :meth:`SkillReadTracker.note` resolves which served
skills a tool call is about to deliver and holds the keys, and each skill's
file opening; it records nothing. :meth:`SkillReadTracker.credit` records them
once the call's result proves delivery: a completed result, or a failed one
whose output holds the file's opening (``cat x/SKILL.md; false`` exits non-zero
after printing the body). A read that was denied or never ran prints no body,
so it leaves no delivery.

The per-surface permission gate (``HookManager.on_tool_call``) cannot do this:
file reads are auto-approved, so they never reach it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import TYPE_CHECKING

from kiro_crew.skill_usage import get_global_skill_read_observer, names_skill_file

if TYPE_CHECKING:
    from kiro_crew.acp.types import AcpEvent

logger = logging.getLogger(__name__)

#: Distinct tool calls one tracker remembers before dropping its bookkeeping
#: wholesale. A single turn cannot legitimately hold this many skill reads, so
#: reaching the cap means completions never arrived (a killed process, an
#: abandoned turn); the worst case after a reset is one duplicate credit, never
#: a set that grows for the life of the session.
_MAX_NOTED_SKILL_READS = 512


def _call_key(tool_call_id: str) -> str:
    """The fixed-size key a call is tracked under.

    ``toolCallId`` is a backend-authored string with no length bound, and the
    tracker retains it for the life of the call, so storing the text would
    leave each row unbounded under a bounded count. A SHA-256 digest is 64
    characters whatever the id was; ``note`` and ``credit`` both key by it, so
    the completion frame finds the row its call wrote.
    """
    return hashlib.sha256(tool_call_id.encode("utf-8", "surrogatepass")).hexdigest()


def _tracked_id(tool_call_id: object) -> str:
    """The call id an event carries, or ``""`` when it is not a string.

    The frame's ``toolCallId`` is backend-authored and reaches the result event
    unconverted, so a non-string value is treated as no id -- the same reading
    the shared parser gives a ``tool_call`` frame -- rather than raised on, since
    this runs inline in the dispatch loop and must never abort a turn.
    """
    return tool_call_id if isinstance(tool_call_id, str) else ""


def _lines(text: str) -> str:
    """*text* with each line break as one newline.

    A CRLF skill file, or a terminal that sends CRLF, then still matches.
    """
    return "\n".join(text.splitlines())


def _proves(proof: str, output: str) -> bool:
    """Whether a failed result's *output* holds *proof*, both ``_lines``-folded.

    A proof of only whitespace proves nothing: a refusal's own text holds a
    line break or a space.
    """
    return bool(proof.strip()) and proof in output


class SkillReadTracker:
    """Note a tool call's skill reads, credit them once its result proves delivery.

    One per session. ``noted`` holds the digests of the ``tool_call_id``s
    already resolved: the arguments arrive on the initial ``tool_call`` for
    some providers and only on its ``tool_call_update`` refinement for others
    (claude-agent-acp leaves ``rawInput`` empty on the initial notification),
    so both are observed and the set keeps one read from being credited
    twice. ``pending`` maps a noted call's digest to the served skill keys its
    result will credit -- names the loader resolved from the skills on disk,
    not backend text. Both are bounded in count by ``_MAX_NOTED_SKILL_READS``
    and in key size by the digest; a call's keys are served skills, so at most
    the served set. ``openings`` maps each noted key to its file's opening, so
    it holds at most one opening per served skill.
    """

    def __init__(self) -> None:
        self.noted: set[str] = set()
        self.pending: dict[str, list[str]] = {}
        self.openings: dict[str, str] = {}

    def clear(self) -> None:
        """Forget every call: the owning session starts a new turn."""
        self.noted.clear()
        self.pending.clear()
        self.openings.clear()

    async def note(self, tool_event: AcpEvent) -> None:
        """Resolve which skills *tool_event* is about to read, crediting later.

        Resolution is filesystem-bound (a skills-tree walk after cache expiry,
        plus a ``resolve()`` per served skill), so it runs on a thread; on the
        event loop it would stall every session in the gateway. Gated on the
        skill basename appearing in the arguments BEFORE the offload, so a tool
        call unrelated to skills costs one substring scan. Whether the call is a
        content-delivering READ (rather than a delete, move, or grep that merely
        names the path) is the observer's decision. Failures are swallowed:
        telemetry must not disturb the tool call.
        """
        observer = get_global_skill_read_observer()
        if observer is None:
            return
        raw_id = _tracked_id(tool_event.tool_call_id)
        tool_id = _call_key(raw_id) if raw_id else ""
        if tool_id and tool_id in self.noted:
            return
        raw_params = tool_event.raw_tool_params
        command = tool_event.shell_command
        if not names_skill_file(raw_params, command):
            return
        if tool_id:
            if len(self.noted) >= _MAX_NOTED_SKILL_READS:
                self.clear()
            self.noted.add(tool_id)
        try:
            reads = await asyncio.to_thread(
                observer.resolve_tool_read_openings,
                tool_event.tool_name or "",
                raw_params,
                command,
            )
        except Exception:
            logger.warning("skill-read resolution failed", exc_info=True)
            return
        if reads and tool_id:
            self.openings.update(reads)
            self.pending[tool_id] = list(reads)

    def credit(self, tool_result_event: AcpEvent) -> None:
        """Credit the reads noted for a call whose result proves delivery.

        A ``status == "completed"`` result (``tool_final``) credits every noted
        read. A ``failed`` one credits only the skills whose opening its output
        holds and no other printed opening noted in the turn holds: a command
        that exits non-zero after printing the body delivered it, while a read
        that was denied or never ran prints none. The reads a failed result does not
        prove stay noted, since a backend can report a call failed and then
        complete it under the same id. In-memory only -- the ledger debounces its
        own disk write -- so this is safe to run inline on the event loop.
        """
        final = tool_result_event.tool_final
        if not final and tool_result_event.tool_status != "failed":
            return
        tool_id = _tracked_id(tool_result_event.tool_call_id)
        call = _call_key(tool_id) if tool_id else ""
        reads = self.pending.get(call) if call else None
        if not reads:
            return
        if final:
            keys = reads
            del self.pending[call]
        else:
            output = _lines(tool_result_event.tool_output)
            printed = [
                opening
                for opening in map(_lines, self.openings.values())
                if _proves(opening, output)
            ]
            proofs = {key: _lines(self.openings.get(key, "")) for key in reads}
            # A proof another printed opening of the turn holds may be that skill's print alone.
            keys = [
                key
                for key in reads
                if _proves(proofs[key], output)
                and sum(proofs[key] in opening for opening in printed) == 1
            ]
            if not keys:
                return
            credited = set(keys)
            left = [key for key in reads if key not in credited]
            if left:
                self.pending[call] = left
            else:
                del self.pending[call]
        observer = get_global_skill_read_observer()
        if observer is None:
            return
        try:
            observer.credit_skill_reads(keys)
        except Exception:
            logger.warning("skill-read credit failed", exc_info=True)
