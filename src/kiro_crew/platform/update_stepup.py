"""Host-local step-up for the dashboard's in-app wheel update (RFC OQ7).

A dashboard session is NOT sufficient authority to install code: IP pinning
breaks under every same-host proxy, which makes the
session token an effectively transferable bearer for remote access. Acceptable
for chat and operations; not for replacing the gateway's own bytes. So the
in-app Apply is split into two actions with different authority:

* **Arm** (the SPA can do this): record a pending update request and write a
  single-use approval nonce to a file in the data home. The nonce never
  travels to the SPA — the arm response carries a request id and the command
  to run, nothing that approves anything.
* **Approve** (only the host can do this): ``kirocrew update approve`` reads
  the nonce from that file and presents it back to the gateway. Reading the
  file requires filesystem access as the gateway's own user, which is exactly
  the identity the step-up exists to prove. A remote dashboard bearer cannot
  read the gateway host's disk, so it cannot mint an approval.

What this deliberately does NOT defend against, per the RFC's security
section: local code execution as the gateway's user. An on-host process that
can read the data home can approve an update — and can equally replace the
venv directly. The adversary this mechanism is about is the network-reachable
dashboard bearer, and against that one the file is a real boundary.

The nonce file is the ONLY state. The gateway holds nothing in memory, so an
armed request survives nothing it shouldn't: a gateway restart discards it
(the file's TTL still bounds it), and two arms overwrite — last writer wins,
which is fine because arming grants nothing by itself.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import data_home
from kiro_crew.platform_compat import make_owner_only_dir

logger = logging.getLogger(__name__)

#: How long an armed request stays approvable. RFC OQ7 names ~10 minutes:
#: long enough to switch to a terminal, short enough that a forgotten arm
#: does not linger as a standing approval-in-waiting.
PENDING_TTL_SECS = 600

#: Lives in the data home's own ``update-approval`` directory, which every
#: agent sandbox masks as a whole (``sandbox_leaves._CREW_HIDDEN_LEAVES``) and
#: the agent's file gate refuses (``security._CREW_SECRET_LEAVES``), so neither
#: a file tool nor a spawned command can read it. Without the fence, a remote
#: dashboard bearer could instruct the agent to read the nonce and POST the
#: approval, collapsing the two authorities this split exists to keep apart.
#: NOT under ``trust/``: that directory stays sandbox read-write for the SEL
#: log. The gateway writes it directly (keystone readers never route through
#: is_sensitive_path), so arming is unaffected.
_PENDING_DIRNAME = "update-approval"
_PENDING_FILENAME = "pending-update-approval.json"

#: Serializes every read-validate-remove of the nonce file against arm's
#: atomic swap. Arm and approve run as concurrent executor threads in ONE
#: gateway process, so without this an approve that validated request A
#: could unlink a request B that arm swapped in between the read and the
#: unlink — accepting A while silently destroying B.
#: The approval/consumption write plane lives entirely in the gateway, so an
#: in-process lock closes it. One reader lives elsewhere: `kirocrew update
#: approve` calls read_pending_for_approve() from its own CLI process, outside
#: this lock. Reading never writes by default (clear_expired=False), so that caller
#: cannot write at all — the lock covers every writer that exists.
_PENDING_MUTEX = threading.RLock()


class StepUpError(Exception):
    """An arm/approve step failed; the message is operator-facing."""


@dataclass(frozen=True)
class PendingUpdate:
    """One armed update request, as persisted in the nonce file."""

    request_id: str
    nonce: str
    version: str
    channel: str
    created_at: float

    @property
    def expires_in(self) -> int:
        return max(0, int(self.created_at + PENDING_TTL_SECS - time.time()))

    @property
    def expired(self) -> bool:
        return self.expires_in <= 0


def pending_path() -> Path:
    return data_home() / _PENDING_DIRNAME / _PENDING_FILENAME


def _legacy_pending_path() -> Path:
    """Where builds before the move kept the request: swept by the gateway, never written.

    For one release :func:`read_pending_for_approve` still reads it, so a CLI upgraded
    before its gateway restarted can approve what that older gateway armed. Nothing
    is trusted from it: the gateway checks a nonce only against :func:`pending_path`.
    """
    return data_home() / "trust" / _PENDING_FILENAME


def _sweep_legacy() -> None:
    """Remove a request an older build left under ``trust/``; :func:`arm` only.

    Before arm writes, never after: ``trust/`` is sandbox read-write, so a link planted
    there may lead to the current spot, and removing what it leads to then is removing
    the request arm is about to replace anyway.
    """
    try:
        _legacy_pending_path().unlink(missing_ok=True)
    except OSError:
        pass


def arm(version: str, channel: str, *, source: str = "dashboard") -> PendingUpdate:
    """Record a pending update request; return it (nonce included, for the FILE).

    The caller serving the SPA must never forward the nonce — hand the SPA
    :func:`public_view` instead. Written atomically and owner-only from birth,
    so no readable moment exists, replacing any previous request: arming grants
    nothing by itself, so last-writer-wins needs no coordination.
    """
    pending = PendingUpdate(
        request_id=secrets.token_hex(8),
        nonce=secrets.token_hex(32),
        version=version,
        channel=channel,
        created_at=time.time(),
    )
    path = pending_path()
    make_owner_only_dir(path.parent)
    try:
        with _PENDING_MUTEX:
            _sweep_legacy()
            atomic_write(
                path, json.dumps({**asdict(pending), "source": source}), restrict_to_owner=True
            )
    except OSError as exc:
        raise StepUpError(f"could not record the pending update request: {exc}") from exc
    logger.info(
        "Armed update request %s (v%s, %s channel, from %s)",
        pending.request_id,
        version,
        channel,
        source,
    )
    return pending


def read_pending(*, clear_expired: bool = False) -> PendingUpdate | None:
    """The current armed request, or ``None`` when absent, expired or unreadable.

    Reading never writes by default. Removing an expired file on read is safe
    only from INSIDE the gateway process — under the module mutex, serialized
    against arm — so it is an explicit opt-in (``clear_expired=True``) for
    gateway callers, never a behavior another process inherits silently: an
    out-of-process unlink (the ``kirocrew update approve`` CLI) could delete
    a fresh request it never read. An expired file that lingers grants
    nothing — every reader checks expiry — and the next arm replaces it.
    Unreadable/malformed files also read as ``None`` —
    an approval must never be minted from a file this module cannot vouch for.
    """
    with _PENDING_MUTEX:
        pending = _parse(pending_path())
        if pending is None:
            return None
        if pending.expired:
            if clear_expired:
                # Still under the mutex: the file this removes is the expired
                # one just read, never a fresh request a concurrent arm
                # swapped in.
                clear_pending()
            return None
        return pending


def read_pending_for_approve() -> PendingUpdate | None:
    """:func:`read_pending` for ``kirocrew update approve``, and for one release the old spot.

    Never writes. The old spot is read only when the current one holds no live request,
    which is what a CLI already upgraded sees while its gateway still runs the
    older build that armed under ``trust/``.
    """
    pending = read_pending()
    if pending is not None:
        return pending
    legacy = _parse(_legacy_pending_path())
    return None if legacy is None or legacy.expired else legacy


def _parse(path: Path) -> PendingUpdate | None:
    """The request in *path*, expired or not; ``None`` when absent or unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        return PendingUpdate(
            request_id=str(raw["request_id"]),
            nonce=str(raw["nonce"]),
            version=str(raw["version"]),
            channel=str(raw["channel"]),
            created_at=float(raw["created_at"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def consume(nonce: str) -> PendingUpdate:
    """Validate *nonce* against the armed request and consume it (single-use).

    The comparison is constant-time. The read, the validation and the removal
    happen as ONE critical section under the module mutex, so a concurrent
    arm cannot swap a fresh request in between the read and the unlink — the
    request this removes is the request it validated. The file is removed
    BEFORE this returns, so a second approve with the same nonce fails
    whatever the first one went on to do — single-use means the apply gets at
    most one trigger.
    """
    with _PENDING_MUTEX:
        pending = read_pending(clear_expired=True)
        if pending is None:
            raise StepUpError(
                "no armed update request (it may have expired) — arm one from the "
                "dashboard's About panel first"
            )
        # Bytes, not ``str``: ``compare_digest`` raises ``TypeError`` on a str
        # holding a non-ASCII character, which would skip the caller's audited
        # StepUpError refusal. ``surrogatepass`` because a JSON body can carry
        # a lone surrogate, which a strict encode would refuse by raising.
        if not nonce or not hmac.compare_digest(
            pending.nonce.encode("utf-8", "surrogatepass"),
            nonce.encode("utf-8", "surrogatepass"),
        ):
            raise StepUpError("approval nonce does not match the armed request")
        _consume_pending_file()
        return pending


def _consume_pending_file() -> None:
    """Remove the nonce for a successful approval, failing closed on error.

    Called only from consume(), which already holds ``_PENDING_MUTEX`` around
    its whole read-validate-remove section — no re-acquisition here.
    """
    try:
        pending_path().unlink()
    except OSError as exc:
        raise StepUpError(f"could not consume the pending update request: {exc}") from exc


def clear_pending() -> None:
    with _PENDING_MUTEX:
        try:
            pending_path().unlink(missing_ok=True)
        except OSError:
            pass


def public_view(pending: PendingUpdate) -> dict[str, object]:
    """The SPA-safe projection: everything EXCEPT the nonce."""
    return {
        "armed": True,
        "request_id": pending.request_id,
        "version": pending.version,
        "channel": pending.channel,
        "expires_in": pending.expires_in,
        "approve_command": "kirocrew update approve",
    }


__all__ = [
    "PENDING_TTL_SECS",
    "PendingUpdate",
    "StepUpError",
    "arm",
    "clear_pending",
    "consume",
    "pending_path",
    "public_view",
    "read_pending",
    "read_pending_for_approve",
]
