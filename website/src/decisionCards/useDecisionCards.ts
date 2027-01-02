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
 * An answer goes to the card's own chat, open on screen or not, in the background
 * (`deliverAnswer`). At the press the card leaves the list and *onSent* runs, in the same
 * render: the tray plays its whole way out and never waits for the gateway. A list the
 * gateway sends while the answer is out, or one read before the gateway took it, still holds
 * the card: it stays hidden. Several cards can be answered in a row, each on its own. The
 * sends live in the mutation cache, so a tray that mounts again finds them.
 *
 * A busy Bot's chat takes the answer the way it takes the owner's own send from the composer,
 * steered into the running turn or queued for the next one, as the owner's busy-send
 * choice for that chat says (`slotBusySteer`, sent as the body's `steer` flag).
 *
 * An answer the gateway will not take brings its card back with the answer still picked, and
 * the tray says what to do (`refused`). So does one whose question is open again under another
 * `open_id`: its answer was not kept, or was cancelled, and only a new press answers it. One whose
 * card is over (withdrawn, expired, answered elsewhere) brings nothing back. A list read that fails before any list arrived is reported as
 * `listFailed`, so an unreadable store never looks like a chat with no cards; one that
 * fails over a held list is `listStale`, so the held cards never pass for fresh ones.
 */
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQueries, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { DECISION_CARDS_QUERY_KEY, TYPED_ANSWER_ID, applyDecisionCards, decisionCardPageQuery, decisionCardsApi, hasPage, sameOpen, sameQuestion, writeDecisionCards, type DecisionCard, type DecisionCardList } from '../api/decisionCards'
import { slotBusySteer } from '../components/chat-input/busySend'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { whenPreviewFlagSaved } from '../hooks/usePreviewFlagServerSync'
import { jevAutoSendCached } from '../pages/chat/useJevAutoSend'
import { useAppStore } from '../store'
import { PREVIEW_DECISION_CARDS } from '../utils/previewFlags'
import { deliverAnswer, refusalOf } from './deliverAnswer'
import { dropOldReplyDrafts } from './replyDraft'

export interface AnswerVars {
  card: DecisionCard
  answerId: string
  /** The answer's name as the card showed it; a typed reply is its own name. */
  label: string
  /** Words the card does not hold: the owner's own, for `TYPED_ANSWER_ID`. */
  typed?: string
  /** What the composer's default Send would do on the card's chat at the press. */
  steer?: true | 'auto'
}

export const ANSWER_KEY = ['decision-card-answer']

function pendingAnswers(queryClient: QueryClient): readonly AnswerVars[] {
  return queryClient.getMutationCache().findAll({ mutationKey: ANSWER_KEY, status: 'pending' }).map(m => m.state.variables as AnswerVars)
}

const NO_CARDS: readonly DecisionCard[] = []

const noResult = () => null

/** An answer that was pressed. */
export type SentAnswer = Pick<AnswerVars, 'card' | 'answerId' | 'label'>

export function useDecisionCards(onSent?: (sent: SentAnswer) => void) {
  const on = usePreviewFlag(PREVIEW_DECISION_CARDS)
  const queryClient = useQueryClient()
  const appStore = useAppStore()
  // The card whose answer the gateway would not take last: a later press clears it.
  const [refused, setRefused] = useState<DecisionCard | null>(null)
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
    mutationFn: (v: AnswerVars) => deliverAnswer(queryClient, v),
    mutationKey: ANSWER_KEY,
    // Tried with no connection too: the retries are its own (`deliverAnswer`).
    networkMode: 'always',
    // The card leaves the held list before its send stops hiding it.
    onSuccess: card => writeDecisionCards(queryClient, { take: card }),
    onError: (e, { card }) => {
      // The open that was pressed: one that is open again stays.
      if (refusalOf(e) === 'over') writeDecisionCards(queryClient, { take: card })
      void queryClient.invalidateQueries({ queryKey: DECISION_CARDS_QUERY_KEY })
    },
  })
  // The answers on their way: read from the mutation cache, so a tray that mounts again
  // while one is out finds it.
  const [out, setOut] = useState(() => pendingAnswers(queryClient))
  // The opens that were answered: a list read before the gateway took the answer may come after.
  const [taken, setTaken] = useState<readonly Pick<DecisionCard, 'card_id' | 'open_id'>[]>([])
  // The answers the gateway would not take: a card that is back still has that answer picked,
  // so "press Send again" sends the same one.
  const [failed, setFailed] = useState<readonly AnswerVars[]>([])
  useEffect(() => {
    setOut(pendingAnswers(queryClient))
    return queryClient.getMutationCache().subscribe(e => {
      if (e.type !== 'updated' || e.mutation.options.mutationKey?.[0] !== ANSWER_KEY[0]) return
      const { action } = e, vars = e.mutation.state.variables as AnswerVars
      if (action.type !== 'success' && action.type !== 'error') return
      setOut(pendingAnswers(queryClient))
      if (action.type === 'success') {
        setTaken(t => [...t, { card_id: vars.card.card_id, open_id: vars.card.open_id }])
        setFailed(f => f.filter(x => !sameQuestion(x.card, vars.card)))
        return
      }
      // Nothing is said of a question the Bot has since replaced: the card asks the new one.
      const now = queryClient.getQueryData<DecisionCardList>(DECISION_CARDS_QUERY_KEY)?.cards.find(c => c.card_id === vars.card.card_id)
      if (now ? !sameQuestion(now, vars.card) : refusalOf(action.error) === 'over') return
      setRefused(vars.card)
      setFailed(f => [...f.filter(x => !sameQuestion(x.card, vars.card)), vars])
    })
  }, [queryClient])
  const held = on ? (list.data?.cards ?? NO_CARDS) : NO_CARDS
  const cards = useMemo(
    () => (out.length || taken.length ? held.filter(c => !out.some(s => sameQuestion(s.card, c)) && !taken.some(s => sameOpen(s, c))) : held),
    [held, out, taken],
  )
  useEffect(dropOldReplyDrafts, [])
  /** The answer last pressed on *card*, which the gateway would not take. */
  const pressed = (card: DecisionCard): string | undefined => failed.find(s => sameQuestion(s.card, card))?.answerId
  // Each card's page is read as the card arrives, so a card opens at its full height with
  // its evidence on it. Nothing here draws them, so an arriving page renders nothing.
  useQueries({ queries: cards.filter(hasPage).map(decisionCardPageQuery), combine: noResult })
  // Only a read that never produced a list: a failed re-read keeps the list it had.
  const listFailed = on && list.isError && list.data === undefined
  // A re-read failed while a list is held: the cards stay, and the tray says they may
  // be out of date, so a held list never passes for a fresh one.
  const listStale = on && list.isError && list.data !== undefined
  /** Send *answerId* for *card*, which leaves the list now; false when its answer is on its
   *  way already. The busy-send choice is read at the press. */
  const answer = (card: DecisionCard, answerId: string, label: string): boolean => {
    // From the cache, not from the render: a second press in the same frame finds the first.
    if (pendingAnswers(queryClient).some(s => sameQuestion(s.card, card))) return false
    setRefused(null)
    const steer = slotBusySteer(appStore.getState(), card.slot, jevAutoSendCached(queryClient))
    send.mutate({ card, answerId, label, ...(answerId === TYPED_ANSWER_ID ? { typed: label } : {}), ...(steer ? { steer } : {}) })
    // In the press's own render, so the card is never taken for a withdrawn one in between.
    setOut(pendingAnswers(queryClient))
    onSent?.({ card, answerId, label })
    return true
  }
  return { on, loaded: on && list.data !== undefined, cards, pressed, listFailed, listStale, refused, answer, dismissRefused: () => setRefused(null) }
}
