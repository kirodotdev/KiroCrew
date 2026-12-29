"""``kirocrew chat --headless``: one unattended run on the local gateway, with a result.

The interactive ``kirocrew chat`` runs its own backend in this process and asks the
person at the terminal about every tool. A headless run has nobody to ask, and a
conductor needs what only the gateway runs (the work ledger, patrol wakes, worker
sessions), so this path drives the running gateway of the current data home the way
the dashboard does, as its owner:

1. mint a short-lived owner token the way ``kirocrew token`` does (``/api/token/local``
   over the peer-verified transport) and exchange it for the session cookie;
2. open one chat slot -- in conductor mode on the agent ``crew_mode.crew_mode_agent``
   resolves, so slot create stamps it the way a Crew Mode chat is stamped;
3. with ``--approval-mode trust``, open THAT slot on Trust (the create's ``start_mode``,
   seeded and audited as the owner's start mode is, so a declared YOLO grant stays
   on); workers it creates inherit it at ``session_create``;
4. send the seed, then poll until the run is done, asks a person, or hits
   ``--timeout`` / ``--budget``. With ``--detach`` the CLI waits only until the
   seed's turn has started, prints the chat and exits: the run is then the
   gateway's, as a chat opened from the dashboard is, and nothing here stops it.

Design: docs/request-for-change/rfc-builtin-eval.md §12. Every request is one the
dashboard owner can already make, the create's ``start_mode`` aside.
"""

from __future__ import annotations

import argparse
import errno
import http.cookies
import json
import math
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from kiro_crew.cli_chat_stdin import STDIN_MESSAGE

#: Exit codes, one per way a run ends (rfc-builtin-eval.md §12.5).
EXIT_DONE = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_ASKED = 3
EXIT_TIMEOUT = 4
EXIT_BUDGET = 5
EXIT_NOT_SIGNED_IN = 6
EXIT_SANDBOX = 7
EXIT_NO_GATEWAY = 8
EXIT_INCOMPLETE = 9
EXIT_INTERRUPTED = 130

STATUS_EXIT = {
    "done": EXIT_DONE,
    "error": EXIT_ERROR,
    "asked": EXIT_ASKED,
    "timeout": EXIT_TIMEOUT,
    "budget": EXIT_BUDGET,
    "not_signed_in": EXIT_NOT_SIGNED_IN,
    "sandbox_refused": EXIT_SANDBOX,
    "no_gateway": EXIT_NO_GATEWAY,
    "incomplete": EXIT_INCOMPLETE,
    "interrupted": EXIT_INTERRUPTED,
    "detached": EXIT_DONE,
}

#: The flags that only mean something with ``--headless``.
HEADLESS_ONLY = (
    "mode",
    "approval_mode",
    "until_done",
    "cwd",
    "folder",
    "title",
    "timeout",
    "budget",
    "json",
    "idle_grace",
    "keep_open",
    "continue_slot",
    "detach",
)
#: The flags that only mean something while the CLI owns the run, so a
#: ``--detach`` run refuses them: it hands the run to the gateway and exits.
_OWNED_RUN_FLAGS = ("until_done", "idle_grace", "timeout", "budget", "keep_open", "continue_slot")
#: What a ``--continue-slot`` key may hold: it goes into request paths.
_SLOT_KEY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-")
#: The longest ``--title`` the run sends: ``POST /api/chat/slots`` keeps ``title[:200]``,
#: so a longer one is refused rather than cut without notice.
_MAX_TITLE = 200

#: Seconds between status reads. Overridable for tests.
POLL_SECS = float(os.environ.get("KIROCREW_HEADLESS_POLL_SECS") or 5.0)
#: The wall cap of a run given no ``--timeout`` (``--timeout 0`` turns it off), so a
#: run that waits on an ask the poller does not recognise still ends.
DEFAULT_TIMEOUT_SECS = 6 * 3600.0
#: How long a finished background agent's result can be held before it reaches its
#: parent: ``subagent_parts.run_limits._RESET_TIMEOUT + _TEARDOWN_REPORT_GRACE``.
_DELIVERY_GRACE_SECS = 60.0
#: How long a ``--detach`` run waits for the agent's first output on its seed (a
#: row, its answer still streaming, or live thinking, :func:`seed_turn_started`)
#: before it gives up and closes the chat. It covers admission, the backend spawn
#: and the wait on the agent's MCP servers, and the agent's first output after them.
_DETACH_START_SECS = 180.0
#: How long each sign-in request waits: as long as ``kirocrew token`` waits for the
#: same mint, since a gateway that is up but busy can take 12-14 s to answer.
_SIGN_IN_TIMEOUT_SECS = 20.0
#: How long a request is asked again while the gateway still brings back the chats it needs,
#: and how often. A chat still missing then has a problem of its own.
_LOADING_WAIT_SECS = 60.0
_LOADING_POLL_SECS = 1.0
#: How long the session list may take: after a start the gateway answers it once every saved
#: chat is back, however long that takes.
_LIST_TIMEOUT_SECS = 300.0
_clock = time.monotonic
_sleep = time.sleep

#: A turn that ends with an option list is asking the person to pick.
_OPTIONS_MARK = "[OPTIONS:"
#: shortcut: sign-in and sandbox failures are read from the text of an ``error`` row,
#: not from a typed error code; upgrade when the row carries one.
_NOT_SIGNED_IN_MARKS = ("not signed in", "not logged in")
_SANDBOX_MARKS = (
    "sandbox backend unavailable",
    "no os-level sandbox backend",
    "sandbox is unavailable",
    "sandbox unavailable",
    "no sandbox backend",
)


class UsageError(Exception):
    """A flag combination the run refuses before touching the gateway."""


class NoGateway(Exception):
    """The gateway for this data home cannot be reached."""


@dataclass
class Options:
    message: str
    mode: str = "chat"
    agent: str = ""
    model: str = ""
    approval_mode: str = ""
    until_done: bool = False
    idle_grace: float = 900.0
    cwd: str = ""
    #: The sidebar folder the new chat is filed in: an id or a path of existing folders.
    folder: str = ""
    #: The new chat's title, instead of ``headless <UTC time>``.
    title: str = ""
    timeout: float = DEFAULT_TIMEOUT_SECS
    budget: float = 0.0
    json: bool = False
    #: On a done run, stop the chat's automation but do not close it.
    keep_open: bool = False
    #: The open chat whose next turn this run sends, instead of opening one.
    continue_slot: str = ""
    #: Return once the seed's turn has started and leave the run to the gateway.
    detach: bool = False
    #: Seconds a detached run waits for the seed turn to start.
    detach_start_secs: float = _DETACH_START_SECS


@dataclass
class Result:
    status: str = "error"
    completed: bool = False
    asks: int = 0
    ask_events: list[dict[str, Any]] = field(default_factory=list)
    wall_s: float = 0.0
    credits: float = 0.0
    mode: str = "chat"
    agent: dict[str, str] = field(default_factory=dict)
    approval_mode: str = "none"
    slot: str = ""
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    transcript: str = ""
    items: dict[str, int] = field(default_factory=dict)
    cwd: str = ""
    error: str = ""
    unclosed: list[str] = field(default_factory=list)
    #: Whether the agent ever answered: a reply in the root chat, or spend. A run
    #: that ends without one never started (a refused chat, a missing agent), so
    #: an eval scores it VOID instead of FAILED.
    started: bool = False

    def to_json(self) -> dict[str, Any]:
        out = dict(self.__dict__)
        out["exit_code"] = STATUS_EXIT.get(self.status, EXIT_ERROR)
        out["wall_s"] = round(self.wall_s, 1)
        out["credits"] = round(self.credits, 4)
        return out


# ---------- options ----------
def options_from_args(args: argparse.Namespace) -> Options:
    """Validate the flags of one headless run; raise :class:`UsageError` on a bad set."""
    message = args.message or ""
    if message == STDIN_MESSAGE:
        # `-m -` reads stdin only on the interactive chat; sent here it would
        # seed an unattended run with the text "-" and drop the piped message.
        raise UsageError("-m - does not read stdin with --headless; use --message-file PATH")
    if getattr(args, "message_file", None):
        if message:
            raise UsageError("give -m or --message-file, not both")
        from kiro_crew.hooks import safe_read_file

        try:
            # The sensitive-path gate: a credential file (or a link to one) is
            # refused before its text could be sent to the model.
            message = safe_read_file(args.message_file)
        except PermissionError as exc:
            raise UsageError(f"cannot read --message-file: {exc}") from None
        except OSError as exc:
            raise UsageError(f"cannot read --message-file: {exc.strerror}") from None
        except UnicodeDecodeError:
            raise UsageError("--message-file must be UTF-8 text") from None
    if not message.strip():
        raise UsageError("--headless needs a seed: -m TEXT or --message-file PATH")
    if message.lstrip()[:1] in ("/", "@"):
        # The gateway refuses it too (headless_marker.apply): its marker opens
        # the turn, so a command or saved prompt would not run.
        raise UsageError("the seed cannot open with / or @ (commands and saved prompts)")
    mode = args.mode or "chat"
    if mode == "conductor" and args.agent:
        # Conductor mode runs the agent `agent.crew_mode_agent` resolves; a hand-picked
        # template passed as --agent would not be the conductor mode under test.
        raise UsageError("--agent cannot be combined with --mode conductor")
    cwd = args.cwd or ""
    if cwd:
        p = Path(cwd)
        if not p.is_absolute() or not p.is_dir():
            raise UsageError("--cwd must be an absolute path to an existing directory")
    for flag in ("timeout", "budget", "idle_grace"):
        value = getattr(args, flag, None)
        # A NaN cap never fires (`x >= nan` is always False) and an infinite one never ends.
        if value is not None and not math.isfinite(value):
            raise UsageError(f"--{flag.replace('_', '-')} must be a finite number")
        if value is not None and value < 0:
            raise UsageError(f"--{flag.replace('_', '-')} must not be negative")
    # No length cap here: the folder resolver refuses an over-long path itself.
    folder = _text_flag(args, "folder")
    title = _text_flag(args, "title", _MAX_TITLE)
    continue_slot = getattr(args, "continue_slot", None) or ""
    if continue_slot and not (len(continue_slot) <= 128 and set(continue_slot) <= _SLOT_KEY_CHARS):
        raise UsageError("--continue-slot must be a slot key (letters, digits, _ . : -)")
    if continue_slot and (args.agent or cwd or args.model or args.approval_mode):
        # The chat keeps the agent, project, model and approval mode it was opened with.
        raise UsageError(
            "--continue-slot takes no --agent, --cwd, --model or --approval-mode: "
            "the chat keeps its own"
        )
    if continue_slot and (folder or title):
        # Both name a chat at its creation; the open chat keeps where it is filed and
        # its title, and a rename or a move is the dashboard's.
        raise UsageError(
            "--continue-slot takes no --folder or --title: they apply to a new chat only"
        )
    detach = bool(getattr(args, "detach", False))
    detach_start_secs = _DETACH_START_SECS
    if detach:
        # Supplied is what counts, a zero (`--timeout 0`) included: each of these
        # parses to None, False or "" when it was not given. Compared by identity,
        # since `0.0 == False` would read a supplied zero as absent.
        def supplied(value: Any) -> bool:
            return value is not None and value is not False and value != ""

        owned = next((f for f in _OWNED_RUN_FLAGS if supplied(getattr(args, f, None))), "")
        if owned:
            # A detached run is the gateway's: no CLI is left to enforce a cap,
            # wait for done or close the chats, so a flag that promises one is refused.
            raise UsageError(
                f"--detach takes no --{owned.replace('_', '-')}: the run is not watched"
            )
        raw_start_secs = os.environ.get("KIROCREW_HEADLESS_DETACH_START_SECS") or ""
        if raw_start_secs:
            try:
                detach_start_secs = float(raw_start_secs)
            except ValueError:
                raise UsageError(
                    "KIROCREW_HEADLESS_DETACH_START_SECS must be a positive finite number"
                ) from None
            if not math.isfinite(detach_start_secs) or detach_start_secs <= 0:
                raise UsageError(
                    "KIROCREW_HEADLESS_DETACH_START_SECS must be a positive finite number"
                )
    return Options(
        message=message,
        mode=mode,
        agent=args.agent or "",
        model=args.model or "",
        approval_mode=args.approval_mode or "",
        until_done=bool(args.until_done),
        idle_grace=900.0 if args.idle_grace is None else float(args.idle_grace),
        cwd=cwd,
        folder=folder,
        title=title,
        timeout=DEFAULT_TIMEOUT_SECS if args.timeout is None else float(args.timeout),
        budget=float(args.budget or 0),
        json=bool(args.json),
        keep_open=bool(getattr(args, "keep_open", False)),
        continue_slot=continue_slot,
        detach=detach,
        detach_start_secs=detach_start_secs,
    )


def _text_flag(args: argparse.Namespace, name: str, limit: int | None = None) -> str:
    """``--<name>`` stripped: refused when given empty, over *limit* or with a control character."""
    raw = getattr(args, name, None)
    if raw is None:
        return ""
    value = str(raw).strip()
    if not value:
        raise UsageError(f"--{name} must not be empty")
    if limit is not None and len(value) > limit:
        raise UsageError(f"--{name} must be at most {limit} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise UsageError(f"--{name} must not contain control characters (a newline, a tab)")
    return value


def resolve_folder(client: "GatewayClient", ref: str) -> tuple[str, str]:
    """``(folder_id, error)`` for ``--folder``, against the gateway's folder tree.

    Resolved by the folder tools' own chokepoint, as ``session_create``'s ``folder``
    is, but read-only: an unknown folder is an error, never created, so the chat is
    not filed somewhere the caller did not name.
    """
    # Imported here: the module brings the MCP client helpers, which only a run with
    # --folder needs.
    from kiro_crew.mcp_dashboard import _resolve_chat_folder_id

    rows = client.call("GET", "/api/chat/folders")
    if not isinstance(rows, list):
        return "", "could not read the sidebar folders"
    folder_id, err = _resolve_chat_folder_id(ref, [r for r in rows if isinstance(r, dict)])
    if err:
        return "", f"--folder: {err}"
    if not folder_id:
        # "root" or "/" name the top level, which is where a chat with no --folder goes.
        return "", "--folder names the top level; leave --folder out for that"
    return folder_id, ""


def refuse_headless_flags_without_headless(args: argparse.Namespace) -> str:
    """The first headless-only flag set without ``--headless``, or ``""``."""
    defaults = {"mode": None, "idle_grace": None}
    for name in HEADLESS_ONLY:
        value = getattr(args, name, None)
        if value not in (None, False, "", 0) and value != defaults.get(name, None):
            return "--" + name.replace("_", "-")
    if getattr(args, "message_file", None):
        return "--message-file"
    return ""


# ---------- conductor agent ----------
def resolve_conductor_agent(cfg: Any, gateway_resolved: str = "") -> dict[str, str]:
    """The agent conductor mode runs, and where that name came from.

    The name is the one the GATEWAY resolves (``crew_mode_agent`` in
    ``GET /api/agents/catalog``, which is ``crew_mode.crew_mode_agent`` in that
    process): a configured name the migration found unusable is replaced by the
    conductor last applied only in the gateway's memory (``set_unusable``), so this
    process alone would send the unusable name. Without a gateway answer it falls back
    to ``crew_mode.crew_mode_agent(cfg)`` here. Source: ``default`` (nothing
    configured), ``config`` (the configured name), ``fallback`` (it was replaced).
    """
    from kiro_crew import crew_mode

    configured = crew_mode.configured_crew_mode_agent(cfg)
    resolved = gateway_resolved or crew_mode.crew_mode_agent(cfg)
    raw = getattr(getattr(cfg, "agent", None), "crew_mode_agent", "")
    raw = raw.strip() if isinstance(raw, str) else ""
    if resolved != configured:
        source = "fallback"
    elif not raw or raw == crew_mode.DEFAULT_CREW_MODE_AGENT:
        source = "default"
    else:
        source = "config"
    return {"name": resolved, "source": source, "configured": configured}


# ---------- gateway client ----------
class _StillLoading(RuntimeError):
    """The gateway did nothing: chats the request needs are not back since its start."""


def _says_loading(status: int, detail: str) -> bool:
    """Whether a refused request's body *detail* says so."""
    if status != 409:
        return False
    try:
        body = json.loads(detail)
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("code") == "session_loading"


class GatewayClient:
    """Owner requests to the local gateway over the peer-verified transport."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._cookie = ""
        self._token = ""

    def _open(self, req: urllib.request.Request, timeout: float, operation: str):
        from kiro_crew import cli_server_peer as peer

        return peer._owner_verified_secret_urlopen(req, self.port, timeout, operation=operation)

    @property
    def base(self) -> str:
        from kiro_crew import cli_server_peer as peer

        return f"http://{peer.loopback_url_host(self.port)}:{self.port}"

    def sign_in(self) -> None:
        """Mint a one-minute owner link token and trade it for the session cookie."""
        from kiro_crew import cli_server_peer as peer
        from kiro_crew.config.loader import read_local_secret

        secret = read_local_secret(self.port, dial_host=peer.loopback_dial_host(self.port))
        if not secret:
            raise NoGateway(f"no gateway secret for port {self.port}")
        try:
            mint = urllib.request.Request(
                f"{self.base}/api/token/local?ttl=1m", headers={"X-Local-Secret": secret}
            )
            with self._open(mint, _SIGN_IN_TIMEOUT_SECS, "cli_headless_token") as resp:
                self._token = json.loads(resp.read())["token"]
            prime = urllib.request.Request(
                f"{self.base}/api/status?token={urllib.parse.quote(self._token, safe='')}"
            )
            with self._open(prime, _SIGN_IN_TIMEOUT_SECS, "cli_headless_session") as resp:
                jar = http.cookies.SimpleCookie()
                for raw in resp.headers.get_all("Set-Cookie") or []:
                    jar.load(raw)
                name = f"mc_token_{self.port}"
                self._cookie = f"{name}={jar[name].value}" if name in jar else ""
        except urllib.error.HTTPError as exc:
            # A gateway that answered and refused is a real failure, not an absent one.
            raise RuntimeError(
                f"gateway on port {self.port} refused sign-in: HTTP {exc.code}"
            ) from None
        except (urllib.error.URLError, OSError) as exc:
            raise NoGateway(f"gateway on port {self.port} not reachable: {exc}") from None

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 60) -> Any:
        """One owner request; JSON answer.

        Asked again, for :data:`_LOADING_WAIT_SECS`, while the answer is
        ``409 session_loading``: the chats the request needs are there, the gateway still
        brings them back, and it did nothing.
        """
        deadline = _clock() + _LOADING_WAIT_SECS
        while True:
            try:
                return self._send(method, path, body, timeout)
            except _StillLoading:
                if _clock() >= deadline:
                    raise
                _sleep(_LOADING_POLL_SECS)

    def _send(self, method: str, path: str, body: dict | None, timeout: float) -> Any:
        """:meth:`call`, once. Re-signs once when the session lapsed.

        The session cookie lives as long as the one-minute sign-in token, so a run
        longer than that re-signs on every lapse. The gateway answers a lapsed
        credential on ``/api/`` with 403 and ``X-Auth-Required: true``, not 401. Its other
        auth refusals carry the same header, so a real one costs one extra sign-in and is
        then raised; a 403 without the header is raised at once.
        """
        for attempt in (0, 1):
            url = self.base + path
            if not self._cookie:
                url += (
                    ("&" if "?" in path else "?")
                    + "token="
                    + urllib.parse.quote(self._token, safe="")
                )
            req = urllib.request.Request(
                url,
                method=method,
                data=json.dumps(body).encode() if body is not None else None,
                headers={
                    "Content-Type": "application/json",
                    **({"Cookie": self._cookie} if self._cookie else {}),
                },
            )
            try:
                with self._open(req, timeout, "cli_headless") as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                lapsed = exc.code == 401 or (
                    exc.code == 403
                    and exc.headers is not None
                    and exc.headers.get("X-Auth-Required") == "true"
                )
                if lapsed and attempt == 0:
                    self.sign_in()
                    continue
                detail = exc.read(2000).decode(errors="replace")
                refused = _StillLoading if _says_loading(exc.code, detail) else RuntimeError
                raise refused(f"{method} {path}: HTTP {exc.code} {detail[:300]}") from None
            except (urllib.error.URLError, OSError) as exc:
                raise NoGateway(f"lost the gateway on port {self.port}: {exc}") from None
        raise RuntimeError(f"{method} {path}: session could not be renewed")


# ---------- reading the run ----------
def transcript_path(slot: str) -> Path:
    from kiro_crew.config.paths import data_home

    return Path(data_home()) / "sessions" / f"dashboard_{slot}.jsonl"


def usage_credits(slots: set[str], since: float) -> float:
    """The credits the per-turn usage store holds for *slots*' turns since *since*.

    Read from the usage rows (``<data home>/usage/tokens``) every billed turn writes
    when it ends, whether or not it left a reply. A transcript's ``meta.turn_stats``
    is not enough: it sits on the turn's reply row, so a turn that ends on tool calls
    with no reply (a conductor turn that stops after ``autonudge_stop``) has no
    footer and its credits were missed. The window starts at the run's own start, so
    a run of any length keeps every turn it paid for. The read is
    ``usage_rows.slot_turn_rows``, outside ``kiro_crew.dashboard.handlers``, so counting
    a run's credits does not import that package.
    """
    from kiro_crew.usage_rows import slot_turn_rows

    days = max(time.time() - since, 0.0) / 86400
    return sum(float(row.get("credits", 0.0)) for k in slots for row in slot_turn_rows(k, days))


def ledger_items(client: "GatewayClient", slot: str) -> list[dict[str, Any]]:
    """The work-ledger items of a conductor slot, from the gateway's board read.

    ``GET /api/crew-board?conductor=KEY`` is the owner's read of a conductor's ledger
    (the Crew page's), so the store is never opened from this process. Before the
    conductor writes its first item the gateway answers ``no_ledger``: no items yet.
    """
    try:
        board = client.call("GET", f"/api/crew-board?conductor={urllib.parse.quote(slot)}")
    except RuntimeError as exc:
        if "no_ledger" in str(exc):
            return []
        raise
    items = (board or {}).get("items") if isinstance(board, dict) else None
    return [i for i in items or [] if isinstance(i, dict)]


def item_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    from kiro_crew.dashboard.conductor_mode_run import item_counts as counts

    open_items, _accepted, _not_done = counts(i.get("state") for i in items)
    return {"total": len(items), "terminal": len(items) - open_items, "open": open_items}


def worker_slots(items: list[dict[str, Any]]) -> set[str]:
    out = set()
    for item in items:
        key = item.get("worker_session_key")
        if isinstance(key, str) and key:
            out.add(key.split(":", 1)[1] if key.startswith("dashboard:") else key)
    return out


def turn_busy(row: dict[str, Any]) -> bool:
    """Whether the chat's own turn is in flight (its background agents aside).

    The ask checks read this: a turn that ended on a choice list asks a person even
    while an agent it started still runs.
    """
    return bool(row.get("running") or row.get("preparing") or row.get("compacting"))


def busy(row: dict[str, Any]) -> bool:
    """Whether the chat or its background work is still going; the run is not done."""
    return bool(
        turn_busy(row)
        or row.get("subagents_running")
        # Background work the gateway accepted but holds for capacity is still the run's.
        or row.get("subagents_queued")
    )


def owns_work(detail: dict[str, Any]) -> bool:
    """Whether the chat's slot read says it still owns work past its own turn.

    ``activity`` names that work, a finished agent whose report has not reached
    the chat yet included. It is read as ``session_status`` reads it: execution
    (an unreadable probe counts) or a queued agent. A loop between its checks
    (``automation``) is not the run's work, and an older gateway omits the field.
    """
    # Deferred, as ``_turn_role`` defers its dashboard imports: only a poll reads it.
    from kiro_crew.dashboard.session_activity import session_execution_active

    activity = detail.get("activity")
    if not isinstance(activity, list):
        return False
    kinds = tuple(activity)
    return session_execution_active(kinds) or "subagents_queued" in kinds


def last_agent_turn(messages: list[dict[str, Any]]) -> tuple[str, str]:
    """``(role, text)`` of the last row after the newest user row, else ``("", "")``.

    A harness advisory notice (``is_harness_advisory_row``) is how a turn that a
    harness hook ended with only an advisory shows its output, so it reads as the
    turn's answer. The runner's empty-response notice (``EMPTY_TURN_NOTICE_KIND``)
    reads as an error: once the chat is idle, it is how a turn that gave up on an
    empty reply ends. Other notices are not turn output. The text-less row a turn's
    file changes ride on is read past to the row that ended its turn, unless a later
    turn's row comes first.
    """
    from kiro_crew.dashboard.system_notices import TURN_ROW_ROLES, is_file_changes_row

    # The row a turn's file changes ride on, read past to the row that ended its turn.
    files_row: dict[str, Any] | None = None
    for msg in reversed(messages or []):
        if files_row is None and is_file_changes_row(msg):
            files_row = msg
            continue
        role = _turn_role(msg)
        if role in ("assistant", "error", "system"):
            content = msg.get("content")
            return role, content if isinstance(content, str) else json.dumps(content)
        if role == "user":
            break
        if files_row is not None and role in TURN_ROW_ROLES:
            break  # a later turn (a tool row, no opener) ended quietly on it
    return ("assistant", "") if files_row is not None else ("", "")


#: The rows only an agent that ran writes for its turn: its answer, the slot read's
#: ``streaming`` row of that answer while it is still being written, its tool steps,
#: and the asks its event stream raises for a person (a ``permission`` row before a
#: tool step, an ``elicitation`` row for an MCP server's question), either of which
#: can be the stream's first event.
_AGENT_RAN_ROLES = frozenset(
    {"assistant", "streaming", "tool", "tool_call", "tool_result", "permission", "elicitation"}
)


def seed_turn_started(detail: dict[str, Any]) -> bool:
    """Whether one slot read shows the agent running the newest user row's turn.

    The evidence is the agent's own output: a row in :data:`_AGENT_RAN_ROLES` after
    the newest user row (a ``streaming`` row only with text), or the live
    ``thinking`` the read carries while a turn task streams it. ``running`` and
    ``activity`` are not evidence: the slot reads
    as running (``activity`` as ``admission`` or ``turn``) from the moment the
    gateway accepts the turn, through the backend spawn, its handshake and the MCP
    readiness wait, and a turn that fails there writes its error row only later.
    """
    if detail.get("thinking"):
        return True
    for msg in reversed(detail.get("messages") or []):
        role = _turn_role(msg)
        if role == "user":
            return False
        if role == "streaming" and not msg.get("content"):
            continue
        if role in _AGENT_RAN_ROLES:
            return True
    return False


def newest_user_text(messages: list[dict[str, Any]]) -> str:
    """The text of the newest user row, or ``""``."""
    for msg in reversed(messages or []):
        if _turn_role(msg) == "user":
            content = msg.get("content")
            return content if isinstance(content, str) else json.dumps(content)
    return ""


def _turn_role(msg: dict[str, Any]) -> Any:
    """The role *msg* plays in a turn's output (see :func:`last_agent_turn`)."""
    from kiro_crew.dashboard.chat_utils_injected_rows import EMPTY_TURN_NOTICE_KIND
    from kiro_crew.dashboard.system_notices import is_harness_advisory_row, is_system_notice

    role = msg.get("role")
    meta = msg.get("meta")
    if is_system_notice(role, meta):
        return "notice"  # an auto-compaction line under an error row is not the turn's answer
    if role == "notice" and is_harness_advisory_row(msg):
        return "assistant"
    if role == "notice" and isinstance(meta, dict):
        return "error" if meta.get("kind") == EMPTY_TURN_NOTICE_KIND else role
    return role


def agent_replied(messages: list[dict[str, Any]]) -> bool:
    """Whether any row of *messages* is an agent's answer."""
    return any(_turn_role(msg) == "assistant" for msg in messages or [])


def classify_failure(text: str) -> str:
    """For a turn that ended in an ``error`` row: which failure it names.

    ``not_signed_in`` / ``sandbox_refused`` when the error says so, else ``error``.
    Only error rows are read, so an agent reply that merely quotes these words is not
    a failure. shortcut: the gateway's error text is matched, not a typed code;
    switch to the code when the error row carries one.
    """
    low = text.lower()
    if any(m in low for m in _NOT_SIGNED_IN_MARKS):
        return "not_signed_in"
    if any(m in low for m in _SANDBOX_MARKS):
        return "sandbox_refused"
    return "error"


def asks_now(
    rows: dict[str, dict[str, Any]],
    run_slots: set[str],
    cards: list[dict[str, Any]],
    root_text: str,
    root_idle: bool,
    root: str = "",
    work_goes_on: bool = False,
) -> list[dict[str, str]]:
    """Every way the run is waiting for a person at this read.

    With *work_goes_on* a list of one choice ("Keep going") is not an ask: it leaves
    nothing to decide, and the run's own work goes on without an answer.
    """
    events = []
    for key in sorted(run_slots):
        row = rows.get(key) or {}
        if row.get("pending_approval"):
            info = row.get("pending_approval_info")
            tool = info.get("tool") if isinstance(info, dict) else ""
            events.append({"kind": "approval", "slot": key, "text": str(tool or "")})
        if row.get("needs_input"):
            events.append({"kind": "question", "slot": key, "text": ""})
        if key != root and not turn_busy(row) and row.get("has_options"):
            # A child chat's idle turn that ends in a choice list, as the gateway
            # projects it (the root's own text is parsed below).
            options = row.get("options") or []
            choices = " | ".join(str(o) for o in options)
            if not (work_goes_on and len(options) == 1):
                events.append({"kind": "options", "slot": key, "text": choices[:300]})
    for card in cards:
        key = card.get("slot") or card.get("slot_key") or ""
        if key in run_slots and not any(
            e["slot"] == key and e["kind"] == "question" for e in events
        ):
            questions = card.get("questions")
            first = questions[0] if isinstance(questions, list) and questions else {}
            text = first.get("question") if isinstance(first, dict) else ""
            events.append({"kind": "question", "slot": key, "text": str(text or "")[:300]})
    if root_idle and len(_parse_options(root_text)) > (1 if work_goes_on else 0):
        events.append({"kind": "options", "slot": "", "text": root_text[-300:]})
    return events


def _parse_options(text: str) -> list[str]:
    """The choices of the turn's last ``[OPTIONS: ...]`` line, via the dashboard's parser."""
    if _OPTIONS_MARK not in text:
        return []
    from kiro_crew.dashboard.state import _parse_options as parse

    return parse(text)


def descendant_slots(rows: dict[str, dict[str, Any]], roots: set[str]) -> set[str]:
    """*roots* plus every chat the gateway saw one of them create, transitively.

    ``created_by`` names the creating slot; only rows whose lineage this gateway minted
    (``lineage_minted``) count, so a transcript that names a creator is not trusted.
    """
    out = set(roots)
    grew = True
    while grew:
        grew = False
        for key, row in rows.items():
            parent = str(row.get("created_by") or "")
            parent = parent.split(":", 1)[1] if parent.startswith("dashboard:") else parent
            if key not in out and row.get("lineage_minted") and parent in out:
                out.add(key)
                grew = True
    return out


@dataclass
class Spawns:
    """The run's finished background agents: credits, and when each was first seen done."""

    credits: dict[str, float] = field(default_factory=dict)
    done_at: dict[str, float] = field(default_factory=dict)
    #: Already-finished agents excluded from spend, not roots of this run's ownership.
    seen: set[str] = field(default_factory=set)

    def delivering(self, now: float, grace: float) -> bool:
        """Whether an agent finished so recently that its result may still be on its way.

        The gateway holds a finished run's report while its session teardown runs
        (``subagent_manager.terminal``, at most ``_RESET_TIMEOUT +
        _TEARDOWN_REPORT_GRACE``), and only then wakes the parent with it; closing the
        parent in that window drops the result. The root chat's slot read says so
        (:func:`owns_work`); the poll reads no other chat's slot read, and an older
        gateway omits the field. shortcut: a fixed window from first seeing the run
        done, for every chat of the run; read each chat's ``activity`` instead.
        """
        return any(now - t < grace for t in self.done_at.values())


def spawn_credits(client: GatewayClient, slots: set[str], settled: Spawns) -> float:
    """Credits of finished background agents (``spawn_run``) the run's chats started.

    ``GET /api/spawn`` names each run's parent: a chat, or another run
    (``subagent:<id>``), so a run's own runs count too. A finished run's credits come
    from ``GET /api/spawn/{id}``, read once and kept in *settled*, because a
    delivered run leaves the list after its grace window. A run's credits are its
    own process's metering, so they do not overlap the parent's.
    shortcut: a run's credits are known when it ends (and a chat turn's when that
    turn ends), so a budget can be passed by what is still running; count live
    spend when the gateway publishes a running total.
    """
    try:
        agents = (client.call("GET", "/api/spawn") or {}).get("agents") or []
        parents = {str(a.get("id") or ""): _spawn_parent(a) for a in agents if a.get("id")}
        # A run's own runs (`subagent:<id>` parent) are the run's too, transitively.
        owned: set[str] = set()
        grew = True
        while grew:
            grew = False
            for agent_id, parent in parents.items():
                mine = parent in slots or parent in owned or parent in settled.credits
                if agent_id not in owned and mine:
                    owned.add(agent_id)
                    grew = True
        for agent in agents:
            agent_id = str(agent.get("id") or "")
            if (
                agent.get("done")
                and agent_id in owned
                and agent_id not in settled.credits
                and agent_id not in settled.seen
            ):
                credits = (client.call("GET", f"/api/spawn/{agent_id}") or {}).get("credits")
                if isinstance(credits, bool) or not isinstance(credits, (int, float)):
                    credits = 0.0
                settled.credits[agent_id] = float(credits)
                settled.done_at[agent_id] = time.time()
    except Exception:  # noqa: BLE001 - a failed read keeps what is already counted
        pass
    return sum(settled.credits.values())


def run_spend(client: GatewayClient, slots: set[str], since: float, settled: Spawns) -> float:
    """The run's credits: its chats' finished turns plus its finished background agents.

    Both halves use the same chat set, so the agents of a chat closed between two
    polls (found only from its transcript) count as well.
    """
    chats = spend_slots(slots, since)
    spent = usage_credits(chats, since)
    return spent + spawn_credits(client, chats, settled)


def _spawn_parent(agent: dict[str, Any]) -> str:
    """A ``GET /api/spawn`` row's parent as a slot key or a run id."""
    parent = str(agent.get("parent") or "")
    for prefix in ("dashboard:", "subagent:"):
        if parent.startswith(prefix):
            return parent[len(prefix) :]
    return parent


def spend_slots(roots: set[str], since: float) -> set[str]:
    """*roots* plus every chat whose saved transcript names one of them as creator.

    For the spend total only: a worker created and closed between two polls is gone
    from the live slot list, but its transcript stays in the data home with
    ``created_by`` on its metadata line. Only transcripts written since the run began
    are read, and only their first lines. ``created_by`` there is a claim, so it can
    only add spend, which stops a run sooner, never later.
    """
    sessions = transcript_path("x").parent
    try:
        files = [f for f in sessions.glob("dashboard_*.jsonl") if f.stat().st_mtime >= since]
    except OSError:
        return set(roots)
    creators: dict[str, str] = {}
    for f in files:
        key = f.name[len("dashboard_") : -len(".jsonl")]
        try:
            with f.open(encoding="utf-8", errors="replace") as fh:
                head = [fh.readline() for _ in range(3)]
        except OSError:
            continue
        for line in head:
            try:
                meta = json.loads(line)
            except ValueError:
                continue
            if isinstance(meta, dict) and meta.get("_type") == "metadata":
                parent = str(meta.get("created_by") or "")
                creators[key] = (
                    parent.split(":", 1)[1] if parent.startswith("dashboard:") else parent
                )
                break
    out = set(roots)
    grew = True
    while grew:
        grew = False
        for key, parent in creators.items():
            if key not in out and parent in out:
                out.add(key)
                grew = True
    return out


def ledger_asks(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Items the board reads as waiting on the person (``awaits_person``), or with the
    conductor's current ask record (a ``human_approval`` item it asks about after a
    ``done``). The board sends ``ask`` only while it is current, so an item whose newer
    report the main chat is still checking is neither."""
    out = []
    for item in items:
        ask = item.get("ask")
        if item.get("awaits_person") or (isinstance(ask, dict) and item.get("state") == "open"):
            text = (ask.get("what") or "") if isinstance(ask, dict) else ""
            out.append(
                {
                    "kind": "needs_human",
                    "slot": "",
                    "text": str(text or item.get("title", ""))[:300],
                }
            )
    return out


def _progress(poll_n: int, res: Result, any_busy: bool) -> None:
    """One stderr line per status read, so a caller can see the run is alive."""
    print(
        f"headless: poll={poll_n} busy={int(any_busy)} items_open={res.items.get('open', 0)} "
        f"items_total={res.items.get('total', 0)} wall_s={round(res.wall_s, 1)}",
        file=sys.stderr,
        flush=True,
    )


# ---------- the run ----------
def run(
    opts: Options,
    client: GatewayClient,
    cfg: Any,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    poll_secs: float | None = None,
) -> Result:
    poll = POLL_SECS if poll_secs is None else poll_secs
    res = Result(mode=opts.mode, approval_mode=opts.approval_mode or "none", cwd=opts.cwd)
    t0 = clock()
    remote = getattr(getattr(cfg, "work_ledger", None), "remote_dispatch", False) is True
    if remote and not opts.detach:
        # A worker placed on a remote crew is reachable only through the conductor's
        # own session tools, so this CLI could not stop it on timeout or budget.
        # shortcut: refused while `work_ledger.remote_dispatch` is on (read once, at
        # start); stop peer workers through the hub when headless runs need crews.
        res.error = (
            "headless runs need work_ledger.remote_dispatch off: remote workers cannot be stopped"
        )
        return res
    client.sign_in()
    if opts.mode == "conductor":
        catalog = client.call("GET", "/api/agents/catalog") or {}
        res.agent = resolve_conductor_agent(cfg, str(catalog.get("crew_mode_agent") or ""))
        agent, agent_kind = res.agent["name"], "template"
    else:
        agent, agent_kind = opts.agent, ""
        res.agent = {
            "name": opts.agent,
            "source": "flag" if opts.agent else "default",
            "configured": "",
        }

    if opts.continue_slot:
        return _continue(opts, client, res, t0, clock, sleep, poll)
    create: dict[str, Any] = {
        "title": opts.title or "headless " + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    }
    if opts.folder:
        # Resolved before the create, so an unknown folder opens no chat at all.
        folder_id, folder_error = resolve_folder(client, opts.folder)
        if folder_error:
            res.error = folder_error
            return res
        create["folder_id"] = folder_id
    if agent:
        create["agent"] = agent
    if agent_kind:
        create["agent_kind"] = agent_kind
    if opts.cwd:
        # The run sets the project itself right after the create (`--cwd`), so the
        # owner's `session_folder_root` must not mint a folder it would abandon.
        create["no_session_folder"] = True
    if opts.approval_mode == "trust":
        # Seeded at create: `POST /api/chat/mode` is a person's pick, which ends a
        # declared YOLO grant on every chat.
        create["start_mode"] = "trust"
    slot = client.call("POST", "/api/chat/slots", create)
    res.slot = str(slot.get("key") or "")
    if not res.slot:
        res.error = "slot create returned no key"
        return res
    res.transcript = str(transcript_path(res.slot))
    run_slots = {res.slot}
    # Wall clock, for the transcripts' mtimes (``clock`` is monotonic); a minute of slack.
    since = time.time() - 60
    settled = Spawns()
    # From here the run owns a chat: any way out stops what it started, so a trusted
    # chat or its workers never keep running and spending after the CLI exits.
    return _own_run(
        client,
        res,
        run_slots,
        since,
        settled,
        lambda: _seed_and_poll(
            opts, client, res, slot, run_slots, t0, clock, sleep, poll, since, settled
        ),
    )


def _continue(
    opts: Options,
    client: GatewayClient,
    res: Result,
    t0: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    poll: float,
) -> Result:
    """Send the seed as the next turn of the open chat ``--continue-slot`` names, then poll.

    The chat keeps its agent, project, model and approval mode. Spend counts from
    this run's own start, with no slack, and every background agent already finished
    is excluded from spend without establishing ownership, so a turn or agent the
    earlier run paid for is not counted again.
    """
    res.slot = opts.continue_slot
    res.transcript = str(transcript_path(res.slot))
    # Raises (HTTP 404) when the chat is gone: nothing of this run exists yet to stop.
    detail = client.call("GET", f"/api/chat/slots/{urllib.parse.quote(res.slot)}") or {}
    if isinstance(detail.get("agent"), str) and detail["agent"]:
        res.agent["name"] = detail["agent"]
    run_slots = {res.slot}
    since = time.time()
    settled = Spawns()
    try:
        agents = (client.call("GET", "/api/spawn") or {}).get("agents") or []
    except Exception:  # noqa: BLE001 - no list: nothing earlier to set aside
        agents = []
    for agent in agents:
        if agent.get("done") and agent.get("id"):
            settled.seen.add(str(agent["id"]))
    baseline = (
        item_counts(ledger_items(client, res.slot))["total"] if opts.mode == "conductor" else 0
    )

    def send_and_poll() -> Result:
        client.call(
            "POST",
            "/api/chat?ws=1",
            {
                "message": opts.message,
                "slot": res.slot,
                "agent": "",
                "unattended": True,
                "run_id": res.run_id,
            },
        )
        return _poll(opts, client, res, run_slots, t0, clock, sleep, poll, since, settled, baseline)

    return _own_run(client, res, run_slots, since, settled, send_and_poll)


def _own_run(
    client: GatewayClient,
    res: Result,
    run_slots: set[str],
    since: float,
    settled: Spawns,
    body: Callable[[], Result],
) -> Result:
    """Run *body* on a chat the run owns: any way out stops what it started."""
    held = _hold_stop_signals()
    try:
        res = body()
    except KeyboardInterrupt:
        _quiet_stop_signals()
        res = _stop(client, run_slots, res, "interrupted")
    except NoGateway as exc:
        _quiet_stop_signals()
        res.error = str(exc)
        res = _stop(client, run_slots, res, "no_gateway")
    except Exception as exc:  # noqa: BLE001 - every failure ends the run cleanly
        _quiet_stop_signals()
        res.error = f"{type(exc).__name__}: {exc}"[:500]
        res = _stop(client, run_slots, res, "error")
    finally:
        for sig, handler in held.items():
            signal.signal(sig, handler)
    # Closing a chat saves the stopped turn's usage, and `_stop` may have found
    # more chats: count the spend again now that it is all on disk.
    res.credits = max(res.credits, run_spend(client, run_slots, since, settled))
    # From the final count: a turn's spend is written only when it ends or is stopped.
    res.started = res.started or res.credits > 0
    return res


def _raise_interrupt(signum: int, frame: Any) -> None:
    _quiet_stop_signals()
    raise KeyboardInterrupt


def _quiet_stop_signals() -> None:
    """Ignore further held hangups and SIGTERMs, so a second one cannot cut `_stop` short.

    A closed terminal can deliver SIGHUP more than once (the shell, then the kernel).
    `_own_run` puts the original handlers back once its stop has run.
    """
    for name in ("SIGHUP", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is not None and signal.getsignal(sig) is _raise_interrupt:
            signal.signal(sig, signal.SIG_IGN)


def _hold_stop_signals() -> dict[int, Any]:
    """Make a hangup (closed terminal) or SIGTERM end the run the way Ctrl-C does.

    Their default action ends the process at once, so the run's chats and workers
    would keep running. Only a signal still at its default is taken: one inherited
    as ignored (``nohup``) stays ignored. Returns the handlers to put back; none off
    the main thread, where Python cannot set a handler.
    """
    if threading.current_thread() is not threading.main_thread():
        return {}
    held: dict[int, Any] = {}
    for name in ("SIGHUP", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is not None and signal.getsignal(sig) is signal.SIG_DFL:
            held[sig] = signal.signal(sig, _raise_interrupt)
    return held


def _seed_and_poll(
    opts: Options,
    client: GatewayClient,
    res: Result,
    slot: dict[str, Any],
    run_slots: set[str],
    t0: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    poll: float,
    since: float,
    settled: Spawns,
) -> Result:
    created_agent = str(slot.get("agent") or "")
    if opts.mode == "conductor":
        if not slot.get("crew_mode_agent"):
            res.error = f"slot {res.slot} did not open in conductor mode (agent {created_agent!r})"
            return _stop(client, run_slots, res, "error")
        if created_agent and created_agent != res.agent["name"]:
            res.agent = {
                "name": created_agent,
                "source": "fallback",
                "configured": res.agent["configured"],
            }
    elif created_agent:
        res.agent["name"] = created_agent
    if opts.approval_mode == "trust" and slot.get("trust") is not True:
        why = (
            "the approval_modes policy does not allow it"
            if slot.get("default_mode_refused") == "policy"
            else "the gateway did not apply it"
        )
        res.error = f"slot {res.slot} did not open in Trust: {why}"
        return _stop(client, run_slots, res, "error")
    if opts.cwd:
        # The chat's own project, not a folder: a folder per run would outlive it
        # and fill the owner's folder cap.
        client.call("POST", f"/api/chat/slots/{res.slot}/project", {"project": opts.cwd})
    if opts.model:
        client.call("POST", f"/api/chat/slots/{res.slot}/model", {"model": opts.model})
    client.call(
        "POST",
        "/api/chat?ws=1",
        {
            "message": opts.message,
            "slot": res.slot,
            "agent": created_agent,
            # The gateway opens this turn with its own `[headless run cli:<id>]`
            # marker: nobody is at the dashboard, so a conductor skips its plan gate.
            "unattended": True,
            "run_id": res.run_id,
        },
    )
    if opts.detach:
        seed_t0 = clock()
        return _detach(
            client,
            res,
            run_slots,
            t0,
            seed_t0,
            clock,
            sleep,
            poll,
            opts.detach_start_secs,
        )
    return _poll(opts, client, res, run_slots, t0, clock, sleep, poll, since, settled)


def _detach(
    client: GatewayClient,
    res: Result,
    run_slots: set[str],
    t0: float,
    seed_t0: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    poll: float,
    start_secs: float,
) -> Result:
    """Hand the started run to the gateway and return without owning it.

    The seed's turn must be seen starting first (:func:`seed_turn_started`: the
    agent wrote a row for it or is streaming its thinking), so a refused seed is
    reported once its chat is idle, as is one that fails before the agent runs
    (backend spawn, sign-in, MCP readiness). Its chat is stopped and closed while
    this run still owns it. Once the turn has started nothing here stops or closes
    anything: the chat runs on the gateway as one opened from the dashboard does,
    its own loops and wakes keep it going, and the person stops it from the dashboard.
    """
    while True:
        sleep(poll)
        res.wall_s = clock() - t0
        # One read: its rows and its thinking are the same moment, so a turn that
        # is refused between two reads cannot pass as started.
        detail = client.call("GET", f"/api/chat/slots/{res.slot}") or {}
        role, text = last_agent_turn(detail.get("messages") or [])
        if seed_turn_started(detail):
            res.status = "detached"
            res.started = True
            return res
        if not turn_busy(detail) and role in ("error", "system") and text:
            # Once the same slot read is idle, the gateway refused or failed the seed.
            res.error = text[:300]
            return _stop(client, run_slots, res, classify_failure(text))
        if clock() - seed_t0 >= start_secs:
            res.error = f"the seed's turn did not start within {start_secs:g} s"
            return _stop(client, run_slots, res, "error")


def _poll(
    opts: Options,
    client: GatewayClient,
    res: Result,
    run_slots: set[str],
    t0: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    poll: float,
    since: float,
    settled: Spawns,
    baseline_items: int | None = None,
) -> Result:
    """Poll the run until it is done, asks a person, or meets a cap.

    *baseline_items* is set on a ``--continue-slot`` run: the conductor items the
    chat already had. Its earlier answer is not this turn's (only a turn after the
    newest user row that carries this run's marker counts), and its earlier items
    are all finished, so the conductor is done only once this turn added an item or
    reopened one, and none is open.
    """
    idle_since: float | None = None
    poll_n = 0
    saw_open = False
    marker = f"[headless run cli:{res.run_id}]"

    def done() -> Result:
        return _stop(client, run_slots, res, "done", keep_open=opts.keep_open)

    def asked(events: list[dict[str, str]]) -> Result:
        res.asks += len(events)
        res.ask_events.extend(dict(e, t_s=str(round(res.wall_s, 1))) for e in events)
        return _stop(client, run_slots, res, "asked")

    while True:
        sleep(poll)
        poll_n += 1
        now = clock()
        res.wall_s = now - t0
        # crew=all: an owner's plain slot list hides Crew Mode workers (crew_mode.list_view).
        rows = _slot_rows(client)
        items = ledger_items(client, res.slot) if opts.mode == "conductor" else []
        res.items = item_counts(items) if opts.mode == "conductor" else {}
        # Ledger workers, and every chat the run's chats created (session_create),
        # in both modes: their activity, asks, credits and stops are the run's.
        run_slots |= descendant_slots(rows, run_slots | worker_slots(items))
        any_busy = any(busy(rows.get(k) or {}) for k in run_slots)
        detail = client.call("GET", f"/api/chat/slots/{res.slot}")
        root_owns_work = owns_work(detail or {})
        messages = (detail or {}).get("messages") or []
        role, root_text = last_agent_turn(messages)
        if baseline_items is not None and marker not in newest_user_text(messages):
            role, root_text = "", ""  # this run's turn is not in the transcript yet
        saw_open = saw_open or bool(res.items.get("open"))
        root_idle = not turn_busy(rows.get(res.slot) or {})
        cards = (client.call("GET", "/api/ask-question/pending") or {}).get("pending") or []
        res.credits = run_spend(client, run_slots, since, settled)
        # A continued chat's earlier answers are not this run's: only its own turn counts.
        res.started = res.started or (
            role == "assistant" if baseline_items is not None else agent_replied(messages)
        )
        # A background agent's result may still be on its way to its parent.
        any_busy = any_busy or settled.delivering(time.time(), _DELIVERY_GRACE_SECS + poll)
        _progress(poll_n, res, any_busy or root_owns_work)

        # An --until-done run that has work of its own (background work, a conductor's
        # items) goes on past a one-choice list; the end of the quiet window asks again.
        work_goes_on = opts.until_done and bool(
            any_busy or root_owns_work or res.items.get("total")
        )
        read = (rows, run_slots, cards, root_text, root_idle and bool(root_text), res.slot)
        events = asks_now(*read, work_goes_on=work_goes_on) + ledger_asks(items)
        if events:
            return asked(events)
        if opts.budget and res.credits >= opts.budget:
            return _stop(client, run_slots, res, "budget")
        if opts.timeout and res.wall_s >= opts.timeout:
            return _stop(client, run_slots, res, "timeout")
        # A turn that ended without text answers nothing, so the run cannot finish on it,
        # but a worker's one choice that was passed over still counts down to its ask.
        if any_busy or not (root_text or (work_goes_on and root_idle and asks_now(*read))):
            idle_since = None
            continue
        if role in ("error", "system"):
            # An error row, or a system row the gateway writes when it refuses the
            # turn before dispatch (a blocked @prompt): the seed did not run to the end.
            res.error = root_text[:300]
            return _stop(client, run_slots, res, classify_failure(root_text))
        if root_owns_work:
            # The chat still owns work past its turn, so its answer may not be the
            # last. It holds only the quiet exits (done, incomplete): an error or
            # system row ends the run as above.
            idle_since = None
            continue
        if not opts.until_done:
            res.completed = True
            return done()
        idle_since = now if idle_since is None else idle_since
        this_round = (
            baseline_items is None or saw_open or res.items.get("total", 0) > baseline_items
        )
        if (
            opts.mode == "conductor"
            and res.items.get("total")
            and not res.items.get("open")
            and this_round
            and root_text
        ):
            res.completed = True
            return done()
        if now - idle_since >= opts.idle_grace:
            if events := asks_now(*read):
                return asked(events)  # nothing moved: the one choice does wait for a person
            # Quiet for the whole grace window: no patrol, monitor or worker woke it.
            # A conductor that went quiet with items still open did not finish.
            res.completed = opts.mode != "conductor" or not res.items.get("open")
            if res.completed:
                return done()
            return _stop(client, run_slots, res, "incomplete")


def _slot_rows(client: GatewayClient) -> dict[str, dict[str, Any]]:
    """Every chat row by key, Crew Mode workers included."""
    raw = client.call("GET", "/api/chat/slots?crew=all", timeout=_LIST_TIMEOUT_SECS)
    rows = raw.get("slots", []) if isinstance(raw, dict) else raw or []
    return {str(r.get("key")): r for r in rows if isinstance(r, dict)}


def _halt(client: GatewayClient, key: str) -> None:
    """Delete one chat's automation loop, then stop its turn (forced when declined)."""
    try:
        loop = (client.call("GET", f"/api/autonudge/slot/{key}") or {}).get("loop")
        loop_id = loop.get("id") if isinstance(loop, dict) else None
        if loop_id:
            client.call("DELETE", f"/api/autonudge/{loop_id}")
    except Exception:  # noqa: BLE001 - best effort, the stop below still runs
        pass
    try:
        answer = client.call("POST", f"/api/chat/slots/{key}/stop", {}) or {}
        if answer.get("compacting") or not answer.get("ok", True):
            client.call("POST", f"/api/chat/slots/{key}/stop?force=true", {})
    except Exception:  # noqa: BLE001 - a slot already idle may refuse a stop
        pass
    try:
        # A turn stop leaves background agents running; cancel them here, apart
        # from the close below, which a pending history write can refuse.
        client.call("POST", "/api/spawn/stop-all", {"slot": key})
    except Exception:  # noqa: BLE001 - a chat with no agents (or gone) may refuse
        pass


# shortcut: a chat that keeps creating children faster than this many re-reads
# could leave one; raise it if a real run ever shows that.
_STOP_ROUNDS = 5


def _stop(
    client: GatewayClient, slots: set[str], res: Result, status: str, keep_open: bool = False
) -> Result:
    """End the run as *status*: disarm each chat's automation, stop its turn, close it.

    With *keep_open* (``--keep-open``) the chats are disarmed and stopped but not
    closed, so a ``--continue-slot`` run can send the root chat its next turn.

    Every exit after the chat exists comes here, a clean ``done`` included, so nothing
    the run started (an armed monitor, a running turn) outlives it. The automation
    loop bound to a chat is deleted first so it cannot start another turn. A stop the
    gateway declines (the session is compacting) or leaves pending is pressed once
    more with ``force``, the dashboard's own second-press escape to a hard kill. The
    chat's Trust is left as is: the owner route's ``normal`` would also end a
    process-wide YOLO grant, and a stopped chat with no automation starts no turn, so
    a Trust chat the gateway refuses to close is reported as left in Trust.
    *slots* is the last poll's view, so after each round of stops (root first) the
    slot list is read again and any chat created since then is stopped too; *slots*
    grows in place, so the caller's final spend count covers those chats.
    Best effort: a chat that is already gone or idle may refuse any of these calls.
    """
    res.status = status
    halted: set[str] = set()
    for _ in range(_STOP_ROUNDS):
        todo = sorted(slots - halted, key=lambda k: (k != res.slot, k))
        if not todo:
            break
        for key in todo:
            _halt(client, key)
            halted.add(key)
        try:
            slots |= descendant_slots(_slot_rows(client), slots)
        except Exception:  # noqa: BLE001 - no fresh list: close what is known
            break
    if keep_open:
        return res
    # Then close the chats, root last: a turn stop leaves background subagents
    # running, and the close (`DELETE /api/chat/slots/{key}`) tears them down, takes
    # a conductor's workers with it, and saves the history the transcript path names.
    for key in sorted(slots - {res.slot}) + ([res.slot] if res.slot in slots else []):
        try:
            client.call("DELETE", f"/api/chat/slots/{key}")
        except Exception as exc:  # noqa: BLE001 - a chat already closed refuses (404)
            if "HTTP 404" not in str(exc):
                # Its automation, turn and agents were stopped above; the chat
                # itself stays open, so the result names it.
                res.unclosed.append(key)
    if res.unclosed:
        left = ", left in Trust" if res.approval_mode == "trust" else ""
        note = f"not closed{left}: " + ", ".join(res.unclosed)
        res.error = f"{res.error}; {note}" if res.error else note
    return res


# ---------- entry ----------
def main(args: argparse.Namespace) -> int:
    """Run ``kirocrew chat --headless``; print the result; return the exit code."""
    try:
        opts = options_from_args(args)
    except UsageError as exc:
        print(f"kirocrew chat --headless: {exc}", file=sys.stderr)
        return EXIT_USAGE
    from kiro_crew.cloud.aws import _in_agent_session

    # A run signs in as the owner and can open a Trust chat, which an agent's own
    # shell must not do outside its session's approval mode.
    if _in_agent_session():
        print(
            "kirocrew chat --headless: refused inside an agent session: it signs in as "
            "the owner and opens a new chat outside this session's approval mode. "
            "Run it yourself from a normal terminal, or start a sub-agent from the "
            "agent instead (spawn_run).",
            file=sys.stderr,
        )
        return EXIT_USAGE
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.port_resolution import resolve_client_port

    cfg = KiroCrewConfig.load()
    res = Result(mode=opts.mode, approval_mode=opts.approval_mode or "none", cwd=opts.cwd)
    # Read before the run: a hangup can leave the terminal unreadable by then.
    out = sys.stdout if opts.json else sys.stderr
    to_terminal = bool(getattr(out, "isatty", lambda: False)())
    try:
        res = run(opts, GatewayClient(resolve_client_port(getattr(args, "port", None))), cfg)
    except NoGateway as exc:
        res.status, res.error = "no_gateway", str(exc)
    except KeyboardInterrupt:
        res.status = "interrupted"
    except Exception as exc:  # noqa: BLE001 - --json always prints one object
        res.status, res.error = "error", f"{type(exc).__name__}: {exc}"[:500]
    payload = res.to_json()
    try:
        if opts.json:
            print(json.dumps(payload), flush=True)
        else:
            print(
                f"{res.status}: asks={res.asks} wall={payload['wall_s']}s "
                f"credits={payload['credits']} slot={res.slot} transcript={res.transcript}"
                + (f" error={res.error}" if res.error else ""),
                file=sys.stderr,
                flush=True,
            )
    except OSError as exc:
        if exc.errno != errno.EIO or not to_terminal:
            raise
        # The terminal is gone (EIO after a hangup): the run is already stopped, so
        # keep its exit code, and give the interpreter's exit flush a stream that works.
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    return payload["exit_code"]
