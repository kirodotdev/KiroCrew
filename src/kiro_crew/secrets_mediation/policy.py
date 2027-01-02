"""Owner-authorization policy for mediated secret requests.

A Custom secret may be *used* by the mediated-request tool only after the owner
authorizes it for an EXACT https origin and a specific credential placement.
This is least-privilege secret-to-destination binding: the agent names a secret
and a URL, and trusted code refuses unless the URL's origin exactly matches the
one the owner bound to that secret, injecting the value only in the owner-chosen
place.

Storage: ``<config_dir>/secret-request-policy/policy.json``, an owner-authored file
inside the wholly sandbox-hidden directory that also holds the signing key. The
OWNER authors it with
``kirocrew secrets authorize`` (never through the agent tool path), for the same
reason the vault is protected: authorizing a credential's egress destination is
a trust-root decision, and an auto-approved agent shell must not be able to grant
itself a new destination for a stored secret. That CLI SIGNS the authorizations
with the owner key, and this module refuses to trust the file unless the
signature verifies — so a hand-edited or agent-planted (unsigned) file is
rejected, not honored. This module only READS it.

The file shape (JSON) — note the owner ``sig`` the CLI writes; a file
without a valid one is refused::

    {
      "version": 1,
      "authorizations": {
        "WEATHER_API_KEY": {
          "origin": "https://api.weather.example",
          "placement": {"type": "bearer"}
        },
        "JIRA_TOKEN": {
          "origin": "https://your-domain.atlassian.net",
          "placement": {"type": "header", "header": "X-Api-Key"}
        }
      },
      "sig": "<owner-key HMAC over authorizations, written by the CLI>"
    }

``origin`` is scheme + host + optional explicit port, normalized; a request URL
is authorized only when its own origin equals it exactly. ``placement`` is where
the resolved secret is injected: a bearer ``Authorization: Bearer <value>`` or a
single named request header. No other placement is honored.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from kiro_crew.bounded_read import bounded_read
from kiro_crew.secrets_mediation.provenance import (
    REQUEST_POLICY_DIRNAME,
    SIGNATURE_FIELD,
    verify_secret_authorizations,
)

#: Policy file name, inside :data:`REQUEST_POLICY_DIRNAME` under the config dir.
POLICY_FILENAME = "policy.json"
#: The authorize lock, beside the policy in the same hidden directory.
POLICY_LOCK_FILENAME = ".policy.json.lock"


def policy_path(config_dir: str | Path) -> Path:
    """Where the owner-signed policy lives: inside the wholly hidden directory."""
    return Path(config_dir) / REQUEST_POLICY_DIRNAME / POLICY_FILENAME


#: A hard byte ceiling on the on-disk policy, read BEFORE JSON parsing and BEFORE
#: signature verification. The read runs in the trusted host process, and an
#: agent can author this file on any tier/host where the sandbox mask does not
#: apply (the `off` tier, a no-backend host), so an unbounded read of a planted
#: multi-gigabyte (or sparse) file would exhaust the gateway's memory. A real
#: owner policy is a small JSON map; 1 MB is far above any legitimate size.
_MAX_POLICY_BYTES = 1_000_000

#: Header names a policy may NOT choose for injection: these are set by the
#: dispatcher itself or are hop-by-hop / would let a placement smuggle the value
#: into a field the sanitizer does not scrub. Lower-cased for comparison.
_FORBIDDEN_PLACEMENT_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "transfer-encoding",
        "authorization",  # a bearer secret uses placement type "bearer", not a raw header
    }
)


class PolicyError(Exception):
    """A policy problem safe to surface to the agent (names the secret/origin,
    never the value)."""


@dataclass(frozen=True)
class CredentialPlacement:
    """Where the resolved secret is injected into the outbound request."""

    #: ``"bearer"`` -> ``Authorization: Bearer <value>``; ``"header"`` -> a named header.
    type: str
    #: Header name when ``type == "header"``; ``None`` for bearer.
    header: Optional[str] = None


@dataclass(frozen=True)
class SecretAuthorization:
    """The owner's binding of one secret to one destination + placement."""

    secret_name: str
    origin: str
    placement: CredentialPlacement


def normalize_origin(url_or_origin: str) -> str:
    """Return the canonical ``scheme://host[:port]`` origin of *url_or_origin*.

    Lower-cases scheme/host, drops a default 443 port, keeps a non-default port,
    and strips any path/query/fragment. Used both when reading the policy and
    when checking a request URL, so the two are compared on identical footing.
    Raises :class:`PolicyError` for a non-https or host-less input.
    """
    try:
        parts = urlsplit(url_or_origin.strip())
    except ValueError:
        # A malformed authority (e.g. an unmatched IPv6 bracket) makes urlsplit
        # itself raise, before any attribute access. Convert it to PolicyError so
        # a bad origin from a request or the owner CLI exits as a policy refusal.
        raise PolicyError("Origin is malformed.")
    if parts.scheme != "https":
        raise PolicyError("Only https origins are supported.")
    host = (parts.hostname or "").lower()
    if not host:
        raise PolicyError("Origin has no host.")
    try:
        port = parts.port
    except ValueError:
        raise PolicyError("Origin has an invalid port.")
    # ``urlsplit.hostname`` strips the brackets from an IPv6 literal, so a bare
    # ``::1`` reconstructed as ``https://::1:443`` would not round-trip: on the
    # next load ``urlsplit`` reads the last ``:group`` as the port and raises.
    # Re-bracket any IPv6 literal (a host containing ``:``) so the canonical form
    # parses back to the same host/port.
    if ":" in host:
        host = f"[{host}]"
    if port and port != 443:
        return f"https://{host}:{port}"
    return f"https://{host}"


def _parse_placement(raw: object, secret_name: str) -> CredentialPlacement:
    if not isinstance(raw, dict):
        raise PolicyError(f"Authorization for {secret_name!r} has a malformed placement.")
    ptype = raw.get("type")
    if ptype == "bearer":
        return CredentialPlacement(type="bearer")
    if ptype == "header":
        header = raw.get("header")
        if not isinstance(header, str) or not header.strip():
            raise PolicyError(
                f"Authorization for {secret_name!r} uses a header placement without a header name."
            )
        header = header.strip()
        if header.lower() in _FORBIDDEN_PLACEMENT_HEADERS:
            raise PolicyError(
                f"Authorization for {secret_name!r} names a header that cannot carry a secret "
                f"({header!r}); use placement type 'bearer' for Authorization."
            )
        # Reject a header name with control/framing characters up front.
        if any(ord(c) < 0x21 or ord(c) == 0x7F or c in ":\r\n" for c in header):
            raise PolicyError(f"Authorization for {secret_name!r} has an invalid header name.")
        return CredentialPlacement(type="header", header=header)
    raise PolicyError(
        f"Authorization for {secret_name!r} has an unknown placement type "
        f"(expected 'bearer' or 'header')."
    )


def load_authorization(config_dir: str | Path, secret_name: str) -> SecretAuthorization:
    """Load and validate the owner's authorization for *secret_name*.

    Raises :class:`PolicyError` (fail closed) when the policy file is missing,
    unreadable, malformed, or has no authorization for this secret. The returned
    object's ``origin`` is already normalized so the dispatcher can compare a
    request URL's origin against it with ``==``.
    """
    path = policy_path(config_dir)
    try:
        # Bounded read: cap the bytes taken from disk BEFORE JSON parse and BEFORE
        # signature verification, so a planted oversized (or sparse) policy cannot
        # exhaust the gateway's memory. Read cap+1 and refuse on overflow.
        with open(path, "rb") as fh:
            raw_bytes = bounded_read(fh, _MAX_POLICY_BYTES + 1)
    except FileNotFoundError:
        raise PolicyError(
            "No mediated-request authorizations are configured. The owner must authorize this "
            "secret for an exact https origin with `kirocrew secrets authorize` "
            "before it can be used from chat."
        )
    except OSError:
        raise PolicyError("The mediated-request authorization policy could not be read.")
    if len(raw_bytes) > _MAX_POLICY_BYTES:
        raise PolicyError("The mediated-request authorization policy is too large; refused.")
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise PolicyError("The mediated-request authorization policy is not valid UTF-8.")

    try:
        data = json.loads(raw_text)
    except (ValueError, TypeError):
        raise PolicyError("The mediated-request authorization policy is not valid JSON.")
    if not isinstance(data, dict):
        raise PolicyError("The mediated-request authorization policy has an unexpected shape.")

    authorizations = data.get("authorizations")
    if not isinstance(authorizations, dict):
        raise PolicyError("The mediated-request authorization policy lists no authorizations.")

    # An EMPTY authorizations map is the not-configured case, reached BEFORE the
    # signature check: it grants nothing regardless of signature, so it is
    # identical to an absent file (every authorization removed leaves one), and
    # it surfaces the honest not-configured guidance instead of a tamper warning.
    if not authorizations:
        raise PolicyError(
            "No mediated-request authorizations are configured. The owner must authorize this "
            "secret for an exact https origin with `kirocrew secrets authorize` "
            "before it can be used from chat."
        )

    # Owner provenance: the policy must carry a valid owner signature over the
    # authorizations map. Its key derives from the token-signing secret, which the
    # Linux and macOS sandboxes hide, so an agent-planted policy cannot present a
    # valid signature there. On Windows, unless the agent runs under a harness with
    # the Windows credential mask (Low integrity), its account can read the secret,
    # which ``kirocrew secrets authorize`` prints there. Fail closed BEFORE any origin
    # is trusted.
    if not verify_secret_authorizations(authorizations, data.get(SIGNATURE_FIELD)):
        raise PolicyError(
            "The mediated-request authorization policy is not owner-signed (or its signature "
            "does not verify). Re-authorize with `kirocrew secrets authorize` so trusted code "
            "can confirm the owner — not the agent — set the allowed origins."
        )

    entry = authorizations.get(secret_name)
    if not isinstance(entry, dict):
        raise PolicyError(
            f"Secret {secret_name!r} is not authorized for any origin. The owner must authorize "
            f"it for an exact https origin with `kirocrew secrets authorize` "
            f"before it can be used from chat."
        )

    origin_raw = entry.get("origin")
    if not isinstance(origin_raw, str) or not origin_raw.strip():
        raise PolicyError(f"Authorization for {secret_name!r} has no origin.")
    origin = normalize_origin(origin_raw)
    placement = _parse_placement(entry.get("placement"), secret_name)
    return SecretAuthorization(
        secret_name=secret_name,
        origin=origin,
        placement=placement,
    )
