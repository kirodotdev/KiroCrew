"""Publish sync engine — provider-agnostic orchestration.

Combines the pure data layer (``artifacts.ArtifactStore`` — reads/writes the
``publication`` block) with a pluggable :class:`PublishProvider` (resolved via
``publication.provider``, the registry default provider). This is the only module
that touches both the store and a provider.

Responsibilities that live here (provider-agnostic):
- Rendering a KiroCrew artifact to ``(bytes-on-disk, content_type)`` — including
  wrapping ``widget`` artifacts in a standalone HTML document.
- The version-bump → push chokepoint and the 1:1 KiroCrew↔destination version
  invariant. Reverts mirror as a new version (never a pointer-rollback).
- Best-effort sync: a ``push_version`` failure NEVER fails the KiroCrew update;
  a genuine failure is recorded in ``publication.last_error`` and surfaced to
  the UI. A SUCCESSFUL publish whose link is not usable yet (e.g. CloudFront
  still rolling out) records that status on ``publication.notice`` instead —
  never ``last_error``, which every consumer reads as failure.
- Optimistic concurrency: the provider's concurrency token is stored in
  ``publication.last_pushed_sha256`` and passed back on the next push; a
  mismatch is surfaced as a conflict, never force-pushed.

Security (design §12): the publish path must not log artifact bytes. Content is
written to a temp file and handed to the provider by path; the temp file is
removed in a ``finally``. Artifact content is deliberately NOT redacted here —
the user is intentionally sharing it — but it is never written to a log.
"""

from __future__ import annotations

import asyncio
import enum
import hashlib
import html as _html
import logging
import os
import re
import tempfile
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, AsyncIterator, Final

# Concrete publish providers are NOT imported here. In the public edition no
# provider is registered (the registry stays empty → get_provider() raises
# PublishUnavailableError → 503); a companion edition registers its providers at
# boot via the platform CPP seam (PublishRegistry.register_publish_providers),
# not by module-import side-effect. So this orchestration stays provider-agnostic
# and imports only the neutral publish_provider registry + result/error types.
from kiro_crew import dashboard_frame
from kiro_crew.artifacts import (
    Artifact,
    ArtifactPublication,
    ArtifactReplacedError,
    ArtifactValidationError,
    ForkMetadata,
    get_default_store,
)
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.publish_provider import (
    DEFAULT_PROVIDER,
    NON_TEXT_KINDS,
    PROVIDER_DEFAULT_EXPIRY,
    Capability,
    DriveNotFound,
    ExpiryRequest,
    NotPublishedError,
    PublishConflictError,
    PublishError,
    PublishProvider,
    PublishUnavailableError,
    get_provider,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger(__name__)

# kind -> (file extension, content-type). ``json`` uploads as .txt because
# .json is not a publishing-provider surface (design §6); other providers can accept
# the same neutral mapping.
_KIND_MAP: dict[str, tuple[str, str]] = {
    "widget": (".html", "text/html"),
    "html": (".html", "text/html"),
    "markdown": (".md", "text/markdown"),
    "svg": (".svg", "image/svg+xml"),
    "text": (".txt", "text/plain"),
    "json": (".txt", "text/plain"),
}

# Default light-theme CSS variables baked into the standalone widget document.
# Recipients view a fixed, self-contained render (not live against any
# dashboard theme). Mirrors KiroCrewWebsite/src/lib/widgetSrcdoc.ts.
_STANDALONE_THEME_VARS: dict[str, str] = {
    "--bg": "#ffffff",
    "--bg-elevated": "#f9fafb",
    "--bg-hover": "#f3f4f6",
    "--card": "#f7f7f8",
    "--card-fg": "#1a1a1a",
    "--text": "#1a1a1a",
    "--text-strong": "#000000",
    "--muted": "#6b7280",
    "--muted-strong": "#4b5563",
    "--border": "#e5e7eb",
    "--border-strong": "#d1d5db",
    "--accent": "#d97706",
    "--accent-hover": "#b45309",
    "--accent-subtle": "#fef3c7",
    "--ok": "#16a34a",
    "--ok-subtle": "#dcfce7",
    "--warn": "#d97706",
    "--warn-subtle": "#fef3c7",
    "--danger": "#dc2626",
    "--danger-subtle": "#fee2e2",
    "--info": "#2563eb",
}

# Monotonically increasing revision counter for the wrap_widget_html envelope.
# Bump this whenever the wrapper's CSP, scripts, or structural HTML changes so
# that already-published widgets are detected as stale and re-pushed.
WRAPPER_REVISION: int = 3

# CSP for the published standalone widget document (wrap_widget_html).
#
# 'unsafe-eval' is NOT granted: the vendored Tailwind v4 runtime inlined by
# wrap_widget_html uses zero eval/Function/WebAssembly, so widget JS gets no
# dynamic-exec primitive. 'unsafe-inline' stays — widget bodies are LLM-authored
# inline <script>/<style> that cannot be nonce/hash-pinned at author time, and
# the runtime itself is inlined. jsdelivr/cdnjs remain for widget-authored
# Chart.js/D3.
#
# Inline script therefore still executes, and what bounds it is carried by the
# document: this CSP travels in a <meta> tag, so connect-src 'none',
# form-action 'none' and base-uri 'none' hold wherever the document is served —
# no fetch/XHR/WebSocket, no form target, no rebased URL. This is not a total
# egress boundary: script-src deliberately admits jsdelivr/cdnjs, and CSP does
# not govern top-level navigation. Origin-level isolation (no cookies, no
# storage, no parent DOM) additionally depends on the destination rendering it
# in a sandboxed iframe, which the provider owns and Kiro Crew cannot enforce;
# it is an expectation of the viewer, not a guarantee made here.
_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline' "
    "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none';"
)

#: Vendored Tailwind v4 browser runtime, staged into the served static bundle by
#: the frontend build (``website/vite.config.ts`` emits it from the tracked
#: ``@tailwindcss/browser`` dependency). ``website/src/lib/vendorPaths.ts`` is
#: the URL-path source of truth for the dashboard's own consumers; this is the
#: on-disk copy of the same asset, read at publish time because a published
#: document is viewed outside the dashboard and cannot resolve its origin.
_TAILWIND_RUNTIME_FILE = (
    Path(__file__).resolve().parent / "static" / "dist" / "vendor" / "tailwindcss-browser.js"
)

#: Matches a raw-text script terminator in any ASCII casing, capturing the tag
#: name so a substitution can preserve it. HTML tokenization compares
#: ``</script`` case-insensitively, so a lowercase-only escape lets ``</SCRIPT>``
#: close an inlined script early; preserving the matched casing keeps the
#: neutralised text byte-identical to the source once the browser reads ``<\/``
#: back as ``/``. ``re.ASCII`` bounds the folding to ASCII: Python otherwise
#: folds U+017F onto ``s`` and U+0131/U+0130 onto ``i``, so ``</ſcript>`` — which
#: the HTML tokenizer does NOT treat as a terminator — would take a stray
#: backslash and could corrupt a raw string literal in the bundle.
_SCRIPT_CLOSE_RE = re.compile(r"</(script)", re.IGNORECASE | re.ASCII)
_BASE_BODY_CSS = (
    "body { margin: 0; padding: 16px; font-family: -apple-system, "
    "BlinkMacSystemFont, 'Segoe UI', sans-serif; }"
)


# ── Helpers ─────────────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _resolve_provider(name: str) -> PublishProvider:
    return get_provider(name or DEFAULT_PROVIDER)


def _collab_mode_for(provider: PublishProvider) -> str:
    """Coarse sync authority for a provider's publications: ``"live"`` for a
    remote-authority CRDT backend, else ``"mirror"``. Read from the
    provider's ``sync_model()`` so the value is declared, not special-cased."""
    try:
        return provider.sync_model().collab_mode
    except Exception:  # pragma: no cover — defensive
        return "mirror"


async def _live_remote_hash(provider: PublishProvider, external_id: str) -> str:
    """sha256 of a LIVE provider's CURRENT remote body (a live CRDT provider canonicalizes
    markdown on write, so we hash the read-back form). Used as the drift
    baseline for a ``collab_mode="live"`` publication — compared remote-vs-remote
    so neither the provider's reformatting nor its view-triggered ``snapshot_seq``
    bumps register as false drift. Empty string on any failure; an empty
    baseline means ``upstream_status`` stays quiet rather than asserting drift.
    """
    try:
        content = await provider.fetch_content(external_id=external_id)
    except Exception as exc:  # pragma: no cover — best-effort
        logger.warning("live remote hash: fetch_content failed for %s: %s", external_id, exc)
        return ""
    if not isinstance(content, dict):
        return ""
    body = content.get("content")
    if not isinstance(body, str):
        return ""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


#: Sentinel comments delimiting a widget's inner fragment inside the wrapped
#: standalone document, so ``unwrap_widget_html`` can recover the exact inner
#: HTML after a publish -> pull round-trip. Provider-side body injection (e.g.
#: the publishing provider's anchor interceptor) that lands outside these markers is
#: excluded, keeping the recovered fragment clean across repeated round-trips.
_WIDGET_BODY_START = "<!--mc:widget-body-->"
_WIDGET_BODY_END = "<!--/mc:widget-body-->"


def _tailwind_runtime_js() -> str:
    """Source of the vendored Tailwind v4 browser runtime, or ``""`` when the
    staged frontend bundle is absent (an unbuilt source checkout).

    Read per call rather than cached: the served bundle is restaged at runtime by
    a frontend rebuild, and a cache populated before the first build would pin
    the missing state forever. A 260 KB read is negligible beside the upload it
    precedes.

    Missing asset degrades to an unstyled-utility render, never to the Tailwind
    Play CDN: that CDN JIT-compiles via ``new Function()`` and would require
    ``'unsafe-eval'``, which :data:`_CSP` does not grant. A single static CSP
    cannot grant eval conditionally, so falling back would mean granting it for
    every published document to serve a case that only arises pre-build.
    """
    try:
        return _TAILWIND_RUNTIME_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning(
            "Tailwind runtime %s unavailable (%s); publishing widget without "
            "utility-class styling",
            _TAILWIND_RUNTIME_FILE,
            exc,
        )
        return ""


def wrap_widget_html(inner_html: str) -> str:
    """Wrap a widget's inner HTML in a self-contained standalone document.

    Mirrors the frontend ``buildSrcdoc`` (widgetSrcdoc.ts) for a fixed light
    theme. The eval-free Tailwind v4 runtime is inlined, not linked, because the
    document is viewed away from the dashboard origin; the wrapper adds no fetch
    of its own, at the cost of ~260 KB per document. The provider injects
    ``<base target="_blank">`` and a same-page anchor interceptor on upload, so
    they are not added here (design §6.1). No height reporter: that is only for
    the dashboard iframe.

    Sentinel comments delimit the inner fragment so ``unwrap_widget_html`` can
    restore the exact inner HTML and a pulled-back copy stays a widget. Content
    that already starts with ``<!DOCTYPE`` is returned unchanged.
    """
    if inner_html.lstrip()[:9].lower() == "<!doctype":
        return inner_html  # already a standalone document — don't double-wrap
    theme_css = ";".join(f"{k}:{v}" for k, v in _STANDALONE_THEME_VARS.items())
    style = (
        f"{_BASE_BODY_CSS} "
        f":root{{{theme_css};color-scheme:light}}"
        "body{background:var(--bg);color:var(--text)}"
    )
    # The runtime is inlined rather than linked: an external viewer cannot reach
    # the dashboard origin the frontend serves it from, and the provider hosts a
    # single file with no sibling asset. Inlining is what keeps the document
    # self-contained AND eval-free. A raw-text terminator in the source would
    # close this element early, so every casing of `</script` is neutralised
    # (the current bundle contains none; the escape keeps a dependency bump from
    # turning that into a silent break).
    runtime = _SCRIPT_CLOSE_RE.sub(lambda m: "<\\/" + m.group(1), _tailwind_runtime_js())
    runtime_tag = f"<script>{runtime}</script>" if runtime else ""
    return (
        "<!DOCTYPE html>\n<html><head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">'
        f"{runtime_tag}"
        f"<style>{style}</style>"
        # The scheme as an attribute, never a class, as `buildSrcdoc` marks it: a widget's
        # own `.light` rule must style the widget's elements and not the page's body.
        f'</head><body {dashboard_frame.MODE_ATTRIBUTE}="light">'
        f"{_WIDGET_BODY_START}{inner_html}{_WIDGET_BODY_END}"
        "</body></html>"
    )


def unwrap_widget_html(html: str) -> str | None:
    """Recover a widget's inner fragment from a document produced by
    ``wrap_widget_html``, or ``None`` when the sentinels are absent.

    Used on pull: a sentinel-bearing document was a KiroCrew widget, so we strip
    the wrapper and keep ``kind="widget"`` (preserving inline-chat embedding).
    A document without the sentinels (a foreign / pre-sentinel artifact) returns
    ``None`` and the caller keeps it as ``html``. Sentinel-delimited extraction
    excludes any provider-side body injection that lands outside the markers.
    """
    if not html:
        return None
    start = html.find(_WIDGET_BODY_START)
    if start == -1:
        return None
    inner_start = start + len(_WIDGET_BODY_START)
    end = html.find(_WIDGET_BODY_END, inner_start)
    if end == -1:
        return None
    return html[inner_start:end]


def _redact_untrusted(text: str, source: str) -> str:  # noqa: ARG001
    """Redact credential patterns / exfiltration URLs from artifact text before
    it reaches an external surface (a publish provider). Per the
    security-controls rule.

    Redaction is UNCONDITIONAL — the ``source`` label is not a bypass (kept for
    call-site readability). ``source`` is set once at create
    and is NOT re-derived when an agent later ``update``\\s the artifact's
    content, so a ``manual`` artifact can hold agent/LLM-authored bytes by the
    time it is published; exempting it would let that content reach a provider
    unscanned. Redaction of the rare genuinely-user-typed credential/URL is the
    safe direction (a false redaction is far cheaper than an exfiltration miss),
    so every source is scanned.
    """
    if not text:
        return text
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


#: Kinds whose bytes do NOT live in ``content`` (an image keeps its raster at
#: ``source_path``). This text pipeline would upload a ZERO-BYTE object and report it as
#: a working link, so these are refused. Support needs a bytes path through
#: ``_render_content``/``_write_tempfile``, which are ``str``-typed, not a map entry.
#: The set lives on ``publish_provider`` so ``kind_support`` and this refusal agree.
_NON_TEXT_KINDS: frozenset[str] = NON_TEXT_KINDS


#: Put ahead of a crewmate's html report (``goal_report``) when it is published or
#: synced, so the copy a destination serves is as static as the one the viewer
#: opens: no script, no fetch, no outside image, font or frame, only the page's
#: inline styles and ``data:`` images. A ``meta`` policy governs everything after
#: it and a later one can only tighten it, so the prefix comes before every page
#: byte; the page's own doctype then parses as an ignored repeat.
STATIC_REPORT_PREFIX: Final[str] = (
    '<!DOCTYPE html><meta http-equiv="Content-Security-Policy" content="'
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
    "base-uri 'none'; form-action 'none'\">"
)


class _LinkTitles(HTMLParser):
    """Pass a report through unchanged except that each link shows where it goes.

    Every ``a`` and ``area`` with an ``href`` (or ``*:href``) and no ``title`` gets
    ``title`` set to that href, so hovering a link in the published copy shows its
    full URL, as a link in a session does. Everything else is written back as read.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []

    def _tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw = self.get_starttag_text() or ""
        href = next((v for k, v in attrs if k == "href" or k.endswith(":href")), None)
        if tag in ("a", "area") and href and not any(k == "title" for k, _ in attrs):
            cut = len(raw) - (2 if raw.endswith("/>") else 1)
            raw = f'{raw[:cut]} title="{_html.escape(href)}"{raw[cut:]}'
        self.out.append(raw)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tag(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.out.append(data)

    def handle_entityref(self, name: str) -> None:
        self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.out.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self.out.append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self.out.append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        self.out.append(f"<?{data}>")

    def unknown_decl(self, data: str) -> None:
        self.out.append(f"<![{data}]>")


def _link_titles(content: str) -> str:
    """*content* with each link's ``title`` set to its href (:class:`_LinkTitles`)."""
    parser = _LinkTitles()
    parser.feed(content)
    parser.close()
    return "".join(parser.out)


def _static_report_document(name: str, content: str) -> str:
    """A crewmate's report as the document a destination serves: one frame.

    The page goes in an ``iframe`` whose ``sandbox`` is EMPTY, as its ``srcdoc``
    attribute, escaped. An empty sandbox withholds ``allow-scripts``, and that also
    sets the sandboxed automatic features flag, so neither a script nor a refresh
    ``meta`` in the page runs, and nothing has to parse or clean the page to get
    there. Escaped into one attribute value, none of the page's markup is live in
    the outer document. Inside, :data:`STATIC_REPORT_PREFIX` still comes first, so
    the page also loads nothing from outside. Its links stay clickable, each showing
    its full URL on hover (:func:`_link_titles`), as links in a session do.
    """
    inner = STATIC_REPORT_PREFIX + _link_titles(content)
    return (
        f'<!DOCTYPE html><meta charset="utf-8"><title>{_html.escape(name)}</title>'
        "<style>html,body{margin:0;height:100%}"
        "iframe{display:block;border:0;width:100%;height:100%}</style>"
        f'<iframe sandbox="" srcdoc="{_html.escape(inner, quote=True)}"></iframe>'
    )


def _render_content(art: Artifact) -> tuple[str, str]:
    """Return ``(rendered_text, content_type)`` for an artifact's current
    content, applying the widget standalone-HTML wrap where needed.
    """
    if art.kind in _NON_TEXT_KINDS:
        # Refused rather than published empty: a link to a zero-byte object that
        # reports success is worse than a refusal, because nothing downstream can
        # tell it from a real publish.
        raise ArtifactValidationError(
            f"A {art.kind} artifact cannot be published yet: its bytes are stored "
            "alongside the artifact rather than in its text content, and this "
            "destination is sent the text. Publishing it would put an empty file at "
            "the public link."
        )
    _, content_type = _KIND_MAP.get(art.kind, (".txt", "text/plain"))
    # Redact the raw content BEFORE the widget HTML wrap so the wrapper's own
    # trusted CDN URLs aren't touched.
    content = _redact_untrusted(art.content or "", art.source)
    if art.kind == "widget":
        content = wrap_widget_html(content)
    if art.kind == "html" and art.goal_report is True:
        # The title goes in the uploaded document, so it takes the same redaction.
        content = _static_report_document(_redact_untrusted(art.name, art.source), content)
    return content, content_type


def _ext_for(art: Artifact) -> str:
    ext, _ = _KIND_MAP.get(art.kind, (".txt", "text/plain"))
    return ext


def _write_tempfile(text: str, ext: str) -> str:
    fd, path = tempfile.mkstemp(suffix=ext, prefix="kc-artifact-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _safe_unlink(path: str) -> None:
    """Best-effort unlink (never raises) — used off-loop in publish/push finally."""
    try:
        os.unlink(path)
    except OSError:
        pass


def _publication_summary(pub: ArtifactPublication) -> dict[str, object]:
    """Serialize a publication block for an HTTP/MCP response."""
    return {
        "provider": pub.provider,
        "artifact_id": pub.artifact_id,
        "view_url": pub.view_url,
        "visibility": pub.visibility,
        "shared_with": list(pub.shared_with),
        "auto_sync": pub.auto_sync,
        "collab_mode": pub.collab_mode,
        "last_synced_kirocrew_version": pub.last_synced_kirocrew_version,
        "version_map": dict(pub.version_map),
        "published_at": pub.published_at,
        "published_by": pub.published_by,
        "last_error": pub.last_error,
        "notice": pub.notice,
        "notice_code": pub.notice_code,
        "expires_at": pub.expires_at,
        "expired": pub.is_expired(),
    }


# ── Public API ──────────────────────────────────────────────────────────────


#: One lock per artifact slug, so two first publishes of the SAME artifact cannot
#: interleave. Keyed on the slug because a provider never sees the artifact id: two
#: racing first publishes would each upload a public object, and the second record
#: would replace the first, leaving a world-readable copy with no handle. Per slug so
#: unrelated artifacts never wait. Taken via ``publication_guard`` (see its contract).
_publish_locks: dict[str, LoopBoundLock] = {}
#: How many tasks hold or are waiting for each lock above. The lock is dropped at zero,
#: which is the only moment at which dropping it excludes nobody.
_publish_lock_users: dict[str, int] = {}
_publish_locks_guard = threading.Lock()


@asynccontextmanager
async def publication_guard(slug: str) -> AsyncIterator[None]:
    """The lock one artifact's publication state is decided under.

    Every path that reads whether this artifact is published and then ACTS on it holds
    this, not only publish. A first publish uploads before its record exists, so a
    destroy in that window would see "not published" and strand a public copy. Held
    across the destroy, the store's ``delete(refuse_if_published=True)`` re-read is
    decisive.

    The registry is REFCOUNTED so a slug that names no artifact yet can be guarded
    without the table growing with request volume. The count is taken before the
    acquire, so a waiter keeps the entry alive; it is dropped only when nobody holds or
    waits.

    Process-local and per running loop (see :class:`LoopBoundLock`): it excludes tasks
    in this gateway, where publish and destroy both run, not a separate process.
    """
    with _publish_locks_guard:
        lock = _publish_locks.get(slug)
        if lock is None:
            lock = _publish_locks[slug] = LoopBoundLock()
        _publish_lock_users[slug] = _publish_lock_users.get(slug, 0) + 1
    try:
        async with lock:
            yield
    finally:
        with _publish_locks_guard:
            remaining = _publish_lock_users.get(slug, 0) - 1
            if remaining > 0:
                _publish_lock_users[slug] = remaining
            else:
                _publish_lock_users.pop(slug, None)
                _publish_locks.pop(slug, None)


#: How wide each visibility reaches, narrowest first. An unknown value ranks as the
#: widest: a publication of unknown reach is treated as public.
_VISIBILITY_RANK = {"PRIVATE": 0, "SHARED": 1, "PUBLIC": 2}


def _visibility_rank(visibility: str | None) -> int:
    return _VISIBILITY_RANK.get((visibility or "").upper(), 2)


def _narrows(
    old_visibility: str | None,
    old_shared_with: list[str] | None,
    new_visibility: str | None,
    new_shared_with: list[str] | None,
) -> bool:
    """Whether a sharing change takes access away from anyone who has it now.

    A lower rank narrows; so does a shared publication that drops a person, since
    that person is losing access just the same.
    """
    old_rank, new_rank = _visibility_rank(old_visibility), _visibility_rank(new_visibility)
    if new_rank != old_rank:
        return new_rank < old_rank
    if new_rank == _VISIBILITY_RANK["SHARED"]:
        return not set(new_shared_with or []) >= set(old_shared_with or [])
    return False


async def publish(
    slug: str,
    *,
    visibility: str = "PRIVATE",
    shared_with: list[str] | None = None,
    actor: str = "user",
    provider_name: str = DEFAULT_PROVIDER,
    expires_in_days: ExpiryRequest = PROVIDER_DEFAULT_EXPIRY,
) -> dict[str, object]:
    """Publish an artifact (or re-publish if already published).

    ``expires_in_days`` applies to a first publish only, and only to a destination
    whose sharing model declares expiry choices; a value it does not offer is refused
    with ``ArtifactValidationError``, and any expiry on a re-publish of a live
    publication with ``PublishConflictError``, both before anything is uploaded. An
    expired publication is the reverse: a publish must name an expiry (else
    ``PublishConflictError``), and then withdraws the old copy and publishes afresh.

    Returns the publication summary dict. Raises ``PublishError`` subclasses on
    failure (the handler maps these to HTTP status codes). ``ArtifactNotFound``
    from the store propagates for a 404.

    Serialized per artifact: see :data:`_publish_locks`. The lock is held across the
    whole operation rather than only the first-publish branch, because the decision
    between "first publish" and "re-publish" is itself the thing being raced -- a guard
    around only the branch it selects would be read before the lock and act after it.
    Nothing reachable from here re-enters ``publish``, so a non-reentrant lock is safe:
    ``push_version``, ``update_sharing`` and ``unpublish`` (for an expired publication)
    are the functions this path calls, and none of them publishes or takes the lock.
    """
    async with publication_guard(slug):
        return await _publish_unlocked(
            slug,
            visibility=visibility,
            shared_with=shared_with,
            actor=actor,
            provider_name=provider_name,
            expires_in_days=expires_in_days,
        )


def _first_publish_expiry(provider: PublishProvider, requested: ExpiryRequest) -> dict[str, Any]:
    """The ``publish()`` keywords that carry a first publish's expiry.

    A destination with no declared choices gets no keyword, so a provider written
    before the keyword existed keeps working, and an explicit request to it is refused.
    """
    sm = provider.sharing_model()
    if not sm.offers_expiration_choice:
        if requested != PROVIDER_DEFAULT_EXPIRY:
            raise ArtifactValidationError(
                f"{provider.display_name} does not offer an expiry choice"
            )
        return {}
    try:
        days = sm.resolve_expiration(requested)
    except ValueError as exc:
        raise ArtifactValidationError(str(exc)) from exc
    return {"expires_in_days": days}


async def _publish_unlocked(
    slug: str,
    *,
    visibility: str = "PRIVATE",
    shared_with: list[str] | None = None,
    actor: str = "user",
    provider_name: str = DEFAULT_PROVIDER,
    expires_in_days: ExpiryRequest = PROVIDER_DEFAULT_EXPIRY,
) -> dict[str, object]:
    """The body of :func:`publish`. Call it through ``publish`` and NOT directly:
    on its own it carries the first-publish race this module serializes against.

    Its first act -- reading the artifact -- is what makes the wrapper's lock
    sufficient: a caller that queued behind another publish of the same artifact
    re-reads here, inside the lock, sees the publication the winner wrote, and
    takes the idempotent re-publish branch below instead of minting a second
    destination id.
    """
    store = get_default_store()
    # store.get reads current.html (up to MAX_CONTENT_BYTES = 25 MiB) + meta.json
    # synchronously; offload it off the asyncio gateway loop (no-blocking-call).
    art = await asyncio.to_thread(store.get, slug)  # ArtifactNotFoundError -> 404
    shared_with = shared_with or []

    # An expired publication is published again from scratch, on the same destination
    # (the one the route gated). That needs a chosen expiry: a request naming none comes
    # from a panel or caller that still saw the old publication as live.
    expired = art.publication is not None and art.publication.is_expired()
    if expired and expires_in_days == PROVIDER_DEFAULT_EXPIRY:
        raise PublishConflictError(
            "this artifact's publication has expired: reload, then publish it again "
            "choosing an expiry, or unpublish it first"
        )

    # Ensure the destination tooling is installed before either branch. For a
    # first publish this silently self-installs the provider's native MCP (and
    # migrates legacy users) so the publish completes with no manual setup;
    # only a genuine install failure surfaces the manual hint as a 503.
    provider = _resolve_provider(
        art.publication.provider if art.publication is not None else provider_name
    )
    # The destination fixes a publication's lifetime when it is created, so a re-publish
    # cannot apply one. A request that still names an expiry comes from a panel that saw
    # the artifact unpublished (two first publishes racing): refuse it, before any
    # content moves, rather than report a lifetime that was never applied.
    if art.publication is not None and not expired and expires_in_days != PROVIDER_DEFAULT_EXPIRY:
        raise PublishConflictError(
            "this artifact is already published, so its expiry can no longer be chosen"
        )
    expiry_kwargs: dict[str, Any] = {}
    if art.publication is None or expired:
        expiry_kwargs = _first_publish_expiry(provider, expires_in_days)
    if not await provider.ensure_ready():
        raise PublishUnavailableError(provider.install_hint)

    # Idempotency: an already-published artifact re-publishes as a version push
    # plus a sharing update, reusing the same destination id/URL — never a
    # second artifact. Use the artifact's existing provider.
    if art.publication is not None and not expired:
        sharing = Capability.SHARING in provider.capabilities()
        # Order the two steps by direction. Widening pushes first, so the new content
        # lands while the link is still narrow; narrowing changes sharing first, so the
        # new content never reaches the wider audience being withdrawn.
        narrowing = sharing and _narrows(
            art.publication.visibility,
            art.publication.shared_with,
            visibility,
            shared_with,
        )
        if narrowing:
            await update_sharing(slug, visibility=visibility, shared_with=shared_with)
            art = await asyncio.to_thread(store.get, slug)
        await push_version(art, force=True)
        # push_version is best-effort and records failures in
        # publication.last_error; update_sharing then clears last_error. Capture
        # the push error first and restore it afterward so a content-sync
        # failure during re-publish isn't silently masked by a "success"
        # sharing response.
        refreshed = await asyncio.to_thread(store.get, slug)
        push_error = refreshed.publication.last_error if refreshed.publication else ""
        # Skip the sharing reconcile for providers whose sharing is not
        # programmable via the API (e.g. a live CRDT provider — web-UI-only). Re-publish is
        # then just a content push; the existing publication summary is returned.
        if sharing and not narrowing:
            result = await update_sharing(slug, visibility=visibility, shared_with=shared_with)
        else:
            result = (
                _publication_summary(refreshed.publication)
                if refreshed.publication is not None
                else {}
            )
        if push_error:
            await asyncio.to_thread(lambda: store.update_publication(slug, last_error=push_error))
            result["last_error"] = push_error
        return result

    # Render + tempfile-write are CPU/IO on a ≤25 MiB body; offload off the
    # asyncio gateway loop so a large artifact never stalls chat turns / the
    # liveness heartbeat (no-blocking-call-on-event-loop).
    text, content_type = await asyncio.to_thread(_render_content, art)
    path = await asyncio.to_thread(_write_tempfile, text, _ext_for(art))
    try:
        if expired:
            # The old record is the only handle to the old copy, so it goes only by the
            # rule `unpublish` applies: a confirmed removal clears it, anything else
            # raises and keeps it.
            await unpublish(slug)
        res = await provider.publish(
            file_path=path,
            content_type=content_type,
            title=_redact_untrusted(art.name, art.source),
            summary=_redact_untrusted(art.description, art.source),
            tags=[_redact_untrusted(t, art.source) for t in art.tags],
            visibility=visibility,
            shared_with=shared_with,
            **expiry_kwargs,
        )
    finally:
        await asyncio.to_thread(_safe_unlink, path)

    published = datetime.now(timezone.utc)
    days = expiry_kwargs.get("expires_in_days")
    pub = ArtifactPublication(
        provider=provider.name,
        artifact_id=res.external_id,
        view_url=res.view_url,
        visibility=visibility,
        shared_with=shared_with,
        auto_sync=True,
        collab_mode=_collab_mode_for(provider),
        last_pushed_sha256=res.concurrency_token,
        last_synced_kirocrew_version=art.version,
        wrapper_revision=WRAPPER_REVISION if art.kind == "widget" else 0,
        version_map={str(art.version): res.version_number},
        published_at=published.isoformat(timespec="seconds"),
        expires_at=(
            (published + timedelta(days=days)).isoformat(timespec="seconds") if days else ""
        ),
        published_by=res.owner,
        last_error="",
        # Provider-controlled text, persisted and then served to the dashboard, so it
        # is redacted at the sink exactly like the re-probe path does. Every other
        # provider-derived string reaching the dashboard goes through a redaction step
        # (the handlers' `_sync_error_response` scrubs provider exception text before
        # it reaches either the UI or the SEL audit log); a notice was the one that did
        # not, because it is persisted into the publication and serialized straight out
        # rather than passing through an error path. For the drive this is a no-op --
        # the text is this module's own -- but `notice` is a seam field any provider
        # fills, so the guard belongs at the sink and not at the one implementation
        # that currently happens to be trustworthy.
        notice=_redact_untrusted(str(res.notice or ""), "provider"),
        notice_code=res.notice_code,
    )
    if pub.collab_mode == "live":
        # Establish the drift baseline from the read-back remote body (a live CRDT provider
        # canonicalizes what we just sent), so upstream_status compares
        # remote-vs-remote from the first poll.
        pub.last_synced_remote_hash = await _live_remote_hash(provider, res.external_id)
    await asyncio.to_thread(store.set_publication, slug, pub)
    logger.info(
        "artifact published: slug=%s provider=%s external_id=%s visibility=%s actor=%s",
        slug,
        provider.name,
        res.external_id,
        visibility,
        actor,
    )
    return _publication_summary(pub)


async def push_version(art: Artifact, *, force: bool = False) -> None:
    """Push the artifact's current content as a new destination version.

    Best-effort: never raises for upstream failures. On a conflict or any
    provider failure, records ``publication.last_error`` and returns. Pushes
    exactly once per KiroCrew version (idempotent + the 1:1 invariant); a force
    push (used by re-publish) bypasses the version guard.
    """
    if art.publication is None or not art.publication.auto_sync:
        return
    pub = art.publication
    # Auto-sync never pushes to a copy the destination has already deleted.
    if not force and pub.is_expired():
        return
    store = get_default_store()
    # Offload the ≤25 MiB current.html read off the event loop (no-blocking-call).
    fresh = await asyncio.to_thread(store.get, art.slug)
    # Unsaved working edits (live_dirty) do not match the latest numbered snapshot, so
    # snapshot them FIRST to keep version_map[N] <-> vN.html <-> remote version in step.
    # This goes straight through the store, not the auto-pushing update endpoint, so it
    # does not trigger a nested push.
    if fresh.live_dirty:
        try:
            # ≤25 MiB read + snapshot-write — offload off the event loop, like the
            # 8 sibling store calls in this module (no-blocking-call-on-event-loop).
            fresh = await asyncio.to_thread(lambda: store.update(art.slug, snapshot=True))
        except Exception as exc:  # pragma: no cover — snapshot must not break push
            logger.warning("push_version: pre-push snapshot failed for %s: %s", art.slug, exc)
    # Push exactly once per KiroCrew version. If this version was already synced
    # (and not force-republishing), there's nothing to do. We deliberately do
    # NOT dedupe on content — the 1:1 mapping is intentional, and a provider's
    # stored bytes (e.g. the provider's HTML auto-injection) won't match a
    # locally-computed hash anyway.
    # Also re-push when the wrapper envelope has changed (CSP, CDN scripts) even
    # if the artifact content version hasn't moved.
    wrapper_stale = fresh.kind == "widget" and WRAPPER_REVISION > (pub.wrapper_revision or 0)
    if not force and fresh.version == pub.last_synced_kirocrew_version and not wrapper_stale:
        return

    provider = _resolve_provider(pub.provider)
    if not provider.available():
        await asyncio.to_thread(
            lambda: store.update_publication(art.slug, last_error=provider.install_hint)
        )
        return

    # Offload render + tempfile write/unlink off the event loop (≤25 MiB body).
    text, _ = await asyncio.to_thread(_render_content, fresh)
    path = await asyncio.to_thread(_write_tempfile, text, _ext_for(fresh))
    try:
        res = await provider.push_version(
            external_id=pub.artifact_id,
            file_path=path,
            expected_token=pub.last_pushed_sha256,
        )
    finally:
        await asyncio.to_thread(_safe_unlink, path)

    if res.error:
        # Redact provider-controlled error strings before persisting — they may
        # embed credentials or internal URLs from the remote's error response.
        safe_err = _redact_untrusted(str(res.error), "provider")
        if res.conflict:
            await asyncio.to_thread(
                lambda: store.update_publication(
                    art.slug,
                    last_error="conflict: destination artifact changed out-of-band",
                )
            )
        else:
            await asyncio.to_thread(
                lambda: store.update_publication(art.slug, last_error=f"sync failed: {safe_err}")
            )
        logger.warning("push_version error for %s: %s", art.slug, safe_err)
        return

    version_map = dict(pub.version_map)
    version_map[str(fresh.version)] = res.version_number
    extra_pub: dict[str, object] = {}
    if pub.collab_mode == "live":
        # Re-baseline drift to the remote body we just wrote (a live CRDT provider reformats
        # it), so the next upstream_status doesn't read our own push as drift.
        extra_pub["last_synced_remote_hash"] = await _live_remote_hash(provider, pub.artifact_id)
    await asyncio.to_thread(
        lambda: store.update_publication(
            art.slug,
            last_pushed_sha256=res.concurrency_token or pub.last_pushed_sha256,
            last_synced_kirocrew_version=fresh.version,
            wrapper_revision=WRAPPER_REVISION if fresh.kind == "widget" else pub.wrapper_revision,
            version_map=version_map,
            last_error="",
            # `last_error` clears because it described THIS operation and this operation
            # succeeded. The serving notice does not: it describes the DELIVERY NETWORK,
            # and a push re-uploads bytes to the object store without touching the
            # distribution's rollout or enabled state. Blanking it here asserted a
            # condition had cleared without checking -- the same mistake the re-probe
            # exists to avoid -- and hid a still-true warning while the URL was still
            # unavailable. It is preserved and cleared only by `reprobe_notice`, which
            # asks the destination. Over-warning is the safe direction: a stale notice
            # has a user-visible way out ("Check again"), a missing one does not.
            notice=pub.notice,
            notice_code=pub.notice_code,
            **extra_pub,
        )
    )
    logger.info(
        "artifact version synced: slug=%s provider=%s kirocrew_v=%s dest_v=%s",
        art.slug,
        pub.provider,
        fresh.version,
        res.version_number,
    )


async def push_version_by_slug(slug: str, *, force: bool = False) -> None:
    """Convenience wrapper: load the artifact and push if published."""
    art = await asyncio.to_thread(get_default_store().get, slug)
    if art.publication is not None and art.publication.auto_sync:
        await push_version(art, force=force)


def _sharing_fields(
    art: Artifact,
    provider: PublishProvider,
    visibility: str,
    shared_with: list[str],
    notice: tuple[str, str] | None = None,
) -> dict[str, object]:
    """The publication patch for a visibility change, including a late-derived link.

    A destination whose link is DERIVED rather than returned can only produce a usable
    one once the artifact is publicly served, so publishing privately stores no url --
    correct at the time, since a link into the served prefix would 404 while the object
    sits in the unserved one. Nothing else ever revisits the field, so without this a
    later flip to public leaves the artifact public with NO link at all, and no way to
    obtain one short of re-publishing it.

    Additive only: the url is filled when it is missing, never replaced and never
    cleared. A destination that returned its own url at publish time keeps exactly that
    url, so this cannot corrupt a link it did not create.
    """
    notice_text, notice_code = notice or ("", "")
    fields: dict[str, object] = {
        "visibility": visibility,
        "shared_with": shared_with,
        "last_error": "",
        # A successful visibility change settles any old notice. A provider can return a
        # new one when the change completed but the resulting link needs a warning.
        "notice": notice_text,
        "notice_code": notice_code,
    }
    pub = art.publication
    if pub is not None and not pub.view_url and (visibility or "").strip().lower() == "public":
        derived = provider.view_url_for(pub.artifact_id)
        if derived:
            fields["view_url"] = derived
    return fields


async def update_sharing(
    slug: str, *, visibility: str, shared_with: list[str] | None = None
) -> dict[str, object]:
    """Update visibility + shared-with on an already-published artifact."""
    store = get_default_store()
    # The record alone, off the loop: `get_meta` takes the store's lock and reads meta.json.
    art = await asyncio.to_thread(store.get_meta, slug)
    if art.publication is None:
        raise NotPublishedError(f"artifact {slug} is not published")
    shared_with = shared_with or []
    provider = _resolve_provider(art.publication.provider)
    if not await provider.ensure_ready():
        raise PublishUnavailableError(provider.install_hint)
    notice = await provider.update_sharing(
        external_id=art.publication.artifact_id,
        visibility=visibility,
        shared_with=shared_with,
    )
    updated = await asyncio.to_thread(
        lambda: store.update_publication(
            slug, **_sharing_fields(art, provider, visibility, shared_with, notice)
        )
    )
    assert updated.publication is not None  # just set above
    return _publication_summary(updated.publication)


async def unshare(slug: str) -> dict[str, object]:
    """Revoke sharing: set visibility back to PRIVATE and clear aliases."""
    return await update_sharing(slug, visibility="PRIVATE", shared_with=[])


async def unpublish(
    slug: str,
    *,
    expect_publication_id: str | None = None,
    expect_published_at: str | None = None,
) -> None:
    """Delete from the destination, then clear the local publication block.

    ``expect_publication_id`` / ``expect_published_at`` name the publication the caller
    confirmed. When given, a different publication under the slug -- the copy
    was withdrawn and published again since the confirm -- raises
    ``PublishConflictError`` before the destination is touched, so a stale confirm
    never deletes a copy the user did not see. ``published_at`` is part of the identity
    because a destination may reuse the remote id for a new publish.

    The destination delete is NOT best-effort: the publication block is the only handle
    to content that may still be served. A failure keeps the block and raises so the
    withdrawal stays retryable, and an unreachable destination is refused up front.

    The record is released only on a CONFIRMED removal or a typed ``DriveNotFound``,
    which no site raises yet (see its definition). So a publication whose destination
    stopped answering cannot be cleared here, nor by deleting the artifact; a way out
    needs a positive absence probe, not a looser rule here.

    Raises ``NotPublishedError`` only when the artifact isn't published.

    Never takes ``publication_guard``: ``publish`` calls it while holding that lock to
    withdraw an expired publication, and the lock is not reentrant.
    """
    store = get_default_store()
    art = await asyncio.to_thread(store.get_meta, slug)
    if art.publication is None:
        raise NotPublishedError(f"artifact {slug} is not published")
    pub = art.publication
    if (expect_publication_id is not None and pub.artifact_id != expect_publication_id) or (
        expect_published_at is not None and pub.published_at != expect_published_at
    ):
        raise PublishConflictError(
            "This artifact was published again since you confirmed Unpublish, so nothing "
            "was removed. Check the current publication, then unpublish it if you still "
            "want it gone."
        )
    provider = _resolve_provider(art.publication.provider)
    # Off the loop: Personal Drive answers this with an STS subprocess that can take
    # up to its 30 s timeout, and every other request waits on this loop meanwhile.
    if not await asyncio.to_thread(provider.reachable_for, external_id=art.publication.artifact_id):
        raise PublishUnavailableError(
            "This artifact's destination is not reachable, so it is still marked "
            "published: the copy out there may still be served, and discarding the "
            "record here would leave nothing able to withdraw it. Restore access to "
            "the account it was published to and try again. Deleting the artifact "
            "will not clear it either -- that refuses for the same reason."
        )
    try:
        await provider.unpublish(external_id=art.publication.artifact_id)
    except DriveNotFound as exc:
        # The destination itself is CONFIRMED gone -- not unreachable, gone -- so there
        # is nothing left to withdraw and the withdrawal is vacuously complete. Telling
        # the user to retry here would be a dead end: `reachable_for` only resolves the
        # PROFILE, so a deleted drive under a still-registered profile passes the check
        # above, and if this raised retryably the artifact could be neither unpublished
        # NOR deleted, because the delete path refuses on that same destination.
        # Confirmed absence is the one outcome that may release a record, exactly as on
        # the delete path -- and it must come from the TYPE, never from matching words
        # in a message, because a throttled or unauthorized reply says "not found" too.
        logger.info("unpublish: destination confirmed gone for %s: %s", slug, exc)
    except Exception as exc:
        # The exception text is for the log, not the user: it carries provider and SDK
        # internals, and this string is rendered verbatim in the dashboard.
        logger.warning("unpublish: destination delete failed for %s: %s", slug, exc)
        raise PublishError(
            "The destination did not confirm the removal, so this artifact is still "
            "marked published and the withdrawal can be retried."
        ) from exc
    # Pinned to BOTH the generation and the publication id read before the network call:
    # this path holds no guard, so the slug may now name a new artifact, or the same one
    # re-published (same `created_at`, new record). Clearing would drop that live copy's
    # only handle. The requested withdrawal did complete, so the record is left alone and
    # the caller is answered normally.
    try:
        await asyncio.to_thread(
            store.clear_publication,
            slug,
            expect_created_at=art.created_at,
            expect_publication_id=art.publication.artifact_id,
        )
    except ArtifactReplacedError:
        logger.warning(
            "unpublish: withdrew the copy of %s but left the record alone -- the record "
            "under that slug names a different artifact or a different copy, so it "
            "belongs to a publication this call never withdrew",
            slug,
        )
    logger.info("artifact unpublished: slug=%s", slug)


# Sentinel prefix for the out-of-band-drift sync note, so refresh can both set
# and later clear it without clobbering a genuine push-conflict message.
_DRIFT_PREFIX = "The remote copy changed outside Kiro Crew"

# This prefix is not only displayed -- it is PERSISTED in `last_error` and matched
# back on the next reconcile. Publications written before the display-name rename
# carry the unspaced brand, so recognising only the current spelling would leave a
# pre-upgrade drift note stuck forever: the remote reconciles, the `elif` below
# never matches, and the banner never clears. Match both spellings when clearing;
# only the current one is ever written.
_DRIFT_PREFIXES = (_DRIFT_PREFIX, "The remote copy changed outside KiroCrew")


async def refresh_publication(slug: str) -> Artifact:
    """Reconcile the local publication's sharing state with the live
    destination (picks up visibility / shared-with changes made directly in the
    destination's UI). Best-effort — never raises; returns the (possibly
    updated) artifact.

    Deliberately does NOT touch the content concurrency token, so a genuine
    out-of-band *content* change still surfaces as a conflict on the next push
    rather than being silently clobbered.
    """
    store = get_default_store()
    art = await asyncio.to_thread(store.get, slug)
    pub = art.publication
    if pub is None:
        return art
    provider = _resolve_provider(pub.provider)
    if not provider.available():
        return art
    try:
        state = await provider.fetch_state(external_id=pub.artifact_id)
    except Exception as exc:  # pragma: no cover — best-effort
        logger.warning("refresh_publication failed for %s: %s", slug, exc)
        return art
    if not state:
        return art
    fields: dict = {}
    vis = state.get("visibility")
    if isinstance(vis, str) and vis in ("PRIVATE", "SHARED", "PUBLIC") and vis != pub.visibility:
        fields["visibility"] = vis
    shared = state.get("shared_with")
    if isinstance(shared, list):
        normalized = [str(a) for a in shared]
        if normalized != list(pub.shared_with):
            fields["shared_with"] = normalized
    # Out-of-band content/version drift: someone rolled the provider's live
    # pointer back to an older version, or edited the bytes directly. We do NOT
    # mirror it into Kiro Crew's append-only history; instead record a drift
    # message telling the user to publish again (re-publishing an already-published
    # artifact force-pushes Kiro Crew's current content as a new top version).
    # Kiro Crew stays authoritative.
    expected_dest_v = pub.version_map.get(str(pub.last_synced_kirocrew_version))
    cur_v = state.get("current_version")
    cur_sha = state.get("sha256")
    # Cloud STRICTLY ahead of our last sync is NOT drift-to-clobber: it's an
    # upstream-ahead edit (a collaborator with EDIT rights changed our cloud
    # copy) that the user can PULL into a new local snapshot — see
    # ``pull_upstream`` / ``upstream_status``. Only a NON-ahead mismatch (a
    # rollback to an older version, or an out-of-band edit at the SAME version
    # detected via sha) is genuine drift the drift message addresses.
    cloud_ahead = isinstance(cur_v, int) and expected_dest_v is not None and cur_v > expected_dest_v
    drifted = not cloud_ahead and (
        (isinstance(cur_v, int) and expected_dest_v is not None and cur_v != expected_dest_v)
        or (
            isinstance(cur_sha, str)
            and bool(pub.last_pushed_sha256)
            and cur_sha != pub.last_pushed_sha256
        )
    )
    # A live CRDT doc has no version/sha drift to reconcile — the remote
    # owns the doc. Never surface a drift message for a LIVE publication.
    if pub.collab_mode == "live":
        drifted = False
    if drifted:
        cur_v_str = f"v{cur_v}" if isinstance(cur_v, int) else "an unknown version"
        expected_str = (
            f"v{expected_dest_v}" if expected_dest_v is not None else "an unknown version"
        )
        drift_msg = (
            f"{_DRIFT_PREFIX}: it is showing {cur_v_str} (Kiro Crew published "
            f"{expected_str}). Publish the artifact again to re-publish Kiro Crew's "
            "current version."
        )
        if pub.last_error != drift_msg:
            fields["last_error"] = drift_msg
    elif pub.last_error.startswith(_DRIFT_PREFIXES):
        # A previously-flagged drift has been reconciled (e.g. a re-sync landed).
        fields["last_error"] = ""
    if not fields:
        return art
    logger.info("reconciled publication from destination: slug=%s fields=%s", slug, list(fields))
    return await asyncio.to_thread(lambda: store.update_publication(slug, **fields))


async def reprobe_notice(slug: str) -> Artifact:
    """Re-check the destination's serving state and bring a stale publish
    ``notice`` up to date. Best-effort — never raises; returns the (possibly
    updated) artifact.

    Nothing else revisits a publish ``notice`` once the rollout finishes, so the
    banner would stay forever. This asks :meth:`PublishProvider.serving_notice`
    and reconciles the record, never on a timer or without checking:

    - EMPTY pair -> the condition cleared; ``notice`` / ``notice_code`` are cleared.
    - Non-empty pair -> the stored notice is refreshed to match.
    - ``None`` or provider unavailable -> left as it was; an unverified notice is
      never cleared.

    A publication with no notice is a no-op, with no store write.
    """
    store = get_default_store()
    art = await asyncio.to_thread(store.get, slug)
    pub = art.publication
    if pub is None:
        return art
    # Nothing to reconcile if there is no stored notice. Skip the provider probe
    # AND the store write so a re-probe of an already-healthy publication costs
    # nothing.
    if not pub.notice and not pub.notice_code:
        return art
    try:
        provider = _resolve_provider(pub.provider)
    except PublishUnavailableError:
        # No provider registered under this name in this edition. The contract above
        # promises an unavailable provider leaves the notice exactly as it was, and
        # resolution failing is the strongest form of unavailable -- so it returns the
        # artifact unchanged rather than raising, which the handler would otherwise
        # surface as a 503 on a read-only reconcile the caller cannot act on.
        return art
    if not provider.available():
        return art
    try:
        probed = await provider.serving_notice(external_id=pub.artifact_id)
    except Exception as exc:  # pragma: no cover — best-effort
        logger.warning("reprobe_notice: serving_notice failed for %s: %s", slug, exc)
        return art
    if probed is None:
        # Provider cannot re-check — leave the stored notice untouched.
        return art
    notice_text, notice_code = probed
    # Redact provider-controlled text before persisting (parity with the other
    # provider-string sinks in this module) — it can embed remote URLs.
    notice_text = _redact_untrusted(str(notice_text or ""), "provider")
    notice_code = str(notice_code or "")
    if notice_text == pub.notice and notice_code == pub.notice_code:
        # Already in sync (e.g. still rolling out and unchanged) — no write.
        return art
    logger.info(
        "reprobe_notice: reconciled notice for %s (code %r -> %r)",
        slug,
        pub.notice_code,
        notice_code,
    )
    return await asyncio.to_thread(
        lambda: store.update_publication(slug, notice=notice_text, notice_code=notice_code)
    )


class DeleteWithdrawal(enum.Enum):
    """Outcome of ``delete_for_artifact`` -- the four states the caller must
    tell apart to decide whether the local delete may proceed.

    The local delete proceeds ONLY when there is nothing left to withdraw or the
    destination confirmed the withdrawal. Anything else refuses: a refused delete can
    be retried once the destination answers, while a world-readable copy whose only
    handle was erased cannot. There is no "accept the exposure" exit (``unpublish``
    keeps the record too).

    - ``NOTHING_PUBLISHED`` -- there is nothing to withdraw: the artifact was never
      published, or the destination it was bound to is CONFIRMED gone (a typed
      ``DriveNotFound``, never a string match on an error message). Delete proceeds.
    - ``UNREACHABLE`` -- the destination could not be reached, so the withdrawal was
      never attempted. The copy may still be served. Delete is REFUSED.
    - ``WITHDRAWN`` -- the destination confirmed the removal. Delete proceeds.
    - ``FAILED`` -- the destination was reachable and rejected the withdrawal. A later
      retry can succeed, so the record is the retry handle. Delete is REFUSED.
    """

    NOTHING_PUBLISHED = "nothing_published"
    UNREACHABLE = "unreachable"
    WITHDRAWN = "withdrawn"
    FAILED = "failed"


async def delete_for_artifact(art: Artifact) -> DeleteWithdrawal:
    """Withdraw the published copy of an artifact being deleted locally; return the
    :class:`DeleteWithdrawal` outcome, which the caller uses to allow or refuse the delete.

    Never touches the local store and never raises. ``UNREACHABLE`` (nothing was
    attempted, the copy may still be served) and ``FAILED`` (a reachable destination
    rejected it) both refuse the delete; only a typed ``DriveNotFound`` means nothing
    is left to withdraw.
    """
    if art.publication is None:
        return DeleteWithdrawal.NOTHING_PUBLISHED
    try:
        provider = _resolve_provider(art.publication.provider)
    except PublishUnavailableError as exc:
        # No provider registered under this name in this edition, so the withdrawal
        # cannot be attempted. The published copy is unaffected by that fact -- it may
        # still be served -- so this is "could not withdraw", not "nothing to withdraw",
        # and the caller refuses the delete.
        logger.warning(
            "delete_for_artifact: no reachable destination, so the published copy could "
            "NOT be withdrawn for %s (provider=%s): %s",
            art.slug,
            art.publication.provider,
            exc,
        )
        return DeleteWithdrawal.UNREACHABLE
    # Off the loop for the same reason as in `unpublish`: the probe may block on a
    # credential subprocess.
    if not await asyncio.to_thread(provider.reachable_for, external_id=art.publication.artifact_id):
        # Not reachable from here, so the withdrawal cannot be attempted at all. This is
        # NOT the same as "there is nothing to withdraw": the copy may well still be
        # served. It is reported as UNREACHABLE and the CALLER refuses the delete, because
        # failing loudly beats leaving a world-readable object whose only handle we were
        # about to erase.
        #
        # Scoped to THIS publication's account, not the registry default: with another
        # account still registered, the wide probe called a removed one reachable.
        logger.warning(
            "delete_for_artifact: destination not reachable, so the published copy "
            "could NOT be withdrawn for %s (provider=%s)",
            art.slug,
            art.publication.provider,
        )
        return DeleteWithdrawal.UNREACHABLE
    try:
        await provider.unpublish(external_id=art.publication.artifact_id)
    except DriveNotFound as exc:
        # CONFIRMED absent, by type rather than by matching stderr: the destination this
        # publication is bound to does not exist, so there is no object left to serve and
        # no handle worth keeping. This is the one failure that genuinely means "nothing
        # to withdraw", which is why it must be a type -- read off a message it would also
        # swallow a throttled or unauthorized reply and call a live copy gone.
        logger.warning(
            "delete_for_artifact: destination is gone, nothing left to withdraw for %s "
            "(provider=%s): %s",
            art.slug,
            art.publication.provider,
            exc,
        )
        return DeleteWithdrawal.NOTHING_PUBLISHED
    except Exception as exc:
        # Reachable but the withdrawal was rejected -- a retry can succeed, so the
        # caller must keep the publication record rather than strand the copy.
        logger.warning(
            "delete_for_artifact: destination copy may remain for %s (provider=%s): %s",
            art.slug,
            art.publication.provider,
            exc,
        )
        return DeleteWithdrawal.FAILED
    return DeleteWithdrawal.WITHDRAWN


# ── Bidirectional sync: pull + clone ─────────────────────────────────────────


def _kind_for_content_type(content_type: str) -> str:
    """Map an upstream content-type back to a KiroCrew artifact kind.

    Pulled/cloned artifacts arrive as *rendered* bytes — a widget's inner HTML
    is already wrapped in a standalone document, so HTML maps to ``html``, not
    ``widget`` (the inner-HTML form can't be recovered from the wrapped doc).
    Per-version ``kind`` recording (see ``ArtifactStore.update``) keeps a later
    revert to a pre-pull widget snapshot rendering as a widget.
    """
    ct = (content_type or "").lower()
    if "html" in ct:
        return "html"
    if "markdown" in ct:
        return "markdown"
    if "svg" in ct:
        return "svg"
    if "json" in ct:
        return "json"
    return "text"


# Content types we can safely pull into a local artifact as UTF-8 text. A binary
# upstream (image / PDF / Office doc) read as text would land as mojibake, so
# pull and clone refuse anything outside this allowlist and point the user back
# to the artifact registry.
_PULLABLE_CONTENT_TYPES = {
    "text/plain",
    "text/markdown",
    "text/html",
    "text/xml",
    "application/json",
    "application/xml",
    "image/svg+xml",
}


def _is_pullable_content_type(content_type: str) -> bool:
    """True when the upstream bytes are text we can render locally.

    Empty/unknown is treated as text (legacy publications stored no content-type).
    The text/* family and structured ``*+xml`` / ``*+json`` types are allowed;
    everything else (image/*, application/pdf, Office types, …) is refused so it
    is never read as UTF-8 and mangled.
    """
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if not ct:
        return True
    if ct in _PULLABLE_CONTENT_TYPES:
        return True
    return ct.startswith("text/") or ct.endswith("+xml") or ct.endswith("+json")


def _primary_source(art: Artifact) -> str | None:
    """Which upstream a default ('auto') pull/status reads from.

    Prefer my own cloud copy (``publication`` — the bidirectional collaborator
    case) when present, else the forked-from ``origin`` (``fork_metadata``). A
    forked-and-published artifact has BOTH; the publication is primary and the
    origin stays pullable via ``pull_upstream(source="origin")``.
    """
    if art.publication is not None:
        return "publication"
    if art.fork_metadata is not None:
        return "origin"
    return None


def _source_target(art: Artifact, source: str):
    """Resolve a source label → (provider_name, external_id, expected_cloud_v,
    is_publication), or ``None`` when that source isn't tracked."""
    if source == "publication" and art.publication is not None:
        pub = art.publication
        expected = pub.version_map.get(str(pub.last_synced_kirocrew_version))
        return (pub.provider, pub.artifact_id, expected, True)
    if source == "origin" and art.fork_metadata is not None:
        fm = art.fork_metadata
        # Resolve the origin against the provider the fork came from; legacy
        # records (pre multi-provider) carry no provider and fall back to the
        # default, preserving single-provider behavior.
        return (
            fm.upstream_provider or DEFAULT_PROVIDER,
            fm.upstream_artifact_id,
            fm.upstream_version,
            False,
        )
    return None


#: Ceiling on one ``PublishProvider.source_problem`` call from ``upstream_status``:
#: the status probe runs whenever an artifact page opens, so a slow destination
#: must not hold it.
SOURCE_PROBLEM_TIMEOUT_S = 5.0


async def _attach_source_problem(provider, ext_id: str, base: dict[str, object]) -> None:
    """Add the provider's reason the copy cannot be read to ``base``. Never raises."""
    try:
        found = await asyncio.wait_for(
            provider.source_problem(external_id=ext_id), SOURCE_PROBLEM_TIMEOUT_S
        )
    except Exception as exc:  # best-effort: a hook failure must not fail the probe
        logger.warning("upstream_status: source_problem failed for %s: %s", ext_id, exc)
        return
    if (
        isinstance(found, tuple)
        and len(found) == 2
        and all(isinstance(part, str) for part in found)
        and found[0].strip()
    ):
        base["source_notice"], base["source_notice_code"] = found[0], found[1]


async def upstream_status(slug: str) -> dict[str, object]:
    """Cheap (metadata-only) check of whether a tracked upstream has changes to
    pull. Reports the PRIMARY source (my publication if present, else the fork
    origin). Best-effort: a provider/network failure reports ``tracked`` with
    the flags defaulted to False so opening an artifact never blocks or errors.
    """
    store = get_default_store()
    art = await asyncio.to_thread(store.get, slug)
    base: dict[str, object] = {
        "tracked": art.publication is not None or art.fork_metadata is not None,
        "source": _primary_source(art),
        "upstream_ahead": False,
        "local_ahead": False,
        "live_dirty": bool(art.live_dirty),
        "conflict": False,
        "cloud_version": None,
        "local_version": art.version,
    }
    source = base["source"]
    # File-backed artifacts participate fully: drift detection reads only
    # remote metadata/content (no local file access), and ``pull_upstream``
    # writes pulled content through to the backing file (the old
    # blanket suppression made a published working file silently push-only).
    if not isinstance(source, str):
        return base
    target = _source_target(art, source)
    if target is None:
        return base
    provider_name, ext_id, expected_v, is_pub = target
    try:
        # Best-effort contract: resolving the provider must not raise out of
        # here. In the public edition (empty registry) — or when a tracked
        # publication/fork_metadata survives from a companion edition (snapshot
        # restore) with no matching provider — ``_resolve_provider`` raises
        # ``PublishUnavailableError``; degrade to the base tracked payload so the
        # detail page's drift banner never turns a status probe into an error.
        provider = _resolve_provider(provider_name)
    except PublishError as exc:
        logger.warning("upstream_status: provider unavailable for %s: %s", slug, exc)
        return base
    if not provider.available():
        # Listed but not usable here (e.g. its account is gone): fetch_state
        # cannot run, but the provider may still say why the copy is out of reach.
        await _attach_source_problem(provider, ext_id, base)
        return base
    try:
        state = await provider.fetch_state(external_id=ext_id)
    except Exception as exc:  # best-effort
        logger.warning("upstream_status: fetch_state failed for %s: %s", slug, exc)
        await _attach_source_problem(provider, ext_id, base)
        return base
    if state is None:
        # Unreadable is not the same as "nothing to sync": let the provider say
        # why, then carry on exactly as before.
        await _attach_source_problem(provider, ext_id, base)
    cur_v = state.get("current_version") if state else None
    # LIVE (CRDT): snapshot_seq bumps on mere viewing (presence/reveal), so a
    # seq-based "upstream_ahead" produces phantom pull banners. Detect drift by
    # hashing the remote body and comparing to the baseline recorded at last
    # sync — remote-vs-remote, immune to both the provider's markdown canonicalization
    # and its view-triggered seq bumps. A CRDT never conflicts (edits merge).
    if is_pub and art.publication is not None and art.publication.collab_mode == "live":
        pub = art.publication
        remote_hash = await _live_remote_hash(provider, ext_id)
        baseline = pub.last_synced_remote_hash
        upstream_ahead = bool(baseline) and bool(remote_hash) and remote_hash != baseline
        local_ahead_live = (
            art.version > pub.last_synced_kirocrew_version
            # Wrapper envelope changed since last push — widget needs re-render.
            or (art.kind == "widget" and WRAPPER_REVISION > (pub.wrapper_revision or 0))
        )
        base.update(
            {
                "upstream_ahead": bool(upstream_ahead),
                "local_ahead": bool(local_ahead_live),
                "conflict": False,
                "cloud_version": cur_v if isinstance(cur_v, int) else None,
            }
        )
        return base
    upstream_ahead = isinstance(cur_v, int) and expected_v is not None and cur_v > expected_v
    local_ahead = (
        is_pub
        and art.publication is not None
        and (
            art.version > art.publication.last_synced_kirocrew_version
            # Wrapper envelope changed since last push — widget needs re-render.
            or (art.kind == "widget" and WRAPPER_REVISION > (art.publication.wrapper_revision or 0))
        )
    )
    base.update(
        {
            "upstream_ahead": bool(upstream_ahead),
            "local_ahead": bool(local_ahead),
            "conflict": bool(upstream_ahead and local_ahead),
            "cloud_version": cur_v if isinstance(cur_v, int) else None,
        }
    )
    return base


async def pull_upstream(
    slug: str, *, source: str = "auto", actor: str = "user"
) -> dict[str, object]:
    """Pull an upstream-ahead version into a NEW local append-only snapshot.

    Works for a fork's ``origin`` and my own ``publication``; ``source`` picks one
    (``auto`` = publication if present, else origin). Rules:

    - Pulls only when upstream is strictly ahead. Never auto-republishes the pulled
      bytes (content-laundering law); the next explicit snapshot pushes normally.
    - Never refuses: ``live_dirty`` edits are first saved as a local-only checkpoint,
      written straight through the store so auto-sync cannot upload them over the
      upstream being pulled.
    - Non-text content types are refused (they would become UTF-8 mojibake).
    - File-backed (``source_path``) artifacts get the pulled content written to the
      file under the store's ``resolve()`` + ``is_sensitive_path`` guards; the
      pre-pull bytes stay in history.

    Best-effort: never raises for provider failures.
    """
    store = get_default_store()
    art = await asyncio.to_thread(store.get, slug)
    if art.publication is None and art.fork_metadata is None:
        return {"pulled": False, "reason": "not tracked", "tracked": False}
    if source == "auto":
        source = _primary_source(art) or "publication"
    target = _source_target(art, source)
    if target is None:
        return {"pulled": False, "reason": f"no {source} upstream", "tracked": True}
    provider_name, ext_id, expected_v, is_pub = target
    provider = _resolve_provider(provider_name)
    if not provider.available():
        return {"pulled": False, "reason": "provider unavailable", "tracked": True}
    try:
        state = await provider.fetch_state(external_id=ext_id)
    except Exception as exc:  # pragma: no cover — best-effort
        logger.warning("pull_upstream: fetch_state failed for %s: %s", slug, exc)
        return {"pulled": False, "reason": "fetch_state failed", "tracked": True}
    cur_v = state.get("current_version") if state else None
    upstream_ahead = isinstance(cur_v, int) and expected_v is not None and cur_v > expected_v
    if not upstream_ahead:
        return {"pulled": False, "reason": "up to date", "source": source, "cloud_version": cur_v}
    # Never refuse a pull: unsaved edits (live_dirty) are snapshotted FIRST as a
    # local-only checkpoint, straight through the store so auto_sync cannot upload
    # them over the upstream being pulled.
    preserved_version: int | None = None
    if art.live_dirty:
        try:
            checkpoint = await asyncio.to_thread(
                lambda: store.update(slug, snapshot=True, actor=actor)
            )
            preserved_version = checkpoint.version
        except Exception as exc:  # pragma: no cover — checkpoint must not 500
            logger.warning("pull_upstream: checkpoint failed for %s: %s", slug, exc)
            return {"pulled": False, "reason": "checkpoint failed", "source": source}
    pulled = await provider.fetch_content(external_id=ext_id)
    if not pulled or not pulled.get("content"):
        return {"pulled": False, "reason": "fetch_content unavailable", "source": source}
    # Content-type allowlist: pulled bytes are read as UTF-8 text, so a binary
    # upstream would arrive as mojibake. Refuse non-text up front (open it in
    # the publishing provider instead) rather than writing garbage into a new local version.
    if not _is_pullable_content_type(str(pulled.get("content_type") or "")):
        return {
            "pulled": False,
            "reason": f"unsupported content type for local pull — open it in {provider.display_name}",
            "source": source,
            "content_type": pulled.get("content_type"),
            "preserved_version": preserved_version,
        }
    # A widget published remotely is stored as a wrapped standalone document.
    # On pull we recover the original inner fragment from the wrapper's
    # sentinels: success keeps it a WIDGET (still inline-embeddable in chat, no
    # regression); failure (a foreign or pre-sentinel document) degrades it to
    # html, since keeping kind=="widget" on a full document would double-wrap it
    # on the next push. Non-widget kinds round-trip unchanged (pull_kind None).
    pulled_content = str(pulled["content"])
    pull_kind: str | None = None
    if art.kind == "widget":
        inner = unwrap_widget_html(pulled_content)
        if inner is not None:
            pulled_content = inner  # recovered fragment → stays a widget
        else:
            pull_kind = _kind_for_content_type(str(pulled.get("content_type") or ""))
    try:
        updated = await asyncio.to_thread(
            lambda: store.update(
                slug, content=pulled_content, kind=pull_kind, actor=actor, snapshot=True
            )
        )
    except Exception as exc:  # pragma: no cover — pull must not 500
        logger.warning("pull_upstream: write-back failed for %s: %s", slug, exc)
        return {"pulled": False, "reason": "write-back failed", "source": source}
    # Prefer the version the fetch reported, fall back to the pre-pull remote
    # state, and 0 when neither carries an integer version.
    pcv = pulled.get("current_version")
    if isinstance(pcv, int):
        cloud_dest_v = pcv
    elif isinstance(cur_v, int):
        cloud_dest_v = cur_v
    else:
        cloud_dest_v = 0
    if is_pub and updated.publication is not None:
        upub = updated.publication
        version_map = dict(upub.version_map)
        version_map[str(updated.version)] = cloud_dest_v
        extra_pull: dict[str, object] = {}
        if upub.collab_mode == "live":
            extra_pull["last_synced_remote_hash"] = hashlib.sha256(
                str(pulled.get("content") or "").encode("utf-8")
            ).hexdigest()
        prev_sha = upub.last_pushed_sha256
        await asyncio.to_thread(
            lambda: store.update_publication(
                slug,
                last_synced_kirocrew_version=updated.version,
                last_pushed_sha256=str(pulled.get("sha256") or prev_sha),
                version_map=version_map,
                last_error="",
                notice="",
                notice_code="",
                **extra_pull,
            )
        )
    elif not is_pub and updated.fork_metadata is not None:
        await asyncio.to_thread(
            lambda: store.update_fork_metadata(slug, upstream_version=cloud_dest_v)
        )
    logger.info(
        "pull_upstream: pulled cloud v%s into %s (local v%s, source=%s)",
        cur_v,
        slug,
        updated.version,
        source,
    )
    return {
        "pulled": True,
        "version": updated.version,
        "preserved_version": preserved_version,
        "source": source,
        "cloud_version": cur_v,
        "upstream_ahead": False,
    }


# Serializes clone so two concurrent clones of the same cloud artifact can't
# both pass the "not local yet" check and create duplicate local copies
# (find-then-create is otherwise a non-atomic check-then-act).
_clone_lock = LoopBoundLock()


async def clone_from_remote(artifact_id: str, *, provider_name: str = DEFAULT_PROVIDER) -> Artifact:
    """Clone a remote artifact into the local store as a bidirectional copy.

    The local copy links to the same remote copy via a ``publication``: pulls bring
    collaborators' edits down, snapshots push back up.

    A clone always turns ``auto_sync`` on, and permission never changes it. The
    provider decides each push live, so later grants and revokes apply. A sharing
    read cannot prove I lack write access (rights may come via a group we cannot
    resolve), so no push is disabled up front; a denied push sets ``last_error`` and
    leaves the edits local. Fork is for a copy meant to diverge.
    Idempotent via ``find_by_artifact_id``.
    """
    store = get_default_store()
    existing = await asyncio.to_thread(
        lambda: store.find_by_artifact_id(artifact_id, provider=provider_name)
    )
    if existing is not None:
        return existing
    provider = _resolve_provider(provider_name)
    if not await provider.ensure_ready():
        raise PublishUnavailableError(provider.install_hint)
    pulled = await provider.fetch_content(external_id=artifact_id)
    if not pulled:
        raise PublishError(
            f"could not open artifact {artifact_id} — it may be too large to "
            f"open locally, or unavailable. Open it in {provider.display_name} instead."
        )
    # Content-type allowlist (same guard as pull): clone reads the bytes as
    # UTF-8 text, so a binary upstream would arrive as mojibake. Refuse non-text.
    if not _is_pullable_content_type(str(pulled.get("content_type") or "")):
        raise PublishError(
            f"artifact {artifact_id} is not a text artifact "
            f"(content-type {pulled.get('content_type')!r}); clone supports "
            f"HTML / markdown / text / SVG / JSON. Open it in {provider.display_name} instead."
        )
    owner = str(pulled.get("owner") or "")
    shared = [s for s in (pulled.get("shared_with") or []) if isinstance(s, str)]
    content = str(pulled.get("content") or "")
    kind = _kind_for_content_type(str(pulled.get("content_type") or ""))
    if kind == "html":
        inner = unwrap_widget_html(content)
        if inner is not None:
            content = inner
            kind = "widget"
    async with _clone_lock:
        existing = await asyncio.to_thread(
            lambda: store.find_by_artifact_id(artifact_id, provider=provider_name)
        )
        if existing is not None:
            return existing
        art = await asyncio.to_thread(
            lambda: store.create(
                name=str(pulled.get("title") or "Artifact"),
                content=content,
                kind=kind,
                source="import",
                description="",
                tags=[t for t in pulled.get("tags", []) if isinstance(t, str)],
            )
        )
        try:
            cloud_dest_v = int(pulled.get("current_version") or 1)
        except (TypeError, ValueError):
            cloud_dest_v = 1
        pub = ArtifactPublication(
            artifact_id=artifact_id,
            view_url=str(pulled.get("view_url") or ""),
            provider=provider.name,
            visibility=str(pulled.get("visibility") or "PRIVATE"),
            shared_with=shared,
            auto_sync=True,
            collab_mode=_collab_mode_for(provider),
            last_pushed_sha256=str(pulled.get("sha256") or ""),
            last_synced_kirocrew_version=art.version,
            version_map={str(art.version): cloud_dest_v},
            published_at=_now_iso(),
            published_by=owner,
            last_error="",
            notice="",
            notice_code="",
        )
        logger.info("clone_from_remote: %s as slug=%s", artifact_id, art.slug)
        if pub.collab_mode == "live":
            pub.last_synced_remote_hash = hashlib.sha256(
                str(pulled.get("content") or "").encode("utf-8")
            ).hexdigest()
        await asyncio.to_thread(store.set_publication, art.slug, pub)
        return await asyncio.to_thread(store.get, art.slug)


async def fork_from_remote(external_id: str, *, provider_name: str = DEFAULT_PROVIDER) -> Artifact:
    """Fork a remote artifact into the local store as an INDEPENDENT copy with
    pull-only lineage (``fork_metadata``).

    Provider-agnostic generalization of the original provider-specific fork handler.
    Unlike :func:`clone_from_remote`, a fork is NOT bound to the upstream for
    push — it is your own divergent artifact (``collab_mode`` stays the local
    default ``"mirror"``); ``pull_latest(source="origin")`` re-fetches the
    upstream as a pull-only update, and publishing it later mints a fresh
    ``publication``. Reads the upstream via ``fetch_content`` behind the same
    content-type allowlist + widget-unwrap as clone.
    """
    store = get_default_store()
    provider = _resolve_provider(provider_name)
    if not await provider.ensure_ready():
        raise PublishUnavailableError(provider.install_hint)
    pulled = await provider.fetch_content(external_id=external_id)
    if not pulled:
        raise PublishError(
            f"could not open artifact {external_id} — it may be too large to "
            f"open locally, or unavailable. Open it in {provider.display_name} instead."
        )
    if not _is_pullable_content_type(str(pulled.get("content_type") or "")):
        raise PublishError(
            f"artifact {external_id} is not a text artifact "
            f"(content-type {pulled.get('content_type')!r}); fork supports "
            f"HTML / markdown / text / SVG / JSON. Open it in {provider.display_name} instead."
        )
    content = str(pulled.get("content") or "")
    kind = _kind_for_content_type(str(pulled.get("content_type") or ""))
    if kind == "html":
        inner = unwrap_widget_html(content)
        if inner is not None:
            content = inner
            kind = "widget"
    owner = str(pulled.get("owner") or "")
    try:
        upstream_v = int(pulled.get("current_version") or 1)
    except (TypeError, ValueError):
        upstream_v = 1
    original_tags = [t for t in pulled.get("tags", []) if isinstance(t, str)]
    tags = original_tags + (["forked"] if "forked" not in original_tags else [])
    art = await asyncio.to_thread(
        lambda: store.create(
            name=str(pulled.get("title") or "Forked artifact"),
            content=content,
            kind=kind,
            source="import",
            description=(
                f"Forked from {owner or 'a teammate'}'s {provider.display_name} "
                f"artifact on {_now_iso()[:10]}"
            ),
            tags=tags,
        )
    )
    fm = ForkMetadata(
        upstream_artifact_id=external_id,
        upstream_url=str(pulled.get("view_url") or ""),
        upstream_owner=owner,
        upstream_version=upstream_v,
        forked_at=_now_iso(),
        upstream_provider=provider.name,
    )
    await asyncio.to_thread(store.set_fork_metadata, art.slug, fm)
    logger.info("fork_from_remote: %s (%s) as slug=%s", external_id, provider.name, art.slug)
    return await asyncio.to_thread(store.get, art.slug)


async def overwrite_upstream(slug: str) -> dict[str, object]:
    """Force the local content to become the remote's current version even when
    the remote moved ahead — WITHOUT pulling the remote's (possibly untrusted)
    bytes into the local store first.

    The provider's optimistic-concurrency guard normally rejects a push when the
    remote moved ahead. Overwrite resolves the remote's CURRENT token first, then
    force-pushes the local content with that token so the push lands as a NEW
    remote version carrying the local content. The superseded remote version
    (e.g. a collaborator's edit) STAYS in the remote's version history — the
    provider has no delete-version primitive — so local and remote histories are
    not byte-identical, but ``version_map`` keeps the local->remote mapping
    coherent. The remote bytes are never written into the local store.

    Best-effort: never raises for provider failures (records ``last_error``).
    """
    store = get_default_store()
    art = await asyncio.to_thread(store.get, slug)
    pub = art.publication
    if pub is None:
        return {
            "overwritten": False,
            "reason": "not a publication (only a push target can be overwritten)",
            "tracked": art.fork_metadata is not None,
        }
    if pub.collab_mode == "live":
        provider = _resolve_provider(pub.provider)
        if not provider.available():
            return {"overwritten": False, "reason": "provider unavailable", "tracked": True}
        # `last_error` is this operation's own outcome, so clearing it is honest. The
        # serving notice is NOT: it describes the DELIVERY NETWORK, which an overwrite
        # does not probe, so blanking it here asserts a link works when nothing checked.
        # Preserved and cleared only by `reprobe_notice`, which asks the destination --
        # the same rule the push path follows, for the same reason.
        await asyncio.to_thread(
            lambda: store.update_publication(
                slug,
                auto_sync=True,
                last_error="",
                notice=pub.notice,
                notice_code=pub.notice_code,
            )
        )
        await push_version(await asyncio.to_thread(store.get, slug), force=True)
        refreshed = await asyncio.to_thread(store.get, slug)
        rpub = refreshed.publication
        if rpub is not None and rpub.last_error:
            return {"overwritten": False, "reason": rpub.last_error, "tracked": True}
        cloud_v = rpub.version_map.get(str(refreshed.version)) if rpub is not None else None
        logger.info("overwrite_upstream (live): pushed local v%s to %s", refreshed.version, slug)
        return {
            "overwritten": True,
            "local_version": refreshed.version,
            "cloud_version": cloud_v,
        }
    provider = _resolve_provider(pub.provider)
    if not provider.available():
        return {"overwritten": False, "reason": "provider unavailable", "tracked": True}
    try:
        state = await provider.fetch_state(external_id=pub.artifact_id)
    except Exception as exc:  # pragma: no cover — best-effort
        logger.warning("overwrite_upstream: fetch_state failed for %s: %s", slug, exc)
        return {"overwritten": False, "reason": "fetch_state failed", "tracked": True}
    cur_sha = state.get("sha256") if state else None
    await asyncio.to_thread(
        lambda: store.update_publication(
            slug,
            last_pushed_sha256=(
                str(cur_sha) if isinstance(cur_sha, str) and cur_sha else pub.last_pushed_sha256
            ),
            auto_sync=True,
            last_error="",
            # Same rule as the sibling branch above and the push path: the overwrite
            # establishes its own error state, never the delivery network's.
            notice=pub.notice,
            notice_code=pub.notice_code,
        )
    )
    await push_version(await asyncio.to_thread(store.get, slug), force=True)
    refreshed = await asyncio.to_thread(store.get, slug)
    rpub = refreshed.publication
    if rpub is not None and rpub.last_error:
        return {"overwritten": False, "reason": rpub.last_error, "tracked": True}
    cloud_v = rpub.version_map.get(str(refreshed.version)) if rpub is not None else None
    logger.info("overwrite_upstream: pushed local v%s over remote for %s", refreshed.version, slug)
    return {
        "overwritten": True,
        "local_version": refreshed.version,
        "cloud_version": cloud_v,
    }
