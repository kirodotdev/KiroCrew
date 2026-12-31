/**
 * What an open decision card shows: the Bot it is from, its question, its evidence as
 * soon as it opens (the picture drawn from its Bot's facts and the page its Bot wrote; what
 * is too tall for the card scrolls there, `CardScroll`), its answers as one choice (picked
 * first when the Bot marked one recommended, which the answer then says), and the line that
 * sends (`CardActions`), where a card with two answers has them as its two buttons, and one
 * with one answer has it there alone. "Type a reply" opens a box for the owner's own words
 * (`CardReply`). Every press works while the Bot is at work too: its chat steers or queues
 * the answer.
 *
 * Presentation only: the data path is `useDecisionCards` and the place and motion are
 * the tray's (`tray/`). Every string a Bot wrote renders as text, never as a catalog
 * key; its page of text is drawn by `CardPageText`, which knows a short allow-list of
 * elements and shows everything else as source text, so whatever the stored page holds,
 * nothing in it mounts, loads or asks the network for anything. What a Bot drew itself
 * stands in a locked frame (`CardFrame`), edge to edge between the question and the answers.
 */
import { Fragment, useEffect, useId, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import ErrorNotice from '../components/ErrorNotice'
import { AnswerChoice, hasEffects } from './AnswerChoice'
import { OnlyAnswer } from './OnlyAnswer'
import { CardActions, onlyAnswer, pressSends, shownAnswers } from './CardActions'
import { CardPageText, checkedLine } from './CardPageText'
import { BigReading } from './CardFacts'
import { CardChart } from './CardChart'
import { CardArt, CardFrame } from './CardFrame'
import { lookOf } from './cardLook'
import { CardScroll } from './CardScroll'
import { phonePace } from './tray/pace'
import { inOwnFrame } from './tray/warmFaces'
import { CardReply, useCardReply } from './CardReply'
import { CardImages } from './CardImages'
import { TYPED_ANSWER_ID, cardImages, decisionCardPageQuery, openPictureUrl, hasPage, isCardChart, type BigReading as Reading, type CardChartData, type CardLook, type DecisionAnswer, type DecisionCard } from '../api/decisionCards'

/** How a card's page is framed: its question names it, in its card's own colours. */
export interface Drawing { title: string; look: CardLook | null }
/** The frame *card*'s page needs, or nothing for a page of text. */
export const drawingOf = (card: { title: string; drawn?: boolean; look?: CardLook }): Drawing | undefined => (card.drawn ? { title: card.title, look: lookOf(card) } : undefined)

/** Draws a card's page and its facts, all of them, in the tray (`CardScroll`) and in the chat. */
export function EvidenceView({ page: data, isError = false, picture, big, drawing, own = false, timeUp = false, inPage = false }: {
  page?: string
  isError?: boolean
  picture?: CardChartData
  big?: Reading
  /** Its page is a drawing. */
  drawing?: Drawing
  /** The card has its own colours: its evidence stands on its ground, in no band of its own. */
  own?: boolean
  /** Its page's last line, when it was checked, stands at the card's top. */
  timeUp?: boolean
  /** An answered card in its chat, not an open one in the tray. */
  inPage?: boolean
}) {
  const { t } = useTranslation()
  const plain = !drawing && !own
  // A tab older than its gateway may meet a picture it cannot draw: it says so.
  const chart = picture && isCardChart(picture) ? picture : null
  // Parsed and drawn once: the card renders again as it opens, its evidence does not.
  const facts = useMemo(() => (chart || big) && <Fragment key="facts">{big && <BigReading {...big} />}{chart && <CardChart chart={chart} />}</Fragment>, [chart, big])
  const drawn = useMemo(() => (drawing ? null : (
    <CardPageText
      html={data ?? ''}
      labels={{ before: t('decisionCards.change_before'), after: t('decisionCards.change_after'), quiet: !!facts }}
      timeUp={timeUp}
      chart={facts}
    />
  )), [data, facts, drawing, timeUp, t])
  return (
    // From edge to edge of the card, so its evidence reads as one thing between the question and the answers.
    <div data-card-band="" className={`shrink-0 -mx-4 ${plain ? 'px-4 py-2.5 border-y border-border bg-bg' : drawing ? '' : 'px-4'}`}>
      <div data-testid="decision-card-page" className="overflow-hidden text-[13px] text-text [&>*:first-child]:mt-0 [&>*:last-child]:mb-0">
        {/* No hand-off: the composer draft under the tray is unsaved local state. */}
        {isError && <ErrorNotice message={t('decisionCards.page_unavailable')} variant="inline" />}
        {picture && !chart && <ErrorNotice message={t('decisionCards.chart_unavailable')} variant="inline" />}
        {drawing ? (
          <>
            {facts && <div className="px-4">{facts}</div>}
            {data && <CardFrame html={data} look={drawing.look} title={drawing.title} inPage={inPage} />}
          </>
        ) : drawn}
      </div>
    </div>
  )
}

/** The line saying the details are still being read comes this late, since they mostly are there
 *  with the card, and once there it stays this long, so it never flashes. */
const LOADING_AFTER_MS = 300
const LOADING_STAYS_MS = 400

/** Whether to say that *card*'s details are still being read, once its evidence is drawn (*on*). */
function useDetailsLoading(card: DecisionCard, on: boolean): boolean {
  const reads = on && hasPage(card)
  const { isPending, isError } = useQuery({ ...decisionCardPageQuery(card), enabled: reads })
  return useSaidLoading(reads && isPending) && !isError
}

/** Whether to say that something is still being read, while *pending*. */
export function useSaidLoading(pending: boolean): boolean {
  const [said, setSaid] = useState(false)
  const since = useRef(0)
  useEffect(() => {
    if (pending === said) return
    const wait = pending ? LOADING_AFTER_MS : Math.max(0, LOADING_STAYS_MS - (performance.now() - since.current))
    const timer = setTimeout(() => { since.current = performance.now(); setSaid(pending) }, wait)
    return () => clearTimeout(timer)
  }, [pending, said])
  return said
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
    const frame = requestAnimationFrame(() => { timer = setTimeout(() => { cancel = inOwnFrame(() => setShown(true)) }, now ? 0 : phonePace(true).ms) })
    return () => { cancelAnimationFrame(frame); clearTimeout(timer); cancel?.() }
  }, [shown, now])
  return shown || now
}

/** A page of plain words beside real pictures, or answers that each say what they do: those are the evidence, so the words stand under them. */
const isNote = (card: Facts, page: string) => !card.chart && !card.big && (!!card.images?.length || hasEffects(card.answers)) && !/<(?:h\d|pre)\b/i.test(page)

interface Facts { drawn?: boolean; chart?: CardChartData; big?: Reading; images?: readonly unknown[]; answers: readonly { effect?: string; hint?: string }[] }

/** What *page* is on *card*: a note under its answers or evidence over them, and the words that say when its Bot checked it. A drawing is evidence, and says all its words itself. */
export function readPage(card: Facts, page: string | undefined): { note: boolean; checked?: string } {
  if (page === undefined || card.drawn) return { note: false }
  const note = isNote(card, page)
  return { note, checked: checkedLine(page, note || !!card.chart || !!card.big) }
}

export function Note({ page, timeUp }: { page: string; timeUp: boolean }) {
  const { t } = useTranslation()
  return (
    <div data-testid="decision-card-note-text" className="shrink-0 text-[13px] empty:hidden [&>*:first-child]:mt-0 [&>*:last-child]:mb-0">
      <CardPageText html={page} labels={{ before: t('decisionCards.change_before'), after: t('decisionCards.change_after'), quiet: true }} timeUp={timeUp} />
    </div>
  )
}

/** The answer a press of Send sends now, or none yet. */
export function chosenAnswer(card: DecisionCard, picked: string | null): DecisionAnswer | undefined {
  // With two or more answers nothing is picked for the person unless the Bot marked one
  // recommended. A card with one answer has nothing to choose: that answer is picked.
  // An answer that cannot be taken back (`final`) is always the person's own pick.
  const answers: readonly DecisionAnswer[] = shownAnswers(card.answers)
  return answers.find(a => a.id === picked)
    ?? answers.find(a => a.recommended === true)
    ?? (answers.length === 1 && !answers[0].final ? answers[0] : undefined)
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
  /** *label* is the answer's name as the card showed it, for the done face. */
  onAnswer: (card: DecisionCard, answerId: string, label: string) => void
  /** The answer last pressed, which the gateway would not take: picked again when the card opens again. */
  pressed?: string
  /** The answer picked here before and not sent, and a new pick: the tray keeps it while the row is open. */
  kept?: string
  onPick?: (answerId: string) => void
  /** Why the last press did not go out: said beside Send, since the open card covers the page's line. */
  refused?: { text: string; onDismiss: () => void }
  /** It stands open, in front of the page. */
  front?: boolean
  /** Whether the card stands still now: a press that sends counts only then. */
  still?: () => boolean
}

const STILL = () => true

export function DecisionCardBody({ card, botName, titleId, evidenceNow, box = '', onAnswer, pressed, kept, onPick, refused, front = true, still = STILL }: DecisionCardBodyProps) {
  const { t } = useTranslation()
  const answers = useMemo(() => shownAnswers(card.answers), [card.answers]), only = onlyAnswer(answers)
  const evidence = useEvidenceShown(evidenceNow)
  const loading = useDetailsLoading(card, evidence)
  const [picked, setPicked] = useState<string | null>(kept ?? null)
  const reply = useCardReply(card, front)
  const replyId = useId()
  // While the reply is typed no answer is picked: Send sends the words. Closed, the pick is back.
  const chosen = reply.open ? undefined : chosenAnswer(card, picked ?? pressed ?? null)
  const ready = reply.open ? reply.text.trim() !== '' : !!chosen
  const send = () => {
    if (!ready) return
    if (chosen) onAnswer(card, chosen.id, chosen.label)
    else onAnswer(card, TYPED_ANSWER_ID, reply.text)
  }
  const { data, isError } = useQuery({ ...decisionCardPageQuery(card), enabled: evidence && hasPage(card) })
  const page = data?.html
  const { note, checked } = useMemo(() => readPage(card, page), [card, page])
  const images = useMemo(() => cardImages(card.images), [card.images])
  const shows = evidence && !note && !!(page || isError || card.chart || card.big)
  // The one answer whose name stands on its button alone. What it does and its picture are to read.
  const named = only && !only.final ? only : undefined
  const told = !!named && (!!named.has_picture || hasEffects(answers))
  return (
    <div className="relative isolate rounded-[inherit] flex flex-col gap-2 min-h-0 max-h-full px-4 pt-3 pb-3">
      <CardArt art={data?.art} />
      <div className="flex gap-3 justify-between shrink-0 pl-[34px] text-[12px] text-muted">
        <span className="truncate">{t('decisionCards.from_bot', { name: botName })}</span>
        {/* On this line, so the card is as tall with it as without. */}
        {loading
          ? <span role="status" className="shrink-0">{t('decisionCards.loading_details')}</span>
          : checked && <span data-testid="decision-card-checked" className="shrink-0">{checked}</span>}
      </div>
      <div className="flex flex-col gap-0.5 pb-1 shrink-0">
        {/* Read by a screen reader and holding the heading's place; the title drawn there is
            the tray card's shared one. */}
        <h3 id={titleId} data-testid="decision-card-title" data-title-slot="" className="text-[20px] leading-[1.25] font-semibold text-text break-words opacity-0 font-[family-name:var(--card-title-font,inherit)]">{card.title}</h3>
        {card.subtitle && <p className="text-[14px] leading-[1.45] text-muted break-words">{card.subtitle}</p>}
      </div>
      <CardScroll
        label={titleId}
        fit={`${box}:${shows}:${note}`}
        answers={!named && !pressSends(answers) && <AnswerChoice answers={answers} pictures={data?.pictures} chosen={chosen?.id} titleId={titleId} onPick={id => { setPicked(id); onPick?.(id); if (reply.open) reply.show(false) }} />}
      >
        {(images.length > 0 || shows || told || note) && (
          <>
            {images.length > 0 && <CardImages images={images} src={openPictureUrl(card.card_id)} title={card.title} />}
            {shows && <EvidenceView page={page} isError={isError} picture={card.chart} big={card.big} drawing={drawingOf(card)} own={lookOf(card) !== null} timeUp={checked !== undefined} />}
            {told && <OnlyAnswer answer={named} picture={data?.pictures?.[named.id]} />}
            {note && page !== undefined && <Note page={page} timeUp={checked !== undefined} />}
          </>
        )}
      </CardScroll>
      <CardReply reply={reply} id={replyId} onSend={send} />
      {/* No hand-off: the answer picked here and what the page under the tray holds are unsaved local state. */}
      {refused && <div className="shrink-0"><ErrorNotice message={refused.text} variant="inline" onDismiss={refused.onDismiss} /></div>}
      <CardActions card={card} answers={answers} chosen={chosen} reply={reply} replyId={replyId} still={still} onSend={send} onAnswer={onAnswer} />
    </div>
  )
}
