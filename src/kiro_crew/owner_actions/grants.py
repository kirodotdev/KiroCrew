"""Standing grants: the owner's yes, given once, to one app's owner actions of one kind.

The owner says in a chat "let <app> attach machines matching ``*.lab.example`` without
asking"; the agent proposes an ``owner.grant`` card, and the owner's press on it is
the only way a grant is made (``POST /api/owner-actions/grants`` runs only as that card's
step). A grant names one app and one kind, with a scope, an expiry (30 days by default, 90
at most) and, optionally, how many times it may be used. Default: no grant.

Scopes, per kind (:data:`GRANTABLE`):

* ``host.attach``: ``destination`` glob, matched case-insensitively against both the
  destination as typed and the host name ``ssh -G`` resolved, and optionally
  ``for_app``: the one other app the calling app attaches for (a grant without it covers
  only the calling app's own hosts, one with it only that app's);
* ``host.detach``: ``destination`` glob against the host's destination, and ``clean``:
  whether a detach that also deletes the host-pods folder is covered;
* ``pod_sign_in.set_mode``: ``modes``, the modes it may switch to.

Nothing else may be granted: a forget, a key's removal and a secret always ask. A grant
covers its app's requests from any chat, a sub-agent's and a scheduled run's included:
that is what it is for.

The grants are kept in ``owner-action-grants/grants.json`` under the data home. The
directory is hidden in every sandbox mode (``sandbox._CREW_HIDDEN_LEAVES``), so no agent
reads it or writes back an older copy that would restore a revoked grant or spent uses.
Each record carries a keyed MAC under a vault subkey (the vault is hidden in every sandbox
mode), so a record the gateway did not write, or one it wrote and something else edited,
is dropped on load. Uninstalling an app drops every grant it holds or that names it as
``for_app`` (:meth:`GrantStore.revoke_app`).

Every change (a grant made, spent or dropped) reads the saved list and writes it back
under an exclusive lock on ``grants.lock`` beside the file, so a change in one process
(an uninstall's revoke from the CLI) and one in another (the gateway spending a use)
never each read before the other's save, whichever :class:`GrantStore` object makes it.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

logger = logging.getLogger(__name__)

#: The data-home directory that holds the store: a hidden sandbox leaf.
STORE_DIR = "owner-action-grants"
STORE_NAME = f"{STORE_DIR}/grants.json"
LOCK_NAME = "grants.lock"
MAC_PURPOSE = "owner-action-grants"
DEFAULT_DAYS = 30
MAX_DAYS = 90
MAX_USES = 1000
MAX_GRANTS = 200
_GLOB_MAX = 200
_DAY = 86400.0

#: The kinds a grant may cover, and the scope keys each takes.
GRANTABLE: dict[str, tuple[str, ...]] = {
    "host.attach": ("destination", "for_app"),
    "host.detach": ("destination", "clean", "for_app"),
    "pod_sign_in.set_mode": ("modes",),
}
_MODES = ("host", "api_key", "host_login")
_APP_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")


class GrantError(ValueError):
    def __init__(self, code: str, error: str) -> None:
        super().__init__(error)
        self.code = code
        self.error = error


def _names_no_host(glob: str) -> bool:
    """Whether *glob*'s host part names no host: nothing but ``*``, ``?`` and dots, so
    however it is spelled it matches every machine."""
    return not glob.rpartition("@")[2].strip("*?.")


def clean_scope(kind: str, scope: Any) -> dict[str, Any]:
    """*scope* for a grant of *kind*, checked and normalized. Raises :class:`GrantError`."""
    keys = GRANTABLE.get(kind)
    if keys is None:
        raise GrantError("not_grantable", f"{kind!r} always asks the owner")
    if not isinstance(scope, dict) or set(scope) - set(keys):
        raise GrantError("invalid_scope", f"a {kind} grant's scope takes {', '.join(keys)}")
    out: dict[str, Any] = {}
    if "destination" in keys:
        glob = scope.get("destination")
        if (
            not isinstance(glob, str)
            or not glob.strip()
            or len(glob) > _GLOB_MAX
            or any(not ch.isprintable() or ch.isspace() for ch in glob)
        ):
            raise GrantError("invalid_scope", "destination must be one glob, such as *.lab.example")
        if _names_no_host(glob.strip()):
            raise GrantError("invalid_scope", "a grant for every machine is not one; name them")
        out["destination"] = glob.strip()
    if "for_app" in keys and "for_app" in scope:
        target = scope.get("for_app")
        if not isinstance(target, str) or not _APP_RE.match(target):
            raise GrantError("invalid_scope", "for_app must name an installed app")
        out["for_app"] = target
    if "clean" in keys:
        clean = scope.get("clean", False)
        if not isinstance(clean, bool):
            raise GrantError("invalid_scope", "clean must be true or false")
        out["clean"] = clean
    if "modes" in keys:
        modes = scope.get("modes")
        if not isinstance(modes, list) or not modes or any(m not in _MODES for m in modes):
            raise GrantError("invalid_scope", "modes must list 'host', 'api_key' or 'host_login'")
        out["modes"] = sorted(set(modes))
    return out


def clean_terms(days: Any, uses: Any) -> tuple[int, Optional[int]]:
    """``(days, uses)``: the expiry in days (1 to 90) and the use count (1 to 1000, or none)."""
    if days is None:
        days = DEFAULT_DAYS
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise GrantError("invalid_terms", f"days must be 1 to {MAX_DAYS}")
    if uses is not None and (
        isinstance(uses, bool) or not isinstance(uses, int) or not 1 <= uses <= MAX_USES
    ):
        raise GrantError("invalid_terms", f"uses must be 1 to {MAX_USES}, or left out")
    return days, uses


def _glob_hit(glob: str, value: Any) -> bool:
    """A host name glob: host names have no case."""
    return isinstance(value, str) and fnmatch.fnmatchcase(value.lower(), glob.lower())


def _user_hit(glob: str, value: Any) -> bool:
    """An account glob: ``Build`` and ``build`` are two accounts, so case counts."""
    return isinstance(value, str) and fnmatch.fnmatchcase(value, glob)


def _destination_hit(glob: str, value: Any) -> bool:
    """A destination glob: a ``user@`` part matched with case, the host part without.

    A glob with no ``user@`` part matches the host part of *value* only, so the account
    of a ``user@host`` destination is never read as part of the machine's name.
    """
    if not isinstance(value, str):
        return False
    if "@" not in glob:
        return _glob_hit(glob, value.rpartition("@")[2])
    user_glob, _at, host_glob = glob.rpartition("@")
    user, at, host = value.rpartition("@")
    return bool(at) and _user_hit(user_glob, user) and _glob_hit(host_glob, host)


def destination_matches(glob: str, destination: str) -> bool:
    """Whether a grant's destination *glob* matches *destination*, as :func:`covers` reads it."""
    return _destination_hit(glob, destination)


def covers(grant: dict[str, Any], kind: str, args: dict[str, Any], facts: dict[str, Any]) -> bool:
    """Whether *grant* covers one request of *kind* with *args* and resolved *facts*."""
    scope = grant.get("scope") or {}
    if grant.get("kind") != kind:
        return False
    # A grant is for one target: the caller's own hosts, or the one app it names.
    if (scope.get("for_app") or "") != (args.get("for_app") or ""):
        return False
    if kind == "host.attach":
        glob = scope.get("destination", "")
        # ``user@host``: the account part matches the resolved SSH user and the host part
        # the resolved host name; a glob with no account matches the host name whole.
        user_glob, _at, host_glob = glob.rpartition("@")
        destination = facts.get("destination")
        user = facts.get("user") or (
            destination.rpartition("@")[0] if isinstance(destination, str) else ""
        )
        return (
            _destination_hit(glob, destination)
            and _glob_hit(host_glob, facts.get("hostname"))
            and (not user_glob or _user_hit(user_glob, user))
        )
    if kind == "host.detach":
        if args.get("clean") and scope.get("clean") is not True:
            return False
        return _destination_hit(scope.get("destination", ""), facts.get("destination"))
    if kind == "pod_sign_in.set_mode":
        return args.get("mode") in (scope.get("modes") or ()) and "host_login_allowed" not in args
    return False


def _canonical(rec: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in rec.items() if k != "mac"}, sort_keys=True)


class GrantStore:
    """The grants, in memory, saved to *path* after every change. Gateway only.

    *path* is ``<data home>/`` :data:`STORE_NAME`; the MAC key comes from the data home's
    vault unless *key_source* gives one.
    """

    def __init__(self, path: Path, key_source: Any = None) -> None:
        self._path = path
        self._key_source = key_source
        self._key: Optional[bytes] = None
        self._grants: Optional[list[dict[str, Any]]] = None
        #: The file's identity when ``_grants`` was read or saved: another writer's change
        #: (an uninstall's :meth:`revoke_app` in its own store) makes the next read reload.
        self._seen: Optional[tuple[int, int, int]] = None
        self.lock = asyncio.Lock()

    def _mac_key(self) -> bytes:
        if self._key is None:
            if self._key_source is not None:
                key = self._key_source()
            else:
                from kiro_crew.secrets import SecretVault

                key = SecretVault(self._path.parent.parent).derive_subkey(MAC_PURPOSE)
            if not isinstance(key, bytes) or len(key) < 16:
                raise ValueError("owner action grant key unavailable")
            self._key = key
        return self._key

    def _mac(self, rec: dict[str, Any]) -> str:
        return hmac.new(
            self._mac_key(), _canonical(rec).encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def _stamp(self) -> Optional[tuple[int, int, int]]:
        try:
            st = self._path.stat()
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    @contextmanager
    def _changing(self) -> Iterator[list[dict[str, Any]]]:
        """The saved list, read fresh under the cross-process change lock held for the block.

        The lock is a descriptor of its own per call, so it also orders two stores of the
        same file in one process, and threads. Blocking: call it off the event loop.
        """
        from kiro_crew.owner_only_files import mkdirs_owner_only
        from kiro_crew.platform_compat import file_lock, open_lock_file

        mkdirs_owner_only(self._path.parent)
        with open_lock_file(self._path.parent / LOCK_NAME) as fd, file_lock(fd, exclusive=True):
            yield self._load(fresh=True)

    def _load(self, *, fresh: bool = False) -> list[dict[str, Any]]:
        stamp = self._stamp()
        if not fresh and self._grants is not None and stamp == self._seen:
            return self._grants
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = []
        if not isinstance(raw, list):
            raise ValueError("expected a list of owner action grants")
        kept: list[dict[str, Any]] = []
        for rec in raw:
            if isinstance(rec, dict) and hmac.compare_digest(
                str(rec.get("mac") or ""), self._mac(rec)
            ):
                kept.append(rec)
            else:
                logger.warning("an owner action grant the gateway did not write was dropped")
        self._grants, self._seen = kept, stamp
        return kept

    def _save(self, grants: list[dict[str, Any]]) -> None:
        from kiro_crew.atomic_write import atomic_write

        atomic_write(
            self._path,
            json.dumps(grants, sort_keys=True, indent=1),
            restrict_to_owner=True,
        )
        self._grants, self._seen = grants, self._stamp()

    def live(self, now: Optional[float] = None) -> list[dict[str, Any]]:
        """The grants not expired and not used up."""
        at = time.time() if now is None else now
        return [
            dict(g) for g in self._load() if g.get("expires_at", 0) > at and g.get("uses_left") != 0
        ]

    def add(
        self, app: str, kind: str, scope: dict[str, Any], days: int, uses: Optional[int]
    ) -> dict[str, Any]:
        """Make one grant. Blocking (writes the store)."""
        with self._changing() as grants:
            return self._add(grants, app, kind, scope, days, uses)

    def _add(
        self,
        grants: list[dict[str, Any]],
        app: str,
        kind: str,
        scope: dict[str, Any],
        days: int,
        uses: Optional[int],
    ) -> dict[str, Any]:
        now = time.time()
        # Expired and used-up grants go first, so the cap never drops a live one for them.
        live = [g for g in grants if g.get("expires_at", 0) > now and g.get("uses_left") != 0]
        keep = live[-(MAX_GRANTS - 1) :]
        rec: dict[str, Any] = {
            "id": "g_" + secrets.token_hex(6),
            "app": app,
            "kind": kind,
            "scope": scope,
            "uses_left": uses,
            "created_at": now,
            "expires_at": now + days * _DAY,
        }
        rec["mac"] = self._mac(rec)
        self._save([*keep, rec])
        return {k: v for k, v in rec.items() if k != "mac"}

    def revoke(self, *, grant_id: str = "", app: str = "", kind: str = "") -> int:
        """Drop the grant *grant_id*, or every grant of *app* and *kind*; how many went."""
        return self._drop(
            lambda g: bool(
                (grant_id and g.get("id") == grant_id)
                or (not grant_id and g.get("app") == app and g.get("kind") == kind)
            )
        )

    def _drop(self, gone_if: Any) -> int:
        with self._changing() as grants:
            keep = [g for g in grants if not gone_if(g)]
            gone = len(grants) - len(keep)
            if gone:
                self._save(keep)
            return gone

    def revoke_app(self, app: str) -> int:
        """Drop every grant *app* holds or that names *app* as ``for_app``; how many went.

        Blocking. An uninstall calls it, so a later app installed under the same name
        starts with no standing grant.
        """
        return self._drop(
            lambda g: g.get("app") == app or (g.get("scope") or {}).get("for_app") == app
        )

    def use(self, grant_id: str) -> bool:
        """Spend one use of *grant_id*; ``False`` when it is gone or used up. Blocking."""
        with self._changing() as grants:
            return self._use(grants, grant_id)

    def _use(self, grants: list[dict[str, Any]], grant_id: str) -> bool:
        for index, g in enumerate(grants):
            if g.get("id") == grant_id:
                left = g.get("uses_left")
                if left == 0:
                    return False
                if isinstance(left, int):
                    updated = {**g, "uses_left": left - 1}
                    updated["mac"] = self._mac(updated)
                    keep = grants.copy()
                    keep[index] = updated
                    self._save(keep)
                return True
        return False


def shared_store() -> GrantStore:
    """A reader of the gateway's grant file, for a caller with no dashboard state."""
    from kiro_crew.config.loader import config_dir

    return GrantStore(Path(config_dir()) / STORE_NAME)


def store_for(state: Any) -> GrantStore:
    store = getattr(state, "owner_action_grants", None)
    if not isinstance(store, GrantStore):
        store = shared_store()
        state.owner_action_grants = store
    return store


def public(grant: dict[str, Any]) -> dict[str, Any]:
    """A grant as a page or an app reads it."""
    return {
        k: grant.get(k)
        for k in ("id", "app", "kind", "scope", "uses_left", "created_at", "expires_at")
    }


async def grant_decider(state: Any, req: Any, chat: Any) -> str:
    """The request flow's decider: ``grant:<id>`` when a live grant covers *req*, else ``""``."""
    del chat
    if req.kind not in GRANTABLE:
        return ""
    store = store_for(state)
    async with store.lock:
        for grant in await asyncio.to_thread(store.live):
            if grant.get("app") != req.app or not covers(grant, req.kind, req.args, req.facts):
                continue
            if await asyncio.to_thread(store.use, grant["id"]):
                return f"grant:{grant['id']}"
    return ""


__all__ = [
    "DEFAULT_DAYS",
    "GRANTABLE",
    "GrantError",
    "GrantStore",
    "LOCK_NAME",
    "MAX_DAYS",
    "STORE_DIR",
    "STORE_NAME",
    "clean_scope",
    "clean_terms",
    "covers",
    "destination_matches",
    "grant_decider",
    "public",
    "store_for",
]
