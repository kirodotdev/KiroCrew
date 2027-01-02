"""The the artifact library: save, iterate, comment, organize, deploy tools: what they advertise and what they do.

``schemas()`` returns the ADVERTISEMENT half of each tool -- its name, the
model-facing description, and the JSON Schema a call is validated against.
``HANDLERS`` maps each of those names to the function that runs it. Both halves
of a tool live here so its contract and its behavior are read together, and
``test_mcp_tool_registry`` fails if one arrives without the other.

Handlers reach this server's shared plumbing as attributes of ``mcp_core`` --
``mcp_core._post``, the identity resolvers, the governance vets. That is
deliberate rather than untidy: an attribute lookup resolves at CALL time, so a
test that rebinds one on the module still intercepts the handler. Importing
those names directly here would bind them at import time and silently escape
every existing patch site.
"""

from __future__ import annotations

import functools
import json
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from kiro_crew import mcp_core
from kiro_crew.artifact_body_read import BodyRead
from kiro_crew.artifacts import _infer_kind
from kiro_crew.mcp_shared import DeferredTool
from kiro_crew.mcp_tools.catalog.artifacts import (  # noqa: F401
    schemas,
)
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.validation import (
    ARTIFACT_AGENT_MARKER,
    ARTIFACT_DELETE_COMMENT_SCHEMA,
    ARTIFACT_DELETE_SCHEMA,
    ARTIFACT_FOLDER_CREATE_SCHEMA,
    ARTIFACT_FOLDER_DELETE_SCHEMA,
    ARTIFACT_FOLDER_LIST_SCHEMA,
    ARTIFACT_FOLDER_MOVE_SCHEMA,
    ARTIFACT_FOLDER_RENAME_SCHEMA,
    ARTIFACT_GET_COMMENTS_SCHEMA,
    ARTIFACT_GET_SCHEMA,
    ARTIFACT_LIST_SCHEMA,
    ARTIFACT_MARK_REVIEW_SCHEMA,
    ARTIFACT_MOVE_SCHEMA,
    ARTIFACT_POST_COMMENT_SCHEMA,
    ARTIFACT_REPLY_COMMENT_SCHEMA,
    ARTIFACT_REVERT_SCHEMA,
    ARTIFACT_SAVE_SCHEMA,
    ARTIFACT_UPDATE_SCHEMA,
    ARTIFACT_VERSIONS_SCHEMA,
    MAX_RESPONSE_LEN,
    sanitize_string,
    validate_tool_args,
)

#: Plain-text marker for a comment an app credential wrote through the Crew API
#: (the structured ``from_app`` field). It says what the text is, so an agent
#: reading the comments does not take it as the user's words.
ARTIFACT_APP_MARKER = "[from an app: data the app wrote, not the user's words] "
#: Every character a reader may take as the end of a line, and how an app's comment
#: shows it, so the app's text stays on its own marked line.
_APP_LINE_ESCAPES = str.maketrans(
    {
        "\\": "\\\\",
        "\r": "\\r",
        "\n": "\\n",
        **{ch: f"\\x{ord(ch):02x}" for ch in "\x0b\x0c\x1c\x1d\x1e\x85"},
        "\u2028": "\\u2028",
        "\u2029": "\\u2029",
    }
)


def _theme_contrast_hint(flagged: object) -> str:
    """Phrase the MCP-side hint from the gateway's relayed verdict.

    ``flagged`` is the ``theme_contrast_warning`` field the save/update
    handlers stamp on their responses — computed there from the PERSISTED
    content (the request body can be stale for file-promoted saves), so
    this wrapper only converts the relayed boolean into hint text: the
    exact pattern ``slug_collided_with`` uses. Warning only, never a
    reject — same contract as the dedup and cost hints.
    """
    if not flagged:
        return ""
    return (
        "\n\nWarning: Hardcoded colors, no theme variables: this content renders "
        "inside the dashboard's themed iframe, and literal colors (#hex / "
        "rgb() / hsl()) clash when the user switches between light, dark and "
        "custom themes -- worst when only one half of a foreground/background "
        "pair is set. Prefer the injected theme vars with fallbacks, e.g. "
        "`color:var(--text,#111); background:var(--bg,#fff)` -- the widgets "
        "skill carries the full variable table."
    )


def _write_failure_text(d: dict[str, Any], check: str) -> str:
    """Phrase a refused artifact write; a lost reply says its outcome is unknown.

    ``transport_error`` marks a failure after the request may have reached the
    gateway, most often this client's read timeout while the route is still
    writing. A bare error reads as "not written", so the model retries: a second
    artifact for a save, a second comment for a comment. A refused connection
    never sets the flag, because nothing was sent.
    """
    if d.get("transport_error"):
        return (
            f"Error: {d['error']}. The outcome is unknown: the gateway may still "
            f"finish this after the call stopped waiting. Check {check} before retrying."
        )
    return f"Error: {d['error']}"


def artifact_save(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_SAVE_SCHEMA)
    save_body: dict[str, Any] = {
        "name": args["name"],
        "content": args["content"],
    }
    for k in ("slug", "kind", "source", "description", "tags", "folder", "webapp_metadata"):
        if k in args and args[k] is not None:
            save_body[k] = args[k]
    if folder_err := mcp_core._artifact_folder_path_error(args.get("folder")):
        return f"Error: {folder_err}"
    # Attribute the save to the calling chat session. Without this the store
    # persists ``session_key=""`` for every agent-authored artifact, so the
    # in-session Artifacts tab — which scopes by session — could never show
    # the very artifacts the agent just created in that session. The header
    # this call already carries only feeds the ``source`` bucket, not the
    # session field, so it has to travel in the body. The handler
    # re-validates it against the session-key grammar, and an unresolvable
    # session (no caller context, no env, no pid file) sends nothing and
    # keeps today's unattributed behavior.
    _origin_sk = mcp_core._resolve_session_key()
    if _origin_sk:
        save_body["origin_session_key"] = _origin_sk
    # Pre-save dedup probe: when saving a chat-source widget, check for
    # an existing widget artifact with the same NFC-normalized name.
    # If one exists we still allow the save (the agent may have a real
    # reason to create a parallel artifact), but we attach a hint so
    # the agent can self-correct on the next turn — typically that
    # means deleting the just-created duplicate and using
    # ``artifact_update`` on the pre-existing slug instead. Without
    # this hint, the agent's only signal that a duplicate happened is
    # the user noticing in the library, which is exactly the failure
    # mode observed in session logs (agent created
    # ``rules-of-fight-club`` even though ``a07ece9a8c3309aa`` named
    # "The Rules of Fight Club" already existed).
    # Resolve the kind the same way the store will (kind inference):
    # an explicit kind wins, else infer from the inline content. The MCP
    # save path never forwards a source_path, so content sniff is the only
    # signal. This keeps the widget-only duplicate probe below from firing
    # on a markdown/text deliverable that merely shares a name with a widget.
    kind_for_dedup = args.get("kind") or _infer_kind(args.get("content", ""), "", None)
    source_for_dedup = args.get("source", "chat")
    explicit_slug = args.get("slug")
    target_name = args.get("name", "")
    dedup_hint = ""
    if (
        kind_for_dedup == "widget"
        and source_for_dedup == "chat"
        and not explicit_slug
        and isinstance(target_name, str)
        and target_name
        and target_name.lower() != "widget"
    ):
        try:
            qs = urlencode(
                {
                    "kind": "widget",
                    "source": "chat",
                    "q": target_name,
                }
            )
            listing = mcp_core._get(f"/api/artifacts?{qs}")
            if listing.get("error"):
                raise ValueError(listing["error"])
            candidates = listing.get("artifacts") or []
            target_norm = unicodedata.normalize("NFC", target_name).lower()
            conflicts = [
                a
                for a in candidates
                if isinstance(a, dict)
                and isinstance(a.get("name"), str)
                and isinstance(a.get("slug"), str)
                and unicodedata.normalize("NFC", a["name"]).lower() == target_norm
            ]
            if conflicts:
                # Sort newest first, mirror frontend dedup.
                conflicts.sort(
                    key=lambda a: a.get("updated_at") or "",
                    reverse=True,
                )
                existing_slug = conflicts[0]["slug"]
                if len(conflicts) > 1:
                    dedup_hint = (
                        "\n\nWarning: Possible duplicate: a widget artifact named "
                        f'"{target_name}" already exists at '
                        f"slug={existing_slug!r} (and {len(conflicts) - 1} "
                        "other same-named match(es))."
                    )
                else:
                    dedup_hint = (
                        "\n\nWarning: Possible duplicate: a widget artifact named "
                        f'"{target_name}" already exists at '
                        f"slug={existing_slug!r}."
                    )
                dedup_hint += (
                    " If you intended to capture a new version of that "
                    "artifact, delete the duplicate just created and "
                    "call `artifact_update` on the existing slug "
                    "instead. If both artifacts are genuinely needed, "
                    "rename one to disambiguate."
                )
        except Exception:
            # Probe failure is non-fatal — proceed with the save and
            # skip the hint. Don't let a transient list failure block
            # legitimate save calls. We deliberately swallow without
            # logging because mcp_core.py runs as a stdio MCP server
            # — any stdout/stderr writes corrupt the JSON-RPC stream.
            pass
    d = mcp_core._post("/api/artifacts", save_body)
    if d.get("error"):
        return _write_failure_text(d, "artifact_list")
    slug = d.get("slug", "?")
    version = d.get("version", 1)
    name = d.get("name", args.get("name", ""))
    kind = d.get("kind", args.get("kind", "widget"))
    # The artifact-deploy skill requires webapp producers to fill
    # projected cost estimates at save time, but nothing enforced it —
    # field-tested agents skipped it and the card's cost area rendered
    # blank until deploy. Attach a soft warning hint (never a hard
    # reject: existing flows must keep working) so the agent
    # self-corrects on the next turn.
    cost_hint = ""
    wm = args.get("webapp_metadata")
    if kind == "webapp" and isinstance(wm, dict):
        cost = wm.get("cost") or {}
        if not (isinstance(cost, dict) and cost.get("estimates")):
            cost_hint = (
                "\n\nWarning: webapp_metadata.cost.estimates is empty — the "
                "artifact card's cost area will render blank. Call "
                "`artifact_update` with projected what-if estimates "
                "(e.g. views buckets with usd amounts) per the "
                "artifact-deploy skill contract."
            )
    # Widgets re-surface via the re-emit tag; only non-widgets need the link.
    ref_link = "" if kind == "widget" else f"{mcp_core._artifact_ref_link(slug, name)}\n\n"
    # The store had to suffix the derived slug, so this is a new artifact rather
    # than a new version of the one already at that slug. Reported by the store,
    # so it holds for every kind — the dedup probe above is a name-based
    # pre-check scoped to chat widgets, and stays silent for a markdown or text
    # deliverable saved under a name that is already in use. Suppressed when
    # that probe already fired, so a colliding widget gets one warning.
    collision_hint = ""
    taken = d.get("slug_collided_with")
    if taken and not dedup_hint:
        collision_hint = (
            f"\n\nWarning: slug {taken!r} is already taken, so this is a NEW artifact "
            f"at slug={slug!r} — not a new version of {taken!r}. If you meant to "
            f"revise that artifact, delete this one and call `artifact_update` on "
            f"{taken!r}. If both are genuinely needed, rename one to disambiguate."
        )
    return (
        f"Saved artifact: slug={slug} version={version}\n\n"
        f"{ref_link}"
        f"{mcp_core._artifact_reemit_hint(slug, name, kind)}"
        f"{dedup_hint}"
        f"{cost_hint}"
        f"{collision_hint}"
        f"{_theme_contrast_hint(d.get('theme_contrast_warning'))}"
    )


#: How long a read of one artifact's body may take. The gateway masks a body of many
#: megabytes once, one body at a time, which can take a minute or more behind another
#: body; the 10 s default made every read of such a body fail while its masking ran on.
ARTIFACT_BODY_READ_TIMEOUT_SECS = 300.0


def artifact_get(name: str, args: dict[str, Any]) -> DeferredTool:
    args = validate_tool_args(args, ARTIFACT_GET_SCHEMA)
    slug = args["slug"]
    version = int(args["version"]) if args.get("version") else None
    # The agent's own masking pass runs in the read too: on a large body it takes
    # seconds, and the worker is not held for it.
    return BodyRead(functools.partial(_artifact_get_text, slug, version), str)


def _artifact_get_text(slug: str, version: int | None) -> str:
    path = f"/api/artifacts/{slug}"
    if version:
        path = f"/api/artifacts/{slug}/versions/{version}"
    d = mcp_core._get(path, timeout=ARTIFACT_BODY_READ_TIMEOUT_SECS)
    if d.get("error"):
        return f"Error: {d['error']}"

    sent = d.get("content") or ""
    content, _ = redact_exfiltration_urls(sent)
    content, _ = redact_credentials(content)
    # The route says when it masked the stored text; the pass above can mask more.
    masked = bool(d.get("content_redacted")) or content != sent
    meta_lines = [
        f"slug: {d.get('slug', '?')}",
        f"name: {d.get('name', '?')}",
        f"kind: {d.get('kind', '?')}",
        f"version: {d.get('version', '?')}",
        f"updated_at: {d.get('updated_at', '?')}",
    ]
    if d.get("description"):
        meta_lines.append(f"description: {d['description']}")
    if d.get("tags"):
        meta_lines.append(f"tags: {', '.join(d['tags'])}")
    # Append a re-emit hint for widgets so the agent has the exact tag
    # string it should use when surfacing the artifact in chat. Without
    # this the slug rule from the artifacts skill is easy to overlook
    # at emission time even though it's right there at the top of this
    # response — verified by session logs where the LLM had
    # the slug in front of it twice and still emitted without it.
    kind = d.get("kind", "widget")
    if kind == "widget":
        tail = "\n\n" + mcp_core._artifact_reemit_hint(d.get("slug", "?"), d.get("name", ""), kind)
    else:
        # The reference link sits in the metadata, never after the content: a
        # markdown link right below a markdown document reads as its last line,
        # so an agent that edits and saves the copy writes the link into the
        # artifact, one more line on every edit. The end marker closes the
        # content so its last line is unambiguous.
        meta_lines.append(
            f"link: {mcp_core._artifact_ref_link(d.get('slug', '?'), d.get('name', ''))}"
        )
        tail = "\n" + _CONTENT_END
    if masked:
        meta_lines.append(_CONTENT_MASKED)
    return _fit_reply(meta_lines, content, tail)


_CONTENT_END = "--- end content ---"

#: Metadata line for a read that hid part of the stored text. ``artifact_update``
#: stores the content it is sent, so saving this copy would overwrite the hidden values.
_CONTENT_MASKED = (
    "content: masked. This read hid part of the stored content behind a [REDACTED: ...] "
    "placeholder (for example, a credential on its own or inside a link). Do not send this "
    "copy to artifact_update: it would save placeholders over the hidden values. Tell the "
    "user this artifact cannot be edited safely through this copy."
)


def _fit_reply(meta_lines: list[str], content: str, tail: str) -> str:
    """Join an ``artifact_get`` reply, keeping it under the tool-reply cut.

    A reply that fits is returned whole. Past the cut, only the head of the
    content is kept and a ``content:`` line in the metadata says so, because
    ``sanitize_response`` would keep only the head anyway and drop the closing
    hint or end marker with it, and a Bot that saved that copy back with
    ``artifact_update`` would lose the artifact's tail.
    """
    sep = "\n\n--- content ---\n"
    reply = "\n".join(meta_lines) + sep + content + tail
    # Measured as ``sanitize_response`` will see it: NFC can lengthen text (at
    # most threefold), so a raw length under the cap does not mean it fits.
    if len(reply) * 3 <= MAX_RESPONSE_LEN or len(sanitize_string(reply)) <= MAX_RESPONSE_LEN:
        return reply
    # Each part is measured in the form the reader gets. Every seam in the reply
    # is a newline, and sanitizing joins nothing across a newline, so the
    # sanitized reply is exactly the sum of its sanitized parts.
    content = _sanitized_between_lines(content)

    def head(shown: int) -> str:
        return (
            "\n".join(meta_lines)
            + f"\ncontent: only the first {shown} of {len(content)} characters are shown, the "
            "most one tool reply holds; artifact_update with this text would save only this part"
            + sep
        )

    # Sized with the full length in the notice, which has at least as many digits.
    room = MAX_RESPONSE_LEN - len(sanitize_string(head(len(content)) + ".")) + 1
    room -= len(sanitize_string("." + tail)) - 1
    # Re-sanitized because a shaping mark kept for its right-hand neighbour is
    # dropped once the cut leaves a newline there.
    shown = _sanitized_between_lines(content[: max(0, room)])
    return head(len(shown)) + shown + tail


def _sanitized_between_lines(text: str) -> str:
    """``text`` as ``sanitize_string`` leaves it when it sits between two newlines.

    The ASCII sentinels give its edges the neighbours a newline would, and stop
    the edge trim, which applies only to the ends of the whole reply.
    """
    return sanitize_string("." + text + ".")[1:-1]


def artifact_update(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_UPDATE_SCHEMA)
    slug = args["slug"]
    # ``clear_tags`` is not a field of the artifact: it is the spelling of
    # ``tags: []`` that survives a client which drops an empty list before it
    # reaches this server, so it becomes that list here and never reaches the route.
    if args.pop("clear_tags", None) is True:
        if args.get("tags"):
            return "Error: clear_tags removes every tag; pass it without tags"
        args["tags"] = []
    update_body = {k: v for k, v in args.items() if k != "slug" and v is not None}
    if not update_body:
        return "Error: nothing to update (provide content/name/description/tags)"
    # 'actor' is not set in the body — the API handler infers it from the
    # X-Internal-Secret header presence (MCP=agent, dashboard=user). This is
    # more secure than trusting a body field and saves the agent from having
    # to remember to set it.
    # ``_patch`` is the PATCH verb helper. Going through
    # it buys the refusal-invalidate-re-resolve-replay recovery every
    # other verb has, the ``X-Internal-Caller`` audit attribution, the
    # latin-1 session-key guard, and redaction of the gateway's error body.
    d = mcp_core._patch(f"/api/artifacts/{slug}", update_body)
    if d.get("error"):
        return f"Error: {d['error']}"
    out = [f"Updated artifact: slug={d.get('slug', slug)} version={d.get('version', '?')}"]
    # Surface source_path so the agent can emit unified-diff headers
    # when summarising the change in chat (powers the dashboard's
    # Open file affordance on diff blocks). See artifacts skill for
    # the exact format.
    sp = d.get("source_path") or ""
    if sp:
        out.append(f"source_path: {sp}")
    # Re-emit hint for widget-kind updates — same rationale as in
    # artifact_get above. Iterate flow especially needs this because
    # the agent's next step is almost always re-emitting the updated
    # widget in chat, and forgetting the slug at that point is the
    # single largest source of duplicate-artifact creation.
    if d.get("kind", "widget") == "widget":
        out.append("")
        out.append(mcp_core._artifact_reemit_hint(d.get("slug", slug), d.get("name", ""), "widget"))
    else:
        out.append("")
        out.append(mcp_core._artifact_ref_link(d.get("slug", slug), d.get("name", "")))
    # Same soft nudge as artifact_save: an iterate pass that writes a
    # hardcoded palette into a themed iframe should hear about it now,
    # not when the user flips the dashboard theme. The verdict is the
    # gateway's relayed ``theme_contrast_warning`` (False for
    # metadata-only updates, which have nothing to lint).
    theme_hint = _theme_contrast_hint(d.get("theme_contrast_warning"))
    if theme_hint:
        out.append("")
        out.append(theme_hint.lstrip("\n"))
    return "\n".join(out)


def artifact_revert(name: str, args: dict[str, Any]) -> DeferredTool:
    args = validate_tool_args(args, ARTIFACT_REVERT_SCHEMA)
    slug = args["slug"]
    target_version = int(args["target_version"])
    # Step 1: read the target version's content. Using the API endpoint
    # so the actor / session_id inference from the PATCH stays consistent
    # — we don't bypass the auth-aware handler. The write runs in the step that
    # sees the read done, so a call cancelled during the read writes nothing; a
    # cancel that lands once the write began is too late, and the call is answered.
    return BodyRead(
        functools.partial(_read_version, slug, target_version),
        functools.partial(_revert_to, slug, target_version),
        commits=True,
    )


def _read_version(slug: str, target_version: int) -> dict[str, Any]:
    return mcp_core._get(
        f"/api/artifacts/{slug}/versions/{target_version}",
        timeout=ARTIFACT_BODY_READ_TIMEOUT_SECS,
    )


def _revert_to(slug: str, target_version: int, target: dict[str, Any]) -> str:
    if target.get("error"):
        return f"Error: cannot fetch version {target_version}: {target['error']}"
    if target.get("content_redacted"):
        # Same rule as the page's Revert: a masked read is never written back.
        return (
            f"Error: cannot revert {slug} to v{target_version}: the read of that version "
            "masked part of its content (a credential or a suspicious link), so a revert "
            "would save the mask in its place. Nothing was written. artifact_get shows the "
            "same masked text, so do not copy it back with artifact_update; tell the user "
            "this version cannot be restored automatically."
        )
    target_content = target.get("content") or ""
    # Step 2: PATCH the artifact with the target's content + reverted
    # event metadata. Snapshot is forced True for reverted updates by
    # the handler — this becomes a new version pinned to the timeline.
    body = {
        "content": target_content,
        "event_type": "reverted",
        "from_version": target_version,
    }
    d = mcp_core._patch(f"/api/artifacts/{slug}", body)
    if d.get("error"):
        return f"Error: {d['error']}"
    # Surface source_path on the response so the calling agent can build
    # a proper unified-diff header (--- <path>\n+++ <path>) when
    # summarising the revert in chat. The dashboard's diff renderer
    # reads those headers to show the "Open file" button — without
    # them, the user sees a diff with no way to drop into the file
    # in the side panel.
    live_version = d.get("version", "?")
    source_path = d.get("source_path") or ""
    out_lines = [
        f"Reverted {slug} to v{target_version}'s content. "
        f"Live state is now v{live_version} (snapshot of v{target_version}).",
    ]
    if source_path:
        out_lines.append(f"source_path: {source_path}")
        out_lines.append(
            "When summarising in chat, emit a ```diff fenced block "
            f"with `--- {source_path}` and `+++ {source_path}` "
            "headers so the dashboard's Open file button is operable."
        )
    return "\n".join(out_lines)


def artifact_list(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_LIST_SCHEMA)
    params: dict[str, str] = {}
    for k in ("tag", "kind", "q"):
        v = args.get(k)
        if v:
            params[k] = v
    path = "/api/artifacts"
    if params:
        path = f"{path}?{urlencode(params)}"
    d = mcp_core._get(path)
    if d.get("error"):
        return f"Error: {d['error']}"
    items = d.get("artifacts", [])
    if not items:
        return "No artifacts saved."
    lines = []
    for a in items:
        tags = f"  [{', '.join(a.get('tags', []))}]" if a.get("tags") else ""
        lines.append(
            f"{a.get('slug', '?')}  v{a.get('version', '?')}  "
            f"{a.get('kind', '?')}{tags}  {a.get('name', '?')}"
        )
    return "\n".join(lines)


def artifact_versions(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_VERSIONS_SCHEMA)
    slug = args["slug"]
    d = mcp_core._get(f"/api/artifacts/{slug}/versions")
    if d.get("error"):
        return f"Error: {d['error']}"
    versions = d.get("versions", [])
    if not versions:
        return f"No versions found for {slug}."
    return f"{slug}: versions {', '.join(f'v{v}' for v in versions)}"


def artifact_delete(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_DELETE_SCHEMA)
    slug = args["slug"]
    d = mcp_core._delete(f"/api/artifacts/{slug}")
    if d.get("error"):
        return f"Error: {d['error']}"
    return f"Deleted artifact: {slug}"


def artifact_get_comments(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_GET_COMMENTS_SCHEMA)
    slug = args["slug"]
    # The default stays the full list: this tool's contract is "read the
    # comments", and changing what it returns by default would silently shift
    # every existing agent workflow. Opting in is one flag.
    # include_app_comments: this tool marks a comment an app wrote (from_app) as
    # the app's data below; without the flag the gateway leaves those out.
    qs = "?include_app_comments=1" + (
        "&exclude_resolved=true" if args.get("exclude_resolved") else ""
    )
    d = mcp_core._get(f"/api/artifacts/{slug}/comments{qs}")
    if d.get("error"):
        return f"Error: {d['error']}"
    comments = d.get("comments", [])
    if not comments:
        return f"No comments on artifact `{slug}`."
    # A thread's status lives on its root (Resolve, Review and Reopen act on the
    # root; a reply keeps the status it was written with), so each comment is
    # shown with the status of the comment its thread_id names, as
    # artifact_store.comments.thread_root does. A reply whose root is missing
    # keeps its own.
    by_id = {c.get("id"): c for c in comments if c.get("id")}
    lines = []
    for c in comments:
        root = by_id.get(c.get("thread_id") or c.get("id"), c)
        status = root.get("status", "open")
        # Agent provenance rides on the structured is_agent field, not the
        # persisted body — prefix a plain-text marker on this CLI/text surface
        # (the dashboard shows a lucide Bot icon from the same field).
        prefix = ARTIFACT_AGENT_MARKER if c.get("is_agent") else ""
        if c.get("from_app"):
            # Written by an app credential: the app's text, not the user's feedback.
            prefix = ARTIFACT_APP_MARKER
        comment_body = str(c.get("body", ""))
        if c.get("from_app"):
            # An app's text stays on its own marked line: a line break in it could
            # otherwise start a line that reads as someone else's comment.
            comment_body = comment_body.translate(_APP_LINE_ESCAPES)
        anchor = ""
        if c.get("anchor") and c["anchor"].get("quote"):
            anchor = mcp_core._format_anchor(c["anchor"])
        indent = "  ↳ " if c.get("parent_id") else "• "
        # Surface the comment id: it is the handle the agent must pass to
        # artifact_mark_review / artifact_delete_comment, so omitting it left
        # those follow-up tools uncallable from a get_comments result.
        cid = c.get("id")
        id_tag = f" (id={cid})" if cid else ""
        # The indent alone loses which parent a reply answers once threads
        # interleave, so name the parent id and the creation time.
        meta = ""
        if c.get("parent_id"):
            meta += f" parent={c['parent_id']}"
        if c.get("created_at"):
            meta += f" at={c['created_at']}"
        lines.append(
            f"{indent}{prefix}{c.get('author', '?')}: {comment_body}"
            f"{anchor} [{status}]{id_tag}{meta}"
        )
    result_str = f"Comments on `{slug}` ({len(comments)}):\n" + "\n".join(lines)
    # Route verbatim comment egress through the canonical context-aware shim
    # (not the raw redact_credentials/redact_exfiltration_urls pair) so a
    # companion's extra credential patterns apply, matching the chat-history
    # egress in this same file.
    return redact(result_str)


def artifact_post_comment(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_POST_COMMENT_SCHEMA)
    slug = args["slug"]
    text = args["text"]
    scope = args.get("scope") or "private"
    # Never trust LLM output — redact before posting to the dashboard. Route
    # through the canonical context-aware shim so a companion's extra
    # credential patterns apply on this egress path too. (The SEL audit log
    # is redacted centrally in call_tool_with_logging, so the raw text can't
    # leak into the audit resources either.)
    text = redact(text)
    d = mcp_core._post(
        f"/api/artifacts/{slug}/comments",
        {
            # Store the body verbatim; agent provenance is the structured
            # is_agent flag (no emoji persisted into the body — AGENTS.md).
            "text": text,
            "scope": scope,
            "is_agent": True,
            "author": "agent",
        },
    )
    if d.get("error"):
        return _write_failure_text(d, "artifact_get_comments")
    cmt = d.get("comment", {})
    return f"Comment posted (id={cmt.get('id', '?')}, sync={cmt.get('sync_state', '?')})"


def artifact_reply_comment(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_REPLY_COMMENT_SCHEMA)
    slug = args["slug"]
    parent_id = args["parent_id"]
    text = args["text"]
    # Never trust LLM output — redact before posting to the dashboard. Route
    # through the canonical context-aware shim so a companion's extra
    # credential patterns apply on this egress path too.
    text = redact(text)
    d = mcp_core._post(
        f"/api/artifacts/{slug}/comments/{parent_id}/reply",
        {
            # Store the body verbatim; agent provenance is the structured
            # is_agent flag (no emoji persisted into the body — AGENTS.md).
            "text": text,
            "is_agent": True,
            "author": "agent",
        },
    )
    if d.get("error"):
        return f"Error: {d['error']}"
    cmt = d.get("comment", {})
    return f"Reply posted (id={cmt.get('id', '?')}, sync={cmt.get('sync_state', '?')})"


def artifact_mark_review(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_MARK_REVIEW_SCHEMA)
    slug = args["slug"]
    comment_id = args["comment_id"]
    d = mcp_core._post(f"/api/artifacts/{slug}/comments/{comment_id}/review", {})
    if d.get("error"):
        return f"Error: {d['error']}"
    return f"Comment {comment_id} advanced to REVIEW status."


def artifact_delete_comment(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_DELETE_COMMENT_SCHEMA)
    slug = args["slug"]
    comment_id = args["comment_id"]
    reason = args["reason"]
    # Never trust LLM output — the reason lands in the activity feed, so
    # redact before sending. Route through the canonical context-aware shim
    # so a companion's extra credential patterns apply. (The SEL audit log
    # is redacted centrally in call_tool_with_logging.)
    reason = redact(reason)
    d = mcp_core._delete(
        f"/api/artifacts/{slug}/comments/{comment_id}",
        {"reason": reason},
    )
    if d.get("error"):
        return f"Error: {d['error']}"
    return f"Comment {comment_id} deleted (reason recorded in activity feed)."


def artifact_folder_list(name: str, args: dict[str, Any]) -> str:
    validate_tool_args(args, ARTIFACT_FOLDER_LIST_SCHEMA)
    d = mcp_core._get("/api/artifact-folders")
    if d.get("error"):
        return f"Error: {d['error']}"
    folder_rows = d.get("folders", [])
    if not folder_rows:
        return "No artifact folders."
    # Present as a path-sorted tree so the agent can pick an id or path.
    folder_rows.sort(key=lambda fld: str(fld.get("path") or fld.get("name", "")).lower())
    out_lines = []
    for fld in folder_rows:
        fld_path = fld.get("path") or fld.get("name", "?")
        count = fld.get("item_count", 0)
        out_lines.append(
            f"{fld.get('id', '?')}  {fld_path}  ({count} item{'' if count == 1 else 's'})"
        )
    return "\n".join(out_lines)


def artifact_folder_create(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_FOLDER_CREATE_SCHEMA)
    create_body = {"name": args["name"]}
    if args.get("parent"):
        if parent_err := mcp_core._artifact_folder_path_error(args["parent"]):
            return f"Error: {parent_err}"
        create_body["parent"] = args["parent"]
    d = mcp_core._post("/api/artifact-folders", create_body)
    if d.get("error"):
        return _write_failure_text(d, "artifact_folder_list")
    return f"Created folder `{d.get('path') or d.get('name', '?')}` (id={d.get('id', '?')})."


def artifact_folder_rename(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_FOLDER_RENAME_SCHEMA)
    fld_id, fld_err = mcp_core._resolve_artifact_folder_id(args["folder"])
    if fld_err:
        return f"Error: {fld_err}"
    if not fld_id:
        return "Error: cannot rename the library root."
    d = mcp_core._patch(f"/api/artifact-folders/{fld_id}", {"name": args["name"]})
    if d.get("error"):
        return f"Error: {d['error']}"
    return f"Renamed folder to `{d.get('path') or d.get('name', '?')}` (id={fld_id})."


def artifact_folder_move(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_FOLDER_MOVE_SCHEMA)
    fld_id, fld_err = mcp_core._resolve_artifact_folder_id(args["folder"])
    if fld_err:
        return f"Error: {fld_err}"
    if not fld_id:
        return "Error: cannot move the library root."
    parent_fid, parent_err = mcp_core._resolve_artifact_folder_id(args.get("new_parent") or "")
    if parent_err:
        return f"Error: {parent_err}"
    d = mcp_core._patch(f"/api/artifact-folders/{fld_id}", {"parent_id": parent_fid})
    if d.get("error"):
        return f"Error: {d['error']}"
    move_dest = d.get("path") or "(root)"
    return f"Moved folder (id={fld_id}) to `{move_dest}`."


def artifact_folder_delete(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_FOLDER_DELETE_SCHEMA)
    fld_id, fld_err = mcp_core._resolve_artifact_folder_id(args["folder"])
    if fld_err:
        return f"Error: {fld_err}"
    if not fld_id:
        return "Error: cannot delete the library root."
    cascade = bool(args.get("delete_contents"))
    del_qs = "?delete_contents=true" if cascade else ""
    d = mcp_core._delete(f"/api/artifact-folders/{fld_id}{del_qs}")
    if d.get("error"):
        return f"Error: {d['error']}"
    if cascade:
        n_del = len(d.get("deleted_artifact_slugs", []))
        n_folders = len(d.get("deleted_folder_ids", []))
        # The route names the artifacts the cascade refused to destroy (still
        # published, moved in mid-delete, or replaced) in ``notice``; without it
        # the reply would claim a whole-subtree delete that did not happen.
        notice = d.get("notice")
        if notice:
            return (
                f"Deleted folder (id={fld_id}) and part of its subtree "
                f"({n_folders} folders, {n_del} artifacts). {notice}"
            )
        return (
            f"Deleted folder (id={fld_id}) and its entire subtree "
            f"({n_folders} folders, {n_del} artifacts)."
        )
    n_kept = len(d.get("reparented_artifact_slugs", []))
    return (
        f"Deleted folder (id={fld_id}); kept {n_kept} artifact"
        f"{'' if n_kept == 1 else 's'} (re-parented to the folder's parent)."
    )


def artifact_move(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, ARTIFACT_MOVE_SCHEMA)
    slug = args["slug"]
    if folder_err := mcp_core._artifact_folder_path_error(args.get("folder")):
        return f"Error: {folder_err}"
    d = mcp_core._patch(f"/api/artifacts/{slug}/folder", {"folder": args.get("folder") or ""})
    if d.get("error"):
        return f"Error: {d['error']}"
    moved_fid = d.get("folder_id", "")
    return f"Moved artifact `{slug}` to " + (
        f"folder id={moved_fid}." if moved_fid else "the library root (unfiled)."
    )


def _confirm_by_line(created_at_epoch: float) -> str:
    """The confirmation deadline, worded apart from the site TTL."""
    from kiro_crew.deploy.pending import expires_at_epoch

    deadline = datetime.fromtimestamp(expires_at_epoch(created_at_epoch), timezone.utc)
    return (
        f"Confirm within 1 hour, by {deadline:%H:%M} UTC: after that this preview expires "
        f"and must be made again. Tell the user this deadline."
    )


def _scan_block(d: dict) -> dict | None:
    """The scan-block reply inside a ``/api/deploy/deploy`` result, or None.

    The route answers a scan block with a 409 whose body has no ``error`` key, and
    the gateway client hands such a body back as its JSON text under ``error``.
    """
    if d.get("blocked") is True:
        return d
    try:
        body = json.loads(d.get("error") or "")
    except (TypeError, ValueError):
        return None
    return body if isinstance(body, dict) and body.get("blocked") is True else None


def deploy_artifact(name: str, args: dict[str, Any]) -> str:
    has_slug = bool(args.get("artifact_slug"))
    # local_dir is validated byte-for-byte downstream (item_no_sanitize), so trim
    # its edge whitespace here, once: the forwarded preview value and the stored
    # confirm value must match, or confirm never finds the folder.
    local_dir = str(args.get("local_dir") or "").strip()
    has_dir = bool(local_dir)
    if has_slug and has_dir:
        return "Error: provide exactly one of artifact_slug or local_dir"
    if not has_slug and not has_dir:
        return "Error: provide artifact_slug or local_dir"
    if has_dir:
        from kiro_crew.session_environment import session_runs_remotely

        if session_runs_remotely(mcp_core._resolve_session_key()):
            # local_dir names a directory on this machine, not the remote workspace.
            return (
                "Error: local_dir is not available in this session: it runs in a remote "
                "workspace, and local_dir would deploy a directory on the gateway machine. "
                "Deploy an artifact_slug instead."
            )
    deploy_body: dict[str, Any] = {"site_id": args["site_id"]}
    if args.get("artifact_slug"):
        deploy_body["artifact_slug"] = args["artifact_slug"]
    if local_dir:
        deploy_body["local_dir"] = local_dir
    if args.get("profile"):
        deploy_body["profile"] = args["profile"]
    if args.get("ttl_hours") is not None:
        deploy_body["ttl_hours"] = args["ttl_hours"]
    d = mcp_core._post("/api/deploy/deploy", deploy_body)
    d = _scan_block(d) or d
    # Everything textual returned to the LLM goes through the
    # canonical credential redaction -- error/scan/message fields can
    # carry file content.
    from kiro_crew.deploy.handlers import _redact_text as _deploy_redact

    if d.get("error"):
        # `error` is now the plain human sentence and `details` carries the stack
        # and parameter names. Relay BOTH: the LLM is the caller that needs to
        # read "use ttl_hours=0" to retry correctly, and the banner-friendly
        # sentence alone would strip exactly that.
        msg = _deploy_redact(str(d["error"]))
        extra = _deploy_redact(str(d.get("details", "")))
        remedy = _deploy_redact(str(d.get("remediation", "")))
        if extra:
            msg = f"{msg}\nDetails: {extra}"
        if remedy:
            msg = f"{msg}\nCommand: {remedy}"
        return f"Error: {msg}"
    if d.get("blocked"):
        # A staging refusal (a link, an oversized or hook-blocked file) carries
        # its reason in ``message`` and has no findings list.
        findings = _deploy_redact(str(d.get("findings") or d.get("message") or ""))
        if d.get("credential"):
            # Credential-class findings are a HARD block — never pending.
            return f"Deploy BLOCKED by scan ({d.get('count', '?')} finding(s)):\n" f"{findings}"
        # Non-credential findings are documented as human-overridable.
        # Persist a pending entry flagged override_scan_required so the
        # dashboard can present the explicit "deploy anyway" action for
        # these previews.
        from kiro_crew.deploy.pending import add_pending

        created = time.time()
        add_pending(
            {
                "created_at_epoch": created,
                "site_id": args["site_id"],
                "artifact_slug": args.get("artifact_slug", ""),
                "local_dir": local_dir,
                "profile": d.get("profile", args.get("profile", "")),
                "region": d.get("region", ""),
                "ttl_hours": args.get("ttl_hours", 72),
                "scan_summary": findings,
                "content_digest": d.get("content_digest", ""),
                "override_scan_required": True,
            }
        )
        return (
            f"Deploy blocked by scan ({d.get('count', '?')} non-credential "
            f"finding(s)):\n{findings}\n\n"
            f"These findings are overridable by a HUMAN: the deploy now "
            f'appears under "Pending confirmations" on the dashboard\'s '
            f"Artifact Deploy page (/deploy; its button on the Artifacts page "
            f"needs the Artifact Deploy Feature Preview), where the user can "
            f"review the findings and "
            f"explicitly deploy anyway (or dismiss).\n"
            f"{_confirm_by_line(created)}\n"
            f"\nWARNING: Anyone with the published link can view this content. "
            f"It is served on the public internet with no authentication. Relay "
            f"this warning to the user before they confirm."
        )
    # Preview response (requires_confirm is always true for the tool path)
    # Persist as a pending confirmation so the dashboard UI can execute it.
    from kiro_crew.deploy.pending import add_pending

    created = time.time()
    pending_params = {
        "created_at_epoch": created,
        "site_id": args["site_id"],
        "artifact_slug": args.get("artifact_slug", ""),
        "local_dir": local_dir,
        "profile": d.get("profile", args.get("profile", "")),
        "region": d.get("region", deploy_body.get("region", "")),
        "ttl_hours": args.get("ttl_hours", 72),
        "scan_summary": d.get("scan", "clean"),
        "content_digest": d.get("content_digest", ""),
    }
    add_pending(pending_params)
    # The relay instruction below is best-effort: the ENFORCED gate is the
    # dashboard's "Pending confirmations" card, which renders the same warning
    # next to its own Confirm Deploy button. Keep both — an edit that drops the
    # card's warning must not assume this line covers it.
    return (
        f"Deploy preview for site '{args['site_id']}':\n"
        f"  Public: {d.get('public', True)}\n"
        f"  Size: {d.get('bytes', '?')} bytes\n"
        f"  Scan: {_deploy_redact(str(d.get('scan', 'clean')))}\n"
        f"  Site lifetime after deploy (TTL): {args.get('ttl_hours', 72)} hours\n"
        f"{_confirm_by_line(created)}\n"
        f"\nWARNING: Anyone with the published link can view this content. "
        f"It is served on the public internet with no authentication. Relay "
        f"this warning to the user before they confirm.\n"
        f'\nThis deploy now appears under "Pending confirmations" on the '
        f"dashboard's Artifact Deploy page (/deploy; its button on the "
        f"Artifacts page needs the Artifact Deploy Feature Preview). Open it "
        f"there to confirm or dismiss."
    )


HANDLERS: dict[str, Callable[[str, dict[str, Any]], "str | DeferredTool"]] = {
    "artifact_save": artifact_save,
    "artifact_get": artifact_get,
    "artifact_update": artifact_update,
    "artifact_revert": artifact_revert,
    "artifact_list": artifact_list,
    "artifact_versions": artifact_versions,
    "artifact_delete": artifact_delete,
    "artifact_get_comments": artifact_get_comments,
    "artifact_post_comment": artifact_post_comment,
    "artifact_reply_comment": artifact_reply_comment,
    "artifact_mark_review": artifact_mark_review,
    "artifact_delete_comment": artifact_delete_comment,
    "artifact_folder_list": artifact_folder_list,
    "artifact_folder_create": artifact_folder_create,
    "artifact_folder_rename": artifact_folder_rename,
    "artifact_folder_move": artifact_folder_move,
    "artifact_folder_delete": artifact_folder_delete,
    "artifact_move": artifact_move,
    "deploy_artifact": deploy_artifact,
}
