#!/usr/bin/env python3
"""Drive Kiro Agent (KAS) through its background jobs and record the frames.

Kiro Crew reads KAS's jobs from frames (``acp.kas_background_jobs``): a job's
``_kiro/job/update``, a card's ``_meta.kiro.job``, and the turn KAS starts on its own
when a job ends. This script records those frames off a live engine, as one command:

    python3 scripts/capture_kas_jobs.py
    python3 scripts/capture_kas_jobs.py --out-dir build/kas-jobs
    python3 scripts/capture_kas_jobs.py --parts c

``--parts`` names the steps to run (``abcde``, all of them, unless given). Step d
takes about 7 minutes: KAS checks in on a job only after 5 silent minutes.

It spawns KAS the way Crew's production relay does (``kiro-cli acp --agent-engine v3
--auth-method cli``), opens one session with the jobs setting Crew sends
(:func:`kiro_crew.acp.kas_background_jobs.jobs_settings`), and in a scratch project:

a. asks for one short shell command started in the background: the job starts, its
   output is read with ``_kiro/job/output``, it ends, and KAS starts a turn of its own;
b. asks for one long shell command in the foreground, moves it with
   ``_kiro/job/moveToBackground`` while the turn waits for it, then stops every
   running job at once with ``_kiro/job/cancel`` ``{"all": true}``; KAS starts a turn
   for that end as well;
c. asks for a short job and then a long text, and cancels that turn once the job has
   ended and before the turn read it: KAS starts a turn of its own for the notice it
   still held (``notification-rewake``), with no notification row before it;
d. asks for a job that prints nothing for more than 5 minutes: KAS checks in on it
   with a turn of its own while it still runs, then starts another when it ends;
e. asks for a short job and then a long text, and lets that turn run on: it reads the
   job's end notice itself (``steering_injected``), and KAS starts no turn for it.

It writes one fixture per part (:data:`PARTS`) in the corpus's shape
(``test/fixtures/acp_frames/README.md``). Agent-to-client lines only, verbatim and in
order, with these reductions, each named in the header's note:

* host inventory frames are omitted (as ``capture_kas_workflow.py`` omits them),
  and host state the first prompt brings (:data:`DROPPED_METHODS`);
* model thinking is omitted, and of each turn's message chunks only the first is
  kept, and the first after a notice the turn read: they carry the turn's
  ``agentInitiated`` marks and the model's answer to the notice, and the rest is prose;
* a running shell's streamed ``tool_call_update`` without a status or a job mark is
  omitted: it is the command's own output;
* the scratch project reads as ``/work``, the home directory as ``~`` and the job
  log folder as ``~/.kiro/sessions/workspace-1/``, and every uuid, session id and
  tool-use id is a fixed synthetic value, consistently.

It authenticates nothing: kiro-cli resolves its own sign-in. The default output is
under ``build/`` (git-ignored); moving a reviewed capture into the corpus is a
separate step.

Exit codes: ``0`` captured · ``2`` usage or environment error · ``3`` KAS refused ·
``4`` a step did not happen inside ``--timeout`` · ``5`` written, but a recording-host
marker survived the sweep.
"""

from __future__ import annotations

import argparse
import datetime as _datetime
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def _workflow_capture() -> Any:
    """``capture_kas_workflow.py``, for its stdio driver, inventory lists and marker sweep."""
    path = REPO_ROOT / "scripts" / "capture_kas_workflow.py"
    spec = importlib.util.spec_from_file_location("capture_kas_workflow", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wf = _workflow_capture()

from kiro_crew.acp.kas_background_jobs import (  # noqa: E402
    METHOD_JOB_CANCEL,
    METHOD_JOB_MOVE,
    METHOD_JOB_OUTPUT,
    METHOD_JOB_UPDATE,
    jobs_settings,
)

EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_TIMEOUT, EXIT_MARKERS = 0, 2, 3, 4, 5


def _silent_job(seconds: int) -> str:
    """A command that prints nothing for *seconds*, then one line."""
    return (
        f'python3 -c "import time,sys\nfor i in range({seconds * 5}): time.sleep(.2)\n'
        "print('A_DONE')\""
    )


#: The only commands the capture runs; a permission for anything else is refused.
COMMAND_A = (
    "python3 -c \"import time; print('JOB_A_START', flush=True); time.sleep(15); "
    "print('JOB_A_DONE')\""
)
COMMAND_B = "python3 -c \"import time; print('JOB_B_START', flush=True); time.sleep(600)\""
COMMAND_C = _silent_job(9)
#: Past the 5 silent minutes after which KAS checks in, well before a second check-in.
JOB_D_SECONDS = 400
COMMAND_D = _silent_job(JOB_D_SECONDS)
COMMANDS = (COMMAND_A, COMMAND_B, COMMAND_C, COMMAND_D)
PROMPT_BACKGROUND = (
    "Use your shell tool once, with start_in_background set to true, to run exactly: "
    f"{COMMAND_A} . Do not wait for it. Reply with the single word started "
    "and end your turn. When you are told it finished, reply with the single word "
    "finished and run nothing."
)
PROMPT_FOREGROUND = (
    "Use your shell tool once, in the foreground (start_in_background false), to run "
    f"exactly: {COMMAND_B} . Wait for it. If it moves to the background, reply with the "
    "single word moved and end your turn; if it is stopped, reply with the single "
    "word stopped and run nothing."
)
#: One model call writes the text, so the turn cannot read the job's notice before it ends.
PROMPT_LONG_REPLY = (
    f"Use the shell tool once with start_in_background true to run exactly: {COMMAND_C} . "
    "Then, without any other tool call, write a 1500 word essay on rivers as your final "
    "reply. If you are told the job finished, reply with the single word GOTIT."
)
PROMPT_SILENT = (
    f"Use the shell tool once with start_in_background true to run exactly: {COMMAND_D} . "
    "Reply with the single word started and end your turn. If you are told it is still "
    "running, reply with the single word STILL and run nothing. When told it finished, "
    "reply with the single word GOTIT and run nothing."
)
#: A model tool-use id (``toolu_bdrk_...``), alone or inside a card id (``run_command_...``).
_TOOL_USE_ID = re.compile(r"toolu(?:se)?_(?:bdrk_)?[A-Za-z0-9]{8,}")


def _update(msg: dict[str, Any]) -> dict[str, Any]:
    update = (msg.get("params") or {}).get("update")
    return update if isinstance(update, dict) else {}


def _job_meta(msg: dict[str, Any]) -> dict[str, Any] | None:
    kiro = (_update(msg).get("_meta") or {}).get("kiro") or {}
    job = kiro.get("job") if isinstance(kiro, dict) else None
    return job if isinstance(job, dict) else None


def _job_update(msg: dict[str, Any], status: str | None = None) -> dict[str, Any] | None:
    if msg.get("method") != METHOD_JOB_UPDATE:
        return None
    params = msg.get("params") or {}
    return params if status is None or params.get("status") == status else None


def _notice(msg: dict[str, Any]) -> dict[str, Any]:
    """The ``_meta.kiro.notification`` of a job's notice row, else ``{}``."""
    kiro = (_update(msg).get("_meta") or {}).get("kiro") or {}
    note = kiro.get("notification") if isinstance(kiro, dict) else None
    return note if isinstance(note, dict) else {}


#: KAS's shell tool names its card ``run_command_<tool use id>``.
_SHELL_CARD = "run_command_"


def permission_option(params: dict[str, Any]) -> str | None:
    """The option to answer a ``session/request_permission`` with.

    ``allow_once`` only for a shell call whose command is exactly one the prompts name
    (:data:`COMMANDS`); KAS states it as the card's ``title``. Any other call, or one
    that states no command, gets a reject option, so a model that strays runs nothing.
    ``None`` when no such option is offered.
    """
    options = [o for o in params.get("options") or [] if isinstance(o, dict)]
    call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    shell = str(call.get("toolCallId") or "").startswith(_SHELL_CARD)
    expected = shell and str(call.get("title") or "").strip() in COMMANDS
    wanted = ("allow_once",) if expected else ("reject_once", "reject_always")
    return next((o.get("optionId") for o in options if o.get("kind") in wanted), None)


class _JobsDriver(wf.Driver):  # type: ignore[misc,name-defined]
    """The workflow capture's driver, answering a permission only for the expected commands."""

    def notify(self, method: str, params: dict[str, Any]) -> None:
        """Send a notification: a line KAS answers with no response."""
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _answer(self, msg: dict[str, Any]) -> None:
        if msg.get("method") != "session/request_permission":
            return super()._answer(msg)
        self.permissions += 1
        option = permission_option(msg.get("params") or {})
        outcome = (
            {"outcome": "selected", "optionId": option}
            if option is not None
            else {"outcome": "cancelled"}
        )
        self._write({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})


def _wait_for(
    driver: Any, deadline: float, test: Any, what: str, since: int | None = None
) -> dict[str, Any]:
    """The first line from index *since* on that passes *test*, pumping for it.

    A request's own wait (``Driver.call``) reads past other lines, so a line it read
    is looked for among the frames already kept first. ``TimeoutError`` naming
    *what* at *deadline*.
    """
    for msg in driver.frames[since:] if since is not None else ():
        if test(msg):
            return msg
    while True:
        msg = driver.pump(deadline)
        if msg is None:
            raise TimeoutError(f"no {what}")
        if test(msg):
            return msg


def _wait_wake(driver: Any, deadline: float, since: int, what: str) -> None:
    """A wake turn's start from index *since* on, then that turn's own end.

    ``TimeoutError`` when either is missing at *deadline*, so a capture cut short
    never writes a fixture without the wake's end.
    """
    start = _wait_for(
        driver, deadline, lambda m: wf._info_kind(m) == "turn_start", f"{what} start", since
    )
    turn = _turn_id(start)
    _wait_for(
        driver,
        deadline,
        lambda m: wf._info_kind(m) == "turn_end" and _turn_id(m) == turn,
        f"{what} end",
        driver.frames.index(start),
    )


def _turn_id(msg: dict[str, Any]) -> Any:
    """The ``turnId`` a turn boundary names (``None`` when it names none)."""
    return ((_update(msg).get("_meta") or {}).get("kiro") or {}).get("turnId")


def _turn_answered(rid: int) -> Any:
    return lambda m: m.get("id") == rid and "method" not in m


def _open_session(driver: Any, work: Path) -> str:
    """Initialize as Crew does and start one session with jobs on; its id."""
    from kiro_crew.acp.types import KAS_CLIENT_CAPABILITIES
    from kiro_crew.agent_sdk.tool_search import with_client_meta_settings

    driver.call(
        "initialize",
        {
            "clientInfo": {"name": "kirocrew", "version": "capture"},
            "protocolVersion": 1,
            "clientCapabilities": KAS_CLIENT_CAPABILITIES,
        },
        timeout=120,
    )
    params = with_client_meta_settings({"cwd": str(work), "mcpServers": []}, jobs_settings(True))
    session = driver.call("session/new", params, timeout=120)
    sid = (session or {}).get("sessionId")
    if not sid:
        raise wf.Refused("session/new returned no sessionId")
    return str(sid)


def _prompt(driver: Any, sid: str, text: str) -> int:
    """Send *text* as a prompt; its request id."""
    params = {"sessionId": sid, "prompt": [{"type": "text", "text": text}]}
    return int(driver.send("session/prompt", params))


def _drive_background(driver: Any, sid: str, deadline: float) -> dict[str, Any]:
    """Part a: a job started in the background, its output, its end, the wake turn."""
    since = len(driver.frames)
    rid = _prompt(driver, sid, PROMPT_BACKGROUND)
    started = _wait_for(driver, deadline, lambda m: _job_update(m, "running"), "job start")
    job = started["params"]["id"]
    _wait_for(driver, deadline, _turn_answered(rid), "first answer", since)
    time.sleep(2)
    out = driver.call(METHOD_JOB_OUTPUT, {"sessionId": sid, "jobId": job, "lines": 20})
    ended = _wait_for(driver, deadline, lambda m: _job_update(m, "completed"), "job end", since)
    _wait_wake(driver, deadline, driver.frames.index(ended), "wake")
    return {"output_lines": len((out or {}).get("lines") or [])}


def _drive_move_and_stop(driver: Any, sid: str, deadline: float) -> dict[str, Any]:
    """Part b: a foreground call moved by the client, then every job stopped at once."""
    since = len(driver.frames)
    rid = _prompt(driver, sid, PROMPT_FOREGROUND)
    call = _wait_for(
        driver,
        deadline,
        lambda m: _update(m).get("sessionUpdate") == "tool_call"
        and "JOB_B_START" in json.dumps(_update(m)),
        "foreground shell call",
    )
    tool_call_id = _update(call)["toolCallId"]
    # A call still waiting for its approval cannot move: wait until it runs.
    _wait_for(
        driver,
        deadline,
        lambda m: _update(m).get("toolCallId") == tool_call_id
        and _update(m).get("status") == "in_progress",
        "the foreground call running",
    )
    time.sleep(3)
    moved = driver.call(METHOD_JOB_MOVE, {"sessionId": sid, "toolCallId": tool_call_id})
    outcome = (moved or {}).get("outcome")
    if outcome != "moved":
        raise wf.Refused(f"the move answered {moved!r}")
    _wait_for(driver, deadline, _turn_answered(rid), "second answer", since)
    cancelled = driver.call(METHOD_JOB_CANCEL, {"sessionId": sid, "all": True}, timeout=60)
    stopped = _wait_for(
        driver, deadline, lambda m: _job_update(m, "cancelled"), "cancelled end", since
    )
    # KAS 0.66.179 starts a wake turn after a person's stop too: the fixture needs
    # that turn whole, so a missing start or end fails the capture.
    _wait_wake(driver, deadline, driver.frames.index(stopped), "stop wake")
    return {
        "move_outcome": outcome,
        "cancel_results": len((cancelled or {}).get("jobs") or []),
    }


def _drive_cancelled_turn(driver: Any, sid: str, deadline: float) -> dict[str, Any]:
    """Part c: a turn cancelled with a job's end notice still unread, then KAS's own turn."""
    since = len(driver.frames)
    rid = _prompt(driver, sid, PROMPT_LONG_REPLY)
    _wait_for(
        driver,
        deadline,
        lambda m: _notice(m).get("bufferOnly") is True,
        "end notice held for the running turn",
        since,
    )
    driver.notify("session/cancel", {"sessionId": sid})
    answer = _wait_for(driver, deadline, _turn_answered(rid), "cancelled answer", since)
    if (answer.get("result") or {}).get("stopReason") != "cancelled":
        raise wf.Refused(f"the cancelled turn answered {answer!r}")
    _wait_wake(driver, deadline, driver.frames.index(answer), "rewake")
    return {}


def _drive_check_in(driver: Any, sid: str, deadline: float) -> dict[str, Any]:
    """Part d: KAS's check-in on a job silent for 5 minutes, then that job's own end."""
    since = len(driver.frames)
    rid = _prompt(driver, sid, PROMPT_SILENT)
    _wait_for(driver, deadline, _turn_answered(rid), "first answer", since)
    row = _wait_for(
        driver,
        deadline,
        lambda m: "-check-in-" in str(_notice(m).get("notifyId")),
        "check-in",
        since,
    )
    _wait_wake(driver, deadline, driver.frames.index(row), "check-in wake")
    ended = _wait_for(driver, deadline, lambda m: _job_update(m, "completed"), "job end", since)
    _wait_wake(driver, deadline, driver.frames.index(ended), "wake")
    return {}


def _drive_read_in_turn(driver: Any, sid: str, deadline: float) -> dict[str, Any]:
    """Part e: a job's end notice held for the running turn, which reads it itself."""
    since = len(driver.frames)
    rid = _prompt(driver, sid, PROMPT_LONG_REPLY)
    row = _wait_for(
        driver,
        deadline,
        lambda m: _notice(m).get("bufferOnly") is True,
        "end notice held for the running turn",
        since,
    )
    _wait_for(
        driver,
        deadline,
        lambda m: wf._info_kind(m) == "steering_injected",
        "the turn reading the notice",
        driver.frames.index(row),
    )
    answer = _wait_for(driver, deadline, _turn_answered(rid), "the turn's answer", since)
    if (answer.get("result") or {}).get("stopReason") != "end_turn":
        raise wf.Refused(f"the turn answered {answer!r}")
    return {}


#: Each part's fixture, how it is driven, and the seconds its job adds to ``--timeout``.
PARTS: dict[str, tuple[str, Any, float]] = {
    "a": ("jobs-start-output-end-wake-live.jsonl", _drive_background, 0),
    "b": ("jobs-move-cancel-all-live.jsonl", _drive_move_and_stop, 0),
    "c": ("jobs-cancelled-turn-rewake-live.jsonl", _drive_cancelled_turn, 0),
    "d": ("jobs-check-in-then-end-live.jsonl", _drive_check_in, JOB_D_SECONDS),
    "e": ("jobs-end-read-in-turn-live.jsonl", _drive_read_in_turn, 0),
}


def drive(driver: Any, work: Path, timeout: float, parts: str) -> dict[str, Any]:
    """Every part of *parts* on one session: ``{part: (first, last)}`` and facts for the notes."""
    sid = _open_session(driver, work)
    spans: dict[str, tuple[int, int]] = {}
    facts: dict[str, Any] = {}
    for part in parts:
        _file, drive_part, job_seconds = PARTS[part]
        since = len(driver.frames)
        facts.update(drive_part(driver, sid, time.monotonic() + timeout + job_seconds))
        # Then whatever else arrives shortly (the wake's own trailing frames), so the
        # next part waits on none of this one's lines.
        settle = time.monotonic() + 5
        while driver.pump(settle) is not None:
            pass
        spans[part] = (since, len(driver.frames))
    return {"parts": spans, **facts}


def _write_output(path: Path, text: str, mode: int) -> None:
    """Write *text* as a new file at *path* with *mode*, replacing what was there.

    Written to a fresh file beside it and moved into place, so a link already at
    *path* is replaced, never followed: nothing outside the output folder is written.
    """
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), mode)
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _write_owner_only(path: Path, text: str) -> None:
    """Write *text* to *path* readable by its owner only: unreduced frames hold host data."""
    _write_output(path, text, 0o600)


#: Also dropped here: host state the first prompt brings (the memory sync state, the
#: host's default agent it fell back from, its permission files, its sandbox state).
DROPPED_METHODS = wf.DROPPED_METHODS | {
    "_kiro/memory/syncStatus",
    "_kiro/customAgent/not_found",
    "_kiro/policy/changed",
    "_kiro/sandbox/status",
}
#: Kept beside the turn boundaries. ``steering_injected``: the running turn's next model
#: call carries a notice KAS held. ``steering_cleared``: KAS emptied what it held when a
#: turn ended, read or not, so it does not say that a notice went unread.
KEPT_INFO_KINDS = wf.KEPT_INFO_KINDS | {"steering_injected", "steering_cleared"}
#: The per-workspace folder KAS keeps a session's job logs in.
_SESSIONS_DIR = re.compile(r"(~/\.kiro/sessions/)[0-9a-f]{8,}/")


def reduce_frames(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The slice the corpus keeps: job shape, turn boundaries, no host inventory or prose."""
    out: list[dict[str, Any]] = []
    chunk_kept = False
    for msg in frames:
        if msg.get("method") in DROPPED_METHODS:
            continue
        update = _update(msg)
        kind = update.get("sessionUpdate") if msg.get("method") == "session/update" else None
        if kind in ("available_commands_update", "config_option_update", "agent_thought_chunk"):
            continue
        if kind == "session_info_update":
            info = wf._info_kind(msg)
            if info not in KEPT_INFO_KINDS:
                continue
            chunk_kept = chunk_kept and info not in ("turn_start", "steering_injected")
        if kind == "agent_message_chunk":
            if chunk_kept:
                continue
            chunk_kept = True
        if kind == "tool_call_update" and update.get("status") is None and _job_meta(msg) is None:
            continue
        if "result" in msg and "stopReason" in (msg.get("result") or {}):
            chunk_kept = False
        out.append(msg)
    return out


def scrub(frames: list[dict[str, Any]], work: Path, home: Path) -> str:
    """:func:`capture_kas_workflow.scrub`, then tool-use ids as fixed synthetic values."""
    text = wf.scrub(frames, work, home).replace("kas-wf-", "kas-job-")
    text = _SESSIONS_DIR.sub(r"\1workspace-1/", text)
    ids: dict[str, str] = {}
    return _TOOL_USE_ID.sub(
        lambda m: ids.setdefault(m.group(0), f"tooluse_job{len(ids) + 1}"), text
    )


_NOTE_TAIL = (
    "Agent-to-client lines verbatim and in order, except: host inventory frames are "
    "omitted (as scripts/capture_kas_workflow.py omits them, plus _kiro/memory/syncStatus, "
    "_kiro/customAgent/not_found, _kiro/policy/changed and _kiro/sandbox/status), "
    "agent_thought_chunk is "
    "omitted, only the first agent_message_chunk of each turn, and the first after a "
    "steering_injected, is kept (they carry the turn's agentInitiated marks and the "
    "model's answer to the notice; the rest is prose), a running shell's streamed "
    "tool_call_update with no status and no _meta.kiro.job is omitted, the scratch "
    "project reads as /work and the home directory as ~, the job log folder reads as "
    "~/.kiro/sessions/workspace-1/, and every uuid, session id and tool-use id is a "
    "fixed synthetic value."
)


def meta_header(cli: str, agent: str, part: str, facts: dict[str, Any]) -> dict[str, Any]:
    if part == "a":
        what = (
            "one shell call started with start_in_background: its job's _kiro/job/update "
            "running, the card's _meta.kiro.job, the turn's end, the answer to "
            f"_kiro/job/output ({facts['output_lines']} line(s)), the job's end and the "
            "turn KAS starts itself (turn_start, job-end-wake chunk, turn_end)."
        )
    elif part == "b":
        what = (
            "one foreground shell call moved by the client with "
            f"_kiro/job/moveToBackground (outcome {facts['move_outcome']}), the turn's "
            "end, then _kiro/job/cancel with all: true answering "
            f"{facts['cancel_results']} result(s), the job's cancelled end, and the "
            "turn KAS starts itself for that end too (turn_start, job-end-wake chunk, "
            "turn_end)."
        )
    elif part == "c":
        what = (
            "one shell call started with start_in_background whose job ends while the turn "
            "still writes its reply: the job's end notice is held for that turn "
            "(notification.bufferOnly), session/cancel is sent before it reads the notice, "
            "the turn ends cancelled, KAS clears the steering, and starts a turn itself with "
            "no notification row before it (turn_start, notification-rewake chunk, turn_end)."
        )
    elif part == "e":
        what = (
            "one shell call started with start_in_background whose job ends while the turn "
            "still writes its reply: the job's end notice is held for that turn "
            "(notification.bufferOnly), KAS puts it into the turn's next model call "
            "(steering_injected with the notice's id), the model answers it, the turn ends, "
            "KAS clears the steering it already read, and starts no turn of its own."
        )
    else:
        what = (
            "one shell call started with start_in_background whose job prints nothing for "
            f"{JOB_D_SECONDS} s: the turn's end, KAS's check-in on the idle session (a "
            "notification row with no jobId, turn_start, job-end-wake chunk, turn_end), then "
            "the job's own end and the turn KAS starts for it."
        )
    return {
        "_meta": {
            "backend": "kas",
            "recorded": "live",
            "date": _datetime.date.today().isoformat(),
            "agent_version": agent,
            "kiro_cli_version": cli,
            "note": (
                f"KAS {agent} (the @kiro/agent package.json kiro-cli {cli} installs) "
                "reached through `kiro-cli acp --agent-engine v3 --auth-method cli`, the "
                "production relay spawn, driven over stdio by scripts/capture_kas_jobs.py "
                "with session/new _meta.kiro.settings.universalBackgroundTool "
                f"{{enabled: true, autoMoveToBackground: true}}: {what} {_NOTE_TAIL}"
            ),
        }
    }


def versions(kiro_cli: str, home: Path) -> tuple[str, str]:
    """``(kiro_cli_version, agent_version)``, as :func:`capture_kas_workflow.versions`.

    kiro-cli 3.13 unpacks its engine under ``runtime/<version>-<hash>/kas/`` rather
    than ``kas/<version>-*/``; both layouts are read.
    """
    try:
        return wf.versions(kiro_cli, home)
    except RuntimeError:
        pass
    out = wf.subprocess.run(
        [kiro_cli, "--version"], capture_output=True, text=True, encoding="utf-8", timeout=30
    )
    match = re.search(r"(\d+\.\d+\.\d+)", out.stdout)
    if not match:
        raise RuntimeError(f"cannot read the kiro-cli version from {out.stdout!r}")
    cli = match.group(1)
    runtime = home / ".local" / "share" / "kiro-cli" / "runtime"
    for pkg in sorted(runtime.glob(f"{cli}-*/kas/**/node_modules/@kiro/agent/package.json")):
        version = json.loads(pkg.read_text(encoding="utf-8")).get("version")
        if version:
            return cli, str(version)
    raise RuntimeError(f"no @kiro/agent package.json for kiro-cli {cli} under {runtime}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out-dir", type=Path, default=REPO_ROOT / "build" / "kas-jobs")
    p.add_argument("--parts", default="".join(PARTS), help="the parts to record, as in 'cd'")
    p.add_argument("--kiro-cli", default=shutil.which("kiro-cli") or "kiro-cli")
    p.add_argument(
        "--timeout", type=float, default=300.0, help="seconds per part, its job's own time aside"
    )
    p.add_argument("--frame-timeout", type=float, default=90.0, help="seconds per request")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    if not args.parts or set(args.parts) - set(PARTS):
        p.error(f"--parts takes letters of {''.join(PARTS)}")
    home = Path.home()
    if shutil.which(args.kiro_cli) is None:
        print(f"error: kiro-cli not found: {args.kiro_cli}", file=sys.stderr)
        return EXIT_USAGE
    work = Path(tempfile.mkdtemp(prefix="kas-jobs-capture-"))
    driver = _JobsDriver([args.kiro_cli, *wf.RELAY_ARGV], work, args.frame_timeout)
    code, facts = EXIT_OK, {}
    try:
        facts = drive(driver, work, args.timeout, args.parts)
    except wf.Refused as exc:
        print(f"KAS refused: {exc}", file=sys.stderr)
        code = EXIT_REFUSED
    except TimeoutError as exc:
        print(f"timeout: {exc}", file=sys.stderr)
        code = EXIT_TIMEOUT
    finally:
        driver.close()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    if code == EXIT_OK:
        try:
            cli, agent = versions(args.kiro_cli, home)
        except (OSError, RuntimeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            code = EXIT_USAGE
    if code != EXIT_OK:
        raw = args.out_dir / "raw.jsonl"
        _write_owner_only(raw, "\n".join(json.dumps(f) for f in driver.frames) + "\n")
        print(f"unreduced frames (host data, do not commit): {raw}", file=sys.stderr)
        return code
    found = False
    for part, (start, end) in facts["parts"].items():
        body = scrub(reduce_frames(driver.frames[start:end]), work, home)
        text = json.dumps(meta_header(cli, agent, part, facts), ensure_ascii=False) + "\n" + body
        target = args.out_dir / PARTS[part][0]
        # Owner-only until a person reviews it into the corpus: frames can hold file text.
        _write_output(target, text, 0o600)
        print(f"wrote {target} ({body.count(chr(10))} frames)")
        for match, why in wf.host_markers(text):
            found = True
            print(f"host marker survived in {target.name}: {match!r} ({why})", file=sys.stderr)
    return EXIT_MARKERS if found else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
