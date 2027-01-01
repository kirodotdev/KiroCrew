"""Approval cards whose turn went on without the answer.

A chat's turn waits :func:`foreground_secs` for its approval card. With no answer by
then, the call is declined for now, the agent is told the card is still open and goes on
with other work, and the card stays answerable: its future, its row and every surface
that can answer it are the ones it was drawn with. This module holds what outlives the
turn's wait, on the slot and in memory only:

* the open cards (``_ChatSlot._deferred_approvals``), by request id;
* the answers that came later (``_ChatSlot._late_answers``), by the call they are for.

An answer is for one call. It is keyed by whose turn asked (``approval_opener``) and by
what that call would run (:func:`call_key`), it is used once, by the same call made again
in the same chat, and that call passes every gate again before the answer counts. Nothing
here approves a call no person or mode answered for, and a gateway restart drops both, so
the call then draws a new card. What the agent is told of a card that closed with no yes is
``approval_news``' to say.

``chat_turn/approval_defer.py`` owns the flow; spec:
``docs/system-specs/modules/learn-cron-dashboard.md`` (Approval prompts).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew import browser_host_trust, platform_compat
from kiro_crew.agent_sdk import harness_id_tool_name
from kiro_crew.agent_sdk.backend_identity import is_claude_backend_name
from kiro_crew.agent_sdk.capabilities import capabilities_of
from kiro_crew.agent_sdk.tool_input import is_tool_purpose_key
from kiro_crew.config import KiroCrewConfig
from kiro_crew.constants import TOOL_APPROVAL_TIMEOUT
from kiro_crew.dashboard.approval_opener import OpenerMarks, opened_key, opener_in, opener_of
from kiro_crew.dashboard.deny_override import call_is_agents_own
from kiro_crew.dashboard.state import (
    APPROVAL_ANSWERED_RECOVERY_PREFIX,
    _mark_permission_resolved,
    parse_cls_meta,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.platform.governance import CU_MCP_SERVER
from kiro_crew.trust_patterns import extract_bash_command

logger = logging.getLogger(__name__)

#: How long a turn waits for a card before it goes on without the answer, while
#: ``agent.tool_approval_timeout_secs`` holds its default. A window the owner chose is
#: waited in full.
APPROVAL_FOREGROUND_SECS = 30.0

#: How long the note that carries a card outside the dashboard can answer it, when the
#: card outlives its turn's wait.
CARD_NOTE_TTL_SECS = 86400.0

#: How long a late answer waits for its call to be made again.
LATE_ANSWER_TTL_SECS = 3600.0

#: How many late answers one chat keeps. Past it the oldest goes, and its call asks again.
LATE_ANSWERS_MAX = 64

#: The most of a call's own text the prompt about its answer repeats.
ANSWER_INPUT_MAX = 2000

#: Shell arguments that only describe the command. The model words them anew each time
#: it makes the call, and they change nothing about what runs.
_DESCRIPTIVE_SHELL_ARGS = frozenset({"description", "explanation", "purpose", "reason", "summary"})


@dataclass(eq=False)
class DeferredApproval:
    """One open card whose turn went on."""

    request_id: str
    future: "asyncio.Future[str]"
    key: str
    row: dict[str, Any]
    #: What closing it needs (``chat_turn/approval_close._OpenApproval``).
    card: Any
    #: The late answers this card's own may join. They are the slot's unless the work ended
    #: after the card was answered (:func:`drop_late_answers`).
    answers: dict[str, LateAnswer]
    #: Writes how the card ended to the security event log, which has its call as declined
    #: for now (``approval_defer._decision_log``).
    log: Callable[..., None]
    #: The calls the agent made together with this one (``_ChatTurn._tool_group``).
    group: object
    #: Nothing can answer this card any more (:func:`retire`).
    retired: bool = False
    #: The yeses, by key, this same call already had: a backend can ask more than once for
    #: one call (the command, then its folder). The call did not run, so they are not used.
    earlier: list[tuple[str, LateAnswer]] = field(default_factory=list)
    #: What the turn that passes the answer on opens with: the asking turn's own marks.
    asked_by: OpenerMarks = OpenerMarks()
    #: How the agent is told which call this is (``approval_defer._named_call``).
    named: str = ""
    #: The turn that asked (``_ChatTurn``).
    turn: Any = None
    #: The files the call creates: not there when the card was drawn (:func:`files_it_creates`).
    creates: list[str] = field(default_factory=list)
    #: The card said that Kiro Agent flagged the call (:func:`_covers`).
    flagged: bool = False

    @property
    def saves_nothing(self) -> bool:
        """The asking turn saves nothing to memory: nor does one about its card."""
        return getattr(self.turn, "_saves_nothing", False) is True


@dataclass(eq=False)
class LateAnswer:
    """What a card was answered with after its turn went on, for one call."""

    outcome: str
    #: Whether the call may run. A rejection answers no later request: the person may ask
    #: for the call again, so it then draws a card.
    allowed: bool
    #: The ``resolved`` value the card's row took: the call made again is audited the same.
    resolved: str
    #: Turning a mode on was the answer, or a yes for the session on another card, which
    #: counts only under Trust. While that holds it approves the call made again by itself,
    #: so once it is over nothing of it is left here either.
    by_mode: bool
    session_yes: bool
    reason: str
    expires_at: float
    #: What the person said yes to, for the prompt about a later question on the same call.
    title: str = ""
    #: Too old, or one too many, to answer its call (:func:`keep_late_answer`). The agent
    #: still hears that the person said yes; the call it then makes draws a card.
    dropped: bool = False
    #: What the agent is still to hear before it uses the yes: that a file was made where the
    #: call makes one. Only a turn that opens with it, and those after it, may use the yes
    #: (:func:`note_heard`). To any other the call counts as waiting while this is on its way.
    unheard: str = ""
    #: The part of :attr:`unheard` that is about the file, for :func:`take_warning`.
    warning: str = ""
    #: ``approval_defer._pass_on_answer`` has yet to hand :attr:`unheard` to a turn.
    passing: bool = False

    #: Asked when the yes is used (:func:`yes_holds_while`). ``None``: it holds till its hour.
    holds: YesHolds | None = None
    #: The card said that Kiro Agent flagged the call (:func:`_covers`).
    flagged: bool = False


@dataclass(frozen=True)
class YesHolds:
    """What a yes depends on until it is used, asked twice then."""

    #: Asked first, in a thread: it reads files, which another process may have changed.
    on_record: Callable[[], bool]
    #: Asked last, on the event loop: as things are now. Reads no file. Await nothing between
    #: it and the use of the yes.
    now: Callable[[], bool]


#: What the yes each of these cards' futures took holds on.
_HOLDS: "weakref.WeakKeyDictionary[Any, YesHolds]" = weakref.WeakKeyDictionary()


def yes_holds_while(future: Any, holds: YesHolds) -> None:
    """Record, right before *future* takes a yes, what a later use of it depends on: a
    credential that can be revoked between the answer and the call it approves."""
    _HOLDS[future] = holds


def holds_of(future: Any) -> YesHolds | None:
    return _HOLDS.get(future)


async def still_holds(holds: YesHolds | None) -> bool:
    """Whether the record lets a kept yes be used; ``False`` also when it cannot be read.
    Whoever uses the yes then asks :func:`holds_now`, with no await between."""
    if holds is None:
        return True
    try:
        return await asyncio.to_thread(holds.on_record)
    except Exception:
        logger.warning("A kept approval could not be checked, so it is not used", exc_info=True)
        return False


def holds_now(holds: YesHolds | None) -> bool:
    """Whether a kept yes may be used right now. Reads no file."""
    return holds is None or holds.now()


async def drop_lapsed_answer(slot: Any, key: str) -> None:
    """Remove the yes kept for *key* when what it holds on is gone: the call draws a card."""
    answer = slot._late_answers.get(key) if key else None
    if answer is None or not answer.allowed or await still_holds(answer.holds):
        return
    if slot._late_answers.get(key) is answer:
        del slot._late_answers[key]


#: The event fields a harness states a tool's name in. None is read off the model's text.
_TOOL_NAME_FIELDS = ("mcp_server_name", "tool_name", "harness_tool_id", "deepseek_tool_name")


def stop_holds(slot: Any) -> bool:
    """With the runtime fabric on, whether *slot* is being stopped: a card opened now would
    hold the cancel of that Stop."""
    return runtime_fabric_on() and slot._stopping


def foreground_secs(window: float) -> float:
    """How much of *window* a turn waits for a card that may outlive the wait."""
    try:
        configured = float(KiroCrewConfig.load().agent.tool_approval_timeout_secs)
    except Exception:
        logger.debug("approval-window config unavailable; using default", exc_info=True)
        configured = TOOL_APPROVAL_TIMEOUT
    if configured > 0 and configured != TOOL_APPROVAL_TIMEOUT:
        return window
    return min(window, APPROVAL_FOREGROUND_SECS)


def call_key(event: Any) -> str:
    """What names the call *event* asks for, or ``""`` when its tool or arguments are not known.

    Two calls share a key only when they would do the same: the tool, its server, its
    folder and every argument that is not a mere description. Kept in memory, never shown.
    The arguments count only when the harness stated them whole (``raw_params_trusted``):
    the text a card shows, and arguments the request alone carries, can be cut short.
    A call that may act on what a screen shows (:func:`_may_act_on_a_screen`) has none
    either, unless what it shows can be named: then that is part of the key
    (:func:`_page_acted_on`).
    """
    raw = getattr(event, "raw_tool_params", None)
    shown = getattr(event, "tool_input", "") or ""
    if not isinstance(raw, Mapping) or getattr(event, "raw_params_trusted", False) is not True:
        return ""
    page = ""
    if _may_act_on_a_screen(event, raw):
        page = _page_acted_on(event, raw)
        if not page:
            return ""
    raw = {name: value for name, value in raw.items() if not is_tool_purpose_key(name)}
    names = [str(getattr(event, field, "") or "") for field in _TOOL_NAME_FIELDS]
    is_shell = bool(getattr(event, "is_shell", False))
    if not is_shell and not any(names[1:]):
        # Some harnesses name no tool on a request: two of them would look the same here.
        return ""
    if is_shell:
        raw = {name: value for name, value in raw.items() if name not in _DESCRIPTIVE_SHELL_ARGS}
        shown = extract_bash_command(shown) or shown
    else:
        shown = _without_purpose(shown)
    try:
        named = json.dumps(
            [
                names,
                getattr(event, "tool_kind", "") or "",
                is_shell,
                str(getattr(event, "session_cwd", "") or ""),
                raw,
                shown,
                page,
            ],
            sort_keys=True,
        )
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(named.encode("utf-8", "surrogatepass")).hexdigest()


def agents_call_key(event: Any, client: Any) -> str:
    """:func:`call_key` for a call of *client*'s own agent, or ``""``.

    A sub-agent's call inside *client*'s session has none, nor has one from an engine that
    does not mark those: its answer would go to the wrong agent.
    """
    if not call_is_agents_own(event):
        return ""
    if getattr(event, "is_shell", False) and is_claude_backend_name(
        capabilities_of(client).backend
    ):
        # Its shell stays in the folder the last command moved to, which no request names:
        # the same command made again can run in another folder than the card's.
        return ""
    return call_key(event)


def call_text(event: Any, title: str, shown: str, redact: Callable[[str], str]) -> str:
    """How the agent is told which call an answer is for: its *title*, then its input as
    the card has it (*shown*), both redacted.

    The card of an AWS access call shows the account and role the host found, which are the
    person's to read, so that call is named by the arguments the agent gave, by *redact*.
    A title past :data:`ANSWER_INPUT_MAX` is cut and says so; an input past it is left out.
    """
    from kiro_crew.aws_vend import state as aws_state

    if aws_state.is_access_call(event):
        shown = redact(json.dumps(aws_state.call_arguments(event) or {}, ensure_ascii=False))
    left_out = len(title) - ANSWER_INPUT_MAX
    if left_out > 0:
        title = f"{title[:ANSWER_INPUT_MAX]}… [+{left_out} characters not shown]"
    if not shown or shown == title or len(shown) > ANSWER_INPUT_MAX:
        return title
    return f"{title}\n{shown}"


#: The most new files one card keeps the paths of. Each path is bounded too (``_anchored``).
_CREATES_MAX = 20
_MORE_FILES = "(the call names more files, which were not looked at)"


def files_it_creates(event: Any, client: Any) -> list[str]:
    """The files the write *event* asks for names and that are not there now, for a card to be
    drawn: at most :data:`_CREATES_MAX`, then :data:`_MORE_FILES`. Reads the disk. A shell
    command and an MCP tool name none: what they write is not known. Each path is kept as the
    call spells it, since a link in it can lead to another folder later."""
    # circular: the runner imports this module
    from kiro_crew.dashboard.chat_runner import _client_cwd, _named_write_paths

    server = str(getattr(event, "mcp_server_name", "") or "")
    raw = getattr(event, "raw_tool_params", None)
    if server or not isinstance(raw, dict):
        return []
    creates: list[str] = []
    for path in _named_write_paths(raw, _client_cwd(client)):
        if _is_there(path) is not False:
            continue
        if len(creates) == _CREATES_MAX:
            return [*creates, _MORE_FILES]
        creates.append(path)
    return creates


def look_for_new_files(event: Any, client: Any) -> list[str]:
    """:func:`files_it_creates` for a card, filled in once the look has ended. The card, its
    window and an answer wait for none of it: a slow disk or a dead share holds nothing back.
    Empty until then and after a look that failed, so a yes says nothing of such files."""
    creates: list[str] = []

    def looked(look: asyncio.Task[list[str]]) -> None:
        if look.cancelled():
            return
        if error := look.exception():
            logger.debug("Could not look for the files a call creates", exc_info=error)
        else:
            creates.extend(look.result())

    asyncio.ensure_future(asyncio.to_thread(files_it_creates, event, client)).add_done_callback(
        looked
    )
    return creates


def _is_there(path: str) -> bool | None:
    """Whether *path* leads to something now. ``None`` when the file gate does not admit it:
    then it is not looked at, so a network share is not touched unasked."""
    # circular: the runner imports this module
    from kiro_crew.dashboard import chat_runner

    admitted = chat_runner.validate_file_path(chat_runner._share_as_drive(path))
    return os.path.lexists(admitted) if admitted else None


def files_made_since(creates: list[str]) -> list[str]:
    """Those of *creates* that are there by now, and :data:`_MORE_FILES` when some were not
    looked at, as the agent is told. Reads the disk."""
    return [path for path in creates if path == _MORE_FILES or _is_there(path)]


def made_meanwhile(files: list[str]) -> str:
    """What an approval adds when the call would write into *files*, made after the person saw
    a card for new ones. Their yes stays: it counts if they still want the call."""
    if not files:
        return ""
    if files == [_MORE_FILES]:
        return (
            "\n\nRead this first. The call makes more new files than Kiro Crew looked at again "
            "since the person saw the card. Before you make it, look whether one of them is "
            "there now. If one is and you did not make it yourself, do not make the call and "
            "do not change that file in any other way. Tell the person, and ask whether to go "
            "on. Make the same call only if they say yes."
        )
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    shown = redact_credentials(redact_exfiltration_urls("\n".join(files))[0])[0]
    return (
        "\n\nRead this first. The card was for a new file, and since the person saw it a file "
        f"was made at:\n{shown}\nThe call would change what is in it, and the person may not "
        "know. Unless you made that file yourself, do not make the call now and do not change "
        "the file in any other way. Tell the person that the file is there now, and ask "
        "whether to go on. Make the same call only if they say yes."
    )


def answer_text(
    named: str,
    allowed: bool,
    *,
    written: str = "",
    expired: bool = False,
    host_cause: str = "",
    by_person: bool = True,
    made: list[str] | None = None,
) -> str:
    """What the agent is told about the answer to the call *named*. *written* is what the
    person typed with a no, redacted; *expired* says nobody answered, *host_cause* why
    Kiro Crew itself said no (a ``DENY_CAUSE_*``). *by_person* is False
    for a yes to something else that allows the call too, such as a mode turned on. *made*
    names the files the call would create that were made since (:func:`files_made_since`)."""
    if allowed:
        said = (
            "The person approved the call that was waiting for approval:"
            if by_person
            else "The call that was waiting for approval is allowed now:"
        )
        return (
            f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\n"
            f"{said}\n{named}\n\n"
            "The waiting call itself did not run. Do one of three things. If nothing it does "
            "is left to do, do not run it again. If you already did one of its steps in "
            "another call and that step must not run twice, make one call for only the steps "
            "that are left. In every other case make the same call now, with exactly the same "
            "arguments: a changed call can need a new approval. Then finish the work that "
            "waited for it." + made_meanwhile(made or [])
        )
    if host_cause:
        from kiro_crew.deny_notice import host_decline_why, host_reject_reason

        said = host_reject_reason(host_decline_why(host_cause), cause=host_cause)
        return (
            f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\n"
            f"The call that was waiting for approval was refused:\n{named}\n\n{said}\n\n"
            "It did not run. Finish what you can without it, and name this step in your answer."
        )
    if expired:
        return (
            f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\n"
            f"Nobody answered the call that was waiting for approval:\n{named}\n\n"
            "Its card is closed and it did not run. Do not make it again. Finish what you "
            "can without it, and name this step in your answer."
        )
    why = f"\nThey wrote: {written}\n" if written else " "
    return (
        f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\n"
        f"The person rejected the call that was waiting for approval:\n{named}\n\n"
        f"It did not run.{why}Do not make it again."
    )


def _mcp_calls(event: Any, raw: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The ``(server, tool)`` of *event*, once for each place that names an MCP tool.

    A harness names it in its own fields, apart or as one word (``mcp__server__tool``,
    ``server__tool``, ``@server/tool``), and a call envelope in its arguments. A half that
    is missing is ``""``. Empty for a tool of the harness itself.
    """
    server = str(getattr(event, "mcp_server_name", "") or "")
    calls = [(server, str(getattr(event, "tool_name", "") or ""))] if server else []
    for field_name in _TOOL_NAME_FIELDS[1:]:
        name = str(getattr(event, field_name, "") or "")
        for word in (harness_id_tool_name(name) or name).split("|"):
            if word.startswith("@"):
                named, _, tool = word[1:].partition("/")
            elif "__" in word:
                named, _, tool = word.removeprefix("mcp__").partition("__")
            elif word.startswith("mcp_") and not server:
                named = tool = ""  # KAS's one word for both: where the server ends is not told
            else:
                continue
            calls.append((named, tool))
    if "server" in raw and "tool" in raw:
        calls.append((str(raw["server"] or "").removeprefix("@"), str(raw["tool"] or "")))
    inner = str(raw.get("tool_id") or "")
    if "::" in inner or ("tool_id" in raw and "arguments" in raw):
        named, _, tool = inner.removeprefix("tool::").rpartition("::")
        calls.append((named, tool))
    return calls


def _may_act_on_a_screen(event: Any, raw: Mapping[str, Any]) -> bool:
    """Whether *event* may act on what a page or the desktop shows at that moment.

    The agent goes on while a card is open and can open another page. The same click on
    ``e5`` then presses something the person never saw, and the page's address would not
    tell a page that changed in place. So every desktop control call counts, and every
    ``browser`` call but one that opens the page it names. What the tool of a server that
    is not Kiro Crew's own acts on is not known here, and some drive a browser too, so
    each of those counts. A wrong match costs a card at most, never a wrong call.
    """
    calls = _mcp_calls(event, raw)
    if any(server not in KIROCREW_BIN_MCP_SERVERS or not tool for server, tool in calls):
        return True
    if any(server == CU_MCP_SERVER for server, _ in calls):
        return True
    if (browser_host_trust.BROWSER_SERVER, browser_host_trust.BROWSER_TOOL) not in calls:
        return False
    call = browser_host_trust.browser_call(raw)
    return call is None or not browser_host_trust.opens_page(*call)


#: The ``browser`` operations that act on the element their ``ref`` names, and the
#: arguments with which they act on something else too: a point, or, for the keys a
#: ``type`` sends after its text, whatever has the focus by then.
_REF_OPS = frozenset({"click", "select_option", "type", "paste"})
_NOT_AT_THE_REF = frozenset({"x", "y", "steps", "submit"})


def _page_acted_on(event: Any, raw: Mapping[str, Any]) -> str:
    """What names the element a call of Kiro Crew's own ``browser`` acts on, else ``""``.

    That is an operation whose one target is its ``ref``, and the page as it was not used
    since (``LiveHub.page_mark``): a ref belongs to one element of one document. A point,
    the focused control and the page's own history name nothing, so a call that also acts
    on one of those has no name.
    """
    own = (browser_host_trust.BROWSER_SERVER, browser_host_trust.BROWSER_TOOL)
    if any(call != own for call in _mcp_calls(event, raw)):
        return ""
    call = browser_host_trust.browser_call(raw)
    if call is None or call[0] not in _REF_OPS or not call[1].get("ref"):
        return ""
    if not call[1].keys().isdisjoint(_NOT_AT_THE_REF):
        return ""
    return browser_host_trust.page_mark(str(getattr(event, "asking_session", "") or ""))


def _without_purpose(shown: str) -> str:
    """A call's shown arguments less the purpose line; text that is no JSON object as it is."""
    try:
        parsed = json.loads(shown)
    except ValueError:
        return shown
    if not isinstance(parsed, dict):
        return shown
    kept = {name: value for name, value in parsed.items() if not is_tool_purpose_key(name)}
    return json.dumps(kept, sort_keys=True)


def outlives_wait(slot: Any, turn: Any, event: Any, key: str = "") -> bool:
    """Whether *turn* may leave *event*'s card open, or use a yes kept for the call, now.

    Asked again after every wait, with the *key* made before it: a message of another
    authority sent into the running turn takes this from it, and the turn must still be
    the opener the key names.

    Only the chat agent's own call, as the engine marks it (an engine that does not mark a
    sub-agent's call gets no key: the answer would go to the wrong agent), on a turn whose
    authority can be named (``approval_opener.opener_of``, which the key starts with). Not
    in the chat of one API request, which is gone once its turn returned.
    """
    if not call_is_agents_own(event) or getattr(slot, "_dashboard_card_exempt", False) is True:
        return False
    opener = opener_of(slot, turn)
    return opener is not None and (not key or opener == opener_in(key))


def deferral_key(slot: Any, turn: Any, event: Any, rule: str = "") -> str:
    """The key *event*'s card may outlive its turn's wait under, or ``""`` when it may not.

    A call :func:`outlives_wait` refuses has none, nor has one :func:`call_key` cannot name.

    *rule* is the deny rule the card asks to pass, when it asks for that: a command can
    break two, and a yes to one is no answer to the other's card. A harness can also ask
    twice about one call under the same tool and arguments (two paths it names): nothing
    tells the second question from the first, so its card has no key.
    """
    if not outlives_wait(slot, turn, event):
        return ""
    call = agents_call_key(event, getattr(turn, "client", None))
    key = opened_key(opener_of(slot, turn) or "", call)
    if key and rule:
        key = f"{key}:{rule}"
    yeses = getattr(turn, "_call_yeses", None)
    had = yeses.get(getattr(event, "tool_call_id", "") or "", ()) if yeses else ()
    return "" if any(key == kept for kept, _ in had) else key


def says_flagged(meta: Mapping[str, Any]) -> bool:
    """Whether the card of *meta* said that the call is flagged (``person_ask.flag_card_mark``)."""
    return meta.get("safety_flagged") == "1"


def _covers(card: DeferredApproval | LateAnswer, flagged: bool) -> bool:
    """Whether the call, *flagged* by Kiro Agent's safety check or not, is *card*'s to answer.

    A yes counts for no more than its card said: a flagged call takes only one given on a
    flagged card. An unflagged one takes that too: the turn that passes a yes on is none that
    Approve for me judges, so the same call comes unflagged there.
    """
    return card.flagged or not flagged


def _asked_with(entry: DeferredApproval, key: str) -> DeferredApproval | LateAnswer | None:
    """What *entry* holds for the call *key* names: the card itself, or a yes it carries for an
    earlier question of the same call. ``None`` when it is about another call."""
    if entry.key == key:
        return entry
    return next((yes for had, yes in entry.earlier if had == key), None)


def is_waiting(slot: Any, key: str, *, flagged: bool = False) -> bool:
    """Whether the call *key* names already has a card its turn went on from, one that can
    answer it (:func:`_covers`).

    A card just approved counts until its yes is kept for the call: closing it can wait on
    Slack, and the call made again meanwhile would find neither. So does one whose yes the
    agent may not use yet (:attr:`LateAnswer.unheard`).
    """
    kept = getattr(slot, "_late_answers", {}).get(key) if key else None
    if kept and kept.unheard and _covers(kept, flagged) and _is_on_its_way(slot, kept):
        return True
    return bool(key) and any(
        (held := _asked_with(entry, key)) is not None
        and _covers(held, flagged)
        and (not entry.future.done() or _yes_on_its_way(slot, entry))
        for entry in getattr(slot, "_deferred_approvals", {}).values()
    )


def _same_call(key: str, other: str) -> bool:
    """Whether both keys name one call, whatever deny rule either goes on to name: the person
    can turn a rule off while its card is open."""
    return bool(key) and key.partition(":")[0] == other.partition(":")[0]


def _keys_of_call(entry: DeferredApproval, key: str) -> list[str]:
    """The keys *entry* holds for the call *key* names (:func:`_same_call`)."""
    return [had for had in (entry.key, *(k for k, _ in entry.earlier)) if _same_call(key, had)]


def flagged_card_open(slot: Any, key: str) -> bool:
    """Whether a card that said that the call *key* names is flagged is still to be answered."""
    return any(
        is_waiting(slot, had, flagged=True)
        for entry in getattr(slot, "_deferred_approvals", {}).values()
        for had in _keys_of_call(entry, key)
    )


def _is_on_its_way(slot: Any, kept: LateAnswer) -> bool:
    """Whether the agent is still to be handed what *kept* has unheard, in time to use it."""
    if platform_compat.deadline_now() >= kept.expires_at:
        return False
    return kept.passing or any(kept.unheard in entry["content"] for entry in slot._queue)


def _yes_on_its_way(slot: Any, entry: DeferredApproval) -> bool:
    """Whether *entry*, already answered, still has a yes to keep for its call."""
    return (
        entry.answers is slot._late_answers
        and not entry.future.cancelled()
        and entry.future.result() not in ("rejected", "rejected_once")
    )


def is_deferred(slot: Any, request_id: str, future: Any) -> bool:
    """Whether *future* is an open card's whose turn went on, so no turn waits on it."""
    entries = getattr(slot, "_deferred_approvals", None)
    entry = entries.get(request_id) if isinstance(entries, dict) else None
    return entry is not None and entry.future is future


def work_waits_on_card(slot: Any) -> bool:
    """Whether work of *slot*'s chat goes on once a person answers an open card, or once an
    answer already given reaches the agent. A yes the agent was told of and has not used
    does not count: it may never use it."""
    return bool(slot._deferred_approvals or slot._card_answers_out)


def has_open_card(slot: Any) -> bool:
    """Whether a card that *slot*'s turn went on from still waits for its answer."""
    return any(not entry.future.done() for entry in slot._deferred_approvals.values())


def let_go(slot: Any, entry: DeferredApproval) -> None:
    """*entry*'s card is closed: it is no open one any more, and the chat counts one that got a
    no or was closed with no answer (``_cards_refused``), for who looks only now and then."""
    if slot._deferred_approvals.get(entry.request_id) is entry:
        del slot._deferred_approvals[entry.request_id]
    mark = (parse_cls_meta(entry.row.get("cls") or "") or {}).get("resolved")
    slot._cards_refused += mark in ("rejected", "rejected_once", "stale")


def retire(slot: Any, request_id: str) -> None:
    """Settle the open card *request_id* names, unanswered, and close it on every surface.

    For a card nothing can answer any more: a new request is about to take its id (a
    backend numbers requests per connection, so a chat whose session came back can ask
    under an id an open card still holds), or :func:`retire_cards_outside`.
    """
    # Imported here: the gateway's boot path loads this module, and the crew log is optional.
    from kiro_crew.crew_log import emit as crew_log_emit

    entry = slot._deferred_approvals.pop(request_id, None)
    if entry is None or entry.future.done():
        return
    entry.retired = True
    # Logged now, not when the waiter wakes: the request that takes the id is logged first
    # by then, and this decision would be read as its answer.
    crew_log_emit.on_approval_decided(
        entry.card.crew_log_session,
        entry.card.crew_log_turn,
        approval_id=request_id,
        decision="rejected",
        by="host",
    )
    entry.card.log_closed = True
    entry.log(outcome="rejected", metadata={"reason": "card_retired", "by": "host"})
    _mark_permission_resolved([entry.row], request_id, "stale", only_if_pending=True)
    entry.future.set_result("rejected")


def retire_cards_outside(slot: Any, kept: Iterable[dict[str, Any]]) -> None:
    """Retire each open card whose row is not one of the *kept* rows."""
    kept_ids = {id(row) for row in kept}
    for request_id, entry in list(slot._deferred_approvals.items()):
        if id(entry.row) not in kept_ids:
            retire(slot, request_id)


def retire_cut_cards(slot: Any, kept: Iterable[dict[str, Any]]) -> None:
    """The chat goes back to *kept* rows: retire each open card outside them.

    The work those cards were for is gone from the conversation, and so is every late
    answer. The same call made again in the new turn draws a card of its own.
    """
    retire_cards_outside(slot, kept)
    drop_late_answers(slot)


def open_card_rows(slot: Any) -> list[dict[str, Any]]:
    """The open cards' rows, which outlive the transcript window they were written to."""
    entries = getattr(slot, "_deferred_approvals", None)
    return [entry.row for entry in entries.values()] if isinstance(entries, dict) else []


def first_open_row(slot: Any, end: int) -> int:
    """The index of the first of *slot*'s oldest *end* rows that is an open card's, else *end*."""
    open_ids = {id(row) for row in open_card_rows(slot)}
    return next((at for at, row in enumerate(slot.messages[:end]) if id(row) in open_ids), end)


def turn_waits_on_approval(slot: Any) -> bool:
    """Whether *slot*'s running turn is parked on an approval card.

    An open card is not proof of that: a turn that went on leaves its card open.
    """
    return any(
        not future.done() and not is_deferred(slot, request_id, future)
        for request_id, future in slot._approval_futures.items()
    )


def late_answer_deadline() -> float:
    """When an answer given now stops counting: its hour goes on while the host sleeps."""
    return platform_compat.deadline_now() + LATE_ANSWER_TTL_SECS


def keep_late_answer(slot: Any, key: str, answer: LateAnswer) -> None:
    """Keep *answer* for the next call named *key*, and drop those whose hour is over."""
    now = platform_compat.deadline_now()
    # What the person said yes to is told from the card, never from here.
    answer.title = ""
    answers = slot._late_answers
    answers.pop(key, None)
    for kept in [kept for kept, had in answers.items() if had.expires_at <= now]:
        answers.pop(kept).dropped = True
    answers[key] = answer
    while len(answers) > LATE_ANSWERS_MAX:
        answers.pop(next(iter(answers))).dropped = True
        logger.warning(
            "[%s] More than %d late approvals: the oldest is dropped", slot.key, LATE_ANSWERS_MAX
        )


def note_heard(slot: Any, message: str) -> None:
    """The agent of *slot* read *message*: a yes it tells of may be used from now on."""
    for answer in slot._late_answers.values():
        if answer.unheard and answer.unheard in message:
            answer.unheard = ""


def late_answer_waits(slot: Any, key: str, answer: LateAnswer) -> bool:
    """Whether *answer* is still unused, and no Stop dropped it."""
    return slot._late_answers.get(key) is answer


def take_warning(slot: Any, key: str, *, flagged: bool = False) -> str:
    """What the agent of *slot* never heard about the yes kept for the call *key* names, and
    cannot hear any more: its turn was cancelled in the queue, or ended before the model read
    it. The call is declined with it, once and with no card. From then on the yes counts as
    told. ``""`` when there is nothing to say, or the yes would answer nothing anyway."""
    kept = slot._late_answers.get(key) if key else None
    if kept is None or not kept.unheard or not kept.allowed or kept.by_mode:
        return ""
    if not _covers(kept, flagged):
        return ""
    if platform_compat.deadline_now() >= kept.expires_at or not holds_now(kept.holds):
        return ""
    kept.unheard = ""
    return kept.warning


def take_late_answer(slot: Any, key: str, *, flagged: bool = False) -> LateAnswer | None:
    """The approval kept for the call *key* names, removed; ``None`` when no person's is in
    time, or what it holds on is gone (:func:`holds_now`). Await nothing before using it.
    One the agent is still to hear something about answers nothing (:func:`take_warning`),
    nor does one given on a card that did not say the call is *flagged* (:func:`_covers`)."""
    answer = slot._late_answers.get(key) if key else None
    if answer is None or not answer.allowed:
        return None
    del slot._late_answers[key]
    in_time = platform_compat.deadline_now() < answer.expires_at
    if answer.unheard or not _covers(answer, flagged):
        return None
    return answer if in_time and not answer.by_mode and holds_now(answer.holds) else None


async def flagged_card_waits(turn: Any, event: Any) -> bool:
    """Whether the person is still to answer a card that said *event*'s call is flagged.

    The same call can come again unflagged, where a rule of the person's could say yes to it
    meanwhile, or Approve for me could pass the deny rule that the card asks about. Neither
    does. Trust or YOLO does: turned on, it answers the open card too.
    """
    if turn._grant or not getattr(turn.slot, "_deferred_approvals", None):
        return False
    from kiro_crew.dashboard import approval_opener

    await approval_opener.ready_opener(turn)
    return flagged_card_open(turn.slot, deferral_key(turn.slot, turn, event))


def close_replaced_card(slot: Any, key: str) -> None:
    """The call *key* names comes flagged, and its card is about to be drawn: close the open
    card of the same call that did not say so (:func:`flagged_card_open` found no other), and
    drop what is left of an earlier yes to it.

    So a call has one open card, and the answer on that one is the person's last word.
    """
    for had in [had for had in slot._late_answers if _same_call(key, had)]:
        del slot._late_answers[had]
    for entry in list(slot._deferred_approvals.values()):
        if _keys_of_call(entry, key):
            # One just answered is past closing: its answer joins nothing.
            entry.answers = {}
            retire(slot, entry.request_id)


def note_call_approved(slot: Any, event: Any, opener: str | None = "") -> None:
    """Drop what is left of *event*'s earlier ask: the call is approved now, by any route.

    A mode turned on, a pattern saved or a yes for the session approves the call made
    again before it reaches the card's path. A leftover answer, or an open card answered
    after that, would have the agent told to make the call a second time. A sub-agent's
    call is not the chat's own: it uses up nothing here. Only what *opener*
    asked for goes, the turn the call is made in (``approval_opener.opener_it_had``): the
    card of another opener's turn is about its own call, and stays.
    """
    if opener is None or not call_is_agents_own(event):
        return
    answers = getattr(slot, "_late_answers", None)
    entries = getattr(slot, "_deferred_approvals", None)
    if not answers and not entries:
        return
    key = call_key(event)
    if not key:
        return
    named = opened_key(opener, key)
    if isinstance(answers, dict):
        for kept in [kept for kept in answers if kept.partition(":")[0] == named]:
            del answers[kept]
    if isinstance(entries, dict):
        for request_id in [
            rid for rid, entry in entries.items() if entry.key.partition(":")[0] == named
        ]:
            # One just answered is past closing: its answer joins nothing.
            entries[request_id].answers = {}
            retire(slot, request_id)


def drop_late_answers(slot: Any) -> None:
    """Forget every late answer: the work they were given for has ended.

    The dict is replaced, not emptied. A card already answered keeps the old one, so its
    answer, still on its way here, is dropped too (``approval_defer._finish_deferred``); a
    card that is still open moves to the new one.
    """
    if not isinstance(getattr(slot, "_late_answers", None), dict):
        return
    slot._late_answers = {}
    for entry in getattr(slot, "_deferred_approvals", {}).values():
        if not entry.future.done():
            entry.answers = slot._late_answers
