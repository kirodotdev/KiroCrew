/**
 * CrewmateLiveActivity — what a crewmate's chat shows while its turn runs: a
 * typing bubble (three bouncing dots in the crewmate's own gray bubble) with
 * ONE status line under it naming what the crewmate is doing right now
 * (#18238, #19997).
 *
 * It is the crewmate chat's whole working indicator; the pane does not mount
 * the chat page's `ChatFooter` (the ghost-pose carousel) beside it, or two
 * things would move at once. The bubble reads as a reply being typed, the way
 * iMessage draws it: same fill, corners and measure as the crewmate's message
 * bubbles (`.message-bubble.crewmate-bubble`, so a theme that restyles those
 * restyles this one), in the text column where the reply will land.
 *
 * It sits in the footer column, not in the transcript. That placement is the
 * point: a transcript row mounting and unmounting on every tool step hopped
 * the indicator up and down by a row each time. The caption's first row is
 * fixed-height and mounted for the WHOLE live turn, its text swapping in
 * place, so a step changing moves nothing. The bubble folds away (height, not
 * unmount) while the reply's text is actively arriving — that streaming
 * bubble already carries the caret, and dots under it read as a second reply
 * coming — and while the caption says `stopping` or `compacting`, when no
 * reply is being typed at all; in those two phases the caption pulses (with
 * the footer's hourglass for compacting) so the chat still visibly works. The
 * same quiet rule `ChatFooter` uses (`useStreamIdle`) brings the dots back
 * when the model pauses mid-stream.
 *
 * The caption is the DM header pill's own reading (`useSlotActivity` →
 * `resolvePillActivity`, over the slot's live status record and the shared
 * `toolStatusLabel`), so the chat and the header name one moment the same way.
 * `stopping` and `compacting` are spelled here too — the footer that used to
 * say them is not mounted in a crewmate chat.
 *
 * Thinking is a Bot turn's longest phase, so it does not stay a bare word:
 * the thinking line adds how long it has lasted, after its first second, and
 * the newest paragraph of the reasoning as soon as any arrives (`thought`,
 * from the live `thinking` rows this chat does not draw, and only where the
 * main chat shows reasoning inline: the host leaves `thought` empty otherwise).
 * After a tool step the step's own text stays where it was, marked done, and
 * the thinking line opens a second row under it, so the reader sees what the
 * crewmate last said it was doing and what it is thinking about now. That row
 * folds by height, like the bubble, and takes no room while it is empty.
 */
import { useTranslation } from 'react-i18next'
import { motion, useReducedMotion } from 'framer-motion'
import { Check, Hourglass } from 'lucide-react'
import { PILL_ACTIVITY_KEY, type PillActivity, type PillActivityKind } from '../../pages/members/pillActivity'
import { useStreamIdle } from '../../pages/chat/ChatFooter'
import { useSecondClock } from '../../hooks/useSecondClock'
import { fmtElapsed } from '../../i18n/format'
import { useHeldActivity } from './useHeldActivity'
import TypingDots from './TypingDots'
import { crewmateBubbleClass } from './crewmateBubbles'

/** How long the thinking has lasted, its own leaf so only it repaints each
 *  second. Nothing under a second: the line has only just said Thinking. */
function ThinkingElapsed({ since }: { since: number }) {
  const secs = useSecondClock(now => Math.max(0, Math.floor((now - since) / 1000)))
  if (secs < 1) return null
  return (
    <span className="shrink-0 ml-1 tabular-nums" data-testid="crewmate-thinking-elapsed">
      {fmtElapsed(secs * 1000, { wholeSeconds: true })}
    </span>
  )
}

const rowClass = 'flex items-center h-5 min-w-0 w-full'

export default function CrewmateLiveActivity({
  activity: live,
  thought = '',
  streamingText = false,
  streamTick = 0,
}: {
  activity: PillActivity
  /** What the crewmate is thinking about now, one line (`thoughtLine`); '' when
   *  it has not reasoned since its last step. */
  thought?: string
  /** The newest row is the reply's text and the slot says it is streaming. */
  streamingText?: boolean
  /** Grows with each streamed chunk; stalling for `STREAM_IDLE_MS` means quiet. */
  streamTick?: number
}) {
  // Each step holds a moment so fast tool calls stay readable (useHeldActivity).
  const { shown: activity, preamble, thinkingSince } = useHeldActivity(live)
  const { t } = useTranslation()
  const reduce = useReducedMotion()
  const streamQuiet = useStreamIdle(streamTick, streamingText)
  // No reply is being typed while the user's own Stop is landing or the
  // context is being compacted: bouncing dots under "Stopping…" would say the
  // opposite of the caption, so the bubble folds for those two phases too.
  const idlePhase = activity.kind === 'stopping' || activity.kind === 'compacting'
  const dotsShown = (!streamingText || streamQuiet) && !idlePhase
  const label = activity.fullText ?? activity.text ?? t(PILL_ACTIVITY_KEY[activity.kind as Exclude<PillActivityKind, 'tool' | 'thinking'>])
  // Keyed by the text so a new step fades in over the old text's place; the
  // old span simply leaves — no exit animation, nothing to shift. With the dots
  // folded, the caption is the only sign of work, so in those two phases it
  // carries the motion itself: the same pulse (and hourglass for compacting)
  // the chat page's footer gives them.
  const step = (
    <motion.span
      key={label}
      className={`${activity.kind === 'thinking' ? 'shrink-0' : 'min-w-0 truncate'} leading-5${idlePhase ? ' animate-pulse' : ''}`}
      initial={reduce ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={{ duration: 0.25 }}
    >
      {activity.kind === 'compacting' && <Hourglass className="lucide-inline" aria-hidden="true" />}
      {activity.kind === 'compacting' ? ' ' : ''}{label}
    </motion.span>
  )
  // Thinking… 12s · <newest paragraph>. The count and the thought change while
  // the line stands, so they are not announced (the live region says Thinking
  // once, when it starts); the thought's full text is its tooltip.
  const thinkingLine = activity.kind === 'thinking' && (
    <>
      {step}
      <span aria-live="off" className="flex items-center min-w-0">
        {thinkingSince !== null && <ThinkingElapsed since={thinkingSince} />}
        {thought && (
          <span className="ml-1 min-w-0 truncate leading-5" title={thought} data-testid="crewmate-thought">
            {'· '}{thought}
          </span>
        )}
      </span>
    </>
  )
  // The step the crewmate last named, kept in its own place and marked done
  // while it thinks about what came back, with the thinking line on a second
  // row under it. Same key as when it was the live step, so it neither fades in
  // again nor is announced again.
  // Dimmed through motion, not a class: the span keeps the inline opacity its
  // fade-in left, which would outrank an opacity utility.
  const lastStep = preamble && (
    <motion.span
      key={preamble.fullText ?? preamble.text}
      className="min-w-0 truncate leading-5"
      animate={{ opacity: 0.7 }}
      transition={{ duration: reduce ? 0 : 0.25 }}
      data-testid="crewmate-last-step"
    >
      <Check className="lucide-inline" aria-hidden="true" />{' '}{preamble.fullText ?? preamble.text}
    </motion.span>
  )
  // `preamble` is set only while the line says Thinking, so a done step on the
  // first row always has a thinking line to put under it.
  const secondRow = !!lastStep
  return (
    <div
      data-testid="crewmate-live-activity"
      data-activity={activity.kind}
      className="px-4 mx-auto w-full py-1 mt-3"
      style={{ maxWidth: 'var(--mc-content-width, 900px)' }}
    >
      {/* The bubble's PARENT carries the fill token (`:has(>.message-bubble.crewmate-bubble)`
          in index.css), the same way a message row does. */}
      <motion.div
        className="flex flex-col items-start gap-1"
        initial={reduce ? false : { opacity: 0, y: 4 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.2 }}
      >
        {/* Folds by height so the caption under it slides, never jumps; stays
            mounted so the dots' animation phase and the row's identity survive
            a pause in the stream. Decorative: the caption is the live region. */}
        <motion.div
          data-testid="crewmate-typing-bubble"
          data-shown={dotsShown ? 'true' : 'false'}
          className="overflow-hidden"
          aria-hidden="true"
          initial={false}
          animate={{ height: dotsShown ? 'auto' : 0, opacity: dotsShown ? 1 : 0 }}
          transition={{ duration: reduce ? 0 : 0.2 }}
        >
          {/* Exactly one one-line reply tall, by construction rather than by a
              number: the same bubble classes and font scope a crewmate message
              gets (`AssistantMessage`'s hook classes + `crewmateBubbleClass`,
              imported, not copied) around the same
              tree the markdown renders — `.group` > an unclassed wrapper > the
              paragraph (`my-1`, line-height from message-font-size.css). The
              wrapper is load-bearing: the bubble zeroes `.group`'s first/last
              child margins, which is the wrapper, so the paragraph keeps its
              `my-1`, as a real reply's does. One invisible zero-width character
              gives the paragraph its line; the dots sit on that line. */}
          {/* 'message-bubble' is a stable theming hook — see website/docs/theming-contract.md */}
          <div
            className={`message-bubble mc-message-font-scope msg-content leading-relaxed ${crewmateBubbleClass('single')}`}
            style={{ fontSize: 'var(--mc-message-font-size, 14px)' }}
          >
            <div className="group">
              <div>
                <p className="my-0 leading-normal flex items-center text-muted">
                  <span className="invisible w-0">{'\u200B'}</span>
                  <TypingDots />
                </p>
              </div>
            </div>
          </div>
        </motion.div>
        {/* Each row is pinned: `h-5` + `truncate` so a long label can never
            add a line. The first row stays for the whole live turn. */}
        {/* The live region is this STABLE wrapper, never the keyed span: a
            `role="status"` element replaced on every step is one some screen
            readers never announce. */}
        <div
          className="flex flex-col min-w-0 w-full px-1 text-[13px] text-muted"
          role="status"
          aria-live="polite"
          title={(lastStep ? preamble?.fullText ?? preamble?.text : label) || undefined}
        >
          <div className={rowClass}>
            {lastStep || thinkingLine || step}
          </div>
          {/* The second row holds the thinking line only while a finished step
              sits above it, and is folded to no height otherwise. It folds by
              height, as the bubble does, so the caption slides, never jumps.
              Only the line comes and goes; the pinned row that holds it stays
              mounted, because the fold measures the `auto` height it closes
              from after the commit that empties it, and with no row inside it
              measures 0 and the caption drops a row in one frame. */}
          <motion.div
            data-testid="crewmate-thinking-row"
            data-shown={secondRow ? 'true' : 'false'}
            className="overflow-hidden"
            initial={false}
            animate={{ height: secondRow ? 'auto' : 0, opacity: secondRow ? 1 : 0 }}
            transition={{ duration: reduce ? 0 : 0.2 }}
          >
            <div className={rowClass}>{secondRow && thinkingLine}</div>
          </motion.div>
        </div>
      </motion.div>
    </div>
  )
}
