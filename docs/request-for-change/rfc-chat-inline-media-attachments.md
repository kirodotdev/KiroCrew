---
title: A video or audio file attached to a chat message plays in the message
summary: "Lands with its code in the same PR: `SentAttachment` in `ChatPageMessageContent.tsx` draws the `LocalMedia` player of `ImgWithFallback.tsx` for a sent video or audio attachment and falls back to `FileAttachmentCard`. Measured at `c6341aa708`. Answers [#54971](https://github.com/kirodotdev/KiroCrew/issues/54971)."
status: draft
author: buluoray
created: 2026-12-17
last-audited: 2026-12-17
audited-at: c6341aa708
doc-pr: null
implementation-prs: []
tracking-issues: [54971]
supersedes: []
superseded-by: []
---

# RFC: A video or audio file attached to a chat message plays in the message

Status: draft. The code ships in the same PR as this document. Measured at main
`c6341aa708`.

## Summary

A sent attachment whose extension is a media kind (`mediaKindOf` in
`website/src/utils/mediaExts.ts`) first draws a press-to-play card: the attachment
card's face (type glyph, name, type) and a play button, in the box the player will
take. No `<video>` or `<audio>` element exists until the card is pressed. Pressing it
mounts the compact `LocalMedia` player that a `![clip](demo.mp4)` reference already
gets, in that box, and starts playback. When the browser cannot play the file, the
player's `error` event puts today's card back. Nothing new is built on the server.
One string is added: the card's accessible name, `pages.chatPage.play_attachment`,
"Play {{name}}".

Press-to-load, not a mounted player: every mounted `<video>` holds a decoded frame,
and twenty of them took the first scroll from 789 MB to 1640 MB (see Cost).

## Motivation

### Current state

- `website/src/pages/chat/ChatPageMessageContent.tsx` draws every non-image
  attachment of a user message as `FileAttachmentCard`: a type glyph, the name and the
  type. A recording someone sends shows as `MOV`, and watching it takes a click into
  the file viewer.
- `website/src/components/markdown/ImgWithFallback.tsx` already has `LocalMedia`
  (added for markdown references, #25158): `<video controls preload="metadata">` or
  `<audio controls preload="metadata">`, the transcript image caps (240x180 in a user
  bubble, aligned to the end edge with `ms-auto`), and a reserved box from the size
  learned on the first load.
- `GET /api/file-stream` (`src/kiro_crew/dashboard/file_api/transfer.py`,
  `api_file_stream`) serves the bytes: owner-only
  (`require_owner_dashboard_request`), the shared path gate (`_open_checked_file`),
  a Content-Type sniffed from the first 16 bytes (`_sniff_media_type` in
  `src/kiro_crew/dashboard/file_api/uploads.py`, table `_MEDIA_MAGIC` in
  `dashboard/handlers/files.py`), and Range with 206 responses. A `.mov` starts with `ftyp`, so it is served as `video/mp4`.

### Problem

The one surface where people send their own recordings is the one surface that
never plays them.

## Goals

- A sent video plays in the message; a sent audio file plays in the message.
- No playback, fetch or decode before a press.
- Peak memory on a first scroll through twenty media messages no more than main
  plus 100 MB.
- A file the browser cannot play still shows today's card.
- Phone and desktop, dark and light.

## Non-goals

- A Download control under a player. The card it falls back to opens the file viewer,
  which has Download.
- Changing what the composer sends (`[attached_file N] <path>`); this is render-only,
  so history already on disk plays too.
- Transcoding HEVC or other codecs the browser lacks.
- Assistant-sent files (`/api/outbox`), which already have their own player.

## Design

`SentAttachment` in `ChatPageMessageContent.tsx` replaces `FileAttachmentCard` in both
card rows (per segment and once per message):

| Attachment | Drawn as |
|---|---|
| `mediaKindOf(path)` is `video` or `audio`, not pressed | `MediaPressCard`: a `<button>` with `FileTileFace` and a play glyph |
| the card is pressed | `LocalMedia` (compact, `autoPlay`), `src` from `localMediaUrl(path, null)`, in the card's box |
| the player fires `error` | `FileAttachmentCard`, as today |
| any other file | `FileAttachmentCard`, as today |

The video card is 240x135 (16:9 at the sent-image width), or the clip's learned size
when this page has played it before. It is one card: the play button centred on its
own plain surface, never on a frame, and the name and type as one line along the
bottom in the attachment card's padding and fonts. The name truncates and never
wraps. A card under 112 px tall or wide has no room for that line and draws one row instead:
a play tile, the name and the type, 240 px wide whatever the clip's size, so the name shows. The audio card is that one row, 240x54, and the
compact `<audio>` is given the same height.
`LocalMedia` gains two props: `autoPlay`, since the press is the person's own gesture
(the player also takes the button's focus and calls `play()`),
and `heldBox`, the box the card was drawn in. The player holds that box, black like a
player, until the clip's metadata arrives, then takes the clip's own box, so the
picture fills the frame edge to edge. A clip whose size this page already knows draws
its card at that size and does not move; a first-seen clip that is not 16:9 changes
height once when it loads. A file that fails swaps in today's narrower card, and when
the focus was in the player it moves to that card. The card and the player are capped
at the pane's width with the clip's aspect kept, so a pane under 240 px gets a smaller
card whose play button shrinks, then hides (the whole card is still the button).
The player sets `playsInline`, so an iPhone plays it in the message, not fullscreen.
A peer's row in the crew window names a file on the peer's machine, which this
dashboard cannot stream, so it keeps today's file card (`remoteFiles`).

For a video or audio file, the press now plays it instead of opening the file viewer, so
the viewer (and its Download) is reached only from a file that fails. A surface with
no file viewer, which drew an inert card, now draws the press card too.

The browser's own controls show while the clip is paused, on hover, and on a tap on
touch screens, so a phone can pause and seek.

`LocalMedia` and `localMediaUrl` are exported from `ImgWithFallback.tsx`.
The pressed and failed states are kept per path, so a slot that is handed another file starts fresh. No
image-version parameter is passed: a chat upload's name is UUID-prefixed and never
rewritten. An `[attached_file N]` that names a file elsewhere on disk and is rewritten
in place can play cached bytes until the page reloads, as today's file card has no
version either.

### Leaving and stacking

The player is part of the message, like a sent image; there is nothing to close.
Pause, seek and fullscreen (Esc leaves it) are the browser's own controls. Only
pressed attachments have a player, one each. A row the transcript unmounts as its
window moves loses its player and comes back as the card, which releases the memory
of a clip that scrolled far off screen.

### Browsers

| Browser | `.mov` / `.mp4` H.264 | HEVC | `.webm` |
|---|---|---|---|
| Safari macOS / iOS | plays | plays | plays (16+) |
| Chrome / Edge / desktop app, macOS and Windows | plays | plays with hardware decode | plays |
| Chrome on Linux | plays | usually `error` -> card | plays |
| Firefox | plays | usually `error` -> card | plays |

A `.mov` whose first atom is not `ftyp` is refused `not_media` by the stream route;
the player errors and the card comes back.

## Cost (measured)

Headless Chromium (Playwright), dev build, loopback, viewport 1100x900, the real
`VirtualTranscript` with twenty messages, each with one sent file. The video is a real
macOS screen recording (H.264 Main, 4096x1516, `moov` at the end), looped to 26.7 MB;
the audio is a 4-minute `.m4a`. Each run opens the transcript at the bottom, scrolls
to the top, and reads browser RSS (all processes) on opening, at the peak, and 20 s
later. Three runs per row; ranges are across runs.

Audio first, because it decides whether an `<audio>` may stay mounted:

| 20 audio messages | open | peak | settled +20 s |
|---|---|---|---|
| main (cards) | 777-778 MB | 788-790 MB | 749-760 MB |
| `<audio>` mounted for each (previous head `0632e7c`) | 829-841 MB | 840-851 MB | 810-820 MB |
| this PR (press cards) | 766-773 MB | 776-783 MB | 754-760 MB |

A mounted `<audio>` costs about 2.9 MB idle (57 MB over twenty), above the 2 MB at
which keeping it mounted was acceptable, so audio uses the press card too.

| 20 video messages | open | peak | settled +20 s | `<video>` elements |
|---|---|---|---|---|
| main (cards) | 774-777 MB | 785-789 MB | 744-763 MB | 0 |
| `<video>` mounted for each (previous head `0632e7c`) | ~1094 MB | ~1640 MB | 1280-1430 MB | up to 20 |
| this PR (press cards) | 776-778 MB | 784-786 MB | 749-760 MB | 0 |
| this PR, one video pressed and playing | 772-779 MB | 1127-1137 MB | 1077-1093 MB | 1 |

This PR's peak is within 2 MB of main's. A pressed, playing 4096x1516 clip costs about
350 MB in Chromium while its row is mounted; a 1080p clip costs much less. Before a
press no media request is made.

On the previous head each newly decoded player cost about 70 MB for a few seconds,
then about 25 MB idle. Three ways to keep mounted players were tried and dropped: a
queue of two concurrent loads, removing `src` on unmount, and mounting only near the
screen with release. None lowered the peak.

## Backward compatibility

Render-only. Old messages with media attachments play from now on. Nothing is removed:
a non-media file and a media file that fails both draw today's card.

## Security considerations

No new route. The player loads `/api/file-stream`, the same owner-only, path-gated,
content-sniffed route the file viewer and markdown references already use, and asks
for the path the message names, as a sent image already does with `/api/file-raw`.
On a surface that draws rows from elsewhere (another gateway's rows in the crew
window, a viewer who is not the owner) the request is a 404 or 403 and the card comes
back; this is the same request a sent image in that row already makes.

## Alternatives considered

- **A mounted player for each attachment (`preload="metadata"`).** Shows the first
  frame and length without a press, but cost 1640 MB peak against main's 789 MB on
  twenty videos. Replaced by press-to-load.
- **A server-made thumbnail on the card.** Would show a frame without a player, but
  needs ffmpeg on the gateway. Not added; the card shows the file's name and type.
- **A new player component.** Would drift from the markdown player in size, caps and
  failure handling. Reuse keeps one player in the chat.
- **Treat `videoWidth === 0` as a failure.** Would catch an HEVC file that plays sound
  over an empty black picture, but a sound-only `.mp4` also reports 0 and must keep playing
  (`website/src/test/MarkdownRenderer.mediaReference.test.tsx`).

## Open questions

- Should a very wide recording get a taller box? A 4096x1516 recording shrinks the
  box from the 240x135 card to 240x89 when it loads, and the native controls cover the picture
  while paused.
