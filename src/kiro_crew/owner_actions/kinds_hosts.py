"""The host owner actions: attach, check, detach, forget, and the sign-in code of a launched host.

Each function is the whole action after its caller decided the owner said yes: the attach
routes (``dashboard/handlers_hosts_attach.py``) and the forget and sign-in routes of the
launch API call them with ``via=page`` after their own owner gate, and the owner action
executor calls them for a chat with the way the owner's yes came. Each takes the dashboard
state, the action's arguments and the :class:`~kiro_crew.owner_actions.model.Actor`, and
answers ``(HTTP status, body)``: the body a route sends, and the result a chat's tool reads.

Arguments, as the routes read them from a request:

* ``host.attach``: ``{app, destination, port?, label?, acknowledged, notice_id?, page_app?,
  install?, asking_install?, remote_user?, hostname?}``, ``install`` and ``asking_install``
  being the installs of *app* and of the asking app that a chat's question was asked for,
  and ``remote_user`` and ``hostname`` the account that was shown: one ``ssh -G`` resolves
  otherwise now is refused ``not_acknowledged`` with the new one;
* ``host.check``: ``{job_id, app, acknowledged?, notice_id?, page_app?}``;
* ``host.detach``: ``{job_id, app, clean?, page_app?}``;
* ``host.forget``: ``{job_id}``;
* ``host.sign_in_code``: ``{job_id}``.

The pods' Kiro API key (``apps/host_pods_key.py``) goes to an attached host only once the
owner acknowledged, for that host, the attach sentence that says so
(``attach_engine.ATTACH_KEY_NOTICE``), which applies while pods sign in with that key: an
attach or a ``host.check`` with ``acknowledged: true`` whose ``notice_id`` is that
sentence's id (``attach_engine.ATTACH_KEY_NOTICE_ID``; the words are not compared, so a page
may show the sentence in the owner's language), and whose question the machine owner answered (``Actor.answered_for_this``:
their page click, card press or channel answer, or the chat's approval mode on their own
turn, which the audit row then names as ``via=mode:<mode>``). The record keeps it as
``key_acknowledged``; a plain check never sets it, and an attach made while pods use another
mode, or answered by a standing grant, never has it. An answer that is not the machine
owner's (a Shared Crew teammate's press, a mode on a teammate's turn) still attaches or
checks, records no acknowledgment, and says so in ``owner_must_read``.

Every attach-route row is one Security Event Log ``api_access`` row whose resources end with
the actor's ``via= session= app= tool=`` words; a forget or sign-in row is the launch API's
``tool_invocation`` row, with the same words in its error text.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from kiro_crew.apps.hosts_attach import TARGET_NOT_GRANTED, UNKNOWN_APP
from kiro_crew.owner_actions.model import Actor

logger = logging.getLogger(__name__)

ATTACH_OPERATION = "hosts.attach"
CHECK_OPERATION = "hosts.attach_check"
DETACH_OPERATION = "hosts.detach"

NOT_ACKNOWLEDGED = "not_acknowledged"
#: Refused: a check acknowledges the pods' key while pods do not sign in with one.
KEY_NOT_USED = "pod_key_not_used"
#: Refused, or said beside a check or an attach that went ahead: the pods' key is
#: acknowledged by the machine owner's own answer only.
OWNER_MUST_READ = "owner_must_read"
#: What ``owner_must_read`` says when an answer that is not the machine owner's went ahead.
OWNER_MUST_READ_TEXT = (
    "Done, but the pods' key is not acknowledged: the machine owner must read this sentence "
    "and answer it themselves."
)
NOT_THIS_APP = "not_this_app"

Answer = tuple[int, dict[str, Any]]


def _audit(actor: Actor, operation: str, outcome: str, resources: str, error: str = "") -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=actor.caller,
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=f"{resources} {actor.audit()}",
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the answer
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


def _refuse(
    actor: Actor, operation: str, resources: str, code: str, error: str, status: int
) -> Answer:
    _audit(actor, operation, "denied", resources, code)
    return status, {"ok": False, "code": code, "error": error}


def _text(body: dict[str, Any], key: str, limit: int = 128) -> str:
    value = body.get(key, "")
    return value.strip() if isinstance(value, str) and len(value) <= limit else ""


def _shown(destination: str) -> str:
    """The host part of a destination, for an audit row."""
    return destination.rsplit("@", 1)[-1][:255]


def app_refusal(app: str) -> tuple[str, str]:
    """``(code, sentence)`` when *app* may not be given a host, else ``("", "")``. Blocking."""
    from kiro_crew.apps.hosts_sdk import grant_refusal
    from kiro_crew.apps.manager import get_app_manifest
    from kiro_crew.apps.manifest_names import is_app_dir_name

    # A name that is not one segment (``team/tool``) names no app; the manifest read raises.
    if not app or not is_app_dir_name(app) or get_app_manifest(app) is None:
        return UNKNOWN_APP, "no app of that name is installed"
    refusal = grant_refusal(app)
    if refusal:
        return TARGET_NOT_GRANTED, f"the app may not use hosts ({refusal})"
    return "", ""


async def resolve_destination(destination: Any, port: Any) -> dict[str, Any]:
    """What the owner's ssh configuration makes of a destination: the facts an attach shows.

    ``{"destination", "port", "resolved_port", "user", "hostname", "host_key_checked",
    "via_proxy", "name"}``, where ``port`` is the one asked for (``0``: the configuration's),
    ``resolved_port`` the one ``ssh -G`` resolves, and ``name`` the host's name once attached
    with no label (``hosts_attach.default_label``: ``user@host[:port]``).
    Raises :class:`kiro_crew.cloud.ssh_pod_transport.DestinationRefused` for a destination
    or port that is not one, and ``PodTransportError`` when ``ssh -G`` cannot read it.
    """
    from kiro_crew.apps.hosts_attach import default_label
    from kiro_crew.cloud import ssh_pod_transport as st

    dest = st.destination(destination)
    number = st.port(port)
    seen = await asyncio.to_thread(st.read_config, dest, number)
    return {
        "destination": dest,
        "port": number,
        # The port the attach reaches: an alias's configured port is part of what is seen.
        "resolved_port": seen.port,
        "user": seen.user,
        "hostname": seen.hostname,
        "host_key_checked": seen.host_key_checked,
        "via_proxy": seen.via_proxy,
        "name": default_label(dest, seen.user, number),
    }


def attach_lane_offered() -> bool:
    """Whether the attach lane is among the lanes apps are offered here. Blocking."""
    from kiro_crew.apps.hosts_sdk import offered_lanes
    from kiro_crew.cloud.attach_engine import ATTACH_REMOTE_PROVISIONER

    return any(row.id == ATTACH_REMOTE_PROVISIONER.id for row in offered_lanes())


async def _app_refused(actor: Actor, op: str, resources: str, app: str) -> Answer | None:
    code, sentence = await asyncio.to_thread(app_refusal, app)
    if not code:
        return None
    return _refuse(actor, op, resources, code, sentence, 400 if code == UNKNOWN_APP else 403)


async def attach(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Attach a machine the owner has for an app (``host.attach``)."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.host_pods_key import pods_use_key
    from kiro_crew.apps.hosts_sdk import MAX_LABEL_CHARS, UNKNOWN_PROVIDER, host_view
    from kiro_crew.apps.manager import app_lifecycle_lock
    from kiro_crew.cloud import ssh_pod_transport as st
    from kiro_crew.cloud.attach_engine import notice_view
    from kiro_crew.platform.interfaces_pods import PodTransportError

    op = ATTACH_OPERATION
    app = _text(args, "app")
    page_app = _text(args, "page_app") or "-"
    label = _text(args, "label", MAX_LABEL_CHARS)
    resources = f"for={app or '-'} page={page_app}"
    try:
        dest = st.destination(args.get("destination"))
        number = st.port(args.get("port"))
    except st.DestinationRefused as exc:
        return _refuse(actor, op, resources, exc.code, exc.detail, 400)
    resources += f" destination={_shown(dest)} port={number or 'config'}"
    # Held from the look at the app to the record, so no install or uninstall of this gateway
    # comes in between; the record names the install for the rest. The one wait inside is
    # ``ssh -G``, which is bounded (``ssh_pod_transport.LOCAL_CALL_SECS``) and reaches no machine.
    refused = await _app_refused(actor, op, resources, app)
    if refused is not None:
        return refused  # before the lock, which is kept for every name it is taken for
    async with app_lifecycle_lock(app):
        installed = await asyncio.to_thread(ha.current_install, app)
        refused = await _app_refused(actor, op, resources, app)
        if refused is not None:
            return refused
        asking = await asyncio.to_thread(ha.current_install, actor.app) if actor.app else ""
        if args.get("install") not in (None, installed) or args.get("asking_install") not in (
            None,
            asking,
        ):
            # A chat's question names the installs that the owner answered for.
            sentence = "the app was installed anew after the owner was asked"
            return _refuse(actor, op, resources, UNKNOWN_APP, sentence, 400)
        if not await asyncio.to_thread(attach_lane_offered):
            # The SDK's own decision and code for a lane not offered, before ssh or a record.
            return _refuse(
                actor, op, resources, UNKNOWN_PROVIDER, "no attach lane is offered here", 400
            )
        try:
            seen = await asyncio.to_thread(st.read_config, dest, number)
        except PodTransportError as exc:
            return _refuse(actor, op, resources, "ssh_config_unreadable", str(exc), 400)
        try:
            # Every later call names this account (``st.pin``): one it cannot name is refused
            # here, before a record is made.
            st.pin(seen.hostname, seen.user, seen.host_key_name)
        except st.DestinationRefused as exc:
            return _refuse(actor, op, resources, exc.code, exc.detail, 400)
        facts = {
            "resolved_port": seen.port,
            "user": seen.user,
            "hostname": seen.hostname,
            "host_key_checked": seen.host_key_checked,
            "via_proxy": seen.via_proxy,
            "host_key_name": seen.host_key_name,
            "page_app": page_app,
            # The app whose tool asked, as core resolved it (a page's own claim is page_app).
            "asked_by": actor.app,
            "asked_install": asking,
            "install": installed,
            # Until the first preflight ends: a stop inside it may leave the job's files.
            ha.PROBE_PENDING: True,
        }
        key_mode = await asyncio.to_thread(pods_use_key)
        told = notice_view(seen.user, key=key_mode)
        # A page that sends back the account it showed confirms that account alone: one the
        # owner's ssh configuration resolves to now instead is shown to them first.
        changed = any(
            key in args and args.get(key) != now
            for key, now in (("remote_user", seen.user), ("hostname", seen.hostname))
        )
        if args.get("acknowledged") is not True or changed:
            _audit(
                actor,
                op,
                "denied",
                resources + f" user={seen.user}" + (" changed=yes" if changed else ""),
                NOT_ACKNOWLEDGED,
            )
            return 400, {
                "ok": False,
                "code": NOT_ACKNOWLEDGED,
                "error": (
                    "the ssh account is not the one shown; show the owner this one"
                    if changed
                    else "show the owner what attaching means, then send acknowledged: true"
                ),
                "remote_user": seen.user,
                "hostname": seen.hostname,
                "host_key_checked": seen.host_key_checked,
                "via_proxy": seen.via_proxy,
                **told,
            }
        try:
            job = await ha.create(
                state, app=app, destination=dest, port=number, label=label, facts=facts
            )
        except ha.AttachRefused as exc:
            status = {UNKNOWN_APP: 400, TARGET_NOT_GRANTED: 403}.get(exc.code, 409)
            return _refuse(actor, op, resources, exc.code, exc.detail, status)
    asked_key = key_mode and args.get("notice_id") == told["notice_id"]
    key_ack = asked_key and actor.answered_for_this
    must_read = asked_key and actor.answered_here and not key_ack
    preflight = await ha.checked_preflight(state, job)
    if preflight.get("code") == ha.BEING_DETACHED:
        # No check ran: its refusal is not a preflight, and the detach reads the last one.
        return _refuse(actor, op, resources, "unknown_host", ha.BEING_DETACHED_TEXT, 409)
    job = await ha.update_facts(
        state,
        job.id,
        {**ha.preflight_facts(preflight), "acknowledged": True, "key_acknowledged": key_ack},
    )
    if job is None or job.removed_at or job.removal_requested_at:
        sentence = "the machine was detached, or asked to be, while it was checked"
        return _refuse(actor, op, resources, "unknown_host", sentence, 409)
    _audit(
        actor,
        op,
        "allowed",
        f"job={job.id} {resources} acknowledged=yes user={seen.user} preflight={preflight['ok']} "
        f"key_acknowledged={'yes' if key_ack else 'no'}"
        + (f" {OWNER_MUST_READ}" if must_read else ""),
    )
    must = {OWNER_MUST_READ: OWNER_MUST_READ_TEXT} if must_read else {}
    return 201, {
        "ok": True,
        "job_id": job.id,
        "host": await asyncio.to_thread(host_view, job),
        "preflight": preflight,
        "remote_user": seen.user,
        **told,
        "key_acknowledged": key_ack,
        **must,
    }


async def attached_for_others(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """The hosts app *args["app"]*'s tools attached for another app (``host.attached_for_others``).

    Only hosts whose attach that app's tool asked for (``attach["asked_by"]``, which core
    writes from the asking tool's app and a page cannot set), by the install that it is now
    (``attach["asked_install"]``), and that are for another app,
    attached or since detached: ``200 {"hosts": [{"job_id", "for_app", "destination",
    "label", "state", "detached_at"}]}``, ``state`` ``attached`` or ``detached``.
    """
    from kiro_crew.apps.hosts_attach import UNINSTALLED, current_install
    from kiro_crew.cloud.attach_engine import is_attached

    del actor
    app = _text(args, "app")
    install = await asyncio.to_thread(current_install, app) if app else ""
    rows = [
        {
            "job_id": job.id,
            "for_app": job.launched_by.removesuffix(UNINSTALLED),
            "destination": job.profile,
            "label": job.label or job.profile,
            "state": "detached" if job.removed_at else "attached",
            "detached_at": job.removed_at or None,
        }
        for job in await launch_jobs(state)
        if install
        and is_attached(job)
        and (job.attach or {}).get("asked_by") == app
        and (job.attach or {}).get("asked_install") == install
        and job.launched_by.removesuffix(UNINSTALLED) != app
    ]
    return 200, {"hosts": sorted(rows, key=lambda r: r["job_id"])}


async def launch_jobs(state: Any) -> list[Any]:
    """Every launch record, attached hosts included."""
    return (await launch_snapshot(state))[0]


async def launch_snapshot(state: Any) -> tuple[list[Any], list[str]]:
    """Every readable launch record, and the ids of the ones that cannot be read."""
    from kiro_crew.dashboard import handlers_cloud as hc

    store = await hc._astore(state)
    jobs, unreadable = await asyncio.to_thread(store.snapshot)
    return list(jobs), list(unreadable)


async def own_attached_host(
    state: Any, args: dict[str, Any], actor: Actor, op: str
) -> tuple[Any, Answer | None]:
    """``(job, None)`` for a standing host attached for ``args["app"]``, else ``(None, refusal)``."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import LAUNCH_RECORD_UNREADABLE

    job_id = str(args.get("job_id") or "")
    app = _text(args, "app")
    page_app = _text(args, "page_app") or "-"
    resources = f"job={job_id[:32]} for={app or '-'} page={page_app}"
    jobs, unreadable = await launch_snapshot(state)
    job = ha.find(jobs, job_id)
    if job is None and job_id in unreadable:
        # The record is there and cannot be read: not a host that is gone.
        sentence = "this host's record cannot be read; fix or remove that file, then try again"
        return None, _refuse(actor, op, resources, LAUNCH_RECORD_UNREADABLE, sentence, 409)
    if job is None or job.removed_at or job.launched_by == app + ha.UNINSTALLED:
        return None, _refuse(actor, op, resources, "unknown_host", "no such host", 404)
    if job.launched_by != app:
        # The caller names the app the host is for; a host attached for another is not its.
        return None, _refuse(
            actor, op, resources, NOT_THIS_APP, "the host is attached for another app", 403
        )
    if op != DETACH_OPERATION and not await asyncio.to_thread(ha.is_of_current_install, job):
        # Attached for an earlier install of the name: it waits to be detached.
        return None, _refuse(actor, op, resources, "unknown_host", "no such host", 404)
    return job, None


async def _key_ack_refusal(job: Any, args: dict[str, Any], actor: Actor) -> Answer | None:
    """``None`` when the check that acknowledges the pods' key for *job* goes ahead, else the
    answer. It goes ahead for any answer to its question; only the machine owner's
    (``Actor.answered_for_this``) must echo the sentence, as only theirs records it."""
    from kiro_crew.apps.host_pods_key import pods_use_key
    from kiro_crew.cloud.attach_engine import ATTACH_KEY_NOTICE_ID, notice_view

    op, resources = CHECK_OPERATION, f"job={job.id} for={job.launched_by}"
    if not await asyncio.to_thread(pods_use_key):
        error = "pods do not sign in with the Kiro API key saved for them; nothing to acknowledge"
        return _refuse(actor, op, resources, KEY_NOT_USED, error, 409)
    if not actor.answered_here:
        error = (
            "only an answer to this question acknowledges it: the owner's on a page, a card "
            "or a channel, or the chat's approval mode"
        )
        return _refuse(actor, op, resources, OWNER_MUST_READ, error, 403)
    if not actor.answered_for_this:
        return None
    user = str((job.attach or {}).get("user") or "")
    if args.get("notice_id") != ATTACH_KEY_NOTICE_ID:
        _audit(actor, op, "denied", resources + " key=yes", NOT_ACKNOWLEDGED)
        return 400, {
            "ok": False,
            "code": NOT_ACKNOWLEDGED,
            "error": "show the owner this sentence, then send its notice_id back with "
            "acknowledged: true",
            "remote_user": user,
            **notice_view(user, key=True),
        }
    return None


async def check(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """The preflight of an attached host again (``host.check``).

    A pending removal of the pods' key runs first (``host_pods_key.pending_first``). With
    ``acknowledged: true`` the check also records that the owner read the key sentence
    for this host (see the module text); a plain check never does.
    """
    from kiro_crew.apps import host_pods_key as hpk
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import host_view

    job, refused = await own_attached_host(state, args, actor, CHECK_OPERATION)
    if refused is not None:
        return refused
    asked_key = args.get("acknowledged") is True
    if asked_key:
        refusal = await _key_ack_refusal(job, args, actor)
        if refusal is not None:
            return refusal
    key_ack = asked_key and actor.answered_for_this
    must_read = asked_key and not key_ack
    removal_error = await hpk.pending_first(state, job)
    resources = f"job={job.id} for={job.launched_by} page={_text(args, 'page_app') or '-'}"
    preflight = await ha.checked_preflight(state, job)
    if preflight.get("code") == ha.BEING_DETACHED:
        sentence = ha.BEING_DETACHED_TEXT
        return _refuse(actor, CHECK_OPERATION, resources, "unknown_host", sentence, 409)
    facts = {**ha.preflight_facts(preflight), **({"key_acknowledged": True} if key_ack else {})}
    job = await ha.update_facts(state, job.id, facts)
    if job is None or job.removed_at or job.removal_requested_at:
        sentence = "the machine was detached, or asked to be, while it was checked"
        return _refuse(actor, CHECK_OPERATION, resources, "unknown_host", sentence, 409)
    _audit(
        actor,
        CHECK_OPERATION,
        "allowed",
        f"{resources} preflight={preflight['ok']}"
        + (" key_acknowledged=yes" if key_ack else "")
        + (f" key_acknowledged=no {OWNER_MUST_READ}" if must_read else ""),
    )
    answer: dict[str, Any] = {
        "ok": True,
        "host": await asyncio.to_thread(host_view, job),
        "preflight": preflight,
    }
    if removal_error:
        answer["key_remove_error"] = removal_error
    if must_read:
        from kiro_crew.cloud.attach_engine import notice_view

        user = str((job.attach or {}).get("user") or "")
        answer.update(
            key_acknowledged=False,
            owner_must_read=OWNER_MUST_READ_TEXT,
            **notice_view(user, key=True),
        )
    return 200, answer


async def detach(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Detach an attached host, with ``clean`` its host-pods folder too (``host.detach``)."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import AppHostRefused

    job, refused = await own_attached_host(state, args, actor, DETACH_OPERATION)
    if refused is not None:
        return refused
    clean = args.get("clean", False)
    if not isinstance(clean, bool):
        return _refuse(
            actor, DETACH_OPERATION, f"job={job.id}", "invalid_argument", "clean is a bool", 400
        )
    try:
        _updated, info = await ha.detach(state, job, clean=clean)
    except AppHostRefused as exc:
        return _refuse(actor, DETACH_OPERATION, f"job={job.id}", exc.code, exc.detail, 409)
    _audit(
        actor,
        DETACH_OPERATION,
        "allowed",
        f"job={job.id} for={job.launched_by} page={_text(args, 'page_app') or '-'} "
        f"clean={clean} cleaned={info['cleaned']} left={len(info['pods_left'])}",
    )
    return 200, {"ok": True, **info}


def _launch_error(operation: str, outcome: str, job_id: str, error: str, actor: Actor) -> None:
    """The launch API's own ``tool_invocation`` row, with the actor's words in its error text."""
    from kiro_crew.dashboard import handlers_cloud as hc

    text = f"{error} {actor.audit()}" if error else actor.audit()
    hc._audit(operation, outcome, request_id=job_id, error=text)


def _launch_not_found() -> Answer:
    return 404, {"error": "not found", "code": "launch_job_not_found"}


async def forget(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Forget an app's host whose removal kept failing (``host.forget``).

    Allowed once ``hosts_sdk.forget_allowed_at`` has passed, else ``409 launch_job_kept``
    with that time. The record goes although the host may still exist, and the answer names
    what may be left (``may_remain``) so the owner can check the cloud account by hand.
    """
    from kiro_crew.apps import hosts_sdk
    from kiro_crew.dashboard import handlers_cloud as hc

    store = await hc._astore(state)
    job = await hc._in_executor(store.get, str(args.get("job_id") or ""))
    if job is None:
        return _launch_not_found()
    allowed_at = hosts_sdk.forget_allowed_at(job)
    kept = ""
    if not allowed_at or time.time() < allowed_at:
        kept = "forget not allowed yet"
    elif hosts_sdk.tearing_down(state, job.id):
        # A teardown of this host is asking the lane right now: its outcome decides.
        kept = "a removal of this host is running"
    if kept:
        _launch_error("launch_forget", "denied", job.id, kept, actor)
        body: dict[str, Any] = {
            "error": "this launch may have left a machine or a crew",
            "code": "launch_job_kept",
        }
        if allowed_at:
            body["forget_allowed_at"] = allowed_at
        return 409, body
    names = hosts_sdk.may_remain(job)
    if not await hc._in_executor(store.delete, job.id):
        return _launch_not_found()
    _launch_error(
        "launch_forget",
        "success",
        job.id,
        f"may remain: {names.get('stack') or names.get('tag') or job.id}",
        actor,
    )
    return 200, {"deleted": job.id, "forgotten": True, "may_remain": names}


#: How long ``renew`` waits for the host's new code before it answers without one.
RENEW_WAIT_SECS = 30.0
_RENEW_POLL_SECS = 1.0


async def _renew_sign_in(state: Any, job: Any, actor: Actor) -> Answer:
    """Start the host's sign-in again, as the page's "Show a new code", and wait for the code.

    ``200 {"signin": {...}, "renewed": true}`` once the new code is up; ``202 {"renewed":
    true, "code": "signin_starting"}`` when it is not up within :data:`RENEW_WAIT_SECS`
    (ask again without ``renew``). A refusal is the restart's own, as the page reads it.
    """
    import json
    import time

    from kiro_crew.cloud import launch_job as lj
    from kiro_crew.dashboard import handlers_cloud as hc

    before = job.signin.shown_at if job.signin else None
    response = await hc.restart_signin(state, job.id)
    try:
        body = json.loads(response.text or "{}")
    except (TypeError, ValueError):
        body = {}
    if response.status != 202:
        _launch_error("launch_signin_restart", "denied", job.id, str(body.get("code") or ""), actor)
        return int(response.status), body if isinstance(body, dict) else {}
    _launch_error("launch_signin_restart", "success", job.id, "", actor)
    store = await hc._astore(state)
    deadline = time.monotonic() + RENEW_WAIT_SECS
    while True:
        fresh = await hc._in_executor(store.get, job.id)
        prompt = getattr(fresh, "signin", None)
        if (
            fresh is not None
            and fresh.status == lj.AWAITING_SIGNIN
            and prompt is not None
            and prompt.shown_at != before
        ):
            return 200, {"signin": prompt.to_dict(), "renewed": True}
        if time.monotonic() >= deadline:
            return 202, {
                "renewed": True,
                "code": "signin_starting",
                "error": "the new code is not up yet; ask again without renew",
            }
        await asyncio.sleep(_RENEW_POLL_SECS)


async def sign_in_code(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """The device-code prompt of a launched host still waiting for it (``host.sign_in_code``).

    With ``renew: true`` the host's sign-in starts again first, as the page's "Show a new
    code" does (:func:`_renew_sign_in`).

    ``200 {"signin": {"url", "code", "ports", "shown_at"}}`` while the code waits: the URL
    and the code are meant to be shown, and no token is part of a launch's sign-in prompt.
    After the wait the host is asked again, as the route always did: ``409
    signin_already_complete``, ``409 no_signin_pending`` or ``502 signin_probe_failed``.
    """
    import functools

    from kiro_crew.cloud import launch_job as lj
    from kiro_crew.dashboard import handlers_cloud as hc

    store = await hc._astore(state)
    job = await hc._in_executor(store.get, str(args.get("job_id") or ""))
    if job is None:
        return _launch_not_found()
    if args.get("renew") is True:
        return await _renew_sign_in(state, job, actor)
    if job.removal_requested_at or job.removed_at:
        # A retry can still hold a live code for a machine that is being deleted.
        _launch_error("launch_signin", "denied", job.id, "crew removed", actor)
        return 409, {
            "error": "this crew was removed or is being removed, so it cannot sign in",
            "code": "launch_crew_removed",
            "job": {**job.to_dict(), "signin": None},
        }
    if job.status != lj.AWAITING_SIGNIN or not job.signin:
        if hc._unsigned_crew_may_be_reprobed(job):
            # Query off the loop, write on it under the lock. Both halves must succeed
            # to report the crew signed in: a probe that says yes but whose write is
            # dropped means another writer moved the job on.
            signed = await hc._in_executor(functools.partial(hc._probe_signin_on_box, state, job))
            if signed is None:
                error = "could not reach the crew to check its sign-in"
                _launch_error("launch_signin", "error", job.id, error, actor)
                return 502, {"error": error, "code": "signin_probe_failed"}
            if signed and await hc._record_probed_signin(state, job):
                _launch_error("launch_signin", "success", job.id, "", actor)
                return 409, {
                    "error": "already signed in",
                    "code": "signin_already_complete",
                    "job": job.to_dict(),
                }
        return 409, {"error": "no sign-in pending", "code": "no_signin_pending"}
    _launch_error("launch_signin", "success", job.id, "", actor)
    return 200, {"signin": job.signin.to_dict()}


__all__ = [
    "ATTACH_OPERATION",
    "CHECK_OPERATION",
    "DETACH_OPERATION",
    "KEY_NOT_USED",
    "NOT_ACKNOWLEDGED",
    "OWNER_MUST_READ",
    "NOT_THIS_APP",
    "TARGET_NOT_GRANTED",
    "UNKNOWN_APP",
    "app_refusal",
    "attach",
    "check",
    "detach",
    "forget",
    "launch_jobs",
    "launch_snapshot",
    "own_attached_host",
    "resolve_destination",
    "sign_in_code",
]
