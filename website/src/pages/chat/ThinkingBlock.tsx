import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type WheelEvent } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { Check, ChevronRight, Copy, Sparkles, X } from 'lucide-react'
import { useRowDisclosure, useRowScroll } from './rowDisclosure'
import { ROW_PILL_BUTTON_CLASS, ROW_PILL_WRAPPER_CLASS, ROW_RAIL_CLASS } from './rowPill'
import { useStreamIdle } from './ChatFooter'
import { loadChatConfig } from './ChatSettings'
import { useSmoothStream } from '../../hooks/useSmoothStream'
import { AppendOnlyText } from '../../components/AppendOnlyText'
import { useReasoningStartsExpanded } from '../../hooks/useToolCallsStartExpanded'
import { followsAfterScroll, isAtTailEnd, tailPosition, type TailPosition } from './tailFollow'

import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { copyToClipboard } from '../../utils/clipboard'
import ErrorNotice from '../../components/ErrorNotice'

/** Newest slice of the reasoning kept for the one-line live preview. Bounded so
 *  a long trace does not put tens of kB of nowrap text in the DOM on every
 *  chunk; the row can only ever show a line's worth anyway. */
const LIVE_TAIL_CHARS = 240

/** Idle gap after which the preview stops counting as actively streaming.
 *  Longer than the footer's own window because the cost of being wrong differs:
 *  there a late hand-off shows a redundant indicator, here a short window makes
 *  the line appear and vanish across the gap between two reasoning bursts. */
const PREVIEW_IDLE_MS = 1200

/** True while the reader holds a non-collapsed selection whose both ends lie
 *  inside `el`. */
function selectionHeldIn(el: HTMLElement): boolean {
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed || !sel.anchorNode || !sel.focusNode) return false
  return el.contains(sel.anchorNode) && el.contains(sel.focusNode)
}

/** The tail of the trace as a single line: whatever the model just wrote, with
 *  newlines collapsed so a multi-line thought still reads as one line. */
function liveTail(content: string): string {
  return content.slice(-LIVE_TAIL_CHARS).replace(/\s+/g, ' ').trimStart()
}

/**
 * Collapsible reasoning trace shown above an assistant answer.
 *
 * kiro-cli/ACP streams the model's chain-of-thought as `agent_thought_chunk`
 * updates; the backend broadcasts them as `chat_thinking` WS events, which the
 * chatSlice accumulates into a content-bearing `thinking`-role message. This
 * component renders that text as a collapsed-by-default disclosure so the
 * reasoning is available without cluttering the conversation. The "Reasoning
 * starts expanded" setting, or a ChatPanel's `expandSteps`, opens it instead.
 *
 * While chunks are still arriving the collapsed row also shows the tail of the
 * trace on one line, right-aligned with a left fade, so the reasoning is
 * legible as it happens without expanding anything. Reasoning is rendered as
 * dim pre-wrapped text rather than markdown -- thought streams are often
 * partial/ill-formed and shouldn't run through the markdown renderer.
 */
function ThinkingBlock({ content, disclosureKey, live = false }: {
  content: string
  disclosureKey?: string
  /** The row belongs to a turn that is still running, so more reasoning can
   *  arrive. Read once, at mount; a later change moves nothing. */
  live?: boolean
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // Held outside the row: the transcript is virtualised, so this block is
  // unmounted whenever its row leaves the mounted window.
  const startExpanded = useReasoningStartsExpanded()
  const [expanded, setExpanded] = useRowDisclosure(disclosureKey, startExpanded)
  const [changeTick, setChangeTick] = useState(0)
  const [clipped, setClipped] = useState(false)
  const lastContent = useRef<string | null>(null)
  const ticker = useRef<HTMLSpanElement | null>(null)
  const bodyRef = useRef<HTMLDivElement | null>(null)
  // A ref, not state: it changes on every scroll event and must not repaint.
  const autoScroll = useRef(true)
  // The body's position as of the last scroll event or pin, so a scroll event
  // can tell an upward move from a downward one. null = nothing observed yet.
  const lastPos = useRef<TailPosition | null>(null)
  // The two refs above, kept outside the row like the open state.
  const { read: readScroll, write: writeScroll, backed: scrollBacked } = useRowScroll(disclosureKey)
  const remember = useCallback((el: HTMLElement) => {
    writeScroll({ top: el.scrollTop, following: autoScroll.current })
  }, [writeScroll])

  // The row remounts while open when its turn regroups (the first tool call
  // wraps a loose reasoning row into TurnBlock, a different parent) and when
  // the virtualiser recycles it. Fresh refs would put a following box at its
  // top, where the latch effect below reads a settled trace and releases, so
  // the box goes back where it was with its latch. A layout effect: a row that
  // mounts open has no height animation to hide a frame painted at the top.
  // With nothing saved (the reader just switched into this session), a block
  // that mounts open in a running turn starts at its end with its latch, as it
  // would in a turn watched from its start; a finished one starts at its top.
  // `live` counts only on the effect's first run, so a turn that starts later
  // never moves a reader who is reading the block from its top. Only a store
  // can tell a first mount from a remount, so a host without one keeps the
  // plain path: a remount there must not re-arm a reader who scrolled up.
  const liveAtMount = useRef(live && scrollBacked)
  useLayoutEffect(() => {
    const el = bodyRef.current
    const fresh = liveAtMount.current
    liveAtMount.current = false
    if (!el) return
    const saved = readScroll()
    if (!saved && !fresh) return
    el.scrollTop = !saved || saved.following ? el.scrollHeight : saved.top
    autoScroll.current = saved ? saved.following : true
    lastPos.current = tailPosition(el)
  }, [readScroll])

  // Liveness is derived from the content GROWING rather than from the slot's
  // running flag: one turn keeps a single reasoning block, so a burst that
  // arrives after a tool call appends to a block that is no longer the trailing
  // message and a position-based test would miss it.
  useEffect(() => {
    // A mount is not a stream event. The transcript is virtualised, so a
    // finished block scrolled back into view must not replay the preview, which
    // is why the tick stays at 0 until the content is seen to change.
    if (lastContent.current === null) { lastContent.current = content; return }
    if (lastContent.current === content) return
    lastContent.current = content
    setChangeTick(t => t + 1)
  }, [content])

  // The idle window itself is the shared one-timer hook, so this row cannot
  // drift from the other stream-quiet consumers.
  const quiet = useStreamIdle(changeTick, changeTick > 0, PREVIEW_IDLE_MS)
  const streaming = changeTick > 0 && !quiet

  // Reasoning chunks arrive a word or more at a time, so rendering `content`
  // directly makes the trace jump forward per chunk while the answer below it
  // flows per character. The same smoothing buffer as the answer evens that out
  // and honours the same Settings switch; liveness above still reads the raw
  // content, because the buffer trails it by design.
  const [smooth] = useState(() => loadChatConfig().streamMode !== 'immediate')
  // `streaming` lags the growth that sets it by one render (the tick moves in an
  // effect), and the buffer snaps any growth it sees while not streaming. Count
  // the render that carries the growth as live too, so the first burst after a
  // mount is smoothed instead of jumping in whole.
  const growing = lastContent.current !== null && lastContent.current !== content
  const shown = useSmoothStream(content, streaming || growing, smooth)

  const tail = shown && streaming && !expanded ? liveTail(shown) : ''

  // The newest words must be the ones on screen, so the row is kept scrolled to
  // its end. `text-align: right` is NOT enough: Chrome leaves scrollLeft at 0 on
  // an overflowing LTR box, which shows the OLDEST words and clips the newest.
  // The same measurement says whether anything is clipped at all, which gates
  // the fade -- a preview that fits must not have its first glyphs faded out.
  useEffect(() => {
    const el = ticker.current
    if (!el) { setClipped(false); return }
    el.scrollLeft = el.scrollWidth
    const overflowing = el.scrollWidth > el.clientWidth
    setClipped(c => (c === overflowing ? c : overflowing))
  }, [tail])

  // Reasoning is APPENDED, so the newest text sits at the bottom and an
  // unmanaged container shows the oldest. Follow the tail WHILE LIVE, yield as
  // soon as the reader scrolls up, re-arm when they return -- the same contract
  // as the subagent output pane in ActivityViewer.
  // useEffect is safe despite writing scroll position: the panel mounts inside an
  // AnimatePresence animating height in from 0, so there is no painted frame for
  // a scrollTop-0 flash to land on. A selection the reader holds inside the box
  // pauses the pin so the selected text does not slide under the pointer; the
  // latch itself is untouched, and the next chunk after the selection collapses
  // follows again.
  useEffect(() => {
    if (!expanded || !streaming) return
    const el = bodyRef.current
    if (el && autoScroll.current && !selectionHeldIn(el)) {
      el.scrollTop = el.scrollHeight
      lastPos.current = tailPosition(el)
      remember(el)
    }
  }, [expanded, content, shown, streaming, remember])

  // Latch on where the reader IS -- deliberately NOT on `content`: an append
  // commits a taller box before liveness flips, so re-deriving would stop follow.
  // It only releases: a pause between bursts must not re-arm a reader who
  // scrolled up inside the slack, or the next burst pins them back down.
  useEffect(() => {
    if (!expanded) { autoScroll.current = true; lastPos.current = null; writeScroll(undefined); return }
    const el = bodyRef.current
    if (el && !streaming) {
      autoScroll.current = autoScroll.current && isAtTailEnd(el)
      remember(el)
    }
  }, [expanded, streaming, writeScroll, remember])

  const onBodyScroll = useCallback(() => {
    const el = bodyRef.current
    if (!el) return
    autoScroll.current = followsAfterScroll(el, lastPos.current, autoScroll.current)
    lastPos.current = tailPosition(el)
    remember(el)
  }, [remember])

  // An upward wheel is the reader leaving the end before its scroll event
  // lands: a chunk committing in that gap would otherwise pin them back down
  // and cancel the wheel's own scroll animation. A trace that fits its box has
  // nowhere to scroll, so a wheel over it releases nothing. A ctrl wheel is a
  // pinch-zoom, which scrolls nothing either.
  const onBodyWheel = useCallback((e: WheelEvent<HTMLDivElement>) => {
    const el = e.currentTarget
    if (e.deltaY < 0 && !e.ctrlKey && el.scrollHeight > el.clientHeight) {
      autoScroll.current = false
      remember(el)
    }
  }, [remember])

  // The Copy press's outcome, shown on its icon for 1.5s like the chat's other
  // copy buttons. It copies `content`, the whole raw trace, never `shown`: the
  // smoothing buffer trails the stream, and a press mid-stream takes what has
  // arrived so far.
  const [copyOutcome, setCopyOutcome] = useState<'idle' | 'ok' | 'failed'>('idle')
  // A refused write is also reported through ErrorNotice under the header, as
  // the chat's message rows do: the icon flip fades after 1.5s, the notice stays
  // until dismissed or the next press settles.
  const [copyFailed, setCopyFailed] = useState(false)
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (copyTimer.current) clearTimeout(copyTimer.current) }, [])
  const copyReasoning = () => {
    const flash = (ok: boolean) => {
      setCopyOutcome(ok ? 'ok' : 'failed')
      setCopyFailed(!ok)
      if (copyTimer.current) clearTimeout(copyTimer.current)
      copyTimer.current = setTimeout(() => setCopyOutcome('idle'), 1500)
    }
    copyToClipboard(content).then(flash, () => flash(false))
  }
  const copyLabel = copyOutcome === 'ok' ? i18nT('pages.chat.userMessage.copied')
    : copyOutcome === 'failed' ? i18nT('pages.chat.userMessage.copy_failed')
      : i18nT('pages.chat.thinkingBlock.copy_reasoning')

  if (!content) return null

  const fade = 'linear-gradient(to right, transparent 0, #000 36px)'

  return (
    <div className="self-start w-full">
      {/* The -ml-2 inside ROW_PILL_WRAPPER_CLASS cancels the button's px-2 so
          the leading icon lands on the message column's text edge (x=0),
          exactly like the tool pill's wrapper in ToolCallLine. */}
      <div className={`${tail ? 'flex w-full' : 'inline-flex'} ${ROW_PILL_WRAPPER_CLASS}`}>
      <button
        type="button"
        onClick={() => setExpanded(v => !v)}
        // Geometry comes from ROW_PILL_BUTTON_CLASS, shared with ToolCallLine,
        // so a reasoning row and a tool row read as one component family and a
        // later pill restyle moves both rows together. The preview needs the
        // full row to scroll in, but a row WITHOUT one keeps its content-sized
        // hit area: widening it unconditionally would make empty space beside
        // the label toggle every settled block.
        className={`${tail ? 'flex w-full min-w-0' : 'inline-flex'} ${ROW_PILL_BUTTON_CLASS} text-muted hover:text-text cursor-pointer bg-transparent border-none focus-ring-accent`}
        aria-expanded={expanded}
        aria-label={expanded ? i18nT('pages.chat.thinkingBlock.collapse_model_reasoning') : i18nT('pages.chat.thinkingBlock.expand_model_reasoning')}
        title={expanded ? i18nT('pages.chat.thinkingBlock.hide_reasoning') : i18nT('pages.chat.thinkingBlock.show_reasoning')}
      >
        {/* Same deterministic centering as the tool pill's status icon: the
            label spans pin leading-5 (20px), so the 12px icon centers on the
            first line at (20 − 12) / 2 = 4px. While reasoning is live the icon
            gently pulses — the row's ONLY "in progress" motion, so a folded
            row still reads as live even when the one-line tail is empty
            between two bursts. */}
        <Sparkles size={12} className={`shrink-0 text-accent${streaming ? ' animate-pulse' : ''}`} style={{ marginTop: '4px' }} />
        {/* The label is tense-aware: several locales render `thinking` as an
            explicitly in-progress form ("思考中", "考え中"), which reads wrong
            once the burst has settled. It rides the same growth-derived
            liveness as the preview line, so the row's whole header flips to
            the finished form the moment the preview disappears — and a block
            restored from history starts on the finished form. The label itself
            stays static: `.streaming-glow` is sized for a full streaming
            sentence, and on a 3-glyph CJK label its background chip + sweep
            read as a smeared highlight, so liveness is carried by the pulsing
            icon and the live preview tail instead. */}
        <span className="shrink-0 leading-5">{streaming ? i18nT('pages.chat.thinkingBlock.thinking') : i18nT('pages.chat.thinkingBlock.thought_process')}</span>
        <ChevronRight
          size={13}
          className="shrink-0 transition-transform duration-200"
          style={{ transform: expanded ? 'rotate(90deg)' : 'none', marginTop: '3.5px' }}
        />
        {tail && (
          // Held scrolled to its end (see the effect above), so the words the
          // model just wrote sit against the right edge and the older ones run
          // off the left; the fade marks that clipped edge instead of cutting a
          // glyph in half, and is applied ONLY when something is actually
          // clipped. aria-hidden: the text is replaced several times a second
          // and the button already carries a stable label.
          <span
            ref={ticker}
            aria-hidden
            data-testid="thinking-live-line"
            // The fade lives in an inline mask, which jsdom's style
            // implementation drops -- this mirrors the same state so the gate is
            // observable in a unit test as well as in a real browser.
            data-clipped={clipped ? 'true' : 'false'}
            className="flex-1 min-w-0 overflow-hidden whitespace-nowrap opacity-70 leading-5 text-[12px]"
            style={clipped ? { maskImage: fade, WebkitMaskImage: fade } : undefined}
          >{/* Base stays LTR: the scroll-to-right effect and the left fade assume the
              newest text sits at the right edge, which an RTL-resolved line would flip. */}
          <bdi dir="ltr">{tail}</bdi></span>
        )}
      </button>
      {expanded && (
        <button
          type="button"
          onClick={copyReasoning}
          className="shrink-0 self-start mt-0.5 p-1 rounded text-muted hover:text-text transition-colors cursor-pointer bg-transparent border-none focus-ring-accent"
          title={copyLabel}
          aria-label={copyLabel}
        >
          {copyOutcome === 'ok' ? <Check size={14} className="text-ok" />
            : copyOutcome === 'failed' ? <X size={14} className="text-danger" />
              : <Copy size={14} />}
        </button>
      )}
      </div>
      {/* No hand-off: ThinkingBlock also renders inside chat hosts (ChatEmbed, the
          side chat) whose composer draft is unsent text a navigation would
          discard (same ruling as the message rows). */}
      <ErrorNotice
        message={copyFailed ? i18nT('pages.settings.remoteCrewPanel.copy_failed') : null}
        onDismiss={() => setCopyFailed(false)}
        className="mt-1"
      />
      <AnimatePresence initial={false}>
        {expanded && (
          <motion.div
            key="reasoning"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ type: 'spring', damping: 26, stiffness: 280, mass: 0.8 }}
            style={{ overflow: 'hidden' }}
          >
            {/* The rail mirrors ToolDetails' spec exactly (2px solid, flush
                form, pl-3 content inset) so the two collapsible blocks of a
                turn share one left-edge geometry; only the colour differs —
                reasoning keeps the accent identity where a tool rail carries
                its status colour. Arbitrary-value class rather than a `/N`
                opacity modifier: the theme colours are raw var() references,
                so Tailwind opacity variants silently generate nothing. */}
            <div className={`${ROW_RAIL_CLASS} border-l-[color-mix(in_srgb,var(--accent)_70%,transparent)]`}>
              {/* The RAIL spans the row so its edge aligns with the tool
                  payload box, but the scroll box is capped at a readable
                  measure — reasoning is sentences, not code. The cap sits on
                  the scroll box, not the prose, so its scrollbar and wheel
                  area end where the text does; the 12px font rides with it
                  because `ch` is measured in the element's own font. */}
              <div ref={bodyRef} onScroll={onBodyScroll} onWheel={onBodyWheel} data-testid="thinking-body" className="max-h-[360px] max-w-[65ch] overflow-auto text-[12px] leading-5">
                <AppendOnlyText
                  text={shown}
                  className="py-1 text-muted whitespace-pre-wrap"
                  dir="auto" style={{ wordBreak: 'break-word', unicodeBidi: 'plaintext' }}
                />
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}

export default memo(ThinkingBlock)
