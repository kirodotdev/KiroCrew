/**
 * What an open decision card shows: the Bot it is from, its question, its evidence as
 * soon as it opens (the picture drawn from its Bot's facts and the page its Bot wrote, a
 * long one folded), its answers as one choice (picked first when the Bot marked one
 * recommended, which the answer then says, or when there is only one), "Ask in chat", the
 * Bot's "Later" answer when it gave one, and Send. Every press works while the Bot is at
 * work too: its chat steers or queues the answer.
 *
 * Presentation only: the data path is `useDecisionCards` and the place and motion are
 * the tray's (`tray/`). Every string a Bot wrote renders as text, never as a catalog
 * key; its page is drawn by `CardPageText`, which knows a short allow-list of elements
 * and shows everything else as source text, so whatever the stored page holds, nothing
 * in it mounts, loads or asks the network for anything.
 */
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { Btn } from '../components/ui'
import Clickable from '../components/Clickable'
import ErrorNotice from '../components/ErrorNotice'
import { MoreBelowCue } from '../components/MoreBelowCue'
import { CardPageText } from './CardPageText'
import { CardChart } from './CardChart'
import { EVIDENCE_MAX, FOLD_MIN_SHOWN, foldAt, readSpans, wholeView } from './cardFold'
import { OPEN_MS } from './tray/constants'
import { clearStretch } from './tray/stretchFace'
import { inOwnFrame } from './tray/warmFaces'
import { edgeAttrs, edgeMask } from '../components/chat-input/CuedScrollBox'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup'
import { LATER_ANSWER_ID, decisionCardPageQuery, isCardChart, type DecisionAnswer, type DecisionCard } from '../api/decisionCards'

/** The fold's button and the gap over it. */
const TOGGLE_H = 28
/** The unfolded evidence's lower edge while more is below: a line and a half fades out, so no
 *  cut line reads as the last one. Over it, `edgeMask`'s fade when there is more above too. */
const MORE_BELOW = '[mask-image:linear-gradient(to_bottom,black_calc(100%-30px),transparent)] [-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-30px),transparent)]'
const MORE_BOTH = '[mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_20px,black_calc(100%-30px),transparent)] [-webkit-mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_20px,black_calc(100%-30px),transparent)]'

/** The card's page and picture. Folded by `foldAt`; unfolded, the card grows for it, and what the
 *  page has no room for scrolls in itself, so the answers under it stay on screen. */
function CardEvidence({ card, box, all, onAll }: { card: DecisionCard; box: string; all: boolean; onAll: (all: boolean, scroll: number) => void }) {
  const { t } = useTranslation()
  const id = useId()
  const { data, isError } = useQuery({ ...decisionCardPageQuery(card), enabled: card.has_body === true })
  const scroller = useRef<HTMLDivElement>(null)
  const clip = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const toggle = useRef<HTMLDivElement>(null)
  const [cut, setCut] = useState<number | null>(null)
  const [attachEdges, edges, , attachContent] = useScrollEdgesY<HTMLDivElement>()
  // Folded, it does not scroll and shows whole lines only (`trim`). Else the edge that hides some of it fades.
  const folded = cut !== null && !all
  useLayoutEffect(() => {
    if (folded) return
    attachEdges(scroller.current)
    attachContent(content.current)
    return () => { attachEdges(null); attachContent(null) }
  }, [folded, attachEdges, attachContent])
  useLayoutEffect(() => {
    const s = scroller.current, c = clip.current, inner = content.current, b = toggle.current
    if (!s || !c || !inner || !b) return
    const face = s.closest<HTMLElement>('[data-open-face]')
    let spans: ReturnType<typeof readSpans> | null = null
    // What stands under the evidence may take room from it after it was fitted (why an answer was
    // refused): the fold then shows the lines that still fit whole. Only drawn, so the card's height stays.
    const trim = () => {
      let hidden = 0
      if (!all && !b.hidden) {
        const top = s.scrollTop + c.scrollTop, h = s.clientHeight
        spans ??= readSpans(inner)
        hidden = top + h - wholeView(top + h, spans.lines, spans.solid)
      }
      s.style.clipPath = hidden > 0 ? `inset(0 0 ${hidden.toFixed(2)}px 0)` : ''
    }
    const fit = () => {
      spans = null
      if (face?.style.minHeight) clearStretch(face)
      // Writes only when something must change: the phone's row mounts the cards beside the
      // open one with it, and a write before each read would lay the page out once per card.
      if (c.style.maxHeight) c.style.maxHeight = ''
      if (!b.hidden) b.hidden = true
      if (s.style.minHeight) s.style.minHeight = ''
      // Read with nothing folded: the room is then what the card gives the evidence.
      const total = inner.offsetHeight
      const tight = total > s.clientHeight + 0.5
      if (tight) s.style.minHeight = `${Math.min(FOLD_MIN_SHOWN, total)}px`
      // A fold on a card with no room to spare gives up its button's line too.
      const room = tight ? s.clientHeight - TOGGLE_H : total
      const { parts, lines } = total > EVIDENCE_MAX || tight ? readSpans(inner) : { parts: [], lines: [] }
      // Unfolded, it keeps the fold it goes back to, and its button.
      if (all) { b.hidden = false; return }
      const next = foldAt(total, room, parts, lines)
      // Written here as well as by the render: the tray reads the card's height in this commit.
      if (next !== null) {
        c.style.maxHeight = `${next}px`
        b.hidden = false
      }
      setCut(next)
    }
    fit()
    const resized = () => { if (!face?.inert) fit() } // one not open is fitted as it opens
    window.addEventListener('resize', resized)
    if (typeof ResizeObserver === 'undefined') return () => window.removeEventListener('resize', resized)
    let w = inner.offsetWidth, h = inner.offsetHeight
    const ro = new ResizeObserver(() => {
      if (inner.offsetWidth !== w || inner.offsetHeight !== h) {
        w = inner.offsetWidth
        h = inner.offsetHeight
        fit()
      }
      trim()
    })
    ro.observe(inner)
    ro.observe(s)
    return () => { ro.disconnect(); window.removeEventListener('resize', resized) }
    // *box*: a face drawn ahead is fitted again in the commit that gives it its open size, since the
    // tray reads its height there.
  }, [data, isError, all, card.chart, box])
  // A tab older than its gateway may meet a picture it cannot draw: it says so.
  const chart = card.chart && isCardChart(card.chart) ? card.chart : null
  // Parsed and drawn once: the card renders again as it opens, its evidence does not.
  const drawn = useMemo(() => (
    <CardPageText
      html={data ?? ''}
      labels={{ before: t('decisionCards.change_before'), after: t('decisionCards.change_after') }}
      chart={chart && <CardChart key="chart" chart={chart} />}
    />
  ), [data, chart, t])
  return (
    <>
      <div ref={scroller} data-card-evidence="" className={`peer shrink ${folded ? 'overflow-y-hidden' : 'overflow-y-auto'} overflow-x-hidden overscroll-contain ${edges.bottom ? (edges.top ? MORE_BOTH : MORE_BELOW) : edgeMask(edges)}`} {...edgeAttrs(edges)} hidden={!card.chart && !data && !isError}>
        <div ref={clip} id={id} data-testid="decision-card-page" className="overflow-hidden text-[13px] text-text" style={{ maxHeight: cut === null || all ? undefined : cut }}>
          <div ref={content} className="flow-root [&>*:first-child]:mt-0 [&>*:last-child]:mb-0">
            {/* No hand-off: the composer draft under the tray is unsaved local state. */}
            {isError && <ErrorNotice message={t('decisionCards.page_unavailable')} variant="inline" />}
            {card.chart && !chart && <ErrorNotice message={t('decisionCards.chart_unavailable')} variant="inline" />}
            {drawn}
          </div>
        </div>
      </div>
      {all && (
        // Not drawn while the card grows, however long that takes: the arrow fades in once it stands at its full height.
        <div className="relative h-0 -mt-2 shrink-0 peer-data-[growing]:hidden">
          <MoreBelowCue visible={edges.bottom} testId="decision-evidence-more" scrollerRef={scroller} floatBefore={toggle} />
        </div>
      )}
      <Clickable
        ref={toggle}
        hidden={cut === null}
        className="self-start inline-flex items-center gap-1 text-[13px] leading-5 text-accent shrink-0"
        aria-expanded={all}
        aria-controls={id}
        onClick={() => onAll(!all, Math.max(scroller.current?.scrollTop ?? 0, clip.current?.scrollTop ?? 0))}
      >
        {all ? <ChevronDown className="lucide-inline" aria-hidden /> : <ChevronRight className="lucide-inline" aria-hidden />}
        {all ? t('decisionCards.show_less') : t('decisionCards.show_all')}
      </Clickable>
    </>
  )
}

/** The line saying the details are still being read comes this late, since they mostly are there
 *  with the card, and once there it stays this long, so it never flashes. */
const LOADING_AFTER_MS = 300
const LOADING_STAYS_MS = 400

/** Whether to say that *card*'s details are still being read, once its evidence is drawn (*on*). */
function useDetailsLoading(card: DecisionCard, on: boolean): boolean {
  const reads = on && card.has_body === true
  const { isPending, isError } = useQuery({ ...decisionCardPageQuery(card), enabled: reads })
  const pending = reads && isPending
  const [said, setSaid] = useState(false)
  const since = useRef(0)
  useEffect(() => {
    if (pending === said) return
    const wait = pending ? LOADING_AFTER_MS : Math.max(0, LOADING_STAYS_MS - (performance.now() - since.current))
    const timer = setTimeout(() => { since.current = performance.now(); setSaid(pending) }, wait)
    return () => clearTimeout(timer)
  }, [pending, said])
  return said && !isError
}

/** Whether the card draws its evidence yet: at once when *now*, else once the card it stands
 *  beside has opened, one card a frame. Only a press that comes before the faces were drawn ahead
 *  (`warmFaces`) mounts such cards, up to six on a phone, unseen until that motion ends. */
function useEvidenceShown(now: boolean): boolean {
  const [shown, setShown] = useState(now)
  useEffect(() => {
    if (shown) return
    // Counted from the first frame drawn, as the motion is: a slow first frame moves both.
    let timer: ReturnType<typeof setTimeout> | undefined
    let cancel: (() => void) | undefined
    const frame = requestAnimationFrame(() => { timer = setTimeout(() => { cancel = inOwnFrame(() => setShown(true)) }, now ? 0 : OPEN_MS) })
    return () => { cancelAnimationFrame(frame); clearTimeout(timer); cancel?.() }
  }, [shown, now])
  return shown || now
}

/** The answer a press of Send sends now, or none yet. */
export function chosenAnswer(card: DecisionCard, picked: string | null): DecisionAnswer | undefined {
  // With two or more answers nothing is picked for the person unless the Bot marked one
  // recommended. A card with one answer has nothing to choose: that answer is picked.
  return card.answers.find(a => a.id === picked)
    ?? card.answers.find(a => a.recommended === true)
    ?? (card.answers.length === 1 ? card.answers[0] : undefined)
}

export interface DecisionCardBodyProps {
  card: DecisionCard
  /** The Bot's name as the dashboard shows it. */
  botName: string
  titleId: string
  /** It draws its evidence at once (`useEvidenceShown`): false for a card mounted beside the open one. */
  evidenceNow: boolean
  /** The size its face may take, as one key: a change fits the evidence again. */
  box?: string
  /** Whether all its evidence shows ("Show all"), and a press that changes it from where it is scrolled. */
  all: boolean
  onAll: (all: boolean, scroll: number) => void
  /** *label* is the answer's name as the card showed it, for the done face. */
  onAnswer: (card: DecisionCard, answerId: string, label: string) => void
  /** The answer on its way, once one was pressed: its button says so and no answer takes a press. */
  sending?: string
  /** The answer last pressed, on its way or refused: picked again when the card opens again. */
  pressed?: string
  /** The answer picked here before and not sent, and a new pick: the tray keeps it while the row is open. */
  kept?: string
  onPick?: (answerId: string) => void
  /** Why the last press did not go out: said beside Send, since the open card covers the page's line. */
  refused?: { text: string; onDismiss: () => void }
  onAsk: () => void
}

/** A busy button's words are the news here ("Sending…"), so they are not dimmed (`focus-and-state-cues.css`). */
const SENDING_LOOK = { opacity: 1, color: 'var(--text)' }

export function DecisionCardBody({ card, botName, titleId, evidenceNow, box = '', all, onAll, onAnswer, sending, pressed, kept, onPick, refused, onAsk }: DecisionCardBodyProps) {
  const { t } = useTranslation()
  const evidence = useEvidenceShown(evidenceNow)
  const loading = useDetailsLoading(card, evidence)
  const [picked, setPicked] = useState<string | null>(kept ?? null)
  const chosen = chosenAnswer(card, picked ?? pressed ?? null)
  const sendBusy = sending !== undefined && sending !== LATER_ANSWER_ID
  return (
    <div className="flex flex-col gap-2 min-h-0 max-h-full px-4 pt-3 pb-3">
      <div className="flex gap-3 justify-between shrink-0 pl-[34px] text-[12px] text-muted">
        <span className="truncate">{t('decisionCards.from_bot', { name: botName })}</span>
        {/* On this line, so the card is as tall with it as without. */}
        {loading && <span role="status" className="shrink-0">{t('decisionCards.loading_details')}</span>}
      </div>
      <div className="flex flex-col gap-0.5 shrink-0">
        {/* Read by a screen reader and holding the heading's place; the title drawn there is
            the tray card's shared one. */}
        <h3 id={titleId} data-testid="decision-card-title" data-title-slot="" className="text-[16px] leading-[1.25] font-semibold text-text break-words opacity-0">{card.title}</h3>
        {card.subtitle && <p className="text-[13px] text-muted break-words">{card.subtitle}</p>}
      </div>
      {/* The padding keeps an answer's focus ring inside the box that clips it. */}
      <div data-card-answers="" className="flex flex-col gap-2 min-h-0 -m-1 p-1 overflow-y-auto overscroll-contain">
        {evidence && (card.has_body || card.chart) && <CardEvidence card={card} box={box} all={all} onAll={onAll} />}
        <RadioChipGroup ariaLabelledBy={titleId} className="flex flex-wrap gap-2 shrink-0">
          {card.answers.map(a => (
            <Btn
              key={a.id}
              type="button"
              {...radioChip(a.id === chosen?.id)}
              title={a.send}
              aria-disabled={sending !== undefined || undefined}
              onClick={() => { if (sending === undefined) { setPicked(a.id); onPick?.(a.id) } }}
              className={`flex flex-col items-start justify-center gap-0 min-w-0 max-w-full text-left ${a.id === chosen?.id ? 'border-accent bg-accent/10 text-text' : 'border-border-strong text-text hover:border-accent'}`}
            >
              {/* The name keeps the chip's whole width: the badge has its own line, so it
                  never squeezes the name, which wraps to two lines before it is cut. The
                  full name stays in the text a screen reader reads. */}
              <span data-testid="decision-answer-name" className="max-w-full break-words line-clamp-2">{a.label}</span>
              {a.recommended === true && <span data-decision-recommended="" className={`text-[11px] ${a.id === chosen?.id ? 'text-text' : 'text-muted'}`}>{t('decisionCards.recommended')}</span>}
            </Btn>
          ))}
        </RadioChipGroup>
      </div>
      {/* No hand-off: the answer picked here and what the page under the tray holds are unsaved local state. */}
      {refused && <div className="shrink-0"><ErrorNotice message={refused.text} variant="inline" onDismiss={refused.onDismiss} /></div>}
      {/* Two groups that never part: Ask in chat, and the answers. With Later the answers are two
          buttons, so a thin divider sets them apart from Ask in chat (`max-two-buttons-per-row`'s
          separated region); the row does not wrap, a long Ask in chat wraps inside its own group. */}
      <div data-decision-actions="" className="flex items-center gap-2 shrink-0">
        <Clickable className="mr-auto min-w-0 break-words text-[13px] text-muted hover:text-text" onClick={onAsk}>
          {t('decisionCards.ask_in_chat')}
        </Clickable>
        <div data-decision-answers="" className="flex flex-none items-center gap-2">
          {card.has_later && (
            <>
              <span aria-hidden="true" data-decision-divider="" className="w-px h-4 bg-border" />
              <Btn
                title={card.later_send}
                busy={sending === LATER_ANSWER_ID}
                style={sending === LATER_ANSWER_ID ? SENDING_LOOK : undefined}
                disabled={sending !== undefined && sending !== LATER_ANSWER_ID}
                onClick={() => onAnswer(card, LATER_ANSWER_ID, t('decisionCards.later'))}
              >
                {sending === LATER_ANSWER_ID ? t('decisionCards.sending') : t('decisionCards.later')}
              </Btn>
            </>
          )}
          <Btn
            primary
            data-decision-send=""
            busy={sendBusy}
            style={sendBusy ? SENDING_LOOK : undefined}
            disabled={!chosen || sending === LATER_ANSWER_ID}
            title={chosen?.send}
            onClick={() => chosen && onAnswer(card, chosen.id, chosen.label)}
          >
            {sendBusy ? t('decisionCards.sending') : t('decisionCards.send')}
          </Btn>
        </div>
      </div>
    </div>
  )
}
