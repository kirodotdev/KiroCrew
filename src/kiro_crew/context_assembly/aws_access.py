"""The ``[AWS ACCESS]`` note: what works for AWS in a chat, said before the first command.

The common AWS failure is not a refusal. The agent runs ``aws``, is told there are
no credentials or that a profile could not be found, and stops or reaches for a
profile flag. Advice that rides only a refusal never shows then. This note says
what is true on the turn's own context rail, in the sentences the refusal advice
uses (:mod:`kiro_crew.deny_guidance`).

Rules the note is held to:

* **Once per context window.** A fresh conversation and the first turn after a
  compaction get it; later turns do not.
* **Told only when sent.** A session counts as told once a turn's settle reports
  that the turn landed (:func:`settle`, called from ``delivery_records``). Until
  then every build carries the note, so a caller that never settles its turns
  sends it on each of them.
* **Not for an agent that mounts no tool** (``agent_files.TOOL_LESS_AGENT_NAMES``) **or
  a minimal-context turn.** A session no person reads
  (a sub-agent's, a workflow step's: ``sections.no_person_reads``) gets
  :func:`subagent_line` instead, on the same rail, on the first message of a fresh
  session only: nothing re-injects its context, so it keeps no record.
* **A Bot's own chat and a dispatch-only conductor get their own line**
  (``agent_files.DISPATCH_ONLY_CONDUCTORS``): their workers do AWS work.
* **A chat gets the first steps** (:func:`chat_note`): run ``aws`` plainly, guess no
  profile; where the owner's AWS files are visible, refresh with the owner's own
  credential command; otherwise do not retry, and call Kiro Crew's access tool
  (``aws_vend``) once. What hides them is said by that tool's
  refusal (``mcp_tools.aws_access``), when it explains something.
* **An agent without that tool keeps the whole note** (:func:`note_text`): no refusal
  will explain it there. Any doubt counts as without (:func:`_has_access_tool`).
* **Nothing from the session.** No code that builds a prompt is handed the tier a
  session was spawned under, so the whole note names every tier, and no value from a
  session or from configuration is put into the text.
* **An AWS project's sign-in is handed to the owner.** ``aws login`` can ask for a
  code, so the note says to hand the command over as a run-it-yourself block and
  never to ask for the code in a chat.

Builder state read and written: ``_aws_access_told`` and ``_aws_access_lock``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew.context_assembly import agent_spec as _agent_spec
from kiro_crew.context_assembly import sections as _sections

if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder

logger = logging.getLogger("kiro_crew.context")

#: The opener every note starts with (``context_blocks`` books it as ``aws_access``).
AWS_ACCESS_HEADER = "[AWS ACCESS]"

#: Sessions whose record is kept. In memory, oldest evicted: a session past the
#: bound is told once more.
_TOLD_SESSIONS = 512

#: Added when the owner bound at least one folder (``aws.project_profiles``). It
#: does not say that this chat's folder is bound: the binding is resolved where
#: the session is allocated, not here.
_BOUND_LINE = (
    " A folder the owner bound with `aws.project_profiles` starts its chat with "
    "`AWS_PROFILE` set to a profile name. That is a name, not a credential: where "
    "the owner's AWS files are hidden, `aws` says the profile could not be found."
)

#: Kiro Crew's access tool and the server that mounts it.
_ACCESS_SERVER = "kirocrew-core"
_ACCESS_TOOL = "aws_access"

_CHAT_OPENING = (
    f"{AWS_ACCESS_HEADER} What works for AWS in this chat. Run `aws` plainly first: "
    "it uses the owner's default setup."
)


def _failed_lookup() -> str:
    """What a reader that has the access tool does once ``aws`` found nothing.

    Where the owner's AWS files are visible it runs the owner's own credential
    command; only where they are hidden is Kiro Crew's access tool the route.
    """
    from kiro_crew import deny_guidance

    return (
        "finds no credentials or no profile, do not conclude the host has no AWS access. "
        f"{deny_guidance.AWS_OWN_COMMAND_LINE} Otherwise, or if that did not help, do not "
        f"retry it or add a profile flag: call Kiro Crew's `{_ACCESS_TOOL}` tool once, with "
        "a profile name the owner gave you or with nothing"
    )


_BOT_NOTE = (
    f"{AWS_ACCESS_HEADER} Your worker does AWS work. This chat mounts only Kiro "
    "Crew's own servers, so hand an AWS task to your worker."
)


def note_text(*, bound_folders: bool = False) -> str:
    """The whole note, for an agent without the access tool; the bound-folder sentence when asked."""
    from kiro_crew import deny_guidance

    return (
        f"{_CHAT_OPENING} {deny_guidance.AWS_PROFILE_LINE} "
        f"{deny_guidance.AWS_TIER_LINE} {deny_guidance.AWS_HIDDEN_LINE} "
        f"{deny_guidance.AWS_HANDOUT_LINE} {deny_guidance.AWS_PROJECT_LOGIN_LINE}"
        f"{_BOUND_LINE if bound_folders else ''}\n\n"
    )


def chat_note(*, bound_folders: bool = False) -> str:
    """The note an ordinary chat gets: the first steps, then one call of the access tool.

    It says what the tool's answer is for, because this reader runs the commands itself.
    """
    from kiro_crew import deny_guidance

    return (
        f"{_CHAT_OPENING} {deny_guidance.AWS_PROFILE_LINE} If `aws` {_failed_lookup()}. Its "
        "answer gives the words to put in front of each `aws` command in this chat. If it "
        "gives no access, say once which command you ran and what it answered. "
        f"{deny_guidance.AWS_PROJECT_LOGIN_LINE}{_BOUND_LINE if bound_folders else ''}\n\n"
    )


def bot_note() -> str:
    """The line a Bot's own chat gets in place of the note."""
    return f"{_BOT_NOTE}\n\n"


def conductor_note() -> str:
    """The line a dispatch-only conductor gets in place of the note: AWS work is a work item.

    The worker it dispatches is an ordinary session and gets a chat's note in its
    own chat, the bound-folder sentence included when a folder is bound, so that
    sentence is not repeated here: it explains what ``aws`` reports in a chat that
    runs it. Where the conductor's charter lets it run ``aws`` itself, the no-retry
    rule and Kiro Crew's own route cover a failed lookup. The profile flag is named
    in words after :data:`~kiro_crew.deny_guidance.AWS_PROFILE_LINE`, which spells it.
    """
    from kiro_crew import deny_guidance

    return (
        f"{AWS_ACCESS_HEADER} AWS work is a work item: dispatch it, and the worker's chat "
        "is told how AWS works there. Where your charter lets you run `aws` yourself, "
        f"run it plainly. {deny_guidance.AWS_PROFILE_LINE} If it {_failed_lookup()}, "
        f"and say once what it answered. {deny_guidance.AWS_PROJECT_LOGIN_LINE}\n\n"
    )


def subagent_line() -> str:
    """The one line a sub-agent's or a workflow step's fresh session gets for the note."""
    from kiro_crew import deny_guidance

    return (
        f"{AWS_ACCESS_HEADER} Run `aws` plainly. {deny_guidance.AWS_PROFILE_LINE} If "
        "`aws` finds no credentials, or says a profile could not be found, the owner's "
        "AWS files may be out of date or hidden from this session. "
        f"{deny_guidance.AWS_OWN_COMMAND_LINE} Leave any refresh or sign-in that needs the "
        "owner's code or a browser to the owner: do not start it, and say so once in your result. "
        "Otherwise, or if that did not help, do not retry it: ask Kiro Crew "
        "for access once with its `aws_access` tool, which a person, or the Trust or "
        "YOLO of the chat that started you, confirms. If that gives no access, say so "
        "once in your result.\n\n"
    )


def _folders_bound() -> bool:
    """Whether ``aws.project_profiles`` binds any folder. A failed read is no."""
    try:
        from kiro_crew.aws_project_profiles import configured_project_profiles
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig

        return load_memo.memoized(
            "context.aws_folders_bound",
            KiroCrewConfig.load,
            lambda config: bool(configured_project_profiles(config)),
        )
    except Exception:  # noqa: BLE001 - a note is never worth a failed turn
        logger.debug("aws.project_profiles unreadable for the AWS note", exc_info=True)
        return False


def _has_access_tool(
    session_key: str, agent: str | None, provider_type: str | None, project: str | None
) -> bool:
    """Whether this session's agent mounts the access tool, whose refusal explains itself.

    Read from the spec its prompt is read from, with what a spawn on its harness adds.
    The answer only picks text, and every doubt answers no: a spec that cannot be read,
    one a project checkout declares, a remote session (it mounts no tool that acts on
    this machine), an install whose servers an MCP registry governs, and a server with
    any tool switched off (a harness that cannot leave out one tool leaves out them
    all). Blocking.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_files import AGENT_FILENAME
    from kiro_crew.agent_sdk import spec_withholds_server_whole
    from kiro_crew.agent_sdk.agent_specs import session_mcp_server_is_disabled, switched_off_tools
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label
    from kiro_crew.agent_sdk.worker_session_spec import spec_on_backend
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, worker_session_spec
    from kiro_crew.member_essential_context import read_template_spec
    from kiro_crew.member_mate_tools import spec_selects_tool
    from kiro_crew.session_environment import remote_workspace_for

    name = agent or AGENT_FILENAME.removesuffix(".json")
    try:
        backend = backend_of_provider_label(provider_type)
        if backend is None or remote_workspace_for(session_key) or agent_mod._mcp_registry_mode():
            return False
        found = read_template_spec(name, project, operation="aws_access_note", source="context")
        if found is None or found[1] is None or _agent_spec._is_checkout_spec(found[0], project):
            return False
        spec = spec_on_backend(name, backend, found[1])
        if name == MATE_WORKER_AGENT:
            # Its Bot's own file is merged per session, and can switch a tool off.
            spec = worker_session_spec({**spec, "prompt": ""}, session_key)
        return (
            spec_selects_tool(spec, _ACCESS_SERVER, _ACCESS_TOOL)
            and not spec_withholds_server_whole(spec, _ACCESS_SERVER)
            and not session_mcp_server_is_disabled(_ACCESS_SERVER, None)
            and all(server != _ACCESS_SERVER for server, _tool in switched_off_tools(spec))
        )
    except Exception:  # noqa: BLE001 - a note is never worth a failed turn
        logger.debug("spec of %r unreadable; its chat gets the whole AWS note", name, exc_info=True)
        return False


def turn_block(
    self: ContextBuilder,
    session_key: str | None,
    agent: str | None,
    *,
    rebuilt: bool = False,
    child_window: bool = False,
    provider_type: str | None = None,
    project: str | None = None,
) -> str:
    """The ``[AWS ACCESS]`` note this turn's prompt carries, or ``""``.

    *rebuilt*: this turn's context window is a new one (a fresh conversation, or
    the first turn after a compaction), so what an earlier window was told is
    not in it and the note is sent again.

    *child_window*: this turn opens a fresh session (not a resumed one), which a
    session no person reads takes in place of the told record: it gets
    :func:`subagent_line` then and nothing after, and no record is written.

    *provider_type* and *project*: the session's harness label and the folder its agent
    is looked up in, which :func:`_has_access_tool` reads.

    ``""`` for an agent that mounts no tool and for a turn with no session key, which
    has nothing to remember the note under.
    """
    from kiro_crew.agent_files import DISPATCH_ONLY_CONDUCTORS, TOOL_LESS_AGENT_NAMES
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

    if not session_key or agent in TOOL_LESS_AGENT_NAMES:
        return ""
    if _sections.no_person_reads(session_key):
        # Nothing re-injects such a session's context, so its fresh first message is
        # its one window: no record to keep, and a resumed session already holds it.
        return subagent_line() if child_window else ""
    key = self._cap_memo_key(session_key)
    with self._aws_access_lock:
        if rebuilt:
            self._aws_access_told.pop(key, None)
        if self._aws_access_told.get(key):
            self._aws_access_told.move_to_end(key)
            return ""
        # False until a settle says the prompt landed. Until then every build
        # carries the note, so a prompt that was built and dropped costs nothing
        # and two builds of one turn are the same.
        self._aws_access_told[key] = False
        self._aws_access_told.move_to_end(key)
        while len(self._aws_access_told) > _TOLD_SESSIONS:
            self._aws_access_told.popitem(last=False)
    if agent == MATE_CONDUCTOR_AGENT:
        return bot_note()
    if agent in DISPATCH_ONLY_CONDUCTORS:
        return conductor_note()
    has_tool = _has_access_tool(session_key, agent, provider_type, project)
    return (chat_note if has_tool else note_text)(bound_folders=_folders_bound())


def settle(self: ContextBuilder, session_key: str | None, *, landed: bool) -> None:
    """Keep or take back the record this turn's build wrote for *session_key*.

    *landed*: the prompt reached the provider, so the session was told. Otherwise
    the record is dropped and the next turn sends the note again. A record an
    earlier turn settled is left alone, and a session with none is a no-op.
    """
    if not session_key:
        return
    key = self._cap_memo_key(session_key)
    with self._aws_access_lock:
        if self._aws_access_told.get(key) is False:
            if landed:
                self._aws_access_told[key] = True
            else:
                del self._aws_access_told[key]
