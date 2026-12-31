"""Shared helper for triggering cron jobs via the dashboard API."""

from __future__ import annotations

import http.client
import io
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from kiro_crew.instances import run_marker
from kiro_crew.loopback_http import (
    deadline_expired,
    gateway_socket_kwargs,
    http_error_reason,
    loopback_dial_host,
    loopback_url_host,
    loopback_urlopen,
    unix_socket_urlopen,
)

# The cron tools' job-id grammar, read here so the trigger and the schemas cannot
# disagree; ``mcp_cron`` reads it from this module.
from kiro_crew.validation_parts.input_bounds import _JOB_ID_RE

_TIMEOUT_SECS = 10  # endpoint returns immediately after starting execution


#: HTTP status the run endpoint answers when the job already has a run in flight.
ALREADY_RUNNING_STATUS = 409
#: The ``code`` of the gateway's 409 for a job already running. Only that 409 is
#: :data:`ALREADY_RUNNING_STATUS`: a busy store or a restart answers 409 too, and no
#: run started for either.
ALREADY_RUNNING_CODE = "already_running"

#: ``code`` of the run endpoint's 404 for a job that ran and was then removed.
RAN_AND_REMOVED_CODE = "job_removed_after_run"
_NOT_FOUND_BODY_BYTES = 4096


def _not_found_message(job_id: str, err: urllib.error.HTTPError) -> str:
    """The 404 line, naming the run when the gateway says the job ran and was removed."""
    try:
        body = json.loads(err.read(_NOT_FOUND_BODY_BYTES))
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        body = None
    ran_at = None
    if isinstance(body, dict) and body.get("code") == RAN_AND_REMOVED_CODE:
        ran_at = body.get("last_run_at")
    if not isinstance(ran_at, (int, float)) or isinstance(ran_at, bool) or ran_at <= 0:
        return f"Job not found: {job_id}"
    try:
        when = datetime.fromtimestamp(ran_at).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    except (OverflowError, OSError, ValueError):
        return f"Job not found: {job_id}"
    return f"Job not found: {job_id} (it already ran at {when} and was removed)"


def trigger_cron_job(
    job_id: str,
    port: int,
    secret_path: Path,
    identity_headers: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """POST to the gateway dashboard to trigger a cron job immediately.

    Returns (success, message) tuple.
    """
    ok, message, _status = trigger_cron_job_status(
        job_id, port, secret_path, identity_headers=identity_headers
    )
    return ok, message


def trigger_cron_job_status(
    job_id: str,
    port: int,
    secret_path: Path,
    identity_headers: Mapping[str, str] | None = None,
    *,
    via_socket: bool = False,
) -> tuple[bool, str, int | None]:
    """:func:`trigger_cron_job` plus the HTTP status of a refused trigger.

    The status is ``None`` on success and when no HTTP answer arrived, so a caller
    can tell "already running" (:data:`ALREADY_RUNNING_STATUS`) from a failure
    without reading the message text.

    *identity_headers* names the session the trigger acts for (the cron MCP
    server passes its own key and token; the CLI in an agent's sandboxed shell its
    session's). *via_socket* keeps the gateway's Unix socket for a caller that
    names a session, so the kernel attests a key that arrives without a token. It
    goes over the socket ONLY: the request carries the session's token, which a
    process holding the TCP port must never receive, so a missing socket is an
    unreachable gateway rather than a TCP retry.
    """
    if not _JOB_ID_RE.fullmatch(job_id):
        return False, f"Invalid job ID format: {job_id}", None

    url = f"http://{loopback_url_host(port)}:{port}/api/crons/{job_id}/run"
    headers: dict[str, str] = dict(identity_headers or {})
    # Credential for the LISTENER first: the shared file has one slot per data
    # home and a second gateway generation replaces it, so reading a home-wide
    # file while another generation owns *port* is a guaranteed 403.
    #
    # The named *secret_path* is the FALLBACK, not an override, and that order is
    # dictated by the callers: both pass the home-wide file, which is precisely the
    # file the per-port read exists to outrank. Preferring the named path would
    # reinstate the defect.
    #
    # The cost, stated rather than hidden: a crash-orphaned per-port credential is
    # preferred over a correct named path, so a caller naming another home's
    # credential for a port this home once served would send the stale one. No
    # caller does that; closing it means this parameter going away, not the order
    # flipping.
    #
    # This dials a loopback literal (``loopback_dial_host(port)``), so the credential is
    # resolved for THAT listener first (``read_listener_secret``): a port names a SET of listeners,
    # and the address-keyed read refuses to hand the credential to whatever else
    # holds the port. When the gateway published listener entries but none covers
    # the dialled family, that is the desync -- fail closed, do NOT fall back. When
    # it published NONE (an older gateway, or one that could not name its bound
    # address), fall back to the port-keyed read, then the named path -- but only
    # when absence is PROVEN (``has_listener_entries(port) is False``); an
    # enumeration error returns ``None``, absence is unproven, so fail closed
    # rather than downgrade to the port-keyed credential over an unreadable run/.
    # The named path is never outranked by the home-wide ``.local_secret`` here,
    # which is why this does its own resolution rather than delegating to
    # ``read_local_secret``: that helper's tail is the very home-wide file a
    # second generation replaces.
    secret = run_marker.read_listener_secret(port, loopback_dial_host(port))
    if not secret and run_marker.has_listener_entries(port) is False:
        secret = run_marker.read_secret(port)
        if not secret:
            try:
                secret = secret_path.read_text().strip()
            except FileNotFoundError:
                pass
    if secret:
        headers["X-Internal-Secret"] = secret
    try:
        # data=b"" is required by urllib to send a POST (not GET)
        req = urllib.request.Request(url, method="POST", data=b"", headers=headers)
        if via_socket:
            # Socket only (see above): ``unix_socket_urlopen`` has no TCP handler.
            from kiro_crew.dashboard.urls import dashboard_socket_path

            opened = unix_socket_urlopen(
                req, _TIMEOUT_SECS, socket_path=dashboard_socket_path(port)
            )
        else:
            # A caller that names a session is placed by that; the CLI names none.
            over = {} if identity_headers else gateway_socket_kwargs(port)
            opened = loopback_urlopen(req, timeout=_TIMEOUT_SECS, **over)
        with opened as resp:
            try:
                body = json.loads(resp.read())
            except (ValueError, http.client.HTTPException):
                body = None
            if not isinstance(body, dict):
                # The POST was taken, so the job may have started: no retry hint.
                return (
                    False,
                    "Error: gateway returned an unreadable answer; the trigger may have run",
                    None,
                )
            if body.get("ok"):
                name = body.get("name", job_id)
                return True, f"Triggered job: {name} ({job_id})", None
            return False, f"Error: {body.get('error', 'unknown')}", None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False, _not_found_message(job_id, e), e.code
        status: int | None = e.code
        if e.code == ALREADY_RUNNING_STATUS:
            # Read once: the code decides the status, the reason is shown.
            try:
                raw = e.read(8192)
            except (OSError, http.client.HTTPException):
                raw = b""
            try:
                code = json.loads(raw).get("code") if raw else None
            except (ValueError, AttributeError):
                code = None
            if code != ALREADY_RUNNING_CODE:
                status = None  # a 409 for any other reason: no run is in progress
            e = urllib.error.HTTPError(e.url, e.code, e.msg, e.hdrs, io.BytesIO(raw))
        reason = http_error_reason(e)
        if reason:
            return False, f"Error: HTTP {e.code}: {reason}", status
        return False, f"Error: HTTP {e.code}", status
    except (urllib.error.URLError, OSError) as e:
        # A timeout means the gateway took the trigger and is still working, so
        # it is up but busy, not gone. The trigger POST is not idempotent, so
        # the message does not invite a blind retry.
        if deadline_expired(e):
            return (
                False,
                "Error: gateway is busy (up but did not answer); the trigger may have run",
                None,
            )
        return False, "Error: cannot reach gateway. Is `kirocrew gateway` running?", None
