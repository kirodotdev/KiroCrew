"""The API a cron script function is handed: ``ScriptContext`` and the flow-control exceptions.

A script's ``run(ctx)`` receives a ``ScriptContext``: it calls MCP tools, posts
notifications and chat messages through the gateway, and opens sessions. It ends a
run early by raising ``Skip``, ``Done`` or ``Report``.

Part of :mod:`kiro_crew.cron_script`, the import path callers, tests and docs use: it
reaches every name here, and a patch through it reaches this module too
(:mod:`kiro_crew._facade_mirror`). Logs under the ``kiro_crew.cron_script`` logger.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.cron_script_mcp import KeptMcpServers, McpToolError
from kiro_crew.cron_session_rows import muted_apps_from_config, session_state_rows
from kiro_crew.json_line import parse_json_object_line
from kiro_crew.loopback_http import loopback_url_host, loopback_urlopen
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.sandbox import refuse_unaudited_on_dead_fs
from kiro_crew.security import REDACTED_CREDENTIAL_TAG, redact, refuses, scan_exfiltration_urls
from kiro_crew.security.blocked_links import blocked_links
from kiro_crew.security.redaction import (
    _ARN_ACCOUNT_ID_12_DIGITS_RE,
    _BOT_ID_LENGTHS,
    _CDK_NAME_MAX_LEN,
    _CDK_WORDS,
    redact_credentials_with_records,
)
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.cron import CronJob

logger = logging.getLogger("kiro_crew.cron_script")

#: How long a call is asked again while the gateway still brings back the chats it needs.
_CHATS_WAIT_SECS = 60.0
_CHATS_POLL_SECS = 1.0

#: Said after a session call's ``member_scope_denied`` refusal, whose own text names no
#: call a script has: what a cron bound to a Bot uses instead of the session calls.
_BOT_CRON_SESSION_HINT = (
    "a cron bound to a Bot cannot drive dashboard sessions; "
    'ctx.notify(text, session="origin") instead starts or queues a turn in the chat that '
    "owns the job if that chat is reachable, else the text is sent like a plain notify()"
)


def _delivered_text(message: object) -> str:
    """The text a ``Done`` or ``Report`` raised with *message* carries.

    A falsy value (``None``, ``0``, ``[]``, ``""``) gives ``""``, which sends nothing
    of the script's (the gateway itself says when a ``Done`` ended a repeating job);
    any other value that is not a string gives ``str()`` of it (``Done(42)`` gives
    ``"42"``), because the gateway only sends text.
    """
    if not message:
        return ""
    if isinstance(message, str):
        return message
    return str(message)


class SkipError(Exception):
    """Abort this tick silently. Cron fires again next interval."""


class DoneError(Exception):
    """Complete the cron job. Job is removed from the schedule.

    Use ctx.notify() before raising Done() to deliver a message.
    """

    def __init__(self, message: object = ""):
        self.message = _delivered_text(message)
        super().__init__(self.message)


class ReportError(Exception):
    """Deliver a message but keep the job running.

    Use for long-lived monitors that need to report multiple times.
    """

    def __init__(self, message: object = ""):
        self.message = _delivered_text(message)
        super().__init__(self.message)


# Skip, Done and Report are the public names user-authored cron scripts import and
# raise; the classes they alias carry the ``Error`` suffix pep8-naming's N818 asks of
# an exception name.
Skip = SkipError

Done = DoneError

Report = ReportError


def empty_dashboard_read() -> dict[str, Any]:
    """What ``dashboard_read()`` answers for a Bot with no page in force.

    The ONE empty shape, used by the read door and by ``cron preview``'s stub, so a
    script indexing ``["read"]["fields"]`` or ``["read"]["missing"]`` never meets a
    missing key.
    """
    return {
        "page_html": "",
        "page_version": 0,
        "fields": {},
        "read": {
            "fields": {},
            "agentic": [],
            "written_at": {},
            "missing": [],
            "stale_after": {},
            "locale": "",
        },
    }


@dataclass
class ScriptContext:
    """Passed to script functions. Provides delivery, tool access and session control.

    Every gateway call presents the cron's OWN credential: the internal secret,
    the ``cron:<job id>`` session key and the run's signed session token. No
    method here mints or holds a dashboard token. ``POST /api/token/local``
    refuses a sandboxed cron child on purpose, because a cron body is
    agent-writable and an owner token reaches the keystone writes under
    ``/api/security``; the methods below reach only routes the internal secret
    already serves, and that secret is not admitted to those writes.
    """

    job: CronJob
    _port: int = 5476
    _secret: str = ""
    _session_token: str = ""
    #: The ``time.monotonic()`` reading by which a local MCP server must answer a
    #: call, set by the launcher inside the script's timeout; ``None`` waits.
    _mcp_answer_by: float | None = None
    _kept_servers: KeptMcpServers = field(init=False, repr=False, compare=False)
    #: What each server returned in this run, by server name (:func:`_keep_returned`).
    _returned: dict[str, str] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._kept_servers = KeptMcpServers(
            session_key=f"cron:{self.job.id}", answer_by=self._mcp_answer_by
        )
        # The parent injects the port it minted the credential for. Preferring it
        # keeps credential and dial target from one resolution; KIROCREW_PORT is the
        # fallback for a directly-constructed context and is 5476 on a --port auto
        # gateway, which is a SIBLING rather than this instance.
        self._port = int(
            os.environ.pop("_KIROCREW_DIAL_PORT", "") or os.environ.get("KIROCREW_PORT", "5476")
        )
        # Secret injected via temp file (not inherited env) to prevent privilege escalation.
        # Pop env var and unlink file immediately so fn(ctx) cannot access the secret directly.
        secret_file = os.environ.pop("_KIROCREW_SECRET_FILE", "")
        if secret_file and Path(secret_file).exists():
            self._secret = Path(secret_file).read_text()
            try:
                Path(secret_file).unlink()
            except OSError:
                pass
        else:
            self._secret = os.environ.pop("KIROCREW_INTERNAL_SECRET", "")
        # The key states an identity; the token PROVES it (see
        # _publish_script_session_token). Read, not popped: the MCP servers
        # ``call_tool`` spawns inherit the same env and need the same token.
        self._session_token = os.environ.get(STUB_SESSION_TOKEN_ENV, "")

    @property
    def message(self) -> str:
        """The cron job's message field (it carries args to scripts)."""
        return getattr(self.job, "message", "")

    def notify(self, text: str, **kwargs: Any) -> dict:
        """Send a message via the gateway (same as send_message MCP tool).

        Raises RuntimeError if delivery fails.
        """
        safe_text = redact(text, escaped_quotes=True)
        # Redact kwargs values
        kwargs_str = json.dumps(kwargs) if kwargs else "{}"
        kwargs_str = redact(kwargs_str)
        safe_kwargs = json.loads(kwargs_str) if kwargs else {}
        payload: dict[str, Any] = {"text": safe_text, **safe_kwargs}
        # caller_session lets session="origin" resolve to the chat that created this
        # cron; hard-assigned (not setdefault) so a script cannot spoof another session
        payload["caller_session"] = f"cron:{self.job.id}"
        result = self._post("/api/send-message", payload)
        if "error" in result:
            raise RuntimeError(f"notify() failed: {result['error']}")
        return result

    # ── Dashboard sessions ──
    #
    # A dispatcher cron lists the folder it files sessions in, opens a session
    # there, seeds it with its first message and sets the session's approval
    # mode so unattended work does not wait on a prompt, and closes the session
    # once its work is done so its agent process does not idle. Each call goes to a
    # ``/api/chat`` route the internal secret already serves, with the same
    # credential ``notify()`` presents; see the class docstring for why no
    # dashboard token is involved. A cron bound to a crew member is admitted to
    # the folder calls and refused on ``open_session``, ``send_to_session`` and
    # ``set_session_mode`` by the member chat-control gate, the same answer that
    # gate gives any member caller.

    def list_session_folders(self) -> list[dict]:
        """Return the dashboard's session folders (``GET /api/chat/folders``).

        Raises RuntimeError if the gateway refuses or cannot be reached.
        """
        result = self._exchange(
            urllib.request.Request(
                f"http://{loopback_url_host(self._port)}:{self._port}/api/chat/folders",
                headers=self._headers(),
                method="GET",
            )
        )
        if not isinstance(result, list):
            raise RuntimeError(f"list_session_folders() failed: {self._reason(result)}")
        return result

    def list_sessions(self) -> list[dict]:
        """Return each dashboard chat's state, read from ``GET /api/chat/slots``.

        One dict per chat: ``slot``, ``title``, ``folder_id``, ``status`` (one of
        ``SESSION_STATUSES``), ``unread`` (``True``, ``False`` or ``None`` when
        the read state is unknown), ``last_activity`` and ``last_reply`` (ISO
        times, empty when unknown). Incognito, temporary and channel-born chats
        are left out. A cron bound to a crew member sees only the chats that
        member owns or created, as the gateway filters the list for it, and gets
        no read times, so its ``unread`` is ``None`` on every row.
        Sends nothing and changes nothing. Raises RuntimeError if the gateway
        refuses or cannot be reached.
        """
        result = self._exchange(
            urllib.request.Request(
                f"http://{loopback_url_host(self._port)}:{self._port}/api/chat/slots",
                headers=self._headers(),
                method="GET",
            )
        )
        if not isinstance(result, list):
            raise RuntimeError(f"list_sessions() failed: {self._reason(result)}")
        return session_state_rows(result, muted_apps_from_config())

    def create_session_folder(self, name: str, *, parent_id: str = "") -> dict:
        """Create a session folder and return it (``POST /api/chat/folders``).

        A non-empty ``parent_id`` creates the folder inside that folder, so a
        script can build a nested layout; an empty one creates it at the top
        level. ``list_session_folders()`` returns each folder's ``id`` and
        ``parent_id``, which is how a script finds an existing child to reuse.
        The name is redacted with ``redact()``, because it is rendered in the
        dashboard sidebar. Raises RuntimeError if the gateway
        refuses or cannot be reached.
        """
        body = {"name": redact(name)}
        if parent_id:
            body["parent_id"] = parent_id
        result = self._post("/api/chat/folders", body)
        if not isinstance(result, dict) or "error" in result:
            raise RuntimeError(f"create_session_folder() failed: {self._reason(result)}")
        return result

    def open_session(
        self,
        name: str = "",
        *,
        folder_id: str = "",
        agent: str = "",
        model: str = "",
        muted: bool = False,
        background: bool = False,
    ) -> str:
        """Open a dashboard session and return its slot key (``POST /api/chat/slots``).

        An omitted argument is left out of the request, so the gateway applies
        its own default for it. ``muted=True`` opens a new session muted, as
        its menu's Mute does: no turn-done chime, toast or unread badge, while
        a tool-approval prompt still shows. The person can unmute it, and
        reopening a session this job closed keeps the mute it had.
        ``background=True`` opens a new session nobody browses: it is left out of
        the Chats sidebar, the Sessions page, Older sessions, every "waiting on
        you" count and :meth:`list_sessions`, and it is muted. It still runs
        normal turns that :meth:`send_to_session` and :meth:`close_session`
        drive by its key, and its transcript is kept under ``sessions/``. Any
        tool-approval prompt or MCP question it would show is declined at once,
        since nobody could answer it, so set a mode such as ``"trust"`` with
        :meth:`set_session_mode` first. A gateway older than this argument
        ignores it and opens a plain session; pass ``muted=True`` too to stay
        quiet there. Like ``muted`` it applies only to a session this job opens
        new. The name is
        redacted with ``redact()``, because it is rendered in the dashboard sidebar.
        A name starting with ``cron-`` or ``workflow-`` is the gateway's own
        for a scheduled run's tab and is refused with ``not_creator``.
        When ``agent.session_control`` is false the gateway refuses with
        ``session_control_disabled``, and this method raises RuntimeError
        carrying that code. A cron bound to a Bot is refused with
        ``member_scope_denied``; ``notify(text, session="origin")`` instead
        starts or queues a turn in the chat that owns the job if that chat is
        reachable, and otherwise sends the text like a plain ``notify(text)``.
        A *muted* or *background* that is not a bool raises TypeError before
        anything is sent.
        Raises RuntimeError if the gateway refuses or cannot be reached.
        """
        muted = require_bool_muted(muted)
        background = require_bool_arg("background", background)
        body = {
            key: value
            for key, value in (
                ("name", redact(name)),
                ("title", redact(name)),
                ("folder_id", folder_id),
                ("agent", agent),
                ("model", model),
                ("muted", muted),
                ("background", background),
            )
            if value
        }
        result = self._post("/api/chat/slots", body)
        key = result.get("key") if isinstance(result, dict) else None
        if not isinstance(key, str) or not key or "error" in result:
            raise RuntimeError(f"open_session() failed: {self._reason(result, session_call=True)}")
        return key

    def send_to_session(self, slot: str, message: str) -> dict:
        """Queue *message* as the next user turn on *slot* (``POST /api/chat?ws=1``).

        The turn runs on the gateway; this returns the receipt as soon as the
        message is accepted instead of streaming the reply. An idle slot answers
        ``{"ok": True, "slot": <key>}`` and starts the turn. A slot that is busy
        answers ``{"ok": True, "queued": True, "queue_id": <id>}`` and runs the
        turn when its current one ends, so read ``slot`` with ``.get()``. The
        message is redacted with ``redact()``. When
        ``agent.session_control`` is false the gateway refuses with
        ``session_control_disabled``, and a slot another creator made, the chat
        that armed the job included, with ``not_creator``, and a cron bound to
        a Bot with ``member_scope_denied``; this method raises RuntimeError
        carrying that code. A Bot's cron uses ``notify(text, session="origin")``
        instead, which starts or queues a turn in the chat that owns the job if
        that chat is reachable, and otherwise sends the text like a plain
        ``notify(text)``. A *slot* name no session or transcript uses yet opens a
        new session owned by this cron. Raises RuntimeError if the gateway
        refuses or cannot be reached.
        """
        result = self._post("/api/chat?ws=1", {"slot": slot, "message": redact(message)})
        if not isinstance(result, dict) or "error" in result:
            raise RuntimeError(
                f"send_to_session() failed: {self._reason(result, session_call=True)}"
            )
        return result

    def set_session_mode(self, slot: str, mode: str) -> dict:
        """Set the tool approval mode of *slot* (``POST /api/chat/mode``).

        *mode* is ``"trust"`` (auto-approve every tool on that session) or
        ``"trust_reads"`` (auto-approve read-only tools). Both are scoped to the
        one session named and leave the process-global override alone. The
        gateway refuses any other mode, ``yolo`` and ``normal`` included, with
        ``mode_not_allowed``, a slot another creator made with ``not_creator``,
        a name no live session uses with ``unknown slot``, the call itself
        with ``session_control_disabled`` while
        ``agent.session_control`` is false, and a cron bound to a Bot with
        ``member_scope_denied``; it audits each call and each refusal. A Bot's
        cron uses ``notify(text, session="origin")`` instead, which starts or
        queues a turn in the chat that owns the job if that chat is reachable,
        and otherwise sends the text like a plain ``notify(text)``.
        The mode is sent as given, so the gateway, not this method, is the one
        place that rule lives. Returns the gateway's receipt, ``{"ok": True,
        "mode": <mode>}``. Raises RuntimeError carrying the gateway's code if it
        refuses or cannot be reached.
        """
        result = self._post("/api/chat/mode", {"slot": slot, "mode": mode})
        if not isinstance(result, dict) or "error" in result:
            raise RuntimeError(
                f"set_session_mode() failed: {self._reason(result, session_call=True)}"
            )
        return result

    def close_session(self, slot: str) -> dict:
        """Close *slot* the way the tab's ✕ does (``DELETE /api/chat/slots/{slot}``).

        The session is archived to History, where it can be reopened, and its
        agent session ends instead of idling until ``session.timeout_secs``,
        which frees the agent process that session held. Nothing is deleted. A turn still running on it is stopped first, so
        close a session once its work is done. The gateway refuses a slot this
        job did not open with ``not_creator`` (``owner_only`` inside the script
        sandbox) and a slot that is not open, one already closed included, with
        ``slot_not_found`` (``owner_only`` inside the sandbox). Returns the
        gateway's receipt, ``{"ok": True}``. Raises RuntimeError carrying the
        gateway's code if it refuses or cannot be reached.
        """
        result = self._exchange(
            urllib.request.Request(
                f"http://{loopback_url_host(self._port)}:{self._port}/api/chat/slots/{urllib.parse.quote(slot, safe='')}",
                headers=self._headers(),
                method="DELETE",
            )
        )
        if not isinstance(result, dict) or "error" in result:
            raise RuntimeError(f"close_session() failed: {self._reason(result, session_call=True)}")
        return result

    # ── The crewmate's crew log ──
    #
    # A script cron bound to a crewmate feeds that crewmate's Dashboard page without a
    # model turn: each record it appends lands in the crewmate's own crew log as one
    # ``dashboard/custom_value`` entry, and the ``custom`` fold keeps the latest record
    # per type, so a page bound to ``custom.latest.<type>.data`` redraws when it lands.

    def crew_log_append(self, type: str, data: dict, *, max_age_s: int | None = None) -> dict:
        """Append one record to the bound crewmate's crew log (``POST .../dashboard/record``).

        *type* names the record: letters, digits and underscores only (never two
        underscores in a row, which is reserved for an installed app's key), at most 64
        characters, so a page binds it as ``custom.latest.<type>``; *data* is a JSON
        object of at most 8 KiB
        serialized and 8 levels deep. The record is redacted with ``redact()``,
        because a page renders it.

        *max_age_s* (60 to 2592000 seconds) says how long the record stays current;
        pass about twice the job's interval. The fold then carries ``stale_after``,
        the gateway's own write time plus it, so a page can tell the record went stale
        when the job stopped. A run that FAILS is recorded by the gateway itself, and
        each record this job wrote gains ``failed_at`` and ``last_error``.

        The gateway decides WHO wrote it: the entry is stamped with this job's id and
        the crewmate it is bound to, read from the job's own attested identity, and
        nothing in the request can change either. A job bound to no crewmate is
        refused ``cron_not_member_bound``; a crewmate whose chat has never run has no
        crew log yet and answers ``crew_log_unavailable``; more than 30 records in a
        minute answers ``quota_exceeded``. Returns the gateway's receipt, ``{"ok":
        True, "recorded": {"type", "writer", "member"}}``. Raises RuntimeError
        carrying the gateway's reason if it refuses or cannot be reached.
        """
        # Each string on its own, never the serialized blob: a credential pattern that
        # spans a key and its value (``"authorization": "Bearer ..."``) would otherwise
        # eat the ``": "`` between them and leave text that is not JSON.
        safe: dict[str, Any] = {"type": redact(type), "data": _redact_deep(data)}
        if max_age_s is not None:
            safe["max_age_s"] = max_age_s
        result = self._post("/api/agent-panel/dashboard/record", safe)
        if not isinstance(result, dict) or "error" in result:
            code = result.get("code") if isinstance(result, dict) else None
            if isinstance(result, dict) and code is None and "status_code" not in result:
                # No answer at all (the gateway's loopback refused or reset): the
                # recording side is down, not the script's record.
                code = "gateway_unreachable"
            # The door's code rides in the message, so the run's settlement can tell a
            # refusal of the recording side (``page_refresh.unrecorded_reason``) from
            # the script's own failure.
            tag = f" ({code})" if isinstance(code, str) and code.isidentifier() else ""
            raise RuntimeError(f"crew_log_append() failed{tag}: {self._reason(result)}")
        return result

    def dashboard_read(self) -> dict:
        """Read the bound crewmate's applied Dashboard page and values (``GET .../dashboard/read``).

        Returns ``{"page_html", "page_version", "fields": {name: type}, "read": {"fields",
        "agentic", "written_at", "missing", "stale_after", "locale"}}``: the page the
        crewmate's tab shows and the values it shows in it, redacted the way the tab
        redacts them, read once with no model turn. A field the gateway could not resolve
        is named in ``read["missing"]`` and absent from ``read["fields"]``, never a
        default. A crewmate with no applied page answers an empty ``page_html``.

        The crewmate is the one this job is bound to, read from the job's own attested
        identity; a job bound to no crewmate is refused ``cron_not_member_bound``. The
        read waits up to 30 seconds for a cold value. Raises RuntimeError carrying the
        gateway's reason if it refuses or cannot be reached; a gateway too old to have the
        door answers one line saying so.
        """
        # A literal path, not a ``_get(path)`` twin of ``_post``: the call-site auth guard
        # (``test_mcp_call_site_auth_coverage``) only vouches for a path it can read.
        req = urllib.request.Request(
            f"http://{loopback_url_host(self._port)}:{self._port}/api/agent-panel/dashboard/read",
            headers=self._headers(),
            method="GET",
        )
        result = self._exchange(req)
        if not isinstance(result, dict) or "error" in result:
            code = result.get("code") if isinstance(result, dict) else None
            if isinstance(result, dict) and result.get("status_code") == 404 and code is None:
                raise RuntimeError(
                    "dashboard_read() failed (gateway_too_old): this gateway has no "
                    "dashboard read door; update Kiro Crew"
                )
            if isinstance(result, dict) and code is None and "status_code" not in result:
                code = "gateway_unreachable"
            tag = f" ({code})" if isinstance(code, str) and code.isidentifier() else ""
            raise RuntimeError(f"dashboard_read() failed{tag}: {self._reason(result)}")
        return result

    @staticmethod
    def _reason(result: object, *, session_call: bool = False) -> str:
        if isinstance(result, dict) and result.get("error"):
            if session_call and result.get("code") == "member_scope_denied":
                return f"{result['error']}; {_BOT_CRON_SESSION_HINT}"
            return str(result["error"])
        return f"unexpected response {json.dumps(result)[:200]}"

    def call_tool(self, server: str, tool: str, args: dict) -> str:
        """Call an MCP tool, starting the server subprocess on the first call to it.

        The server lives for the run, not for one call: :class:`KeptMcpServers`
        keeps a server that answered the call (with a result or a tool error)
        for this run's next call to it, so a server that signs in to a service
        when it starts signs in once per run rather than once per call.
        :meth:`close` stops the kept servers.

        Args are scanned for credential/URL leakage before passing to the
        sandboxed MCP server subprocess (:func:`_scanned_tool_args`). Raises
        ``ValueError``, and sends nothing, when the scan would change any
        argument, so a server never receives an argument the script did not write.
        """
        try:
            scanned = _scanned_tool_args(server, tool, args, self._returned.get(server, ""))
            result = self._kept_servers.call_tool(server, tool, scanned)
        except Exception as exc:
            if isinstance(exc, McpToolError) and exc.returned:
                _keep_returned(self._returned, server, exc.returned)
            self._audit_tool_call(server, tool, "error", str(exc))
            raise
        _keep_returned(self._returned, server, result)
        self._audit_tool_call(server, tool, "ok")
        return result

    def close(self) -> None:
        """Stop every MCP server kept for reuse; later calls keep none.

        The launcher calls this once the script function returns. It never
        raises, because by then the run's result is already decided.
        """
        self._kept_servers.close()

    def _audit_tool_call(self, server: str, tool: str, outcome: str, error: str = "") -> None:
        """Log tool invocation for audit trail."""
        logger.info(
            "cron_script tool_call: job=%s server=%s tool=%s outcome=%s%s",
            self.job.id,
            server,
            tool,
            outcome,
            f" error={error}" if error else "",
        )
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{self.job.id}",
                tool_name=f"{server}/{tool}",
                tool_kind="cron_script_tool",
                outcome=outcome,
                error=error,
                # Synchronous, so a write failure reaches this handler instead of
                # being swallowed by the background writer.
                critical=True,
            )
        except Exception as exc:
            # A cron child whose audit write hits ENOSYS refuses to go on.
            refuse_unaudited_on_dead_fs(exc, "cron script tool-call audit")
            logger.debug("SEL audit logging failed in cron_script tool call", exc_info=True)

    def _post(self, path: str, body: dict) -> dict:
        """POST *body* to *path* as this cron, decoded; ``{"error": ...}`` on failure."""
        req = urllib.request.Request(
            f"http://{loopback_url_host(self._port)}:{self._port}{path}",
            data=json.dumps(body).encode(),
            headers=self._headers(),
            method="POST",
        )
        return self._exchange(req)

    def _headers(self) -> dict[str, str]:
        """The cron's whole credential, on every call.

        The internal secret proves the loopback process, the ``cron:<job id>``
        key names the job, and the signed token attests the key.
        """
        headers = {
            "Content-Type": "application/json",
            "X-Internal-Secret": self._secret,
            "X-Session-Key": f"cron:{self.job.id}",
        }
        if self._session_token:
            headers["X-Session-Token"] = self._session_token
        return headers

    @classmethod
    def _exchange(cls, req: urllib.request.Request) -> Any:
        """:meth:`_send`, again while the answer is ``session_loading``.

        A run a person starts right after the gateway can need chats that are not back yet.
        The answer says that they are there and that nothing was done.
        """
        until = time.monotonic() + _CHATS_WAIT_SECS
        while True:
            answer = cls._send(req)
            loading = isinstance(answer, dict) and answer.get("code") == "session_loading"
            if not loading or time.monotonic() >= until:
                return answer
            time.sleep(_CHATS_POLL_SECS)

    @staticmethod
    def _send(req: urllib.request.Request) -> Any:
        """Send one built loopback request; decoded JSON, or ``{"error": ...}``.

        An HTTP refusal keeps the gateway's own reason, redacted, because
        ``HTTP Error 403: Forbidden`` alone hides the remedy the gateway names
        in its body. It also carries ``status_code`` and, when the body names
        one, the gateway's ``code``, so a script that calls ``_post`` itself can
        tell a refused identity (409 ``member_identity_unavailable``) from a job
        that is already running (409 with no ``code``) without parsing the
        ``error`` text. A transport failure has neither and stays
        ``{"error": str(exc)}``.
        """
        where = f"{req.get_method()} {req.selector}"
        try:
            with loopback_urlopen(req, timeout=60) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            body = ""
            detail = ""
            try:
                body = exc.read().decode("utf-8", "replace")
                detail = redact(body)[:500]
            except Exception:
                # A body that fails to read falls back to the reason text.
                pass
            logger.warning("ScriptContext %s refused: HTTP %s", where, exc.code)
            refusal: dict[str, Any] = {
                "error": f"HTTP {exc.code}: {detail or exc.reason}",
                "status_code": exc.code,
            }
            code = _refusal_code(body)
            if code:
                refusal["code"] = code
            return refusal
        except Exception as exc:
            logger.warning("ScriptContext %s failed: %s", where, exc)
            return {"error": str(exc)}


def require_bool_arg(arg: str, value: object) -> bool:
    """*value* as given, or TypeError when it is not a bool (a ``"true"`` read from a file)."""
    if not isinstance(value, bool):
        raise TypeError(f"open_session() {arg} must be True or False, not {type(value).__name__}")
    return value


def require_bool_muted(muted: object) -> bool:
    """*muted* as given, or TypeError when it is not a bool (a ``"true"`` read from a file)."""
    return require_bool_arg("muted", muted)


def _redact_pair(key: str, value: str) -> str:
    """*value* redacted as the value UNDER *key*.

    A credential pattern can need its key to match: ``Bearer <token>`` alone passes the
    redactor, while ``authorization: Bearer <token>`` is caught. Redacting the value on
    its own would let that pair through and the token would render on a page, and
    redacting the serialized record would eat the delimiter between the two and leave
    text that is not JSON. So the value is judged twice: alone, and then the cleaned
    result spelled beside its key the way a header line spells it. A pair the second
    judgement catches is answered
    with the redactor's own tag in the value's place, so the key stays and the shape holds.
    """
    safe = redact(value)
    # On the CLEANED value, always: a value carrying two tokens -- one the bare scrub
    # catches and one only its key reveals -- must not keep the second for the first.
    spelled = f"{key}: {safe}"
    if redact(spelled) != spelled:
        return REDACTED_CREDENTIAL_TAG
    return safe


def _redact_deep(value: Any, key: str = "") -> Any:
    """*value* with every string in it redacted, shape kept.

    Strings are redacted one at a time -- keys and values alike, because a record's
    keys are the script's own free text too -- and containers are rebuilt around them.
    A string value is judged with the key it sits under (:func:`_redact_pair`). A key
    that redacts onto one already present is suffixed rather than dropped, so two
    distinct members do not collapse into one. Scalars that are not strings pass through.
    """
    if isinstance(value, str):
        return _redact_pair(key, value) if key else redact(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        # One counter per colliding base, so N keys that redact to one name cost N
        # steps rather than a search that restarts for each.
        suffixes: dict[Any, int] = {}
        for raw_key, inner in value.items():
            name = redact(raw_key) if isinstance(raw_key, str) else raw_key
            if name in out:
                base = name
                suffix = suffixes.get(base, 1) + 1
                while f"{base} ({suffix})" in out:
                    suffix += 1
                suffixes[base] = suffix
                name = f"{base} ({suffix})"
            out[name] = _redact_deep(inner, raw_key if isinstance(raw_key, str) else "")
        return out
    if isinstance(value, list):
        return [_redact_deep(inner, key) for inner in value]
    return value


#: Why ``call_tool`` did not send an argument, said after its path: the argument holds
#: a credential, which is refused rather than sent masked.
_READS_AS_CREDENTIAL = "reads as a credential, and an argument is sent only as the script wrote it"
#: Why, when the argument reads as a credential only beside its name (``token: <uuid>``):
#: such a value, a confirm token, is sent only to a server that returned it in the run.
_READS_AS_CREDENTIAL_BESIDE_ITS_NAME = (
    "reads as a credential beside its name, and is sent only to a server that returned "
    "this value earlier in the run"
)
#: Why, when the argument's only finding is a web address the exfiltration scan flags for
#: its query, so the refusal names what to change instead of a credential that is not there.
_COULD_CARRY_DATA_OUT = (
    "holds a web address that could carry data out, because its query is long or holds a "
    "long run of encoded characters; send a shorter query, for example fewer ids per call"
)


#: How much of what one server returned in a run :func:`_keep_returned` keeps, in characters.
_RETURNED_KEPT_CHARS = 1 << 20


def _keep_returned(returned: dict[str, str], server: str, result: str) -> None:
    """Add *result*, which *server* just returned, to *returned*, keeping its latest text.

    *result* is a call's result, or the text of an error the server sent
    (:attr:`McpToolError.returned`), which a server can hand a confirm token in.

    The scan reads it back (:func:`_refusal_reason`), so a value that server returned can
    be sent back to it. A refusal says when the kept text is at its bound
    (:func:`_scanned_tool_args`), so a value only an older result held is not reported as
    one the server never returned.
    """
    returned[server] = f"{returned.get(server, '')}\n{result}"[-_RETURNED_KEPT_CHARS:]


def _scanned_tool_args(server: str, tool: str, args: dict, returned: str = "") -> dict:
    """*args* as ``call_tool`` sends them: exactly as the script wrote them, or not at all.

    Every string in *args*, keys included, is judged on its own, and a string value also
    beside its key (:func:`_refusal_reason`), where *returned* is what *server* returned
    earlier in the run (:func:`_keep_returned`). A call the scan would change anywhere
    is refused rather than sent changed: a rewritten argument is one the script did not
    write, which an id parameter rejects with an error of its own that hides the cause and
    a free-text one stores. A web address the exfiltration scan flags is refused too. The
    refusal names the argument's path and why, never its value.

    *args* are serialized first, as the client will send them, so an argument JSON cannot
    hold raises ``TypeError`` here, before a kept server is taken for the call and stopped
    by the failure.
    """
    json.dumps(args)
    refused = _refused_argument(args, "", "args", returned)
    if refused:
        path, reason = refused
        if reason == _READS_AS_CREDENTIAL_BESIDE_ITS_NAME and len(returned) >= _RETURNED_KEPT_CHARS:
            reason += (
                f"; the text this server returned in the run fills the {_RETURNED_KEPT_CHARS:,} "
                "characters kept of it, so an older result is not checked"
            )
        raise ValueError(f"call_tool({server!r}, {tool!r}) not sent: {path} {reason}")
    return args


def _refused_argument(
    value: Any, key: str, path: str, returned: str = ""
) -> tuple[str, str] | None:
    """The path of the first string in *value* the scan refuses and why, or ``None``.

    *key* is the string key *value* sits under, ``""`` for none, and *returned* what the
    server returned earlier in the run (:func:`_refusal_reason`). The path is spelled with
    the scanned keys, so a credential-shaped key is not echoed.
    """
    if isinstance(value, str):
        reason = _refusal_reason(key, value, returned)
        return (path, reason) if reason else None
    if isinstance(value, dict):
        for raw_key, inner in value.items():
            name = redact(raw_key) if isinstance(raw_key, str) else raw_key
            inner_path = f"{path}.{name}"
            if isinstance(raw_key, str) and refuses(raw_key, redact):
                return inner_path, _scan_reason(raw_key) or _READS_AS_CREDENTIAL
            found = _refused_argument(
                inner, raw_key if isinstance(raw_key, str) else "", inner_path, returned
            )
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for i, inner in enumerate(value):
            found = _refused_argument(inner, key, f"{path}[{i}]", returned)
            if found:
                return found
    return None


#: The resource name after an account id, ``MyServiceLambda``: PascalCase words, each a
#: capital and then lowercase letters, the word shape of the ARN rule's CDK names. A bot
#: token's secret, which Telegram starts with ``AA``, is never that shape.
_RESOURCE_NAME_RE = re.compile(_CDK_WORDS)
#: A name CloudFormation generated, ``<stack>-<logical id>-<suffix>``: letter and digit
#: segments, the stack name's and the logical id's at least, each closed by ``-``, then
#: the 12 or 13 uppercase letters and digits it appends
#: (``OrderService-CodeDeployApp-1ABCDEF2GHIJK``).
_CFN_PHYSICAL_NAME_RE = re.compile(r"(?:[A-Za-z0-9]+-){2,}[A-Z0-9]{12,13}")
#: The Telegram rule's ``<digits>:<run>`` where the digits are an account id's 12: the
#: whole digit run, then the whole run after the ``:``, with the AWS region segment and
#: ``:`` right before it when one is there (the region grammar ``auth.service`` accepts).
_ACCOUNT_RESOURCE_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_-])(?P<region>[a-z]{2}(?:-[a-z]+)+-[0-9]{1,2}):)?"
    rf"(?<![0-9])(?P<account>{_ARN_ACCOUNT_ID_12_DIGITS_RE.pattern}):"
    r"(?P<name>[A-Za-z0-9_-]+)(?![A-Za-z0-9_-])"
)


def _refusal_reason(key: str, value: str, returned: str = "") -> str:
    """Why the scan refuses *value*, sent under *key*, or ``""`` when it is sent.

    Judged alone, then spelled beside its key as :func:`_redact_pair` spells it, so a
    token only its key reveals (``authorization: Bearer ...``) is found too, and a
    credential found either way is the reason over a flagged web address. A value found
    only beside its key is sent when *returned*, the text the same server returned
    earlier in the run, holds it: that server returned it (a confirm token under
    ``token``), so sending it back carries nothing out. The
    Telegram rule reads ``<digits>:<30 or more characters>`` as a bot token, so a name
    that leads with an account id is one to it. Its hit does not count only where it
    positively reads as an account id and a resource name
    (:func:`_account_resource_apart`): the text is judged again with that ``:`` read as
    a space, so a credential inside the name is still found.
    """
    alone = _scan_reason(value)
    beside = _scan_reason(f"{key}: {value}") if key else ""
    if beside == _READS_AS_CREDENTIAL and alone != _READS_AS_CREDENTIAL:
        beside = "" if value in returned else _READS_AS_CREDENTIAL_BESIDE_ITS_NAME
    reasons = {alone, beside}
    order = (_READS_AS_CREDENTIAL, _READS_AS_CREDENTIAL_BESIDE_ITS_NAME, _COULD_CARRY_DATA_OUT)
    return next((r for r in order if r in reasons), "")


def _scan_reason(text: str) -> str:
    """Why the scan refuses *text* (:func:`_refusal_reason`), or ``""`` when it passes.

    A URL the exfiltration scan flags is always refused, never rewritten. It reads as a
    credential when the link itself holds one (its :func:`blocked_links` record is
    withheld as ``credential``); otherwise its query alone is what could carry data out.
    """
    if _changed_by_scan(text):
        return _READS_AS_CREDENTIAL
    if not scan_exfiltration_urls(text):
        return ""
    if any(record["withheld"] == "credential" for record in blocked_links(text)):
        return _READS_AS_CREDENTIAL
    return _COULD_CARRY_DATA_OUT


def _changed_by_scan(text: str) -> bool:
    """Whether the credential scan changes *text* by a span that counts.

    Which spans count is :func:`_refusal_reason`'s rule.
    """
    if redact(text) == text:
        return False
    found = redact_credentials_with_records(text)[2]
    if not found:
        return True
    apart = _ACCOUNT_RESOURCE_RE.sub(_account_resource_apart, text)
    if apart != text:
        # A Telegram hit outside an account id and resource name is in *apart* as it was
        # and is found again there. Another rule's hit is kept from *text*: the ``:`` read
        # as a space could hide one that spans it.
        found = [match for match in found if match.rule != "telegram_bot_token"]
        found += redact_credentials_with_records(apart)[2]
    return bool(found)


def _account_resource_apart(match: re.Match[str]) -> str:
    """*match*, its ``:`` read as a space where it is an AWS account id and a resource name.

    Positive, as the ARN rule's exemption is (``_arn_exemption_withheld``), and built from
    its parts: the 12 digits are not a 6 to 10 digit bot id padded out with leading zeros,
    and the WHOLE run after the ``:`` is a resource name. Anywhere, that is PascalCase
    words (:data:`_RESOURCE_NAME_RE`). Between a region segment and another ``:``, where
    a CodeDeploy target puts its application (``<region>:<account>:<app>:<group>:CD``),
    it may also be a CloudFormation name (:data:`_CFN_PHYSICAL_NAME_RE`). So a bot token
    behind a padded, glued or real account id, in an ARN or not, still counts.
    """
    region, account, name = match["region"], match["account"], match["name"]
    if len(name) > _CDK_NAME_MAX_LEN or len(account.lstrip("0")) in _BOT_ID_LENGTHS:
        return match.group()
    if _RESOURCE_NAME_RE.fullmatch(name) or (
        region
        and match.string.startswith(":", match.end())
        and _CFN_PHYSICAL_NAME_RE.fullmatch(name)
    ):
        return f"{region}:{account} {name}" if region else f"{account} {name}"
    return match.group()


_REFUSAL_CODE = re.compile(r"[a-z0-9_.-]{1,64}")


def _refusal_code(body: str) -> str:
    """The gateway's machine-readable ``code`` from a refusal body, or ``""``.

    The body is text this process did not write, so a code survives only as a
    short identifier; anything else, and any body that does not parse as a
    JSON object (:func:`parse_json_object_line` answers ``None`` for text that
    is not JSON, for a scalar or a list, and for a body nested past the
    parser's limit), yields no code.
    """
    parsed = parse_json_object_line(body)
    code = parsed.get("code") if parsed is not None else None
    if isinstance(code, str) and _REFUSAL_CODE.fullmatch(code):
        return code
    return ""


# A traceback names these by the path callers import them from.
SkipError.__module__ = "kiro_crew.cron_script"
DoneError.__module__ = "kiro_crew.cron_script"
ReportError.__module__ = "kiro_crew.cron_script"
