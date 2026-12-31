/**
 * The transcript scroller's box, empty, for a chat that has no transcript yet.
 *
 * A new chat shows the welcome hero (`key="welcome-hero"` in
 * `page/ChatTranscriptView.tsx`) INSTEAD of `TranscriptScrollShell`, so before
 * this the empty chat had no `.chat-container` at all and a theme pack's
 * scene art (the stable theming hook, website/docs/theming-contract.md) was
 * missing there while its `.input-area` frame still drew: half a theme.
 *
 * This element carries the same class over the same box the scroller fills,
 * so a pack's existing `.chat-container` rules paint the empty chat exactly as
 * they paint a chat with messages, and the art does not move when the first
 * message swaps the hero for the transcript. A pack that wants the empty chat
 * to differ chains the second class (`.chat-container.chat-welcome`).
 *
 * Geometry is the scroller's, and only the box: it fills the chat viewport
 * (the scroller's `flex: 1` column runs the viewport's full height, under the
 * floating dock) and keeps the box-shaping tokens that move where a background
 * lands: the reserved scrollbar gutter, the overflow axes and the dock
 * clearance padding. It is decoration: hidden from assistive tech, never a
 * tab stop, never a hit target, and painted under the hero by tree order
 * (both sit in the viewport's positioned layer; the hero is `isolate`).
 */
import type React from 'react'

/** The second class a pack can chain to style only the empty chat. */
export const WELCOME_BACKDROP_CLASS = 'chat-welcome'

/** Marks the backdrop for the dock, which takes its gutter from it while no
 *  transcript scroller exists (composerDockMetrics). */
export const TRANSCRIPT_BACKDROP_ATTR = 'data-transcript-backdrop'

export default function TranscriptBackdrop({ paddingBottom }: {
  /** The host's dock clearance, the same value it passes the scroller. */
  paddingBottom: number
}) {
  return (
    <div
      aria-hidden="true"
      data-testid="transcript-backdrop"
      {...{ [TRANSCRIPT_BACKDROP_ATTR]: '' }}
      // stable theming hook 'chat-container' — see website/docs/theming-contract.md
      className={`chat-container ${WELCOME_BACKDROP_CLASS}`}
      style={{
        position: 'absolute',
        inset: 0,
        // The scroller's box tokens (TranscriptScrollShell). Nothing here
        // scrolls, but `scrollbarGutter: 'stable'` only reserves the gutter on
        // a scroll container, and the gutter is what offsets a centred
        // background by half its width: drop either and the art shifts 3px
        // when the first message lands.
        overflowY: 'auto',
        overflowX: 'hidden',
        scrollbarGutter: 'stable',
        paddingBottom,
        pointerEvents: 'none',
      } as React.CSSProperties}
    />
  )
}
