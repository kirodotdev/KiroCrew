"""How each agent harness runs with its sign-in kept on the server.

A harness on a runner is given a placeholder where its credential would be and an
address in its own lease to send its model requests to. The request travels to the
server (:mod:`kiro_crew.kirocrew_server.pools.model_relay`), which puts the member's
credential on it and passes it to the harness's provider. So nothing in the lease,
the member's own agent included, ever holds the credential.

This is the table of the harnesses that can work so, and what is particular to
each: the credentials it signs in with and the header each travels in, the variable
that names where it sends its requests, and which paths go to which provider. The
first segment of a request's path (its *mount*) says whose it is. A provider is
always one of the fixed addresses below: an address a member could choose would let
them reach whatever the server can.

A sign-in this table does not cover (another harness, or one with any other
variable, such as an address of its own) is handed to the harness as its environment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Collection, Mapping, Optional

from kiro_crew.acp.kas_endpoints import KIRO_RELAY_ENV
from kiro_crew.agent_sdk.host_auth import (
    ANTHROPIC_API_KEY_ENV,
    CLAUDE_CODE_OAUTH_TOKEN_ENV,
    KIRO_API_KEY_ENV,
)

#: What a harness holds in place of its credential.
PLACEHOLDER = "kept-on-the-kiro-crew-server"
BEARER = "authorization"
API_KEY = "x-api-key"
#: The headers a credential travels in. Whatever a harness sends in them is dropped.
CREDENTIAL_HEADERS = (BEARER, API_KEY)

#: A Kiro operation that makes, lists or removes a credential: the agent could take
#: one of its own away with it.
_KIRO_REFUSED = re.compile(r"apikey|^create.*token", re.IGNORECASE)
_PLAIN_PATH = re.compile(r"[A-Za-z0-9/_.:~-]*")


@dataclass(frozen=True)
class Relay:
    """One harness's sign-in, kept on the server."""

    #: The variable of each credential, and the header the provider reads it from.
    credentials: Mapping[str, str]
    #: The variable that names where the harness sends its requests, and the path there.
    address_env: str
    address_path: str
    #: The provider of each mount, without a trailing slash. ``{region}`` is a Kiro region.
    providers: Mapping[str, str]
    #: The paths under a mount that are passed on.
    paths: "re.Pattern[str]"
    #: The mounts that run no model and hold nothing private: an agent may ask them
    #: between turns in a shared folder too.
    between_turns: frozenset[str] = frozenset()


RELAYS: Mapping[str, Relay] = {
    "claude": Relay(
        {ANTHROPIC_API_KEY_ENV: API_KEY, CLAUDE_CODE_OAUTH_TOKEN_ENV: BEARER},
        "ANTHROPIC_BASE_URL",
        "/claude",
        {"claude": "https://api.anthropic.com"},
        re.compile(r"/v1/(messages|models|files)(/.*)?|/api/hello"),
    ),
    "kas": Relay(
        {KIRO_API_KEY_ENV: BEARER},
        KIRO_RELAY_ENV,
        "/kiro",
        {
            "kiro-runtime": "https://runtime.{region}.kiro.dev",
            "kiro-management": "https://management.{region}.kiro.dev",
            "kiro-app": "https://app.kiro.dev",
        },
        re.compile(r"/?|/service/[A-Za-z0-9]+/operation/[A-Za-z0-9]+"),
        # Its engine reads the account's models and rules there, at times of its own.
        frozenset({"kiro-management"}),
    ),
    # It takes its model requests to the address it is given, and its web tools to
    # that address's root, so it has the provider's own first segments.
    "deepseek": Relay(
        {"DEEPSEEK_API_KEY": API_KEY},
        "DEEPSEEK_BASE_URL",
        "/anthropic",
        {
            "anthropic": "https://api.deepseek.com/anthropic",
            "v1": "https://api.deepseek.com/v1",
        },
        re.compile(r"/.+"),
    ),
}
#: Mount -> the harness whose requests come there.
MOUNTS: Mapping[str, str] = {m: h for h, relay in RELAYS.items() for m in relay.providers}


def relays(harness: str, env: Mapping[str, str], others: Collection[str] = ()) -> bool:
    """Whether the sign-in ``env`` of ``harness`` stays on the server.

    ``others`` names the variables the harness is started with besides: one that names
    another address to send requests to is the member's own choice, and is kept.
    """
    relay = RELAYS.get(harness)
    return (
        relay is not None
        and bool(env)
        and set(env) <= set(relay.credentials)
        and relay.address_env not in others
    )


def lease_env(harness: str, names: Collection[str], base: str) -> dict[str, str]:
    """What ``harness`` starts with in place of its credentials ``names``.

    ``base`` is the address in the lease that takes its requests.
    """
    relay = RELAYS[harness]
    return {**{name: PLACEHOLDER for name in names}, relay.address_env: base + relay.address_path}


def provider_url(mount: str, path: str, headers: Mapping[str, str], region: str) -> Optional[str]:
    """Where a request for ``path`` under ``mount`` goes; ``None`` for one not passed on."""
    harness = MOUNTS.get(mount)
    if harness is None:
        return None
    relay = RELAYS[harness]
    if not _PLAIN_PATH.fullmatch(path) or ".." in path or not relay.paths.fullmatch(path):
        return None
    if harness == "kas":
        # Named in a header on one of the engine's two protocols, in the path on the other.
        target = next((v for k, v in headers.items() if k.lower() == "x-amz-target"), "")
        for operation in (target.rpartition(".")[2], path.rpartition("/")[2]):
            if _KIRO_REFUSED.search(operation):
                return None
    return relay.providers[mount].format(region=region) + path


def credential_header(
    harness: str, env: Mapping[str, str], headers: Mapping[str, str]
) -> dict[str, str]:
    """The header that signs a request of ``harness`` in with ``env``.

    A harness with two credentials uses one of them, and shows which by the header it
    put its placeholder in.
    """
    schemes = RELAYS[harness].credentials
    used = {name.lower() for name in headers}
    held = [name for name in schemes if env.get(name)]
    name = next((n for n in held if schemes[n] in used), held[0] if held else "")
    if not name:
        return {}
    value = env[name]
    if harness == "deepseek":
        # Its services read the key from either header.
        header = BEARER if BEARER in used and API_KEY not in used else API_KEY
    else:
        header = schemes[name]
    return {header: f"Bearer {value}" if header == BEARER else value}


__all__ = [
    "CREDENTIAL_HEADERS",
    "MOUNTS",
    "PLACEHOLDER",
    "RELAYS",
    "Relay",
    "credential_header",
    "lease_env",
    "provider_url",
    "relays",
]
