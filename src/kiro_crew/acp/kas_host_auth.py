"""Crew as the KAS engine's auth owner: vault probe and callback answer.

The relay described in :mod:`kiro_crew.acp.kas_transport` has two auth owners.
This module is the runtime's seam to the one where Crew owns the credential:

- :func:`vault_holds_identity_off_loop` is
  :func:`kiro_crew.auth.bridge.vault_holds_identity` on a worker thread: whether
  Crew's own vault (:mod:`kiro_crew.auth.store`) stores an entry, usable or not. A
  plain read of the vault, no refresh and no network, that never raises -- a vault
  that cannot be read is reported as holding one (fail closed). It does not pick
  the auth owner: a bundle spawn is Crew-owned whatever the vault holds
  (:meth:`kiro_crew.acp.harness.kas.KasHarness.resolve_spawn`).
- :func:`api_key_sign_in_applies_off_loop` is the bundle route's one exception to
  Crew owning the credential: with ``agent.kas_api_key_sign_in`` on, an empty vault
  and ``KIRO_API_KEY`` set, that spawn is planned cli-owned and the engine signs in
  with the key itself.
- :func:`answer_get_access_token` renders the response for the engine's
  ``_kiro/auth/getAccessToken`` request from
  :class:`kiro_crew.auth.provider.KasAuthProvider` (resolve + refresh under the
  cross-process lock, refresh token withheld). Failures are mapped to a
  token-free category string the runtime can both log and return. On a
  workload-identity host it answers from the Crew's JWT-SVID
  (:mod:`kiro_crew.workload_identity`) and the vault is never read. For a bundle
  engine in a pod whose own vault is empty, it asks the pod's host
  (:mod:`kiro_crew.pod_host_sign_in`); a relay engine never does.

Both are thin over :mod:`kiro_crew.auth.bridge`, the auth module's own KAS seam;
this module exists so the ACP runtime has one import for "Crew-owned auth" and so
each half is testable without a live process.

Why the ``kiro_crew.auth`` imports below are deferred to call time: this module
is imported by :mod:`kiro_crew.acp.runtime`, which is on the gateway's boot path
and on the tool-approval hook's import chain. ``kiro_crew.auth`` pulls the
``cryptography`` native wheel (the vault is AES-GCM), and two gates forbid that on
those chains -- ``test_approval_chain_no_cryptography.py`` (a platform-mismatched
wheel must break WeCom media, not every tool approval) and
``test_kas_login_api.py::test_handlers_package_does_not_import_kas_at_boot`` (the
auth subsystem loads on first use, not at boot). A KAS spawn is that first use.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.auth.store import TokenStore

logger = logging.getLogger(__name__)

#: Delays before the second and third try of a refresh that failed in transit
#: (DNS, connect, a dropped or timed-out request) or that the issuer answered
#: with a 5xx or 429, as kiro-cli's SDK retries them. A refused grant, or any
#: other 4xx, is never retried: asking again gets the same answer.
REFRESH_RETRY_DELAYS_SECS: tuple[float, ...] = (0.5, 1.5)

#: No retry starts once this long has passed since the first try, so a
#: black-holed route (each try may take the full ``refresh.HTTP_TIMEOUT``) still
#: answers the engine instead of holding its callback open.
REFRESH_RETRY_WINDOW_SECS = 10.0

#: What the engine is told when the sign-in service failed and the login is kept.
SIGN_IN_UNAVAILABLE = (
    "refresh failed: the sign-in service is unavailable right now. "
    "Your login was kept, so try again in a few minutes."
)


def _is_network_refresh_error(exc: BaseException) -> bool:
    """The issuer was not reached, or its answer did not come back. aiohttp's DNS
    and connect errors are both ``ClientConnectionError``; ``ServerTimeoutError``
    is also a timeout."""
    import aiohttp  # deferred with the rest of the refresh stack (module docstring)

    return isinstance(exc, (aiohttp.ClientConnectionError, asyncio.TimeoutError))


def _is_transient_refresh_error(exc: BaseException) -> bool:
    """A failure that says nothing about the grant: a network failure, or an
    issuer answer of 5xx or 429."""
    from kiro_crew.auth.refresh import RefreshError, RefreshRejected

    if isinstance(exc, RefreshError) and not isinstance(exc, RefreshRejected):
        status = exc.status
        return status is not None and (status >= 500 or status == 429)
    return _is_network_refresh_error(exc)


def _refresh_failure_text(exc: BaseException) -> str:
    """The token-free text the engine gets for a refresh that failed.

    A transient failure, or a 4xx the issuer did not name as a refusal, leaves
    the login stored, and the text says so; the status is a number, never
    response bytes.
    """
    from kiro_crew.auth.refresh import RefreshError, RefreshRejected

    if _is_transient_refresh_error(exc):
        return SIGN_IN_UNAVAILABLE
    if isinstance(exc, RefreshError) and not isinstance(exc, RefreshRejected) and exc.status:
        return f"refresh failed: HTTP {exc.status}. Your login was kept."
    return "refresh failed"


async def _hold_outage(store: TokenStore, exc: BaseException, rejected_digest: str | None) -> None:
    """Keep a 5xx or 429 for a while once the callback's tries are spent.

    Not done where the issuer is asked (``refresh.ensure_fresh``): the callback's own
    second and third try would then be answered from memory. A sign-in that landed
    meanwhile is live, so it is not the token this failure is about.
    """
    from kiro_crew.auth.refresh import KEPT_FAILURE_HOLD_SECS, RefreshError, _hold_failure
    from kiro_crew.auth.store import TokenStoreError

    if not isinstance(exc, RefreshError) or exc.held or exc.status is None:
        return
    if not _is_transient_refresh_error(exc):
        return
    try:
        stored = await asyncio.to_thread(store.resolve)
    except TokenStoreError:
        return
    if stored is not None and (
        stored.is_expired() or token_digest(stored.access_token) == rejected_digest
    ):
        # As long as the issuer's Retry-After, when that is longer.
        hold = max(KEPT_FAILURE_HOLD_SECS, exc.retry_after or 0.0)
        _hold_failure(stored, exc.status, hold)


class HostAuthCallbackError(Exception):
    """The callback could not be answered. ``str(exc)`` is token-free by construction."""


def token_digest(access_token: str) -> str:
    """A one-way tag for an access token, so a runtime can tell which one it was
    served without holding the token itself."""
    return hashlib.sha256(access_token.encode("utf-8")).hexdigest()


async def vault_holds_identity_off_loop() -> bool:
    """:func:`kiro_crew.auth.bridge.vault_holds_identity` on a worker thread.

    The probe is blocking file IO with a never-raises contract (a vault that
    cannot be read reads as holding an entry, fail closed); this is the shape an
    async caller asks it in.
    """
    # Deferred: see the module docstring (boot-path and cryptography gates).
    from kiro_crew.auth.bridge import vault_holds_identity

    return await asyncio.to_thread(vault_holds_identity)


async def api_key_sign_in_applies_off_loop(environ: Mapping[str, str]) -> bool:
    """:func:`kiro_crew.auth.bridge.api_key_sign_in_applies` on a worker thread."""
    # Deferred: see the module docstring (boot-path and cryptography gates).
    from kiro_crew.auth.bridge import api_key_sign_in_applies

    return await asyncio.to_thread(api_key_sign_in_applies, environ)


async def api_key_waits_on_sign_out_off_loop(environ: Mapping[str, str]) -> bool:
    """:func:`kiro_crew.auth.bridge.api_key_waits_on_sign_out` on a worker thread."""
    # Deferred: see the module docstring (boot-path and cryptography gates).
    from kiro_crew.auth.bridge import api_key_waits_on_sign_out

    return await asyncio.to_thread(api_key_waits_on_sign_out, environ)


async def api_key_off_for_unread_config_off_loop(environ: Mapping[str, str]) -> bool:
    """:func:`kiro_crew.auth.bridge.api_key_off_for_unread_config` on a worker thread."""
    # Deferred: see the module docstring (boot-path and cryptography gates).
    from kiro_crew.auth.bridge import api_key_off_for_unread_config

    return await asyncio.to_thread(api_key_off_for_unread_config, environ)


class HostNotSignedIn(HostAuthCallbackError):
    """The vault that was asked holds nothing: only a sign-in fixes it."""


class HostSignInNotRenewed(HostAuthCallbackError):
    """The stored sign-in could not be renewed now; it was not refused.

    *organization_blocked*: that very renewal met the organization's own rule.
    """

    def __init__(self, message: str, *, organization_blocked: bool = False) -> None:
        super().__init__(message)
        self.organization_blocked = organization_blocked


async def answer_get_access_token(
    *, bundle: bool = False, rejected_digest: str | None = None
) -> dict:
    """Build the ``_kiro/auth/getAccessToken`` response from Crew's vault.

    Returns the covenant shape (``accessToken``, ``expiresAt``, optional
    ``profileArn`` / ``provider`` / ``authMethod``); the refresh token is never
    part of it. Raises :class:`HostAuthCallbackError` with a token-free message
    when no credential is stored or the refresh fails, so the runtime can return
    the same string to the engine as a JSON-RPC error.

    On a workload-identity host (:mod:`kiro_crew.workload_identity`) the answer is
    the Crew's JWT-SVID, and the vault is not read.

    *bundle* says the asking engine runs on the bundle route. Only then, in a pod
    given the host's socket (:mod:`kiro_crew.pod_host_sign_in`) whose own vault
    holds nothing, the host's Crew sign-in answers. A relay engine never asks the
    host, preview or not.

    *rejected_digest* is the :func:`token_digest` of a token the engine says Kiro
    refused (its ``forceRefresh``): see :func:`answer_from_vault`.
    """
    from kiro_crew import workload_identity

    if workload_identity.active():
        try:
            return await asyncio.to_thread(workload_identity.kas_access_token_answer)
        except workload_identity.WorkloadIdentityError as exc:
            # The message names the cause, never the token.
            logger.warning("KAS auth callback: workload identity: %s", exc)
            raise HostAuthCallbackError("workload identity unavailable") from exc
    from kiro_crew import pod_host_sign_in

    try:
        return await answer_from_vault(rejected_digest=rejected_digest)
    except HostNotSignedIn:
        if not (bundle and pod_host_sign_in.active()):
            raise
    try:
        return await asyncio.to_thread(pod_host_sign_in.fetch_answer)
    except pod_host_sign_in.HostOrganizationBlocked as exc:
        raise HostSignInNotRenewed(str(exc), organization_blocked=True) from exc
    except pod_host_sign_in.HostSignInError as exc:
        logger.warning("KAS auth callback: host sign-in: %s", exc)
        raise HostAuthCallbackError(str(exc)) from exc


async def answer_from_vault(*, rejected_digest: str | None = None) -> dict:
    """:func:`answer_get_access_token` from this data home's vault alone.

    No workload identity, no environment API key and no host: what the vault
    holds, refreshed under its lock, :class:`HostNotSignedIn` when it holds
    nothing, or :class:`HostSignInNotRenewed` when the renewal failed without a
    refusal. The host answers a pod with this.

    *rejected_digest*: while the vault still holds the token with that digest,
    it is renewed before its expiry (``rejected_access_token``, under the refresh
    lock); a token a peer already replaced is served as it is, so many runtimes
    refused at once make one refresh.
    """
    # Deferred: see the module docstring (boot-path and cryptography gates).
    from kiro_crew.auth.bridge import default_token_store, handle_get_access_token
    from kiro_crew.auth.provider import (
        KasAuthProvider,
        NotAuthenticated,
        renewal_may_work_later,
    )
    from kiro_crew.auth.refresh import RefreshBlockedByOrganization
    from kiro_crew.auth.store import TokenStoreError

    try:
        # Vault only: an ambient KIRO_API_KEY in the gateway's environment must not
        # stand in for an identity the operator signed out of (and the engine would
        # send it with the wrong token type anyway -- it is not an OIDC bearer).
        store = default_token_store()
        provider = KasAuthProvider(store, allow_env_api_key=False)
        started = time.monotonic()
        for delay in (*REFRESH_RETRY_DELAYS_SECS, None):
            try:
                rejected = None
                if rejected_digest is not None:
                    stored = await asyncio.to_thread(store.resolve)
                    if stored is not None and token_digest(stored.access_token) == rejected_digest:
                        rejected = stored.access_token
                return await handle_get_access_token(provider, rejected_access_token=rejected)
            except Exception as exc:  # noqa: BLE001 - only transient failures retry
                # The issuer's own wait, when it named one: a retry sooner is refused
                # again, and one that does not fit the window is not started.
                retry_after = getattr(exc, "retry_after", None)
                if delay is not None and retry_after is not None:
                    delay = max(delay, retry_after)
                if (
                    delay is None
                    or not _is_transient_refresh_error(exc)
                    # From memory: another try gets the same answer.
                    or getattr(exc, "held", False)
                    # The next try must START inside the window, after the backoff.
                    or time.monotonic() - started + delay >= REFRESH_RETRY_WINDOW_SECS
                ):
                    await _hold_outage(store, exc, rejected_digest)
                    raise
                # Type only: see the last handler below.
                logger.info(
                    "KAS auth callback: refresh failed (%s); retrying in %.1fs",
                    type(exc).__name__,
                    delay,
                )
                await asyncio.sleep(delay)
        raise AssertionError("unreachable: the last try raises or returns")
    except NotAuthenticated as exc:
        # The engine renders this string in its sign-in prompt; keep it short.
        raise HostNotSignedIn("not signed in to Kiro Crew") from exc
    except TokenStoreError as exc:
        # Detail (a path, never a secret) stays in the local log; the engine gets
        # only the category.
        logger.warning("KAS auth callback: sign-in vault error: %s", exc)
        raise HostAuthCallbackError("sign-in vault error") from exc
    except Exception as exc:  # noqa: BLE001
        # An unexpected exception's message could carry response bytes from a
        # refresh endpoint; expose only its type, and only in the local log.
        logger.warning(
            "KAS auth callback: refresh failed (%s, status %s)",
            type(exc).__name__,
            getattr(exc, "status", None),
        )
        if renewal_may_work_later(exc):
            raise HostSignInNotRenewed(
                _refresh_failure_text(exc),
                organization_blocked=isinstance(exc, RefreshBlockedByOrganization),
            ) from exc
        raise HostAuthCallbackError(_refresh_failure_text(exc)) from exc


async def sign_in_refused(served_digest: str | None, *, bundle: bool = False) -> bool:
    """Whether Crew's sign-in is refused, renewing a token the engine may hold.

    Asked when a KAS host on the Crew-owned route fail-closed its governance
    read. The engine caches the token it was served until that token's own
    expiry and never asks again when Kiro refuses it, and the callback serves
    the vault's token for as long as the vault thinks it is live, so a token
    Kiro refuses early reaches every new runtime until it expires. When the
    vault still holds the token this runtime was served (*served_digest*, from
    :func:`token_digest`), it is renewed now (``rejected_access_token``), so
    the retried start draws a new one; a peer that already renewed it makes
    this a plain read. Under the refresh lock, so many runtimes asking at once
    make one refresh.

    True only on proof that a new sign-in is needed: nothing stored, the issuer
    refused the renewal, or the renewal cannot be attempted and the token is
    already past its margin. A network failure, or any other error, is False:
    that start keeps its retryable error. So is a workload-identity host: no
    person sign-in can fix it, and the vault is never renewed there.

    *bundle* as in :func:`answer_get_access_token`: a bundle engine in a pod that
    borrows the host's sign-in asks the host, which answers with
    :func:`vault_sign_in_refused` on its own vault.
    """
    from kiro_crew import workload_identity

    if workload_identity.active():
        return False
    return await vault_sign_in_refused(served_digest, bundle=bundle)


async def vault_sign_in_refused(served_digest: str | None, *, bundle: bool = False) -> bool:
    """:func:`sign_in_refused` for this data home's vault, never a workload identity.

    With nothing stored, a bundle engine in a pod given the host's socket asks the
    host (:func:`kiro_crew.pod_host_sign_in.ask_refused`) instead of answering
    "sign in"; the host calls this with *bundle* left False.

    Raises :class:`HostSignInNotRenewed` when this very renewal, the host's included,
    met the organization's own rule: the sign-in is good, and no retry helps for now.
    """
    # Deferred: see the module docstring (boot-path and cryptography gates).
    from kiro_crew import pod_host_sign_in
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.provider import KasAuthProvider, NotAuthenticated
    from kiro_crew.auth.refresh import (
        RefreshBlocked,
        RefreshBlockedByOrganization,
        RefreshRejected,
    )

    store = default_token_store()
    try:
        stored = await asyncio.to_thread(store.resolve)
        if stored is None:
            if bundle and pod_host_sign_in.active():
                return await asyncio.to_thread(pod_host_sign_in.ask_refused, served_digest)
            return True
        served = served_digest is not None and token_digest(stored.access_token) == served_digest
        provider = KasAuthProvider(store, allow_env_api_key=False)
        try:
            await provider.current(rejected_access_token=stored.access_token if served else None)
        except RefreshBlocked:
            # Checked locally, no issuer asked: it says nothing about whether Kiro
            # took the token. A sign-in is needed only once the token itself is
            # past its margin; a live one keeps the retryable error.
            return stored.is_expired()
    except (NotAuthenticated, RefreshRejected):
        return True
    except (RefreshBlockedByOrganization, pod_host_sign_in.HostOrganizationBlocked) as exc:
        raise HostSignInNotRenewed(
            "blocked by the organization", organization_blocked=True
        ) from exc
    except Exception as exc:  # noqa: BLE001
        # Type only, as in answer_get_access_token.
        logger.warning("KAS sign-in check: renewal failed (%s)", type(exc).__name__)
        return False
    return False
