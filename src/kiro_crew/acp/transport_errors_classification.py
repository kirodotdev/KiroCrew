"""Which provider failures a retry can fix, read off one shared pattern set.

Holds the patterns a harness's error text is matched against (throttle, auth and
session expiry, connection, the 5xx family, a spent usage limit, and the structural
refusals), the retry verdict :func:`_is_transient_raw_error` takes from a raw JSON-RPC
error, :func:`classify_provider_error`, which names the same failure for any other
reader, and :func:`is_auth_failure_output`, which reads the auth vocabulary off a
child's stderr. ``transport_errors`` words its user-facing message and tags its
exceptions from these same patterns, so the message, the tags and the retry decision
are always taken from one reading of the same text.

``kiro_crew.acp.transport_errors`` is a mirror facade over this module
(:mod:`kiro_crew._facade_mirror`) and stays the import path callers use: it binds every
name defined here, and a patch of one through it reaches this module's code too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from kiro_crew.acp.image_dimension_wedge import is_many_image_dimension
from kiro_crew.acp.image_input_unsupported import is_model_image_input_unsupported
from kiro_crew.acp.malformed_request_errors import (
    _RE_MALFORMED_REQUEST,
    is_adapter_invalid_json_body,
)
from kiro_crew.acp.oversized_request_errors import (
    _RE_ADAPTER_INPUT_TOO_LONG,
    _RE_OVERSIZED_REQUEST,
    _is_request_size_exceeded,
)
from kiro_crew.acp.plain_throttle_errors import _RE_4XX_NOT_429, plain_word_throttle
from kiro_crew.acp.proxy_refusal import _is_proxy_refusal, drop_proxy_refusal_lines
from kiro_crew.acp.structured_error_data import _RE_KAS_NETWORK_ERROR, provider_data_text
from kiro_crew.acp.transport_errors_model import (
    _RE_MODEL_TEMP_UNAVAILABLE,
    _RE_MODEL_UNAVAILABLE,
    _model_is_unentitled,
)
from kiro_crew.credential_errors import is_credential_propagation_delay

# Auth failure on stderr is detected during spawn/prompt so we can raise
# AcpAuthRequired (non-retryable) instead of churning through the retry ladder.
# The detector is `is_auth_failure_output` below; there is deliberately no
# separate "not logged in" pattern here: `_RE_SESSION_EXPIRED` already carries
# that wording alongside the rest of the auth vocabulary, and a second, narrower
# copy would let the spawn path miss every expiry that does not use the banner's
# exact words.
#
# The DETECTION lives here; the MESSAGE does not. What an operator must do to sign
# a harness back in is a property of that harness, so every raise site reads
# `host_auth.signed_out_message(backend)` instead of a literal in this module: a
# literal `kiro-cli login` is wrong for a harness that signs in through its own
# credential file.


# ── Transient-error classification (shared by _format_acp_error and
# _is_transient_raw_error) ──
#
# Single source of truth for "is this ACP backend error a momentary,
# retry-worthy hiccup?". The user-facing message formatter AND the
# retry-eligibility classifier both key off these patterns, so the two can
# never drift again: otherwise the formatter could rewrite a generic 5xx into a
# friendly string the marker-based retry classifier does not recognise, silently
# preventing the retry from firing.
#
# Scopes mirror _format_acp_error's if/elif chain: model-unavailable matches
# the provider `data` field only (it extracts the model name from a structured
# string); throttle, auth, and the 5xx family match the combined
# `data + message` haystack so a 5xx token in either field is caught.
_RE_THROTTLE_NAMED = re.compile(
    r"\b(ThrottlingException|TooManyRequestsException|ServiceQuotaExceededException)\b"
)
_RE_THROTTLE_GENERIC = re.compile(r"\b(rate.?limit|throttl(?:e|ed|ing))\b", re.IGNORECASE)


_RE_AUTH = re.compile(
    r"\b(AccessDenied(?:Exception)?|UnauthorizedException|ExpiredToken(?:Exception)?"
    r"|InvalidSignatureException|UnrecognizedClientException)\b"
)
_5XX_SEP = r"[ \t_-]?"
_RE_5XX_NAMED = re.compile(
    rf"\b(internal{_5XX_SEP}server{_5XX_SEP}error|internal{_5XX_SEP}failure"
    rf"|service{_5XX_SEP}unavailable(?:{_5XX_SEP}exception)?"
    rf"|dispatch{_5XX_SEP}failure|connection{_5XX_SEP}reset(?:{_5XX_SEP}error)?"
    rf"|overloaded{_5XX_SEP}errors?)\b",
    re.IGNORECASE,
)
# "API Error:" is the claude-agent-acp seam's status prefix: Anthropic's overload
# answer arrives as "API Error: 529 {...overloaded_error...}", and once Claude
# Code's own retries are spent as "API Error: Repeated 529 Overloaded errors",
# which the named "overloaded error" token above catches. "status:" is Codex's
# spelling once its own retries are spent ("exceeded retry limit, last status:
# 502 Bad Gateway"): for 502 and 504 the code is that frame's only 5xx signal. The
# colon spelling counts only in a frame with no 4xx number other than 429
# ("status: 401 then upstream status: 502" reads by the other branches alone).
_RE_5XX_STATUS = re.compile(
    r"(?:HTTP|status|API\s+Error:)\s*(?:code\s*)?(?:50[0234]|529)\b"
    rf"|\A(?![\s\S]*?(?:{_RE_4XX_NOT_429.pattern}))[\s\S]*?"
    r"\bstatus:\s*(?:code\s*)?(?:50[0234]|529)\b",
    re.IGNORECASE,
)
_RE_CONNECTION = re.compile(
    r"\bE(?:CONNREFUSED|CONNRESET|CONNABORTED|TIMEDOUT|PIPE|HOSTUNREACH|AI_AGAIN"
    r"|NETUNREACH)\b"
    r"|\bsocket hang ?up\b"
    r"|\bfetch failed\b"
    r"|\bconnection (?:refused|reset|closed|error|timed ?out)\b",
    re.IGNORECASE,
)
# Connector-level failures that never produced a provider answer: the network
# path dropped. They also match _RE_5XX_NAMED, so the formatter and classifier
# both check this before the 5xx family (connection card, connection verdict).
_RE_CONNECTOR_FAILURE = re.compile(
    rf"\b(?:dispatch{_5XX_SEP}failure|connection{_5XX_SEP}reset(?:{_5XX_SEP}error)?)\b",
    re.IGNORECASE,
)
# Genuine retry hint only. "response stream" is deliberately NOT matched here,
# because that would make this branch a catch-all: kiro-cli wraps EVERY mid-stream
# provider failure as "Encountered an error in the response stream: <real cause>",
# so the wrapper prefix alone — present on quota exhaustion, validation errors,
# anything — would classify the error as a momentary 5xx, tell the user to retry,
# and DISCARD the real cause. A monthly-usage-limit rejection would surface as
# "The model backend hit a transient error (HTTP 5xx)" and burn the retry ladder.
# The wrapper is a transport envelope, not a signal about the failure inside it;
# classification reads the inner detail (see _provider_detail).
#
# The hint wordings are PROVIDER-scoped, so onboarding a backend means auditing
# this alternation. "please try again" is Kiro/Bedrock. "try your request again"
# is the claude-agent-acp seam's generic upstream 500 ("Internal error: API
# Error: The system encountered an unexpected error during processing. Try your
# request again." with data {'errorKind': 'unknown'}): that frame carries no
# named exception and no HTTP status token, so its retry hint is the ONLY
# transient signal in it, and without this token the momentary blip reached the
# user as a terminal error card and the backoff ladder never engaged.
_RE_5XX_HINT = re.compile(r"(please try again|try your request again)", re.IGNORECASE)
# Session expiry, by HTTP status. An expired session is rejected with 401/403,
# and nothing else in this module recognised those codes: the error fell through
# to the 5xx family (a co-occurring DispatchFailure/ConnectionReset from the
# aborted request is enough to match) and the user was told to retry or switch
# models, neither of which can succeed against an expired login. Status is the
# primary signal because the rejection carries no explanatory wording.
_RE_AUTH_STATUS = re.compile(r"(?:HTTP|status)\s*(?:code\s*)?(?:401|403)\b", re.IGNORECASE)
# Session expiry by wording, KAS's ``SignInRequiredError`` errorType (no sign-in at
# all), and KAS's fixed AccessDeniedError text for a refused credential (no status);
# Bedrock's named exceptions belong to _RE_AUTH.
_RE_SESSION_EXPIRED = re.compile(
    r"\b(?:session\s+(?:has\s+)?expired|session\s+timed?\s*out|SignInRequiredError"
    r"|login\s+(?:has\s+)?expired|authentication\s+(?:has\s+)?expired"
    r"|not\s+logged\s+in|not\s+authenticated|not\s+signed\s+in"
    r"|re-?authenticate|login\s+required|auth(?:entication)?\s+required"
    r"|access\s+denied\.\s+please\s+check\s+your\s+authentication)\b",
    re.IGNORECASE,
)
# Credential REJECTED rather than expired. Switching the active Kiro account
# invalidates the credential a long-lived kiro-cli child still holds, and the
# upstream rejection reports only that the bearer token is invalid: it carries
# no status code and never uses expiry wording, so neither _RE_AUTH_STATUS nor
# _RE_SESSION_EXPIRED matches it and the failure reaches the user as the raw
# upstream string with no sign-in affordance. Grouped with session expiry
# because the remedy is identical — sign in again; no retry can make a rejected
# credential valid. The gap between the two words is fenced to one sentence and
# one line so the pattern cannot span unrelated errors in a combined haystack.
_RE_INVALID_BEARER = re.compile(
    r"\b(?:bearer\s+token\b[^.\n]{0,80}?\binvalid|invalid\s+bearer\s+token)\b",
    re.IGNORECASE,
)


def _is_session_expired(haystack: str) -> bool:
    """True when the session credential is expired or rejected, not a backend fault.

    All three signals are terminal: retrying can neither refresh a login nor
    revive a credential the upstream has rejected. Checked before the 5xx family
    so an aborted request's transport error does not shadow the real cause.

    A line that :func:`_is_proxy_refusal` claims is left out first: a proxy's 403
    or 407 is the network refusing the request, not Kiro refusing the credential.
    """
    if _is_proxy_refusal(haystack):
        haystack = drop_proxy_refusal_lines(haystack)
    return bool(
        _RE_AUTH_STATUS.search(haystack)
        or _RE_SESSION_EXPIRED.search(haystack)
        or _RE_INVALID_BEARER.search(haystack)
    )


def _throttle_match(haystack: str) -> re.Match[str] | None:
    """The throttle token in *haystack*, or None: the one throttle test both
    readers and the formatter apply, at the same place in their precedence.

    A named exception or ``_RE_THROTTLE_GENERIC`` matches anywhere. A plain-word
    429 (:func:`plain_word_throttle`) is read ahead of the auth branches, so it
    answers None for any frame those branches claim: an auth exception or an
    expired session keeps its own verdict and wording.
    """
    match = _RE_THROTTLE_NAMED.search(haystack) or _RE_THROTTLE_GENERIC.search(haystack)
    if match is not None:
        return match
    if _RE_AUTH.search(haystack) or _is_session_expired(haystack):
        return None
    return plain_word_throttle(haystack)


def is_auth_failure_output(haystack: str) -> bool:
    """True when free-form kiro-cli output reports an auth failure.

    Companion to :func:`_is_session_expired` for output that is NOT a JSON-RPC
    error frame — i.e. whatever the CLI writes to stderr while starting up. It is
    the union of the two terminal auth families this module already recognises:
    ``_is_session_expired`` (401/403, expiry wording, rejected bearer token) and
    ``_RE_AUTH`` (the named service exceptions, which ``_is_session_expired``
    deliberately leaves to ``_RE_AUTH``). Both are terminal for the same reason —
    no retry refreshes a login — so for the single question "is this stderr an
    auth problem" they belong together.

    This exists because the two auth vocabularies had drifted apart by call path,
    not by intent. Everything above was reachable only from the error-frame path;
    the spawn / ``session/new`` path had its own detector matching the single
    literal banner ``not logged in``. Real expiry output does not use that
    wording — an expired bearer token produces ``AccessDeniedException: "Invalid
    token"`` and ``the bearer token included in the request is invalid`` — so the
    spawn path discarded an auth signal this module could already read, and the
    operator got a 90-second timeout instead of a sign-in prompt.

    Keeping one detector rather than widening the banner regex is the same
    anti-drift argument the module makes for its other shared patterns: a second
    vocabulary is what created the gap.

    :func:`kiro_crew.credential_errors.is_credential_propagation_delay` is the
    single carve-out: an auth-shaped rejection a retry DOES fix, so latching it
    would raise the explicitly non-retryable ``AcpAuthRequired`` and skip the
    ladder — and a cold-start burst is exactly when kiro-cli prints it on stderr.
    It lives in ``credential_errors.py``, not here, so consumers outside the ACP
    layer share the verdict without a fresh agent-SDK boundary import edge.
    """
    if is_credential_propagation_delay(haystack):
        return False
    return bool(_RE_AUTH.search(haystack)) or _is_session_expired(haystack)


# Account/plan capacity is EXHAUSTED — terminal. Distinct from a throttle: a
# throttle clears in seconds and a retry is the right move, whereas a spent
# allowance does not come back until it resets, so retrying only adds latency
# before the same rejection. Checked BEFORE the throttle branch because some
# limit messages also carry rate-limit-ish wording.
#
# A Claude seat (claude-agent-acp) does not go through Bedrock and words a spent
# allowance in Anthropic's terms, so the window names cover both vocabularies:
# monthly / daily / weekly, plus Anthropic's rolling SESSION limit and its
# "5-hour" (a.k.a. five-hour) spelling ("5-hour limit reached - resets <time>",
# "You've hit your session limit · resets <time>"). The reset clause is quoted
# verbatim by the formatter (_provider_detail), never parsed here. The window
# must be one of these NAMED spellings, not any word before "limit", so a genuine
# "hit your rate limit" stays a retryable throttle, not a terminal usage limit.
# Kiro's cap on paid overage ("You've reached your overage limit.") is a spent
# allowance too; "overage" alone, without "limit", is not. So is Codex's
# usageLimitExceeded refusal ("You've hit your usage limit."), which names the
# allowance itself instead of a window; it needs its "hit" or "reached", so a
# warning that a limit is near ("approaching your usage limit") is not one. z.ai
# words its spent window without "your" or "has been" ("Usage limit reached for
# 5 hour. Your limit will reset at ...").
_RE_USAGE_LIMIT = re.compile(
    r"\b(?:monthly|daily|weekly|session)\s+(?:usage\s+)?limit\b"
    r"|\boverage\s+limit\b"
    r"|\b(?:hit|reached)\s+your\s+usage\s+limit\b"
    r"|\b(?:5|five)[\s-]?hour\s+limit\b"
    r"|\busage\s+limit\s+(?:has\s+been\s+)?reached\b"
    r"|\b(?:MonthlyLimitError|FreeTierLimitExceeded)\b",
    re.IGNORECASE,
)
# kiro-cli's generic wrapper for a backend generation failure that died BEFORE
# the response stream was established (so no request_id, no error class, and
# none of the tokens above). Observed a case where data was exactly "Kiro
# failed to generate a response" while an independent gateway was
# simultaneously getting model-unavailable for the same model family. These
# pre-stream failures are overwhelmingly momentary capacity or rollout blips,
# so they are retry-worthy. Matched against the provider `data` field only
# (like model-unavailable): the phrase is a provider wrapper, never JSON-RPC
# boilerplate, and scoping to `data` keeps a stray echo in `message` from
# flipping an otherwise-terminal error.
_RE_GENERATE_FAILED = re.compile(r"failed to generate a response", re.IGNORECASE)
# kiro-cli's sibling wrapper for the same class of backend failure, observed
# AFTER tool results had landed and carrying a request_id: "The service failed
# to process the request (request_id: ...)". Same momentary-blip reasoning and
# the same `data`-only scoping as _RE_GENERATE_FAILED; kept as its own pattern
# so the two branches can word their guidance for the moment each one fails.
_RE_PROCESS_FAILED = re.compile(r"failed to process the request", re.IGNORECASE)

# kiro-cli's deterministic context-window rejection. It can arrive before the
# first model event, when a custom agent's prompt, resources, and MCP schemas
# already fill the window, or mid-conversation, when accumulated history does.
# The same native session cannot shrink the envelope it was rejected on, so
# replaying there reproduces the rejection; only a fresh session or a smaller
# always-loaded set can succeed.
_RE_CONTEXT_WINDOW_OVERFLOW = re.compile(r"\bcontext window overflowed\b", re.IGNORECASE)

# Kiro's image validator rejects either the machine reason or its typed wrapper.
# The wrapper is the only stable token present in some ACP error data, while the
# machine reason appears in kiro-cli's own log. Both mean the identical
# conversation payload will be rejected again until the offending current image
# is removed or native image history is dropped.
_RE_IMAGE_FORMAT_UNSUPPORTED = re.compile(
    r"(?:IMAGE_FORMAT_UNSUPPORTED|ImageValidationError|Could not process image)",
    re.IGNORECASE,
)


def _is_transient_raw_error(error: object, available_models: Sequence[str] | None = None) -> bool:
    """True iff a raw ACP JSON-RPC ``error`` is a retryable transient backend
    failure (Bedrock 5xx / throttle / model-unavailable rollout) rather than an
    auth/validation/unknown error that a retry cannot fix.

    Classifies from the RAW ``{code, message, data}`` — never the formatted
    user-facing string — so the retry decision is independent of message
    wording. :class:`AcpError` carries this verdict (``.transient``) to the
    retry layer (``llm_helpers``, ``chat_runner``). Precedence:
    unentitled-model(terminal) → usage-limit(terminal) →
    malformed-request(terminal) → adapter invalid-JSON-body(terminal) →
    context-window-overflow(terminal) →
    unsupported-image(terminal) → oversized-request(terminal) →
    adapter input-too-long(terminal) → request-size-exceeded(terminal) →
    model-unavailable → throttle →
    credential-propagation(transient) → auth(terminal) →
    session-expiry(terminal) → connection failure(transient) → generic 5xx /
    pre-stream generation failure → unknown(terminal). Every step mirrors
    :func:`_format_acp_error`'s if/elif order EXCEPT KAS's network ``errorType``
    (the formatter keeps KAS's own sentence for it) and the structural branches:
    that formatter checks malformed-request LAST and has no oversized-request
    branch at all (the provider's own sentence is shown verbatim), while this
    classifier deliberately hoists all three above the 5xx family so a
    co-occurring connector token or retry hint cannot rescue a payload the
    backend rejected for its shape or size
    (``test_terminal_branches_outrank_a_co_occurring_dispatch_failure`` checks the
    malformed-request branch this way; the oversized-request branch is untested). A frame
    carrying both wordings therefore reads as 5xx prose with a terminal verdict;
    only the verdict drives retries.

    *available_models* is this account's advertised set when the caller knows
    it. It only ever makes the verdict MORE conservative: a model the account
    was never offered is terminal instead of being retried to no purpose. Omit
    it and behaviour is unchanged from before this parameter existed.
    """
    if not isinstance(error, dict):
        return False
    data = provider_data_text(error)  # a structured `data` reads its prose from `message`
    message = str(error.get("message", "") or "")
    haystack = f"{data} {message}"
    if _model_is_unentitled(data, available_models):
        # Terminal: the account is not entitled to this model, so every retry
        # spends latency to reproduce the same rejection.
        return False
    if _RE_USAGE_LIMIT.search(haystack):
        # Terminal: the allowance is spent until it resets. Ahead of the throttle
        # check so limit wording that also reads as rate-limiting stays terminal.
        return False
    if _RE_MALFORMED_REQUEST.search(data):
        # Terminal: a payload rejected for its STRUCTURE will be
        # rejected identically on every retry, so there is no momentary fault to
        # wait out. Scoped to `data` (mirrors _format_acp_error) so a phrase
        # echo in the JSON-RPC `message` can't flip an unrelated error. Stated
        # explicitly and terminal-first (like _RE_USAGE_LIMIT) so the verdict is
        # intentional and self-documenting, not incidental to the False
        # fall-through, and so a future transient marker added below cannot
        # accidentally match malformed-request wording.
        return False
    if is_adapter_invalid_json_body(message):
        return False  # the claude adapter's unparsable body: the same history every time
    if is_many_image_dimension(data):
        # Terminal on this conversation: an image already in the native history
        # exceeds the provider's 2000px many-image cap, so replaying the same
        # history is refused identically every time. Recovery is to downscale the
        # offending images in place (session_image_repair), not to retry. Scoped
        # to `data` like its image siblings, and stated explicitly so a
        # co-occurring 5xx wrapper or retry hint cannot rescue a dimension verdict.
        return False
    if _RE_CONTEXT_WINDOW_OVERFLOW.search(data):
        # Terminal on this native session: its startup/turn envelope already
        # exceeds the model window, so replaying it reproduces the rejection.
        return False
    if _RE_IMAGE_FORMAT_UNSUPPORTED.search(data):
        # Terminal and structural: the validator rejected image data in this
        # exact conversation payload. A co-occurring generic 5xx wrapper must
        # not spend retries replaying the same unsupported bytes.
        return False
    if is_model_image_input_unsupported(data):
        # Terminal and structural: this model reads no images, so the same
        # history (which holds one) is refused identically on every retry.
        return False
    if _RE_OVERSIZED_REQUEST.search(data):
        # Terminal and structural: kiro-cli found no compaction round that could
        # make this request fit and did not alter the conversation on the way to
        # saying so, so the identical payload is refused identically on every
        # retry. Stated here because the sentence itself ends in "try again":
        # left to the unknown fall-through, a retry-hint pattern added below
        # could read a size verdict as a momentary blip.
        return False
    if _RE_ADAPTER_INPUT_TOO_LONG.search(message):
        # Terminal: the claude adapter re-sends the same oversized history on
        # every attempt and every model, so neither a retry nor the fallback
        # chain can make it fit. Stated explicitly so a 5xx token or retry hint
        # added to the same frame cannot rescue a size verdict.
        return False
    if _is_request_size_exceeded(data, message):
        # Terminal: the model service's byte cap refuses the same re-sent
        # history on every attempt. Stated explicitly for the same reason as the
        # adapter's overflow above.
        return False
    if _RE_MODEL_UNAVAILABLE.search(data):
        return True
    if _RE_MODEL_TEMP_UNAVAILABLE.search(data):
        # Nameless capacity rejection (kiro-cli >= 2.16 wording). Matched
        # against `data` only, like its named sibling above, so a phrase echo
        # in the JSON-RPC `message` can't flip an otherwise-terminal error.
        # No entitlement check is possible (the wording names no model), but
        # the bounded retry budget caps the cost if one ever slips through.
        return True
    if _throttle_match(haystack):
        return True
    if is_credential_propagation_delay(haystack):
        # Transient: the credential is valid, IAM has just not propagated it yet.
        # Checked BEFORE both auth branches below, which match this very frame
        # (UnrecognizedClientException, HTTP 403) and would return terminal.
        return True
    if _RE_AUTH.search(haystack):
        # Auth is terminal — a retry can't fix an expired/denied credential.
        return False
    if _is_session_expired(haystack):
        # Session expiry is terminal — retrying can't refresh an expired login.
        return False
    if (
        _RE_CONNECTION.search(haystack)
        or _RE_KAS_NETWORK_ERROR.search(haystack)
        or _is_proxy_refusal(haystack)
    ):
        # A temporary endpoint failure is safe for the bounded retry ladder.
        return True
    return bool(
        _RE_5XX_NAMED.search(haystack)
        or _RE_5XX_STATUS.search(haystack)
        or _RE_5XX_HINT.search(haystack)
        or _RE_GENERATE_FAILED.search(data)
        or _RE_PROCESS_FAILED.search(data)
    )


#: ``ProviderErrorClass.kind`` values, in the precedence
#: :func:`classify_provider_error` applies (first match wins).
PROVIDER_ERROR_USAGE_LIMIT = "usage_limit"
PROVIDER_ERROR_MALFORMED_REQUEST = "malformed_request"
PROVIDER_ERROR_MODEL_UNAVAILABLE = "model_unavailable"
PROVIDER_ERROR_THROTTLE = "throttle"
PROVIDER_ERROR_CREDENTIAL_PROPAGATION = "credential_propagation"
PROVIDER_ERROR_AUTH = "auth"
PROVIDER_ERROR_SESSION_EXPIRED = "session_expired"
PROVIDER_ERROR_CONNECTION = "connection"
PROVIDER_ERROR_HTTP_5XX = "http_5xx"
PROVIDER_ERROR_UNKNOWN = "unknown"


@dataclass(frozen=True)
class ProviderErrorClass:
    """One provider-error verdict: what the text says and whether a retry can help.

    ``kind`` is one of the ``PROVIDER_ERROR_*`` tokens; ``retryable`` is exactly
    the answer :func:`_is_transient_raw_error` gives for the same text, so the
    two can never disagree about a frame; ``matched`` is the token the pattern
    hit (for logs), never the whole message.
    """

    kind: str
    retryable: bool
    matched: str = ""

    @property
    def terminal(self) -> bool:
        return not self.retryable


def classify_provider_error(haystack: str, *, data: str | None = None) -> ProviderErrorClass:
    """Name the provider failure in *haystack* using this module's ONE pattern set.

    *haystack* is the message text (formatted or raw); *data* is the raw JSON-RPC
    ``error.data`` field when the caller has it (defaults to *haystack*), because
    the malformed-request and model-unavailable patterns are matched against the
    provider's own field only, never against a phrase echo in ``message``. The
    one exception is the claude adapter's invalid-JSON-body refusal, which only
    ever rides in ``message`` and is read from *haystack*, anchored at its start.

    Precedence mirrors :func:`_is_transient_raw_error` exactly: usage-limit →
    malformed-request → model-unavailable → throttle → credential-propagation →
    auth → session-expiry → connection (including a connector dispatch
    failure, which the formatter words as a 5xx, and KAS's network
    ``errorType``) → 5xx (named / status / retry
    hint) → unknown. ``unknown`` is terminal. This is the public face of the private
    ``_RE_*`` patterns: the dependency coordinator's ACP adapter and any other
    reader classify through it so a third copy of the vocabulary cannot drift.
    """
    text = haystack or ""
    data_field = text if data is None else data
    if _RE_USAGE_LIMIT.search(text):
        return ProviderErrorClass(PROVIDER_ERROR_USAGE_LIMIT, False, "usage limit")
    if _RE_MALFORMED_REQUEST.search(data_field) or is_adapter_invalid_json_body(text):
        return ProviderErrorClass(PROVIDER_ERROR_MALFORMED_REQUEST, False, "malformed request")
    if _RE_MODEL_UNAVAILABLE.search(data_field) or _RE_MODEL_TEMP_UNAVAILABLE.search(data_field):
        return ProviderErrorClass(PROVIDER_ERROR_MODEL_UNAVAILABLE, True, "model unavailable")
    match = _throttle_match(text)
    if match:
        return ProviderErrorClass(PROVIDER_ERROR_THROTTLE, True, match.group(0))
    if is_credential_propagation_delay(text):
        return ProviderErrorClass(
            PROVIDER_ERROR_CREDENTIAL_PROPAGATION, True, "credential propagation"
        )
    match = _RE_AUTH.search(text)
    if match:
        return ProviderErrorClass(PROVIDER_ERROR_AUTH, False, match.group(0))
    if _is_session_expired(text):
        return ProviderErrorClass(PROVIDER_ERROR_SESSION_EXPIRED, False, "session expired")
    match = (
        _RE_CONNECTION.search(text)
        or _RE_CONNECTOR_FAILURE.search(text)
        or _RE_KAS_NETWORK_ERROR.search(text)
    )
    if match:
        return ProviderErrorClass(PROVIDER_ERROR_CONNECTION, True, match.group(0))
    if _is_proxy_refusal(text):
        return ProviderErrorClass(PROVIDER_ERROR_CONNECTION, True, "proxy refusal")
    match = (
        _RE_5XX_NAMED.search(text)
        or _RE_5XX_STATUS.search(text)
        or _RE_5XX_HINT.search(text)
        or _RE_GENERATE_FAILED.search(data_field)
        or _RE_PROCESS_FAILED.search(data_field)
    )
    if match:
        return ProviderErrorClass(PROVIDER_ERROR_HTTP_5XX, True, match.group(0))
    return ProviderErrorClass(PROVIDER_ERROR_UNKNOWN, False)
