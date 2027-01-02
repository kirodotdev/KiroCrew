"""The lease credential of a personal Crew: the Crew's own Kiro sign-in.

A personal Crew's host leases with its owner's own sign-in, IAM Identity Center or
an organization's identity provider, not a key. :func:`read_lease_sign_in` reads
that sign-in through :class:`~kiro_crew.auth.provider.KasAuthProvider`, the path
the relay viewer uses, so the token is refreshed when it nears its end, and once
more when the lease service refused it (*rejected*). The refreshed token is saved
only where the sign-in already keeps it, the Crew's sign-in vault; nothing here
writes a file or keeps a copy.

Only an IAM Identity Center or external identity provider sign-in that names a
Kiro profile can own a personal Crew, so anything else is refused here, before a
request is sent, as :class:`LeaseSignInCannotHost`: no sign-in
(:class:`LeaseNotSignedIn`, said at INFO), one whose refresh is refused, one
with no Kiro profile, Builder ID or social. The lease client holds quietly on that
and checks again on a slow fixed step. Every other failure is a
:class:`LeaseCredentialError`, which the lease client reads again on its backoff
steps. Either way signing in again resumes hosting without a restart. No message carries a token, a refresh token or the profile ARN.

The Crew's sign-in looks up Kiro profiles only on the production control plane,
so a sign-in made against a pre-production one stores no profile and is refused
here until the sign-in can name its control plane.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from kiro_crew.kiro_cps_hosts import is_govcloud_arn
from kiro_crew.relay_client.lease import (
    TOKEN_TYPE_EXTERNAL_IDP,
    LeaseCredentialError,
    LeaseNotSignedIn,
    LeaseSignInCannotHost,
)

#: The stored identity kinds that can own a personal Crew.
PERSONAL_OWNER_IDENTITIES = frozenset({"identity_center", "external_idp"})


@dataclass(frozen=True, repr=False)
class LeaseSignIn:
    """One read of the sign-in: what a lease call carries. Never printed."""

    bearer: str
    #: The ``TokenType`` header: ``None`` for IAM Identity Center, ``EXTERNAL_IDP``
    #: for a token from an outside identity provider.
    token_type: Optional[str]
    profile_arn: str

    def __repr__(self) -> str:
        return "LeaseSignIn(...)"


def _default_provider() -> Any:
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.provider import KasAuthProvider

    # allow_env_api_key=False: an ambient KIRO_API_KEY must never stand in for the
    # owner's sign-in.
    return KasAuthProvider(default_token_store(), allow_env_api_key=False)


async def read_lease_sign_in(
    rejected: Optional[str] = None, *, provider: Optional[Any] = None
) -> LeaseSignIn:
    """The Crew's sign-in for a lease call, refreshed as needed.

    *rejected* is a bearer the lease service just answered HTTP 401: if the store
    still holds it, it is refreshed now. Raises :class:`LeaseCredentialError`.
    """
    from kiro_crew.auth.provider import NotAuthenticated
    from kiro_crew.auth.refresh import IdentitySignedOut, RefreshBlocked, RefreshRejected

    if provider is None:
        provider = _default_provider()
    try:
        token = await provider.current(rejected_access_token=rejected)
    except (NotAuthenticated, IdentitySignedOut):
        raise LeaseNotSignedIn("the Crew is not signed in to Kiro") from None
    except (RefreshRejected, RefreshBlocked):
        # A sign-in whose refresh is refused or cannot start: only signing in again helps.
        raise LeaseSignInCannotHost("the Crew is not signed in to Kiro") from None
    except Exception as exc:  # noqa: BLE001 - a transient refresh failure; type only
        raise LeaseCredentialError(
            f"the Kiro sign-in could not be refreshed ({type(exc).__name__})"
        ) from None
    if token.identity not in PERSONAL_OWNER_IDENTITIES:
        raise LeaseSignInCannotHost(
            "the Crew's Kiro sign-in can't host a personal Crew; sign in with IAM "
            "Identity Center or your organization's identity provider, and sign out of "
            "Builder ID or any social sign-in on this Crew"
        )
    # The stored profile itself, never kas_profile_arn's fixed Builder ID value.
    profile_arn = token.profile_arn or ""
    if not profile_arn.strip():
        raise LeaseSignInCannotHost("the Crew's Kiro sign-in names no Kiro profile")
    if is_govcloud_arn(profile_arn.strip()):
        raise LeaseSignInCannotHost("the relay has no GovCloud Region")
    bearer = (token.access_token or "").strip()
    if not bearer or not all(33 <= ord(ch) < 127 for ch in bearer):
        raise LeaseCredentialError("the Kiro sign-in's token must be one line of printable ASCII")
    # As the relay viewer does: the header follows the sign-in's auth method.
    token_type = TOKEN_TYPE_EXTERNAL_IDP if token.auth_method == "external_idp" else None
    return LeaseSignIn(bearer=bearer, token_type=token_type, profile_arn=profile_arn.strip())


def stored_sign_in_can_host() -> bool:
    """Whether the stored sign-in could own a personal Crew. BLOCKING.

    A plain read of the sign-in vault for a caller with no running relay (the
    terminal's status): no refresh and no request. So a sign-in whose refresh
    would be refused still reads as able. An entry the vault cannot open reads
    as no sign-in, as it does for the lease; a read that raises reads as able.
    """
    from kiro_crew.auth.bridge import default_token_store

    try:
        token = default_token_store().resolve()
    except Exception:  # noqa: BLE001 - a status read must not fail on the vault
        return True
    if token is None or token.identity not in PERSONAL_OWNER_IDENTITIES:
        return False
    profile_arn = (token.profile_arn or "").strip()
    return bool(profile_arn) and not is_govcloud_arn(profile_arn)
