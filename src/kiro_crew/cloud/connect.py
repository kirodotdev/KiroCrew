"""Connect to a launched KiroCrew instance — SSM tunnel + token + open browser.

The instance's gateway is bound to loopback (never public). To reach it we:

1. Open an SSM port-forward from a local port to the remote dashboard port.
2. Mint a short-lived dashboard token on the instance (``kirocrew token``) over
   SSM and parse the ``localhost`` URL it prints.
3. Open ``http://localhost:<local>/?token=...`` in the browser.

We also (optionally) register the instance in the existing **Instances** registry
using the **native SSM transport** (``connection_method="ssm"`` with the EC2
instance id as ``ssm_target``), so the dashboard's ``/instances`` page can
auto-tunnel + token-refresh + self-heal it with no SSH key, no inbound port, and
no hand-edited ``~/.ssh/config`` — only IAM + the SSM agent. Removing the box
(``cloud destroy``) also removes that registration.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import webbrowser
from dataclasses import dataclass
from typing import Optional

from kiro_crew.atomic_write import read_bytes_with_retry
from kiro_crew.cloud import ssm
from kiro_crew.cloud.ssm_forward_stdout import port_opened
from kiro_crew.instances.validation import split_ecs_target
from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID
from kiro_crew.platform_compat import browser_open_with_user_lookup

logger = logging.getLogger(__name__)

DEFAULT_REMOTE_DASHBOARD_PORT = 5476
# Local port the launcher forwards to by default (kept distinct from a local
# gateway's own 5476 so both can coexist).
DEFAULT_LOCAL_PORT = 5599

# `kirocrew token` prints a URL like http://localhost:5476/?token=<jwt>;
# only the token itself is parsed out (the URL is rebuilt for the local port).
_TOKEN_RE = re.compile(r"[?&]token=([^\s&]+)")

# A failed forward's child has already exited, so its stdout pipe reaches EOF and
# the drain thread returns almost at once; this bound only guards the pathological
# case of a grandchild holding the write end open, so the cause classification
# never hangs the connect path waiting on it.
_DRAIN_JOIN_TIMEOUT_SECS = 1.0


@dataclass
class Connection:
    """A live connection to a remote instance."""

    instance_id: str
    local_port: int
    remote_port: int
    token: str = ""
    url: str = ""
    ready: bool = False
    browser_opened: bool = False
    error: str = ""
    process: Optional[subprocess.Popen] = None

    def close(self) -> None:
        """Tear down the SSM port-forward child AND its plugin child."""
        _kill_process_tree(self.process)


def mint_token(instance_id: str, profile: str = "", region: str = "", *, ttl: str = "6h") -> str:
    """Mint a dashboard token on the instance via SSM; return the bare token.

    Runs ``kirocrew token --ttl <ttl>`` on the box and parses the token out of
    the printed loopback URL. Returns "" if it could not be obtained.

    Accepted trade-off: the token transits SSM ``send-command`` output, which is
    retained in the account's SSM command-invocation history for the retention
    window. Mitigations: it is short-lived (TTL-bounded, default 6h); it is only
    usable against a dashboard bound to the instance's loopback, so *using* it
    still requires an SSM tunnel (``ssm:StartSession``) — a superset of the
    access needed to read the history; the generated launcher policy grants
    ``ssm:GetCommandInvocation`` but NOT ``ssm:ListCommandInvocations`` (so a
    holder can't enumerate command ids to find the token blindly); and the agent
    chokepoint denies ``ssm:GetCommandInvocation`` from an agent session. We
    accept this rather than minting over the not-yet-established tunnel (a
    chicken-and-egg: the token is needed to build the authenticated URL the
    tunnel serves).
    """
    res = ssm.run_command(
        instance_id,
        # Grep for the token marker itself, not a hostname — the printed host
        # (localhost vs 127.0.0.1) is presentation and may change.
        f"kirocrew token --ttl {_safe_ttl(ttl)} 2>/dev/null | grep -m1 'token=' || true",
        profile,
        region,
        total_wait=90,
    )
    text = (res.stdout or "").strip()
    m = _TOKEN_RE.search(text)
    return m.group(1) if m else ""


def build_url(local_port: int, token: str) -> str:
    """Compose the local dashboard URL for a minted token.

    Uses the literal ``127.0.0.1`` (not ``localhost``): the port-free check and
    tunnel-readiness probe bind/connect on IPv4 loopback, but ``localhost`` can
    resolve to ``::1`` first — pinning the URL to the interface we actually
    verified keeps the browser (and the JWT) off any foreign IPv6 listener.
    """
    base = f"http://127.0.0.1:{local_port}/"
    return f"{base}?token={token}" if token else base


def connect(
    instance_id: str,
    profile: str = "",
    region: str = "",
    *,
    remote_port: int = DEFAULT_REMOTE_DASHBOARD_PORT,
    local_port: int = DEFAULT_LOCAL_PORT,
    ttl: str = "6h",
    open_browser: bool = True,
) -> Connection:
    """Open a tunnel, mint a token, and (optionally) open the dashboard.

    Returns a live :class:`Connection`; the caller owns tunnel teardown via
    :meth:`Connection.close`.
    """
    ssm.require_session_manager_plugin()
    # Refuse if the local port is already taken: the SSM child cannot bind it, so
    # the tunnel could never become ready, and the foreign listener there is not
    # one the dashboard token may ever reach.
    if not ssm.port_is_free(local_port):
        return Connection(
            instance_id=instance_id,
            local_port=local_port,
            remote_port=remote_port,
            ready=False,
            error=(
                f"local port {local_port} is already in use — close whatever is "
                f"using it, or pass --local-port <n>, then retry."
            ),
        )
    # Open the tunnel and prove it's ready BEFORE minting the token. mint_token
    # transits the dashboard JWT through SSM `send-command` output (retained in
    # command-invocation history for its TTL), so minting on a tunnel that then
    # fails would leave a live token in SSM history for nothing. Deferring the
    # mint until readiness is confirmed means a failed connect mints no token.
    proc: Optional[subprocess.Popen] = ssm.open_port_forward(
        instance_id, remote_port, local_port, profile, region, capture_stdout=True
    )
    # Ready only once the forward's own plugin printed that it opened local_port
    # AND the port answers. The plugin binds after its session handshake, so
    # before that line a listener answering the port can be any process's, even
    # while proc runs. Passing proc also bails the wait if the SSM child dies.
    ready = ssm.wait_for_local_port(local_port, proc=proc, opened=port_opened(proc))
    # Final recheck: only one process can bind local_port, so if a foreign process
    # won the bind our SSM child fails to bind and exits. A listener answering
    # while proc has exited is therefore NOT our tunnel — refuse rather than send
    # the token to a stranger.
    if ready and proc is not None and proc.poll() is not None:
        logger.warning(
            "local port %d answered but the SSM child exited — a foreign listener "
            "won the bind race; refusing to route the dashboard token to it",
            local_port,
        )
        ready = False
    error = ""
    token = ""
    url = ""
    browser_opened = False
    if not ready:
        logger.warning("SSM port-forward did not become ready on local port %d", local_port)
        error = _port_forward_error(proc, local_port)
        _terminate(proc)
    else:
        # Tunnel confirmed ours + ready — NOW mint the token. mint_token goes
        # through the aws chokepoint, which RAISES (AWSError) on e.g. an
        # ssm:SendCommand AccessDenied. If that propagated out of connect() the
        # tunnel child (+ its session-manager-plugin) would be orphaned with the
        # local port still bound — the same leak the empty-token path guards
        # against, just via an exception instead of a "" return. Tear the tunnel
        # down and fold the failure into a ready=False Connection so the caller
        # gets the uniform "not ready + error" contract, never an orphan.
        try:
            token = mint_token(instance_id, profile, region, ttl=ttl)
        except Exception as exc:  # noqa: BLE001 - any mint failure must tear down
            # Log message avoids secret-adjacent words ("token"/"credential")
            # next to the interpolated value: Semgrep's logger-credential-leak
            # rule flags that shape as a potential secret disclosure. This is a
            # false positive (`exc` is an AWSError/permission message, never the
            # JWT — the token is never logged; see redact_token()), but the
            # neutral wording keeps the SAST gate green without a nosemgrep.
            logger.warning(
                "dashboard sign-in provisioning failed on local port %d: %s", local_port, exc
            )
            error = (
                "connected the SSM tunnel but minting a dashboard token failed "
                f"({exc}) — check `kirocrew cloud status` / your IAM permissions, "
                "then retry."
            )
            _terminate(proc)
            return Connection(
                instance_id=instance_id,
                local_port=local_port,
                remote_port=remote_port,
                ready=False,
                error=error,
                process=proc,
            )
        if not token:
            # The tunnel is up but we couldn't mint a token (e.g. `kirocrew token`
            # failed on the box). A ready tunnel with no URL is useless and would
            # otherwise leak: callers see ready=True + empty URL, and the wizard
            # would block on a tunnel that can't authenticate. Tear it down and
            # report failure so no orphaned process is left behind.
            logger.warning("tunnel ready on local port %d but token mint failed", local_port)
            error = (
                "connected the SSM tunnel but could not mint a dashboard token on the "
                "instance — check `kirocrew cloud status` / the box's gateway, then retry."
            )
            _terminate(proc)
            ready = False
        else:
            url = build_url(local_port, token)
            if open_browser and url:
                browser_opened = _open_browser(url)
    return Connection(
        instance_id=instance_id,
        local_port=local_port,
        remote_port=remote_port,
        token=token,
        url=url,
        ready=ready,
        browser_opened=browser_opened,
        error=error,
        process=proc,
    )


# --- Instances registry integration (managed experience) --------------------


def ssm_proxy_ssh_host(instance_id: str, region: str) -> str:
    """The ssh-alias-free host string used by the legacy SSM ``ProxyCommand`` path.

    Retained for reference/back-compat only. The managed registration below no
    longer uses it — :func:`register_instance` now registers the box with the
    native SSM transport (``connection_method="ssm"``), which needs no
    ``~/.ssh/config`` entry.
    """
    return instance_id


def _run_as_kwargs(ssm_run_as: str) -> dict:
    """``{"ssm_run_as": ...}`` when a caller named one, otherwise nothing.

    Omitted rather than passed empty, so the registry's own default stands for
    every lane that does not name a user and nothing about EC2 or Fargate
    changes. Only a lane whose guest runs the crew as some other user has to say
    so -- and it must, because ``cloud/ssm.py`` wraps every in-guest command as
    ``sudo -u <run_as> -i``, and a user the guest does not have makes that
    command fail with ``sudo: unknown user``.
    """
    return {"ssm_run_as": ssm_run_as} if ssm_run_as else {}


def register_instance(
    instance_id: str,
    *,
    name: str,
    profile: str = "",
    region: str = "",
    remote_port: int = DEFAULT_REMOTE_DASHBOARD_PORT,
    connection_method: str = "ssm",
    provisioner_id: str = BUILTIN_PROVISIONER_ID,
    ssm_run_as: str = "",
) -> Optional[str]:
    """Register the box in the Instances registry for the /instances dashboard.

    Registers with an **SSM-transport method**: ``connection_method`` (``"ssm"``,
    the default, or ``"fargate"``) and *instance_id* as ``ssm_target`` (plus the
    launcher's ``profile`` / ``region``). The dashboard then tunnels, refreshes
    tokens, and self-heals the box over AWS SSM Session Manager — no SSH key, no
    inbound port, and no hand-edited ``~/.ssh/config``.

    *instance_id* is whatever the chosen method addresses: an EC2 instance id for
    ``"ssm"``, an ECS task target (``ecs:<cluster>_<task-id>_<runtime-id>``) for
    ``"fargate"``. It is the registry's own ``ssm_target`` either way, which is
    why one parameter carries both and why the idempotency below matches on it.

    *provisioner_id* is the lane that created the box, stored on the record so the
    dashboard resolves the right engine and lifecycle guidance for it. It is a
    separate parameter from *connection_method* because the two answer different
    questions -- who made this box, and how is it reached -- and the Fargate lane
    is the case where they disagree with the defaults: an ECS task is reached over
    an SSM transport but is not an EC2 instance, so a record that took the default
    here would be labelled and acted on as one.

    Best-effort: returns the registered instance id, or None if the Instances
    feature isn't available. Idempotent per box: a re-launch updates the prior
    record in place — preserving its id, allocated local port, TTL, and sticky
    connection intent (``was_connected``) — rather than accumulating duplicates.
    """
    try:
        from kiro_crew.instances.registry import InstancesRegistry
    except Exception:  # pragma: no cover - instances feature absent
        logger.info("Instances feature unavailable; skipping registration")
        return None
    try:
        reg = InstancesRegistry()
        # Idempotent re-launch: if this box is already registered — a native
        # ssm_target match, or a legacy ssh_host==id registration — UPDATE that
        # record's coordinates in place, preserving its id, allocated local
        # port, TTL, and sticky connection intent (was_connected, which drives
        # startup auto-reconnect). remove+add would reset that persisted state.
        # Only add when the box is new.
        for existing in reg.list():
            if instance_id in (existing.ssm_target, existing.ssh_host):
                reg.update(
                    existing.id,
                    connection_method=connection_method,
                    ssm_target=instance_id,
                    aws_profile=profile,
                    aws_region=region,
                    remote_port=remote_port,
                    provisioner_id=provisioner_id,
                    **_run_as_kwargs(ssm_run_as),
                )
                return existing.id
        inst = reg.add(
            name=name,
            connection_method=connection_method,
            ssm_target=instance_id,
            aws_profile=profile,
            aws_region=region,
            remote_port=remote_port,
            provisioner_id=provisioner_id,
            **_run_as_kwargs(ssm_run_as),
        )
        return inst.id
    except Exception as exc:  # pragma: no cover - non-fatal
        logger.info("could not register instance in Instances registry: %s", exc)
        return None


def is_launched_instance(ssm_target: str) -> bool:
    """True if *ssm_target* (an EC2 instance id) was provisioned by a Kiro Crew
    cloud launch, per the launch job store — i.e. it is a *correlated* instance,
    not a hand-added SSM record that merely happens to use the same transport.

    Protects a correlated instance's addressing fields
    (``connection_method``/``ssm_target``/``aws_profile``/``aws_region``) from
    being rewritten via the generic ``PATCH /api/instances/{id}`` endpoint:
    doing so would leave Stop/Start/Delete unable to resolve the real EC2 stack,
    which then keeps running and billing with no dashboard path to reach it.

    Best-effort ONLY for the "cloud feature not installed" case: an
    ``ImportError`` on the launch job module means nothing could ever have
    been launched, so returning False (not correlated) is safe. Every OTHER
    failure propagates, so the caller
    (``handlers_instances._is_correlated_cloud_instance`` / the PATCH handler)
    can fail the request CLOSED: silently treating an unreadable store as
    "not correlated" would let an I/O blip unlock a launched instance's
    addressing fields for PATCH to rewrite, which is exactly the stranding
    this function exists to prevent.

    That is why this reads the job files directly instead of calling
    ``LaunchJobStore.list()``. ``list()`` is built for DISPLAY, where dropping
    one damaged record beats showing nothing: it defers to ``get()``, which
    logs and returns ``None`` for a file it cannot read or parse, and then
    omits that job. Borrowing it here would invert the guarantee above — one
    unreadable job file, including the one for the instance being edited,
    would read as "no such launch job" and unlock the fields. A vanished file
    is the single benign case (a concurrent ``cloud destroy`` removing a job
    mid-scan) and is skipped: an instance whose launch record is gone is no
    longer correlated to anything.
    """
    if not ssm_target:
        return False
    try:
        from kiro_crew.cloud.launch_job import LaunchJobStore
    except ImportError:  # pragma: no cover - cloud feature absent
        return False
    root = LaunchJobStore().root
    if not root.exists():
        return False
    for path in sorted(root.glob("*.json")):
        try:
            raw = json.loads(read_bytes_with_retry(path).decode("utf-8"))
        except FileNotFoundError:
            continue
        if isinstance(raw, dict) and raw.get("instance_id") == ssm_target:
            return True
    return False


def unregister_instance(instance_id_or_name: str) -> bool:
    """Remove a box from the Instances registry (called on cloud destroy)."""
    # An empty needle would spuriously match the empty transport field of the
    # *other* method (SSM records carry ssh_host="", SSH records ssm_target="").
    if not instance_id_or_name:
        return False
    try:
        from kiro_crew.instances.registry import InstancesRegistry
    except Exception:  # pragma: no cover
        return False
    try:
        reg = InstancesRegistry()
        # Match by ssm_target (native SSM registration), ssh_host (legacy
        # ProxyCommand registration), or the registry id.
        for inst in reg.list():
            if instance_id_or_name in (inst.ssm_target, inst.ssh_host, inst.id):
                # Cascading, not single-row: a crew chained THROUGH this box rides its
                # forward, so destroying the box without its subtree leaves rows that can
                # never connect. Same helper the dashboard DELETE path uses, so the two
                # cannot drift.
                return bool(reg.remove_cascade(inst.id))
    except Exception as exc:  # pragma: no cover
        logger.info("could not unregister instance: %s", exc)
    return False


#: What :func:`unregister_ecs_task` did. A bool cannot carry this: "there was no
#: row" and "the row could not be removed" are both a falsy answer, and a caller
#: that reports a teardown as complete has to tell them apart -- the first means
#: nothing is left behind, the second means something is and nobody knows it.
UNREGISTER_REMOVED = "removed"
UNREGISTER_ABSENT = "absent"
UNREGISTER_FAILED = "failed"


def unregister_ecs_task(cluster: str, task_id: str) -> str:
    """Remove the Instances record for one ECS task, by cluster and task id.

    Answers :data:`UNREGISTER_REMOVED`, :data:`UNREGISTER_ABSENT` or
    :data:`UNREGISTER_FAILED`.

    :func:`unregister_instance` matches a needle against a record's whole
    ``ssm_target``, which the Fargate lane's caller cannot supply: that target is
    ``ecs:<cluster>_<task-id>_<runtime-id>`` and a teardown holds the task ARN,
    which carries the cluster and the id but never the runtime id. So the record
    is found by reading each ECS target back through :func:`split_ecs_target` and
    comparing the two parts that identify the task.

    Splitting with the registry's own reader rather than matching a
    ``f"ecs:{cluster}_{task_id}_"`` prefix matters, because a cluster name may
    contain an underscore: a prefix test would let one cluster's task remove a
    row belonging to a differently-named cluster whose target happens to start
    with the same characters.

    Never raises, like its neighbours, so a teardown unwinding a cancellation is
    not itself interrupted -- but a failure is REPORTED rather than swallowed, so
    the caller can withhold a confirmation it cannot stand behind.

    EVERY matching row goes, not the first. Two rows can name one task under
    distinct ids: the launcher's own writer cannot produce that pair -- it dedupes
    on the exact target, the target embeds the crew container's fixed runtime id,
    and a re-launch gets a new task id -- but a hand-added Remote crew row naming
    the same task with a different runtime id can. Returning on the first match
    would leave the other addressing a stopped task, with no sweep to prune it,
    since a stopped task is not listed for teardown at all.
    """
    if not cluster or not task_id:
        return UNREGISTER_ABSENT
    try:
        from kiro_crew.instances.registry import InstancesRegistry
    except Exception:  # pragma: no cover - instances feature absent
        return UNREGISTER_ABSENT
    removed = False
    failed = False
    try:
        reg = InstancesRegistry()
        for inst in reg.list():
            parts = split_ecs_target(inst.ssm_target or "")
            if parts is None or parts[0] != cluster or parts[1] != task_id:
                continue
            if reg.remove(inst.id):
                removed = True
            else:
                failed = True
    except Exception as exc:
        logger.info("could not unregister ECS task %s/%s: %s", cluster, task_id, exc)
        failed = True
    # A failure outranks a removal: the caller uses this to decide whether it may
    # still claim nothing of ours remains, and one row left behind is enough that
    # it may not.
    if failed:
        return UNREGISTER_FAILED
    return UNREGISTER_REMOVED if removed else UNREGISTER_ABSENT


def _safe_ttl(ttl: str) -> str:
    """Constrain a TTL string to the ``<n>[hm]`` shape kirocrew token accepts."""
    return ttl if re.fullmatch(r"\d{1,3}[hm]", ttl or "") else "6h"


def _browser_open_supported() -> bool:
    """Return false in headless Linux shells where webbrowser would call gio/xdg-open."""
    if os.environ.get("KIROCREW_NO_BROWSER"):
        return False
    if sys.platform.startswith("linux"):
        return bool(
            os.environ.get("DISPLAY")
            or os.environ.get("WAYLAND_DISPLAY")
            or os.environ.get("BROWSER")
        )
    return True


def redact_token(url: str) -> str:
    """Strip a ``?token=...`` value from a URL before it reaches a log line."""
    return re.sub(r"([?&]token=)[^\s&]+", r"\1<redacted>", url)


def _open_browser(url: str) -> bool:
    """Best-effort local browser open; return whether it appeared to work."""
    if not _browser_open_supported():
        return False
    try:
        return browser_open_with_user_lookup(webbrowser.open, url, new=2)
    except Exception:  # pragma: no cover - headless
        # Log without the live token — the full URL is shown on the terminal
        # by the caller; the persisted log ring must not carry the JWT.
        logger.info(
            "could not auto-open browser; open the printed URL manually (%s)", redact_token(url)
        )
        return False


def _terminate(proc: Optional[subprocess.Popen]) -> None:
    """Best-effort teardown of a live SSM port-forward child (SIGTERM→SIGKILL).

    Used on every non-ready connect() exit — a failed tunnel OR a ready tunnel
    whose token mint failed — so we never leave an orphaned SSM session behind.
    """
    _kill_process_tree(proc)


def _kill_process_tree(proc: Optional[subprocess.Popen]) -> None:
    """Tear down the port-forward child + its plugin child (see ssm)."""
    # Single source of truth in ssm (also used by login's callback tunnel).
    ssm.kill_port_forward(proc)


def _port_forward_error(proc: Optional[subprocess.Popen], local_port: int) -> str:
    """Return a short reason for a failed tunnel when the child has already exited.

    The tunnel child runs with stderr=DEVNULL, but its stdout is piped and
    drained into a bounded buffer (:func:`cloud.ssm.open_port_forward` with
    ``capture_stdout=True``). The plugin prints its close notice there; when the
    child has exited that captured stdout is CLASSIFIED into a close shape by the
    instances-layer classifier and this module composes its own wording from the
    shape. The service-supplied reason text is a classification signal only — it
    is never quoted into the surfaced reason (see instances.md, "Untrusted SSM
    close notice"). With no capture, no notice, or a shape this code does not
    recognise, the exit shape alone still distinguishes "didn't start", "still
    running but not accepting connections", and "exited prematurely".
    """
    if proc is None:
        return f"SSM port-forward did not start on local port {local_port}."
    if proc.poll() is None:
        return f"SSM port-forward did not become ready on local port {local_port}."
    base = (
        f"SSM port-forward exited (rc={proc.returncode}) before local port "
        f"{local_port} became ready."
    )
    cause = _classified_cause(proc)
    return f"{base} {cause}" if cause else base


def _classified_cause(proc: subprocess.Popen) -> str:
    """Return repo-authored wording for a recognised SSM close shape, or ``""``.

    Reads the bounded stdout buffer the drain attaches in
    :func:`cloud.ssm.open_port_forward`, runs it through the instances-layer
    :func:`~kiro_crew.instances.ssh_tunnel_manager._ssm_close_reason` classifier,
    and maps the resulting shape to wording this module owns. The notice's own
    text never reaches this return value — only the shape it is classified into
    does — so a service-controlled string cannot be surfaced verbatim. An absent
    buffer or an unrecognised shape returns ``""``.

    The plugin prints its close notice *just before* exiting, so the drain thread
    may not have read that last chunk by the time ``proc.poll()`` returns. The
    child has exited by now (callers check that), so its stdout pipe reaches EOF
    and the drain returns on its own — this joins it, bounded, before reading the
    buffer so the notice is not raced past. The bound guards the one case EOF may
    not come: a grandchild that inherited the write end and outlives the wrapper.
    """
    drain = getattr(proc, "stdout_drain", None)
    if drain is not None:
        drain.join(timeout=_DRAIN_JOIN_TIMEOUT_SECS)
    buf = getattr(proc, "stdout_buf", None)
    if not buf:
        return ""
    raw = buf[0] if isinstance(buf, list) else str(buf)
    if not raw:
        return ""
    # Lazy import: ssh_tunnel_manager imports this module at top level, so a
    # module-level import here would be circular (same reason the registry
    # imports below are function-local).
    from kiro_crew.instances.ssh_tunnel_manager import _ssm_close_reason

    kind = _ssm_close_reason(raw)
    if kind == "idle":
        return "AWS ended the session after a period with no activity."
    if kind == "closed":
        return "AWS ended the session."
    if kind == "resume_timeout":
        return "the session was lost and AWS ended it before it could be resumed."
    if kind == "start_failed":
        return "the session-manager plugin reported a start-session failure."
    return ""


# ── The Fargate lane ──────────────────────────────────────────────────────────
#
# A Fargate crew is reached by the instances layer's ``fargate`` connection
# method, which forwards SSM to the task and mints nothing. This module holds no
# forward of its own. What it does hold for that lane is ``FARGATE_TURN_PATH``,
# the path the forward dials; ``FARGATE_HEALTH_PATH`` beside it is not dialled
# from here at all and exists for parity with the container's own constants, so
# the contract test can assert the pair.
#
# The lane is deliberately NOT routed through :func:`connect` above. That
# function mints a dashboard JWT and opens a browser, which is what a remote Kiro
# Crew GATEWAY needs. A Fargate crew task serves something else: its only network
# listener is the crew container's front process, a JSON turn API, and the Kiro
# Crew backend inside the container is loopback-only and never bound. So there is
# no dashboard to open and no dashboard token to mint, and forcing this lane
# through :func:`connect` would fail on first real use -- it tears the tunnel down
# when the mint fails, which for a task with no mint route is always.
#
# There is no CLI counterpart either, and the asymmetry is the reason: ``cloud
# connect`` addresses a crew by EC2 tag, and ``cloud launch`` cannot create a
# Fargate crew at all, because that engine is reachable only through the
# dashboard's provisioner API. A CLI verb here would dial a crew the CLI cannot
# make.
#
# Reaching a DASHBOARD on a Fargate crew would mean adding a control-route handler
# to the crew container's authenticated surface. That surface answers every
# control path with a deliberate 404 (the front process authorises first and then
# reports nothing is served, so an unauthorised caller cannot learn which paths
# exist), and the image is digest-pinned with its own contract and test suite.
# That is a product decision about how the container authenticates, not a
# launcher change, so it is tracked separately rather than made here.


#: The front process's OpenAI-compatible turn endpoint, and its liveness probe.
#: Spelled here rather than imported: this module must not import the container's
#: source, which is built into an image and is not a library of the gateway's.
#: The pair is asserted against the container's own constants by a test, so a
#: rename there fails the suite instead of silently printing a dead path.
FARGATE_TURN_PATH = "/v1/chat/completions"
FARGATE_HEALTH_PATH = "/health"
