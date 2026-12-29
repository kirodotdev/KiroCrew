"""Each Kiro Workflows step's own conversation, kept from the frames its process sends.

KAS opens a step's session inside the Kiro Agent process that drives the run,
the chat's own process, so every ``session/update`` frame of the step arrives on
the stdout demux the gateway already reads. The router watches those frames for
the steps it drives (``router_gate._observe_step_update``); this module folds
them into one transcript per step session, which the step pane
(``GET /api/workflows/kas/runs/{id}/steps/{node}/transcript``) shows. Nothing here
reads a file: a step whose start this gateway did not see is loaded once with
``session/load`` on the process that drives its run, and Kiro Agent replays the
step's history as the same frames (``router_reads.step_transcript``).

What is kept, per step session: the runtime's prompts (``user_message_chunk``),
the person's reply to a parked step (:meth:`StepTranscripts.note_reply`, since
Kiro Agent sends no ``user_message_chunk`` for a prompt it was sent), the step's
replies and reasoning (``agent_message_chunk``, ``agent_thought_chunk``), each
tool call with its input, status and result (``tool_call``,
``tool_call_update``), whether a turn is running, the credits its turns
report, and the model and effort level the session runs on with the values its
options offer (:class:`StepModels`, from ``config_option_update`` and from the
``configOptions`` of a ``session/load`` or ``session/set_config_option``
answer). The step's note to its parent is its ``send_message`` call, a tool
call like any other.

Kiro Agent reports a new step session's options once when it creates the
session, before the ``node_start`` that names it as a step, so that report is
held by session id (:meth:`StepTranscripts.note_early`, at most
:data:`MAX_EARLY_MODELS`) until the step's transcript opens.

Bounded, by construction:

- at most :data:`MAX_SESSIONS` step sessions, the least recently changed dropped
  first;
- per session at most :data:`MAX_ENTRIES` entries and :data:`MAX_SESSION_CHARS`
  characters of text, the oldest entries dropped first and the transcript then
  marked ``truncated``;
- each text field, and each one-line field of a tool call or an entry (name,
  title, kind, status, timestamp), is kept up to twice its shown cap, then
  capped again when it is shown;
- an id is kept whole or not at all: a tool call whose id is over
  :data:`~kiro_crew.kas_workflows.asks.MAX_ID_CHARS` is not kept, a message id
  over it joins no chunks, and options reported for a session whose id is over
  the mirror's :data:`~kiro_crew.kas_workflows.mirror.MAX_REASON_CHARS` are not
  held (no step the mirror holds has such an id);
- at most :data:`MAX_MODEL_OPTIONS` models and :data:`MAX_EFFORT_LEVELS` effort
  levels per reading, each value cut to a line.

Text is kept as Kiro Agent sent it, on the event loop, and is neutralized,
redacted and capped only when it is shown (:func:`render`, run off the loop):
streamed chunks are joined first, so a secret split across two chunks is
redacted as one.
"""

from __future__ import annotations

import json
import math
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Mapping

from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.asks import MAX_ID_CHARS
from kiro_crew.kas_workflows.mirror import MAX_REASON_CHARS

#: Step sessions kept; past this the least recently changed one is dropped.
MAX_SESSIONS = 64
#: Entries one transcript keeps; the oldest go first.
MAX_ENTRIES = 400
#: Characters of kept text one transcript holds; the oldest entries go first.
MAX_SESSION_CHARS = 1_000_000
#: Shown caps, per field.
MAX_TEXT_CHARS = 20_000
MAX_TOOL_INPUT_CHARS = 2_000
MAX_TOOL_OUTPUT_CHARS = 6_000
#: A one-line field (name, kind, status, title, timestamp) and an id.
_MAX_LINE = 200
_MAX_ID = MAX_ID_CHARS
#: How much of a one-line field is kept: twice its shown cap, as for text.
_KEPT_LINE = 2 * _MAX_LINE
#: Models and effort levels one reading keeps; Kiro Agent lists about 40 models.
MAX_MODEL_OPTIONS = 100
MAX_EFFORT_LEVELS = 16
#: Step sessions whose options arrived before their ``node_start``, held until it does.
MAX_EARLY_MODELS = 32
#: A model's description as the picker shows it, and an effort level.
_MAX_DESCRIPTION = 300
_MAX_LEVEL = 32
#: Options of one ``configOptions`` list read (Kiro Agent sends about 7).
_MAX_CONFIG_OPTIONS = 64

#: The title Kiro Agent gives its own ``send_message`` tool (``SendMessageTool.title``
#: in kiro-agent ``tools/send-message.ts``). The frames name no tool, so this, on a
#: call no MCP server made, is what tells the step's note to its parent from an
#: MCP server's tool of the same name (Crew's ``@kirocrew-core/send_message``).
SEND_MESSAGE_TITLE = "Send Message"
SEND_MESSAGE_TOOL = "send_message"

#: Kiro Agent's tool statuses as the step pane names them.
_STATUS_NAMES = {"in_progress": "running"}
#: Statuses a held permission request marks ``waiting_approval``.
_ASKABLE = frozenset({"pending", "running"})

StepKey = tuple[str, str]


@dataclass(frozen=True)
class ModelOption:
    """One model a step session's model option offers."""

    id: str
    name: str
    description: str | None
    #: The levels Kiro Agent takes for this model; empty when it takes none.
    effort_levels: tuple[str, ...]
    #: The level Kiro Agent uses for this model when none was picked.
    default_effort: str | None
    #: Its credit rate against Auto's, the picker's price badge; None when not sent.
    rate_multiplier: float | None = None


@dataclass(frozen=True)
class StepModels:
    """A step session's model and effort level, as Kiro Agent last reported them."""

    #: The model the session runs on.
    model: str
    #: Its effort level; None for a model that takes none.
    effort: str | None
    #: The models the session's model option offers, the only ids Kiro Agent serves.
    options: tuple[ModelOption, ...]
    #: The levels the session's effort option offers for the current model.
    efforts: tuple[str, ...]

    def option(self, model_id: str) -> ModelOption | None:
        """The offered model *model_id*, or None when the session does not offer it."""
        return next((o for o in self.options if o.id == model_id), None)

    def levels_of(self, model_id: str) -> tuple[str, ...]:
        """The effort levels Kiro Agent takes for *model_id*.

        For the current model the effort option's own list wins, since that is
        what Kiro Agent checks a level against.
        """
        if model_id == self.model and self.efforts:
            return self.efforts
        option = self.option(model_id)
        return option.effort_levels if option is not None else ()


def _line(value: Any, limit: int = _MAX_LINE) -> str | None:
    """*value* as a kept one-line string, cut to *limit*; None for a non-string or empty one."""
    return value[:limit] if isinstance(value, str) and value else None


def _kept_line(value: Any) -> str | None:
    """A frame's one-line field as kept: cut to :data:`_KEPT_LINE`; None for a non-string.

    An empty string stays empty, as the frame sent it. :func:`render` reads no
    more than this before it neutralizes, redacts and caps, so the cut changes
    nothing the step pane shows.
    """
    return value[:_KEPT_LINE] if isinstance(value, str) else None


def _whole_id(value: Any) -> str | None:
    """A frame's id as kept: whole, or None for a non-string or one over :data:`_MAX_ID`.

    An id is matched against later frames, so it is never cut: two ids sharing
    a cut prefix would read as one.
    """
    return value if isinstance(value, str) and len(value) <= _MAX_ID else None


def _model_option(raw: Any) -> ModelOption | None:
    if not isinstance(raw, Mapping):
        return None
    model_id = _line(raw.get("value"))
    if model_id is None:
        return None
    kiro = _kiro_meta(raw)
    levels = kiro.get("effortLevels")
    effort_levels = tuple(
        level
        for level in (
            _line(v, _MAX_LEVEL)
            for v in (levels if isinstance(levels, list) else ())[:MAX_EFFORT_LEVELS]
        )
        if level is not None
    )
    rate = kiro.get("rateMultiplier")
    return ModelOption(
        id=model_id,
        name=_line(raw.get("name")) or model_id,
        description=_line(raw.get("description"), _MAX_DESCRIPTION),
        effort_levels=effort_levels,
        default_effort=_line(kiro.get("defaultEffortLevel"), _MAX_LEVEL),
        rate_multiplier=(
            float(rate)
            if isinstance(rate, (int, float)) and not isinstance(rate, bool) and math.isfinite(rate)
            else None
        ),
    )


def parse_models(config_options: Any) -> StepModels | None:
    """A session's model and effort from its ``configOptions``; None without a model option.

    The model option (``configId`` ``model``) names the current model and lists
    the offered ones; the effort option (``effortLevel``) is there only while
    the current model takes a level. Values are kept as sent and cut to a line.
    """
    if not isinstance(config_options, list):
        return None
    # Read off the wire untyped: an id is checked to be a string before it is
    # hashed, since a raise here would end every session on the process.
    by_id = {
        o["id"]: o
        for o in config_options[:_MAX_CONFIG_OPTIONS]
        if isinstance(o, Mapping) and isinstance(o.get("id"), str)
    }
    model_select = by_id.get(wire.CONFIG_ID_MODEL)
    if not isinstance(model_select, Mapping):
        return None
    current = _line(model_select.get("currentValue"))
    if current is None:
        return None
    raw_options = model_select.get("options")
    options = tuple(
        option
        for option in (
            _model_option(raw)
            for raw in (raw_options if isinstance(raw_options, list) else ())[:MAX_MODEL_OPTIONS]
        )
        if option is not None
    )
    effort_select = by_id.get(wire.CONFIG_ID_EFFORT)
    effort = None
    efforts: tuple[str, ...] = ()
    if isinstance(effort_select, Mapping):
        effort = _line(effort_select.get("currentValue"), _MAX_LEVEL)
        raw_levels = effort_select.get("options")
        efforts = tuple(
            level
            for level in (
                _line(raw.get("value"), _MAX_LEVEL) if isinstance(raw, Mapping) else None
                for raw in (raw_levels if isinstance(raw_levels, list) else ())[:MAX_EFFORT_LEVELS]
            )
            if level is not None
        )
    return StepModels(model=current, effort=effort, options=options, efforts=efforts)


@dataclass
class _Transcript:
    """One step session's kept conversation; text fields hold the raw strings."""

    key: StepKey
    #: True once this gateway holds the session's history from its start: it saw
    #: the step's session open, or a ``session/load`` replayed it.
    complete: bool
    entries: list[dict[str, Any]] = field(default_factory=list)
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    running: bool = False
    credits: float | None = None
    started_at: str | None = None
    updated_at: str | None = None
    dropped: bool = False
    chars: int = 0
    next_id: int = 0
    #: The session's model and effort; None until Kiro Agent reports them.
    models: StepModels | None = None


def _kiro_meta(update: Mapping[str, Any]) -> Mapping[str, Any]:
    meta = update.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, Mapping) else None
    return kiro if isinstance(kiro, Mapping) else {}


def _block_text(content: Any) -> str:
    """The text of one content block, or of a list of them; other blocks read as ''."""
    if isinstance(content, Mapping):
        if content.get("type") == "text" and isinstance(content.get("text"), str):
            return str(content["text"])
        inner = content.get("content")
        return _block_text(inner) if inner is not None else ""
    if isinstance(content, list):
        return "".join(_block_text(part) for part in content)
    return ""


def _input_text(raw_input: Any) -> str | None:
    """A tool's input as the step pane shows it: the one telling argument, else all of them."""
    if not isinstance(raw_input, Mapping):
        return None
    for key in ("command", "path", "query", "url", "pattern"):
        value = raw_input.get(key)
        if isinstance(value, str) and value:
            return value
    try:
        return json.dumps(raw_input, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return None


def _tool_name(update: Mapping[str, Any], title: str | None) -> str:
    """The name a tool call reads under: the frames carry its title, not its tool name."""
    kiro = _kiro_meta(update)
    tool_id = kiro.get("toolId")
    if isinstance(tool_id, str) and tool_id:
        return tool_id
    server = kiro.get("serverName")
    if isinstance(server, str) and server:
        return f"@{server}/{title or 'tool'}"
    if title == SEND_MESSAGE_TITLE:
        return SEND_MESSAGE_TOOL
    return title or "tool"


class StepTranscripts:
    """The kept conversation of every step session the router watches. Used on the loop only."""

    def __init__(self) -> None:
        #: Each step session's transcript by session id, least recently changed first.
        self._transcripts: OrderedDict[str, _Transcript] = OrderedDict()
        #: The ``session/load`` in flight for a session, so a replay runs once at a time.
        self.loads: dict[str, Any] = {}
        #: Options reported for a session no transcript is open for yet: a weak
        #: reference to the process that sent them, and the reading (:meth:`note_early`).
        self._early: OrderedDict[str, tuple[Any, StepModels]] = OrderedDict()

    def open(self, session_id: str, key: StepKey, *, complete: bool, source: Any = None) -> None:
        """Start *session_id*'s transcript empty, for step *key*.

        *complete* says the frames that follow are its whole history: the step's
        session was just created, or a ``session/load`` is about to replay it.
        The session's model reading carries over from a transcript it replaces,
        else it is the one :meth:`note_early` holds from the process *source*.
        """
        old = self._transcripts.pop(session_id, None)
        early = self._early.pop(session_id, None)
        held = _Transcript(key=key, complete=complete)
        if old is not None:
            held.models = old.models
        elif early is not None and source is not None and early[0]() is source:
            held.models = early[1]
        self._transcripts[session_id] = held
        while len(self._transcripts) > MAX_SESSIONS:
            self._transcripts.popitem(last=False)

    def note_early(self, session_id: str, update: Any, source: Any) -> None:
        """Hold the options *update* reports for a session no transcript is open for.

        Kiro Agent reports a step session's options when it creates the session,
        before the ``node_start`` that names it a step. *source* is a weak
        reference to the process that sent them; :meth:`open` takes the reading
        only for a transcript opened for that process. Every other update, and
        every update of a session with a transcript, is ignored. Runs for each
        chat's streamed chunk too, so the first check is the cheap one.
        """
        if not isinstance(update, Mapping):
            return
        from kiro_crew.agent_sdk.kas_workflows_driver import UPDATE_CONFIG_OPTION

        if (
            update.get("sessionUpdate") != UPDATE_CONFIG_OPTION
            or session_id in self._transcripts
            or len(session_id) > MAX_REASON_CHARS
        ):
            return
        reading = parse_models(update.get("configOptions"))
        if reading is None:
            return
        self._early.pop(session_id, None)
        self._early[session_id] = (source, reading)
        while len(self._early) > MAX_EARLY_MODELS:
            self._early.popitem(last=False)

    def note_models(self, session_id: str, config_options: Any) -> StepKey | None:
        """Take the ``configOptions`` of an answer about *session_id*; the step's key when kept.

        A ``session/load`` and a ``session/set_config_option`` answer with the
        session's options as they stand. Nothing is kept for a session with no
        transcript, or from a list with no model option.
        """
        held = self._transcripts.get(session_id)
        reading = parse_models(config_options)
        if held is None or reading is None:
            return None
        self._transcripts.move_to_end(session_id)
        held.models = reading
        return held.key

    def models(self, session_id: str) -> StepModels | None:
        """The model and effort *session_id* runs on, as last reported; None when unknown."""
        held = self._transcripts.get(session_id)
        return held.models if held is not None else None

    def finish_replay(self, session_id: str, *, replayed: bool) -> None:
        """Record how *session_id*'s ``session/load`` ended: whether its history is now held."""
        held = self._transcripts.get(session_id)
        if held is not None:
            held.complete = replayed

    def complete(self, session_id: str) -> bool:
        """Whether this gateway holds *session_id*'s history from its start."""
        held = self._transcripts.get(session_id)
        return held is not None and held.complete

    def observe(self, session_id: str, update: Any, step: StepKey | None) -> StepKey | None:
        """Fold one ``session/update`` of *session_id* in; the step's key when it changed.

        *step* is the step the router's mirror runs in that session. A session
        with no transcript yet is opened for it, as not complete: this gateway did
        not see it start. A session neither held nor known is not opened.
        """
        if not isinstance(update, Mapping):
            return None
        held = self._transcripts.get(session_id)
        if held is None:
            if step is None:
                return None
            self.open(session_id, step, complete=False)
            held = self._transcripts[session_id]
        else:
            self._transcripts.move_to_end(session_id)
        if not _fold(held, update):
            return None
        _bound(held)
        return held.key

    def note_reply(self, session_id: str, text: str, ts: str) -> dict[str, Any] | None:
        """Add the person's reply *text* to *session_id*'s transcript, sent at *ts*.

        Kiro Agent sends no ``user_message_chunk`` for a ``session/prompt`` it was
        sent, so a reply the router sends a parked step reaches the transcript
        only this way. Returns the entry, for :meth:`withdraw` should Kiro Agent
        refuse the reply; None when no transcript of the session is held (a
        later replay brings the reply with the rest of its history).
        """
        held = self._transcripts.get(session_id)
        if held is None:
            return None
        self._transcripts.move_to_end(session_id)
        entry = _new_entry(held, "user", ts, _message=None)
        _set_text(held, entry, "_text", text, MAX_TEXT_CHARS)
        _bound(held)
        return entry

    def withdraw(self, session_id: str, entry: dict[str, Any]) -> None:
        """Remove an entry :meth:`note_reply` added, for a reply Kiro Agent refused."""
        held = self._transcripts.get(session_id)
        if held is None:
            return
        for index, kept in enumerate(held.entries):
            if kept is entry:
                del held.entries[index]
                held.chars -= len(entry.get("_text") or "")
                return

    def asked(self, session_id: str, tool_call_id: str | None) -> StepKey | None:
        """Mark the call a held permission request names as waiting for an answer."""
        held = self._transcripts.get(session_id)
        tool = held.tools.get(tool_call_id) if held is not None and tool_call_id else None
        if held is None or tool is None or tool["status"] not in _ASKABLE:
            return None
        tool["status"] = "waiting_approval"
        return held.key

    def forget_run(self, workflow_id: str) -> None:
        """Drop the transcript of every step of *workflow_id*, a run that was deleted."""
        for session_id in [
            s for s, held in self._transcripts.items() if held.key[0] == workflow_id
        ]:
            del self._transcripts[session_id]

    def snapshot(self, session_id: str) -> dict[str, Any] | None:
        """A copy of *session_id*'s transcript as kept, for :func:`render`; None when none."""
        held = self._transcripts.get(session_id)
        if held is None:
            return None
        return {
            "entries": [dict(e) for e in held.entries],
            "running": held.running,
            "credits": held.credits,
            "startedAt": held.started_at,
            "updatedAt": held.updated_at,
            "truncated": held.dropped or not held.complete,
            "models": held.models,
        }


def _new_entry(held: _Transcript, kind: str, ts: str | None, **fields: Any) -> dict[str, Any]:
    entry = {"kind": kind, "id": f"e{held.next_id}", "ts": ts, **fields}
    held.next_id += 1
    held.entries.append(entry)
    return entry


def _set_text(held: _Transcript, entry: dict[str, Any], key: str, text: str, limit: int) -> None:
    """Store *text* in ``entry[key]``, kept to twice its shown *limit*."""
    old = entry.get(key)
    new = text[: limit * 2]
    held.chars += len(new) - (len(old) if isinstance(old, str) else 0)
    entry[key] = new


def _append_text(held: _Transcript, entry: dict[str, Any], key: str, text: str, limit: int) -> None:
    """Add one streamed chunk to ``entry[key]``; a field already at its kept cap takes no more.

    The check comes first so a long reply costs no copy of the kept text per
    chunk once that text is full.
    """
    old = entry.get(key) or ""
    room = limit * 2 - len(old)
    if room > 0:
        _set_text(held, entry, key, old + text[:room], limit)


def _fold(held: _Transcript, update: Mapping[str, Any]) -> bool:
    """Apply one update to *held*; True when what the step pane shows changed."""
    from kiro_crew.agent_sdk.kas_workflows_driver import (
        UPDATE_AGENT_MESSAGE_CHUNK,
        UPDATE_AGENT_THOUGHT_CHUNK,
        UPDATE_CONFIG_OPTION,
        UPDATE_SESSION_INFO,
        UPDATE_TOOL_CALL,
        UPDATE_TOOL_CALL_UPDATE,
        UPDATE_USER_MESSAGE_CHUNK,
    )

    kind = update.get("sessionUpdate")
    kiro = _kiro_meta(update)
    ts = _kept_line(kiro.get("timestamp"))
    if ts is not None:
        held.started_at = held.started_at or ts
        held.updated_at = ts
    if kind == UPDATE_USER_MESSAGE_CHUNK:
        text = _block_text(update.get("content"))
        if not text:
            return False
        message_id = _whole_id(kiro.get("messageId"))
        last = held.entries[-1] if held.entries else None
        if (
            last is not None
            and last["kind"] == "user"
            and message_id is not None
            and last.get("_message") == message_id
        ):
            _append_text(held, last, "_text", text, MAX_TEXT_CHARS)
            return True
        entry = _new_entry(held, "user", ts, _message=message_id)
        _set_text(held, entry, "_text", text, MAX_TEXT_CHARS)
        return True
    if kind in (UPDATE_AGENT_MESSAGE_CHUNK, UPDATE_AGENT_THOUGHT_CHUNK):
        text = _block_text(update.get("content"))
        if not text:
            return False
        reasoning = kind == UPDATE_AGENT_THOUGHT_CHUNK
        last = held.entries[-1] if held.entries else None
        if last is not None and last["kind"] == "assistant" and last["reasoning"] == reasoning:
            _append_text(held, last, "_text", text, MAX_TEXT_CHARS)
            return True
        entry = _new_entry(held, "assistant", ts, reasoning=reasoning)
        _set_text(held, entry, "_text", text, MAX_TEXT_CHARS)
        return True
    if kind in (UPDATE_TOOL_CALL, UPDATE_TOOL_CALL_UPDATE):
        return _fold_tool(held, update, ts)
    if kind == UPDATE_SESSION_INFO:
        return _fold_session_info(held, kiro)
    if kind == UPDATE_CONFIG_OPTION:
        reading = parse_models(update.get("configOptions"))
        if reading is None or reading == held.models:
            return False
        held.models = reading
        return True
    return False


def _fold_tool(held: _Transcript, update: Mapping[str, Any], ts: str | None) -> bool:
    call_id = _whole_id(update.get("toolCallId"))
    if not call_id:
        return False
    title = _kept_line(update.get("title"))
    tool = held.tools.get(call_id)
    if tool is None:
        tool = _new_entry(
            held,
            "tool",
            ts,
            toolCallId=call_id,
            name=_tool_name(update, title)[:_KEPT_LINE],
            title=title,
            toolKind=None,
            status="running",
            _input=None,
            _output=None,
        )
        held.tools[call_id] = tool
    elif title:
        if tool["title"] is None:
            # Named only now: the call's first frame carried no title.
            tool["name"] = _tool_name(update, title)[:_KEPT_LINE]
        tool["title"] = title
    status = _kept_line(update.get("status"))
    if status:
        tool["status"] = _STATUS_NAMES.get(status, status)
    tool_kind = _kept_line(update.get("kind"))
    if tool_kind is not None:
        tool["toolKind"] = tool_kind
    shown_input = _input_text(update.get("rawInput"))
    if shown_input:
        _set_text(held, tool, "_input", shown_input, MAX_TOOL_INPUT_CHARS)
    output = _block_text(update.get("content"))
    if not output and isinstance(update.get("rawOutput"), str):
        output = update["rawOutput"]
    if output:
        _set_text(held, tool, "_output", output, MAX_TOOL_OUTPUT_CHARS)
    return True


def _fold_session_info(held: _Transcript, kiro: Mapping[str, Any]) -> bool:
    marker = kiro.get("kind")
    if marker == "turn_start":
        held.running = True
        return True
    if marker == "turn_end":
        held.running = False
        return True
    if marker == "turn_completion":
        usage = 0.0
        seen = False
        for summary in kiro.get("promptTurnSummaries") or ():
            if isinstance(summary, Mapping) and summary.get("unit") == "credit":
                value = summary.get("usage")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    usage += float(value)
                    seen = True
        if not seen:
            return False
        held.credits = (held.credits or 0.0) + usage
        return True
    return False


def _bound(held: _Transcript) -> None:
    """Drop the oldest entries past either per-transcript bound."""
    while held.entries and (len(held.entries) > MAX_ENTRIES or held.chars > MAX_SESSION_CHARS):
        entry = held.entries.pop(0)
        held.dropped = True
        for key in ("_text", "_input", "_output"):
            value = entry.get(key)
            if isinstance(value, str):
                held.chars -= len(value)
        call_id = entry.get("toolCallId")
        if isinstance(call_id, str) and held.tools.get(call_id) is entry:
            held.tools.pop(call_id, None)


def _clip(value: Any, limit: int, *, line: bool = False) -> str | None:
    """*value* as the step pane shows it: neutralized, redacted over a bounded
    window, then capped; None when empty.

    A *line* field (a name, id, kind, status or time) loses every control and
    bidi character; text keeps its line breaks and tabs.
    """
    if not isinstance(value, str) or not value:
        return None
    from kiro_crew.kas_workflows.asks import _UNSAFE_RE, _UNSAFE_TEXT_RE
    from kiro_crew.platform import redact_via_context

    text = value if len(value) <= limit * 2 else value[: limit * 2]
    text = (_UNSAFE_RE if line else _UNSAFE_TEXT_RE).sub(" ", text)
    text = redact_via_context(text)
    return text if len(text) <= limit else text[:limit] + "…"


def _render_models(models: Any) -> dict[str, Any]:
    """The step pane's model fields: what the step runs on and what its picker offers.

    ``model`` and ``effort`` are None until Kiro Agent reports them;
    ``defaultEffort`` is the level the current model uses when none is picked.
    """
    if not isinstance(models, StepModels):
        return {
            "model": None,
            "effort": None,
            "defaultEffort": None,
            "modelOptions": [],
            "effortOptions": [],
        }
    current = models.option(models.model)
    return {
        "model": _clip(models.model, _MAX_LINE, line=True),
        "effort": _clip(models.effort, _MAX_LINE, line=True),
        "defaultEffort": _clip(current.default_effort, _MAX_LINE, line=True) if current else None,
        "modelOptions": [
            {
                "id": _clip(option.id, _MAX_LINE, line=True),
                "name": _clip(option.name, _MAX_LINE, line=True),
                "description": _clip(option.description, _MAX_DESCRIPTION, line=True),
                "rateMultiplier": option.rate_multiplier,
            }
            for option in models.options
        ],
        "effortOptions": [_clip(level, _MAX_LINE, line=True) for level in models.efforts],
    }


def render(
    snapshot: Mapping[str, Any] | None, workflow_id: str, node_id: str, session_id: str
) -> dict[str, Any]:
    """The step pane's transcript from a :meth:`StepTranscripts.snapshot`. Off the loop.

    An absent snapshot (no frame of the step reached this gateway and none could
    be replayed) is an empty transcript marked ``truncated``.
    """
    held = snapshot or {"entries": [], "running": False, "truncated": True}
    entries: list[dict[str, Any]] = []
    for raw in held.get("entries") or ():
        kind = raw.get("kind")
        base = {
            "kind": kind,
            "id": raw.get("id"),
            "ts": _clip(raw.get("ts"), _MAX_LINE, line=True),
        }
        if kind == "user":
            text = _clip(raw.get("_text"), MAX_TEXT_CHARS)
            if text:
                entries.append({**base, "text": text})
        elif kind == "assistant":
            text = _clip(raw.get("_text"), MAX_TEXT_CHARS)
            if text:
                entries.append({**base, "text": text, "reasoning": bool(raw.get("reasoning"))})
        elif kind == "tool":
            name = _clip(raw.get("name"), _MAX_LINE, line=True) or "tool"
            entries.append(
                {
                    **base,
                    "toolCallId": _clip(raw.get("toolCallId"), _MAX_ID, line=True),
                    "name": name,
                    "title": _clip(raw.get("title"), _MAX_LINE, line=True) or name,
                    "toolKind": _clip(raw.get("toolKind"), _MAX_LINE, line=True),
                    "status": _clip(raw.get("status"), _MAX_LINE, line=True) or "running",
                    "input": _clip(raw.get("_input"), MAX_TOOL_INPUT_CHARS),
                    "output": _clip(raw.get("_output"), MAX_TOOL_OUTPUT_CHARS),
                }
            )
    credits = held.get("credits")
    return {
        "workflowId": workflow_id,
        "nodeId": node_id,
        "sessionId": session_id,
        "title": None,
        "agent": None,
        **_render_models(held.get("models")),
        "status": "running" if held.get("running") else "idle",
        "credits": round(credits, 4) if isinstance(credits, float) else None,
        "startedAt": _clip(held.get("startedAt"), _MAX_LINE, line=True),
        "updatedAt": _clip(held.get("updatedAt"), _MAX_LINE, line=True),
        "entries": entries,
        "truncated": bool(held.get("truncated")),
    }


__all__ = [
    "MAX_EARLY_MODELS",
    "MAX_EFFORT_LEVELS",
    "MAX_ENTRIES",
    "MAX_MODEL_OPTIONS",
    "MAX_SESSIONS",
    "MAX_SESSION_CHARS",
    "SEND_MESSAGE_TITLE",
    "ModelOption",
    "StepModels",
    "StepTranscripts",
    "parse_models",
    "render",
]
