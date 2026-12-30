"""The one place the host key hand-over reads and writes the pod sign-in.

When a launch signs a new host in with this computer's saved Kiro API key
(``cloud/launch_api_key.py``), the same sealed hand-over can carry the key saved for
pods (``POD_KIRO_API_KEY``) and the pod sign-in mode, so pods started on the new host
sign in too. Two halves, both here:

* :func:`pod_key_to_send` on this computer: the key a pod booted here now would sign in
  with, asked of the pods' own decision (``pod/sign_in.resolve``, which reads the mode
  and resolves the key with ``usable_key``), so the hand-over and a pod's boot cannot
  disagree. ``""`` otherwise. It reads ``.env`` and never exports the key.
* :func:`save_pod_key_here` on the new host: saves the key and the mode the way the
  host's own ``POST /api/pods/sign-in`` does, under the same key-save lock
  (``dashboard/handlers/key_save_txn.py``): every refusal before the first write, the
  mode written only when it changes, ``.env`` at 0600 under its lock, the mode put back
  when the ``.env`` write fails, one ``pods.sign_in.save`` row in the Security Event
  Log, never the key.

Both reach the pod sign-in code (``dashboard/handlers/pod_sign_in.py``,
``pod/sign_in.py``, ``config/sections_pods.py``,
``config/loader_credentials.CRED_POD_KIRO_API_KEY``)
through :func:`_pod_sign_in` alone. A build without that code answers "no pod key to
send" here and ``pods_sign_in_unsupported`` on the host, and the engine sign-in goes on
without the pod key.

Nothing here logs or raises with the key in its text.
"""

from __future__ import annotations

import importlib
import json
import logging
from typing import Any, NamedTuple, Optional

logger = logging.getLogger(__name__)

#: The mode a pod key is sent with: the only one that uses it.
POD_MODE_API_KEY = "api_key"
#: Refused on the host: its Kiro Crew has no pod sign-in.
UNSUPPORTED = "pods_sign_in_unsupported"
#: The caller the host's Security Event Log row names.
AUDIT_CALLER = "cloud_launch"


class PodSignIn(NamedTuple):
    """The pod sign-in calls this module uses, bound to the pod sign-in code."""

    #: The ``.env`` name of the key saved for pods.
    key_name: str
    #: The modes ``pods.sign_in`` accepts.
    modes: tuple
    #: The key a pod booted now signs in with, or ``""`` (``pod/sign_in.resolve``).
    pods_key: Any
    #: ``(key) -> str``: *key* as a pod boot resolves it, ``""`` for no usable key.
    usable_key: Any
    #: The ``pods.sign_in`` in effect now; blocking. Raises when this read could not
    #: read it: a config file that is not readable, or a ``pods`` section it discarded.
    saved_mode: Any
    #: Whether a container launch sets the pods' key (it is written back at each start).
    launch_owns_key: Any
    #: ``(names) -> None``, or a response whose JSON ``{"error", "code"}`` refuses the
    #: save; *names* are the ``pods`` keys it writes.
    mode_refusal: Any
    #: Writes ``pods.sign_in``; returns what it held before.
    write_mode: Any
    #: ``(before, written) -> None``: undoes :attr:`write_mode` with what it returned and
    #: the values it wrote.
    restore_mode: Any
    #: ``audit(caller, operation, outcome, detail)``.
    audit: Any


def _pod_sign_in() -> Optional[PodSignIn]:
    """The pod sign-in code of this build, or ``None`` when it has none."""
    # By name, so a build without the pod sign-in imports this module and answers None.
    try:
        credentials = importlib.import_module("kiro_crew.config.loader_credentials")
        sections = importlib.import_module("kiro_crew.config.sections_pods")
        routes = importlib.import_module("kiro_crew.dashboard.handlers.pod_sign_in")
        decision = importlib.import_module("kiro_crew.pod.sign_in")
        lend = importlib.import_module("kiro_crew.pod_host_sign_in")
        key_name = credentials.CRED_POD_KIRO_API_KEY
        write_pods = routes._write_pods
    except (ImportError, AttributeError):
        return None

    def pods_key() -> str:
        # A new host's pods record no choice of their own, so the saved one decides.
        decided = decision.resolve({}, lend.host_home_for_pod())
        return decided.key if decided.mode == decision.MODE_API_KEY else ""

    def write_mode(mode: str) -> Any:
        # Only ``pods.sign_in``: the owner's ``pods.host_login_allowed`` stays as it is.
        return write_pods({"sign_in": mode})

    return PodSignIn(
        key_name=key_name,
        modes=tuple(sections.POD_SIGN_IN_MODES),
        pods_key=pods_key,
        usable_key=decision.usable_key,
        saved_mode=_read_saved_mode,
        launch_owns_key=routes._launch_owns_pod_key,
        mode_refusal=routes._mode_refusal,
        write_mode=write_mode,
        restore_mode=routes._restore_pods,
        audit=routes._audit,
    )


def _read_saved_mode() -> str:
    """``pods.sign_in`` from one load that read it. Raises :class:`OSError` otherwise: the
    load then holds the default ``host``, which is no choice the owner made."""
    from kiro_crew.config.loader_config import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

    cfg = KiroCrewConfig.load()
    degraded = cfg._read_degraded_sections
    if degraded is None:
        degraded = cfg.degraded_sections
    if (
        cfg._base_unreadable
        or cfg._overlay_unreadable
        or cfg._config_layer_unread is True
        or "pods" in degraded
        or DEGRADED_WHOLE_CONFIG in degraded
    ):
        raise OSError("the pod sign-in setting cannot be read")
    return str(cfg.pods.sign_in)


def _key_problem(key: str) -> str:
    from kiro_crew.dashboard.handlers.kas_api_key import key_problem

    return key_problem(key)


def pod_key_to_send() -> str:
    """This computer's pod key when an ``api_key`` launch carries it, else ``""``.

    The key a pod booted here now would get, by the pods' own decision, unless a container
    launch set it (``launch_owns_key``): that key is the launch's, not one the owner saved.
    Blocking; never raises. The answer is also what ``ctx.hosts.limits()`` reports as
    ``has_saved_pod_key``, so the two cannot disagree.
    """
    pods = _pod_sign_in()
    if pods is None:
        return ""
    try:
        from kiro_crew.config import launch_cred_keys
        from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY

        # A line a container launch wrote, this start or an earlier one, is not saved.
        if pods.launch_owns_key() or launch_cred_keys.launch_set(CRED_POD_KIRO_API_KEY):
            return ""
        return str(pods.pods_key() or "")
    except Exception:  # noqa: BLE001 - an unreadable key is no key
        logger.debug("could not read the pod sign-in", exc_info=True)
        return ""


def has_pod_key_to_send() -> bool:
    return bool(pod_key_to_send())


def save_pod_key_here(key: str, mode: str) -> tuple[str, str]:
    """Save *key* and *mode* as this host's pod sign-in. Blocking.

    Returns ``("", "")`` once saved, else ``(code, sentence)`` with nothing changed:
    ``pods_sign_in_unsupported``, ``invalid_mode``, ``invalid_key``, ``no_key``,
    ``launch_key``, ``config_unreadable``, ``locked``, ``local_override``,
    ``config_write_failed``, ``env_write_failed`` or ``busy`` (the key-save lock, held by
    another save past its wait). Every refusal comes before the first
    write, and the mode is written only when it changes, as the route does.
    """
    pods = _pod_sign_in()
    if pods is None:
        return UNSUPPORTED, "This Kiro Crew has no pod sign-in."
    if mode not in pods.modes:
        return "invalid_mode", "The pod sign-in mode is not one this Kiro Crew reads."
    key = key.strip()
    problem = _key_problem(key)
    if problem:
        return "invalid_key", problem
    if not pods.usable_key(key):
        return "no_key", "No pod could sign in with that key."
    if pods.launch_owns_key():
        return "launch_key", "The container's launch sets the Kiro API key for pods."
    from kiro_crew.dashboard.handlers import key_save_txn

    try:
        # The lock the host's own routes take: its reads, both writes and the rollback.
        with key_save_txn.held():
            return _save_held(pods, key, mode)
    except key_save_txn.LockUnavailable:
        logger.warning("pod sign-in: could not take the key-save lock")
        return "busy", "Another sign-in save is running. Try again."


def _save_held(pods: PodSignIn, key: str, mode: str) -> tuple[str, str]:
    """:func:`save_pod_key_here` from its first read on, under the key-save lock."""
    from kiro_crew.dashboard.handlers import key_save_txn

    try:
        changes = () if pods.saved_mode() == mode else ("sign_in",)
    except Exception as exc:  # noqa: BLE001 - nothing is written on an unread setting
        logger.warning("pod sign-in: could not read the setting (%s)", type(exc).__name__)
        return "config_unreadable", "Could not read the setting."
    refusal = pods.mode_refusal(changes)
    if refusal is not None:
        try:
            body = json.loads(refusal.text or "{}")
        except (TypeError, ValueError):
            body = {}
        return str(body.get("code") or "locked"), str(body.get("error") or "")
    before: Any = None
    env: dict[str, str | None] = {pods.key_name: key}
    try:
        if changes:
            key_save_txn.begin("pods", {"sign_in": mode}, env)
            before = pods.write_mode(mode)
    except Exception as exc:  # noqa: BLE001 - any failed write is the same answer
        logger.warning("pod sign-in: could not save the mode (%s)", type(exc).__name__)
        return "config_write_failed", "Could not save the setting."
    try:
        from kiro_crew.dashboard.handlers.messaging import _write_env_updates

        _write_env_updates(env)
    except Exception as exc:  # noqa: BLE001 - the mode is put back below
        logger.warning("pod sign-in: could not write the .env file (%s)", type(exc).__name__)
        if changes:
            try:
                # Only a mode that still holds what this save wrote goes back, as the route's.
                pods.restore_mode(before, {"sign_in": mode})
                key_save_txn.end()
            except Exception as undo:  # noqa: BLE001 - the first failure is what is reported
                logger.warning("pod sign-in: could not put the mode back (%s)", type(undo).__name__)
        return "env_write_failed", "Could not save the key."
    key_save_txn.end()
    pods.audit(AUDIT_CALLER, "save", "success", f"mode={mode} key=replaced")
    return "", ""
