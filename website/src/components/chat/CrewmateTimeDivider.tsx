/**
 * The time line in a Bot's chat. The chat draws no time under each message;
 * instead a centred time sits between two messages when the later one comes
 * a while after the one above it (or on another day), so a run of quick
 * replies shows its time once.
 *
 * Settings -> Chat -> Show Timestamps still decides: off, no line is drawn.
 */
import { Fragment, type ReactNode } from 'react'
import { useChatSetting } from '../../hooks/useChatSetting'
import type { ChatMessage } from '../../types'
import type { MessageRenderContext } from '../../app-sdk/messageRenderers'
import { fmtMessageTime, fmtMessageTimeFull } from '../../pages/chat/messageTime'
import { isCrewmateSpeech } from './crewmateBubbles'

/** Two messages closer than this share the time line drawn above the first. */
export const TIME_BREAK_MS = 5 * 60 * 1000

function msOf(ts: unknown): number | null {
  if (typeof ts !== 'string' && typeof ts !== 'number') return null
  const ms = new Date(ts).getTime()
  return Number.isFinite(ms) ? ms : null
}

function sameDay(a: number, b: number): boolean {
  const x = new Date(a)
  const y = new Date(b)
  return x.getFullYear() === y.getFullYear() && x.getMonth() === y.getMonth() && x.getDate() === y.getDate()
}

/** The rows `withTimeBreak` is called for: the user's messages and the Bot's
 *  speech. Any other row in the chat (an error, the stop card, the browser
 *  card) never draws a time line, so it must not hold one back either. */
function canOpenTimeGroup(m: ChatMessage | undefined): boolean {
  return !!m && (m.role === 'user' || isCrewmateSpeech(m))
}

/** Whether the row at `index` opens a new time group: it has a time, and the
 *  nearest earlier timed message is missing, on another day, or at least
 *  `TIME_BREAK_MS` before it. Only a row that can open a group counts when
 *  looking back. */
export function opensTimeGroup(messages: readonly ChatMessage[], index: number): boolean {
  const at = msOf(messages[index]?.ts)
  if (at === null) return false
  for (let i = index - 1; i >= 0; i--) {
    if (!canOpenTimeGroup(messages[i])) continue
    const before = msOf(messages[i]?.ts)
    if (before === null) continue
    return at - before >= TIME_BREAK_MS || !sameDay(at, before)
  }
  return true
}

export default function CrewmateTimeDivider({ ts }: { ts: string }) {
  const showTimestamps = useChatSetting('showTimestamps')
  if (!showTimestamps) return null
  const full = fmtMessageTimeFull(ts)
  return (
    <div
      role="separator"
      aria-label={full}
      title={full}
      data-testid="crewmate-time-divider"
      className="pt-3 pb-1 text-center text-[11.5px] leading-4 text-muted tabular-nums select-none"
    >
      {fmtMessageTime(ts)}
    </div>
  )
}

/** `node` with the time line above it when its row opens a time group. The
 *  line is its own plain row (the message row's side padding), keyed apart
 *  from it. Not `ctx.row`: that row carries the message's jump ring,
 *  `data-jump-target` and quote-mark ref, so a jump would light up and scroll
 *  to the line instead of the message. The text is centred, so the row needs
 *  no content-width cap to sit where the message column's centre is. */
export function withTimeBreak(m: ChatMessage, ctx: MessageRenderContext, node: ReactNode): ReactNode {
  if (node == null || !m.ts || !opensTimeGroup(ctx.messages, ctx.index)) return node
  return (
    <Fragment key={ctx.key}>
      <div key={`${ctx.key}:time`} className="px-4 w-full">
        <CrewmateTimeDivider ts={m.ts} />
      </div>
      {node}
    </Fragment>
  )
}
