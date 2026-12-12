"""Web Push subscription store.

Persists browser push subscriptions so the delivery sink can fan a
notification out to every registered endpoint. Mirrors the concurrency and
durability discipline of ``notifications/settings.py``: a module lock
serializes writers, readers are lock-free because every mutation rebinds the
in-memory dict wholesale, and a corrupt file reads as empty rather than taking
down the gateway. A save never replaces a file it could not read: one that is
not usable JSON is moved to ``subscriptions.json.corrupt-<utc>`` first, and one
whose read fails is left alone and the save raises.

Stored in ``~/.kiro/crew/web-push/subscriptions.json`` keyed by the subscription
endpoint (globally unique, and what 404/410 pruning keys off)::

    {"subscriptions": {"<endpoint>": {"endpoint": "...",
                                       "keys": {"p256dh": "...", "auth": "..."}}}}

Only the endpoint and its key material are stored — no subscriber identity.
This is a single-owner dashboard, so every subscription belongs to the owner
and a ``user`` tag would be redundant PII persisted to disk and handed out on
export.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import config_dir
from kiro_crew.link_unfurl import UnfurlRejected, vet_unfurl_url
from kiro_crew.platform_owner_compat import make_owner_only_dir
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

#: The crew-home directory both Web Push stores live in. The sandbox masks it as a
#: whole and pre-creates it before every spawn (``sandbox_leaves._CREW_HIDDEN_LEAVES``,
#: ``sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES``), so the files and the
#: ``atomic_write`` temps they publish through are never visible in a sandbox.
WEB_PUSH_DIR_LEAF = "web-push"
_STORE_FILENAME = "subscriptions.json"
# Serializes WRITERS only; readers are lock-free (update paths rebind the dict).
_lock = threading.Lock()


def web_push_dir() -> Path:
    """Return the owner-only Web Push directory, creating it when absent."""
    path = config_dir() / WEB_PUSH_DIR_LEAF
    make_owner_only_dir(path)
    return path


def _store_path() -> Path:
    return config_dir() / WEB_PUSH_DIR_LEAF / _STORE_FILENAME


class PushSubscriptionError(ValueError):
    """A subscription payload is missing the endpoint or key material."""


class PushStoreUnreadable(OSError):
    """The subscriptions file is there but could not be read, so a save would replace it unread."""


def _reject_internal_endpoint(endpoint: str) -> None:
    """Raise PushSubscriptionError unless *endpoint* is a public HTTPS URL.

    A subscription endpoint is an attacker-supplied URL the delivery sink later
    POSTs encrypted data to. Left unchecked it is a blind-SSRF primitive: an
    authenticated caller could register ``https://127.0.0.1:.../…`` or a
    ``169.254.169.254`` metadata address and have the gateway fan notifications
    into internal services. Real push services (Apple/Mozilla/Google) are always
    public HTTPS, so we require ``https://`` and hand the rest to the one owner of
    the outbound address rule, :func:`link_unfurl.vet_unfurl_url`: it resolves the
    host once and refuses it if ANY answer is non-public. The port allowlist is a
    link-preview concern, so it is lifted; the address rule is not.
    """
    try:
        scheme = urlparse(endpoint).scheme
    except ValueError as exc:  # e.g. an unterminated IPv6 literal: https://[::1/x
        raise PushSubscriptionError("subscription.endpoint must be an https URL") from exc
    if scheme != "https":
        raise PushSubscriptionError("subscription.endpoint must be an https URL")
    try:
        vet_unfurl_url(endpoint, allow_any_port=True)
    except UnfurlRejected as exc:
        raise PushSubscriptionError("subscription.endpoint must be a public https host") from exc


def _validate(subscription: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return (endpoint, normalized entry) or raise PushSubscriptionError.

    A valid PushSubscription JSON carries an ``endpoint`` URL and a ``keys``
    object with ``p256dh`` and ``auth`` (both base64url). Anything else cannot
    receive an encrypted push, so it is rejected loudly rather than stored dead.
    The endpoint must additionally be a public HTTPS URL (see
    :func:`_reject_internal_endpoint`) so it cannot be used as an SSRF target.
    """
    if not isinstance(subscription, dict):
        raise PushSubscriptionError("subscription must be an object")
    endpoint = subscription.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        raise PushSubscriptionError("subscription.endpoint must be an https URL")
    _reject_internal_endpoint(endpoint)
    keys = subscription.get("keys")
    if not isinstance(keys, dict):
        raise PushSubscriptionError("subscription.keys is required")
    p256dh = keys.get("p256dh")
    auth = keys.get("auth")
    if not isinstance(p256dh, str) or not isinstance(auth, str) or not p256dh or not auth:
        raise PushSubscriptionError("subscription.keys must contain p256dh and auth")
    return endpoint, {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


def _has_push_shape(entry: dict[str, Any]) -> bool:
    """Whether a persisted entry has an https endpoint and both key strings."""
    endpoint = entry.get("endpoint")
    keys = entry.get("keys")
    return (
        isinstance(endpoint, str)
        and urlparse(endpoint).scheme == "https"
        and isinstance(keys, dict)
        and isinstance(keys.get("p256dh"), str)
        and isinstance(keys.get("auth"), str)
    )


def _read_strict(path: Path) -> dict[str, dict[str, Any]]:
    """The stored subscriptions; ``{}`` only when the file is absent.

    One leading UTF-8 byte-order mark reads normally. A failed read raises
    ``OSError``; a file that is not a JSON object with a ``subscriptions``
    object raises ``ValueError`` (or ``RecursionError`` for nesting past the
    interpreter's limit), so a writer can tell "read, and empty" from "not read".
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = loads_user_json(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is a JSON {type(data).__name__}, not an object")
    raw = data.get("subscriptions", {})
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name} 'subscriptions' is not an object")
    return {
        ep: dict(entry)
        for ep, entry in raw.items()
        if isinstance(entry, dict) and _has_push_shape(entry)
    }


def _move_unreadable_aside(path: Path, reason: object) -> None:
    """Rename *path* to ``<name>.corrupt-<UTC stamp>`` so the save after it keeps its bytes.

    Called under :data:`_lock`. A rename that fails raises
    :class:`PushStoreUnreadable` and nothing is written.
    """
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    suffix = 1
    while os.path.lexists(target):
        target = path.with_name(f"{path.name}.corrupt-{stamp}-{suffix}")
        suffix += 1
    try:
        os.rename(path, target)
    except FileNotFoundError:
        return  # Gone since the read: there is nothing left to keep.
    except OSError as exc:
        raise PushStoreUnreadable(
            f"{path} could not be read ({reason}) or moved aside ({exc}); not saving over it"
        ) from exc
    logger.warning(
        "%s could not be read (%s); kept its contents at %s and saved the new subscriptions",
        path,
        reason,
        target.name,
    )


class PushSubscriptionStore:
    """Load/store browser push subscriptions. One instance per gateway."""

    def __init__(self) -> None:
        # Construction is in memory only: ``DashboardState.__init__`` builds the
        # store on the gateway loop, so the file is read on first use instead,
        # and every caller reaches the store from a worker thread.
        self._subs: dict[str, dict[str, Any]] = {}
        self._loaded = False
        # Whether ``_subs`` matches the file. False after a read that failed, so
        # ``add`` reads again before it writes instead of saving over the file.
        self._in_sync = False

    def _ensure_loaded(self) -> None:
        """Read the persisted subscriptions, on the first call that needs them.

        A read that failed with an ``OSError`` says nothing about the saved
        devices, so the next call reads again; a file that is not usable JSON is
        read once and stays empty until a save moves it aside.
        """
        if self._loaded:
            return
        with _lock:
            if not self._loaded:
                self._loaded = self._load()

    def _load(self) -> bool:
        """Read the persisted subscriptions; a corrupt file reads as empty.

        Returns whether the read is settled: False only when it failed with an
        ``OSError``, which a later read may get past.

        No DNS here. The address rule is enforced where it matters, at connect
        time, by the delivery resolver (``web_push.PublicAddressResolver``), so
        an entry whose name later resolves to an internal address is never
        reached. Load keeps only the syntactic shape a push needs.
        """
        path = _store_path()
        try:
            self._subs = _read_strict(path)
            self._in_sync = True
        except Exception as exc:
            logger.warning("Failed to load %s; starting empty", path, exc_info=True)
            self._subs = {}
            self._in_sync = False
            return not isinstance(exc, OSError)
        return True

    def _rebase_before_write(self) -> None:
        """Make ``_subs`` match the file before the first write after a failed load.

        Called under :data:`_lock`. A read that succeeds now rebases memory on
        the file. A file that still is not usable JSON is moved aside
        (:func:`_move_unreadable_aside`) and the write starts empty. A read that
        fails again raises :class:`PushStoreUnreadable`: the bytes may be a good
        store, so the file stays as it is and nothing is written. A rebase that
        succeeds settles the load too, so no later call reads the file again and
        replaces what the write is about to save.
        """
        if self._in_sync:
            return
        path = _store_path()
        try:
            subs = _read_strict(path)
        except OSError as exc:
            raise PushStoreUnreadable(
                f"{path} could not be read ({exc}); not saving over it"
            ) from exc
        except (ValueError, RecursionError) as exc:
            _move_unreadable_aside(path, exc)
            subs = {}
        self._subs = subs
        self._in_sync = True
        self._loaded = True

    def all(self) -> list[dict[str, Any]]:
        """Snapshot of every stored subscription (lock-free once loaded)."""
        self._ensure_loaded()
        return [dict(entry) for entry in self._subs.values()]

    def add(self, subscription: dict[str, Any]) -> dict[str, Any]:
        """Store (or refresh) a subscription keyed by endpoint. Returns the entry.

        Re-subscribing the same endpoint (the browser rotates key material or
        re-runs subscribe on load) overwrites in place rather than duplicating,
        so a device receives exactly one push.
        """
        endpoint, entry = _validate(subscription)
        self._ensure_loaded()
        with _lock:
            self._rebase_before_write()
            candidate = dict(self._subs)
            candidate[endpoint] = entry
            # Owner-only: each entry holds a device's auth + p256dh secret.
            web_push_dir()
            atomic_write(
                _store_path(),
                json.dumps({"subscriptions": candidate}, indent=2),
                restrict_to_owner=True,
            )
            self._subs = candidate
            return dict(entry)

    def remove(self, endpoint: str) -> bool:
        """Delete one subscription by endpoint. Returns whether it existed.

        Idempotent: unsubscribing an already-gone endpoint is a no-op success,
        so the 404/410 pruning path and an explicit user unsubscribe converge.
        """
        self._ensure_loaded()
        with _lock:
            if endpoint not in self._subs:
                return False
            candidate = dict(self._subs)
            candidate.pop(endpoint, None)
            web_push_dir()
            atomic_write(
                _store_path(),
                json.dumps({"subscriptions": candidate}, indent=2),
                restrict_to_owner=True,
            )
            self._subs = candidate
            return True
