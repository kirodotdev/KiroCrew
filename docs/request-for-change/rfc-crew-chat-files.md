---
title: Streamed uploads, and attach and download in the crew window
summary: "Nothing built; it changes no code. Answers [#19405](https://github.com/kirodotdev/KiroCrew/issues/19405): proposes to stream every composer upload to disk, stop the crew window reading files a crew names from the hub's disk, then add Attach and Download to the crew window through the pane relay, owner-only and behind a default-off Feature Preview, one pull request per phase."
status: draft
author: vinaytiparadi
created: 2026-12-08
last-audited: 2026-12-17
audited-at: e369766a52
doc-pr: null
implementation-prs: []
tracking-issues: [19405]
supersedes: []
superseded-by: []
---

# RFC: Streamed uploads, and attach and download in the crew window

**Status:** draft. Nothing is built, and this document changes no code. It is the
design that [#19405](https://github.com/kirodotdev/KiroCrew/issues/19405) needs
before any code. That issue is `tier:T3` and parked. This document follows
[#19460](https://github.com/kirodotdev/KiroCrew/pull/19460), which its author closed
unmerged on 2026-11-04. It answers the four points a maintainer named there, which
are ownership in §1, trust in §5, failure handling in §6 and rollout in the
Migration plan. It answers
[#48965](https://github.com/kirodotdev/KiroCrew/issues/48965) too, the request to
paste or attach a file in the crew window. A maintainer closed that request as a
duplicate of the first issue and pointed its author at this process. No
implementation pull request opens until a maintainer records a decision in
Decisions. Every claim about main was read at `e369766a52`. Citations name a file
and a symbol, not a line.

**The decision asked for:** rule on D1 to D9 at the end of this document. Each row
carries a proposed answer. A maintainer can accept or decline each phase alone, in
the order the Migration plan gives.

Credit. The need and the first design are koenvincent's, in the issue and the pull
request linked above. Phase 1 is step 1 of that issue without its free-disk check
and its concurrency bound. A maintainer first recorded the crew window's half in
[#18930](https://github.com/kirodotdev/KiroCrew/issues/18930), as "upload to the
**peer** so its agent can read the file; needs a proxy route and a size/type gate
(security-sensitive)".

## Summary

A person opens a chat that runs on a Remote Crew in the crew window on the hub. The
composer there has no Attach. When the person pastes a file, the window answers
with a notice: "Files can't be attached in this window. To share the file, paste it
on the crew's own dashboard." A dropped file gets the same notice with "drop" in
place of "paste". When the crew's agent sends a file, the window draws only its
name: "The agent on {{name}} sent {{file}}. The file stays on {{name}}."
Separately, every gateway holds a non-media upload in memory while it checks and
writes it.

Three terms recur. The hub is the gateway that the person's browser talks to. A
crew is a remote gateway that the hub reaches through a forward. A front is a
reverse proxy or a tunnel between the browser and the hub.

This RFC proposes three changes.

1. **Every composer upload streams to disk.** `api_upload_file` writes each part
   through the streaming path that video and audio use today, with its file calls
   moved off the event loop. Routes, ceilings and existing error codes stay.
2. **Attach in the crew window.** The hub passes one file from the browser to the
   crew's own `POST /api/upload/file`.
3. **Download in the crew window.** The hub passes a file from the crew's own
   `GET /api/outbox/{filename}` to the browser as a download.

The hub forwards both crew routes today for a Remote Crew pane when the pane relay
is on. The relay's setting is `instances.pane_relay`, and it is off by default.
Changes 2 and 3 reach the same two routes from the crew window, behind the owner
check, with the relay on or off.

Four rules hold for changes 2 and 3.

1. **Only the machine owner starts a transfer.** Each transfer is a request that
   passes the gateway's Origin check and the owner check `_guard`. No agent tool,
   MCP route or conductor verb reaches it.
2. **The crew decides.** The hub calls two routes that the crew serves to its own
   dashboard today. Each call has a constant target and carries the relay marker,
   so the crew answers as it answers a relayed pane. The crew applies its own
   ceiling, signature check, content scan and audit.
3. **The hub stores no file.** The file's bytes pass through the hub's memory in
   bounded buffers. The hub never writes them to disk, parses them, renders them or
   shows them to a model.
4. **The hub never guesses an outcome.** An upload ends as stored, refused or
   unknown, and the window says which. The window never reports a download as
   saved.

Changes 2 and 3 add three hub routes, two functions with fixed targets on the
carrier that a relayed pane's upload uses, two options on that carrier, and one
Feature Preview that is off by default. They add no port, credential, transport or
crew route.

## Motivation

### Current state, verified at `e369766a52`

**Uploads.**

- `api_upload_file` in `src/kiro_crew/dashboard/file_api/uploads.py` serves
  `POST /api/upload/file`. It streams video and audio parts to disk through
  `stream_part_to_file` in `dashboard/part_stream.py`. It reads every other part
  into a `bytearray`. It copies those bytes with `bytes()` for the signature check
  and again for the write. `_write_file_restricted` then writes them in one
  `os.write` and does not check the returned count. The docstring of
  `part_stream.py` lists an ignored short count as failure 1.
- The route accepts any file type since pull request 53045. For an extension with
  a known binary signature it still checks the leading bytes, in
  `_content_matches_ext`.
- The per-file ceiling is `dashboard.upload_max_mb`, which `upload_max_bytes` in
  `dashboard/upload_limits.py` reads. The default is 100. `UPLOAD_MAX_MB_MIN` and
  `UPLOAD_MAX_MB_MAX` in `config/sections_limits.py` bound it at 1 and 512. Video
  keeps `_MAX_VIDEO_UPLOAD_BYTES`, 512 MiB, at any setting. The "50 MB" in the
  issue's title is `_MAX_UPLOAD_BYTES` in `dashboard/handlers/files.py`, which
  bounds only in-memory read paths today.
- No check needs the whole file. `_content_matches_ext` and `_resolve_raster_ext`
  read at most 16 leading bytes. The Knowledge upload streams documents through the
  same check today.
- Nothing prunes `uploads/`. Issue 6049 asked for retention, and a maintainer
  closed it as not planned.

**Remote crews.**

- The hub reaches a crew only through a forward that the hub opened.
  `CONNECTION_METHODS` in `instances/registry.py` lists the methods `ssh`, `ssm`
  and `fargate`. A crew serves a dashboard when its method is `ssh` or `ssm` and
  its provisioner is not in `HEADLESS_CREW_PROVISIONERS`. To such a crew the hub
  authenticates as the crew's owner. It mints a link on the crew and exchanges the
  link for the crew's own session cookie. The crew never connects to the hub.
- The browser-facing proxy forwards two prefixes, `api/chat` and `api/stream`,
  listed in `_PROXY_ALLOWED_PREFIXES` in `dashboard/handlers_instances_peer.py`. It
  buffers a request body of up to 2 MiB, `PROXY_REQUEST_BODY_MAX_BYTES`. It returns
  only JSON or an event stream.
- The tunnel manager makes server-to-server calls through functions that the code
  calls carriers, in `instances/ssh_tunnel_manager_peer.py`. `proxy_request` is the
  generic carrier, and its caller names the path. Since the pane relay it accepts a
  body as a chunk stream, sends that body once and refuses to retry it. The other
  carriers fix their own target. `send_session_bundle` streams a body of any size
  to `POST /api/chat/slots/import`. `peer_capability` reads only the paths in
  `_PEER_CAPABILITY_PATHS`. The comment on that set says that keeping it closed "is
  what makes the method a carrier instead of a second proxy".
- The crew window passes no Attach to its composer. The comment in
  `CrewChatWindow.tsx`, under `website/src/pages/chat/crew-window/`, says "Attach
  is not passed, so the composer does not draw it: it uploads to THIS gateway." The
  two notices quoted in the Summary are the strings `paste_files_refused_on_crew`
  and `drop_files_refused`, which pull requests 49725 and 49878 added. The label
  for a sent file is the string `file_on_crew`, drawn by the `file` renderer in
  `crewWindowRenderers.tsx`.
- The crew window works only while the crew's version matches the hub's major and
  minor version, which the capability reply reports as `version_match`.
- The Remote Crew pane frames the crew's own dashboard, and a person can attach and
  download there. On a loopback hub origin the pane loads from the forward's port,
  and the browser holds the crew's token. On any other origin the pane needs the
  pane relay. [rfc-remote-crew-pane-relay.md](rfc-remote-crew-pane-relay.md) has
  status `partial`, and pull request 46231 built the relay. It is on main behind
  `instances.pane_relay`.
- The relay serves the pane under `/instance-pane/<capability>/`. It forwards a
  classified set of the crew's routes on the session that the hub holds, and
  `dashboard/instance_pane_route_class.py` holds the classes. A relayed pane keeps
  the composer's upload, `POST /api/upload/file`, which `_RELAYED_WRITE_SCOPES`
  lists under "A chat's attachments". It keeps the read
  `GET /api/outbox/{filename}`. The relay denies it `GET /api/file-download`, with
  the reason "Raw file bytes with no credential scan". `_relay_request_body`
  streams a request body over 1 MiB to the crew and does not buffer it.
  `dashboard/instance_pane_body_redaction.py` scans a text or JSON reply on the hub
  and passes a binary reply through.
- The relay adds the header `PANE_RELAY_MARKER`, defined in
  `dashboard/instance_pane_marker.py`, to every request that it forwards. This
  document calls that header the relay marker. The crew answers a request that
  carries it as it answers a reader who is not the owner. For example,
  `_caller_is_owner` in `dashboard/file_api/outbox.py` then scans the file's
  content, and the route refuses a file that the scan flags. The hub mints a pane
  capability only for a crew whose `/api/version` reports the hub's release and the
  `pane_relay_protocol` that the hub enforces.
- The relay admits a request by its capability and that capability's binding. A
  write that it forwards must carry `Origin: null`, which a sandboxed pane sends
  and the hub's own page does not. `api_instance_pane_relay` makes that check. The
  crew window therefore cannot post through the relay.

**What `rfc-conductor-remote-dispatch.md` settled, and for what.**
[That RFC](rfc-conductor-remote-dispatch.md) is implemented. It lets a conductor
dispatch a leaf item to a crew. Its non-goals include "Uploading source to the
peer, or moving any large file between machines. The worker clones from the repo
URL in its seed" and "Pushing anything from the peer to the hub, or any new
transport". Its revision of 2026-11-20 adds "Worker write-back to the hub is not
planned: it would open a new peer-to-hub trust boundary". The same document keeps a
person's own chats apart with "Chat-on-crew (the window view) stays".

The reasons given for those rules concern what an agent does. A worker must run on
any crew with nothing but its seed. Nothing that a worker writes travels to the hub
on its own. This RFC changes neither rule. It adds no agent tool and no argument to
`session_create` or `session_send`. The hub makes every call over the forward that
it opened. The crew gets no hub credential and no route to call. The hub writes
nothing that a crew sends to disk and shows none of it to a model. The author of
the earlier RFC closed it on the opposite reading, and no maintainer ruled either
way.

**What the pane relay has put on main since.** With `instances.pane_relay` on, a
person can send a file through the hub to a crew's `/api/upload/file` from the
pane, and can save a file from the crew's outbox through the hub. The open question
is therefore narrower than it was for the earlier RFC. It is whether the crew
window may reach the same two routes behind the owner check, with the relay on or
off. D2 asks it.

### Problems

1. A gateway holds a non-media upload in memory twice while it checks and writes
   it, once as the `bytearray` and once as a `bytes()` copy. That is about 200 MB
   for a file at the default 100 MB ceiling and about 1 GiB at the 512 MiB bound.
   These figures come from reading the code, not from a measurement. A short write
   stores a truncated file under its final name.
2. The crew window has no Attach. Main tells the person to use the crew's own
   dashboard, which means leaving the chat, opening the crew's pane and continuing
   there. On a hub reached over a tunnel that needs `instances.pane_relay` on as
   well.
3. A person cannot save a file that the agent sent from the crew window.
4. The crew window reads files named by the crew from the hub's disk. `InlineCode`
   probes a backticked path with the hub's `/api/file-kinds` through `usePathKind`.
   `ImgWithFallback` fetches an image path from the hub's `/api/file-raw`, and
   `ToolImageThumbnails` does the same for the image paths of a tool row. The
   window sets no context that stops them. This comes from reading the code. Nobody
   ran the window to confirm it.

## Goals

1. The memory that an upload costs does not grow with the file.
2. A person can attach a file to a chat on a crew from the crew window and can
   save a file that its agent sent. The hub stores no file.
3. The crew serves no new route. The hub calls two routes that the crew serves to
   its owner today and that the hub forwards for a pane today. The design adds no
   credential, port, listener or transport.
4. Every refusal that the file handlers make carries a hub code. The gateway's own
   denials stay as they are. The hub reports no outcome that it did not observe.

## Non-goals

- Any way for an agent to move a file between machines. The design adds no MCP
  tool and no CLI command, and it does not change `session_create` or
  `session_send`.
- Any change to conductor remote dispatch. A worker still clones from its seed and
  reports a summary.
- A push from a crew to the hub, a new transport, a queue or an object store.
- Storing a crew's file in the hub's data home, or rendering it in the hub's
  dashboard. The window shows no preview of a crew's images.
- Proof that a file came from the chat that names it. Neither crew route ties a
  file to a chat today, and this RFC changes no crew route.
- Files over the current ceilings, resumable uploads, folders and download by
  path. The section Later lists them.
- Any change to what a relayed pane may do. The three new routes are classed so
  that a pane reaches none of them, as §5 describes.
- The Files panel upload, `api_directory_upload`. It buffers a file in memory as
  well. It creates the file through an open directory handle and refuses to replace
  one, which the streaming helper does not do. It needs a separate fix.
- Retention for `uploads/`, which is issue 6049, and a no-progress deadline on the
  local upload route.
- Headless crews and chained crews. A headless crew, on `fargate` or a MicroVM,
  serves no dashboard routes. The hub reaches a chained crew through another crew.

## Design

### 1. Ownership

[rfc-remote-crew-sidebar.md](rfc-remote-crew-sidebar.md) settled who owns a session
on a crew. The crew owns it, and the hub is "only a window onto it". This RFC
applies the same rule to the session's files. The crew owns every stored copy. The
hub keeps only outcome records, for two minutes each. The browser owns what it
downloads.

**Who builds it.** The author builds Phases 1 to 3. Nobody can claim `tier:T3`
work, so a maintainer may give any phase to someone else when recording D8.

**Code and spec.**

| Piece | Code | Owning spec |
|---|---|---|
| Upload handler | `dashboard/file_api/uploads.py` and `dashboard/part_stream.py` | `docs/system-specs/modules/learn-cron-dashboard.md`, the composer uploads section |
| Crew calls | A new module beside `instances/ssh_tunnel_manager_peer.py` that calls `proxy_request` | `docs/system-specs/modules/instances.md`, a new section beside session transfer |
| Hub routes | A new module beside `dashboard/handlers_instances.py`, behind `_guard` | The same section |
| Crew window | `website/src/pages/chat/crew-window/` | The crew window passages of `instances.md`, and `docs/feature-map/README.md` |

This belongs in core and not in an app. The crew calls spend the crew credential
that the hub holds, and Tenet 8 keeps that trust boundary in core. The crew window
is part of core as well. Nothing here depends on pull requests 12821, 19440 or
19859, and none of them comes to depend on this. Pull request 19440 copies a
session into the hub's own store. This design passes a file to the browser and
stores nothing, so the two do not merge.

**The bytes.** Each copy has one location, one writer and one end.

| Copy | Where | Written by | Ends |
|---|---|---|---|
| A local attachment | `uploads/<uuid>_<name>` in that gateway's data home | That gateway's upload handler | It has no age limit. Nothing prunes `uploads/`, and closing or deleting a chat does not remove the file |
| An attachment sent to a crew | The same path on the crew | The crew's own upload handler | The same. The owner removes it from the crew's dashboard or shell |
| A file in transit | The hub's memory, in bounded buffers | Nobody | It ends with the request |
| A download | The place where the browser saves it | The browser | The person keeps it |
| A partial upload | `<destination>.part` beside the destination | The streaming helper | The helper removes it on any failure. After a kill it stays, as a partial media upload does today |
| A stored file whose answer was lost | The crew's `uploads/` | The crew's upload handler | It stays as an attachment there, and no message names it |

### 2. Phase 1: every composer upload streams to disk

The handler streams every accepted part of `POST /api/upload/file`. Five things
change in the handler. The request and the success reply stay the same. The route
gains one refusal and one field.

- **File calls run off the event loop.** `stream_part_to_file` creates and removes
  its temporary file on the loop. The buffered path writes on a worker thread
  today, so using `stream_part_to_file` unchanged would be worse.
  `stream_part_off_loop`, which the state import uses, runs every file call on one
  worker thread. It has no signature check, no `.part` temporary file and no
  rename, and Phase 1 adds those to it.
- **The handler picks the published name after the first bytes.** Today the
  handler renames a raster whose bytes are another known raster type, so it needs
  the true extension before it names the file. The streaming path creates its
  temporary file when it starts and inspects the first bytes before its first
  write. The temporary file keeps the name it was created under. A callback takes
  the first bytes and returns the destination or refuses.
- **A refusal arrives when it does today.** Main reads a buffered part to its end,
  or to the ceiling, before it checks the signature. The streamed path reads the
  same amount before it answers a signature refusal. The browser therefore receives
  that refusal at the same point, and the handler still refuses an oversized part
  as oversized first.
- **The diagnostic keeps its fields.** `_log_upload_diagnostic` compares a hash of
  the bytes that arrived with a hash of the bytes on disk. The first hash now comes
  from the stream. The second still comes from reading the file back off the loop,
  for the types that the diagnostic covers today.
- **A full disk gets a coded refusal.** When the open, a write, the close or the
  rename fails for lack of space or quota, the handler answers 507
  `upload_disk_full` and removes the partial file. Phase 1 adds no free-space
  floor. The ceiling does not change, and a floor would refuse small uploads that
  main accepts.

The 413 for an oversized file gains a `max_mb` field, so a caller can name the
limit without parsing the message.

This removes `_write_file_restricted` and its two entries in
`test/test_dashboard_files_composition_contract.py`. Two tests in
`test/test_handlers_files_upload.py` call it, and both move to the new path. One
asserts that a Windows text-mode open cannot change an upload's bytes. The other
covers `name_too_long`. Phase 1 keeps both properties.

A gateway killed during an upload leaves `<destination>.part` behind, as a killed
media upload does today. This RFC adds no cleanup for it. `uploads/` holds the
owner's files, and a name and an age do not prove that the gateway may delete a
file there.

[rfc-chat-document-attachments.md](rfc-chat-document-attachments.md) is a draft. It
extracts a sidecar after the write in this handler and names
`_write_file_restricted` as that write. Phase 1 keeps `paths` as the reply. It
keeps one point, after the handler publishes a part, where that extraction can run.
Whichever change merges second moves the sidecar write onto the helper.

These stay the same: the route, the caller check, the signature rules, the 20-file
cap, the `{"paths": [...]}` reply, both ceilings and their bounds, and every
existing error code. The handler still publishes each part as it completes and
removes the earlier parts when a later one fails.

### 3. Phase 2: Attach in the crew window

**3.1 First, rows from the crew read nothing on the hub.** Problem 4 is a defect on
main. Its fix comes before Attach, in its own pull request. The crew window sets
one React context at its root, above its rows and its composer, and each component
that reads a file checks it. Under that context the window never looks up, fetches,
previews, opens or reveals on the hub anything that a row from the crew or a staged
tile names. It calls no hub file route. No image or media element points at one. It
uses no cached answer about a hub path. A path is plain text. The window draws the
person's own picture from the picked `File` while it is staged, and as a named card
after the person sends it.

**3.2 One request, one id, one outcome.** A refusal that arrives while a browser is
still sending usually shows in the browser as a dropped connection. So the window
chooses an id for every upload, and the hub keeps an outcome record under that id.

- `PUT /api/instances/{id}/files/uploads/{upload}` carries the file as the request
  body. The window sends a `File` or a `Blob`, so the browser declares the length.
  Two headers carry the file's name, as percent-encoded UTF-8, and the forward
  generation that the window displayed, which §3.4 describes. `{upload}` is 32
  random hex characters.
- The hub first checks `_guard`, that the request does not carry the relay marker,
  the Feature Preview of D6, and the shape of the id. If the hub holds a record for
  this crew and id, it answers with that record's outcome and does nothing else. It
  makes no other check, takes no permit and uses no forward.
- For a new id the hub makes four checks. The name must decode to one segment of
  at most 255 bytes with no separator, control character or bidirectional control
  character. The request must declare a length of at most 512 MiB, which is the
  most that any crew's upload route accepts. The crew must be connected, must serve
  a dashboard and must not be chained. The live forward's generation must equal the
  one that the request names. If the generations differ, the hub answers 409
  `crew_file_target_changed`, the window shows the new target, and the person acts
  again.
- The hub then reserves the pair of crew and id, a permit, and the forward that it
  will use. It does so in one step that no other request can interleave with. For
  the forward it keeps the stamp, which is the pair of port and epoch that
  `_peer_forward_stamp` returns, and the target that the forward dials. The step
  checks again that the id is new.
- Holding the reservation, the hub writes the admission record of §5 and makes one
  authenticated read, `peer_capability` on `/api/version`. That read mints a new
  credential if the old one is stale, before the hub forwards a byte. It shows
  whether the crew advertises the relay protocol, as Version skew describes. The
  hub then runs `send_upload`. Both calls must use the reserved stamp, as §3.3
  describes.
- `GET /api/instances/{id}/files/uploads/{upload}` returns the record. It answers
  202 while the transfer runs. After that it answers `stored` with the crew's path,
  `refused` with a code, or `unknown`. The hub keeps a finished record in memory
  for two minutes and never drops the record of a running transfer. Every caller
  that `_guard` admits is the machine owner, so the record belongs to the owner.
  The id tells one upload from another and grants no access.

The record is not durable. After its two minutes, or after a restart, the hub no
longer knows the id, and a `PUT` that reuses the id starts a new upload. The window
sends a file again without the person in one case only. That case is a
`crew_file_busy` reply that carries the upload's id, which proves that the hub
admitted nothing. After a missing or an ambiguous answer the window never sends
again. A reused id therefore matters only to another client, and for that client a
repeat is a second upload.

Every reply from the upload handler carries the id. A reply without the id tells
the window nothing about the upload. Examples are an error page from a front and a
denial that the gateway makes before the handler runs. When the window gets no
reply with the id, or the connection ends first, it reads the record, with growing
pauses, for at most 150 s. If the hub denies that read, the window shows the denial
as it does for any dashboard request. `stored` attaches the file, and `refused`
shows the refusal. The window reports everything else as unknown, including a
missing record, and adds the status that it saw: "The crew may have saved this
file; it was not attached." The window attaches a file only on `stored`. A tile
that the person cancelled stays cancelled whatever the record says later.

A permit allows two transfers per crew and eight per hub. Eight is the value of
`_MAX_CONCURRENT_UPLOADS`, the number of session bodies that one gateway streams to
disk at a time. The limit of two per crew is new, so that one crew cannot hold all
eight. When no permit is free, or the hub holds 64 records, the hub answers a new
upload with 429 `crew_file_busy` and its id. The window queues two uploads at a
time per crew and sends again.

All the codes start with `crew_file_`, as the codes of other carriers start with
`transfer_` and `capability_`. The window treats the codes that mean the hub cannot
reach the crew as it treats the proxy's codes today, and shows the crew as offline.

**3.3 Crew call rules.** These rules hold for `send_upload` and for
`read_peer_file`, which §4 describes. Both are small functions that call
`proxy_request`, the carrier that a relayed pane's upload uses, so this design
writes no second HTTP client. Neither function takes a path. They need two new
options on the carrier functions that a transfer uses. The design adds no header
that a caller can set, and every other caller keeps today's behaviour.

- **A constant target.** The targets are `/api/upload/file`, and
  `/api/outbox/{filename}` with the name validated and encoded as one segment. A
  test asserts each target. `proxy_request` resolves the target with
  `_peer_target`, builds the credential with `_peer_headers_for` and follows no
  redirect, as it does for every caller.
- **One forward.** Today `peer_capability` and `proxy_request` each read the
  forward's stamp for themselves. A reconnect between two calls could therefore
  send the second call to a forward that the first call never saw. The first new
  option is an expected stamp. The carrier refuses the version read, the credential
  exchange and the file request, including a redial, unless the live forward still
  has the stamp that the hub reserved at admission.
- **The relay marker.** Each request carries the two headers that the pane relay
  sets, `Forwarded` and `PANE_RELAY_MARKER`. `_CALLER_FORWARDABLE_HEADERS` lists
  both today. The crew's session is still the owner's, so the crew's upload check
  admits the request. The headers change whom the crew treats as the reader. The
  crew does not treat the request as a direct local one. Its audit records the
  request as forwarded. It applies the disclosure rules for a reader who is not its
  owner. On the crew the marker restricts approvals, folders and dispatch as well,
  and neither target can reach those.
- **No decoding.** The second new option asks the crew for an unencoded reply and
  turns off the HTTP client's automatic decompression. It applies to every request
  that a transfer makes to the crew, which are the credential exchange when one is
  needed, the version read and the file request. Without the option the client
  inflates a compressed reply before any limit of the hub's applies. The hub
  refuses a reply that declares an encoding as soon as it reads the headers. It
  caps every receipt and every refusal body at 32 KiB before it parses the body.
  From a refusal it copies only a code that it recognizes and a valid numeric
  limit.
- **Nothing from the browser crosses.** The hub forwards no header, cookie or
  query from the browser. It decodes and validates the name once. It then builds
  the multipart body itself, with one part named `file` under a random boundary of
  its own. It declares the same boundary in the `multipart/form-data` content type
  that it passes to the carrier. It writes the name into the part header so that
  the crew's multipart reader returns the same name. The request to the crew may
  use chunked encoding.
- **Sent once.** The hub cannot replay a streamed body, and `proxy_request` refuses
  to retry one. So the hub proves the credential before the first byte, as §3.2
  describes, and neither file request mints a credential. The hub never dials the
  upload twice. The download has no body, so the carrier may redial it once before
  any reply, on the same forward.
- **The handler cleans up both connections.** It aborts the crew request in three
  cases: when the browser's body ends short of its declared length, when the
  request is cancelled, and when the crew answers before the body is complete. On
  every exit it closes the reply and the client session and releases the permit.
  That includes a cancellation before the reply's headers arrive.
- **One rule decides an upload's outcome.** The outcome depends on whether the hub
  has passed the closing boundary to the HTTP client. Before that point every
  failure ends as `refused`, because the hub sent no complete upload. Such failures
  are a refusal by the crew, a 2xx, a redirect, a stall and a dropped connection.
  After that point the outcome is `stored` only if the client wrote the whole body
  and the crew answered 200 with a valid receipt. Any other answer ends as
  `unknown`, including a 401 or a 403, and so does a lost connection.
- **A valid receipt.** A receipt is a reply of at most 32 KiB that is exactly
  `{"paths": [one string]}`. The string must be an absolute path of at most 4,096
  characters with no control character. Its last segment must be 32 hex
  characters, an underscore and a name. `redact_peer_text` must leave it unchanged.
  The hub cannot verify what is on the crew's disk.
- **A download is one counted body.** The crew's reply must be a 200 with no
  encoding and a declared length of at most 50 MiB. The hub declares that length to
  the browser. It ends its own response early if the crew's body ends short or the
  HTTP client reports a framing error. It cannot detect bytes that a crew sends
  past the declared length.
- **Deadlines.** The carrier keeps its own two. It allows 10 s to connect,
  `DEFAULT_PROXY_CONNECT_TIMEOUT_SECS`, and 120 s without a byte from the crew,
  `DEFAULT_PROXY_READ_IDLE_TIMEOUT_SECS`. Both constants are in
  `instances/constants.py`. While an upload's body moves, the hub allows 30 s
  without progress on the read from the browser or on the write to the crew.
  Session transfer uses the same 30 s for a stalled sender. After the client has
  written the body, the crew has 120 s in total to deliver its whole reply. A
  download has idle limits only, which are the carrier's limit and 120 s without
  progress on the write to the browser.

**3.4 The window.** With the preview on, Attach, drop and paste first run the
composer's existing image preparation. That is the HEIC conversion and the
downscale inside `uploadComposerFiles`, without that function's own post. The
window then sends one `PUT` per prepared file. With the preview off, the two
notices stay as they are. The client's throttle retry does not apply to the `PUT`,
as it does not apply to composer uploads today. A staged attachment consists of the
crew, the chat and the path that the crew returned. `send` builds the message with
`buildOutgoingTurn`, so the crew receives the same markers that a local attachment
produces. The person can send a message that holds only attachments. Send waits
until every staged tile has an outcome. If the crew refuses a send, the window
keeps the text and the attachments and retries the message without sending the
files again. The window delivers a completed upload only to the chat and the draft
where it started. It refuses a dropped folder with a new hint that names the crew.

The hub caps a file at 512 MiB and reads no setting of the crew's. The crew applies
`dashboard.upload_max_mb` to every part except video and its fixed 512 MiB ceiling
to video. Attach and Download name the crew by its label and by the target that the
forward dials. The window reads that target from the tunnel manager, because an
agent can write the registry file that holds the label. The manager's status holds
the target for an `ssm` forward today, and this design adds it for `ssh`. The
window reads the forward's generation with the target. The generation is the
forward's `connected_at`, the value that a pane capability binds to. The window
sends it with each transfer. The hub refuses a transfer at admission when the
forward was rebuilt after the window drew the control.

**Tests that change.** `website/src/test/CrewChatWindow.test.tsx` has
`it('hides attach, which would upload to this machine')`.
`CrewChatWindow.pasteImage.test.tsx` and `CrewChatWindow.dropFiles.test.tsx` assert
the two notices. Those tests record a decision. The window kept files out because
an upload would have gone to the hub, and that decision stands. With the preview
off all three tests pass unchanged. With the preview on, a pick, a paste and a drop
each `PUT` the file to the crew's route, and none posts to the hub's own
`/api/upload/file`.

### 4. Phase 3: Download in the crew window

The download is a POST, so the gateway's Origin check covers it. One browser
request covers the version read and one outbox read. The hub admits it as it admits
an upload, without an id. It makes the same checks, takes a permit, reserves the
forward, writes the admission record and makes the version read. The hub writes
every response header itself. They are `Content-Disposition: attachment`,
`Content-Type: application/octet-stream`, `X-Content-Type-Options: nosniff`,
`Cache-Control: no-store`, the length, and the same length again as `X-File-Size`.
Main added `X-File-Size` because a front that re-frames a body drops
`Content-Length`. No header from the crew reaches the browser.

The route is `POST /api/instances/{id}/files/sent`, and its target is the crew's
`GET /api/outbox/{filename}`. Its JSON body holds the name and the forward
generation that the window displayed. The hub reads the body under a cap of 4 KiB
before it parses it. An agent wrote the name. The hub therefore accepts it only as
one segment of at most 255 bytes with no separator, dot segment, control character
or bidirectional control character. The hub enforces 50 MiB itself, which is the
crew's own ceiling for that route, `MAX_FILE_BYTES` in `hooks.py`.

The `file` row gains a Download button. The window fetches the reply and checks
that the blob's size equals `X-File-Size`. It then passes the blob to the
dashboard's existing `downloadBlob`, in `website/src/utils/download.ts`, under the
validated name. That starts a download. The page receives no confirmation that the
file reached the disk, and the window claims none. An Android in-app browser drops
a blob save, which `isAndroidWebView` detects, so the window draws no button there.
The handler refuses with JSON, and the window shows that refusal inline. When the
gateway or a front denies the request, the window shows the status.

The request carries the relay marker, so the crew answers as it answers a relayed
pane. The crew's content scan refuses a file that looks as if it holds a
credential, and the crew's binary allowlist applies. The window shows a refusal
with the crew's status, and with the crew's code when the crew sent one. On main a
text file that the scan refuses carries no code, so the window cannot name that
reason. The person gets the bytes that the crew released to a request with the
relay marker. For most files those are the file's bytes. The crew rewrites a JSON
or JSON-lines file that holds a host sandbox diagnostic for any reader who is not
its owner, in `redaction_audience_middleware`. The row keeps its sentence, because
the file does stay on the crew.

This design leaves out one check that a pane has. The relay scans a text or JSON
reply on the hub, up to 8 MiB, because it forwards many routes and cannot know
which of them scan. This design forwards one route, and that route scans for
itself. The hub therefore adds no second scan and never parses the bytes. A crew
that misreports its protocol or its scan can release any bytes. Against that crew
the hub's only defence is that it treats the bytes as opaque. D5 asks about this
difference by name.

### 5. Trust

| Who | May | May not | Enforced by |
|---|---|---|---|
| The machine owner, in the hub dashboard | Attach to a crew chat, and save a file from a crew's outbox | Go past the crew's own rules | `_guard` |
| A Shared Crew teammate, or anyone who reaches the hub through the Kiro relay, the owner included | Upload locally, as today | Reach any `/api/instances/` route, so neither transfer | `is_owner_only_for_teammates` and `remote_route_limit` |
| An app token on the hub | Nothing here | Either transfer | `_guard`, through `is_owner_dashboard_request`, which refuses a request that carries an app claim |
| An agent, on the hub or on the crew | Read a file attached to its chat, and send one with `file_send`, as today | Start a transfer. No tool exists, and neither internal-secret path set lists the hub routes | `dashboard/server_internal_paths.py` |
| The crew | Refuse. Answer in text, which the hub caps and redacts. Supply the bytes of a file that the owner asked for | Make the hub write or read a file on the hub, follow a redirect or accept a header that the crew chose. Open a connection to the hub | The crew call rules, and the direction of the forward |
| The hub | Ask for the view of these two routes that the crew gives a request with the relay marker. Pass on a counted outbox file of up to 50 MiB without the pane's hub-side text scan, which D5 asks about | Get the owner's unscanned view of a file | The hub holds that session today. The crew reads the marker in `owner_view_for_request` |
| A relayed pane of this hub, or an app on a pod that reads with its owner's credential | Nothing here | Start a transfer or read an upload's record | The two writes are outside the writes that a pane keeps. The record read is in `_DENY_LISTED` in `dashboard/instance_pane_route_class.py`, which a pod app's read honours as well. The handlers refuse the relay marker |

- **Hub to crew.** The hub uses the session that it holds as a relayed pane uses
  it. A process that holds an owner token on the hub can send a crew's chats any
  prompt today and read the replies. It gains a quicker way to put a file in the
  crew's `uploads/` and to read a file from the crew's outbox. A relayed pane can
  do both today.
- **Crew to hub.** The hub treats everything from the crew as untrusted input.
  Text passes `redact_peer_text`. Redacting a file's bytes would change the file,
  so the crew scans them instead, as §4 describes. The hub passes on what the crew
  released without the hub-side scan that a pane's text reply gets. The hub never
  parses, inspects, renders or stores the bytes.
- **A session does not prove a person.** The gateway's Origin check skips GET, and
  its session cookie is `SameSite=Lax`. Every request that moves bytes is therefore
  a PUT or a POST, which the Origin check covers. The one new GET returns only a
  record. A browser transfer needs an owner credential and a permitted origin under
  the gateway's ordinary rules. Those rules include the exceptions for a local
  client and for a token in the query. The upload id grants no access. The server
  cannot prove that a person clicked.
- **Delegated callers.** A relayed pane presents its hub's owner session. An app
  on a pod can read with its owner's credential. Neither may reach these routes.
  The two writes are outside the writes that a relayed pane keeps. The design adds
  the record read to the relay's listed denials, `_DENY_LISTED`. Those denials
  refuse the read to a pane and to a pod app. The record read does not join the
  owner-only reads, because the relay's own test requires every owner-only read to
  be an allowed route. The handlers refuse a request that carries the relay marker
  as well.
- **Audit.** The hub writes two audit records for each transfer, under an id of
  their own. It writes the first before the first file call to the crew, on a
  worker thread, through the security event log's `critical` write. If that write
  fails, the hub refuses the transfer with 503 `crew_file_audit_unavailable`. The
  first record holds the caller, the crew, the target that the reserved forward
  dials, the direction and, for an upload, the declared size. The second holds the
  bytes moved in each direction, the duration and the outcome. A crash can leave
  the second record missing. Neither record holds a file name, a path, content or a
  hash. The crew records a successful outbox download by file name and an upload as
  a count, as it does today.

### 6. Failure

An upload ends in one of three ways. The hub refused it before it called the crew,
the hub sent no complete upload, or the outcome is unknown. The closing boundary of
§3.3 separates the second from the third. A download stores nothing on the crew. It
ends as refused, as incomplete, or with the blob passed to the browser.

| Event | What happens |
|---|---|
| The gateway's session check or Origin check refuses the request | The gateway answers its existing 401 or 403, with no id and no `crew_file_*` code. The hub makes no crew call |
| The request carries the relay marker, or the preview is off | The hub answers 403 `crew_file_forbidden` or `crew_file_preview_off` and makes no crew call |
| The crew is not connected | The hub answers 503 `crew_file_peer_not_connected` and makes no crew call |
| The crew is headless or chained | The hub answers 502 `crew_file_unsupported` and makes no crew call |
| The hub refuses the name or the size | The hub answers 400 `crew_file_bad_name`, 411 `crew_file_length_required` or 413 `crew_file_too_large` and makes no crew call |
| The hub holds a record for the id | The hub answers with that record's outcome, whatever the other checks would say now, and forwards nothing |
| The forward's generation differs from the one that the window displayed | The hub answers 409 `crew_file_target_changed` and makes no crew call. The window shows the new target |
| A new id arrives while no permit is free or the hub holds 64 records | The hub answers 429 `crew_file_busy` with the id and `Retry-After`. The hub admitted nothing, so the window sends again |
| The hub cannot write the admission record | The hub answers 503 `crew_file_audit_unavailable` and makes no crew call |
| The forward has no usable credential, or the crew refuses the version read after one new credential | The hub answers 503 `crew_file_no_credential` or 502 `crew_file_unauthorized` and makes no file request |
| The version read cannot reach the crew | The hub answers 502 `crew_file_unreachable` and makes no file request |
| The crew's version or relay protocol does not match | The hub answers 502 `crew_file_unsupported` and makes no file request |
| The forward is replaced after admission | The carrier refuses the next call, and the hub answers 503 `crew_file_peer_not_connected`. Nothing goes to the replacement |
| A front answers the `PUT` itself, for example at a body limit or a timeout | The answer carries no id, so the window reads the record and reports what it finds. With no record it reports unknown and the front's status |
| Before the closing boundary, the browser's body ends short, the person cancels or the browser closes | The outcome is `refused` with `crew_file_incomplete`. The hub aborts the crew request. The crew's handler removes its partial file when it sees the body end short |
| Before the closing boundary, the crew answers | The outcome is `refused`. For a refusal the code is `crew_file_refused` with the crew's status and, when the crew sent them, its `code` and `max_mb`. Such refusals include a file that is too large, a signature mismatch, a full disk, the crew's own Origin check, a 401 and a 403. For a 2xx or a redirect the code is `crew_file_malformed_reply`. The hub sends codes and figures, and the dashboard supplies the wording. The hub stops reading the browser's body and closes the connection, and the window reads the record |
| Before the closing boundary, the browser or the crew makes no progress for 30 s, or the forward drops | The outcome is `refused` with `crew_file_stalled` or `crew_file_unreachable` |
| After the closing boundary, the client wrote the body and the crew answers 200 with a valid receipt | The outcome is `stored` |
| After the closing boundary, anything else happens: another status, an invalid receipt, a reset, an unfinished write, or no whole reply within 120 s | The outcome is `unknown`. A tile that the person cancelled stays cancelled |
| The browser's connection to the hub ends without an answer | The window reads the record for up to 150 s |
| The hub restarts during a transfer | Both connections drop and the hub loses the record. The window reports unknown |
| The owner turns the preview off during a transfer | The hub refuses new transfers. A running transfer continues to its end, and the hub answers reads of its record for the usual two minutes |
| The crew refuses a download with a 4xx or a 5xx, for example for a missing file, its type, its size or its content scan | The hub answers JSON with `crew_file_refused`, the crew's status and the crew's code when the hub recognizes it. No bytes reach the browser |
| The crew's reply to a download is a redirect, a 200 with no plain declared length, or an encoded or badly framed reply of any status | The hub answers JSON with `crew_file_malformed_reply`. No bytes reach the browser |
| The crew's 200 declares more than 50 MiB | The hub answers JSON with `crew_file_too_large`. No bytes reach the browser |
| A download ends short after its headers | The hub ends its response early. The window's fetch or its size check fails, and the window says that it did not save the file |
| The crew refuses the chat send after the crew stored a file | The attachment stays in the draft. The window retries the message without sending the file again |

### 7. What does not change

- `_PROXY_ALLOWED_PREFIXES`. The design adds no prefix and serves nothing new under
  `api/chat`.
- The direction of every connection, the credential, and the way the hub mints it.
- The 2026-11-24 decision on app windows shown from a crew. It has a crew's
  sessions reach an app "through the connection the dashboard already holds to that
  crew, not through a new relay, port or credential". Both crew calls use that
  connection and the session that the hub holds. D4 asks whether they are "a new
  relay" in that decision's sense.
- The pane relay's capability and `instances.pane_relay`. Neither transfer needs
  the relay on, and neither goes through it. The relay's route classes change in
  one way, which is that they class the three new routes as §5 describes.
- Conductor remote dispatch: the fields that a `crew=` create may carry, the seed
  and `work_report`.
- Session transfer's routes and wire format.
- `file_send`, the outbox and its type rules.
- The sandbox. The design adds, hides and reveals no sandbox path.
- The signature rules and both upload ceilings.
- What a teammate, a caller through the Kiro relay or an app token may do.
- Incognito and Temporary chats. Neither transfer reads a transcript, so the
  2026-09-25 rule on export and transfer does not apply.

## Migration plan

| Phase | Scope | Exit criteria |
|---|---|---|
| 0 | A maintainer accepts this RFC, whole or by phase | A maintainer records D1 to D9, and the status on main is `accepted` |
| 1 | §2 | A test feeds a part of 64 MiB through a counting reader, and the bytes read never exceed the bytes written by more than two chunks. A request cut during a part leaves no file and no `.part`. A write, a close and a rename that each fail for lack of space answer 507 and leave nothing. The handler stores a raster whose bytes are another known raster type under the true extension. It refuses a wrong-signature part of 10 MiB after reading it to its end, and it refuses an oversized part as oversized. Every existing error-code test and every Knowledge upload test passes. The only test edits are the two moved tests and the two inventory entries that §2 names |
| 2a | §3.1 | A test puts a hub file at every path that a stub crew's rows name and seeds the path-probe cache with those paths. The crew window then makes only the requests on an allowlist. After a hover and a click on each row, no element in the window points at a hub file route or offers a file action. This holds for prose, images, media, tool rows, diffs and staged tiles |
| 2b | §3.2 to §3.4: `send_upload`, its two routes and Attach, in one pull request | Against the real crew handlers and middleware over real HTTP, on the oldest and the newest `aiohttp` that the project allows: a document, an image and a video each reach the crew's `/api/upload/file` with every byte unchanged, a Unicode name, a quoted name and a name with a literal percent sign arrive unchanged, and the path that the crew returns is the path in the sent message. The hub's data home holds no payload file and no temporary file. Against a stub crew: when the stub stops reading, the hub has read less than 16 MiB of a 256 MiB body from the browser. The hub refuses a teammate, a caller through the Kiro relay, an app token and a request with the relay marker, each with no crew call, and it refuses a `PUT` from a foreign Origin. It refuses a record read with a known id to the first four, to a relayed pane and to a pod app, and a foreign page cannot read the answer. A request that names another forward generation gets no crew call. A stub that answers 413 at the first chunk gives `refused` from the record read while the browser is still sending. Before the closing boundary a 307, a 200 and a 401 each give `refused`. After it a 401, a 500, a malformed 200, a dropped connection and a reply that is still arriving after 120 s each give `unknown`. Only `stored` attaches a file. The hub refuses a gzip reply to the credential exchange, the version read or the file request at its headers and never inflates it, with a cold credential and with a warm one. The hub does not parse a refusal body over 32 KiB. A forward replaced between the version read and the dial gets no file request, even on the same port. Two concurrent `PUT`s with one new id start one admission and make one `POST /api/upload/file`. A `PUT` with an id that the hub holds gets that record's outcome even when the hub would now refuse its name, its size or the forward. After a cancellation or an early reply no writer, client session or permit remains. A test asserts each crew call's constant target, and neither function's signature takes a path. The crew receives both relay headers and nothing from the browser. A crew whose version or relay protocol does not match gets no file request. No file request calls `refresh_token`. An upload that runs longer than the carrier's read-idle timeout completes. A pick, a paste and a drop each `PUT` to the crew's route and never post to the hub's own upload route. With the preview off the three tests of §3.4 pass unchanged. Screenshots show a file attached, a refusal, an unknown outcome and the sent row |
| 3 | §4: `read_peer_file`, its route and the Download button, in one pull request | Against the real crew handlers and middleware: the window saves a clean binary with the bytes that are on the crew's disk. The crew refuses a text file and a binary that its content scan flags, and the window shows each refusal. The window saves a JSON-lines file with a host sandbox diagnostic as the crew released it. Against a stub crew: the crew receives both relay headers. Whatever headers the stub sends, the response is an attachment with `application/octet-stream`, `nosniff`, `no-store` and `X-File-Size`, and with no `Set-Cookie`. The hub follows no redirect. A crew 403 gives `crew_file_refused`. A 200 without a length or with an encoding gives `crew_file_malformed_reply`. A 200 over 50 MiB gives `crew_file_too_large`. The hub answers each before any header of the file, and it never inflates a gzip body. A request that names another forward generation gets no crew call. A stub that declares N bytes and sends half ends as a failed fetch, and the window does not save a blob whose size differs from `X-File-Size`. No file request calls `refresh_token`. A crew whose version or relay protocol does not match gets no file request, and neither does a forward replaced after admission. The hub refuses a name with a separator, a dot segment, a control character or a bidirectional control character with no crew call. The hub refuses a teammate, a caller through the Kiro relay, an app token, a request with the relay marker and a `POST` from a foreign Origin, each with no crew call. A GET to the route moves nothing. The window draws no button in an Android in-app browser |

**Order.** Each phase is one pull request. Phases 1 and 2a need nothing before
them. Phases 2b and 3 each need 2a. A revert removes the dependent phases first. A
crew that does not have Phase 1 still accepts a file from Phase 2b. It buffers the
file as it does for its own dashboard, under its own ceiling.

**Preview.** Phase 1 has no flag, because it changes how the gateway writes an
accepted file and not which files it accepts. Phase 2a has no flag, because it is a
fix. Phases 2b and 3 are behind one Feature Preview that is off by default. The
dashboard and the hub routes both read it, as D6 asks. Each phase adds its routes
together with the code that calls them, so no route merges without a caller. With
the preview off, the two routes that move bytes refuse. The record read still
answers for a record that the hub holds. The window keeps today's notices and draws
no Download. Turning the preview off is the way to disable the feature without a
release.

**Version skew.** The window and both handlers use `versions_compatible`. Numbered
releases must match in major and minor. A build with no version number must match
exactly. A crew that reports no version fails. The handlers apply the rule to the
`/api/version` answer from the reserved forward. They require that answer to name
the `pane_relay_protocol` that the hub enforces, `PANE_RELAY_PROTOCOL`. A crew that
does not read the relay marker would answer as it answers its owner. The field says
that the crew supports the marker. It does not prove that a scan ran. The hub
refuses a crew that fails either check with `crew_file_unsupported` and makes no
file request. A pane mint is stricter, because it requires the hub's exact release
through `same_release`.

**Real-machine verification.** Each code pull request carries the section that
`docs/system-specs/common/testing-conventions.md` requires. Phase 1 needs one
machine. The run records the gateway's peak resident memory before and after the
change while a 400 MB `.zip` uploads with `dashboard.upload_max_mb` at 512, alone
and four at once. Phases 2 and 3 run two gateways with separate `KIROCREW_HOME`s on
one machine. The hub reaches the crew over `ssh` to loopback, so the machine needs
no ingress rule. Each run records the bytes moved, a SHA-256 at each end, the
seconds taken and the peak memory of both gateways. One run over `ssm` and one at
1 Mbit/s record the same figures, and whether the forward's health probe keeps
working during the transfer. Phase 3 saves a file in the desktop app and in a
mobile browser.

**Docs and strings.** Each pull request updates the owning spec that §1 names and
labels its routes in `dashboard/route_access.py`. Phases 2 and 3 update
`src/kiro_crew/docs/remote-crew.md`, class their routes for the pane relay as §5
describes, and add their strings to every catalog in the same commit. The nginx
example in `docs/guides/remote-and-mobile.md` lacks the `client_max_body_size` and
`proxy_request_buffering off` lines. Phase 1 adds them for the upload route, and
Phase 2b adds them for its route.

## Backward compatibility

- **Phase 1** accepts every file that main accepts and makes every refusal that
  main makes, at the same point. It adds one answer. Today the handler raises when
  a write, a close or a rename fails for lack of space, and Phase 1 answers 507
  instead. Like any answer sent while a browser is still uploading, the 507 can
  reach the browser as a dropped connection. A non-media part takes disk space
  while it arrives, where it took memory before. The help text of
  `dashboard.upload_max_mb` loses its "held in memory" sentence, and
  `config-baseline.json` is regenerated. A client outside this repository that
  posts to `/api/upload/file` keeps working.
- **Phases 2 and 3** add hub routes behind a preview that is off by default, and
  two carrier options that only their calls set. They change no crew route.
- No phase is irreversible. No phase adds a persisted format.

## Security considerations

**For the security review.** The accepted design would allow four things that main
refuses today. Opening this draft changes no behaviour.

1. With `instances.pane_relay` off, which is the default, the hub sends a request
   body to a crew's `/api/upload/file` and passes back a reply from the crew's
   `/api/outbox/{filename}`. With the relay on, main does both for a pane today.
2. A page on the hub's origin that has the owner's session can write a file into a
   crew's `uploads/` and save a file from the crew's outbox. Today only the crew's
   own page, in a pane, can do that.
3. The owner check admits those two requests, and no pane capability is involved.
   A browser transfer needs an owner credential and a permitted origin under the
   gateway's ordinary rules. The upload id grants no access.
4. An outbox file reaches the browser through the hub without the hub-side scan
   that a pane's text reply gets, as §4 describes.

The design refuses nothing that main allows. It stops one thing that main does,
which is the crew window reading files named by the crew from the hub's disk.

| Threat | Answer |
|---|---|
| A hostile crew answers with a redirect, an encoded or endless body, or a false length | The crew call rules of §3.3 apply. The hub follows no redirect and decodes nothing. It accepts a declared length of at most 50 MiB and detects a short body. Every stage has a deadline. The hub does not detect bytes sent past a declared length |
| The forward is rebuilt, or an agent edits the registry, between the click and the dial | The request names the forward generation that the window displayed, and admission refuses any other. Every later call must use the stamp reserved at admission. The audit names the target that the forward dials |
| A hostile crew returns bytes or text meant to act on the hub | The hub caps, shape-checks and redacts text. It never parses, renders or stores the bytes, and it writes every response header itself |
| A request string directs the hub's credential to a route that nobody listed | The crew calls have constant targets and take no path. A file name is one validated segment |
| A foreign page, a crew's own page in a pane, or a link in a message starts a transfer | Every request that moves bytes is a PUT or a POST, and the Origin check covers both |
| An agent moves a file off a machine | No tool exists, and no internal-secret path reaches the routes. A process that can mint an owner token on the hub holds the owner's authority over the hub's crews today |
| A hub agent renames two crews so that the owner attaches to the wrong one | The controls and the audit name the target that the forward dials, read from the tunnel manager, as well as the label |
| A caller who is not the owner transfers through a crew | `_guard` refuses the caller. The gateway refuses `/api/instances/` to teammates and to callers through the Kiro relay by prefix. The exit criteria hold a negative test for each |
| Many small transfers fill the outcome records | The hub holds 64 records of a few kilobytes at most. It never drops the record of a running transfer, and past 64 it refuses a new upload as busy |
| The holder of a relayed pane, or a pod app, asks for an upload's record with a known id | The record read is a listed denial for a pane, and a pod app's read honours the same list. The handlers refuse the relay marker |
| A file in a crew's outbox holds a credential | The download carries the relay marker, so the crew's content scan runs and refuses the file, as it does for a relayed pane. The hub refuses a crew that does not advertise the relay protocol. It cannot detect a crew that advertises the protocol falsely |

This RFC leaves three existing facts unchanged. An agent that runs as the same user
can write to `uploads/`, so an attachment can change after the gateway stores it,
on a hub or on a crew. A file that the owner downloads goes where the browser saves
it, and agents on that machine may be able to read it. A front or a browser between
the page and the hub may buffer what passes through it.

## Alternatives considered

- **Use the pane.** Main tells the person to do this today. The crew's own
  dashboard, framed in the Remote Crew pane, attaches and downloads. On a loopback
  hub the pane loads from the forward. On a hub reached over a tunnel the pane
  needs `instances.pane_relay` on and a crew on the hub's exact release. The relay
  RFC records one more limit. The relay cannot load a pane behind a front that
  authenticates every request by a browser cookie. This RFC adds something
  narrower, the file controls in the chat that the person is in. New chat on crew,
  a crew's session row and a crew address link all open that chat in the crew
  window. The controls work with the relay off. A maintainer who holds that
  attaching a file belongs to the full dashboard should decline Phases 2b and 3. D2
  and D8 allow that answer, and Phases 1 and 2a stand without the other two.
- **Open the same chat in the pane from the notice.** The two notices could carry
  the action that the window draws today on an action error, "Open {{name}}'s
  dashboard". The action would open this chat in the pane and keep the draft. It
  costs the least, needs no decision here and can merge first. It still moves the
  person out of the crew window, and away from loopback it needs the relay on.
- **Send the window's file through the pane relay.** The window would mint a pane
  capability and post to `/instance-pane/<capability>/api/upload/file`. Rejected. A
  write that the relay forwards needs a valid, bound capability and `Origin: null`.
  An ordinary POST from the hub's window carries the hub's origin, so it could use
  that route only if the relay's check were weakened. It would need the relay on.
  It would spend a bearer capability that reaches every route a pane can reach on
  one button.
- **Add the upload route to the proxy allowlist.** The request in issue 48965
  proposed an `api/upload/file` row in `_PROXY_ALLOWED_PREFIXES` with a streamed
  body and a cap of its own. In the proxy a row is a prefix and matches every
  method. An exact form therefore needs a match on `POST api/upload/file` with no
  query, a bounded stream, no new credential on a refusal, and the JSON reply check
  that the proxy has today. That design is smaller than this one. It leaves the
  multipart fields and the file count to the crew. It cannot recover a lost
  receipt, so where this design reads the record, the window would say "unknown,
  not attached". A maintainer who prefers it can take it for Phase 2b. This RFC
  adds two things to it, the body that the hub builds and the outcome record. The
  earlier RFC rejected forwarding through the proxy because it "inherits the
  in-memory ceiling, widens the browser-facing proxied surface, and the peer's
  upload directory is not session-scoped". Streaming the body removes the first
  reason. The last reason is unchanged here, as it is for every local attachment,
  because a path reaches a chat only in the message that names it.
- **Pass the browser's multipart body through unparsed.** The pane relay does this
  for a pane, whose page is the crew's own. This design does not do it for the
  window, because the hub would forward a boundary, fields and a file count that it
  never inspected. A body that the hub builds from one file and one validated name
  is smaller and holds only what the hub put there.
- **Stage partial uploads in `import-staging`.** That is the hidden directory where
  the dashboard import writes its temporary files. Partial uploads would move into
  `uploads/` when complete. Not proposed here, because it widens the purpose of
  that directory and moves the place where media parts are staged today. It is the
  better location if a cleanup of orphaned partial files is ever wanted, because
  the existing hourly cleanup covers that directory.
- **Ask first, then send.** A first request would issue an id before the bytes.
  Rejected. The record read delivers a refusal that the browser missed, so the
  extra request would only save bytes that a closed connection stops anyway.
- **Send both requests as the owner, without the relay marker.** The chat proxy
  sends its requests that way. Not proposed. The crew would then pass an outbox
  file unscanned, which it refuses to a relayed pane. A maintainer can grant the
  owner's view later. Withdrawing it after release would be harder.
- **A cookie-authenticated GET for downloads.** Rejected. The Origin check does
  not cover GET, so a page or a link could start a transfer.
- **Stage on the hub, then forward.** The earlier RFC proposed this. Rejected. It
  doubles the disk used on the machine that has less of it, and it gives the hub a
  copy to keep, name and expire.
- **A tar with a manifest, an inbox and an outbox per chat, and small results that
  arrive without a request.** The earlier RFC proposed this too. Rejected. Content
  that an agent wrote would arrive on the hub without a person acting, and
  `file_send` marks a file as meant for the person today.
- **`rsync` or `scp` over the crew's SSH host.** Rejected. Only the `ssh` method
  has that channel. It needs binaries on both machines. It delivers files without
  passing the crew's own checks and audit.
- **An object-store provider.** This is question 3 of the tracking issue. It stays
  out of core and out of this RFC. Core holds no object-store SDK, and a provider
  adds a credential and an egress path. If a measured need appears, it belongs in
  an app with its own RFC.
- **Shared read-only snapshots.** The tracking issue raised them. Dropped. A file
  that is on a crew has a path there and needs no second transfer. Read-only access
  for an agent of the same user exists only as a sandbox rule, and §7 adds none.
- **An agent tool that sends files to a crew.** Rejected. It would let an agent
  move a file between machines, and it would need a governance scope that does not
  exist.

## Later, not part of this decision

The phases above leave out the items below, so that a maintainer can rule on each
phase alone. This document designs none of them, and accepting it accepts none of
them.

- **Files over 512 MiB.** After Phase 1 the ceiling no longer bounds memory, so a
  maintainer can reconsider `UPLOAD_MAX_MB_MAX`. Raising it changes the test
  `test_video_ceiling_stays_above_the_document_cap`. It changes what the Files
  panel and Knowledge routes accept unless each is clamped. It needs a free-disk
  refusal. It is therefore its own decision. A resumable upload is worth proposing
  only if measurement shows that one request is not enough.
- **Folders.** One request carries one file. The upload routes take any file type
  since pull request 53045, so a folder's contents are no longer the obstacle.
  Sending a tree still needs rules for names and for a tree that arrives in part.
  That is its own decision.
- **A no-progress deadline on the local upload route.** When a sender disappears,
  the handler waits until the connection ends. Session transfer bounds that wait at
  30 s in `_stalling_chunks`. The upload route has no such rule, and adding one
  would fail uploads that pause today.
- **Download by path.** The crew's `GET /api/file-download` returns raw bytes with
  no content scan, and the pane relay denies it to a pane for that reason. Whether
  the owner check changes that answer is its own ruling. A file over the outbox's
  50 MiB ceiling waits on it.
- **A cleanup of orphaned partial files.** It depends on the answer to the
  retention question of issue 6049.

## Not verified

- Peak memory of a buffered upload. The figures in Problems come from reading the
  code, and Phase 1's real-machine run measures them.
- Throughput of an `ssh` forward and an `ssm` forward. A transfer on a slow link
  shares the connection with the forward's health probe and might delay it. The
  real-machine runs record both. If the transfer delays the probe, a transfer that
  moved bytes within the probe interval should count as proof that the forward is
  alive.
- That the crew window reads a path or an image in a crew's row from the hub's
  disk. The components were read, and nobody ran the window.
- That the desktop app and a mobile browser over a tunnel save a download from the
  hub's origin. Phase 3's run checks both.
- How the HTTP client reports a crew that answers before the request body ends.
  Phase 2b's criteria run this over real HTTP on both ends of the allowed version
  range.
- That an upload and an outbox download succeed when they carry the relay marker.
  The relay's route classes name both routes for a pane, and nobody ran either.
- How the HTTP client's timers and cancellation behave around a long streamed
  body. Two releases of the client were read, and neither was run. Phase 2b's
  criteria cover both.

## Decisions

Proposed 2026-12-08, revised 2026-12-17. No maintainer has accepted it. A
maintainer who accepts this document, whole or by phase, records the answers here
with a name, the date and a link to the comment. The same change moves the status
to `accepted`.

| # | Ask | Question | Proposed | Decision |
|---|---|---|---|---|
| D1 | Rollout | May Phase 1 be built alone, with both ceilings unchanged, parts published as today and no cleanup of partial files? | Yes. It needs none of D2 to D9. | |
| D2 | Scope | Is a transfer that the owner starts in a crew chat outside the non-goals of `rfc-conductor-remote-dispatch.md`, as a relayed pane's attach and download are today? | Yes. Those rules bind dispatched workers, and this design adds no agent path. If the answer is no, Phase 1 and the fix of §3.1 still stand. | |
| D3 | Ownership | Does the crew keep every stored upload under its existing rules, the hub keep only outcome records for two minutes, and the browser keep what it downloads? | Yes. | |
| D4 | Ownership | Do the two crew calls and the hub routes belong to the Instances module, as functions with fixed targets that call `proxy_request`, with no dependency on pull requests 12821, 19440 or 19859? | Yes. This grants no generic proxy and sets no precedent for pull request 12821. It is not a new relay in the sense of the 2026-11-24 decision, because it uses the connection, the session and the carrier that the hub has today. | |
| D5 | Trust | In Phase 3, may the owner save, through the hub, a named file from a crew's outbox as the crew releases it to a request with the relay marker, with the crew's content scan and without the hub-side scan that a pane's text reply gets? | Yes. One fixed route that scans for itself needs no second scan, and the hub does not read the bytes. This RFC does not ask for the owner's unscanned view. | |
| D6 | Rollout | Are Attach and Download behind one Feature Preview that is off by default and that the dashboard and the hub routes both read, with `_guard` as the authorization? | Yes. The existing Chat on a crew preview controls a menu entry and the sidebar's crew groups, and no Instances route checks it. `instances.pane_relay` governs the framed dashboard. A maintainer who wants one switch can make the transfers require both. | |
| D7 | Failure | Is §6 the contract for an upload? The hub never forwards an id that it holds a second time. The hub never retries after a byte has moved. After the closing boundary only a written body and a valid 200 give `stored`, and anything else gives `unknown`. | Yes. | |
| D8 | Rollout | Which of Phases 2a, 2b and 3 may be built? Each is its own pull request and its own answer. Each adds its routes together with their caller. Phases 2b and 3 each need 2a. Who builds them? | All three, 2a first. The author builds them, and a maintainer may give any phase to someone else. | |
| D9 | Scope | Is an object-store provider, question 3 of the tracking issue, out of core and out of this RFC, with larger files, folders and download by path left on that issue? | Yes. | |
