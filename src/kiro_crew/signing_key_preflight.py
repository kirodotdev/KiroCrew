"""The check a gateway start makes of its dashboard signing key before it serves anybody.

:func:`refuse_unusable_signing_key` ends the start on a truncated ``token_signing.key`` and on
a data home that gives no answer. It has the key loaded by the time it returns. Its own
module, because a staged start asks before most of the gateway is loaded
(``dashboard/first_stage.py``).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading

from kiro_crew.dashboard import token_secret

# The gateway's logger, by name: the refusal is one of its boot lines.
logger = logging.getLogger("kiro_crew.slack.gateway")

# Restart step named by the boot refusal. Deliberately static: probing for the
# installed service would stat HOME, which may be a hung network mount.
BOOT_RESTART_HINT = "kirocrew restart"


# Boot deadline for the signing-key preflight. Its lstat and key load normally
# take milliseconds (the loader's own retry budget is well under a second), so a
# preflight still running at this point is stuck on the filesystem.
TIMEOUT_SECS = 30.0


async def refuse_unusable_signing_key() -> None:
    """End the start with ``SystemExit(1)`` when the key cannot be used (see
    :func:`signing_key_preflight`).

    Off the loop, since its file I/O would hold the loop on a stalled data home, and
    bounded: a key on a disconnected mount must refuse the boot, not stall it.
    """
    try:
        await _run_bounded()
    except (TimeoutError, asyncio.TimeoutError) as exc:
        logger.critical(
            "Signing key preflight failed — refusing to start: it did not finish "
            "within %.0fs (unresponsive data home?)",
            TIMEOUT_SECS,
        )
        print(
            f"❌ The signing key preflight did not finish within "
            f"{TIMEOUT_SECS:.0f}s. Check that the data "
            f"home is reachable, then restart: {BOOT_RESTART_HINT}",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    except RuntimeError as exc:
        # No worker thread at boot (executor exhaustion/shutdown). Running
        # the preflight inline would put its lstat and key load on the event
        # loop, so a stalled data home would wedge boot instead of refusing
        # it. Exit loud, the way the persistence preflight in the CLI does.
        logger.critical(
            "Signing key preflight failed — refusing to start: cannot run it off the "
            "event loop: %s",
            exc,
        )
        print(f"❌ Cannot run the signing key preflight: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


async def _run_bounded(timeout: float | None = None) -> None:
    """Run :func:`signing_key_preflight` off the loop, with a deadline.

    A daemon thread rather than ``asyncio.to_thread``: a default-executor worker
    stuck in a filesystem call is joined at interpreter exit, so the timeout's
    ``SystemExit`` would itself hang. A daemon thread is abandoned at exit, which
    is what lets the boot fail closed when the data home stops answering.

    Raises whatever the preflight raised (its ``SystemExit`` refusal included),
    ``TimeoutError`` at the deadline, and ``RuntimeError`` when no thread can be
    started.
    """
    loop = asyncio.get_running_loop()
    outcome: asyncio.Future[BaseException | None] = loop.create_future()

    def _settle(exc: BaseException | None) -> None:
        if not outcome.done():
            outcome.set_result(exc)

    def _worker() -> None:
        result: BaseException | None = None
        try:
            signing_key_preflight()
        except BaseException as exc:  # noqa: BLE001 - re-raised on the loop
            result = exc
        try:
            loop.call_soon_threadsafe(_settle, result)
        except RuntimeError:
            pass  # the loop already closed: the boot gave up on this thread

    threading.Thread(target=_worker, name="kc-signing-key-preflight", daemon=True).start()
    exc = await asyncio.wait_for(outcome, TIMEOUT_SECS if timeout is None else timeout)
    if exc is not None:
        raise exc


def signing_key_preflight() -> None:
    """Refuse to boot on a truncated dashboard signing key.

    A ``token_signing.key`` shorter than 32 bytes is never accepted as a key. The
    loader's fallback for it is a random in-memory secret, so the gateway would come
    up, every dashboard browser would be asked for a fresh login token, every
    HMAC-certified tag grant would be quarantined, and the same would happen again
    on the next restart, with one WARNING line and nothing else saying why. The file
    is deliberately NOT repaired here: an in-place heal races an operator's restore,
    a sibling gateway and the sandbox, and each guard against one of those opens a
    seam for the next, while the operator holding the file is the one actor who can
    move it safely. So this fails loud, early and
    with the manual repair steps, the way the persistence preflight does.

    Absent (first boot), non-regular (``other``) and sandbox-masked keys pass
    through: the first is normal and the loader publishes a key; the others are
    reported by ``doctor`` and by the loader's own WARNING.

    Two looks, and the load is the one that counts. The ``lstat`` probe supplies the path
    and a first shape verdict, which decides only whether the load runs. It can be stale in
    either direction: an in-place rewrite that begins after it and stays short through the
    loader's retry budget would still reach the ephemeral fallback, and a short answer can
    be a sibling gateway's momentary empty file from the in-place creator on a link-less
    home, which the loader waits out and then reads. So every ok, absent, short or
    unstatable key is LOADED here, through the memoized getter the dashboard signs with. A
    load that fell back on a truncated file refuses with the manual repair steps. A load
    that fell back for any other reason (a key this process cannot read or stat) boots on
    the loader's WARNING and is reported by ``doctor``, unless the probe already saw a short
    key, which still refuses: the loader treats a Windows sharing violation as transient,
    and a lock held past its retry budget must not leave the gateway unable to start. The
    probe decides alone when an earlier caller already memoized the secret.
    Blocking filesystem I/O: call it off the event loop.
    """
    # A key that is whole, or not there yet, and loads as a persisted one is healthy in a
    # sandbox too. Only another answer needs the sandbox module, which a start loads later.
    state, key_path = token_secret.signing_key_health()
    loaded = token_secret.load_boot_secret() if state in ("ok", "absent") else ""
    if loaded == "loaded":
        return
    # The single confinement probe (sandbox.agent_confinement_evidence) reads the
    # kirocrew-agents.slice cgroup on Linux, so a masked key inside the sandbox is
    # not read as truncated here. Local import: cli.main() has popped the launcher
    # marker by now, and token_secret keeps kiro_crew.sandbox off its import chain,
    # so the caller supplies the verdict.
    #
    # Two bits, so a FOREIGN macOS Seatbelt sandbox (one Kiro Crew did not create,
    # which can leave the real key readable) does not skip the truncated-key
    # refusal: masked requires the open to be refused ONLY when the sole signal is
    # the Seatbelt verdict (agent_confinement_is_kirocrew_own() is false). Inside
    # Kiro Crew's own sandbox the key is masked regardless of readability — the
    # Linux mask falls back to a readable empty stand-in when its tmpfs mount fails.
    from kiro_crew.sandbox import (
        agent_confinement_evidence,
        agent_confinement_is_kirocrew_own,
    )

    confined = agent_confinement_evidence() is not None
    state, key_path = token_secret.signing_key_health(
        confined=confined,
        require_denied_open=confined and not agent_confinement_is_kirocrew_own(),
    )
    if state in ("ok", "absent", "short", "unstatable"):
        loaded = loaded or token_secret.load_boot_secret()
        if loaded in ("loaded", "short"):
            state = loaded
    if state != "short":
        return
    # The literal hint, not restart_command_hint(): that helper stats the
    # per-user unit file under HOME, which can block without bound on a
    # disconnected network mount, and the boot must refuse rather than hang.
    steps = token_secret.signing_key_remedy(key_path, BOOT_RESTART_HINT)
    logger.critical(
        "Signing key preflight failed — refusing to start: %s is shorter than 32 "
        "bytes, so every restart would sign with an ephemeral secret and log every "
        "dashboard session out. Repair it by hand: %s",
        key_path,
        " ".join(steps),
    )
    print(
        f"❌ Truncated token signing key at {key_path}. Repair it by hand:",
        *(f"   {step}" for step in steps),
        sep="\n",
        file=sys.stderr,
    )
    raise SystemExit(1)
