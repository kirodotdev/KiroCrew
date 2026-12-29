"""A workflow step's transcript, kept in memory for the run page's read-only view.

Nothing else keeps a ``ctx.agent()`` step's turn: the step's session and its
harness's own record end with the step. The runner gives each live call one
:class:`StepTranscript` (``opts["_transcript"]``) and the executor's
``agent_exec.step_on_event`` adds what the step streams: its reply text and
reasoning, already redacted as a stream in full whatever the owner's redaction
setting, and each tool call with its status (a tool's output is not kept). A
transcript joins this gateway's table at its first entry, so a call still waiting
for a slot holds no room. The table keeps :data:`MAX_STEPS`, each to its latest
:data:`MAX_CHARS` characters (an entry costs one beyond its text). Past that it lets
the oldest settled transcript go, or the oldest when none has settled, and keeps the
keys of the newest :data:`MAX_STEPS` it let go, so such a step reads back empty and
marked ``dropped``. Nothing reaches disk.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import Any, Callable, Optional

#: Step transcripts this gateway keeps, across all runs, and keys of ones it let go.
MAX_STEPS = 100
#: Characters one transcript keeps: a sub-agent's streaming-text bound
#: (``context_management.STREAMING_TEXT_MAX_CHARS``).
MAX_CHARS = 50_000

_table: "OrderedDict[tuple[str, str], StepTranscript]" = OrderedDict()
#: Keys of the transcripts the table let go, oldest first.
_let_go: "OrderedDict[tuple[str, str], None]" = OrderedDict()


class StepTranscript:
    """One call's ``entries`` (reply text, reasoning, tool calls), oldest first.

    *cut_title* redacts a tool title or status, then bounds it (the runner passes its
    ``agent_progress`` rule, so the row and the transcript show the same title).
    ``on_close``, set by the executor, adds what its redactors still hold; the executor
    calls :meth:`close` when an earlier attempt ends, the runner :meth:`settle` when
    the call settles.
    """

    def __init__(self, run_id: str, agent_id: str, cut_title: Callable[[str], str]) -> None:
        self._key = (run_id, agent_id)
        self._cut_title = cut_title
        self._joined = False
        self._settled = False
        #: An attempt ended (:meth:`close`): the next chunk opens an entry of its own.
        self._attempt_ended = False
        self.entries: list[dict[str, str]] = []
        self.dropped = False
        self._chars = 0
        self._tools: dict[bytes, dict[str, str]] = {}
        self.on_close: Optional[Callable[[], None]] = None

    def add_text(self, kind: str, text: str, *, tail: bool = False) -> None:
        """Append redacted *text* of *kind* (``text`` or ``thinking``).

        A chunk opens its entry when it arrives, even while its redactor holds all of
        it. A *tail*, what a redactor still held when another kind's frame came or
        the call settled, joins the newest entry of its own kind, which need not be
        the last one. The first chunk after an attempt ended (:meth:`close`) opens a
        new entry, so a re-ask's reply never reads as the end of the reply before it.
        """
        if tail and not text:
            return
        if tail:
            mine = [e for e in self.entries if e["kind"] == kind]
        else:
            mine = [] if self._attempt_ended else self.entries[-1:]
            self._attempt_ended = False
        if mine and mine[-1]["kind"] == kind:
            mine[-1]["text"] += text
            self._grow(len(text))
        else:
            self._append({"kind": kind, "text": text})

    def tool(self, call_id: str, title: str = "", status: str = "", *, start: bool = False) -> None:
        """Start tool call *call_id* (``start``), or update its *status* and *title*.

        The call is kept under a digest of its id, and its status is cut like its title.
        """
        key = hashlib.sha256(call_id.encode("utf-8", "surrogatepass")).digest()
        entry = self._tools.get(key)
        if entry is None:
            if start:
                self._tools[key] = entry = {"kind": "tool", "text": self._cut_title(title)}
                entry["status"] = self._cut_title(status)
                self._append(entry)
            return
        if status:
            entry["status"] = self._cut_title(status)
        if title:
            shown = self._cut_title(title)
            size, entry["text"] = len(shown) - len(entry["text"]), shown
            self._grow(size)

    def snapshot(self) -> dict[str, Any]:
        """The entries a reader sees: a text or reasoning entry still empty is left out."""
        entries = [dict(e) for e in self.entries if e["text"] or e["kind"] == "tool"]
        return {"entries": entries, "dropped": self.dropped}

    def close(self) -> None:
        """Run :attr:`on_close`, if the executor set one, and end the attempt."""
        if self.on_close is not None:
            self.on_close()
        self._attempt_ended = True

    def settle(self) -> None:
        """Mark the call over, so the table lets this go before a running one, and close."""
        self._settled = True
        self.close()

    def _append(self, entry: dict[str, str]) -> None:
        if not self._joined:
            self._joined = True
            _table[self._key] = self
            _let_go.pop(self._key, None)
            while len(_table) > MAX_STEPS:
                _let_one_go()
        self.entries.append(entry)
        self._grow(len(entry["text"]) + 1)

    def _grow(self, size: int) -> None:
        """Count *size* more characters; past :data:`MAX_CHARS`, drop or cut the oldest.

        An entry costs one character beyond its text, so the bound holds the entry
        count too. Only text redacted in full is ever cut (``step_on_event`` runs its
        passes under ``always_scan``), so a cut cannot leave part of a credential.
        """
        self._chars += size
        while self._chars > MAX_CHARS:
            self.dropped = True
            head = self.entries[0]
            excess = self._chars - MAX_CHARS
            if head["kind"] != "tool" and len(head["text"]) > excess:
                head["text"] = head["text"][excess:]
                self._chars -= excess
            else:
                self.entries.pop(0)
                self._chars -= len(head["text"]) + 1
                if head["kind"] == "tool":
                    self._tools = {k: v for k, v in self._tools.items() if v is not head}


def _let_one_go() -> None:
    """Drop the oldest settled transcript, or the oldest one, and keep its key."""
    key = next((k for k, kept in _table.items() if kept._settled), next(iter(_table)))
    del _table[key]
    _let_go[key] = None
    while len(_let_go) > MAX_STEPS:
        _let_go.popitem(last=False)


def get(run_id: str, agent_id: str) -> Optional[StepTranscript]:
    """The kept transcript of call *agent_id* in run *run_id*, or ``None``.

    One the table let go reads back empty and marked ``dropped``.
    """
    key = (run_id, agent_id)
    kept = _table.get(key)
    if kept is None and key in _let_go:
        kept = StepTranscript(run_id, agent_id, str)
        kept.dropped = True
    return kept
