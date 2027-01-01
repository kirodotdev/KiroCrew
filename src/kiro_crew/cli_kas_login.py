"""``kirocrew kas login | whoami | logout | route`` -- Crew's own Kiro sign-in from a terminal.

The dashboard's Kiro sign-in card drives :class:`kiro_crew.auth.service.KasLoginService`
over HTTP. These verbs drive the same service from a shell, which is what a machine
with no browser and no dashboard session needs: the remote crew ``kirocrew cloud
login`` signs in over SSM, and any headless host an operator reaches by ssh. They
exist because on the KAS bundle route (``agent.kas_bundle`` on) the vault is the
engine's ONLY credential and kiro-cli is not installed, so ``kiro-cli login`` /
``whoami`` / ``logout`` have nothing to act on there.

The verbs speak the vocabulary the cloud sign-in already reads from kiro-cli:

- ``login`` prints the verification URL and the ``code: XXXX-XXXX`` line, then keeps
  polling until the user approves in a browser on any device (the device-code flow,
  the one transport that needs no callback to reach this machine), and exits 0
  once the credential is in the vault. On a vault that already holds a usable
  identity it prints ``already signed in`` and exits 0, as ``kiro-cli login`` does
  over a live session, so switching accounts is ``logout`` then ``login``. A
  company sign-in that lists several Kiro profiles never prompts: it keeps the
  profile already signed in with when listed, else the first, and names it.
  ``login --api-key-stdin`` (and the cloud launcher's ``--api-key-receive`` /
  ``--api-key-sealed``) signs in with a Kiro API key instead: ``cli_kas_api_key.py``.
- ``whoami`` exits 0 and prints the identity when signed in, exits 1 when not;
  the text names the vault's profile ARN when it holds one; ``--format json`` prints
  the ``kiro-cli whoami --format json`` keys
  (:func:`kiro_crew.auth.whoami.whoami_document`), with no profile key.
- ``logout`` removes every stored identity. A gateway on this host notices on its
  next turn: the vault is part of its identity fingerprint, and the pre-turn
  identity-change check retires the running agent processes, so nothing keeps
  serving the signed-out account past that turn.
- ``route`` prints which program owns the Kiro sign-in on this host --
  ``kas-bundle`` when the next spawn runs Crew's own engine, ``kiro-cli`` otherwise,
  and a plain-language error with exit 1 when the config cannot be read (the owner
  is then unknown, not kiro-cli). The cloud sign-in scripts read it on the box to
  pick the sign-in program; it is the answer to "how does a remote command know
  the remote config".

Operator-facing like ``kirocrew kas install``: it runs outside the agent sandbox,
the only place the ``kas`` vault leaf is writable. Not an LLM-facing command and
deliberately not an MCP tool: a sign-in moves a credential, and the agent must
never be able to choose whose.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

#: What ``kirocrew kas route`` prints when Crew's own engine runs the agents and the
#: vault is the only sign-in. The cloud sign-in's remote scripts compare against this
#: exact spelling (``cloud/login_vault.ROUTE_KAS_BUNDLE`` carries the same constant on
#: the reading side; ``test_cli_kas_login.py`` pins the two equal).
ROUTE_KAS_BUNDLE = "kas-bundle"
#: Printed for every other configuration: the kiro-cli backend, the KAS relay route
#: and any harness that signs in through kiro-cli. It names the program that owns the
#: sign-in, so the cloud scripts keep running ``kiro-cli`` exactly as before.
ROUTE_KIRO_CLI = "kiro-cli"
#: ``kas route``'s exit status when the config could not be read, so the owner is
#: UNKNOWN. Distinct from the shell's 127 (no ``kirocrew`` on the box) and argparse's
#: 2 (a ``kirocrew`` too old to have the verb), which the cloud scripts read as "no
#: route answer, kiro-cli as always"; this one they read as "do not touch either
#: program" (``cloud/login_vault.route_prelude``). A Python crash exits 1 too, and
#: is rightly read the same way: an answer that cannot be trusted is not kiro-cli.
ROUTE_UNKNOWN_EXIT = 1

#: Seconds between two polls of a pending device authorization. kiro-cli's own
#: device flow polls at the issuer's suggested interval, which is five seconds for
#: both SSO-OIDC and the Kiro social service; one constant here keeps the CLI inside
#: both issuers' ``slow_down`` thresholds.
POLL_INTERVAL_SECS = 5.0

_PROVIDERS = ("builder_id", "idc", "google", "github", "external_idp")

#: The plain name of each sign-in method, keyed by the provider class a finished
#: login reports, so the confirmation never shows a stored code like ``Enterprise``.
#: A class missing here is printed as is.
_PROVIDER_LABELS = {
    "BuilderId": "AWS Builder ID",
    "Enterprise": "IAM Identity Center",
    "Google": "Google",
    "Github": "GitHub",
    "ExternalIdp": "a Work account",
}

#: Plain text for the coded poll failures a person can act on; the dashboard's
#: sign-in card says the same thing. Any other code is printed as is.
_FAILURE_TEXT = {
    "no_kiro_profile": (
        "Ask your administrator to give this sign-in a Kiro profile. Without one, it "
        "can't run chats."
    ),
    "profile_lookup_failed": "The Kiro profile lookup failed. Run the command again.",
    "work_account_code_not_offered": (
        "Your company's sign-in service doesn't offer sign-in with a code. If Kiro Crew runs on a "
        "computer with a browser, open its dashboard there and sign in. Otherwise, choose another "
        "way to sign in."
    ),
    "work_account_code_not_enabled": (
        "Your company's sign-in service doesn't let Kiro sign in with a code. Ask your admin "
        "to turn on device code sign-in for the Kiro app. "
        'In Microsoft Entra, this setting is called "Allow public client flows".'
    ),
    "device_code_sign_in_off": (
        "Your organization turned off sign-in with a code. If Kiro Crew runs on a computer with "
        "a browser, open its dashboard there and sign in. Otherwise, ask your admin to turn it on."
    ),
}

#: The same where Kiro Crew takes only codes (a container, an SSH or Session Manager shell):
#: a browser on that computer would not help. Read from this shell; the gateway may have been
#: started in another one.
_CODE_ONLY_FAILURE_TEXT = {
    "device_code_sign_in_off": (
        "Your organization turned off sign-in with a code. Ask your admin to turn it on."
    ),
    "work_account_code_not_offered": (
        "Your company's sign-in service doesn't offer sign-in with a code. Choose another way to "
        "sign in."
    ),
}


def _failure_text(code: str) -> str | None:
    """The words for a coded sign-in failure on this computer, or None for a code with none."""
    from kiro_crew.auth.shape import Transport, select_transport

    if code in _CODE_ONLY_FAILURE_TEXT and select_transport() is Transport.DEVICE:
        return _CODE_ONLY_FAILURE_TEXT[code]
    return _FAILURE_TEXT.get(code)


#: The whole line for a rate-limited profile lookup, with no "sign-in failed"
#: around it: the browser approval worked and only a later step was refused.
#: ``{detail}`` is what Kiro answered, as on the other lookup lines.
_THROTTLED_LINE = (
    "Sign-in not finished: Kiro answered too many requests{detail}. Nothing is "
    "wrong with your account. Run this command again later; it asks for a new "
    "approval."
)

#: The whole line for a profile lookup Kiro answered and that could not be used,
#: by the class of its HTTP status. ``{detail}`` is the status and, when the answer
#: named one, the error type.
_REFUSAL_LINE = {
    4: (
        "Sign-in not finished. Kiro accepted the approval, then refused to list your "
        "profiles ({detail})."
    ),
    5: (
        "Sign-in not finished. Kiro accepted the approval, then answered the profile "
        "lookup with an error ({detail})."
    ),
    2: (
        "Sign-in not finished. Kiro accepted the approval, but its list of profiles "
        "could not be read ({detail})."
    ),
}


def _say_hidden(result: dict[str, Any]) -> None:
    """Say how many Kiro profiles the answer *result* left out, and why."""
    if hidden := result.get("hidden_profiles"):
        print(
            f"Kiro profiles that don't allow sign-in with a code are hidden ({hidden}).",
            flush=True,
        )


def _refusal_detail(refusal: object) -> str:
    """``HTTP <status>[, <type>]`` for a lookup's ``refusal``; ``""`` when it names no status."""
    if not isinstance(refusal, dict) or not isinstance(refusal.get("status"), int):
        return ""
    status = refusal["status"]
    kind = refusal.get("type")
    return f"HTTP {status}, {kind}" if isinstance(kind, str) and kind else f"HTTP {status}"


def _throttled_line(refusal: object) -> str:
    """The line for a rate-limited lookup, with what Kiro answered when it said."""
    detail = _refusal_detail(refusal)
    return _THROTTLED_LINE.format(detail=f" ({detail})" if detail else "")


def _refusal_line(refusal: object) -> str:
    """The line for a failed lookup's ``refusal``; ``""`` when there is none to show."""
    detail = _refusal_detail(refusal)
    if not detail or not isinstance(refusal, dict):
        return ""
    line = _REFUSAL_LINE.get(refusal["status"] // 100)
    return line.format(detail=detail) if line else ""


def add_kas_login_parsers(sub: Any) -> None:
    """Attach ``login`` / ``whoami`` / ``logout`` / ``route`` to the ``kas`` subparsers."""
    login = sub.add_parser(
        "login",
        help="Sign Kiro Crew's own vault in with a device code (no browser needed here)",
    )
    login.add_argument(
        "--provider",
        default="builder_id",
        choices=_PROVIDERS,
        help="Which identity to sign in with (default: builder_id); external_idp is a Work "
        "account: your company's own sign-in, such as Okta or Microsoft",
    )
    login.add_argument(
        "--start-url",
        default="",
        help="IAM Identity Center start URL (required with --provider idc), or your Kiro start "
        "URL with --provider external_idp",
    )
    login.add_argument(
        "--email",
        default="",
        help="Work email or its domain, with --provider external_idp; only the domain is sent",
    )
    login.add_argument(
        "--region",
        default="",
        help="IAM Identity Center region (default: the Builder ID region), or your company's "
        "Kiro Region with --provider external_idp (default: looked up)",
    )
    from kiro_crew.cli_kas_api_key import add_api_key_flags

    add_api_key_flags(login)
    whoami = sub.add_parser("whoami", help="Show which Kiro identity the vault is signed in as")
    whoami.add_argument("--format", default="text", choices=("text", "json"), help="Output format")
    sub.add_parser("logout", help="Remove every Kiro identity from Kiro Crew's vault")
    sub.add_parser(
        "route",
        help=f"Print which program owns the Kiro sign-in here ({ROUTE_KAS_BUNDLE}: Kiro Crew's own engine)",
    )


def _route(_args: argparse.Namespace) -> int:
    from kiro_crew.auth.whoami import (
        ConfigUnreadable,
        agent_owns_sign_in,
        load_sign_in_owner_config,
    )
    from kiro_crew.config.paths import data_home

    # Not ``vault_owns_sign_in``: that answers "kiro-cli" for a config it cannot
    # read, the right fallback for an in-process caller but, printed from this
    # verb, it would send a bundle-route box down a kiro-cli branch it cannot run
    # (or, with kiro-cli installed, sign the wrong store out). A config that
    # cannot be read -- raised, or read only as defaults -- is reported with the
    # path and the fault, exit 1, so the remote scripts know the owner is UNKNOWN.
    try:
        cfg = load_sign_in_owner_config()
    except ConfigUnreadable as exc:
        print(
            f"❌ could not read the Kiro Crew config under {data_home()}: {exc}. Which program "
            "owns the Kiro sign-in here is unknown; fix the config, then run this again.",
            file=sys.stderr,
        )
        return ROUTE_UNKNOWN_EXIT
    from kiro_crew.agent_sdk.kas_machine import machine_auth_in

    # Machine mode (``crew_client`` preview): the engine's token file is the sign-in,
    # and kiro-cli never owns it.
    machine = machine_auth_in(cfg) is not None
    print(ROUTE_KAS_BUNDLE if machine or agent_owns_sign_in(cfg.agent) else ROUTE_KIRO_CLI)
    return 0


def _whoami_machine(args: argparse.Namespace, token_path: str) -> int:
    """``kas whoami`` in machine mode: the token file checked by access(2) and stat(2).

    The file is never opened, and nothing about the token is printed: machine mode
    has no identity of its own to show.
    """
    from kiro_crew.agent_sdk.kas_machine import MACHINE_TOKEN_MISSING, token_file_present

    if not token_file_present(token_path):
        print(
            f"{MACHINE_TOKEN_MISSING}: no readable, non-empty machine token file at "
            f"{token_path or '<unset>'}",
            file=sys.stderr,
        )
        return 1
    if args.format == "json":
        print(json.dumps({"accountType": "machine"}))
    else:
        print("Signed in to Kiro Crew: machine (token file present)")
    return 0


def _whoami(args: argparse.Namespace) -> int:
    from kiro_crew.agent_sdk.kas_machine import configured_machine_auth
    from kiro_crew.auth.bridge import default_token_store, describe_vault_identity
    from kiro_crew.auth.whoami import resolve_signed_in, whoami_document

    machine = configured_machine_auth()
    if machine is not None:
        return _whoami_machine(args, machine.token_path)
    token = resolve_signed_in(default_token_store())
    if token is None:
        print("Not signed in to Kiro Crew.", file=sys.stderr)
        from kiro_crew.agent_sdk.engine_sign_in import API_KEY, engine_sign_in

        # The key is no stored sign-in, so the answer and exit code stay; say what runs.
        if args.format != "json" and engine_sign_in().kind == API_KEY:
            print(
                "Kiro Agent signs in with KIRO_API_KEY (agent.kas_api_key_sign_in).",
                file=sys.stderr,
            )
        return 1
    if args.format == "json":
        print(json.dumps(whoami_document(token)))
        return 0
    doc = whoami_document(token)
    print(f"Signed in to Kiro Crew: {doc['accountType']} ({describe_vault_identity()})")
    if doc.get("startUrl"):
        print(f"  start URL: {doc['startUrl']}")
    if token.profile_arn:
        print(f"  profile:   {token.profile_arn}")
    from kiro_crew.agent_sdk.engine_sign_in import API_KEY, engine_sign_in

    # agent.kas_api_key_first puts the key ahead of this sign-in: say what new chats use.
    if engine_sign_in().kind == API_KEY:
        print(
            "  New Kiro Agent chats on this host sign in with KIRO_API_KEY "
            "(agent.kas_api_key_first); the stored sign-in is kept."
        )
    return 0


def _logout(_args: argparse.Namespace) -> int:
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.service import KasLoginService
    from kiro_crew.auth.store import KNOWN_IDENTITIES, TokenStoreError

    store = default_token_store()
    token = store.resolve()
    # The service's sign-out runs even over an empty vault: besides the deletes it
    # advances the store's sign-out generation, which is what stops a dashboard
    # login pending in the gateway at this moment from filling the vault once its
    # code is approved. An empty vault has nothing to delete, but that login still
    # has to be refused.
    identity = token.identity if token is not None else KNOWN_IDENTITIES[0]
    try:
        asyncio.run(_sign_out(KasLoginService(store), identity))
    except TokenStoreError as exc:
        print(f"❌ sign-out did not complete: {exc}", file=sys.stderr)
        return 1
    if token is None:
        print("Not signed in to Kiro Crew; nothing to sign out.")
    else:
        print("Signed out of Kiro Crew.")
    from kiro_crew.agent_sdk.engine_sign_in import API_KEY, engine_sign_in

    # The key is not a stored sign-in, so no sign-out turns it off: say where it is.
    if engine_sign_in().kind == API_KEY:
        print(
            "Kiro Agent signs in with KIRO_API_KEY, so new chats run on the key. To stop "
            "using it, run `kirocrew config set agent.kas_api_key_sign_in false` and "
            "restart Kiro Crew."
        )
    return 0


async def _sign_out(service: Any, identity: str) -> None:
    """Sign out, then let the revoke call it started end before the command does."""
    try:
        await service.logout(identity)
    finally:
        await service.close()


def _login(args: argparse.Namespace) -> int:
    from kiro_crew.cli_kas_api_key import api_key_login

    # A Kiro API key (``cli_kas_api_key``) needs no device code and no vault.
    with_key = api_key_login(args)
    if with_key is not None:
        return with_key
    from kiro_crew.auth.bridge import default_token_store, describe_vault_identity
    from kiro_crew.auth.whoami import resolve_signed_in

    store = default_token_store()
    if resolve_signed_in(store) is not None:
        # The same answer kiro-cli gives over a live session, in the words the
        # cloud sign-in's parser reads as "already signed in": switching accounts
        # is `kirocrew kas logout` first, never a second identity stacked on top.
        print(
            f"Already signed in to Kiro Crew ({describe_vault_identity()}). "
            "Run `kirocrew kas logout` first to switch accounts."
        )
        return 0
    from kiro_crew import edition, lts_sign_in

    # An LTS build reads only an organisation sign-in: a Builder ID or social one
    # stored in the vault would close its gate, so it is not started.
    if edition.is_lts() and not lts_sign_in.provider_eligible(args.provider):
        print(
            "❌ this Kiro Crew build signs in only with your organisation's IAM Identity "
            f"Center. Sign in with {lts_sign_in.sign_in_hint()}.",
            file=sys.stderr,
        )
        return 2
    if args.provider == "idc" and not (args.start_url or "").strip():
        print("❌ --provider idc requires --start-url", file=sys.stderr)
        return 2
    email = (getattr(args, "email", "") or "").strip()
    if args.provider == "external_idp" and not (email or (args.start_url or "").strip()):
        print("❌ --provider external_idp requires --email or --start-url", file=sys.stderr)
        return 2
    if email and args.provider != "external_idp":
        print(
            "⚠  ignoring --email: it is only used with --provider external_idp; "
            f"signing in with {args.provider}",
            file=sys.stderr,
        )
    # Only IdC and a Work account consume a start URL, and only they and builder_id
    # consume a region: begin_device hardcodes the Builder ID URL for builder_id
    # and threads no region for a social provider. A flag the chosen provider
    # drops is reported ignored, and the sign-in proceeds as before, rather than
    # silently dropping it or refusing a line that works today.
    if (args.start_url or "").strip() and args.provider not in ("idc", "external_idp"):
        print(
            f"⚠️  ignoring --start-url: it is only used with --provider idc or external_idp; "
            f"signing in with {args.provider}",
            file=sys.stderr,
        )
    if (args.region or "").strip() and args.provider in ("google", "github"):
        print(
            f"⚠️  ignoring --region: it is only used with --provider builder_id, "
            f"idc or external_idp; signing in with {args.provider}",
            file=sys.stderr,
        )
    # A lapsed entry in another slot would outrank a fresh lower-priority sign-in
    # at resolve time (the store picks by fixed slot order, not recency), so it is
    # named as the slot this login replaces: the service removes every other slot
    # once the new credential has landed, never before. Read here, off any loop.
    stale = store.resolve()
    try:
        return asyncio.run(
            _run_device_login(
                store,
                provider=args.provider,
                start_url=args.start_url,
                region=args.region,
                email=email,
                replaces=stale.identity if stale is not None else "",
            )
        )
    except KeyboardInterrupt:
        print("\nSign-in cancelled; nothing was stored.", file=sys.stderr)
        return 130


def _unreachable(lead: str, exc: BaseException) -> str:
    """*lead*, the host and why in plain words, then what to do next.

    The library's own text is the reason only when it is none of the causes
    :func:`kiro_crew.asset_downloader.network_failure_cause` names, or when the
    exception carries no host: aiohttp's connect timeout names it only in its
    text (``Connection timeout to host <url>``). A proxy set only by a setup script
    is named instead of the network advice. That check can run a program, so the
    async caller runs this in a thread.
    """
    # Local for the reason _run_device_login gives: `--help` must not pay for it.
    from kiro_crew.asset_downloader import network_failure_cause
    from kiro_crew.http_proxy import ProxyUnavailable, pac_only_notice

    if isinstance(exc, ProxyUnavailable):
        return f"❌ {lead}: {exc}.\n   Nothing was stored. Then run the command again."

    host = getattr(exc, "host", "")
    if host:
        why = f" ({host}): {network_failure_cause(exc) or exc}"
    else:
        why = f": {str(exc) or network_failure_cause(exc)}"
    notice = pac_only_notice("Kiro Crew")
    if notice:
        return f"❌ {lead}{why}.\n   Nothing was stored. {notice}. Then run the command again."
    return (
        f"❌ {lead}{why}.\n"
        "   Nothing was stored. Check your network connection, then run the command again."
    )


async def _run_device_login(
    store: Any,
    *,
    provider: str,
    start_url: str,
    region: str,
    replaces: str = "",
    email: str = "",
) -> int:
    """Begin a device-code login, print its prompt, poll until it ends."""
    # Imported here, not at module scope: ``kirocrew``'s argument parser imports
    # this module while it is built, and aiohttp and the auth subsystem (with the
    # ``cryptography`` wheel behind the vault) must not be the price of `--help`.
    import aiohttp

    from kiro_crew.auth.login.builder_id import (
        BuilderIdAuthError,
        OrganizationBlockedError,
        StartUrlRejectedError,
    )
    from kiro_crew.auth.login.device import DeviceAuthError
    from kiro_crew.auth.login.external_idp import ExternalIdpAuthError
    from kiro_crew.auth.login.external_idp_device import CodeSignInError
    from kiro_crew.auth.organization_block import (
        ORGANIZATION_BLOCKED_CODE,
        ORGANIZATION_BLOCKED_TEXT,
    )
    from kiro_crew.auth.service import (
        InvalidExternalIdpInputError,
        InvalidRegionError,
        InvalidStartUrlError,
        KasLoginService,
        MissingStartUrlError,
        SignedOutDuringLoginError,
        UnknownLoginError,
        _canonical_start_url,
    )

    service = KasLoginService(store)
    try:
        try:
            work_account = (
                {"external_idp_domain": email, "external_idp_start_url": start_url}
                if provider == "external_idp"
                else {}
            )
            begun = await service.begin_device(
                provider,
                start_url="" if work_account else start_url,
                region=region,
                replaces=replaces,
                **work_account,
            )
        except InvalidExternalIdpInputError:
            print(
                "❌ enter a work email with --email, or your Kiro start URL "
                "(https://kiro.dev/start/...) with --start-url",
                file=sys.stderr,
            )
            return 2
        except CodeSignInError as exc:
            print(f"❌ {_failure_text(exc.code) or exc}", file=sys.stderr)
            return 1
        except MissingStartUrlError:
            print("❌ --provider idc requires --start-url", file=sys.stderr)
            return 2
        except (InvalidRegionError, InvalidStartUrlError, StartUrlRejectedError) as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return 2
        except OrganizationBlockedError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return 1
        except (BuilderIdAuthError, DeviceAuthError, ExternalIdpAuthError) as exc:
            print(f"❌ the sign-in service refused to start a sign-in: {exc}", file=sys.stderr)
            return 1
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            lead = "could not reach the sign-in service"
            print(await asyncio.to_thread(_unreachable, lead, exc), file=sys.stderr)
            return 1
        # Line-buffered on purpose: the cloud sign-in reads these two lines out of
        # a log this process writes under nohup, where stdout is block-buffered.
        print(f"Open {begun['verification_uri_complete']} in a browser on any device", flush=True)
        print(f"code: {begun['user_code']}", flush=True)
        # Worded so the only "code: ..." in this output is the line above: the
        # cloud sign-in's parser takes the first match.
        print(f"Waiting for approval; this prompt expires at {begun['expires_at']} ...", flush=True)
        pick: str | None = None
        while True:
            await asyncio.sleep(POLL_INTERVAL_SECS)
            try:
                result = await service.poll_device(begun["login_id"], profile_arn=pick)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                # The service absorbs a few dropped polls itself; past its budget
                # the outage is real, and the user gets a line, not a traceback.
                lead = "lost contact with the sign-in service while waiting for approval"
                print(await asyncio.to_thread(_unreachable, lead, exc), file=sys.stderr)
                return 1
            except (UnknownLoginError, SignedOutDuringLoginError):
                print(
                    "❌ this sign-in was cancelled by a sign-out before it was approved; "
                    "nothing was stored.",
                    file=sys.stderr,
                )
                return 1
            status = result.get("status")
            if status == "pending":
                continue
            if status == "choose_profile":
                # Never a prompt: the profile signed in with now when offered, else the first.
                pick = result["selected"]
                _say_hidden(result)
                name = next(p["name"] for p in result["profiles"] if p["arn"] == pick)
                print(
                    f"Using Kiro profile {name!r}. To choose another profile, sign out "
                    "and sign in again from the dashboard.",
                    flush=True,
                )
                continue
            if status == "authorized":
                _say_hidden(result)
                stored = result.get("provider") or provider
                method = _PROVIDER_LABELS.get(stored, stored)
                if provider == "idc":
                    # The portal in the form the vault records, as `kas whoami` prints it.
                    method += f" ({_canonical_start_url(start_url)})"
                print(f"Signed in to Kiro Crew with {method}.", flush=True)
                if result.get("code") == "previous_identity_not_removed":
                    print(
                        "⚠ an earlier identity could not be removed from the vault; "
                        "run `kirocrew kas logout` and sign in again if the wrong account answers",
                        file=sys.stderr,
                    )
                return 0
            if status == "expired":
                print(
                    "❌ the code expired before it was approved; run the command again.",
                    file=sys.stderr,
                )
                return 1
            code = result.get("code") or "error"
            line = ""
            if code == "profile_lookup_throttled":
                line = _throttled_line(result.get("refusal"))
            elif code == "profile_lookup_failed":
                line = _refusal_line(result.get("refusal"))
            plain = _failure_text(code)
            if code == ORGANIZATION_BLOCKED_CODE:
                plain = ORGANIZATION_BLOCKED_TEXT
            if line:
                print(line, file=sys.stderr)
            elif plain:
                print(f"❌ sign-in failed. {plain} Nothing was stored.", file=sys.stderr)
            else:
                print(f"❌ sign-in failed ({code}); nothing was stored.", file=sys.stderr)
            return 1
    finally:
        await service.close()


def kas_login_cmd(args: argparse.Namespace) -> int | None:
    """Dispatch the sign-in verbs; ``None`` when *args* names none of them."""
    action = getattr(args, "kas_action", None)
    if action == "login":
        return _login(args)
    if action == "whoami":
        return _whoami(args)
    if action == "logout":
        return _logout(args)
    if action == "route":
        return _route(args)
    return None
