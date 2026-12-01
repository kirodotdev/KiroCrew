/**
 * One session tab's status indicator.
 *
 * A tab has always shown a single coloured dot for its status, with the state
 * carried only in the dot's colour (and the tab's accessible name). When the
 * state is one that needs a SPECIFIC human action — an owed approval or an
 * unanswered question — colour alone makes "it wants me to allow something" and
 * "it asked me a question" two shades of one dot. This draws the same glyph the
 * session list draws for those states instead (`attentionGlyph`), so the two
 * surfaces identify a waiting session the same way. Every other status — work in
 * flight, an unread result, idle — keeps the plain dot it always had.
 *
 * Both tab strips (`SessionTabStrip`, `EmbedTabStrip`) and their all-tabs menu
 * render through here, so one tab can never show two different marks for one
 * state on two surfaces. `sessionTabs.ts` stays DOM-free; this tsx is where the
 * status becomes a glyph.
 */
import type { ReactNode } from 'react'
import { TAB_STATUS_COLOR, tabStatusPulses, type TabStatus } from './sessionTabs'
import { attentionGlyph, type AttentionKind } from './attentionIcon'

/**
 * The attention kind a tab status maps to, or null for a status that is not a
 * specific owed action (running / unread / idle keep the dot).
 */
export function tabAttentionKind(status: TabStatus): AttentionKind | null {
  if (status === 'permission') return 'approval'
  if (status === 'question') return 'question'
  return null
}

/**
 * The mark drawn inside a tab's status slot: the shared attention glyph when the
 * tab is waiting on the person, else the status dot. Aria-hidden — the tab's own
 * accessible name states the status word — so a colour-blind or screen-reader
 * user still gets the state from the glyph shape and the name, not the colour.
 * The glyph only replaces the dot's shape: whichever mark is drawn pulses for
 * exactly the states `tabStatusPulses` marks, so an owed approval keeps the
 * pulse it had as a dot.
 */
export function sessionTabStatusMark(status: TabStatus, px = 12): ReactNode {
  const kind = tabAttentionKind(status)
  const pulse = tabStatusPulses(status) ? 'animate-pulse' : ''
  if (kind) {
    return (
      <span aria-hidden="true" className={`inline-flex shrink-0 ${pulse}`}>
        {attentionGlyph(kind, px)}
      </span>
    )
  }
  return (
    <span
      aria-hidden="true"
      className={`block shrink-0 w-1.5 h-1.5 rounded-full ${pulse}`}
      style={{ background: TAB_STATUS_COLOR[status] }}
    />
  )
}
