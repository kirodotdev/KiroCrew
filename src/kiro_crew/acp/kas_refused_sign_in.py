"""A prompt Kiro refused while the person's sign-in is valid.

KAS words a refused credential, an account with no working subscription and a token
refused before its expiry with one sentence, so the frame alone cannot say "signed
out". On the Crew-owned route Crew can ask: it renews the served token once
(:func:`kiro_crew.acp.kas_host_auth.sign_in_refused`) and the answer decides.

- The renewal is refused, or nothing is stored: the error stays as it was, with the
  sign-in card.
- Crew now holds another token than the engine was served: ``credential_reload`` sends
  the turn down the one reset-and-run-again path every surface has. The engine keeps
  the token it was served, so only a new process draws the new one.
- Anything else, a renewed token refused as well included: a terminal error that says
  the person is signed in.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.credential_errors import KIRO_REFUSED_TEXT

#: How long a token drawn after a refusal is not renewed again when it is refused too:
#: long enough for the retried turn's engine to start and ask.
RENEWED_TOKEN_SECS = 120.0

#: Digests of the tokens a refusal led to, with when. Process-wide, as the vault is, so
#: chats refused together make one renewal.
_renewed_at: dict[str, float] = {}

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
    now = time.monotonic()
    for digest in [d for d, at in _renewed_at.items() if now - at > RENEWED_TOKEN_SECS]:
        del _renewed_at[digest]
    retry = False
    if served is None or served not in _renewed_at:
        bundle = bool(getattr(getattr(runtime, "kas_spawn_route", None), "bundle", False))
        if await kas_host_auth.sign_in_refused(served, bundle=bundle):
            return None
        try:
            answer = await kas_host_auth.answer_get_access_token(bundle=bundle)
        except kas_host_auth.HostAuthCallbackError:
            return None  # No live token to call the person signed in on.
        current = kas_host_auth.token_digest(answer["accessToken"])
        retry = current != served
        if retry:
            _renewed_at[current] = time.monotonic()
    request_id = _REQUEST_ID_TAIL.search(str(err))
    refused = AcpError(
        KIRO_REFUSED_TEXT + (request_id.group(0) if request_id else ""),
        transient=False,
        code=err.code,
        user_worded=True,
    )
    refused.signed_in_refused = True
    refused.credential_reload = retry
    refused.raw_detail = err.raw_detail
    return refused
