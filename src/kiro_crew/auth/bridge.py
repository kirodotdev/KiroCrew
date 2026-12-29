"""KAS integration seam.

Where the auth module meets the embedded KAS engine. KAS consumes auth one of two ways
(see docs/system-specs/modules/kas-auth.md); this module exposes both against a single
``KasAuthProvider``:

- ``handle_get_access_token(...)`` — answers the ``_kiro/auth/getAccessToken``
  acp-callback KAS raises when it is driven over ACP.
- ``as_iauthprovider(...)`` — a dict of async callables shaped like KAS's
  ``IAuthProvider`` (getToken / getProfileArn / isAuthenticated / readToken /
  resolveRequestCredential), for the in-process library injection path
  (``KiroAgentOptions.authProvider``).

The acp-callback half is live: :mod:`kiro_crew.acp.kas_host_auth` calls
``handle_get_access_token`` when the KAS relay is spawned with Crew as auth owner.
The library-injection half has no consumer in this tree yet; it is kept real and
tested so an embedded-KAS host later is a call, not a rewrite.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from kiro_crew.auth.provider import KasAuthProvider
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import recorded_start_url
from kiro_crew.config.paths import data_home
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: The superseded-default row that un-materializes an earlier release's written ``false``.
_SIGN_IN_KEY = "agent.kas_api_key_sign_in"


def default_token_store() -> TokenStore:
    """The gateway's own vault: one machine-global store under the data home."""
    return TokenStore(data_home())


def _usable(token: KasToken) -> bool:
    """Can this stored identity still produce an access token without a sign-in?

    :meth:`KasToken.is_usable` -- the predicate shared with ``kirocrew doctor``
    and the dashboard's sign-in card. Kept as a module function so the callers
    below read the same way they always did. What it cannot know without a
    network call is whether the refresh token is still accepted by the issuer; a
    rejected one surfaces as a failed callback (the engine's sign-in prompt), is
    recorded by the refresher (:meth:`TokenStore.refresh_rejected`), and shows in
    both ``kirocrew doctor`` and the sign-in card so it can be diagnosed before
    the first spawn. It deliberately does NOT feed this predicate: a lapsed Crew
    identity is told to the user, never silently swapped for kiro-cli's login.
    """
    return token.is_usable()


def vault_holds_identity(*, warn: bool = True) -> bool:
    """True when Crew's own vault is the sign-in: it stores an entry, usable or not.

    Reported by ``kirocrew doctor`` and asked by the engine sign-in answer and the
    dashboard's usage poll. Answered by the shared sign-in resolver's vault half
    (:func:`kiro_crew.lts_sign_in.vault_selection`), so it picks the source the LTS
    checks pick: a vault entry means the vault and only the vault; an empty vault
    is ``False``. Neither answer hands a KAS spawn to kiro-cli's sign-in: the engine
    is Crew-owned either way, and with an empty vault its first token callback
    reports "sign in" (only ``KIRO_API_KEY`` under ``agent.kas_api_key_sign_in``
    makes that spawn sign in by itself). A lapsed entry, or a vault that cannot be
    read, is still ``True`` (fail closed): its first token callback reports "not
    signed in". A workload-identity host (:mod:`kiro_crew.workload_identity`) is
    ``True`` without a read. A plain store read -- no refresh, no network -- that
    never raises.
    Blocking file IO -- call off the loop.

    ``warn=False`` logs those diagnostics at DEBUG instead of WARNING, for a
    caller that asks on a timer (the usage poll) where a spawn-time diagnostic
    would repeat on every tick. It also skips the resolver's two-accounts warning,
    the only part that reads kiro-cli's store, so the verdicts differ only when that
    read fails with an unexpected error beside a vault entry: ``False`` with
    ``warn=True``, ``True`` without.
    """
    log = logger.warning if warn else logger.debug
    from kiro_crew import workload_identity

    if workload_identity.active():
        # The Crew signs in with its own workload identity, so the spawn is
        # Crew-owned and the vault is not read. A bad setting fails the first
        # token callback, never a quiet switch to kiro-cli's account.
        return True
    # The shared sign-in resolver decides, under the oss policy: a vault entry is the
    # sign-in, lapsed or not, and kiro-cli's only when the vault holds none. The two
    # are never mixed: a lapsed or unreadable vault keeps the spawn Crew-owned, where
    # its first token callback fails as "not signed in" instead of quietly running
    # as kiro-cli's account.
    from kiro_crew import lts_sign_in as sign_in

    try:
        chosen = sign_in.vault_selection(warn=warn)
    except sign_in.SignInError as exc:
        if exc.source is sign_in.Source.VAULT:
            log("Crew sign-in vault unusable; KAS spawns Crew-owned: %s", exc)
            return True
        return False
    except Exception as exc:  # noqa: BLE001 - a vault probe must never fail a spawn
        log("Crew sign-in probe failed (%s); KAS spawns cli-owned", type(exc).__name__)
        return False
    if chosen is None:
        return False
    if chosen.problem is not None:
        log("%s", chosen.problem)
    return True


def api_key_sign_in_applies(environ: Mapping[str, str], *, warn: bool = True) -> bool:
    """True when a spawn of Crew's own engine bundle signs in with ``KIRO_API_KEY``.

    All four must hold: ``agent.kas_api_key_sign_in`` is on as it applies
    (:func:`api_key_sign_in_setting`: on unless the owner turned it off), KAS machine mode is off (``kas_machine.configured_machine_auth``; it
    wins, as the spawn strips the key there), the vault holds no identity
    (:func:`vault_holds_identity`; a stored sign-in wins, as in
    :class:`KasAuthProvider`) or ``agent.kas_api_key_first`` puts the key ahead of
    it (never on a workload-identity host), and the key is set in *environ* or the
    data home's ``.env`` -- where ``config.loader.inject_kiro_cli_api_key`` reads it
    at launch.
    The bundle route then plans the process cli-owned, so the key is handed to the
    engine and the identity sweep counts it. Also read by ``kirocrew doctor``.
    Blocking file IO -- call off the loop. Never raises: a failed read is ``False``,
    which keeps the vault-only spawn. ``warn=False`` is for a caller that asks on a
    timer (the dashboard's status poll), as in :func:`vault_holds_identity`.
    """
    try:
        if not _api_key_sign_in_offered(environ):
            return False
        return _api_key_first() or not vault_holds_identity(warn=warn)
    except Exception as exc:  # noqa: BLE001 - this probe must never fail a spawn
        logger.warning("KAS key sign-in check failed (%s)", type(exc).__name__)
        return False


def api_key_waits_on_sign_out(environ: Mapping[str, str], *, warn: bool = True) -> bool:
    """True when ``KIRO_API_KEY`` would sign the engine in, but a stored sign-in wins.

    The other half of :func:`api_key_sign_in_applies`: the same setting, machine
    mode and key, with a sign-in stored in the vault, usable or lapsed, and
    ``agent.kas_api_key_first`` off. The spawn
    is then Crew-owned and the key is not handed over until that sign-in is
    removed (``kirocrew kas logout``), so a sign-in message for that engine names
    the sign-out. False on a workload-identity host, where no sign-out lets the
    key in. Blocking file IO -- call off the loop. Never raises: a failed read is
    ``False``, which adds nothing to a message.
    """
    try:
        from kiro_crew import workload_identity

        return (
            _api_key_sign_in_offered(environ)
            and not workload_identity.active()
            and not _api_key_first()
            and vault_holds_identity(warn=warn)
        )
    except Exception as exc:  # noqa: BLE001 - this probe must never fail a spawn
        logger.warning("KAS key sign-in check failed (%s)", type(exc).__name__)
        return False


def api_key_off_for_unread_config(environ: Mapping[str, str]) -> bool:
    """True when ``KIRO_API_KEY`` would sign the engine in, but the config is unreadable.

    :func:`api_key_sign_in_setting` answers off for a config that was not read whole,
    because the lost part may hold the owner's ``false``. With nothing in the vault the
    spawn is then signed out, and a sign-in message for it names the settings file, not
    only the sign-in. Blocking file IO -- call off the loop. Never raises.
    """
    try:
        from kiro_crew.agent_sdk.kas_bundle import kiro_cli_api_key_set
        from kiro_crew.agent_sdk.kas_machine import configured_machine_auth
        from kiro_crew.config.loader import KiroCrewConfig

        return (
            kiro_cli_api_key_set(environ)
            and configured_machine_auth() is None
            and not _read_whole(KiroCrewConfig.load())
            and not vault_holds_identity(warn=False)
        )
    except Exception as exc:  # noqa: BLE001 - this probe must never fail a spawn
        logger.warning("KAS key sign-in check failed (%s)", type(exc).__name__)
        return False


def container_api_key_verdict(environ: Mapping[str, str]) -> str:
    """The container entrypoint's three answers about ``KIRO_API_KEY``, as words.

    ``key``/``nokey``: the key is set in *environ* or the data home's ``.env``,
    read by the credential parser the gateway uses. ``on``/``off``/``pending``:
    ``agent.kas_api_key_sign_in`` as the load merges it (``config.local.json``
    over ``config.json``) and reads it (a real bool, else off); with the key set
    in neither file, as :func:`api_key_sign_in_setting` answers it (on). On holds
    only for a config that reads whole. ``pending``: ``config.json`` holds the
    ``false`` that the next load removes as a superseded default; it reads on once
    that write lands, and stays off where it cannot (a ``config.json`` mounted on its
    own or read-only). ``local``/``base``/``none``/``overlay-invalid``/``unreadable``:
    which file sets that key, so a note names the write that changes the effective
    value (``kirocrew config set --local`` for the overlay; ``overlay-invalid`` when
    ``config.local.json`` replaces the ``agent`` section with a value that is not an
    object, which must be fixed there; ``unreadable`` when a config file or the
    ``agent`` section cannot be read, so the gateway reads the switch off).
    ``docker/entrypoint.sh`` reads these instead of grepping files. It says nothing
    about which credential a chat uses: a stored sign-in can come before the key
    (:func:`api_key_sign_in_applies`), and that answer needs the full load and the
    vault. Read-only: no full configuration load, which can rewrite ``config.json``
    and the entrypoint never writes an existing one. Blocking file IO. Raises when
    the ``.env`` cannot be read, so the entrypoint says so rather than guessing.
    """
    from kiro_crew.config.fields import _safe_bool
    from kiro_crew.config.loader import CRED_KIRO_API_KEY, read_env_file_credential
    from kiro_crew.config.loader_credentials import env_path
    from kiro_crew.config.loader_locations import (
        config_local_path,
        config_path,
        read_merged_config_files,
    )

    key = bool((environ.get(CRED_KIRO_API_KEY) or "").strip())
    if not key:
        # The shared reader answers "" for an unreadable file too; only a
        # definitive read proves the key is absent.
        definitive: list[bool] = []
        key = bool(read_env_file_credential(CRED_KIRO_API_KEY, definitive=definitive))
        if not key and definitive != [True]:
            raise OSError(f"cannot read {env_path()}")
    base, local = config_path(), config_local_path()
    # Whole documents merged first, as the load merges them: an overlay that
    # replaces the section (``"agent": null``) leaves no switch, so it reads off.
    merged = read_merged_config_files(base, local)
    # No ``agent`` section at all leaves the switch unset, as an empty one does.
    agent = merged.get("agent") if "agent" in merged else {}
    if not isinstance(agent, dict):
        # A non-object section in the overlay replaces the whole one: a write to
        # config.json cannot turn the switch on, so name the overlay as its owner.
        overlay = read_merged_config_files(local)
        owner = "overlay-invalid" if "agent" in overlay else "none"
        return f"{'key' if key else 'nokey'} off {owner}"
    on = _safe_bool(agent.get("kas_api_key_sign_in"), False)
    owner = "none"
    for name, path in (("local", local), ("base", base)):
        section = read_merged_config_files(path).get("agent")
        if isinstance(section, dict) and "kas_api_key_sign_in" in section:
            owner = name
            break
    adopting = owner == "base" and _base_false_is_adopted(read_merged_config_files(base))
    words = "key" if key else "nokey"
    # Every answer holds only for a config the gateway reads whole: a read that
    # lost a file or the agent section may have lost the owner's value, so a
    # note names that repair before any write to the switch.
    whole, writes = _config_read_state()
    if not whole:
        return f"{words} off unreadable"
    if adopting:
        # The next load removes this false (an earlier release wrote it on its
        # own), but only once its write lands: a load that degrades a section
        # writes nothing, so the false stays and reads off.
        return f"{words} {'pending' if writes else 'off'} base"
    # Unset reads as the gateway reads it: on.
    return f"{words} {'on' if on or owner == 'none' else 'off'} {owner}"


def _base_false_is_adopted(base_doc: dict) -> bool:
    """Whether the next load removes ``config.json``'s ``agent.kas_api_key_sign_in``.

    True for the ``false`` an earlier release wrote on its own, which
    ``config.superseded_defaults`` un-materializes once (an ``auto_adopt`` row).
    Reads only, the adoption ledger included. Never raises: a failed read is False,
    which keeps the stored value.
    """
    from kiro_crew.config.superseded_defaults import auto_adoptable

    try:
        return any(entry.dotted_key == _SIGN_IN_KEY for entry in auto_adoptable(base_doc))
    except Exception:  # noqa: BLE001 - an unread ledger keeps the stored false
        logger.debug("could not read the superseded-default ledger", exc_info=True)
        return False


def _api_key_first() -> bool:
    """``agent.kas_api_key_first``: the key comes before a stored sign-in.

    Never on a workload-identity host, whose own identity always signs the Crew
    in. A config that cannot be read answers False, the order before the setting.
    """
    from kiro_crew import workload_identity
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        return bool(KiroCrewConfig.load().agent.kas_api_key_first) and not (
            workload_identity.active()
        )
    except Exception:  # noqa: BLE001 - an unread setting keeps the stored sign-in first
        return False


def _api_key_sign_in_offered(environ: Mapping[str, str]) -> bool:
    """KAS machine mode is off, the key is set and :func:`api_key_sign_in_setting`
    is on: what :func:`api_key_sign_in_applies` and :func:`api_key_waits_on_sign_out`
    share. The setting is read last, so a host with no key never loads the config
    for it."""
    from kiro_crew.agent_sdk.kas_bundle import kiro_cli_api_key_set
    from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

    return (
        configured_machine_auth() is None
        and kiro_cli_api_key_set(environ)
        and api_key_sign_in_setting()
    )


def api_key_sign_in_setting() -> bool:
    """``agent.kas_api_key_sign_in`` as it applies: on unless the owner turned it off.

    The loaded value. Unset is on, the default. A ``false`` saved in ``config.json``
    or the ``config.local.json`` overlay keeps the key off; "Stop using key" and
    "Remove key" on Settings > Kiro account write it. A ``false`` a 0.17.0-rc.3 or older
    release wrote into ``config.json`` on its own is removed once by the load, as a
    superseded default (``config.superseded_defaults``; the ``docs/decisions/`` entry
    ``a-kiro-api-key-signs-kiro-crew-in-on-every-install-unless-the-owner-turned-it-off``).
    A config that is unreadable,
    read degraded, or holds a file that reads as absent (a link whose target is gone)
    answers off: a document that cannot be read may hold the owner's ``false``. Every reader of the key sign-in goes through here. Blocking file IO;
    raises what the load raises.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    config = KiroCrewConfig.load()
    return bool(config.agent.kas_api_key_sign_in) and _read_whole(config)


def _read_whole(config: Any) -> bool:
    """Whether *config* was read whole: no file unreadable, none present but read as
    absent (``_config_layer_unread``: a link whose target is gone), no ``agent``
    section degraded.

    A config read otherwise may hold the owner's ``false`` that the read lost, so
    ``agent.kas_api_key_sign_in`` does not take its default (on) there.
    """
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

    # This read's own discards: the process-wide record keeps a whole-config error
    # after the file is repaired.
    degraded = getattr(config, "_read_degraded_sections", None)
    if degraded is None:
        degraded = getattr(config, "degraded_sections", None) or ()
    return not (
        getattr(config, "_base_unreadable", False)
        or getattr(config, "_overlay_unreadable", False)
        or getattr(config, "_config_layer_unread", False) is True
        or "agent" in degraded
        or DEGRADED_WHOLE_CONFIG in degraded
    )


def _config_read_state() -> tuple[bool, bool]:
    """How the gateway's load reads the config, with no config write.

    ``(whole, writes)``: whether the config reads whole (:func:`_read_whole`, so an
    unset ``agent.kas_api_key_sign_in`` reads on, as :func:`api_key_sign_in_setting`
    answers it), and whether the load then writes the superseded-default adoptions
    it finds (``loader_pipeline.persist_write_back`` writes nothing for a load that
    degrades a section, any section). Built without the load's write-back
    (``read_config_document`` then ``build_config``), for the container entrypoint,
    which never rewrites ``config.json``. Blocking; never raises: a config that
    cannot be built reads ``(False, False)``.
    """
    from kiro_crew.config.loader_pipeline import build_config, read_config_document

    try:
        config = build_config(read_config_document())
    except Exception:  # noqa: BLE001 - an unbuilt config keeps the switch off
        logger.debug("could not build the config for the key sign-in default", exc_info=True)
        return False, False
    whole = _read_whole(config)
    return whole, whole and not config.degraded_sections


#: The stored-identity fields that name WHICH account the vault is signed in as.
#: An allowlist, mirroring :func:`kiro_crew.kiro_prerequisite.identity_fingerprint`
#: for kiro-cli's store: rotating and secret fields (access token, refresh token,
#: expiry, client secret) are excluded so a refresh never reads as an account
#: change, and a field added to the token later cannot join by default.
_VAULT_IDENTITY_CLAIMS = (
    "identity",
    "provider",
    "profile_arn",
    "region",
    "client_id",
    "token_endpoint",
    "auth_method",
)


#: The two fingerprinted claims that name a KIND of account and nothing else:
#: the store slot the identity came from (``builder_id`` / ``identity_center`` /
#: ``external_idp`` / ``social``) and the governance classification (``BuilderId``
#: / ``Enterprise`` / ``ExternalIdp`` / ``Google`` / ``Github``). What
#: :func:`vault_identity_claims` returns in the clear: the ARN, region and client
#: registration stay inside the digest.
_VAULT_PUBLIC_CLAIMS = ("identity", "provider")


def _identity_digest(token: KasToken, signin_generation: str = "") -> str:
    """The identity fingerprint of one resolved token (see :data:`_VAULT_IDENTITY_CLAIMS`).

    *signin_generation* is the vault's sign-in marker
    (:meth:`TokenStore.signin_generation`). It tells apart two same-kind accounts
    the server answered with one ``profileArn``. Folded in only when set, so a
    vault no sign-in has marked yet keeps the fingerprint it already had.
    """
    digest = hashlib.sha256()
    for claim in _VAULT_IDENTITY_CLAIMS:
        digest.update(claim.encode())
        digest.update(b"=")
        digest.update(str(getattr(token, claim, None) or "").encode())
        digest.update(b"\n")
    if signin_generation:
        digest.update(b"signin_generation=")
        digest.update(signin_generation.encode())
        digest.update(b"\n")
    return digest.hexdigest()


def vault_identity_fingerprint() -> str:
    """Digest naming which account Crew's own vault is signed in as, or ``""``.

    The vault's contribution to the gateway's identity-change detection
    (``KiroPrerequisiteService.current_identity_fingerprint``): a Crew sign-out
    or account switch changes this value, which makes the per-turn sweep retire
    running KAS processes that loaded the previous identity -- and keep retrying
    until the sweep completes, exactly as it does for a ``kiro-cli logout``.
    Values are hashed, never returned; the read never raises (an unreadable or
    empty vault is ``""``, which the caller treats as "no Crew identity").
    Blocking file IO -- call off the loop.
    """
    return vault_identity_claims()[0]


def vault_identity_claims() -> tuple[str, dict[str, str]]:
    """ONE vault read: the identity fingerprint and the claims naming the account's kind.

    The dashboard labels a credit reading with the account it was read for, and
    it brackets the credential read with the fingerprint to prove no sign-in
    replaced that account meanwhile. Both halves come from the same ``resolve()``
    so the labels a caller publishes describe the fingerprinted account, never
    one that landed between a fingerprint read and a separate claims read. The
    claims are :data:`_VAULT_PUBLIC_CLAIMS` -- the slot and the provider class,
    which together say "a Builder ID sign-in", "a Google sign-in" -- plus the
    Identity Center ``start_url`` the sign-in recorded, when it recorded one, and
    no secret, ARN or registration detail. ``("", {})`` when nothing is stored or
    the vault cannot be read; never raises. Blocking file IO -- call off the loop.
    A workload-identity host (:mod:`kiro_crew.workload_identity`) answers
    ``("", {})`` without a read: it has no person sign-in to name.
    """
    from kiro_crew import workload_identity

    if workload_identity.active():
        return "", {}
    read: list[tuple[KasToken | None, str]] = []

    def _read_token_and_marker() -> None:
        token = store.resolve()
        read.append((token, store.signin_generation() if token is not None else ""))

    try:
        store = default_token_store()
        # Under the sign-out lock a login holds from its marker bump to its
        # save, so the token and the marker always describe one sign-in: an
        # unlocked read could pair the previous account's token with the new
        # account's marker and fingerprint it as the new account.
        if runtime_fabric_on():
            # Readers share the lock; a sign-in or sign-out still excludes them all.
            store.with_signout_lock(_read_token_and_marker, shared=True)
        else:
            store.with_signout_lock(_read_token_and_marker)
    except Exception:  # noqa: BLE001 - detection must never fail a turn
        return "", {}
    token, signin_generation = read[0] if read else (None, "")
    if token is None:
        return "", {}
    claims = {
        claim: value
        for claim in _VAULT_PUBLIC_CLAIMS
        if isinstance(value := getattr(token, claim, None), str) and value
    }
    # The Identity Center portal the sign-in was begun against, when it recorded
    # one: the same field ``kirocrew kas whoami`` prints as ``startUrl``. A portal
    # URL, not a secret, and outside the fingerprint (a token minted before the
    # URL was recorded is the same account as one minted after).
    start_url = recorded_start_url(token)
    if start_url:
        claims["start_url"] = start_url
    return _identity_digest(token, signin_generation), claims


def describe_vault_identity() -> str | None:
    """One token-free line about the stored identity, for ``kirocrew doctor``.

    Names the identity kind and provider, whether the access token is inside the
    engine's refresh margin, and whether a refresh token is present -- the two
    fields :func:`vault_holds_identity` decides on -- plus the date a lapsed
    SSO-OIDC client registration expired, so a vault that will fail
    its first callback is diagnosable before the first spawn. ``None`` when
    nothing is stored. A vault that cannot be read gets a line too: the shared
    sign-in resolver (``lts_sign_in._vault_entry``) keeps it the spawn's owner,
    and nothing else doctor prints says why that spawn will fail.
    """
    try:
        store = default_token_store()
        token = store.resolve()
        if token is None and store.holds_no_identity():
            return None
    except Exception:  # noqa: BLE001 - diagnostics never raise
        token = None
    if token is None:
        return "sign-in vault could not be read -> NOT usable -- sign in again or sign out"
    now = datetime.now(timezone.utc)
    remaining = token.expires_at - now
    minutes = int(remaining.total_seconds() // 60)
    expiry = f"expires in {minutes}m" if minutes > 0 else "access token expired"
    renew = "refresh token present" if token.refresh_token else "no refresh token"
    lapse = token.client_secret_expires_at
    lapsed_on = ""
    if isinstance(lapse, int) and token.registration_lapsed():
        # SSO-OIDC refuses a refresh past this date with a bare invalid_client.
        lapsed_on = datetime.fromtimestamp(lapse, timezone.utc).date().isoformat()
        renew += f", client registration expired on {lapsed_on}"
    rejected = store.refresh_rejected(token.identity)
    if rejected is not None:
        # The issuer refused the refresh: the entry looks renewable but is not.
        # Say so (the dashboard card says the same), and name the remedy -- the
        # spawn still goes to this identity, so a failing callback is what the
        # user sees until they act.
        renew += f", refresh REJECTED by issuer at {rejected.isoformat(timespec='minutes')}"
        verdict = "sign-in expired -- sign in again from the dashboard or sign out"
    elif lapsed_on:
        verdict = "cannot renew -- sign in again from the dashboard or sign out"
    else:
        verdict = "usable" if _usable(token) else "NOT usable -- sign in again or sign out"
    return f"{token.identity}/{token.provider}, {expiry}, {renew} -> {verdict}"


async def handle_get_access_token(
    provider: KasAuthProvider, *, rejected_access_token: str | None = None
) -> dict:
    """Answer a ``_kiro/auth/getAccessToken`` acp-callback.

    *rejected_access_token*: a token the engine says the service refused; see
    :meth:`KasAuthProvider.current`.
    """
    return await provider.get_access_token_callback(rejected_access_token=rejected_access_token)


def as_iauthprovider(provider: KasAuthProvider) -> dict:
    """Return an IAuthProvider-shaped mapping for KAS library injection.

    Keys mirror the TypeScript ``IAuthProvider`` method names KAS calls. The bridge that
    embeds KAS adapts this mapping to the JS object KAS expects; keeping it a plain dict
    here means the auth module has no build-time dependency on the KAS runtime.
    """
    return {
        "getToken": provider.get_token,
        "getProfileArn": provider.get_profile_arn,
        "isAuthenticated": provider.is_authenticated,
        "readToken": provider.read_token,
        "resolveRequestCredential": provider.resolve_request_credential,
    }
