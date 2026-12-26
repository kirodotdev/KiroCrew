/**
 * The owner's open decision cards, from every Bot and chat, and the answer to one.
 *
 * Reads nothing while the `decision_cards` Feature Preview is off: the query is
 * disabled, so neither a mount nor a reconnect asks the gateway. With it on, the
 * gateway's list and its `decision_cards_changed` frames share one cache
 * (`api/decisionCards.ts`), in the gateway's order.
 *
 * Each listed card's evidence page is read once, ahead of its opening.
 *
 * An answer goes to the card's own chat, open on screen or not: the gateway answers
 * only into a thread it holds, so a send it refuses with `card_target_invalid` opens
 * the Bot's thread (the same get-or-create the Bot's chat page runs) and sends once more.
 *
 * A pressed card stays in the list, in its place, until its send settles, queued sends
 * included, also while a newer gateway list no longer holds it: `sending` names it and the
 * answer pressed. Only once the gateway took the answer does the card leave and *onSent*
 * run; a refused card never moved, so it is simply answerable again. A busy
 * Bot's chat takes the answer the way it takes the owner's own send from the composer,
 * steered into the running turn or queued for the next one, as the owner's busy-send
 * choice for that chat says (`slotBusySteer`, sent as the body's `steer` flag). Several
 * cards can be answered in a row: each press is its own send, and the sends go out one
 * after another in the order pressed (one mutation scope). A second press of a card
 * whose answer is on its way sends nothing. The sends live in the mutation cache, so a
 * tray that mounts again finds them. When a send fails because the card is gone or
 * already answered, the card leaves the list as a withdrawn one does; either way the tray
 * says why. A list read that fails before any list arrived is reported as
 * `listFailed`, so an unreadable store never looks like a chat with no cards; one that
 * fails over a held list is `listStale`, so the held cards never pass for fresh ones.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { useMutation, useQueries, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { apiErrorCode } from '../api/apiError'
import { api } from '../api/client'
import { DECISION_CARDS_QUERY_KEY, applyDecisionCards, decisionCardPageQuery, decisionCardsApi, sameQuestion, writeDecisionCards, type DecisionCard, type DecisionCardList } from '../api/decisionCards'
import { slotBusySteer } from '../components/chat-input/busySend'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { whenPreviewFlagSaved } from '../hooks/usePreviewFlagServerSync'
import { jevAutoSendCached } from '../pages/chat/useJevAutoSend'
import { useAppStore } from '../store'
import { PREVIEW_DECISION_CARDS } from '../utils/previewFlags'

/** Why an answer did not go out, as the tray words it. */
export type AnswerRefusal =
  | { kind: 'gone' }
  | { kind: 'answered' }
  | { kind: 'answering' }
  | { kind: 'not_sent' }

const GONE_CODES: ReadonlySet<string> = new Set(['decision_card_not_found'])
const ANSWERED_CODES: ReadonlySet<string> = new Set(['decision_card_answered'])
// Another press holds the card and its answer is not saved yet: that send can still
// fail and reopen the card, whose frame then brings it back to this list.
const ANSWERING_CODES: ReadonlySet<string> = new Set(['decision_card_answering'])
export function refusalOf(e: unknown): AnswerRefusal {
  const code = apiErrorCode(e)
  if (GONE_CODES.has(code)) return { kind: 'gone' }
  if (ANSWERED_CODES.has(code)) return { kind: 'answered' }
  if (ANSWERING_CODES.has(code)) return { kind: 'answering' }
  return { kind: 'not_sent' }
}

/** The card did not go out and is still open: it belongs back in the list. */
function stillOpen(r: AnswerRefusal): boolean {
  return r.kind !== 'gone' && r.kind !== 'answered' && r.kind !== 'answering'
}

interface AnswerVars {
  card: DecisionCard
  answerId: string
  /** The answer's name as the card showed it. */
  label: string
  /** The cards before it in the row at the press: where it stays if a newer list drops it. */
  before: readonly string[]
  /** What the composer's default Send would do on the card's chat at the press. */
  steer?: true | 'auto'
}

/** One mutation scope: the answers go out one at a time, in the order pressed. */
const ANSWER_SCOPE = { id: 'decision-card-answer' }
const ANSWER_KEY = ['decision-card-answer']

const MEMBER_SLOT_PREFIX = 'member-'
const MEMORY_SUFFIX = '.memory-'

/** The Bot's slug a member thread's slot key names (`member-<slug>[.memory-<store>]`). */
export function memberSlugOf(slot: string): string | null {
  if (!slot.startsWith(MEMBER_SLOT_PREFIX)) return null
  const rest = slot.slice(MEMBER_SLOT_PREFIX.length)
  const cut = rest.indexOf(MEMORY_SUFFIX)
  return (cut < 0 ? rest : rest.slice(0, cut)) || null
}

function pendingAnswers(queryClient: QueryClient): readonly AnswerVars[] {
  return queryClient.getMutationCache().findAll({ mutationKey: ANSWER_KEY, status: 'pending' }).map(m => m.state.variables as AnswerVars)
}

/** The gateway's cards, with each card still being sent that its list no longer holds in the place it had. */
function withSending(held: readonly DecisionCard[], sending: readonly AnswerVars[]): readonly DecisionCard[] {
  // A new open under the same id is another question: it shows, and the old one does not.
  const missing = sending.filter(s => !held.some(c => c.card_id === s.card.card_id))
  if (!missing.length) return held
  const out = [...held]
  for (const s of [...missing].sort((a, b) => a.before.length - b.before.length)) {
    out.splice(out.findLastIndex(c => s.before.includes(c.card_id)) + 1, 0, s.card)
  }
  return out
}

const NO_CARDS: readonly DecisionCard[] = []

async function answerAnywhere({ card, answerId, steer }: AnswerVars): Promise<void> {
  try {
    await decisionCardsApi.answer(card, answerId, steer)
  } catch (e) {
    const slug = memberSlugOf(card.slot)
    if (apiErrorCode(e) !== 'card_target_invalid' || !slug) throw e
    await api.memberThread(slug)
    await decisionCardsApi.answer(card, answerId, steer)
  }
}

const noResult = () => null

/** An answer the gateway took. */
export type SentAnswer = Pick<AnswerVars, 'card' | 'answerId' | 'label'>

export function useDecisionCards(onSent?: (sent: SentAnswer) => void) {
  const on = usePreviewFlag(PREVIEW_DECISION_CARDS)
  const queryClient = useQueryClient()
  const appStore = useAppStore()
  // The newest press's refusal: a later press clears it, as a new send would.
  const [refusal, setRefusal] = useState<{ card: DecisionCard; refusal: AnswerRefusal } | null>(null)
  const list = useQuery({
    queryKey: DECISION_CARDS_QUERY_KEY,
    // Through the same apply as a frame, against the list held when the read answers
    // (read after the await): a read that answers late keeps the newer list.
    // The switch's queued save lands first: a read sent before it would meet the
    // gateway still off and answer 404. A refused save turns the switch back off,
    // which disables this query and hides whatever that read answers.
    queryFn: async ({ signal }) => {
      await whenPreviewFlagSaved(PREVIEW_DECISION_CARDS)
      const read = await decisionCardsApi.list(signal)
      return applyDecisionCards(queryClient.getQueryData<DecisionCardList>(DECISION_CARDS_QUERY_KEY), read) as DecisionCardList
    },
    enabled: on,
    retry: false,
    staleTime: 5_000,
  })
  const send = useMutation({
    mutationFn: answerAnywhere,
    mutationKey: ANSWER_KEY,
    scope: ANSWER_SCOPE,
    // Sent at once with no connection too, so it fails and says so: held until the connection
    // is back, it would stand on "Sending…" with every later answer behind it.
    networkMode: 'always',
    // The answered card leaves the held list before its send stops keeping it, so a list
    // read while the send was out never shows it again.
    onSuccess: (_data, { card }) => writeDecisionCards(queryClient, { take: card }),
    onError: (e, { card }) => {
      const open = stillOpen(refusalOf(e))
      if (!open) writeDecisionCards(queryClient, { take: card })
      const read = queryClient.invalidateQueries({ queryKey: DECISION_CARDS_QUERY_KEY })
      const held = queryClient.getQueryData<DecisionCardList>(DECISION_CARDS_QUERY_KEY)
      // A list that came while the send was out dropped the card. The gateway opens a card
      // again when its answer did not go out, so the card keeps its place until the fresh
      // list says whether it is still open.
      return open && !held?.cards.some(c => sameQuestion(c, card)) ? read : undefined
    },
  })
  // The answers on their way, queued ones included, in the order pressed: read from the
  // mutation cache, so a tray that mounts again while a send is out finds it.
  const [out, setOut] = useState(() => pendingAnswers(queryClient))
  // The answers whose send failed: a card opened again still has that answer picked, so
  // "press Send again" sends the same one.
  const [failed, setFailed] = useState<readonly AnswerVars[]>([])
  const heard = useRef(onSent)
  heard.current = onSent
  useEffect(() => {
    setOut(pendingAnswers(queryClient))
    return queryClient.getMutationCache().subscribe(e => {
      if (e.type !== 'updated' || e.mutation.options.mutationKey?.[0] !== ANSWER_KEY[0]) return
      const { action } = e, vars = e.mutation.state.variables as AnswerVars
      if (action.type === 'pending') setOut(pendingAnswers(queryClient))
      if (action.type !== 'success' && action.type !== 'error') return
      // One render for the end of a send: the card stops being held here as the tray hears
      // what became of it, so a sent card is never taken for a withdrawn one in between.
      flushSync(() => {
        setOut(pendingAnswers(queryClient))
        const others = (f: readonly AnswerVars[]) => f.filter(x => !sameQuestion(x.card, vars.card))
        if (action.type === 'success') {
          setFailed(others)
          heard.current?.(vars)
        } else {
          // Nothing is said of a question the Bot has since replaced: the card asks the new one.
          const replaced = queryClient.getQueryData<DecisionCardList>(DECISION_CARDS_QUERY_KEY)?.cards
            .some(c => c.card_id === vars.card.card_id && !sameQuestion(c, vars.card))
          if (!replaced) setRefusal({ card: vars.card, refusal: refusalOf(action.error) })
          setFailed(f => [...others(f), vars])
        }
      })
    })
  }, [queryClient])
  const held = on ? (list.data?.cards ?? NO_CARDS) : NO_CARDS
  const cards = useMemo(() => (on ? withSending(held, out) : NO_CARDS), [on, held, out])
  /** Each card whose answer is on its way, and the answer pressed. */
  const sending = useMemo(() => new Map(
    out.filter(s => cards.some(c => sameQuestion(c, s.card))).map(s => [s.card.card_id, s.answerId]),
  ), [cards, out])
  /** The answer last pressed on *card*, on its way or refused. */
  const pressed = (card: DecisionCard): string | undefined => [...out, ...failed].find(s => sameQuestion(s.card, card))?.answerId
  // Each card's page is read as the card arrives, so a card opens at its full height with
  // its evidence on it. Nothing here draws them, so an arriving page renders nothing.
  useQueries({ queries: cards.filter(c => c.has_body).map(decisionCardPageQuery), combine: noResult })
  // Only a read that never produced a list: a failed re-read keeps the list it had.
  const listFailed = on && list.isError && list.data === undefined
  // A re-read failed while a list is held: the cards stay, and the tray says they may
  // be out of date, so a held list never passes for a fresh one.
  const listStale = on && list.isError && list.data !== undefined
  /** Send *answerId* for *card*, after any answer still on its way; false when this
   *  card's own answer already is. The busy-send choice is read at the press. */
  const answer = (card: DecisionCard, answerId: string, label: string): boolean => {
    // From the cache, not from the render: a second press in the same frame finds the first.
    if (pendingAnswers(queryClient).some(s => sameQuestion(s.card, card))) return false
    setRefusal(null)
    const steer = slotBusySteer(appStore.getState(), card.slot, jevAutoSendCached(queryClient))
    const before = cards.slice(0, Math.max(0, cards.findIndex(c => c.card_id === card.card_id))).map(c => c.card_id)
    send.mutate({ card, answerId, label, before, ...(steer ? { steer } : {}) })
    return true
  }
  return { on, loaded: on && list.data !== undefined, cards, sending, pressed, listFailed, listStale, refusal, answer, dismissRefusal: () => setRefusal(null) }
}
