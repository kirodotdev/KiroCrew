"""Navigation panel — LLM-powered link summary resolution."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from aiohttp import web

from kiro_crew.dashboard.state import DashboardState
from kiro_crew.label_guard import looks_like_prose
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.platform import redact_log_via_context
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.session import BACKGROUND_KEY

if TYPE_CHECKING:
    from kiro_crew.dashboard.source_providers.contract import SourceRef

logger = logging.getLogger(__name__)

_LINK_SUMMARY_PROMPT = (
    "You are a link labeling agent. Given a list of URLs with their surrounding context from a chat conversation, "
    "generate a short descriptive label (3-8 words) for each URL.\n\n"
    "Rules:\n"
    "- Output one label per line, in the same order as the input\n"
    "- Each line should be ONLY the label text, nothing else\n"
    "- Be concise: 'Memory V2 Design Doc' not 'A document about the Memory V2 design'\n"
    "- For pull requests: include the feature name, e.g. 'Nav panel link labels PR'\n"
    "- For issues: include the topic, e.g. 'Login timeout on mobile'\n"
    "- If context is insufficient, use the URL type + ID as label, e.g. 'Issue 1234'\n\n"
    "{items}"
)


def _safe_url_for_prompt(url: str) -> str:
    """Strip query/fragment from URL before feeding to LLM to prevent prompt injection."""
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}{p.path}"


def _url_parses(url: str) -> bool:
    """Whether ``urlparse`` reads ``url``; it raises on a bracketed host that is no IP."""
    try:
        urlparse(url)
    except ValueError:
        return False
    return True


def _normalize_link(raw: object) -> dict[str, str]:
    """Coerce a raw link entry to ``{"url": str, "context": str}``.

    The nav panel posts arbitrary client JSON; a non-dict entry or a
    non-string ``url``/``context`` would raise (TypeError/AttributeError) inside
    prompt construction and surface as a 500. Normalizing at this
    boundary keeps downstream logic string-only, and is index-aligned with the
    input so the positional ``summaries`` response still lines up per link.
    """
    if not isinstance(raw, dict):
        return {"url": "", "context": ""}
    url = raw.get("url", "")
    ctx = raw.get("context", "")
    return {
        "url": url if isinstance(url, str) else "",
        "context": ctx if isinstance(ctx, str) else "",
    }


#: Most characters of a link's url and context the label prompt reads. The in-flight
#: key and the shared call are built from the same cut (``_bounded_link``), so
#: nothing they hold grows with the request.
_LINK_URL_MAX = 500
_LINK_CONTEXT_MAX = 300
_MAX_LINKS_PER_REQUEST = 20


def _bounded_link(link: dict) -> dict[str, str]:
    """The part of ``link`` the label prompt reads: its url and context, cut to their limits.

    Idempotent, so a link it already bounded comes back unchanged: the context is
    stripped before and after the cut.
    """
    return {
        "url": link.get("url", "")[:_LINK_URL_MAX],
        "context": link.get("context", "").strip()[:_LINK_CONTEXT_MAX].rstrip(),
    }


def _build_link_summary_prompt(links: list[dict]) -> str:
    """Build prompt for batch link summary generation."""
    items: list[str] = []
    for i, link in enumerate(links):
        bounded = _bounded_link(link)
        url = _safe_url_for_prompt(bounded["url"])
        ctx = bounded["context"]
        ctx_part = f"\n  Context: {ctx}" if ctx else ""
        items.append(f"{i + 1}. URL: {url}{ctx_part}")
    return _LINK_SUMMARY_PROMPT.format(items="\n".join(items))


# "auto" = inherit the session's governed default (run_bg_oneliner skips the
# override for auto). A hardcoded model id 400s on accounts/partitions that do
# not serve it.
_LINK_SUMMARY_MODEL = "auto"
#: Bound on one link-label call: the same 30 s the folder icon and folder
#: suggestion one-liners use.
_LINK_SUMMARY_TIMEOUT_SECS = 30.0
#: Link-label calls running now, keyed by their bounded links (``_bounded_link``), so
#: an identical request awaits the running call instead of starting another. An
#: entry is removed when its call ends; at most ``_LINK_SUMMARY_INFLIGHT_MAX``
#: distinct link sets run at once, and a request past that is answered without labels.
_LINK_SUMMARY_INFLIGHT: dict[tuple[tuple[str, str], ...], asyncio.Task[list[str]]] = {}
_LINK_SUMMARY_INFLIGHT_MAX = 8

#: Unspaced-script ceiling for the prose guard on a 3-8 word label. The prompt
#: teaches no character budget (the title's "~4-14 characters" hint is not sent
#: here), so a legitimate Thai or long-katakana label can run past the title's
#: 24; 48 keeps such a name while a refusal sentence still runs well past it.
_LINK_LABEL_MAX_UNSPACED_CHARS = 48

#: A leading list enumerator the model adds on its own ("1. ", "2) "). It is
#: stripped from the label; a numbered line is by definition a slot, never a
#: preamble -- see ``_resolve_link_summaries``.
_ENUMERATOR_RE = re.compile(r"^\d{1,2}[.)]\s+")

#: A list preamble the model adds before the labels, matched as a COMPLETE
#: phrase: "Here are the labels:", "Here are the labels for your links:",
#: "Labels:", "The following labels:", "Below are the labels:", "以下是标签：".
#: A whole-line phrase is required (not a shared first word) so a real label
#: that starts like one ("Label Printing Bug:", "API Reference Docs:") is never
#: taken for a preamble.
_PREAMBLE_RE = re.compile(
    r"^(?:"
    r"here(?:'s| is| are) (?:the |your )?labels?(?: for (?:the |your |each |these )?"
    r"(?:links?|urls?))?"
    r"|(?:the |your )?labels?"
    r"|(?:the )?following(?: labels?)?"
    r"|below (?:is|are) (?:the |your )?labels?"
    r"|\u4ee5\u4e0b(?:\u662f)?(?:\u94fe\u63a5)?\u6807\u7b7e"
    r")[:\uff1a]$",
    re.IGNORECASE,
)


#: Most characters of one label, the same cut a model-written label gets.
_LINK_LABEL_MAX_CHARS = 80

#: The word a parsed source link's label uses for its kind of object, by provider.
_CHANGE_KIND_WORDS = {
    "github": "pull request",
    "gitlab": "merge request",
    "bitbucket_server": "pull request",
}
#: Providers whose ref carries no identifier a person reads (a ServiceNow record
#: is named by its sys_id), so a label from the ref alone could not tell two of
#: their objects apart; the model labels them from the link's context.
_PROVIDERS_WITHOUT_A_READABLE_ID = frozenset({"servicenow"})


def _source_ref_link_label(ref: SourceRef) -> str | None:
    """A short label naming the object a parsed source link points at, or None.

    Built only from the parsed ref's fields, never from the raw URL text: the
    object's scope, a word for its kind and the provider's own identifier
    (``acme/widgets pull request #12``, ``Jira issue PROJ-7``). A label that runs
    past the cut drops its scope before it drops the identifier. None when the
    ref has no readable identifier, so the link goes to the model.
    """
    from kiro_crew.dashboard.handlers.source_providers import source_ref_label

    if ref.provider in _PROVIDERS_WITHOUT_A_READABLE_ID:
        return None
    if ref.provider == "jira":
        return f"Jira issue {source_ref_label(ref)}"
    if ref.provider == "linear":
        return f"Linear issue {source_ref_label(ref)}"
    if ref.kind == "change":
        kind_word = _CHANGE_KIND_WORDS.get(ref.provider, "change")
    else:
        kind_word = "issue"
    identified = f"{kind_word} {source_ref_label(ref)}"
    full_scope = (
        ref.project
        if ref.provider == "gitlab"
        else "/".join(part for part in (ref.owner, ref.repo) if part)
    )
    for scope in (full_scope, ref.repo):
        labeled = f"{scope} {identified}"
        if scope and len(labeled) <= _LINK_LABEL_MAX_CHARS:
            return labeled
    return identified[:_LINK_LABEL_MAX_CHARS]


def _parsed_link_labels(links: list[dict]) -> list[str | None]:
    """The label of each link the source-link parser accepts, else None, by position.

    A link the parser refuses (an unknown shape, a lookalike or unlisted host) and
    any failure while labeling one is None, so that link is labeled by the model.
    Every label gets the credential redaction and the cut a model label gets,
    redacted before it is cut so a cut cannot split a credential.
    """
    from kiro_crew.dashboard.handlers.source_providers import parse_source_url

    labels: list[str | None] = []
    for link in links:
        try:
            label = _source_ref_link_label(parse_source_url(link["url"]))
            if label:
                label = redact_credentials(label)[0][:_LINK_LABEL_MAX_CHARS]
            labels.append(label or None)
        except Exception:
            labels.append(None)
    return labels


async def _parsed_link_labels_off_loop(links: list[dict]) -> list[str | None]:
    """:func:`_parsed_link_labels` in one worker-thread pass over the whole batch.

    The host allowlists are refreshed first, as every async entry point that
    validates a URL does, so an allowlisted instance's link parses on a cold
    snapshot. The parser may run a registered provider's code, so it stays off
    the event loop. A failed refresh parses against the snapshot already held,
    and a failed parse leaves every link to the model.
    """
    from kiro_crew.dashboard.source_providers import hosts

    try:
        await hosts.ensure_gitlab_hosts_loaded()
    except Exception:
        logger.debug("Source-link host allowlist refresh failed", exc_info=True)
    try:
        return await asyncio.to_thread(_parsed_link_labels, links)
    except Exception:
        logger.warning("Parsing nav links as source links failed", exc_info=True)
        return [None] * len(links)


def _merge_link_labels(parsed: list[str | None], model_labels: list[str]) -> list[str]:
    """Each link's label by position: its parsed label, else the model's next one.

    The model was asked about the unparsed links only, in request order, so its
    labels fill the unparsed positions in that order; a missing one is ``""``.
    """
    remaining = iter(model_labels)
    return [label if label is not None else next(remaining, "") for label in parsed]


async def _shared_link_summaries(state: DashboardState, links: list[dict]) -> list[str]:
    """Labels for ``links``, sharing one running call among identical requests.

    The key and the call's input are the bounded links (``_bounded_link``), the
    fields the prompt reads, so an entry holds at most ``_LINK_URL_MAX +
    _LINK_CONTEXT_MAX`` characters per link however long the request's strings are.
    Labels are positional, so each waiter's labels line up with its own links. The
    call is shielded, so a request that goes away does not cancel it for the others.
    Its entry leaves ``_LINK_SUMMARY_INFLIGHT`` when it ends, however it ends.
    """
    bounded = [_bounded_link(link) for link in links]
    key = tuple((link["url"], link["context"]) for link in bounded)
    _prune_link_summaries_from_other_loops(asyncio.get_running_loop())
    task = _LINK_SUMMARY_INFLIGHT.get(key)
    if task is None:
        if len(_LINK_SUMMARY_INFLIGHT) >= _LINK_SUMMARY_INFLIGHT_MAX:
            raise RuntimeError("too many link-label calls in flight")
        task = asyncio.ensure_future(_resolve_link_summaries(state, bounded))
        _LINK_SUMMARY_INFLIGHT[key] = task

        def _forget(done: asyncio.Task[list[str]]) -> None:
            if _LINK_SUMMARY_INFLIGHT.get(key) is done:
                del _LINK_SUMMARY_INFLIGHT[key]

        task.add_done_callback(_forget)
    return list(await asyncio.shield(task))


def _prune_link_summaries_from_other_loops(loop: asyncio.AbstractEventLoop) -> None:
    """Drop link-label calls bound to a loop other than the running one.

    The map outlives its loop (an embedded gateway restart, or a test loop per
    test). A task whose loop was torn down never runs ``_forget``, so its entry
    would stay: an identical request would await it from the wrong loop, and it
    would count against ``_LINK_SUMMARY_INFLIGHT_MAX`` forever.
    """
    for key, task in list(_LINK_SUMMARY_INFLIGHT.items()):
        if task.get_loop() is not loop:
            del _LINK_SUMMARY_INFLIGHT[key]


async def _resolve_link_summaries(state: DashboardState, links: list[dict]) -> list[str]:
    """Generate summaries for a batch of links using the background session."""
    prompt = _build_link_summary_prompt(links)
    # Link labeling is a trivial classification task — run on the session's
    # governed default model (``_LINK_SUMMARY_MODEL`` is "auto") via the shared
    # background one-liner helper (denials are SEL-logged).
    text = await run_bg_oneliner(
        state.sessions,
        prompt,
        model=_LINK_SUMMARY_MODEL,
        sel_source="chat_nav",
        timeout=_LINK_SUMMARY_TIMEOUT_SECS,
    )

    # Parse: one label per line. The frontend merges the reply POSITIONALLY
    # (label i -> link i), so alignment matters as much as content.
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    results: list[str] = []
    for index, raw_line in enumerate(lines):
        ln, enumerated = _ENUMERATOR_RE.subn("", raw_line)
        if index == 0 and not enumerated and _PREAMBLE_RE.search(ln):
            # A list preamble ("Here are the labels:") is recognised as a
            # COMPLETE phrase with a closing colon (``_PREAMBLE_RE``) on an
            # unnumbered first line, and is not a slot, so it is dropped --
            # whatever the line count, because a model that adds a preamble can
            # also under-produce labels, and keeping the preamble as slot 1
            # would then shift every label while the endpoint's tail padding
            # cannot realign it. The phrase match is what protects real labels:
            # a colon alone would drop "API Reference Docs:", a shared first
            # word would drop "Label Printing Bug:". Nothing else is ever
            # dropped. Gate-side log line: context-aware redaction, so raw model
            # output never reaches the log.
            # Redact BEFORE truncating: a cut can split a credential so no
            # pattern matches the surviving fragment.
            shown = redact_log_via_context(ln)[:120]
            logger.info("Link summary reply opened with a preamble, dropping: %r", shown)
            continue
        ln, redacted_url = redact_exfiltration_urls(ln)
        ln, redacted_cred = redact_credentials(ln)
        if redacted_url or redacted_cred:
            sel().log_tool_invocation(
                session_key=BACKGROUND_KEY, tool_name="llm_output_redaction",
                source="chat_nav", outcome="redacted",
                metadata={"redacted_url": bool(redacted_url), "redacted_cred": bool(redacted_cred)},
            )
        if looks_like_prose(ln, max_unspaced_chars=_LINK_LABEL_MAX_UNSPACED_CHARS):
            # The model narrated instead of labeling ("I cannot access this
            # link."). The prompt is a list of URLs and the turn is tool-free,
            # so this is the same refusal the dashboard title discards; never
            # store it as a chip. The line still OCCUPIES its slot: an empty
            # label keeps every later label on its own link (the frontend
            # already treats "" as "no label"), whereas dropping it would
            # silently chip link i with link i+1's label for the session.
            # Gate-side log line: the context-aware, non-raising redactor, so a
            # host with a companion loaded is not scanned with the baseline pass.
            shown = redact_log_via_context(ln)[:120]
            logger.info("Link summary reply is prose, discarding: %r", shown)
            results.append("")
            continue
        results.append(ln[:_LINK_LABEL_MAX_CHARS])
    return results


async def api_chat_nav_resolve_links(request: web.Request) -> web.Response:
    """POST /api/chat/nav/resolve-links — batch resolve link summaries.

    Source links (pull requests, issues, tickets) are labeled from their parsed
    ref; the rest share one LLM call.
    """
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        # A valid-but-non-dict JSON body (array/scalar/string) would raise on
        # body.get() below; reject it as malformed rather than 500.
        return web.json_response(
            {"error": "invalid request body", "code": "body_not_object"}, status=400
        )

    links = body.get("links", [])
    if not isinstance(links, list) or not links:
        return web.json_response(
            {"error": "links array required", "code": "links_required"}, status=400
        )
    # Normalize each entry to a string url/context at this boundary — a non-dict
    # entry or non-string field would otherwise raise during prompt construction
    # and surface as a spurious 500.
    links = [_normalize_link(x) for x in links[:_MAX_LINKS_PER_REQUEST]]

    # A pull request, issue or ticket link is labeled from its parsed ref; only
    # the other links cost a model turn, and none at all when every link parses.
    parsed = await _parsed_link_labels_off_loop(links)
    # A url the prompt cannot read gets no label, so it cannot fail the batch's call.
    parsed = [
        "" if label is None and not _url_parses(_bounded_link(link)["url"]) else label
        for link, label in zip(links, parsed, strict=True)
    ]
    unparsed = [link for link, label in zip(links, parsed, strict=True) if label is None]
    model_labels: list[str] = []
    try:
        if unparsed:
            model_labels = await _shared_link_summaries(state, unparsed)
    except Exception as exc:
        # Cosmetic link-label enrichment must never emit a 5xx: a resolver
        # failure (e.g. an LLM/provider error on the shared background session)
        # is a non-event — the frontend falls back to the raw-URL chip. Fail
        # soft to 200 with empty summaries, but keep the failure diagnosable
        # via the warning log and a SEL audit event (so fail-soft doesn't hide
        # a rising real-error rate).
        logger.warning("Link summary resolution failed: %s", type(exc).__name__, exc_info=True)
        try:
            sel().log_tool_invocation(
                session_key=BACKGROUND_KEY, tool_name="llm_link_summary",
                source="chat_nav", outcome="error", error=type(exc).__name__,
            )
        except Exception:
            # Best-effort audit: a SEL emit failure must not defeat fail-soft.
            logger.warning("Failed to emit SEL event for link summary failure", exc_info=True)
        model_labels = []

    # The merge pads a short (or failed-soft) model reply with "" and drops extra lines.
    return web.json_response({"summaries": _merge_link_labels(parsed, model_labels)})
