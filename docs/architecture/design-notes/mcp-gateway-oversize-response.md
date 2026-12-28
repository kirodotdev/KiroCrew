# MCP Gateway: Oversized Response Handling

## Problem

An MCP tool response (for example a fetch tool returning a very large web page)
can exceed the gateway's read buffer limit. A dropped response with no answer
would leave the calling session waiting until the ACP watchdog killed it, so the
gateway answers every such request itself.

## Config Keys

### `mcp_gateway.read_buffer_limit_bytes`

Maximum bytes for a single JSON-RPC response line on the backend stdout pipe.
Responses exceeding this trigger per-request fast-fail with a descriptive
JSON-RPC -32000 error.

- **Default:** 67108864 (64 MiB)
- **Env override:** `KIROCREW_MCP_READ_LIMIT`
- **Minimum:** 1024

### `mcp_gateway.response_spill_threshold_bytes`

Tool-call results larger than this (but under the read limit) have their text
content written to a sidecar file and truncated inline to 16 KiB + a file path
marker. This prevents large responses from bloating the LLM's context window.

- **Default:** 262144 (256 KiB)
- **Env override:** `KIROCREW_MCP_SPILL_THRESHOLD`
- **Set to 0:** Disables spilling (all under-limit responses pass through)

## Behavior

### Layer 1: Transport (read buffer limit)

When an MCP backend emits a response line exceeding `read_buffer_limit_bytes`:

1. The oversize line is drained (never stored in memory); its head and tail,
   `ID_PROBE_BYTES` each, are kept.
2. The JSON-RPC `id` is recovered from the top-level object in either kept end
   (`recover_top_level_id`).
3. If the id is recovered, ONLY that pending request receives a -32000 error,
   settled the way a server error would settle it (`_fail_claimed_request`). An
   oversize `initialize` reply therefore fails the handshake and answers every
   queued waiter; the backend is not recycled.
4. If the id is unrecoverable, the shared backend is recycled, so every attached
   stub gets a clean backend-gone error and re-establishes. No arbitrary pending
   request is failed in its place.
5. **Nothing ever hangs.** Every in-flight request gets a response or the
   backend is respawned.

The error message names the limit:

```
response exceeded size limit (67108864 bytes); request dropped
```

### Layer 2: Spill-to-file (large tool results)

For responses that fit within the read limit but exceed the spill threshold:

1. Parse the response as JSON-RPC.
2. Check if it's a `tools/call` result whose `result.content` list has a `text` item over 16 KiB (the one
   thing step 4 cuts). A result whose bulk is an image beside short text is forwarded whole and leaves
   no sidecar.
3. Write the **full text** of the result's text items, as plain UTF-8 separated by a blank line, to `<data home>/mcp_spill/<server>-<request_id>-<timestamp>.txt` (`KIROCREW_HOME`, default `~/.kiro/crew`). Plain text keeps the result's own lines, so the agent pages through it with its file read tool. The JSON-RPC line it once held was a single line only a shell could slice, and on Windows every such shell read raised an approval card.
4. Truncate each text item to the first 16 KiB.
5. Append a marker: `[Kiro Crew: response truncated -- full <N> bytes at <path>, as plain text. Read a range of lines with your file read tool; do not load it whole.]`
6. Forward the rewritten (smaller) response.

Non-tool-result frames, errors, and small responses are **never** spilled.

Any spill failure (disk full, permissions) → original forwarded unmodified.

### One answer of Kiro Crew's own servers, by the engine that asked

An engine can take less than the transport. KAS gives its model a tool result only while
the text is under 30,000 UTF-16 units. From there on it saves the text to a file and
passes on the first and last 500 characters, so a long answer costs at least one more
call, and a model that does not make it goes on from two scraps.

`kiro_crew.mcp_reply_limit` holds the rule for every server Kiro Crew runs through
`run_mcp_stdio_loop`:

1. The KAS harness (`KasHarness.session_mcp_servers`) puts `KIROCREW_TOOL_REPLY_LIMIT`
   (`KAS_ANSWER_LIMIT`, 29,999) in the env of Kiro Crew's own local servers. No other
   harness does, and no other server gets it. It reaches a sub-agent and a session on the
   registry loopback site too, since their servers start from the same list.
2. A server that runs for one session reads it from its environment. For a shared one the
   session's stub writes it into each `tools/call` as `_meta["kirocrew.reply-limit"]`, and
   `CallerContext.reply_limit` carries it to the call's threads. It is a size, never an
   identity, and a value outside 2,000 to 100,000 is no limit.
3. A tool that pages or trims cuts its answer to it (`reply_limit`, `page_limit`), so its own
   cursor or note names the rest: `session_read_message`, `get_chat_session`, a page of a
   Bot's memories, `crew_log_read`, `learn_list`, the work and session ledgers, a skill
   read, `sessions_overview`, and `spawn_sub_agents`, whose members past the cut arrive as
   ordinary completions. When its closing records alone pass the limit, every member does.
   A ledger read or an `accept_eval` answer up to the limit is not trimmed. No gateway route names a size.
4. Every other answer passes `fit_answer`, the dispatcher's last step. One over the limit is
   saved and shortened by the same functions as Layer 2 (`spill.save_text`,
   `spill.shortened`), with its last 1,500 characters kept too, where an answer says how to
   go on. When the file cannot be written, the answer goes out whole, as it does with no
   limit. A session of a remote workspace cannot open the file, on this path or the
   engine's own; it gets the 29,999 characters instead of 1,000.

A tool server that is not Kiro Crew's is left alone: the engine saves its long result
whole, and how to ask it for less is that server's own.

### Layer 3: Inline-image budget (tool-result image blocks)

Runs before the spill step, on any response line that can carry an
`{"type": "image", ...}` content block. The pre-filter's negative answer is
provable, not heuristic: evading the literal `"image"` byte probe requires
writing at least one of the letters as a JSON `\u` escape (the only escape
that yields a letter), so the filter matches on either the literal or the
escape marker and lines that skip the parse provably cannot carry an image
block. Every image block in a `tools/call` result is held to the same
per-image budget the prompt path enforces (`kiro_crew/imaging.py`:
`MAX_IMAGE_EDGE_PX` = 2000 px longest edge, `MAX_IMAGE_B64_BYTES` = 5 MiB
base64):

1. An image inside both caps passes through **byte-identical** after a
   structural integrity check (`verify()`, no pixel decode): a truncated
   file with a readable header is a corrupt block and wedges history the
   same way an oversized one does, so it fails closed too. Byte-identical
   requires canonical base64: a compliant image with wrapped/whitespace
   base64 keeps its bytes but is re-emitted canonically, because the byte
   ceiling is measured on the canonical form and forwarding the inflated
   original could exceed the very limit it just passed.
2. An oversized image is downscaled in place (`data`/`mimeType` replaced).
   Base64 is decoded whitespace-tolerantly, so 76-column-wrapped producers
   (`base64.encodebytes`) are not regressed.
3. An image whose compliance cannot be established is replaced by a text
   block saying it was omitted — **fail closed per block** — because
   kiro-cli replays the full conversation history every turn, so one
   forwarded oversized image permanently wedges the session on the backend's
   many-image dimension limit. This covers: undecodable bytes, a Pillow
   decompression-bomb refusal, a source over `MAX_IMAGE_SOURCE_PIXELS`
   (64M px, refused on the header read before any decode, bounding the cost
   an adversarially compressed small-bytes/huge-area raster can impose),
   still over the byte ceiling at the 256 px floor, and Pillow absent.

Cumulative decode work per response is bounded by a source-PIXEL budget
(`MAX_FRAME_SOURCE_PIXELS`, 4x the per-image ceiling): each block's
header-read area is charged before its decode, and blocks past the budget are
replaced by an "omitted -- too much image processing" text block **without
being decoded**. A pixel budget rather than a block count lets legitimate
many-image results (e.g. ten small PDF-page renders) through whole while
bounding the adversarial case at four maximum-size decodes.

Omission notes themselves are capped (4 per response, the rest collapsed
into one counted summary block): one-for-one replacement of a many-block
frame would amplify it -- each note is ~10x an empty image block -- past the
relay read limit, turning a rewrite into a dropped response.

The work is split across two pools: the byte probe's false positives (any
frame carrying escaped non-ASCII text matches its `\u` half) are cleared by
a cheap parse-confirm stage on the maintenance pool (like the spill rewrite),
and only genuinely image-bearing frames reach the 2-worker `mc-image` pool --
so one server's screenshot decodes cannot head-of-line block other servers'
text-only results.

Structural failures (non-JSON frame, no `result.content`, re-serialization
error) forward the original line, mirroring the spill layer: those frames
carry no image the budget can verify, and failing them would break the call
for every co-pooled tenant. Pillow work runs on the dedicated `mc-image`
executor pool (`executors.image_executor`), never the event loop and never
the maintenance workers the orphan sweeps need. Implementation:
`mcp_gateway/image_budget.py`.

Scope: this seam covers every **brokered MCP server** (the gateway is the one
hop Kiro Crew owns between an MCP server and kiro-cli's history). Two shapes
deliberately stay outside it: images produced by kiro-cli's own built-in
tools (e.g. its file-read tool in image mode) never transit Kiro Crew and
must be capped upstream in kiro-cli; and MCP embedded resources
(`{"type": "resource", "resource": {"blob": ...}}`) are not rewritten because
no brokered path renders resource blobs to the model today.

### Spill file format

- **Directory:** `<data home>/mcp_spill/` (mode 0700; `KIROCREW_HOME`, default `~/.kiro/crew`), held open without following a link (`platform_compat.pinned_directory` on Windows) from before its permissions are set until the file is written or removed. A folder that cannot be held gets no file, and the response is forwarded unmodified
- **Filename:** `<server>-<request_id>-<timestamp>.txt`
- **Content:** The full text of the result's text items, plain UTF-8
- **Cleanup:** Files older than 24h are deleted on gatewayd startup and hourly while it runs
- **Copies from a server's temp folder:** a gateway-spawned server gets `TMPDIR` under `<data home>/run/t/<token>`, which the chat's file tools refuse. When a `tools/call` result names a file inside that backend's own temp folder, the gateway copies it here as `<server>-copy-<token>-<name>` and rewrites the path in the result, before the image budget and the spill step (`mcp_gateway/temp_result_copy.py`, on its own 2-worker `executors.temp_copy_executor` pool). Only a regular file with one link, reached without following a link, is copied; a named folder gets its plain files copied one level. One file copies up to 256 MiB, one folder reads up to 500 entries, and a copy keeps 1 GiB of the disk free; a copy that would cross a limit keeps the original path and adds one `[Kiro Crew: ...]` line saying why. Copied files go with the 24h file cleanup, and copied folders older than 24h are removed at the same times.

### Inline marker format

```
[Kiro Crew: response truncated -- full 1482937 bytes at /home/user/.kiro/crew/mcp_spill/example-mcp-gw-12345-7-1721200000.txt, as plain text. Read a range of lines with your file read tool; do not load it whole.]
```

## Troubleshooting

If you see `-32000 "response exceeded size limit (N bytes); request dropped"` errors:

1. **Narrow the query** — ask the tool for less data (e.g. specific sections vs full page).
2. **Raise the limit** — set `KIROCREW_MCP_READ_LIMIT=134217728` (128 MiB) in your env, or add it to `<data home>/config.json` (`KIROCREW_HOME`, default `~/.kiro/crew`):
   ```json
   {
     "mcp_gateway": {
       "read_buffer_limit_bytes": 134217728
     }
   }
   ```
3. **Restart the gateway** — `kirocrew restart`

If responses are being truncated and you need full content:

1. The spill file path is in the truncation marker — read it directly.
2. To disable spilling entirely: `"response_spill_threshold_bytes": 0`
3. To raise the threshold: `KIROCREW_MCP_SPILL_THRESHOLD=1048576` (1 MiB)
