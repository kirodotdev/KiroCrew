"""Shipping a local file to a channel: ``POST /api/slack/upload-file`` and ``POST /api/channel/upload-file``, behind their shared admission gate."""

from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.files import (
        BINARY_MIME_ALLOWLIST,
        DashboardState,
        FileTooLargeError,
        OutboundFile,
        _audit_file_send,
        _body_err_code,
        _probe_persisted_session,
        _sel,
        _slack_post_sender,
        binary_content_is_flagged,
        config_loader,
        effective_session_key,
        logger,
        platform_compat,
        read_bounded_json,
        redact,
        redact_for_display,
        redaction_seams,
        redaction_switch,
        refuses,
        safe_read_file_bytes_nolink,
        upload_destination,
        wide_content_is_flagged,
    )


def is_tracked_channel(channel_id: str) -> bool:
    """Load the Slack probe only when a file delivery needs it."""
    from kiro_crew.slack.handler import is_tracked_channel as probe

    return probe(channel_id)


def code_channel_workdir(state: object, channel_id: str, anchor_ts: str, session_key: str) -> str:
    """The uploading session's work dir when *channel_id* is its own live code channel.

    ``""`` unless all hold: code channels are on and the channel's binding is
    loaded with *anchor_ts* as its anchor (``active_binding``); the package's own
    write fences admit a write now (not archived, not rebound to another session,
    not stopped, the channel not Off or in Review); and the bound slot is still
    the binding's session (``channel_session``) and runs on exactly
    *session_key*. So another session of the same channel -- a worker, a
    session that merely links the anchor -- gets ``""``. In memory only, no disk
    read, like the turn hooks that call ``active_binding`` on the loop.
    """
    from kiro_crew.slack.code_channels import surface
    from kiro_crew.slack.code_channels.binding import active_binding, channel_session

    binding = active_binding(channel_id, anchor_ts)
    if binding is None or not session_key:
        return ""
    if surface.write_refusal_now(channel_id, binding, activation=True):
        return ""
    slot = channel_session(state, binding)
    if slot is None or effective_session_key(slot) != session_key:
        return ""
    return str(getattr(slot, "project", "") or "")


def _description_too_long(leg: str, description: str, channel_type: str) -> web.Response | None:
    """Refuse a preamble too long for its destination with a 400, not a silent slice.

    The schema caps ``description`` at a generous floor (:data:`MAX_MEDIUM_STRING`),
    so a real preamble passes the boundary. This is where the per-leg ceiling is
    enforced, because the transport is known only here. Each leg's cap is read from
    its OWN transport constant, so it cannot drift from the renderer that actually
    caps it:

    * Slack  -> :data:`slack.format.SLACK_MSG_LIMIT` characters (the message the
      ``initial_comment`` posts with the file).
    * Telegram -> ``TELEGRAM_MAX_CAPTION`` UTF-16 code units, the unit Telegram
      counts, so a caption with astral characters (emoji) is measured as Telegram
      will measure it rather than passing here and failing the whole upload there.
    * Discord -> ``DISCORD_MAX_TEXT`` characters.

    WeCom gets no cap here, so the file is delivered as on main: its caption push
    is cut at 20,480 bytes (``WECOM_MAX_REPLY_BYTES``), which ``file_send``'s
    5,000-character limit cannot reach. A direct call past it still delivers; the
    WeCom transport cuts the text at a whole UTF-8 character, adds ``…`` and logs it.

    Returns a 400 ``too_long_for_channel`` naming the channel and the number, or
    ``None`` when the preamble fits. An empty preamble never fails.
    """
    if not description:
        return None
    # Each cap is imported inside the function so the Slack, Telegram and Discord
    # clients stay off the gateway's boot import path (see the file_api
    # composition contract's function-local import list).
    cap: int | None = None
    size = len(description)
    unit = "characters"
    if leg == "slack":
        from kiro_crew.slack.format import SLACK_MSG_LIMIT

        cap = SLACK_MSG_LIMIT
    elif channel_type == "telegram":
        from kiro_crew.telegram.client import TELEGRAM_MAX_CAPTION

        cap = TELEGRAM_MAX_CAPTION
        size = len(description.encode("utf-16-le")) // 2
        unit = "UTF-16 units"
    elif channel_type == "discord":
        from kiro_crew.discord.client import DISCORD_MAX_TEXT

        cap = DISCORD_MAX_TEXT
    if cap is None:
        return None  # a channel whose transport applies no caption cap
    if size > cap:
        _audit_file_send(
            leg=leg,
            outcome="denied",
            error="too_long_for_channel",
            downstream=channel_type,
        )
        return web.json_response(
            {
                "error": f"description exceeds the {channel_type} caption cap of {cap} {unit}",
                "code": "too_long_for_channel",
            },
            status=400,
        )
    return None


def _gate_upload_file(
    file_path: str, filename: str, *, tool_kind: str
) -> tuple[web.Response | None, Path | None, bytes | None]:
    """The shared admission gate for shipping a local file to a channel.

    One site computes the judgment for every channel-upload endpoint —
    containment (outbox or workspace root), the descriptor-safe read, the
    binary MIME allowlist, and the content credential scans — so the Slack
    and channel legs cannot drift apart gate by gate. Returns
    ``(error_response, None, None)`` on refusal, ``(None, resolved, bytes)``
    when the file may ship. *tool_kind* keys the SEL records so each caller
    keeps its own audit lane.

    Blocking by design (a full read of up to ``MAX_FILE_BYTES`` plus content
    regex scans): async handlers MUST run it off the event loop via
    ``asyncio.to_thread`` — SEL appends are internally locked, so the audit
    calls are thread-safe. The loader is called through its module so tests
    (and config reloads) resolve at call time, not import time.
    """

    def _audit_denial(error: str, *, outcome: str = "denied") -> None:
        _sel().log_tool_invocation(
            session_key="api",
            source="api",
            tool_name="file_send",
            tool_kind=tool_kind,
            outcome=outcome,
            downstream_service=tool_kind,
            error=error,
        )

    # An empty value of any type still answers missing_required_fields below.
    if (file_path and not isinstance(file_path, str)) or (
        filename and not isinstance(filename, str)
    ):
        # A number, list, object, bool or null reaches redact() and Path() below,
        # which raise TypeError: caller error, so a 400 rather than a 500.
        _audit_denial("invalid_field_type")
        return (
            web.json_response(
                {"error": "file_path and filename must be strings", "code": "invalid_field_type"},
                status=400,
            ),
            None,
            None,
        )
    if not file_path or not filename:
        _audit_denial("missing_required_fields")
        return (
            web.json_response(
                {"error": "file_path, filename required", "code": "missing_required_fields"},
                status=400,
            ),
            None,
            None,
        )
    # The name is DELIVERED (Slack upload title, Telegram document name,
    # Discord message text fallback), so a credential embedded in it leaves
    # with the file. Checked in the shared gate so no leg can drift from the
    # others, and before path resolution so a sensitive name never even
    # selects a file. Mirrors the MCP-side file_send refusal.
    # Safety decisions: the name here and the text below are scanned in full whatever
    # the owner's setting, inside a channel seam or an owner view too; the binary and
    # wide scans read the full verdicts ``platform.context`` keeps.
    with redaction_switch.always_scan():
        shown_name = redact(filename)
    if shown_name != filename:
        _audit_denial(f"sensitive_filename_rejected: {shown_name}")
        return (
            web.json_response(
                {
                    "error": "filename contains sensitive content",
                    "code": "sensitive_filename",
                },
                status=400,
            ),
            None,
            None,
        )
    fold = platform_compat.strip_extended_length_prefix
    try:
        unfolded = platform_compat.resolve_refusing_loops(Path(file_path))
    except (OSError, RuntimeError, ValueError):
        # An embedded null or a link loop leaves no root to check against.
        # Omit the path from the audit row: escaping it can hide secrets from redaction.
        _audit_denial("path_unresolvable")
        return (
            web.json_response(
                {"error": "file_path could not be resolved", "code": "path_not_allowed"},
                status=403,
            ),
            None,
            None,
        )
    # The folded path is the one read, so a name only the ``\\?\`` spelling
    # reaches (a trailing dot, a DOS device) is refused: its plain spelling
    # names a different file.
    if platform_compat.names_a_verbatim_only_file(unfolded):
        _audit_denial(f"verbatim_only_name: {file_path}")
        return (
            web.json_response(
                {
                    "error": "file_path names a file reachable only by its extended-length path",
                    "code": "path_not_allowed",
                },
                status=403,
            ),
            None,
            None,
        )
    # Windows' ``\\?\`` prefix folded off all three (lexically), so one resolve
    # keeping it is not read as an escape.
    resolved = fold(unfolded)
    allowed_outbox = fold(config_loader.outbox_dir().resolve())
    allowed_workspace = fold(config_loader.workspace_root().resolve())
    if not (resolved.is_relative_to(allowed_outbox) or resolved.is_relative_to(allowed_workspace)):
        _audit_denial(f"path_not_allowed: {file_path}")
        return (
            web.json_response(
                {
                    "error": "file_path must be under the outbox directory or the workspace root",
                    "code": "path_not_allowed",
                },
                status=403,
            ),
            None,
            None,
        )

    root = allowed_outbox if resolved.is_relative_to(allowed_outbox) else allowed_workspace
    try:
        # The opened descriptor must still lie under the root checked above, so a
        # file swapped for a link after that check is judged where it really is. A
        # hardlinked file is admitted as before: its bytes get the same scans below.
        raw = safe_read_file_bytes_nolink(
            str(resolved),
            str(root),
            within_root_is_canonical=True,
            admit_hardlinked=lambda _path, _data: True,
        )
    except FileTooLargeError as e:
        _audit_denial(f"file_too_large: {e}")
        return (
            web.json_response({"error": str(e), "code": "file_too_large"}, status=413),
            None,
            None,
        )
    if raw is None:
        _audit_denial(f"safe_read_file_bytes rejected: {file_path}")
        return (
            web.json_response(
                {
                    "error": f"File not found or access denied: {file_path}",
                    "code": "file_not_found",
                },
                status=404,
            ),
            None,
            None,
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        # Binary file — only allow known-safe media types
        guessed_type = mimetypes.guess_type(filename)[0] or ""
        if guessed_type not in BINARY_MIME_ALLOWLIST:
            _audit_denial(f"binary_mime_not_allowed: {guessed_type}")
            return (
                web.json_response(
                    {
                        "error": f"Binary file type not allowed: {guessed_type or 'unknown'}",
                        "code": "binary_mime_not_allowed",
                    },
                    status=400,
                ),
                None,
                None,
            )
        text = None  # signal: skip text redaction path
        # An allow-listed media type is a container, not a guarantee about its
        # contents: base64 key material inside a PDF is the case this catches.
        # Unconditional on this leg. The owner-facing gates weigh a recorded
        # owner decision against a positive result; this leg has a third-party
        # audience and so has nothing to weigh, which is why it reads no store at
        # all -- a property asserted on this function's own source.
        if binary_content_is_flagged(raw):
            _audit_denial(f"binary_credential_detected: {filename}")
            return (
                web.json_response(
                    {
                        "error": "binary file contains embedded credentials",
                        "code": "binary_credential_detected",
                    },
                    status=400,
                ),
                None,
                None,
            )
    if text is not None:
        try:
            if refuses(text, redact):
                _audit_denial(f"content_redacted: {filename}")
                return (
                    web.json_response(
                        {
                            "error": "file content was redacted; upload aborted",
                            "code": "content_redacted",
                        },
                        status=400,
                    ),
                    None,
                    None,
                )
            # Wide-encoded credentials reach this branch rather than the binary one
            # above: NUL-interleaved ASCII is valid UTF-8, so the decode succeeds
            # and ``redact`` sees characters separated by NUL, which matches no
            # detector. Unconditional here for the same reason the binary scan is:
            # this leg has a third-party audience and no owner grant to weigh.
            if wide_content_is_flagged(raw):
                _audit_denial(f"wide_credential_detected: {filename}")
                return (
                    web.json_response(
                        {
                            "error": "file contains embedded credentials",
                            "code": "wide_credential_detected",
                        },
                        status=400,
                    ),
                    None,
                    None,
                )
        except Exception as redact_err:
            # A stable message: the raw exception text is neither returned nor
            # logged, only its type (the handlers below show only redacted text).
            _audit_denial(f"redaction_failed: {type(redact_err).__name__}", outcome="error")
            return (
                web.json_response(
                    {"error": "Redaction failed", "code": "redaction_failed"},
                    status=500,
                ),
                None,
                None,
            )
    return None, resolved, raw


async def api_slack_upload_file(request: web.Request) -> web.Response:
    """POST /api/slack/upload-file — upload a file to Slack (internal, called by file_send).

    Destination and authorization come from the shared oracle
    (:func:`kiro_crew.dashboard.upload_destination.resolve_slack`), which holds
    this leg's ladder — the ``channels``-scope governance vet, the
    restricted-session ceiling, then a request-named channel, a
    session-map-linked thread or the caller's own code channel, or the owner-DM
    fallback with its tracked-channel authorization — next to the non-Slack leg's,
    so the two cannot drift apart
    rung by rung. What stays here is what only this leg can
    answer: the Slack client, its upload verb, and the response shapes.

    The client-presence check stays AHEAD of the body parse: a gateway with no
    Slack client answers ``skipped: no_slack`` even for a malformed body.
    """
    state: DashboardState = request.app["state"]
    slack = state.slack_client
    if not slack:
        _audit_file_send(leg="slack", outcome="skipped", error="no_slack_client")
        return web.json_response({"ok": True, "skipped": "no_slack"})
    # Default cap: the body carries a file path, a filename, and Slack routing
    # ids — the file bytes are read from disk, never from this body.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        _audit_file_send(leg="slack", outcome="denied", error=_body_err_code(body_err))
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    file_path_raw = body.get("file_path", "")
    filename = body.get("filename", "")
    # The preamble, posted WITH the file as its Slack ``initial_comment`` (one chat
    # item, not two). The SAME ``description`` field the non-Slack leg feeds its
    # ``send_document`` caption, so the two legs cannot drift. It goes through the
    # same display sink as the ``send_message`` text leg (``display_safe_for``):
    # the display-form redaction catches a secret split across markdown markup,
    # and the mention defang stops a ``<!channel>``, ``<!here>`` or ``<@U…>`` in
    # agent-authored text from notifying the channel or a user. Absent or empty
    # leaves the upload comment-less, the legacy call the voice-reply leg still
    # makes.
    raw_description = body.get("description") or ""
    if not isinstance(raw_description, str):
        # Main ignored this field, so a hand-made body with a non-string value
        # still uploaded. Keep that: read it as no description (comment-less) and
        # log it, instead of refusing the upload. ``file_send`` itself validates
        # the field as a string, so only a direct request lands here.
        logger.warning(
            "slack upload-file: ignoring a non-string description (%s)",
            type(raw_description).__name__,
        )
        raw_description = ""
    initial_comment = None
    if raw_description:
        # Imported here so the renderer stays off the gateway's boot import path.
        from kiro_crew.messaging.renderer import display_safe_for
        from kiro_crew.messaging.transport import TransportCapabilities

        # Slack parses broadcast and user mentions, so the default capabilities
        # (mention_grammars=True) apply the defang. The comment is channel egress:
        # with the owner's redaction setting off it stays as written.
        with redaction_seams.output_seam(redaction_seams.CHANNELS):
            initial_comment = display_safe_for(
                raw_description, TransportCapabilities(), redactor=redact
            )
    # Off-loop: the gate reads up to MAX_FILE_BYTES and regex-scans the content
    # (no-blocking-call-on-event-loop).
    error_resp, resolved, raw = await asyncio.to_thread(
        _gate_upload_file, file_path_raw, filename, tool_kind="slack"
    )
    if error_resp is not None:
        return error_resp
    assert resolved is not None and raw is not None  # narrowed by the gate
    # ``is_tracked_channel`` and the persisted-transcript probe are handed to the
    # oracle rather than imported there: one binding site, and the module stays
    # free of both the Slack handler's config dependency and the ``dashboard``
    # package ``messaging.upload_gate`` may not import.
    session_key = request.headers.get("X-Session-Key", "").strip()
    # Asked once, before the destination: the code-channel rung below needs it, and
    # so does the post record. Asking it after resolve_slack would add an await
    # between that function's tracked-channel answer and the upload.
    caller_attested = await asyncio.to_thread(
        upload_destination.code_channel_caller_attested, request, session_key
    )
    destination = await upload_destination.resolve_slack(
        state,
        slack,
        session_key=session_key,
        requested_channel=body.get("channel", ""),
        thread_ts=body.get("thread_ts"),
        tracked_probe=is_tracked_channel,
        code_channel_probe=code_channel_workdir,
        persisted_probe=_probe_persisted_session,
    )
    if (
        isinstance(destination, upload_destination.SlackTarget)
        and destination.workdir
        and not caller_attested
    ):
        # The rung authorizes by the caller's session: a declared key the
        # transport does not attest names somebody else's code channel.
        destination = upload_destination.Refusal(
            error="channel not authorized",
            code="channel_not_authorized",
            status=403,
            audit_error=f"code_channel_caller_not_attested: {destination.channel}",
            downstream="slack",
        )
    if isinstance(destination, upload_destination.SlackTarget) and destination.workdir:
        # The caller's own code channel takes only its session's own files, from
        # the roots its mirrored replies' pictures may come from: the live
        # provider's cwd and scratch, read the way that leg reads them. The
        # session's project stands in for the cwd when no provider is bound.
        # Through the runner facade, as the oracle reaches _resolve_mirror_target:
        # chat_runner imports the dashboard world, so never at module scope.
        from kiro_crew.dashboard import chat_runner

        cwd, scratch = await chat_runner._mirror_upload_roots(state, session_key)
        # Off-loop: realpath plus a bounded read of the source.
        refusal = await asyncio.to_thread(
            upload_destination.code_channel_source_refusal,
            cwd or destination.workdir,
            body.get("source_path"),
            resolved,
            raw,
            scratch,
        )
        if refusal is not None:
            destination = refusal
        else:
            # Asked again after that await: an archive, Off/Review, a Stop or a
            # rebind during the read is honoured. From here to the upload nothing
            # awaits, so no such change can land between this answer and the post.
            try:
                still = code_channel_workdir(
                    state, destination.channel, destination.anchor_ts, session_key
                )
            except Exception:
                still = ""
            if still != destination.workdir:
                destination = upload_destination.Refusal(
                    error="channel not authorized",
                    code="channel_not_authorized",
                    status=403,
                    audit_error=f"code_channel_changed_before_upload: {destination.channel}",
                    downstream="slack",
                )
    if isinstance(destination, upload_destination.Refusal):
        _audit_file_send(
            leg="slack",
            outcome="denied",
            error=destination.audit_error,
            downstream=destination.downstream,
        )
        # One branch per literal status, body inline. `status=<expression>` and a
        # body hoisted into a variable are both invisible to the error-code
        # contract scanner, which counts either as its own bucket
        # (test_error_code_contract) -- so the refusal says WHICH answer it is
        # and each answer is spelled out here.
        if destination.status == 400:
            return web.json_response(
                {"error": destination.error, "code": destination.code}, status=400
            )
        return web.json_response({"error": destination.error, "code": destination.code}, status=403)
    if isinstance(destination, upload_destination.Skip):
        _audit_file_send(leg="slack", outcome="skipped", error=destination.reason)
        return web.json_response({"ok": True, "skipped": destination.reason})
    too_long = _description_too_long("slack", initial_comment or "", "slack")
    if too_long is not None:
        return too_long
    try:
        # The filename was already cleared by the shared admission gate above —
        # same predicate, same value, strictly earlier in this function — so the
        # leg does not re-check it. That gate is the one site for the rule; a
        # second copy here could only drift from it.
        # Every rung uploads the bytes the gate scanned (the code-channel rung
        # also matched them to the session's source), never the path, which any
        # session can rewrite after the check.
        # Recorded under the session the transport attests, else unknown, as the
        # send-message leg records it; an app's upload is the app's own.
        attested = caller_attested and not request.get("app")
        with _slack_post_sender(session_key if attested else ""):
            await slack.upload_file(
                destination.channel,
                destination.thread_ts,
                raw,
                filename,
                filename,
                initial_comment=initial_comment,
            )
        _audit_file_send(
            leg="slack",
            outcome="completed",
            downstream="slack",
            resources=f"channel={destination.channel} file={file_path_raw}",
        )
        return web.json_response({"ok": True})
    except Exception as e:
        # A Slack SDK / network exception can carry file paths, host and URL
        # fragments, or credentials embedded in a URL. Sanitize before it
        # reaches the client or the audit record (see api_slack_pins).
        from kiro_crew.security import redact as redact_composed

        safe_error = redact_composed(str(e))
        _audit_file_send(leg="slack", outcome="error", downstream="slack", error=safe_error)
        return web.json_response({"error": safe_error}, status=500)


async def api_channel_upload_file(request: web.Request) -> web.Response:
    """POST /api/channel/upload-file — deliver a file to the caller's own
    conversation on a non-Slack channel (internal, called by file_send).

    Destination and authorization come from the shared oracle
    (:func:`kiro_crew.dashboard.upload_destination.resolve_channel`), which for
    this leg is the SAME send ladder the cross-surface reply mirror uses
    (``_resolve_channel_target``): channel-scope governance, transport
    registration, proactive-send capability, and ``may_send_to`` recipient
    re-authorization, all fail-closed and SEL-audited in one place — plus the
    restricted-session ceiling the renderers' extraction path enforces, on the
    same shared predicate. The destination comes only from what the gateway holds
    for the caller — its session-map mirror link, else a direct chat's own
    conversation — so a request cannot name an arbitrary conversation, which is
    what keeps this endpoint from being a broadcast primitive. The oracle also
    resolves the delivery verb, since which channels have one is part of "can
    this file land here": the channels in ``upload_destination.DOCUMENT_CHANNELS``
    (Telegram, Discord, WeCom, Feishu, Weixin), each via its own purpose-built name-preserving
    ``send_document``; every other channel is a
    skip until its transport grows that verb. The Slack counterpart above
    resolves through the same module, one rung table away.

    "Cannot deliver here" is a SKIP (``delivered: false``), not an error: most
    sessions mirror nowhere, and the caller falls back to the dashboard card
    and the Slack leg.
    """
    state: DashboardState = request.app["state"]
    # Default cap: same shape as the Slack leg — a path, a filename, and a
    # short description; the file bytes are read from disk by the gate.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        _audit_file_send(leg="channel", outcome="denied", error=_body_err_code(body_err))
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success

    def _skip(reason: str) -> web.Response:
        _audit_file_send(leg="channel", outcome="skipped", error=reason)
        return web.json_response({"ok": True, "delivered": False, "skipped": reason})

    destination = await upload_destination.resolve_channel(
        state,
        request.headers.get("X-Session-Key", "").strip(),
        persisted_probe=_probe_persisted_session,
    )
    if isinstance(destination, upload_destination.Skip):
        return _skip(destination.reason)
    link, deliver = destination.link, destination.deliver
    raw_description = body.get("description", "")
    if raw_description and not isinstance(raw_description, str):
        # An empty value of any type reads as no description, as it always has; a
        # non-empty non-string would reach redact_for_display() and raise.
        _audit_file_send(leg="channel", outcome="denied", error="invalid_field_type")
        return web.json_response(
            {"error": "description must be a string", "code": "invalid_field_type"},
            status=400,
        )
    # Off-loop: the gate reads up to MAX_FILE_BYTES and regex-scans the content
    # (no-blocking-call-on-event-loop).
    error_resp, resolved, raw = await asyncio.to_thread(
        _gate_upload_file,
        body.get("file_path", ""),
        body.get("filename", ""),
        tool_kind="channel",
    )
    if error_resp is not None:
        return error_resp
    assert resolved is not None and raw is not None  # narrowed by the gate
    filename = body.get("filename", "")
    # Display-form redaction, not just literal: redact() scans bytes, and the
    # channel's renderer strips markup at display time — ``AKIA**…**`` passes
    # a literal scan and displays as an intact key. Same boundary rule every
    # renderer sink applies (``redact_for_display``) before text reaches a
    # transport. The caption is channel egress, as the Slack leg's comment is.
    with redaction_seams.output_seam(redaction_seams.CHANNELS):
        description, _ = redact_for_display(raw_description or "", redact)
    too_long = _description_too_long("channel", description, link.channel_type)
    if too_long is not None:
        return too_long
    outbound = OutboundFile(
        path=str(resolved),
        data=raw,
        alt=description,
        mime=mimetypes.guess_type(filename)[0] or "application/octet-stream",
    )
    try:
        mid = await deliver(
            link.channel_id,
            outbound,
            caption=description,
            thread_id=link.thread_id,
        )
    except Exception as e:
        # A transport / network exception can carry file paths, host and URL
        # fragments, or credentials embedded in a URL. Sanitize before it
        # reaches the client or the audit record (see api_slack_upload_file).
        from kiro_crew.security import redact as redact_composed

        safe_error = redact_composed(str(e))
        _audit_file_send(
            leg="channel",
            outcome="error",
            downstream=link.channel_type,
            error=safe_error,
        )
        return web.json_response({"error": safe_error}, status=502)
    if not mid:
        # The transport reported failure without raising (the clients return
        # an empty id on an API-level refusal).
        _audit_file_send(
            leg="channel",
            outcome="error",
            downstream=link.channel_type,
            error="delivery_reported_no_message_id",
        )
        return web.json_response({"error": "channel delivery failed"}, status=502)
    _audit_file_send(
        leg="channel",
        outcome="completed",
        downstream=link.channel_type,
        resources=f"channel_type={link.channel_type} file={body.get('file_path', '')}",
    )
    return web.json_response({"ok": True, "delivered": True, "channel_type": link.channel_type})
