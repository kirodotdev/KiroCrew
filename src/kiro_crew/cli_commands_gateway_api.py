"""``kirocrew spawn`` and ``kirocrew artifact``: commands served by the running gateway.

Both call the dashboard's internal HTTP API, authenticated with the per-session
secret ``_internal_secret`` reads. Every request goes through
``_owner_verified_secret_urlopen``, so the secret is written only after the peer on
that very connection is proven to be this install's recorded gateway. ``_spawn`` lists subagents or
starts one (``_spawn_run``, which waits for the result unless told not to);
``_artifact`` lists, saves, shows, updates and deletes artifacts and lists an
artifact's versions. ``_create_cron_folder`` creates the missing Schedule-page
folder a ``kirocrew cron add/update --folder`` names, through the dashboard, and
``_RunStopper`` ends the run in progress of each job ``kirocrew cron remove`` removes.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import json
import sys
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.config.loader import read_local_secret
from kiro_crew.security import is_sensitive_path
from kiro_crew.subagent_wait_reasons import queued_wait_text
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from typing import Literal

    #: How Cancel run answered for one job (:func:`_stop_cron_run`).
    _RunStop = Literal["stopped", "idle", "no_gateway", "refused", "unanswered"]


def _internal_secret(port: int) -> str:
    """Read the per-session IPC secret written by the gateway.

    The gateway writes ``~/.kiro/crew/.local_secret`` (mode 0600) after a
    successful port bind. CLI commands that hit internal API paths (e.g.
    ``/api/spawn``) send this value as ``X-Internal-Secret`` so the
    dashboard's ``token_auth_middleware`` accepts the request without a
    browser cookie. Mirrors `kiro_crew.mcp_core._internal_secret`.

    Returns an empty string if the file is missing or unreadable; the
    server then rejects the request with 403, which is the correct
    failure mode.

    Dials the loopback LITERAL ``loopback_dial_host(port)``, matching the bases its
    callers construct (``127.0.0.1``, or ``::1`` for a gateway that exported
    ``KIROCREW_BOUND_HOST=::1``): a literal reaches one family, so the credential pairs with
    the address actually dialled and an ordinary single-family gateway (v4-only or
    a wildcard/container bind) still authenticates. The ambiguous ``localhost``
    would demand BOTH families and refuse such a gateway.
    """
    from kiro_crew.loopback_http import loopback_dial_host

    return read_local_secret(port, dial_host=loopback_dial_host(port))


def _gateway_send(req: urllib.request.Request, port: int, timeout: float, operation: str):
    """Open *req* to the gateway on *port* through the connection-bound peer proof.

    Every request here carries ``X-Internal-Secret``, so it goes through
    ``cli_server_peer._owner_verified_secret_urlopen``: the secret is written only
    after the peer on that very connection is proven to be this install's recorded
    gateway, on the owner-only unix socket when one exists and on loopback TCP
    otherwise. An unproven peer raises ``_GatewayPeerRefused`` (not an ``OSError``),
    the type :func:`_peer_refusal` returns. Imported in-function: a module-scope
    import would surface on this split module's star-import facade (cli_commands),
    and the call-time read lets a patch through ``kiro_crew.cli_server`` reach it.
    """
    from kiro_crew.cli_server_peer import _owner_verified_secret_urlopen

    return _owner_verified_secret_urlopen(req, port, timeout, operation=operation)


def _peer_refusal() -> type[Exception]:
    """The peer proof's refusal type, for an ``except`` clause (imported at call time)."""
    from kiro_crew.cli_server_peer import _GatewayPeerRefused

    return _GatewayPeerRefused


def _create_cron_folder(name: str) -> dict[str, object]:
    """Create a Schedule-page cron folder through the running gateway; never locally.

    The CLI's ``create`` leg for ``mcp_cron._resolve_cron_folder_via``: POSTs
    ``{"name": name}`` to the dashboard's own ``/api/cron-folders`` -- the
    handler that creates a folder under the folder lock and persists it through
    ``DashboardState.create_cron_folder`` -- exactly as the ``cron_add`` tool
    does. ``cron_folders.json`` is owned by the dashboard, which rewrites it
    wholesale, so a create written here would be lost on its next save; with no
    gateway there is simply no create.

    Returns the endpoint's JSON (``{"id": ..., "name": ...}``) or
    ``{"error": ...}``. The port is resolved instance-aware, as ``cron trigger``
    resolves it, so a ``--port auto`` sibling never receives the secret.
    """
    # In-function: a module-scope import would surface on the cli_commands facade.
    from kiro_crew.loopback_http import deadline_expired, loopback_url_host
    from kiro_crew.port_resolution import resolve_client_port_ex

    port, _evidence_backed = resolve_client_port_ex(None)
    req = urllib.request.Request(
        f"http://{loopback_url_host(port)}:{port}/api/cron-folders",
        data=json.dumps({"name": name}).encode(),
        headers={
            "Content-Type": "application/json",
            "X-Internal-Secret": _internal_secret(port),
        },
        method="POST",
    )
    try:
        with _gateway_send(req, port, 10, "cli_cron_folder_create") as resp:
            raw = resp.read()
            made = json.loads(raw) if raw else {}
    except _peer_refusal() as exc:
        return {"error": f"gateway ownership not verified: {exc}"}
    except urllib.error.HTTPError as exc:
        try:
            return {"error": _refusal_text(json.loads(exc.read()), f"{exc.code} {exc.reason}")}
        except Exception:
            return {"error": f"{exc.code} {exc.reason}"}
    except (urllib.error.URLError, OSError) as exc:
        if deadline_expired(exc):
            # Something took the request, so the folder may exist now: say so
            # rather than inviting a retry that could make a second one.
            return {
                "error": f"gateway on port {port} is up but busy; the folder may have been "
                "created -- check `kirocrew cron list` or the Schedule page before retrying"
            }
        return {
            "error": f"gateway not running (cannot reach dashboard on port {port}): "
            "start it or pass an existing folder"
        }
    except ValueError:
        return {"error": "gateway returned an unreadable answer"}
    return made if isinstance(made, dict) else {"error": "gateway returned an unreadable answer"}


class _RunStopper:
    """Ends each job's run in progress through the gateway before ``cron remove`` removes it.

    The CLI removes a job through a ``CronService`` of its own, which holds none of the
    gateway's runs, and a run left going keeps its turn or child until its timeout and
    then delivers for a job that is gone. So before each removal :meth:`before_removal`
    asks the gateway's Cancel run (:func:`_stop_cron_run`). One per command.

    It asks only from a person's terminal: stdout a terminal and not inside a process
    Kiro Crew spawned for an agent or a job (``cloud.aws._in_agent_session``). Inside
    one it cannot tell whether the run is the one this process belongs to, and the
    cancel would end this process before the removal, so the remove goes as before;
    agents and jobs use the cron tools, which end runs inside the gateway. A job's
    command or script child writes to a pipe (``cron_script`` spawns both with
    ``stdout=PIPE``), so one that carries no marker does not ask either.

    Once no gateway is named, the rest are not asked; once the ask for a job got no
    answer to read (a timeout, a reset or cut-off answer, or an unproven peer, which is
    sent nothing), the rest are warned of as not asked, so a gateway that does not
    answer costs one wait. An error answer, about one job or not, does not stop the asks.
    """

    def __init__(self) -> None:
        # In-function, as the other CLI commands import them.
        from kiro_crew.cli_restart_idle import _stdout_is_terminal
        from kiro_crew.cloud.aws import _in_agent_session

        self._asks = _stdout_is_terminal() and not _in_agent_session()
        self._unanswered = ""  # the job whose ask failed, once one did

    def before_removal(self, job_id: str) -> None:
        """Ask the gateway to end *job_id*'s run, and say what came of it."""
        if not self._asks:
            return
        if self._unanswered:
            self._warn(job_id, f"not asked, as the ask for {self._unanswered} failed")
            return
        outcome, reason = _stop_cron_run(job_id)
        if outcome == "stopped":
            print(f"Cancelled the run in progress: {job_id}")
        elif outcome == "no_gateway":
            self._asks = False
        elif outcome in ("refused", "unanswered"):
            self._warn(job_id, reason)
            if outcome == "unanswered":
                self._unanswered = job_id

    @staticmethod
    def _warn(job_id: str, reason: str) -> None:
        # "may": a timeout or a reset can come after the gateway ended the run.
        print(
            f"Warning: a run of {job_id} may still be in progress: {safe_terminal_line(reason)}",
            file=sys.stderr,
        )


def _stop_cron_run(job_id: str) -> tuple[_RunStop, str]:
    """End *job_id*'s run in progress through the running gateway's Cancel run.

    POSTs to ``/api/crons/{id}/cancel``, the route the Schedule page's Cancel run uses,
    so the run ends through ``CronService.cancel``. Call it BEFORE the removal: the
    route answers 404 for a job its store does not list.

    Returns ``(outcome, reason)``. *outcome* is ``"stopped"`` when the route answered
    that it cancelled the run, ``"idle"`` when it answered that the job has no run in
    progress or is not listed there, ``"no_gateway"`` when there is none to ask (no port
    this install names: ``resolve_client_port_ex`` found no ``KIROCREW_PORT``,
    ``KIROCREW_BOUND_PORT``, configured dashboard port or sole gateway run marker, so
    nothing is dialled, and with several gateways up it warns and names none; or a
    connection refused there), ``"refused"`` when the gateway answered with an error,
    and ``"unanswered"`` when there was no answer to read (a timeout, a reset or
    cut-off answer, or an unproven peer, which is sent nothing). *reason* is the text
    to show for the last two, else ``""``. The port is resolved instance-aware, as
    ``cron trigger`` resolves it, so a ``--port auto`` sibling never receives the secret.

    A socket file a crashed gateway left behind counts as no gateway: it refuses the
    connect, and this send is not retried over TCP, so a gateway restarted on TCP
    alone behind that file is not asked, and the job's run goes on.
    """
    # In-function: a module-scope import would surface on the cli_commands facade.
    import http.client

    from kiro_crew.loopback_http import deadline_expired, loopback_url_host, stale_socket_refused
    from kiro_crew.port_resolution import resolve_client_port_ex

    port, evidence_backed = resolve_client_port_ex(None)
    if not evidence_backed:
        return "no_gateway", ""
    req = urllib.request.Request(
        f"http://{loopback_url_host(port)}:{port}/api/crons/{urllib.parse.quote(job_id, safe='')}/cancel",
        data=b"",
        headers={"X-Internal-Secret": _internal_secret(port)},
        method="POST",
    )
    try:
        # The cancel awaits the kill and a locked store write, so it is given
        # longer than a folder create.
        with _gateway_send(req, port, 30, "cli_cron_remove_stop_run") as resp:
            resp.read()
    except _peer_refusal() as exc:
        return "unanswered", f"gateway ownership not verified: {exc}"
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except Exception:
            body = None
        if not isinstance(body, dict):
            return "refused", f"{exc.code} {exc.reason}"
        if exc.code == 409 and body.get("code") == "cron_pause_not_saved":
            # The run ended; only a one-shot's pause missed the store, and the
            # removal that follows takes the job out anyway.
            return "stopped", ""
        if exc.code == 404 or (exc.code == 409 and not body.get("code")):
            # The job is not listed there, or not running: nothing to end.
            return "idle", ""
        return "refused", _refusal_text(body, f"{exc.code} {exc.reason}")
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        if deadline_expired(exc):
            return "unanswered", f"the gateway on port {port} did not answer in time"
        if stale_socket_refused(exc):
            # Refused at connect, before a byte was sent: no gateway, a socket
            # file a crashed gateway left behind included.
            return "no_gateway", ""
        # A reset or a cut-off answer can come after the gateway took the request.
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        return "unanswered", f"the request to the gateway on port {port} failed: {reason}"
    return "stopped", ""


def _refusal_text(body: dict, fallback: object) -> str:
    """The text to show for a gateway refusal whose JSON *body* was read.

    An auth-layer refusal carries a bare ``Forbidden`` and a ``code``; the code names
    what went wrong (most often a credential from another instance), so its
    explanation from :mod:`kiro_crew.auth_refusal_text` is shown instead, the same
    sentence an MCP tool gets. Any other refusal shows its ``error``, else *fallback*.
    """
    from kiro_crew.auth_refusal_text import auth_refusal_text

    return auth_refusal_text(body.get("code")) or str(body.get("error") or fallback)


def _spawn_row_text(row: dict[str, object]) -> str:
    """A ``spawn list`` row's id and task, as one terminal line.

    Both are agent-authored, so neither may carry a live control sequence or a
    newline that forges another row.
    """
    row_id = safe_terminal_line(str(row["id"]))
    task = safe_terminal_line(str(row.get("task") or ""))[:60]
    return f"{row_id}  {task}"


def _spawn_done_status(row: dict[str, object]) -> tuple[str, str]:
    """A finished ``spawn list`` row's icon and note, read from its ``outcome``.

    ``outcome`` is the run's terminal classification; an empty ``error`` does
    not mean success, since a user-stopped run carries none. The success icon
    is given to ``completed`` only, or to a row with neither ``outcome`` nor
    ``error`` (a gateway that does not send ``outcome``); any other value shows
    as a failure. The error is agent-influenced, so it is confined to one line.
    """
    outcome = row.get("outcome")
    error = row.get("error")
    if outcome == "completed" or (outcome is None and not error):
        return "✅", ""
    if outcome == "stopped":
        if row.get("start_rejected") is True:
            return "⏹", "  (start rejected)"
        return "⏹", "  (stopped)"
    reason = safe_terminal_line(str(error or outcome or "failed"))[:80]
    return "❌", f"  (failed: {reason})"


def _client_port(cli_port: int | None) -> int:
    """The gateway port this command calls, found the way ``kirocrew status`` finds it.

    ``resolve_client_port`` walks the flag, ``KIROCREW_PORT``, the bound port, the
    port in ``dashboard.url`` and the running gateway's marker, so a gateway on a
    non-default port is reached without a ``--port``. Imported in-function: a
    module-scope import would surface on this split module's star-import facade
    (cli_commands).
    """
    from kiro_crew.port_resolution import resolve_client_port

    return resolve_client_port(cli_port)


def _spawn(args: argparse.Namespace) -> None:
    """Dispatch spawn subcommands: run, list."""
    from kiro_crew.loopback_http import loopback_url_host

    args.port = _client_port(getattr(args, "port", None))
    base = f"http://{loopback_url_host(args.port)}:{args.port}"
    action = getattr(args, "spawn_action", None)

    if action == "list":
        req = urllib.request.Request(
            f"{base}/api/spawn?queued=1",
            headers={"X-Internal-Secret": _internal_secret(args.port)},
        )
        try:
            with _gateway_send(req, args.port, 5, "cli_spawn_list") as resp:
                data = json.loads(resp.read())
        except _peer_refusal() as e:
            print(f"Error: gateway ownership not verified: {e}", file=sys.stderr)
            sys.exit(1)
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read())
                print(f"Error: {_refusal_text(body, e.reason)}", file=sys.stderr)
            except Exception:
                print(f"Error: {e.code} {e.reason}", file=sys.stderr)
            sys.exit(1)
        except (urllib.error.URLError, OSError) as e:
            # A timeout means something took the request, so the gateway is up
            # but busy -- reporting it as not running sends the operator to
            # restart a healthy gateway. A refused connection stays not running.
            # Imported in-function: a module-scope import would surface on this
            # split module's star-import facade (cli_commands).
            from kiro_crew.loopback_http import deadline_expired

            if deadline_expired(e):
                print(
                    "Error: gateway on port %d is up but did not answer in time "
                    "(busy); try again in a moment" % args.port,
                    file=sys.stderr,
                )
            else:
                print(
                    "Error: gateway not running (cannot reach dashboard on port %d)" % args.port,
                    file=sys.stderr,
                )
            sys.exit(1)
        agents = data.get("agents", [])
        queued = [q for q in data.get("queued") or [] if isinstance(q, dict) and q.get("id")]
        partial = data.get("queued_truncated") is True
        if not agents and not queued and not partial:
            # The gateway lists only runs no session started for a caller with
            # no session key, so an empty reply does not mean nothing runs.
            print(
                "No subagents started from the CLI. Runs that a chat or another "
                "session started are not listed here; see them in the dashboard."
            )
            return
        for q in queued:
            # Accepted, no run yet (or waiting to resume one): a distinct icon,
            # so this is never read as a run in progress.
            tag = "resuming" if q.get("resuming") is True else "queued, not started"
            print(f"  🕒 {_spawn_row_text(q)}  — {tag}: {queued_wait_text(q)}")
        if partial:
            print("  (the queued list is partial; more spawns may be queued)")
        for a in agents:
            if a.get("done"):
                status, note = _spawn_done_status(a)
            elif a.get("awaiting_approval"):
                # A distinct icon from the executing hourglass, so `spawn list`
                # answers "is this working or waiting for me?".
                status, note = "🔐", "  — waiting for spawn approval"
            else:
                status, note = "⏳", ""
            print(f"  {status} {_spawn_row_text(a)}{note}")
            if guard_note := a.get("guard_note"):
                print(f"    {safe_terminal_line(guard_note)}")
        return

    if action == "run":
        _spawn_run(args, base)
        return

    print("Usage: kirocrew spawn {run|list}")


#: Seconds the gateway holds one status read of a blocking ``spawn run``, and the
#: interval between reads it answered without holding.
_SPAWN_WAIT_SECS = 2.0


def _spawn_run(args: argparse.Namespace, base: str) -> None:
    """Spawn a subagent via the dashboard API.

    ``--agent``, ``--crew`` and ``--model`` travel as the request's ``agent``,
    ``crew`` and ``model`` fields, the ones the native ``spawn_run`` tool sends,
    so the gateway's admission resolves and refuses them for both callers alike.
    A value that sanitizes to empty is refused here: the gateway reads it as "no
    pin", which would run the default the caller did not ask for.
    """
    from kiro_crew.validation import sanitize_string

    body: dict[str, str] = {"task": args.task}
    for flag in ("agent", "crew", "model"):
        name = getattr(args, flag, None)
        if name is None:
            continue
        if not sanitize_string(name):
            print(f"Error: --{flag} needs a value", file=sys.stderr)
            sys.exit(1)
        body[flag] = name
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"{base}/api/spawn",
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Internal-Secret": _internal_secret(args.port),
        },
    )
    try:
        with _gateway_send(req, args.port, 5, "cli_spawn_run") as resp:
            result = json.loads(resp.read())
    except _peer_refusal() as e:
        print(f"Error: gateway ownership not verified: {e}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read())
            print(f"Error: {_refusal_text(body, e.reason)}", file=sys.stderr)
        except Exception:
            print(f"Error: {e.code} {e.reason}", file=sys.stderr)
        sys.exit(1)
    except (urllib.error.URLError, OSError) as e:
        # A timeout means something took the request, so the gateway is up but
        # busy -- reporting it as not running sends the operator to restart a
        # healthy gateway. A refused connection stays not running. The spawn
        # POST is not idempotent: the gateway may have created the subagent
        # after this client timed out, so the operator checks `spawn list`
        # rather than re-running, which would start the task twice. Imported
        # in-function: a module-scope import would surface on this split
        # module's star-import facade (cli_commands).
        from kiro_crew.loopback_http import deadline_expired

        if deadline_expired(e):
            print(
                "Error: gateway on port %d is up but busy; the spawn may have "
                "started -- check `kirocrew spawn list` before re-running" % args.port,
                file=sys.stderr,
            )
        else:
            print(
                "Error: gateway not running (cannot reach dashboard on port %d)" % args.port,
                file=sys.stderr,
            )
        sys.exit(1)

    agent_id = result["id"]
    # A row the gate DEFERRED (memory floor, critical posture, paused cap) is
    # accepted under this id but not running; the gateway says so with
    # ``status: "queued"`` and its own sentence, and this reader must not
    # claim a start the gateway did not make.
    queued_note = ""
    if result.get("status") == "queued":
        queued_note = str(result.get("reason_detail") or result.get("reason") or "deferred")

    if args.fire_and_forget:
        if queued_note:
            print(f"Queued subagent {agent_id}: {result['task']} (not started yet: {queued_note})")
        else:
            print(f"Spawned subagent {agent_id}: {result['task']}")
        return

    # Block: poll until done

    if queued_note:
        print(
            f"Queued subagent {agent_id} (not started yet: {queued_note}); "
            "waiting for it to start and finish...",
            file=sys.stderr,
        )
    else:
        print(f"Spawned subagent {agent_id}, waiting for result...", file=sys.stderr)
    # The gateway holds each read until the run ends or the interval passes, so the
    # result prints when the run ends. A read answered sooner with the run not done
    # (it is queued, or the gateway did not hold) is repeated on the interval.
    poll_url = f"{base}/api/spawn/{agent_id}?wait_secs={_SPAWN_WAIT_SECS:g}"
    secret = _internal_secret(args.port)
    told_awaiting = False
    while True:
        asked = _time.monotonic()
        poll_req = urllib.request.Request(poll_url, headers={"X-Internal-Secret": secret})
        try:
            with _gateway_send(poll_req, args.port, 5 + _SPAWN_WAIT_SECS, "cli_spawn_poll") as resp:
                status = json.loads(resp.read())
        except _peer_refusal() as e:
            print(f"Error: gateway ownership not verified: {e}", file=sys.stderr)
            sys.exit(1)
        except Exception as e:
            # A timeout is a busy gateway, not a lost one, and the subagent it
            # accepted may still be running. Imported in-function for the
            # cli_commands facade, as in `spawn list`.
            from kiro_crew.loopback_http import deadline_expired

            if deadline_expired(e):
                print(
                    "Error: gateway on port %d is up but did not answer in time (busy); "
                    "the subagent may still be running -- check `kirocrew spawn list`" % args.port,
                    file=sys.stderr,
                )
            else:
                print("Error: lost connection to gateway", file=sys.stderr)
            sys.exit(1)
        # Say WHY the wait is not progressing. A spawn with no parent session
        # raises its approval prompt unowned, so it appears only on the global
        # approvals surface -- not in any chat tab -- and this loop would
        # otherwise sit on "waiting for result..." indefinitely with nothing to
        # act on. Announced once, not every 2s poll.
        if status.get("awaiting_approval") and not told_awaiting:
            told_awaiting = True
            print(
                "Waiting for spawn approval: approve it in the dashboard "
                "(Approvals) to start this run.",
                file=sys.stderr,
            )
        if status.get("done"):
            # An empty ``error`` does not mean success: a user-stopped run (or a
            # parent turn that ended) carries ``outcome: "stopped"`` with no
            # error, the same shape ``_spawn_done_status`` reads for ``spawn
            # list``. Exit 0 only for ``completed``, or for a gateway that sends
            # no ``outcome`` and no error; any other terminal state prints the
            # partial result and exits non-zero, so ``spawn run '…' && next``
            # stops.
            if guard_note := status.get("guard_note"):
                print(safe_terminal_line(guard_note), file=sys.stderr)
            outcome = status.get("outcome")
            error = status.get("error")
            if outcome == "completed" or (outcome is None and not error):
                print(status.get("result", ""))
                return
            if outcome == "stopped":
                print(status.get("result", ""))
                if status.get("start_rejected") is True:
                    print("The start was rejected. Nothing ran.", file=sys.stderr)
                else:
                    print("Stopped before completion.", file=sys.stderr)
                sys.exit(1)
            if error:
                print(f"Error: {error}", file=sys.stderr)
            else:
                print(f"Error: run ended {outcome}", file=sys.stderr)
            sys.exit(1)
        _time.sleep(max(0.0, _SPAWN_WAIT_SECS - (_time.monotonic() - asked)))


def _artifact(args: argparse.Namespace) -> None:
    """List, save, view, update, or delete artifacts."""
    from kiro_crew.loopback_http import loopback_url_host

    port = _client_port(None)
    base = f"http://{loopback_url_host(port)}:{port}"

    action = getattr(args, "artifact_action", None) or "list"

    headers: dict[str, str] = {"X-Internal-Secret": _internal_secret(port)}

    def _request(method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        h = dict(headers)
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{base}{path}", data=data, headers=h, method=method)
        try:
            with _gateway_send(req, port, 30, "cli_artifact") as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except _peer_refusal() as exc:
            return {"error": f"gateway ownership not verified: {exc}"}
        except urllib.error.HTTPError as exc:
            try:
                return {"error": _refusal_text(json.loads(exc.read()), str(exc))}
            except Exception:
                return {"error": str(exc)}
        except Exception as exc:
            # A timeout means the gateway may have taken the request and still be
            # working: it is up but busy. A write may land after this client gives
            # up, so its line asks for a check, not a re-run. Imported in-function
            # for the cli_commands facade, as in `spawn list`.
            from kiro_crew.loopback_http import deadline_expired

            if isinstance(getattr(exc, "reason", exc), ConnectionRefusedError):
                return {"error": f"gateway not running (cannot reach dashboard on port {port})"}
            if not deadline_expired(exc):
                return {"error": str(exc)}
            busy = f"gateway on port {port} is up but did not answer in time (busy)"
            if method == "GET":
                return {"error": f"{busy}; try again in a moment"}
            return {
                "error": f"{busy}; the change may have been applied -- "
                "check `kirocrew artifact list` before re-running"
            }

    def _read_stdin() -> str:
        # Text-mode stdin decodes in the console code page (cp1252 on Windows):
        # switch it to strict UTF-8, like --content-file, keeping its newline
        # handling. A stream that cannot be reconfigured is read as it is.
        reconfigure = getattr(sys.stdin, "reconfigure", None)
        try:
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="strict")
            return sys.stdin.read()
        except UnicodeDecodeError:
            print("Error: could not read stdin: not UTF-8 text", file=sys.stderr)
            sys.exit(1)

    def _read_content(args: argparse.Namespace) -> str:
        if getattr(args, "content_file", None):
            p = Path(args.content_file).expanduser().resolve()
            if is_sensitive_path(str(p)):
                # Defense in depth: refuse to read credential files even
                # though the artifact API would also redact on serialize.
                print(
                    f"Error: refusing to read sensitive path: {p}",
                    file=sys.stderr,
                )
                sys.exit(1)
            # A missing file, a folder or non-UTF-8 bytes is the caller's input,
            # not a crash: one line and exit 1, like the other errors here.
            try:
                return p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                reason = "not UTF-8 text"
            except OSError as exc:
                reason = exc.strerror or str(exc)
            print(
                f"Error: could not read --content-file {safe_terminal_line(str(p))}: "
                f"{safe_terminal_line(reason)}",
                file=sys.stderr,
            )
            sys.exit(1)
        if getattr(args, "content", None) is not None:
            return args.content
        if not sys.stdin.isatty():
            return _read_stdin()
        print(
            "Error: provide --content, --content-file, or pipe content via stdin", file=sys.stderr
        )
        sys.exit(1)

    def _slug_segment(slug: str) -> str:
        """Return *slug* as one encoded URL path segment, or exit 2.

        The slug is spliced into ``/api/artifacts/<slug>``. Unencoded, a slug
        like ``x/publish`` reaches a different route (DELETE on it unpublishes
        ``x``) and ``?``/``#`` cut the path short; ``.`` and ``..`` are dot
        segments a URL normalizer collapses. Real slugs are none of these, so
        refuse them and the empty slug outright, and encode everything else.
        """
        if not slug or "/" in slug or slug in (".", ".."):
            print(
                f"Error: invalid artifact slug {slug!r}: it must be non-empty, "
                "not '.' or '..', and contain no '/'",
                file=sys.stderr,
            )
            sys.exit(2)
        return urllib.parse.quote(slug, safe="")

    def _parse_tags(s: str | None) -> list[str]:
        if not s:
            return []
        return [t.strip() for t in s.split(",") if t.strip()]

    if action == "list":
        params: list[str] = []
        for k in ("tag", "kind", "q"):
            v = getattr(args, k, None)
            if v:
                params.append(f"{k}={urllib.parse.quote(v)}")
        path = "/api/artifacts" + (f"?{'&'.join(params)}" if params else "")
        d = _request("GET", path)
        if d.get("error"):
            print(f"Error: {d['error']}", file=sys.stderr)
            sys.exit(1)
        items = d.get("artifacts", [])
        if not items:
            print("No artifacts.")
            return
        for a in items:
            # Every cell prints the same way, on one line, so a stored value
            # holding a newline or control character cannot break the table.
            tags = (
                f"  [{safe_terminal_line(', '.join(str(t) for t in a.get('tags') or []))}]"
                if a.get("tags")
                else ""
            )
            print(
                f"{safe_terminal_line(str(a.get('slug', '?'))):<40s}  "
                f"v{safe_terminal_line(str(a.get('version', '?'))):<3} "
                f"{safe_terminal_line(str(a.get('kind', '?'))):<10}{tags}  "
                f"{safe_terminal_line(str(a.get('name', '?')))}"
            )
        return

    if action == "show":
        seg = _slug_segment(args.slug)
        version = getattr(args, "version", None)
        path = f"/api/artifacts/{seg}"
        if version is not None:
            path = f"/api/artifacts/{seg}/versions/{int(version)}"
        docx_arg = getattr(args, "docx", None)
        xlsx_arg = getattr(args, "xlsx", None)
        out_arg = docx_arg if docx_arg is not None else xlsx_arg
        noun = "Word file" if docx_arg is not None else "spreadsheet file"
        shown = ""
        if out_arg is not None:  # an empty name is refused below, never swallowed
            shown = safe_terminal_line(Path(out_arg).name) or "an empty name"
            try:
                target = Path(out_arg).expanduser()
                refused = not target.name or is_sensitive_path(str(target.resolve()))
            except (OSError, RuntimeError, ValueError):
                refused = True
            if refused:
                print(f"Error: cannot write a {noun} to {shown}", file=sys.stderr)
                sys.exit(1)
        d = _request("GET", path)
        if d.get("error"):
            print(f"Error: {d['error']}", file=sys.stderr)
            sys.exit(1)
        if out_arg is not None:
            kind = str(d.get("kind"))
            if kind not in ("markdown", "text"):
                print(
                    f"Error: a {safe_terminal_line(kind)} artifact cannot be written as a "
                    f"{noun} (markdown or text only)",
                    file=sys.stderr,
                )
                sys.exit(2)
            from kiro_crew.artifact_docx import DocxTooLarge, write_docx, write_new_file
            from kiro_crew.artifact_xlsx import NoTables, XlsxTooLarge
            from kiro_crew.artifact_xlsx import build as build_xlsx

            source = d.get("content")
            source = source if isinstance(source, str) else ""
            try:
                if docx_arg is not None:
                    write_docx(source, target, kind == "markdown")
                else:
                    write_new_file(build_xlsx(source), target)
            except (DocxTooLarge, XlsxTooLarge):
                print(f"Error: too large to write as a {noun}", file=sys.stderr)
                sys.exit(1)
            except NoTables:
                print("Error: the artifact has no table to write", file=sys.stderr)
                sys.exit(1)
            except FileExistsError:
                print(f"Error: {shown} already exists; nothing written", file=sys.stderr)
                sys.exit(1)
            except (OSError, RuntimeError, ValueError) as exc:  # never str(exc): it quotes a path
                print(
                    f"Error: could not write {shown}: {type(exc).__name__}",
                    file=sys.stderr,
                )
                sys.exit(1)
            print(f"Wrote {shown}")
            return
        if getattr(args, "meta", False):
            d.pop("content", None)
            print(json.dumps(d, indent=2))
        else:
            print(d.get("content") or "")
        return

    if action == "save":
        body: dict = {
            "name": args.name,
            "content": _read_content(args),
            "tags": _parse_tags(getattr(args, "tags", None)),
        }
        # An explicit --slug is forwarded whenever it is not None, INCLUDING the
        # empty string. "" is a slug the caller named, not a request to derive
        # one, and the store refuses it; truthy filtering would swallow it and
        # silently take the derive-and-suffix branch instead.
        slug_arg = getattr(args, "slug", None)
        if slug_arg is not None:
            body["slug"] = slug_arg
        for k in ("kind", "description"):
            v = getattr(args, k, None)
            if v:
                body[k] = v
        d = _request("POST", "/api/artifacts", body)
        if d.get("error"):
            print(f"Error: {d['error']}", file=sys.stderr)
            sys.exit(1)
        slug = d.get("slug", "?")
        print(f"Saved: slug={slug} version={d.get('version', 1)}")
        # Present only when the slug was derived from --name, because that is the
        # branch where a taken slug resolves by suffixing. That reads as success
        # (exit 0, "version=1"), which is how a re-save of corrected content ends
        # up published at a slug nobody looks at while the original keeps serving
        # the old text. Name the slug that was taken and the verb that versions in
        # place. An explicit --slug cannot land here: the store refuses it rather
        # than renaming — 409 when the slug is taken, 400 when it is malformed
        # (the empty string included) — so both surface on the error path above.
        taken = d.get("slug_collided_with")
        if taken:
            print(
                f"Warning: slug '{taken}' is already taken, so this created a NEW "
                f"artifact at '{slug}' rather than a new version of '{taken}'. "
                f"To version the existing artifact in place, use: "
                f"kirocrew artifact update {taken}",
                file=sys.stderr,
            )
        # Relayed from the gateway (same pattern as slug_collided_with): the
        # handler computes the theme-contrast verdict at the convergence
        # point, so this CLI path hears it without duplicating the detector.
        # Advisory only.
        if d.get("theme_contrast_warning"):
            print(
                "Warning: content hardcodes colors with no theme variables — it "
                "will clash in dark/light/custom dashboard themes. Prefer "
                "var(--text,#111) / var(--bg,#fff) style fallbacks (see the "
                "widgets skill's theme table).",
                file=sys.stderr,
            )
        return

    if action == "update":
        slug = args.slug
        seg = _slug_segment(slug)
        body = {}
        # Only read stdin when explicit content args are absent. In non-
        # interactive environments (CI, cron, piped /dev/null) sys.stdin.isatty()
        # returns False even when the user only intends a metadata update —
        # if we read stdin unconditionally, an empty pipe would send
        # content="" and wipe the artifact's content. Require an explicit
        # content arg or non-empty stdin to overwrite content.
        if getattr(args, "content", None) is not None or getattr(args, "content_file", None):
            body["content"] = _read_content(args)
        elif not sys.stdin.isatty():
            stdin_data = _read_stdin()
            if stdin_data:
                body["content"] = stdin_data
        if getattr(args, "name", None):
            body["name"] = args.name
        if getattr(args, "description", None) is not None:
            body["description"] = args.description
        if getattr(args, "tags", None) is not None:
            body["tags"] = _parse_tags(args.tags)
        if not body:
            print("Error: provide content/--name/--description/--tags", file=sys.stderr)
            sys.exit(1)
        d = _request("PATCH", f"/api/artifacts/{seg}", body)
        if d.get("error"):
            print(f"Error: {d['error']}", file=sys.stderr)
            sys.exit(1)
        print(f"Updated: slug={d.get('slug', slug)} version={d.get('version', '?')}")
        # Relayed from the gateway (see the save action above), so a script
        # PATCHing a hardcoded-palette page hears it too. Advisory only; the
        # update succeeded.
        if d.get("theme_contrast_warning"):
            print(
                "Warning: content hardcodes colors with no theme variables — it "
                "will clash in dark/light/custom dashboard themes. Prefer "
                "var(--text,#111) / var(--bg,#fff) style fallbacks (see the "
                "widgets skill's theme table).",
                file=sys.stderr,
            )
        return

    if action == "delete":
        slug = args.slug
        d = _request("DELETE", f"/api/artifacts/{_slug_segment(slug)}")
        if d.get("error"):
            print(f"Error: {d['error']}", file=sys.stderr)
            sys.exit(1)
        print(f"Deleted: {slug}")
        return

    if action == "versions":
        slug = args.slug
        d = _request("GET", f"/api/artifacts/{_slug_segment(slug)}/versions")
        if d.get("error"):
            print(f"Error: {d['error']}", file=sys.stderr)
            sys.exit(1)
        versions = d.get("versions", [])
        if not versions:
            print(f"No versions for {slug}.")
        else:
            print(", ".join(f"v{v}" for v in versions))
        return

    print(
        "Usage: kirocrew artifact {list|show|save|update|delete|versions}",
        file=sys.stderr,
    )
    sys.exit(2)
