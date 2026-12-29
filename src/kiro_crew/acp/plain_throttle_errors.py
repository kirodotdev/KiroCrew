"""A provider's HTTP 429 relayed in plain words, read only in its throttle form.

A harness that relays the provider's 429 in plain words carries no other throttle
token: HTTP 429's reason phrase "Too many requests", Bedrock's token-rate "Too many
tokens" (Claude Code: "API Error: 429 Too many tokens, please wait before trying
again."), and "rate-limited" / "rate limits" (GitHub Copilot). The same words also
appear in refusals a retry cannot fix: a size ("prompt has too many tokens"), an
explicit 400 or 401, a day-scale window ("too many requests today") or a spent or
blocked allowance. So this module reads them only in their throttle form, and
``transport_errors_classification._throttle_match`` reads them only where the auth
and session-expiry branches claim nothing.
"""

from __future__ import annotations

import re

# "too many tokens" after a 429 or before "please wait" / "per second|minute";
# "rate-limited" after "been|being|are|is|get"; "too many requests" not followed
# by a size.
_RE_THROTTLE_PLAIN = re.compile(
    r"\b(?:rate.?limits\b|(?:been|being|are|is|was|were|get|got|getting)\s+rate.?limited\b"
    r"|429\s+too\s+many\s+tokens\b"
    r"|too\s+many\s+tokens(?=,?\s*please\s+wait\b|\s+per\s+(?:second|minute)\b)"
    r"|too\s+many\s+requests\b(?!\s*:\s*(?:size|total\s+number)\b"
    r"|\s+in\s+(?:the|this|your)\s+(?:prompt|request|batch|input)\b))",
    re.IGNORECASE,
)
# A window of a day or longer, or a spent or blocked allowance, does not clear
# within a retry.
_RE_THROTTLE_PLAIN_SKIP = re.compile(
    r"\b(?:days?|daily|today|24\s+hours?|weeks?|weekly|months?|monthly|years?|yearly|annual"
    r"|quota\s+exceeded|used\s+all\s+of"
    r"|credit\s+balance|suspended|blocked|permanently)\b",
    re.IGNORECASE,
)
# Any standalone 4xx number other than 429 ("API Error: 400", "{"status": 403}",
# "HTTP/1.1 409 Conflict", "limit: 400") turns the plain-word reading off, so the
# frame reads by the other branches alone. A stray number that is no status
# ("retry after 400-800 ms") costs that frame its retry, never its class.
_RE_4XX_NOT_429 = re.compile(r"\b4(?!29)\d\d\b")


def plain_word_throttle(haystack: str) -> re.Match[str] | None:
    """The plain-word 429 in *haystack*, or None when there is none or the frame
    also carries a 4xx number other than 429 or a day-scale or spent-allowance
    word. Auth and session expiry are the caller's to rule out."""
    match = _RE_THROTTLE_PLAIN.search(haystack)
    if match is None or _RE_4XX_NOT_429.search(haystack):
        return None
    return None if _RE_THROTTLE_PLAIN_SKIP.search(haystack) else match
