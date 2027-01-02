"""AWS sign-in (SSO-OIDC) in the browser: authorization code with PKCE, no code to check.

The browser goes straight to AWS, comes back to the loopback listener with a code, and
the code is swapped for a token at the same Region's host. The steps are the AWS CLI's:

  POST /client/register   grants authorization_code, refresh_token and device_code
  open  /authorize        with the listener's address, a state and a PKCE challenge
  POST /token             grantType authorization_code

The registration names the device-code grant too, so a later device sign-in can reuse
the client stored with the token (:func:`.builder_id.stored_client`).
"""

from __future__ import annotations

import asyncio
import logging
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field

import aiohttp

from kiro_crew.auth.login import builder_id
from kiro_crew.auth.login.endpoints import BUILDER_ID_START_URL, IdcProfile, oidc_url
from kiro_crew.auth.organization_block import blocked_by_organization
from kiro_crew.auth.store import KasToken
from kiro_crew.auth.whoami import START_URL_EXTRA_KEY
from kiro_crew.http_proxy import resolve_proxy

logger = logging.getLogger(__name__)

#: The host AWS sends the browser back to; the reach check asks the same one.
CALLBACK_HOST = "127.0.0.1"
_CALLBACK_PATH = "/oauth/callback"
_CODE_GRANT = "authorization_code"
_GRANTS = (_CODE_GRANT, "refresh_token", builder_id._DEVICE_GRANT)


@dataclass(frozen=True)
class AwsSignIn:
    """One AWS sign-in in the browser, with the client AWS registered for it in ``region``."""

    client: builder_id.RegisteredClient = field(repr=False)
    region: str
    start_url: str
    identity: str
    provider: str

    def auth_url(self, port: int, state: str, challenge: str) -> str:
        """The AWS page to open for the listener on *port*."""
        query = {
            "response_type": "code",
            "client_id": self.client.client_id,
            "redirect_uri": _redirect_uri(port),
            "scopes": " ".join(self.client.scopes),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        # Scopes are joined with a space, written %20: the AWS CLI and the Amazon Q CLI do so.
        encoded = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
        return f"{oidc_url(self.region)}/authorize?{encoded}"

    async def exchange(
        self,
        callback: Mapping[str, str],
        verifier: str,
        port: int,
        *,
        session: aiohttp.ClientSession,
    ) -> KasToken:
        """Swap the *callback*'s code for a token, at the Region that issued it."""
        url = f"{oidc_url(self.region)}/token"
        payload = {
            "clientId": self.client.client_id,
            "clientSecret": self.client.client_secret,
            "grantType": _CODE_GRANT,
            "code": callback["code"],
            "codeVerifier": verifier,
            "redirectUri": _redirect_uri(port),
        }
        # Off the loop: on Windows it reads the registry.
        proxy = await asyncio.to_thread(resolve_proxy, url)
        async with session.post(
            url, json=payload, headers=builder_id._HEADERS, proxy=proxy
        ) as resp:
            data = await builder_id._parse_json(resp, "CreateToken")
            if resp.status != 200:
                if blocked_by_organization(data):
                    raise builder_id.OrganizationBlockedError()
                raise builder_id.BuilderIdAuthError(
                    f"CreateToken failed: HTTP {resp.status} {builder_id._error_name(data)}".rstrip()
                )
        token = builder_id._token_from_create(
            data, self.client, self.region, self.identity, self.provider
        )
        token.extra[START_URL_EXTRA_KEY] = self.start_url
        return token


def _redirect_uri(port: int) -> str:
    return f"http://{CALLBACK_HOST}:{port}{_CALLBACK_PATH}"


async def register(
    *,
    region: str,
    start_url: str,
    scopes: tuple[str, ...],
    identity: str,
    provider: str,
    session: aiohttp.ClientSession,
) -> AwsSignIn:
    """Register a client that may send the browser back to this computer.

    The registered address has no port: AWS accepts any port on ``127.0.0.1`` for it.

    A company's *start_url* is also tried for a device code, which nobody uses: AWS
    registers a client for some portals that do not exist, and then only its own page
    says so, in the browser. The device code is where it tells us. Any other failure of
    that question says nothing about the start URL, so the page opens.
    """
    client = await builder_id.register_client(
        region,
        session=session,
        form=IdcProfile(scopes, _GRANTS, start_url),
        redirect_uris=(f"http://{CALLBACK_HOST}{_CALLBACK_PATH}",),
    )
    if start_url != BUILDER_ID_START_URL:
        try:
            await builder_id.start_device_authorization(
                client, region=region, start_url=start_url, session=session
            )
        except (builder_id.StartUrlRejectedError, builder_id.OrganizationBlockedError):
            raise
        except builder_id.BuilderIdAuthError as err:
            logger.warning("start URL not checked: %s", err)  # its status and error name
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            logger.warning("start URL not checked: %s", type(err).__name__)
    return AwsSignIn(client, region, start_url, identity, provider)
