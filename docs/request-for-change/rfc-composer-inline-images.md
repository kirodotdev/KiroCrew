---
title: Inline Small Composer Images in POST /api/chat
status: draft
author: hanhtd2
created: 2026-12-03
last-audited: 2026-12-03
audited-at: 38b93a7d
doc-pr: 46639
implementation-prs: []
tracking-issues: [46573]
supersedes: []
superseded-by: []
---

# RFC: Inline Small Composer Images in POST /api/chat

**Status:** draft. Tracks [#46573](https://github.com/kirodotdev/KiroCrew/issues/46573). No implementation PR is open yet; every file path and symbol below was verified against `main` at `38b93a7d`.

## Summary

Allow the dashboard chat composer to hold small pasted, dropped, or picked raster images in browser memory until the user sends, and submit them inline inside the `POST /api/chat` JSON body (`images` array). On the server, `_api_chat_send` validates, decodes, and saves each inline image into the existing `uploads/` directory with the exact same security checks as `POST /api/upload/file`, appends canonical `![image](...)` references to the message, and commits them atomically with the turn. Larger images, non-image files, folders, and unsupported callers continue to use `POST /api/upload/file` unchanged.

## Motivation

Today every composer image is uploaded eagerly to `POST /api/upload/file` as soon as the user pastes or picks it, before any message is sent (`useChatPaneUploads` in `website/src/components/useChatPaneUploads.ts`, `uploadComposerFiles` in `website/src/utils/composerUpload.ts`). That two-step design has three concrete drawbacks:

1. **Orphaned files in `uploads/`.** Removing a staged image chip, editing away a draft, switching sessions, or closing the tab leaves already-written files behind in `data_home() / "uploads"` with no transcript reference.
2. **Two HTTP requests per message.** Every screenshot message requires an upload request plus a chat request, adding a round-trip, send-hold state (`composerSendHolds`), and partial-batch failure modes. Because the two requests are separate, an upload request can also fail independently of `POST /api/chat` (for example [#45950](https://github.com/kirodotdev/KiroCrew/issues/45950)).
3. **Parity with multimodal Messages APIs.** Public multimodal chat APIs — Anthropic base64 image sources, OpenAI data-URL image parts, Gemini `inline_data`, and self-hosted agent chat UIs — carry small images directly inside the message request. Keeping small images in the message payload aligns KiroCrew's chat wire format with that pattern while retaining `POST /api/upload/file` for large media and arbitrary files.

## Goals

- Stage eligible raster images in browser memory on paste/drop/pick and send them inside `POST /api/chat`, writing to `uploads/` only when a send is accepted.
- Keep zero changes downstream of `_api_chat_send`: persisted paths, `![image](...)` markdown references, transcript history, ACP prompt building (`prompt_blocks.py`), and `downscale_image_block` (`imaging.py`) stay identical.
- Enforce exact validation, permission, filename, and audit parity with `POST /api/upload/file`, with a single rollback guard so rejected sends leave no orphan files on disk.
- Ship in a single phase with one kill switch (`dashboard.composer_inline_images`, default `true`) and clean backward compatibility across mixed client/gateway versions.

## Non-goals

- Replacing or deprecating `POST /api/upload/file`, `POST /api/directory-upload`, or `POST /api/file-stream`.
- Inlining non-image files (PDF, Office, archives, audio, video), SVG, folders, or images exceeding the inline caps.
- Adding new image codecs, server-side re-encoding, or intake pixel-count rejection.
- Changing transcript storage to embed base64 in history JSONL.

## Tenets alignment

Per `TENETS.md`:

- **Tenet 1 (Safety first):** Inline images reuse `uploads.py` magic-byte sniffing, path containment, `0600` writes, and SEL auditing. App-authenticated callers (`request_app`) sending `images` must hold a path grant for `/api/upload/file` so `POST /api/chat` cannot widen an app's filesystem write scope; card sends (`card_origin`) cannot carry `images`.
- **Tenet 3 (Easy to use):** Works out of the box with no settings to toggle; oversized images fall back seamlessly to `POST /api/upload/file`.
- **Tenet 8 (Everything is an app):** `ChatEmbed` (`website/src/app-sdk/ChatEmbed.tsx`) shares `sendTurn` and `useComposerAttachments` (`website/src/chat-core/composer/useComposerAttachments.ts`), gated on `granted` for `/api/upload/file`. Unlike the built-in dashboard page, most app manifests do not declare `GET /api/dashboard/config` in `allowedApiPaths` (so embeds cannot read the capability boolean), and hosts supplying a custom `onSend` own the wire transport. Therefore built-in `ChatPane` / main composer opt in now, while default-transport `ChatEmbed` support is tracked as a follow-up once app-scoped capability discovery exists (and Tenet 1 continues to require the `/api/upload/file` grant either way). Tenet 8 says an app gets the same powers a built-in page has, so this gap is a platform defect to close rather than a permanent split; Open question 4 asks how maintainers want it closed.

## Wire contract and capability discovery

### Request extension on `POST /api/chat`

Add an optional `images` field to the JSON body accepted by `_api_chat_send` (`src/kiro_crew/dashboard/chat_api/chat_send.py`):

```json
{
  "slot": "chat-1",
  "message": "What is wrong with this stack trace?",
  "images": [
    {
      "name": "screenshot.png",
      "media_type": "image/png",
      "data": "<standard base64, no data: prefix>"
    }
  ]
}
```

- `images` omitted or `[]`: unchanged behavior.
- `images` non-empty with `message: ""`: valid; the server builds `message` from the persisted `![image](...)` lines.
- Each item must be a JSON object with string `name` (non-empty, ≤ 255 chars), string `media_type` in `image/png`, `image/jpeg`, `image/webp`, `image/gif`, or `image/bmp`, and non-empty string `data` (standard base64, no `data:` URI prefix).
- Response receipts (`ws=1` immediate, queued, steered, and `responsive_chat.accept`) include `uploaded_images: string[]` (ordered persisted paths) whenever `images` was non-empty. SSE responses need no receipt change because the persisted user row carries the canonical paths.

### Kill switch and capability boolean

- **Config kill switch:** Add `composer_inline_images: bool = True` to `DashboardConfig` (`src/kiro_crew/config/sections_dashboard.py`). No Feature Preview (`dashboard.feature_previews.*`) is added. When `false`, `_api_chat_send` rejects any non-empty `images` with `400` (`code: "inline_images_disabled"`).
- **Read-only capability boolean:** Expose `composer_inline_images: bool` in `GET /api/dashboard/config` (`src/kiro_crew/dashboard/file_api/dashboard_config.py`, also listed in `read_only_ignored_keys`). This single boolean is strictly necessary because `_api_chat_send` reads known keys with `body.get(...)` and silently ignores unknown fields: without capability discovery, a newer client sending text plus `images` to an older gateway would receive `200 OK` and silently drop the images. When the flag is absent or `false`, the client uses `POST /api/upload/file`.

## Limits, DoS bounds, and validation parity

### Protocol caps

Fixed constants aligned with downstream model limits in `src/kiro_crew/imaging.py` (`MAX_IMAGE_B64_BYTES = 5 * 1024 * 1024`) and `src/kiro_crew/acp/prompt_blocks.py` (`MAX_PROMPT_IMAGE_B64_BYTES = 12 * 1024 * 1024`):

| Constant | Value | Rationale |
| --- | --- | --- |
| `INLINE_IMAGE_MAX_COUNT` | `4` | Matches typical multi-screenshot prompts; 5th+ image falls back to `/api/upload/file` |
| `INLINE_IMAGE_MAX_BYTES` | `3_932_160` (`3.75 MiB` raw) | Exact raw size whose base64 length is `5,242,880` B (`MAX_IMAGE_B64_BYTES`) |
| `INLINE_IMAGE_MAX_TOTAL_BYTES` | `9_437_184` (`9 MiB` raw) | Base64 length is `12 MiB` (`MAX_PROMPT_IMAGE_B64_BYTES`) |
| `CHAT_JSON_MAX_BYTES` | `16 * 1024 * 1024` (`16 MiB`) | `12 MiB` base64 budget + `4 MiB` text/meta headroom passed to `read_bounded_json` |

Effective per-image and total caps also respect `upload_max_bytes()` (`dashboard.upload_max_mb`):
`effective_per_image = min(INLINE_IMAGE_MAX_BYTES, upload_max_bytes())` and
`effective_total = min(INLINE_IMAGE_MAX_TOTAL_BYTES, INLINE_IMAGE_MAX_COUNT * upload_max_bytes())`.

### Body reading and event-loop safety

- Pass `max_bytes=CHAT_JSON_MAX_BYTES` to `read_bounded_json` (`src/kiro_crew/dashboard/handlers/_shared_request_body.py`) in `_api_chat_send` instead of `max_bytes=None` (which inherits aiohttp's `60 MiB` `client_max_size`). Oversized bodies fail fast with `413 payload_too_large` before full buffering.
- In `read_bounded_json`, offload UTF-8 decode and `json.loads` to `asyncio.to_thread` when `received > 262_144` (256 KiB) so parsing a multi-MiB JSON body never stalls the event loop.
- Run base64 decoding, SHA-256 hashing, magic-byte sniffing, and `0600` disk writes off-loop via `asyncio.to_thread`.
- Pre-check `len(data)` before decoding (`((len(data) * 3) // 4)`) so oversized strings fail without allocating decoded buffers; enforce exact decoded length after `base64.b64decode(..., validate=True)`.

### Validation parity with `POST /api/upload/file`

Extract a shared raster persistence helper in `src/kiro_crew/dashboard/file_api/uploads.py` used by both `POST /api/upload/file` and `_api_chat_send`:

- Reject non-raster MIME types, empty decoded payloads, or invalid base64 (`400`, `code: "invalid_inline_image"`).
- Sniff magic bytes via `sniff_raster_mime` and relabel mismatched valid raster extensions via `_resolve_raster_ext` (refusing non-raster bytes with `_content_mismatch_message`, `400`).
- Sanitize and length-fit filenames via `_safe_upload_name` + `_fit_stored_name`, store as `{uuid.uuid4().hex}_{safe_name}` exactly like `POST /api/upload/file`, check `_inside_upload_dir`, write via `_write_file_restricted` (`0o600`), log via `_log_upload_diagnostic`, and record a SEL audit event (`operation="upload.file"`, metadata `transport="chat_inline"`).
- **No new intake pixel-count check:** Do not open images with Pillow or enforce `MAX_IMAGE_SOURCE_PIXELS` at intake; downstream `downscale_image_block` (`src/kiro_crew/imaging.py`) enforces pixel bounds identically for both upload transports.
- **GIF behavior:** `RESIZABLE_MIME` (`website/src/utils/resizeImage.ts`) excludes `image/gif`, so GIFs pass through un-resized. GIFs ≤ `3,932,160` bytes inline as-is (flattening to frame-0 PNG only if `downscale_image_block` later shrinks them); GIFs > `3,932,160` bytes automatically fall back to `POST /api/upload/file`.

## Server ordering, idempotency, and rollback

### Request pipeline in `_api_chat_send`

1. **Bounded JSON parse & early inline validation (zero disk writes):** Read JSON with `max_bytes=CHAT_JSON_MAX_BYTES`. Validate kill switch, `card_origin` refusal (`400`), `request_app` `/api/upload/file` grant (`403`), array count, item schema, and base64 length bounds. Decode and sniff magic bytes in memory off-loop, producing a list of validated in-memory blobs and their SHA-256 digests.
2. **Emptiness and agent-binding checks:** Update both empty-message guards in `_api_chat_send`:
   - Pre-slot-creation guard: allow `created_in_send` when `message` or `inline_images` is non-empty.
   - Post-slot-creation guard: replace `if not message: return message_required_error()` with `if not message and not inline_images: return message_required_error()`, and update the agent-binding condition (`_send_binds_agent`) to `(message or inline_images)` so an image-only first send binds the slot's agent just like text.
3. **Idempotency replay before disk writes:** Extend `chat_digest` (`src/kiro_crew/shared_crew/admission_entry.py`) to fold ordered `(name, sha256)` pairs of `inline_images` into `request_digest`; with no inline images the digest input is unchanged, so retries that span an upgrade still match. Run `_sc_entry.chat_replay` **before** persisting any files (and before `responsive_chat.accept`, which today sits above `chat_replay`). A retry carrying the same `Idempotency-Key` and identical images replays with zero disk writes; a reused key with different images fails as `IdempotencyConflict`.
4. **All pre-commit refusals before persistence:** Every existing refusal gate — `_sandboxed.chat_send_refusal`, `string_field_error`, `normalize_banner`, `_app_slot_acquisition_denial`, `_loading_refusal`, `card_send.card_send_refusal`, `_app_send_refused`, member pin / agent mismatch, `cron_creator_admission`, `delete_in_flight`, `get_or_create_slot`, `_channel_pin_refusal`, `_person_crew_worker_root` (`MAX_SEND_MESSAGE_CHARS` / `crew_root_closed`), `_composer_locked_answer`, `_settle_send_race`, `card_send.busy_refusal`, `card_send.pending_decision_refusal`, `relay_archive_refusal`, and `ensure_slot_recorded` — runs before writing a single byte to `uploads/`.
5. **Materialization and single rollback guard:** Right before the committing step of whichever branch handles the send — `responsive_chat.accept`, `steer_into_running_turn`, `admit_queued_send` + `queue_for_next_turn` / `slot.queue_append`, or `admit_chat_turn` + `slot.append` — persist `inline_images` to `uploads/`, append `![image](...)` lines (same formatting as `mdImageDest`) to `message`, and append the paths to `user_meta["files"]`. Persisting right before `admit_chat_turn` ensures the crash-recovery payload recorded by `admit_chat_turn` (`host_hooks._deliver`) already contains the canonical image paths. Wrap the committing section in one `try ... finally` guard with `committed = False`:
   - Set `committed = True` only once a branch commits a reference (`responsive_chat.accept` returns 2xx, `steer_into_running_turn` returns `STEER_STEERED`/`STEER_REQUEUED`, `queue_for_next_turn` / `slot.queue_append` succeeds, or `slot.append` records `_user_row`).
   - On any refusal or exception while `not committed` (including `admit_queued_send`/`admit_chat_turn` rejection or replay, `refuse_if_slot_closed`, `pin_private_agent_store` failure / `_store_unavailable_response`, `session_rebound`, or `crew_pause.holds_slot`), `finally` unlinks every path in `saved_paths` via `_cleanup`. Once `slot.append` has committed `_user_row`, even a `stopped: True` return during `maybe_auto_link_slack` keeps the row in history, so its files remain intact.
6. **Shared Crew `request_bytes`:** `sections_shared_crew.py` caps `MAX_REQUEST_BYTES` at `4 MiB`, below `INLINE_IMAGE_MAX_TOTAL_BYTES` (`9 MiB`). `admit_chat_turn` and `admit_queued_send` therefore continue charging `request_bytes` to the text prompt length while inline images remain bounded by the `9 MiB` cap and `upload_max_bytes()` (and principal storage accounting where enabled).

## Client behavior

### Explicit caller opt-in

Add `allowInlineImages?: boolean` (default `false`) to `useChatPaneUploads` (`website/src/components/useChatPaneUploads.ts`). Only `ChatPane` and the main chat composer controller (`useChatPageResourcesController.tsx`) pass `true` when `dashCfg?.composer_inline_images === true`. `useSideChatUploads` (`website/src/pages/chat/useSideChatUploads.ts`) leaves it `false` and continues posting to `POST /api/upload/file`.

### Staging, synchronous send hold, and size check

- Export and reuse `prepareComposerFile` from `website/src/utils/composerUpload.ts` (currently module-private) for HEIC conversion and canvas downscaling (`resizeImage.ts`).
- When a file is added to an inline-enabled composer, register a preparing entry and call `holdComposerSend(slot)` **synchronously** before `await prepareComposerFile(file)`, releasing the hold once preparation finishes or is cancelled. Pressing Send while HEIC conversion or resizing runs waits for the image instead of dropping it.
- Apply the `dashboard.upload_max_mb` client pre-check to the **prepared** file size, not the raw pre-resize file size, so a large phone photo that resizes below the cap is accepted instead of rejected upfront.
- Route a prepared file into per-slot in-memory `StagedInlineImage[]` (`{ id, name, mediaType, file, previewUrl, size, resizeInfo }`) if all hold: raster MIME in the allowlist, `file.size <= 3_932_160`, `stagedCount < 4`, and `stagedBytes + file.size <= 9_437_184`. Otherwise upload it immediately via `POST /api/upload/file`. Note that `MODEL_IMAGE_LIMITS.maxBytes` (`4.5 MiB`) is slightly above `3.75 MiB`; any prepared image landing between `3.75 MiB` and `4.5 MiB` seamlessly falls back to `POST /api/upload/file`.

### Optimistic rendering, `blob:` lifecycle, and queue cancel restore

- On send, encode staged `File` blobs to base64 off-thread (`FileReader` / `arrayBuffer` -> base64) and attach them as `images` on `POST /api/chat`. Render the optimistic user bubble using the staged `previewUrl`s without revoking them at send time.
- Keep preview `blob:` URLs in a small `sendId`-keyed registry. When the `POST /api/chat` receipt (`uploaded_images`) or correlated `chat_message` WebSocket echo reconciles the optimistic row (`confirmOptimisticSend` / `reconcileOptimisticEcho`), rewrite the row's content to include canonical `![image](mdImageDest(path))` lines and clear local preview refs **before** revoking the `blob:` URLs. On send failure, restore `StagedInlineImage[]` to the composer intact; revoke URLs only on chip removal, replacement, or slot teardown.
- Extend `QueuedSendRecord` and `queuedSendStash` (`website/src/hooks/useQueuedMessageActions.ts`) to store `inlineImages?: StagedInlineImage[]` and update `stashed.sent` with the receipt's materialized `uploaded_images` lines so `stashed.sent === msg.content` holds on `onCancel`, restoring staged images back into the composer via `restoreDraftRef` (with `restoreQueuedContent` + `meta.files` as the reload fallback).

## Delivery and test plan

Ship as one implementation PR (plus this RFC PR adding the index entry in `docs/request-for-change/README.md` required by `scripts/docs_lint.py` `check_reachability`).

- **Backend unit/integration tests:** Inline-only (`message: ""`) and text+image sends across immediate, busy-queued, steered, held, and `responsive_chat.accept` paths; agent binding on image-only first send; kill switch off (`400 inline_images_disabled`); `GET /api/dashboard/config` capability boolean and `read_only_ignored_keys`; `request_app` missing `/api/upload/file` grant (`403`) and `card_origin` refusal (`400`); count/per-image/total/`upload_max_mb`/`read_bounded_json` `413` caps; invalid base64 and magic-byte mismatch/relabel parity; idempotency replay (zero duplicate files) and conflict; rollback guard leaving zero files on `admit_chat_turn` refusal, `admit_queued_send` refusal, `crew_paused`, `session_rebound`, and `slot_closed`.
- **Frontend tests:** `useChatPaneUploads` opt-in default (`false` keeps `useSideChatUploads` on multipart); synchronous send hold during `prepareComposerFile`; `upload_max_mb` checked on prepared size; GIF ≤ `3.75 MiB` inline vs > `3.75 MiB` fallback; `blob:` URL stays live until optimistic row rewrite; send failure restores staged images; `queuedSendStash` restores staged images on queued-card cancel.

## Alternatives considered

1. **Multipart `POST /api/chat`:** Breaks the JSON-only contract (`read_bounded_json` requires `application/json`), complicates every programmatic caller, and offers little benefit below `9 MiB`.
2. **Periodic GC of orphaned `uploads/` files:** Still requires two requests per message and risks deleting files referenced by drafts, external scripts, or un-flushed sessions.
3. **Feature Preview gating (`dashboard.feature_previews.*`):** Adds user-facing toggle sprawl for an invisible transport optimization; a single server kill switch (`dashboard.composer_inline_images`, default `true`) is sufficient.

## Open questions

1. **Shared Crew `MAX_REQUEST_BYTES` (`4 MiB`) vs `9 MiB` inline total:** Confirm whether `admit_chat_turn` / `admit_queued_send` should keep `request_bytes` scoped to the text prompt (with inline images bounded by the `9 MiB` cap and storage accounting), or whether `MAX_REQUEST_BYTES` should be raised / split into a separate image-bytes budget.
2. **`CHAT_JSON_MAX_BYTES` (`16 MiB`) vs existing non-image `/api/chat` callers:** Confirm no existing programmatic caller legitimately sends > `16 MiB` of plain text JSON to `POST /api/chat` (previously unbounded up to aiohttp's `60 MiB` `client_max_size`).
3. **`responsive_chat.accept` ordering relative to `chat_replay`:** Confirm moving `_sc_entry.chat_replay` above `responsive_chat.accept` in `_api_chat_send` (or invoking `chat_replay` before `accept` writes files) has no unintended interaction with responsive burst coalescing.
4. **`ChatEmbed` parity (Tenet 8):** Should this RFC also expose the capability boolean to apps (for example through the app SDK, or by adding `GET /api/dashboard/config` to the default app path grants), so default-transport `ChatEmbed` ships in the same PR instead of a follow-up?

## Acceptance

- Sending 1–4 small raster images from the main chat composer issues a single `POST /api/chat` request and zero `POST /api/upload/file` requests; abandoning a draft writes zero files to `uploads/`.
- Oversized images, 5th+ images, non-image files, folders, side-chat uploads, and older gateways (`composer_inline_images` absent/`false`) transparently use `POST /api/upload/file`.
- Every pre-commit refusal leaves zero orphan files in `uploads/`, and idempotent retries write no duplicate files.
- `scripts/docs_lint.py` passes with this RFC linked in `docs/request-for-change/README.md`.
