"""The core kinds a chat may ask for, as a request: their arguments, their facts, their line.

A chat's app tool names a kind and its arguments; core alone decides what the owner reads.
For each core kind this module holds:

* ``clean(args)``: the arguments a chat may send, checked and normalized (``BadRequest`` with
  ``invalid_argument`` otherwise). The app the action is for is never an argument: it is the
  app whose tool asked.
* ``resolve(state, args, app)``: the facts the owner needs, read now from the gateway (the
  remote user ``ssh -G`` resolves for an attach; the host and what may stay for a forget),
  or a refusal before anything is asked (a host that is not the calling app's).
* ``line(facts, app_label)``: the one line the owner reads, core's words with the facts in.
* ``question``: ``False`` for a read the calling app may make on its own host with no
  question (``host.check``, ``host.sign_in_code``); ``asks(args)``, when given, says that
  these arguments need the owner's answer after all (``host.check`` with
  ``acknowledged: true``, whose card carries the key sentence).
* ``secret``: for a value only the owner types (``pod_sign_in.set_key``), the argument
  the card's typed field fills at the press. It is never in the request, the card's
  parameters or any answer.
* ``perform_args(args, facts, app)``: what the executor runs once the owner said yes.

An app's own kinds (``owner_actions.app_kinds``) are built from its manifest and found
with :func:`kind_for` / :func:`spec_of`, which look in :data:`REQUEST_KINDS` first.

The facts are resolved again when the owner's yes arrives late (a card pressed after the
tool stopped waiting): a fact that differs refuses the action as ``facts_changed``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from kiro_crew.cloud.attach_engine import (
    ATTACH_KEY_NOTICE_ID,
    ATTACH_NOTICE,
    attach_notice,
    attach_notice_id,
)

logger = logging.getLogger(__name__)

INVALID_ARGUMENT = "invalid_argument"
NOT_THIS_APP = "not_this_app"
UNKNOWN_HOST = "unknown_host"

#: The sentence that tells the owner what a pod on an attached machine can reach: the
#: attach lane's own notice, which a page shows before an attach too. While pods sign in
#: with the key saved for them the card reads ``attach_engine.ATTACH_KEY_NOTICE`` instead,
#: the sentence the attach route answers then (:func:`attach_risk`).
ATTACH_RISK = ATTACH_NOTICE


def attach_risk(facts: dict[str, Any]) -> str:
    """The attach sentence for *facts*: the remote user, and whether pods use the key."""
    return attach_notice(str(facts.get("user") or ""), key=facts.get("key") is True)


_JOB_ID_RE = re.compile(r"^[a-z0-9]{6,32}\Z")
_MAX_LABEL = 64
_FACT_CHARS = 120


class BadRequest(Exception):
    """A request core refuses before asking anyone: ``code``, one sentence, extra fields."""

    def __init__(self, code: str, error: str, **extra: Any) -> None:
        super().__init__(error)
        self.code = code
        self.error = error
        self.extra = extra


def shown(value: Any) -> str:
    """*value* as one bounded line for the owner: no control characters, at most 120 chars."""
    text = whole(value)
    return text if len(text) <= _FACT_CHARS else text[: _FACT_CHARS - 1] + "…"


def whole(value: Any) -> str:
    """*value* as one line for the owner, never cut: a path the action acts on is shown in
    full, so two paths that differ only at the end never read alike. A character that does
    not print is written as its escape (``\\u200b``), never dropped, so the line names the
    file the action acts on."""
    text = " ".join(str(value if value is not None else "").split())
    if text.isprintable():
        return text
    # Redacted first: a credential split by an invisible character is still one to the
    # display redactor, and its escaped form would not be. Every carrier's own redaction
    # relies on no invisible character reaching it raw.
    from kiro_crew.messaging.display_safety import redact_for_display
    from kiro_crew.messaging.renderer import _default_redactor

    text, _ = redact_for_display(text, _default_redactor)
    return "".join(ch if ch.isprintable() else ascii(ch)[1:-1] for ch in text)


def _only(args: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(set(args) - allowed)
    if extra:
        raise BadRequest(INVALID_ARGUMENT, f"unknown argument {extra[0]!r}")


def _job_id(args: dict[str, Any]) -> str:
    value = args.get("job_id")
    if not isinstance(value, str) or not _JOB_ID_RE.match(value):
        raise BadRequest(INVALID_ARGUMENT, "job_id must name a host")
    return value


def _yes(value: bool) -> str:
    return "yes" if value else "no"


_APP_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")
#: The argument that names the app a host is for, when it is not the calling app's own.
FOR_APP = "for_app"


def _for_app(args: dict[str, Any]) -> dict[str, Any]:
    """``{"for_app": <name>}`` when *args* names another app, else ``{}``."""
    if FOR_APP not in args:
        return {}
    value = args.get(FOR_APP)
    if not isinstance(value, str) or not _APP_RE.match(value):
        raise BadRequest(INVALID_ARGUMENT, "for_app must name an installed app")
    return {FOR_APP: value}


def target_of(args: dict[str, Any], app: str) -> str:
    """The app a host request is for: *args*' ``for_app``, else the calling *app*."""
    return str(args.get(FOR_APP) or app)


def _label_of(app: str) -> str:
    from kiro_crew.owner_actions.requests import _app_label

    return _app_label(app)


@dataclass(frozen=True)
class RequestKind:
    name: str
    clean: Callable[[dict[str, Any]], dict[str, Any]]
    resolve: Callable[[Any, dict[str, Any], str], Awaitable[dict[str, Any]]]
    line: Callable[[dict[str, Any], str], str]
    perform_args: Callable[[dict[str, Any], dict[str, Any], str], dict[str, Any]]
    question: bool = True
    #: For a secret kind, the argument the owner types into the card (never the app, never
    #: a channel), and what the card calls it.
    secret: str = ""
    secret_label: str = ""
    #: An app kind's declared risk class (``low`` or ``high``); ``""`` for core's, whose
    #: class ``owner_actions.modes`` reads from the request.
    risk: str = ""
    #: An app kind's perform, ``(state, request, actor) -> (status, body)``; ``None`` for
    #: core's, which the executor performs.
    run: Optional[Callable[[Any, Any, Any], Awaitable[tuple[int, dict[str, Any]]]]] = None
    #: For a kind with ``question=False``, the cleaned arguments that ask the owner anyway.
    asks: Optional[Callable[[dict[str, Any]], bool]] = None

    def needs_answer(self, args: dict[str, Any]) -> bool:
        """Whether a request with cleaned *args* waits for the owner's answer."""
        return self.question or (self.asks is not None and self.asks(args))


# ── host.attach ──


def _clean_attach(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, {"destination", "port", "label", FOR_APP})
    dest = args.get("destination")
    if not isinstance(dest, str) or not dest.strip():
        raise BadRequest(INVALID_ARGUMENT, "destination must be an ssh destination")
    port = args.get("port", 0)
    if port is None:
        port = 0
    if isinstance(port, bool) or not isinstance(port, int):
        raise BadRequest(INVALID_ARGUMENT, "port must be a number")
    label = args.get("label", "")
    if not isinstance(label, str) or len(label) > _MAX_LABEL:
        raise BadRequest(INVALID_ARGUMENT, f"label must be at most {_MAX_LABEL} characters")
    return {
        "destination": dest.strip(),
        "port": port,
        "label": label.strip(),
        **_for_app(args),
    }


async def _resolve_attach(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    from kiro_crew.apps.hosts_attach import (
        INSTALL_UNREADABLE,
        INSTALL_UNREADABLE_TEXT,
        current_install,
    )
    from kiro_crew.cloud import ssh_pod_transport as st
    from kiro_crew.owner_actions.kinds_hosts import app_refusal, resolve_destination
    from kiro_crew.platform.interfaces_pods import PodTransportError

    del state
    target = target_of(args, app)
    # Which install of the target the owner answers for: a late yes after it was installed
    # anew reads another one here, so it is refused as ``facts_changed``.
    install = await asyncio.to_thread(current_install, target)
    # The target's own refusal: installed, and holding the hosts grant. Its own limit
    # applies when the attach runs (``kinds_hosts.attach``, for the target).
    code, sentence = await asyncio.to_thread(app_refusal, target)
    if code:
        raise BadRequest(code, sentence)
    if not install:
        raise BadRequest(INSTALL_UNREADABLE, INSTALL_UNREADABLE_TEXT)
    extra: dict[str, Any] = {"install": install}
    if target != app:
        # The asking app too: what it attached for another app is told to its install alone.
        asking = await asyncio.to_thread(current_install, app)
        if not asking:
            raise BadRequest(INSTALL_UNREADABLE, INSTALL_UNREADABLE_TEXT)
        label = await asyncio.to_thread(_label_of, target)
        extra.update({FOR_APP: target, "for_label": label, "asking_install": asking})
    from kiro_crew.apps.host_pods_key import pods_use_key

    # Whether the sentence names the pods' key: a fact, so a mode changed before a late
    # yes refuses the attach as ``facts_changed`` instead of acknowledging the other line.
    extra["key"] = await asyncio.to_thread(pods_use_key)
    # The sentence's id, which the owner action card renders in the owner's language.
    extra["notice_id"] = attach_notice_id(key=extra["key"])
    try:
        return {**await resolve_destination(args["destination"], args["port"]), **extra}
    except st.DestinationRefused as exc:
        raise BadRequest(exc.code, exc.detail) from None
    except PodTransportError as exc:
        raise BadRequest("ssh_config_unreadable", str(exc)) from None


def attach_rows(facts: dict[str, Any]) -> list[tuple[str, str]]:
    """The ssh facts of a ``host.attach`` as ``(label, value)`` rows: the destination it
    was asked by when the host's name reads otherwise, a port other than 22 the name does
    not show, the ssh user, whether the host key was checked, and a proxy."""
    # The host's name once attached with no label (``user@host[:port]``).
    dest = str(facts.get("destination") or "")
    name = str(facts.get("name") or "") or dest
    rows = [("ssh destination", shown(dest))] if dest and name != dest else []
    port = facts.get("resolved_port")
    if isinstance(port, int) and port and port != 22 and not name.endswith(f":{port}"):
        rows.append(("port", str(port)))
    rows.append(("ssh user", shown(facts.get("user") or "the ssh user")))
    rows.append(("host key checked", _yes(bool(facts.get("host_key_checked")))))
    if facts.get("via_proxy"):
        rows.append(("through a proxy", "yes"))
    return rows


def attach_title(facts: dict[str, Any], app_label: str) -> str:
    """What a yes to ``host.attach`` does, for a card whose rows carry :func:`attach_rows`
    and whose body the risk sentence. It says what a pod is, so the body need not."""
    name = str(facts.get("name") or "") or str(facts.get("destination") or "")
    whose = f"{shown(facts['for_label'])}'s" if facts.get(FOR_APP) else "its"
    return (
        f"Let {app_label} run a pod, a copy of Kiro Crew that does {whose} work, "
        f"on {shown(name)}."
    )


def _line_attach(facts: dict[str, Any], app_label: str) -> str:
    # The whole disclosure on one line, for a surface with no rows (a channel, the audit).
    user = shown(facts.get("user") or "the ssh user")
    name = str(facts.get("name") or "") or str(facts.get("destination") or "")
    target = f" for {shown(facts['for_label'])}" if facts.get(FOR_APP) else ""
    words = {"host key checked": "{label}: {value}", "through a proxy": "{label}"}
    rows = ", ".join(
        words.get(label, "{label} {value}").format(label=label, value=value)
        for label, value in attach_rows(facts)
    )
    return (
        f"{app_label} asks to attach {shown(name)}{target} ({rows}). "
        "A pod is a copy of Kiro Crew that does the app's work. "
        + attach_notice(user, key=facts.get("key") is True)
    )


def _attach_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    return {
        "app": target_of(args, app),
        "destination": args["destination"],
        "port": args["port"],
        "label": args["label"],
        "install": facts.get("install"),
        "asking_install": facts.get("asking_install"),
        "acknowledged": True,
        # The sentence the card showed, by id: the attach checks it is the one that applies.
        "notice_id": attach_notice_id(key=facts.get("key") is True),
        # And the account it showed: one the ssh configuration resolves to now instead is not.
        **{
            k: facts[f]
            for k, f in (("remote_user", "user"), ("hostname", "hostname"))
            if f in facts
        },
    }


# ── host.detach and host.check ──


def _clean_detach(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, {"job_id", "clean", FOR_APP})
    clean = args.get("clean", False)
    if not isinstance(clean, bool):
        raise BadRequest(INVALID_ARGUMENT, "clean must be true or false")
    return {"job_id": _job_id(args), "clean": clean, **_for_app(args)}


def _clean_job(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, {"job_id"})
    return {"job_id": _job_id(args)}


def _clean_check(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, {"job_id", "acknowledged", FOR_APP})
    acknowledged = args.get("acknowledged", False)
    if not isinstance(acknowledged, bool):
        raise BadRequest(INVALID_ARGUMENT, "acknowledged must be true or false")
    out = {"job_id": _job_id(args), **_for_app(args)}
    if acknowledged:
        out["acknowledged"] = True
    return out


def _check_asks(args: dict[str, Any]) -> bool:
    return args.get("acknowledged") is True


async def _own_job(state: Any, job_id: str, app: str) -> Any:
    from kiro_crew.apps.hosts_attach import UNINSTALLED, is_of_current_install
    from kiro_crew.owner_actions.kinds_hosts import launch_jobs

    job = next((j for j in await launch_jobs(state) if j.id == job_id), None)
    if job is None or job.removed_at or job.launched_by == app + UNINSTALLED:
        raise BadRequest(UNKNOWN_HOST, "no such host")
    if job.launched_by != app:
        raise BadRequest(NOT_THIS_APP, "the host is another app's")
    if not await asyncio.to_thread(is_of_current_install, job):
        raise BadRequest(UNKNOWN_HOST, "no such host")
    return job


async def _resolve_attached(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    from kiro_crew.cloud.attach_engine import is_attached

    target = target_of(args, app)
    job = await _own_job(state, args["job_id"], target)
    if not is_attached(job):
        raise BadRequest(UNKNOWN_HOST, "no such attached host")
    # No pod list: the owner's line says "stop its pods there", and the detach stops every
    # pod the host has once it is marked (``hosts_attach._detach``), so a pod started or
    # ended since the ask changes nothing the owner was shown and refuses no yes.
    facts: dict[str, Any] = {
        "job_id": job.id,
        "label": job.label or job.profile,
        "destination": job.profile,
        "clean": bool(args.get("clean", False)),
    }
    if target != app:
        facts.update({FOR_APP: target, "for_label": await asyncio.to_thread(_label_of, target)})
    return facts


def _line_detach(facts: dict[str, Any], app_label: str) -> str:
    where = f"{shown(facts.get('label'))} ({shown(facts.get('destination'))})"
    if facts.get(FOR_APP):
        where += f", {shown(facts['for_label'])}'s host,"
    if facts.get("clean"):
        return (
            f"{app_label} asks to detach {where}: stop its pods there, delete "
            "~/kirocrew-host-pods on it and forget it here. The machine and its other "
            "files stay."
        )
    return (
        f"{app_label} asks to detach {where}: stop its pods there and forget it here. "
        "The machine stays as it is."
    )


def _detach_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del facts
    return {"job_id": args["job_id"], "app": target_of(args, app), "clean": args["clean"]}


async def _resolve_check(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    """The attached host's facts; with ``acknowledged``, its remote user and the key mode."""
    from kiro_crew.apps.host_pods_key import pods_use_key
    from kiro_crew.owner_actions.kinds_hosts import KEY_NOT_USED

    facts = await _resolve_attached(state, args, app)
    if args.get("acknowledged") is True:
        if not await asyncio.to_thread(pods_use_key):
            raise BadRequest(
                KEY_NOT_USED,
                "pods do not sign in with the Kiro API key saved for them; nothing to acknowledge",
            )
        job = await _own_job(state, args["job_id"], target_of(args, app))
        facts.update(
            {
                "user": str((job.attach or {}).get("user") or ""),
                "key": True,
                "notice_id": ATTACH_KEY_NOTICE_ID,
            }
        )
    return facts


def _line_check(facts: dict[str, Any], app_label: str) -> str:
    if facts.get("key") is not True:
        return ""
    where = f"{shown(facts.get('label'))} ({shown(facts.get('destination'))})"
    return (
        f"{app_label} asks to let {where} receive the Kiro API key saved for pods. "
        + attach_risk(facts)
    )


def _check_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    out: dict[str, Any] = {"job_id": args["job_id"], "app": target_of(args, app)}
    if args.get("acknowledged") is True:
        out.update({"acknowledged": True, "notice_id": ATTACH_KEY_NOTICE_ID})
    return out


# ── host.forget ──


async def _resolve_forget(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    import time

    from kiro_crew.apps import hosts_sdk
    from kiro_crew.cloud.attach_engine import is_attached

    job = await _own_job(state, args["job_id"], app)
    if is_attached(job):
        raise BadRequest(UNKNOWN_HOST, "an attached host is detached, not forgotten")
    allowed_at = hosts_sdk.forget_allowed_at(job)
    if not allowed_at or time.time() < allowed_at:
        extra = {"forget_allowed_at": allowed_at} if allowed_at else {}
        raise BadRequest(
            "launch_job_kept", "this host may not be forgotten yet; remove it again", **extra
        )
    return {
        "job_id": job.id,
        "label": job.label or job.id,
        "instance_id": job.instance_id,
        "region": job.region,
        "provider_id": job.provider_id,
        "profile": job.profile,
    }


def _line_forget(facts: dict[str, Any], app_label: str) -> str:
    where = ", ".join(shown(facts[k]) for k in ("instance_id", "region") if facts.get(k))
    return (
        f"{app_label} asks to forget {shown(facts.get('label'))}"
        + (f" ({where})" if where else "")
        + f". The machine is not deleted and may still cost money in {shown(facts.get('profile'))}."
    )


def _forget_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del facts, app
    return {"job_id": args["job_id"]}


# ── host.sign_in_code ──


def _clean_sign_in(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, {"job_id", "renew"})
    renew = args.get("renew", False)
    if not isinstance(renew, bool):
        raise BadRequest(INVALID_ARGUMENT, "renew must be true or false")
    return {"job_id": _job_id(args), "renew": renew}


def _sign_in_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del facts, app
    return {"job_id": args["job_id"], "renew": args["renew"]}


async def _resolve_sign_in(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    job = await _own_job(state, args["job_id"], app)
    return {"job_id": job.id}


async def _resolve_nothing(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    del state, args, app
    return {}


def _app_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del args, facts
    return {"app": app}


def _no_line(facts: dict[str, Any], app_label: str) -> str:
    del facts, app_label
    return ""


# ── pod_sign_in ──

_MODES = ("host", "api_key", "host_login")


def _clean_mode(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, {"mode", "host_login_allowed"})
    mode = args.get("mode")
    if mode not in _MODES:
        raise BadRequest(INVALID_ARGUMENT, "mode must be 'host', 'api_key' or 'host_login'")
    out: dict[str, Any] = {"mode": mode}
    if "host_login_allowed" in args:
        if args["host_login_allowed"] is not False or mode == "host_login":
            raise BadRequest(
                INVALID_ARGUMENT,
                "host_login_allowed can only be false, with mode 'host' or 'api_key'",
            )
        out["host_login_allowed"] = False
    return out


#: The most attached machines a key card names; the rest is a count.
_MACHINES_SHOWN = 20


async def _key_machines(state: Any) -> dict[str, Any]:
    """``{"key_machines": [name, ...]}``: the attached machines whose new pods get the
    saved key (the owner allowed it on each, ``apps.host_pods_key.carry``), for the card
    that hands the key to the pods. ``{}`` when the records cannot be read."""
    from kiro_crew.apps.hosts_attach import attached_jobs
    from kiro_crew.owner_actions.kinds_hosts import launch_jobs

    try:
        jobs = attached_jobs(await launch_jobs(state))
    except Exception:  # noqa: BLE001 - an unread list names no machine, and refuses nothing
        logger.warning("attached machines unreadable; a key card names none", exc_info=True)
        return {}
    names = sorted(
        shown(job.label or job.profile)
        for job in jobs
        if (getattr(job, "attach", None) or {}).get("key_acknowledged") is True
    )
    more = len(names) - _MACHINES_SHOWN
    if more > 0:
        names = [*names[:_MACHINES_SHOWN], f"and {more} more"]
    return {"key_machines": names}


def machines_that_get_the_key(facts: dict[str, Any]) -> str:
    """The card's words for ``key_machines``, ``""`` for a fact set without it."""
    names = facts.get("key_machines")
    if not isinstance(names, list):
        return ""
    return ", ".join(str(n) for n in names) or "none yet"


async def _resolve_mode(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers import pod_sign_in

    del app
    now = await asyncio.to_thread(pod_sign_in.state)
    facts = {
        "mode": args["mode"],
        "withdraw": "host_login_allowed" in args,
        "current_mode": now.get("mode"),
        "lend_allowed": now.get("host_login_allowed") is True,
    }
    if args["mode"] == "api_key":
        facts.update(await _key_machines(state))
    return facts


_MODE_WORDS = {
    "host": "sign in on their own, borrowing nothing",
    "api_key": "sign in with the Kiro API key saved for pods",
    "host_login": "borrow this computer's Kiro Crew sign-in",
}


def _line_mode(facts: dict[str, Any], app_label: str) -> str:
    line = f"{app_label} asks to let pods {_MODE_WORDS.get(str(facts.get('mode')), 'change')}"
    if facts.get("mode") == "host_login":
        line += ": each pod then acts as you in Kiro"
    if facts.get("withdraw"):
        line += ", and to stop lending this computer's sign-in"
    machines = machines_that_get_the_key(facts)
    tail = f" Attached machines that get a copy of the key: {machines}." if machines else ""
    return line + "." + tail


def _clean_none(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, set())
    return {}


async def _resolve_key_state(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers import pod_sign_in

    del state, args, app
    now = await asyncio.to_thread(pod_sign_in.state)
    if not now.get("has_key"):
        raise BadRequest("no_key", "no Kiro API key is saved for pods")
    return {"has_key": True}


def _line_remove_key(facts: dict[str, Any], app_label: str) -> str:
    del facts
    return (
        f"{app_label} asks to remove the Kiro API key saved for pods. Pods that boot later "
        "sign in another way or start signed out."
    )


def _same_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del facts, app
    return dict(args)


async def _resolve_key_slot(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers import pod_sign_in

    del args, app
    now = await asyncio.to_thread(pod_sign_in.state)
    return {"has_key": bool(now.get("has_key")), **await _key_machines(state)}


def _line_set_key(facts: dict[str, Any], app_label: str) -> str:
    tail = " It replaces the key saved now." if facts.get("has_key") else ""
    return (
        f"{app_label} asks you to type a Kiro API key for pods; pods that boot later sign "
        f"in with it.{tail}"
    )


def _set_key_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del args, facts, app
    return {"mode": "api_key"}


# ── gateway.restart and gateway.cutover ──

#: What the owner reads about the asking turn: both kinds restart the gateway. A planned
#: restart resumes the chats it cut (``dashboard.restart_resume``); a cutover's restart
#: is the service manager's, so its line does not promise that.
_STOPS = "Every running turn stops, this one too"
_ENDS_TURN = f"{_STOPS}, and resumes after the restart."
_MAX_PATH = 4096


async def _resolve_none(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    del state, args, app
    return {}


def _line_restart(facts: dict[str, Any], app_label: str) -> str:
    del facts
    return f"{app_label} asks to restart the gateway. {_ENDS_TURN}"


def _clean_cutover(args: dict[str, Any]) -> dict[str, Any]:
    _only(args, {"path", "undo"})
    path = args.get("path")
    if not isinstance(path, str) or not path or len(path) > _MAX_PATH or "\x00" in path:
        raise BadRequest(INVALID_ARGUMENT, "path must name a checkout of the gateway")
    undo = args.get("undo", False)
    if not isinstance(undo, bool):
        raise BadRequest(INVALID_ARGUMENT, "undo must be true or false")
    return {"path": path, "undo": undo}


async def _resolve_cutover(state: Any, args: dict[str, Any], app: str) -> dict[str, Any]:
    """The cutover's own dry run: the checkout it would make live, and its repository."""
    from kiro_crew.gateway_cutover import cutover, target
    from kiro_crew.owner_actions.kinds_gateway import plan_of

    del state, app
    plan = await cutover.make_live(args["path"], True, undo=args["undo"])
    if not plan.get("ok"):
        raise BadRequest(str(plan.get("code") or "cutover_refused"), str(plan.get("error") or ""))
    where, cancels, cancels_restore = plan_of(plan, args["path"])
    facts = {
        "target": where,
        "repository": str(await target.repository_of(args["path"]) or ""),
        "undo": args["undo"],
    }
    # Only a cancel carries the stage it drops, and only a take-back says so.
    if cancels_restore:
        return {**facts, "cancels_restore": True}
    return {**facts, "cancels": cancels} if cancels else facts


def _cutover_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del app
    out = {"path": args["path"], "undo": args["undo"], "target": facts["target"]}
    if facts.get("cancels"):
        out["cancels"] = facts["cancels"]
    if facts.get("cancels_restore"):
        out["cancels_restore"] = True
    return out


def _line_cutover(facts: dict[str, Any], app_label: str) -> str:
    repo = f" (repository {whole(facts['repository'])})" if facts.get("repository") else ""
    if facts.get("cancels"):
        return (
            f"{app_label} asks to cancel the staged cutover to {whole(facts['cancels'])}: "
            f"{whole(facts.get('target'))}{repo} stays the live checkout, and nothing restarts."
        )
    if facts.get("cancels_restore"):
        return (
            f"{app_label} asks to cancel the pending Restore installed build: "
            f"{whole(facts.get('target'))}{repo} stays the live checkout, and nothing restarts."
        )
    what = "undo the last cutover and make" if facts.get("undo") else "make"
    return (
        f"{app_label} asks to {what} {whole(facts.get('target'))}{repo} the live checkout "
        f"and restart the gateway into it. {_STOPS}."
    )


REQUEST_KINDS: dict[str, RequestKind] = {
    k.name: k
    for k in (
        RequestKind("host.attach", _clean_attach, _resolve_attach, _line_attach, _attach_args),
        RequestKind("host.detach", _clean_detach, _resolve_attached, _line_detach, _detach_args),
        RequestKind(
            "host.check",
            _clean_check,
            _resolve_check,
            _line_check,
            _check_args,
            question=False,
            asks=_check_asks,
        ),
        RequestKind("host.forget", _clean_job, _resolve_forget, _line_forget, _forget_args),
        RequestKind(
            "host.sign_in_code",
            _clean_sign_in,
            _resolve_sign_in,
            _no_line,
            _sign_in_args,
            question=False,
        ),
        RequestKind(
            "host.attached_for_others",
            _clean_none,
            _resolve_nothing,
            _no_line,
            _app_args,
            question=False,
        ),
        RequestKind("pod_sign_in.set_mode", _clean_mode, _resolve_mode, _line_mode, _same_args),
        RequestKind(
            "pod_sign_in.remove_key",
            _clean_none,
            _resolve_key_state,
            _line_remove_key,
            _same_args,
        ),
        RequestKind(
            "pod_sign_in.set_key",
            _clean_none,
            _resolve_key_slot,
            _line_set_key,
            _set_key_args,
            secret="key",
            secret_label="Kiro API key for pods",
        ),
        RequestKind("gateway.restart", _clean_none, _resolve_none, _line_restart, _same_args),
        RequestKind(
            "gateway.cutover", _clean_cutover, _resolve_cutover, _line_cutover, _cutover_args
        ),
    )
}


def kind_for(app: str, name: str) -> Optional[RequestKind]:
    """Core's kind *name*, else app *app*'s own kind of that name, else ``None``.

    Blocking for an app kind (it reads the app's manifest): callers on the event loop
    use :func:`spec_of`.
    """
    spec = REQUEST_KINDS.get(name)
    if spec is not None:
        return spec
    from kiro_crew.apps.owner_actions_manifest import is_core_kind
    from kiro_crew.owner_actions.app_kinds import app_request_kind

    return None if is_core_kind(name) or not app else app_request_kind(app, name)


async def spec_of(app: str, name: str) -> Optional[RequestKind]:
    """:func:`kind_for`, off the event loop for an app kind."""
    spec = REQUEST_KINDS.get(name)
    if spec is not None:
        return spec
    found: Optional[RequestKind] = await asyncio.to_thread(kind_for, app, name)
    return found


__all__ = [
    "ATTACH_RISK",
    "attach_risk",
    "BadRequest",
    "FOR_APP",
    "INVALID_ARGUMENT",
    "NOT_THIS_APP",
    "REQUEST_KINDS",
    "RequestKind",
    "UNKNOWN_HOST",
    "kind_for",
    "shown",
    "spec_of",
    "target_of",
]
