/**
 * The opened desktop agent island's step list and reply, newest at the bottom.
 * A check means the call did what it asked, a cross that it was denied,
 * refused or failed; the last step of a paused or stopped run says so. Steps
 * in a row that read the same are one row with a count, such as six clicks in
 * the same app. A new
 * step fades in, at once under reduced motion. The reply shows about three
 * lines and scrolls; both keep their newest line in view unless the person
 * scrolled up.
 */
import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react'
import { motion } from 'framer-motion'
import { Check, Circle, Loader2, Pause, Square, X } from 'lucide-react'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'
import { stepLabel, stepRows, type DesktopAgentFeed, type DesktopAgentStep } from './desktopAgentSteps'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'

/** How a step's row reads: where a paused or stopped run halted, the step
 *  running now, a call that did what it asked, one that was denied, refused or
 *  failed, or one that has not returned. */
type StepMark = 'paused' | 'stopped' | 'current' | 'done' | 'failed' | 'open'

function stepMark(step: DesktopAgentStep, last: boolean, run: DesktopAgentPanel['run'], working: boolean): StepMark {
  if (last && run === 'paused') return 'paused'
  if (last && run === 'stopped') return 'stopped'
  if (step.failed) return 'failed'
  if (step.done) return 'done'
  return last && working ? 'current' : 'open'
}

/** The glyph for each mark, and the word a screen reader hears beside the step. */
function markGlyph(mark: StepMark) {
  switch (mark) {
    case 'current': return <Loader2 size={14} className="text-accent animate-spin" aria-hidden="true" />
    case 'paused': return <><Pause size={14} className="text-warn" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.status_paused')}</span></>
    case 'stopped': return <><Square size={12} className="text-danger" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.status_stopped')}</span></>
    case 'done': return <><Check size={14} className="text-muted" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.status_done')}</span></>
    case 'failed': return <><X size={14} className="text-muted" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.step_not_done')}</span></>
    case 'open': return <Circle size={10} className="text-muted" aria-hidden="true" />
  }
}

/** Every mark in one box of the same size, so each step's words start at the same edge. */
function StepGlyph({ mark }: { mark: StepMark }) {
  return <span className="inline-flex size-3.5 shrink-0 items-center justify-center" data-testid="desktop-agent-step-glyph">{markGlyph(mark)}</span>
}

/** How near the bottom, in pixels, still counts as reading the newest row. */
const FOLLOW_SLACK_PX = 24

/** Keeps the newest row of *box* in view whenever *change* moves (a step, the
 *  reply, the run's end), unless the person scrolled up: it then stays where
 *  they put it until they scroll back down. An empty box follows again. */
function useFollowNewest(box: RefObject<HTMLElement | null>, change: string, empty: boolean) {
  const follow = useRef(true)
  useEffect(() => {
    const el = box.current
    if (!el) return
    const onScroll = () => { follow.current = el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_SLACK_PX }
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [box])
  useLayoutEffect(() => {
    const el = box.current
    if (empty) follow.current = true
    if (el && follow.current) el.scrollTop = el.scrollHeight
  }, [box, change, empty])
}

/** The opened list: every step of the run, newest at the bottom. */
export function StepList({ feed, live, run, still }: { feed: DesktopAgentFeed; live: boolean; run: DesktopAgentPanel['run']; still: boolean }) {
  const working = live && run !== 'paused' && !feed.reply
  const box = useRef<HTMLDivElement | null>(null)
  useFollowNewest(box, `${feed.steps.length}|${run}|${live}`, feed.steps.length === 0)
  const rows = stepRows(feed.steps)
  return (
    <div ref={box} className="mx-3 mb-2 min-h-0 shrink-100 overflow-y-auto" data-testid="desktop-agent-feed">
      <ol className="m-0 flex list-none flex-col gap-1 p-0" aria-label={i18nT('desktopAgent.panel.steps')}>
        {rows.map((step, i) => {
          const mark = stepMark(step, i === rows.length - 1, run, working)
          return (
            <motion.li
              key={step.id}
              initial={still ? false : { opacity: 0 }}
              animate={{ opacity: 1 }}
              transition={{ duration: 0.12 }}
              className="flex items-center gap-2 text-[13px] text-text"
              data-testid="desktop-agent-step"
              data-tool={step.tool}
              data-mark={mark}
              data-current={mark === 'current' ? 'true' : 'false'}
            >
              <StepGlyph mark={mark} />
              <span className="min-w-0 truncate">{stepLabel(step)}</span>
              {step.count > 1 && (
                <span className="shrink-0 tabular-nums text-muted" data-testid="desktop-agent-step-count">
                  {i18nT('desktopAgent.panel.step_count', { n: fmtNumber(step.count) })}
                </span>
              )}
            </motion.li>
          )
        })}
      </ol>
    </div>
  )
}

/** The run's reply: about three lines, then it scrolls. */
export function Reply({ feed, slot }: { feed: DesktopAgentFeed; slot: string }) {
  const box = useRef<HTMLDivElement | null>(null)
  useFollowNewest(box, String(feed.reply.length), !feed.reply)
  return (
    <div ref={box} className="mx-3 mb-2 max-h-15 shrink-0 overflow-y-auto text-[13px] text-text" aria-live="polite" data-testid="desktop-agent-reply">
      <MarkdownRenderer content={feed.reply} streaming={feed.streaming} softBreaks slotKey={slot || undefined} />
    </div>
  )
}
