/**
 * The opened desktop agent island's step list and reply, newest at the bottom.
 * Each step is a 26 pt row: its glyph in column B, under the slot, and its
 * words in column C. A check means the call did what it asked, a cross that
 * it was denied, refused or failed; the last step of a paused or stopped run
 * says so, and the step running now turns a small spinner. Steps in a row
 * that read the same are one row with a count, such as six clicks in the
 * same app. A new step fades in, at once
 * under reduced motion. The reply shows about three lines and scrolls; both
 * keep their newest line in view unless the person scrolled up. A reply that
 * was finished when the island opened shows from its top. Their
 * scrollbars are hidden at rest, so each fades the edge that hides more of
 * it (`edgeMask`): at its newest line, the top, where the start is hidden.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from 'react'
import { motion } from 'framer-motion'
import { Check, Circle, Loader2, Pause, Square, X } from 'lucide-react'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { edgeAttrs, edgeMask } from '../../components/chat-input/CuedScrollBox'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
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
  if (step.failed || step.error) return 'failed'
  if (step.done) return 'done'
  return last && working ? 'current' : 'open'
}

/** The glyph for each mark, and the word a screen reader hears beside the step. */
function markGlyph(mark: StepMark) {
  switch (mark) {
    case 'current': return <Loader2 size={14} className="animate-spin text-accent motion-reduce:animate-none" aria-hidden="true" />
    case 'paused': return <><Pause size={14} className="text-warn" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.status_paused')}</span></>
    case 'stopped': return <><Square size={12} className="text-danger" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.status_stopped')}</span></>
    case 'done': return <><Check size={14} className="text-muted" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.status_done')}</span></>
    case 'failed': return <><X size={14} className="text-muted" aria-hidden="true" /><span className="sr-only">{i18nT('desktopAgent.panel.step_not_done')}</span></>
    case 'open': return <Circle size={10} className="text-muted" aria-hidden="true" />
  }
}

/** Every mark in column B's 24 pt box, so each step's words start in column C. */
function StepGlyph({ mark }: { mark: StepMark }) {
  return <span className="ml-10 inline-flex w-6 shrink-0 items-center justify-center" data-testid="desktop-agent-step-glyph">{markGlyph(mark)}</span>
}

/** How near the bottom, in pixels, still counts as reading the newest row. */
const FOLLOW_SLACK_PX = 24

/** Keeps the newest row of *box* in view whenever *change* moves (a step, the
 *  reply, the run's end), unless the person scrolled up: it then stays where
 *  they put it until they scroll back down. A *fresh* box, one with nothing in it
 *  yet, follows again. *start* is whether it follows from the first render. */
function useFollowNewest(box: RefObject<HTMLElement | null>, change: string, fresh: boolean, start = true) {
  const follow = useRef(start)
  useEffect(() => {
    const el = box.current
    if (!el) return
    const onScroll = () => { follow.current = el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_SLACK_PX }
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [box])
  useLayoutEffect(() => {
    const el = box.current
    if (fresh) follow.current = true
    if (el && follow.current) el.scrollTop = el.scrollHeight
  }, [box, change, fresh])
}

/** A box that keeps its newest line in view (`useFollowNewest`) and says
 *  which way more of it lies (`edgeMask`, `data-more-above` and
 *  `data-more-below`). The cue is measured again once the box has followed,
 *  so it never shows the edge the box just left; the content is watched too,
 *  since a box at its cap does not resize as rows or words come. */
function useCuedFollow(change: string, fresh: boolean, start = true) {
  const box = useRef<HTMLDivElement | null>(null)
  const [attach, edges, remeasure, contentRef] = useScrollEdgesY<HTMLDivElement>()
  const ref = useCallback((node: HTMLDivElement | null) => { box.current = node; attach(node) }, [attach])
  useFollowNewest(box, change, fresh, start)
  useLayoutEffect(() => { remeasure() }, [change, fresh, remeasure])
  return { ref, contentRef, mask: edgeMask(edges), attrs: edgeAttrs(edges) }
}

/** The opened list: every step of the run, newest at the bottom. */
export function StepList({ feed, live, run, still }: { feed: DesktopAgentFeed; live: boolean; run: DesktopAgentPanel['run']; still: boolean }) {
  const working = live && run !== 'paused' && !feed.reply
  const cued = useCuedFollow(`${feed.steps.length}|${run}|${live}`, feed.steps.length === 0)
  const rows = stepRows(feed.steps)
  return (
    <div ref={cued.ref} className={`mb-1 min-h-0 shrink-100 overflow-y-auto ${cued.mask}`} {...cued.attrs} data-testid="desktop-agent-feed">
      <ol ref={cued.contentRef} className="m-0 flex list-none flex-col p-0" aria-label={i18nT('desktopAgent.panel.steps')}>
        {rows.map((step, i) => {
          const mark = stepMark(step, i === rows.length - 1, run, working)
          return (
            <motion.li
              key={step.id}
              initial={still ? false : { opacity: 0 }}
              animate={{ opacity: 1 }}
              transition={{ duration: 0.12 }}
              className="flex h-6.5 shrink-0 items-center gap-2 pr-1.5 text-[13px] text-text"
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

/** The run's reply: about three lines, then it scrolls. The end line of a fast run that left
 *  something to the person shows whole, or scrolls where the opened run has no room for it. A finished reply is read from its
 *  start, so the box opens at its top; one still streaming, or a new one that starts to
 *  stream in the open box, follows its newest line. */
export function Reply({ feed, slot }: { feed: DesktopAgentFeed; slot: string }) {
  const opened = useRef(feed.streaming)
  const cued = useCuedFollow(String(feed.reply.length), feed.streaming && !opened.current, feed.streaming)
  useLayoutEffect(() => { if (feed.streaming) opened.current = true }, [feed.streaming])
  return (
    <div ref={cued.ref} className={`${feed.ending ? 'min-h-0' : 'max-h-15 shrink-0'} overflow-y-auto pr-3.5 pb-2.5 pl-18 text-[13px] text-text ${cued.mask}`} {...cued.attrs} aria-live="polite" data-testid="desktop-agent-reply">
      <div ref={cued.contentRef}>
        <MarkdownRenderer content={feed.reply} streaming={feed.streaming} softBreaks slotKey={slot || undefined} />
      </div>
    </div>
  )
}
