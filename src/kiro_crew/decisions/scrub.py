"""Own decision-request egress scrubbing."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any

from kiro_crew import credential_patterns as _cred
from kiro_crew.config.sections import DECISION_PROVIDER_MODEL_DEFAULT
from kiro_crew.decisions.scan_text import (
    MAX_UNCLIPPED_SCAN_CHARS,
    UnreadDepthError,
    scan_texts,
    sendable,
)
from kiro_crew.decisions.types import Question, is_model_id, question_texts

logger = logging.getLogger("kiro_crew.decisions.gate")

ERROR_SCRUBBED_CREDENTIAL = "scrubbed:credential"
ERROR_SCRUBBED_URL = "scrubbed:exfiltration-url"
ERROR_SCRUBBED_SCAN_FAILED = "scrubbed:scan-failed"
#: The unclipped text was longer than :data:`MAX_UNCLIPPED_SCAN_CHARS`, so it was
#: not scanned, or a string held more levels of escaping than the scan undoes
#: (``scan_text.MAX_LEVELS``). Its own category so neither reads as a scanner fault.
ERROR_SCRUBBED_SCAN_BOUND = "scrubbed:scan-bound"
#: ``provider.model`` is not a model id (``types.MODEL_ID_RE``). The field is in
#: the agent-writable config and goes on the wire verbatim, so anything but a
#: short identifier is refused as an egress channel, not sent as a model name.
ERROR_SCRUBBED_MODEL = "scrubbed:provider-model"

#: The categories that mean nothing was sent; a row's ``scrubbed`` flag is
#: membership here rather than a prefix match.
SCRUB_ERRORS = (
    ERROR_SCRUBBED_CREDENTIAL,
    ERROR_SCRUBBED_URL,
    ERROR_SCRUBBED_SCAN_FAILED,
    ERROR_SCRUBBED_SCAN_BOUND,
    ERROR_SCRUBBED_MODEL,
)

#: Credential spellings refused locally, before the canonical scanner. Compiled
#: here because ``credential_patterns`` exports pattern SOURCE strings. This is the
#: scrubber-side AWS spelling, not the wider redaction one, and not the whole of
#: the scrub: ``VENDOR_TOKEN_PATTERNS`` carries a generic ``sk-`` form that
#: ``redact_credentials`` does not, which is why both run. The shape-only JWT
#: spelling is left to ``redact_credentials``, which counts a hit only when its
#: header is a JSON object, so a state naming ``honeyJar.atlassian.net`` passes.
_CREDENTIAL_RE = re.compile(
    "|".join([_cred.AWS_KEY_ID] + [frag for _label, frag in _cred.VENDOR_TOKEN_PATTERNS])
)


def scrub_reason(
    state: dict | str,
    questions: list[Question],
    *,
    model: str = DECISION_PROVIDER_MODEL_DEFAULT,
    unclipped: str = "",
) -> str | None:
    """A :data:`SCRUB_ERRORS` category, or ``None`` when the request may be sent.

    The model id (agent-writable config) is bounded to an identifier first. Then the
    local regex, then both canonical scanners over state, questions and model, each
    string as written and with its JSON escapes undone (``scan_text.scan_texts``); any
    warning, or a scanner that fails, refuses the whole request. The reason is a
    category, never the matched text, which would put the credential into the log.

    *unclipped* is scanned but never sent: the text a point clipped to build *state*,
    since a credential cut in half matches no pattern yet would still go on the wire.
    Text longer than :data:`MAX_UNCLIPPED_SCAN_CHARS` refuses unread, and so does a string
    escaped too deep to read: :func:`decide` takes those out first (:func:`_readable`).

    The credential pass runs under ``redaction_switch.always_scan``: a chat turn's
    points run inside its CHAT seam, where the redaction setting would skip the pass,
    and the decision model is not the owner.
    """
    if not is_model_id(model):
        return ERROR_SCRUBBED_MODEL
    if len(unclipped) > MAX_UNCLIPPED_SCAN_CHARS:
        return ERROR_SCRUBBED_SCAN_BOUND
    try:
        for text in scan_texts(state, questions, model, unclipped):
            reason = _text_scrub_reason(text)
            if reason is not None:
                return reason
    except UnreadDepthError:
        return ERROR_SCRUBBED_SCAN_BOUND
    except Exception:
        logger.warning("decisions: the state could not be read; refusing it")
        return ERROR_SCRUBBED_SCAN_FAILED
    return None


def _readable(
    state: dict | str, questions: list[Question], unclipped: str
) -> tuple[dict | str, list[Question], str, str | None]:
    """The request as it can be scanned and sent, and a refusal when it cannot.

    A string escaped deeper than the scan reads can come from anyone whose text a point
    sends, so it takes only itself out (``scan_text.sendable``).
    """
    if len(unclipped) > MAX_UNCLIPPED_SCAN_CHARS:
        return state, questions, unclipped, ERROR_SCRUBBED_SCAN_BOUND
    try:
        return (*sendable(state, questions, unclipped), None)
    except Exception:
        logger.warning("decisions: the state could not be read; refusing it")
        return state, questions, unclipped, ERROR_SCRUBBED_SCAN_FAILED


def _text_scrub_reason(text: str) -> str | None:
    """:func:`scrub_reason` for one text."""
    if _CREDENTIAL_RE.search(text) is not None:
        return ERROR_SCRUBBED_CREDENTIAL
    try:
        from kiro_crew.security.redaction import redact_credentials
        from kiro_crew.security.redaction_switch import always_scan

        with always_scan():
            _cleaned, warnings = redact_credentials(text)
    except Exception:
        logger.warning("decisions: credential scan failed; refusing the state")
        return ERROR_SCRUBBED_SCAN_FAILED
    if warnings:
        return ERROR_SCRUBBED_CREDENTIAL
    try:
        # The blocking scan, not the redaction pass: a URL is judged here, never rewritten.
        from kiro_crew.security import scan_exfiltration_urls

        flagged = scan_exfiltration_urls(text)
    except Exception:
        logger.warning("decisions: exfiltration URL scan failed; refusing the state")
        return ERROR_SCRUBBED_SCAN_FAILED
    return ERROR_SCRUBBED_URL if flagged else None


def _encodable(state: dict | str, questions: list[Question]) -> tuple[dict | str, list[Question]]:
    """The request with no half of a surrogate pair in it (``credential_cut.well_formed``).

    A request body is UTF-8, which cannot hold one, so one such character in a page's
    text, a turn or a skill's name would fail the whole decision. A request with none,
    which is nearly every one, is returned as it is."""
    import json

    from kiro_crew.credential_cut import each_string, well_formed

    texts = [json.dumps(state, ensure_ascii=False, default=str)]
    texts += [text for question in questions for text in question_texts(question)]
    if all(well_formed(text) is text for text in texts):
        return state, questions

    def fixed(value: Any) -> Any:
        # A question's option and its rubric keep one name, so no alias here.
        if isinstance(value, dict):
            return {fixed(k): fixed(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fixed(v) for v in value]
        return well_formed(value) if isinstance(value, str) else value

    rebuilt = [replace(q, **{k: fixed(v) for k, v in vars(q).items()}) for q in questions]
    return each_string(state, well_formed), rebuilt
