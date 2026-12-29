"""A prompt Kiro refused while the person's sign-in is valid.

KAS words a refused credential, an account with no working subscription and a token
refused before its expiry with one sentence, so the frame alone cannot say "signed
out". On the Crew-owned route Crew can ask: it renews the served token once
(:func:`kiro_crew.acp.kas_host_auth.sign_in_refused`) and the answer decides.

- The chosen Kiro profile was deleted (``acp.kas_refused_profile``): a terminal error that
  says so, before any renewal, since no token opens it.
- The renewal is refused, or nothing is stored: the error stays as it was, with the
  sign-in card.
- The organization's own rule refused the renewal, or no live token is left and its renewal
  only failed for now: a terminal error that says so, with no sign-in card.
- Crew now holds another token than the engine was served: ``credential_reload`` sends
  the turn down the one reset-and-run-again path every surface has. This engine did
  not ask for a new token, so a new process draws it.
- Anything else, a renewed token refused as well included: a terminal error that says
  the person is signed in.

An engine that asks for the renewal itself (``forceRefresh``) has made the one renewal:
its new token is recorded here too, so a refusal of it is terminal at once.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.credential_errors import KIRO_PROFILE_GONE_TEXT, KIRO_REFUSED_TEXT
from kiro_crew.edition_locks import runtime_fabric_on

#: How long a token drawn after a refusal is not renewed again when it is refused too:
#: long enough for the retried turn's engine to start and ask. Holds for a renewal Crew
#: made and for one an engine asked for.
RENEWED_TOKEN_SECS = 120.0

#: Digests of the tokens a refusal led to, with when. Process-wide, as the vault is, so
#: chats refused together make one renewal.
_renewed_at: dict[str, float] = {}


def note_renewed(digest: str) -> None:
    """Record a token drawn after a refusal. The first record keeps its time, so later
    engines served the same token do not hold off its renewal for longer."""
    if not renewed_lately(digest):
        _renewed_at[digest] = time.monotonic()


def renewed_lately(digest: str | None) -> bool:
    """Whether *digest* is a token a refusal led to within :data:`RENEWED_TOKEN_SECS`."""
    now = time.monotonic()
    for old in [d for d, at in _renewed_at.items() if now - at > RENEWED_TOKEN_SECS]:
        del _renewed_at[old]
    return digest is not None and digest in _renewed_at


_REQUEST_ID_TAIL = re.compile(r" \(request_id: [0-9a-fA-F-]+\)$")


async def raise_prompt_error(
    runtime: object, error: object, available_models: Sequence[str] | None, *, backend: str
) -> None:
    """``kas_machine.raise_turn_error`` for a prompt's answer, with a sign-in refusal
    checked against Crew's own sign-in first."""
    from kiro_crew.agent_sdk.kas_machine import raise_turn_error

    try:
        raise_turn_error(runtime, error, available_models, backend=backend)
    except AcpError as err:
        checked = await _checked(runtime, err)
        if checked is None:
            raise
        # No cause chain: the sign-in tags on *err* must not reach any reader.
        raise checked from None


def _not_renewed(err: AcpError, *, organization_blocked: bool) -> AcpError:
    """The error for a renewal that failed without a refusal, with no live token left."""
    from kiro_crew.agent_sdk.host_auth import renewal_failure

    text, tag = renewal_failure(organization_blocked)
    later = AcpError(text, transient=False, code=err.code, user_worded=True)
    setattr(later, tag, True)
    later.raw_detail = err.raw_detail
    return later


async def _checked(runtime: object, err: AcpError) -> AcpError | None:
    """The error to raise in place of *err*, or None to keep it."""
    # ``is True``: only a KAS engine that draws its token from Crew can be checked here.
    if err.auth_required is not True or getattr(runtime, "_kas_host_auth", False) is not True:
        return None
    from kiro_crew import workload_identity
    from kiro_crew.acp import kas_host_auth

    if workload_identity.active():
        return None  # No person's sign-in is involved.
    served: str | None = getattr(runtime, "_kas_served_token_digest", None)
    # Deferred: kiro_crew.auth pulls the ``cryptography`` wheel (kas_host_auth).
    from kiro_crew.acp.kas_refused_profile import profile_gone
    from kiro_crew.auth.bridge import default_token_store

    if await profile_gone(default_token_store(), served):
        gone = _refused(err, KIRO_PROFILE_GONE_TEXT)
        gone.kiro_profile_gone = True
        return gone
    retry = False
    if not renewed_lately(served):
        bundle = bool(getattr(getattr(runtime, "kas_spawn_route", None), "bundle", False))
        try:
            if await kas_host_auth.sign_in_refused(served, bundle=bundle):
                return None
            answer = await kas_host_auth.answer_get_access_token(bundle=bundle)
        except kas_host_auth.HostSignInNotRenewed as exc:
            return _not_renewed(err, organization_blocked=exc.organization_blocked)
        except kas_host_auth.HostAuthCallbackError:
            return None  # No live token to call the person signed in on.
        current = kas_host_auth.token_digest(answer["accessToken"])
        retry = current != served
        if retry:
            note_renewed(current)
            if runtime_fabric_on():
                from kiro_crew.acp.kas_refused_engines_fabric import close_to_new_chats

                close_to_new_chats(runtime, served)
    refused = _refused(err, KIRO_REFUSED_TEXT)
    refused.credential_reload = retry
    return refused


def _refused(err: AcpError, text: str) -> AcpError:
    """*text* as the terminal error of a refusal under a valid sign-in."""
    request_id = _REQUEST_ID_TAIL.search(str(err))
    refused = AcpError(
        text + (request_id.group(0) if request_id else ""),
        transient=False,
        code=err.code,
        user_worded=True,
    )
    refused.signed_in_refused = True
    refused.raw_detail = err.raw_detail
    return refused
