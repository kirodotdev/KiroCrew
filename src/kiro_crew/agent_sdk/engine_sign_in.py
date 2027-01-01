"""What signs Kiro Crew's own engine in, and which account that is.

The one answer for every reader that asks "is the engine signed in" or "whose
model list, whose credits": the model picker's gate, the account key the model
list is recorded under, the credit reading, the sign-in status the dashboard and
``kirocrew kas`` print. A spawn settles its own process from its own environment
(``acp/harness/kas.py``) with the rules this reads, :func:`auth.bridge.vault_holds_identity`
and :func:`auth.bridge.api_key_sign_in_applies`.

The order is the spawn's: machine mode, the workload identity, a stored Kiro Crew
sign-in, ``KIRO_API_KEY`` under ``agent.kas_api_key_sign_in``, nothing. With
``agent.kas_api_key_first`` on, the key comes before the stored sign-in.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import secrets
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

#: The engine reads its own token file (``agent_sdk/kas_machine.py``).
MACHINE = "machine"
#: The Crew's own workload identity (``workload_identity.py``).
WORKLOAD = "workload"
#: A sign-in stored in Kiro Crew's vault, usable or lapsed.
LOGIN = "login"
#: ``KIRO_API_KEY``, handed to the engine under ``agent.kas_api_key_sign_in``.
API_KEY = "api_key"
#: Nothing signs the engine in.
NONE = "none"

#: Leads a key's account key, so it can never equal a vault fingerprint or a
#: machine or workload key.
API_KEY_IDENTITY_PREFIX = "api-key:"

#: Salts the digest in :func:`api_key_identity`. Made per process and kept only in
#: memory, so the digest says nothing about the key to anyone who reads it.
_PROCESS_SALT = secrets.token_bytes(32)
#: PBKDF2 rounds for that digest: a key-derivation function, as a credential's
#: digest should be, at a count that keeps a read on a dashboard poll near a
#: millisecond. The secret salt, not the count, is what makes a guess untestable.
_KEY_DIGEST_ROUNDS = 10_000

#: :func:`engine_sign_in`'s default: the sign-in a NEW chat would get.
CONFIGURED: Any = object()


class EngineSignIn(NamedTuple):
    """One read of what signs the engine in."""

    #: :data:`MACHINE`, :data:`WORKLOAD`, :data:`LOGIN`, :data:`API_KEY` or :data:`NONE`.
    kind: str
    #: The account key caches are kept under; ``""`` when there is none or it
    #: cannot be read. Never a credential.
    identity: str = ""
    #: A ``KIRO_API_KEY`` is set for Crew's own engine and a new chat does not use it.
    key_ignored: bool = False


def api_key_identity(key: str) -> str:
    """The account key for *key*, or ``""`` for a blank one.

    A derived digest under a salt this process made, so it is not the key, cannot
    be turned back into it, and means nothing in another process: a restart
    starts cold, as the in-memory caches it keys do.
    """
    key = key.strip()
    if not key:
        return ""
    digest = hashlib.pbkdf2_hmac(
        "sha256", key.encode("utf-8", "replace"), _PROCESS_SALT, _KEY_DIGEST_ROUNDS
    )
    return API_KEY_IDENTITY_PREFIX + digest.hex()


def engine_route_api_key() -> str:
    """The ``KIRO_API_KEY`` a new chat on Crew's own engine would find set, else ``""``.

    Read as a launch reads it (``config.loader.inject_kiro_cli_api_key``): this
    process's environment, then the data home's ``.env``. ``""`` with no key, when
    no session here runs on KAS (``crewmate_harness.kas_runs_here``: the main
    harness or a Bot, whose KAS spawn is handed the same key) or off the engine
    bundle route, and when it cannot be worked out. The value is for a caller that
    sends it to Kiro or digests it; never log it. Blocking; never raises.
    """
    try:
        from kiro_crew.agent_discovery import agents_dir_revision_scope
        from kiro_crew.agent_sdk import kas_bundle
        from kiro_crew.config.loader import (
            CRED_KIRO_API_KEY,
            KiroCrewConfig,
            inject_kiro_cli_api_key,
        )
        from kiro_crew.crewmate_harness import kas_runs_here

        key = str(inject_kiro_cli_api_key(dict(os.environ)).get(CRED_KIRO_API_KEY) or "").strip()
        if key and kas_bundle.kas_route().bundle:
            # One walk per folder for all the Bots whose worker spec is read.
            with agents_dir_revision_scope():
                if kas_runs_here(KiroCrewConfig.load()):
                    return key
    except Exception:  # noqa: BLE001 - unknown says nothing about a key
        pass
    return ""


def engine_sign_in(machine: object = CONFIGURED, *, warn: bool = True) -> EngineSignIn:
    """What signs Crew's own engine in, and the account key for it.

    With no *machine*, the answer is for a new chat: the configured machine mode,
    and the key when ``agent.kas_api_key_sign_in`` has the engine sign in with it.
    A running engine keeps the sign-in it was started with, so its harness passes
    the machine settings of its own launch (``None`` for Crew's own sign-in) and
    gets the stored sign-in's answer; a process started on the key is stamped
    from the key it was handed (``KasHarness.spawn_api_key_identity``).

    For machine mode, a workload identity and a stored sign-in, ``identity`` is
    the key the model catalog has always been kept under. Blocking (config, vault
    and ``.env`` reads); call off the loop. Never raises. ``warn=False`` is for a
    caller that asks on a timer.
    """
    from kiro_crew import workload_identity
    from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

    for_new_chat = machine is CONFIGURED
    if for_new_chat:
        machine = configured_machine_auth()
    if machine is not None:
        machine_key = getattr(machine, "catalog_identity", "")
        return EngineSignIn(MACHINE, machine_key if isinstance(machine_key, str) else "")
    # A set key the engine is started without: stated for a new chat only.
    key = engine_route_api_key() if for_new_chat else ""
    if workload_identity.active():
        return EngineSignIn(WORKLOAD, workload_identity.catalog_identity(), bool(key))
    # Deferred: kiro_crew.auth pulls the ``cryptography`` wheel, which must not
    # load on the session drivers' import path (see kiro_crew.acp.kas_host_auth).
    from kiro_crew.auth.bridge import (
        api_key_sign_in_applies,
        vault_holds_identity,
        vault_identity_fingerprint,
    )

    # The key first: ``api_key_sign_in_applies`` already holds the stored sign-in
    # back when ``agent.kas_api_key_first`` is off, so it is asked before the vault.
    if key and api_key_sign_in_applies(os.environ, warn=warn):
        return EngineSignIn(API_KEY, api_key_identity(key))
    fingerprint = vault_identity_fingerprint()
    if fingerprint:
        return EngineSignIn(LOGIN, fingerprint, bool(key))
    # A stored sign-in that is lapsed or cannot be read still owns the spawn.
    if for_new_chat and vault_holds_identity(warn=warn):
        return EngineSignIn(LOGIN, "", bool(key))
    return EngineSignIn(NONE, "", bool(key))


class LaunchSignIn(NamedTuple):
    """What an engine process started now would sign in with."""

    #: ``KIRO_API_KEY`` signs Crew's engine in (``api_key_sign_in_applies``).
    key_signs_in: bool
    #: The set key's :func:`api_key_identity`, or ``""`` with no key set.
    key: str
    #: Crew's vault holds a sign-in (``vault_holds_identity``; ``True`` if unreadable).
    stored: bool


def read_launch_sign_in() -> LaunchSignIn:
    """Read :class:`LaunchSignIn` with the spawn's own rules. Blocking; may raise.

    Raises :class:`OSError` when no key is found and the ``.env`` read cannot say
    there is none: an unreadable file must not read as a removed key.
    """
    from kiro_crew.auth.bridge import api_key_sign_in_applies, vault_holds_identity
    from kiro_crew.config.loader import (
        CRED_KIRO_API_KEY,
        inject_kiro_cli_api_key,
        read_env_file_credential,
    )

    key = inject_kiro_cli_api_key(dict(os.environ)).get(CRED_KIRO_API_KEY) or ""
    if not key:
        definitive: list[bool] = []
        read_env_file_credential(CRED_KIRO_API_KEY, definitive=definitive)
        if definitive != [True]:
            raise OSError("KIRO_API_KEY could not be read")
    return LaunchSignIn(
        api_key_sign_in_applies(dict(os.environ), warn=False),
        api_key_identity(key),
        vault_holds_identity(warn=False),
    )


async def launch_sign_in_off_loop() -> LaunchSignIn | None:
    """:func:`read_launch_sign_in` off the loop, or ``None`` when it cannot be read."""
    try:
        return await asyncio.to_thread(read_launch_sign_in)
    except Exception:  # noqa: BLE001 - unknown proves nothing about a running process
        logger.debug("Launch sign-in unreadable", exc_info=True)
        return None


def launch_signs_in_otherwise(runtime: Any, now: LaunchSignIn) -> bool:
    """Whether a process started *now* would sign in otherwise than *runtime*'s did.

    Crew's engine records its auth owner at launch (``_kas_host_auth``: the stored
    sign-in, else the key) and a digest of a key it was handed
    (``spawn_api_key_identity``). Any other process handed the key shows it in its
    spawn stamp, so a removed key is visible. Machine mode and a process started
    with its own ``KIRO_API_KEY`` overlay answer ``False``, and so does a missing
    record.
    """
    from kiro_crew.kiro_prerequisite import (
        _identity_components,
        overlay_sets_api_key,
        receives_kiro_cli_api_key,
        spawn_identity_of,
    )

    if getattr(runtime, "_kas_machine_auth", None) is not None or overlay_sets_api_key(runtime):
        return False
    if getattr(runtime, "_kas_engine_bundle", None) is not True:
        had_key = _identity_components(spawn_identity_of(runtime))[1]
        return bool(had_key) and not now.key and receives_kiro_cli_api_key(runtime)
    if runtime._kas_host_auth is now.key_signs_in:
        return True
    if runtime._kas_host_auth:
        # Signed out: its spawn stamp names a stored sign-in and none is stored now.
        return not now.stored and bool(_identity_components(spawn_identity_of(runtime))[2])
    # Empty unless its launch recorded the key it handed; empty proves nothing.
    handed = getattr(getattr(runtime, "_harness_resolved", None), "spawn_api_key_identity", "")
    return bool(handed) and handed != now.key
