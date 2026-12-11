/**
 * The owner's open decision cards, from every Bot and chat, and the answer to one.
 *
 * Reads nothing while the `decision_cards` Feature Preview is off: the query is
 * disabled, so neither a mount nor a reconnect asks the gateway. With it on, the
 * gateway's list and its `decision_cards_changed` frames share one cache
 * (`api/decisionCards.ts`), in the gateway's order.
 *
 * An answer goes to the card's own chat, open on screen or not: the gateway answers
 * only into a thread it holds, so a send it refuses with `card_target_invalid` opens
 * the Bot's thread (the same get-or-create the Bot's chat page runs) and sends once more.
 *
 * A pressed card leaves the list at once. When the send then fails for any reason
 * but the card being gone or already answered, the card comes back where it was and
 * the tray says why: the thread is busy, it waits on an approval or a question, too
 * many answers went out at once, or the answer did not reach the gateway. A second press while a send is on its way
 * sends nothing. A list read that fails before any list arrived is reported as
 * `listFailed`, so an unreadable store never looks like a chat with no cards; one that
 * fails over a held list is `listStale`, so the held cards never pass for fresh ones.
 */
import { useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiErrorCode } from '../api/apiError'
import { api } from '../api/client'
import { DECISION_CARDS_QUERY_KEY, applyDecisionCards, decisionCardsApi, writeDecisionCards, type DecisionCard, type DecisionCardList } from '../api/decisionCards'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_DECISION_CARDS } from '../utils/previewFlags'

/** Why an answer did not go out, as the tray words it. */
export type AnswerRefusal =
  | { kind: 'gone' }
  | { kind: 'answered' }
  | { kind: 'busy' }
  | { kind: 'waiting' }
  | { kind: 'rate_limited' }
  | { kind: 'not_sent' }

const GONE_CODES: ReadonlySet<string> = new Set(['decision_card_not_found'])
const ANSWERED_CODES: ReadonlySet<string> = new Set(['decision_card_answering', 'decision_card_answered'])
// The thread's own "not now" (card_send.py): nothing went out, so the card comes back.
const NOT_NOW: Readonly<Record<string, AnswerRefusal>> = {
  card_send_slot_busy: { kind: 'busy' },
  card_send_pending_decision: { kind: 'waiting' },
  card_send_rate_limited: { kind: 'rate_limited' },
}

export function refusalOf(e: unknown): AnswerRefusal {
  const code = apiErrorCode(e)
  if (GONE_CODES.has(code)) return { kind: 'gone' }
  if (ANSWERED_CODES.has(code)) return { kind: 'answered' }
  return NOT_NOW[code] ?? { kind: 'not_sent' }
}

/** The card did not go out and is still open: it belongs back in the list. */
function stillOpen(r: AnswerRefusal): boolean {
  return r.kind !== 'gone' && r.kind !== 'answered'
}

interface AnswerVars {
  card: DecisionCard
  answerId: string
}

const MEMBER_SLOT_PREFIX = 'member-'
const MEMORY_SUFFIX = '.memory-'

/** The Bot's slug a member thread's slot key names (`member-<slug>[.memory-<store>]`). */
export function memberSlugOf(slot: string): string | null {
  if (!slot.startsWith(MEMBER_SLOT_PREFIX)) return null
  const rest = slot.slice(MEMBER_SLOT_PREFIX.length)
  const cut = rest.indexOf(MEMORY_SUFFIX)
  return (cut < 0 ? rest : rest.slice(0, cut)) || null
}

async function answerAnywhere({ card, answerId }: AnswerVars): Promise<void> {
  try {
    await decisionCardsApi.answer(card, answerId)
  } catch (e) {
    const slug = memberSlugOf(card.slot)
    if (apiErrorCode(e) !== 'card_target_invalid' || !slug) throw e
    await api.memberThread(slug)
    await decisionCardsApi.answer(card, answerId)
  }
}

export function useDecisionCards() {
  const on = usePreviewFlag(PREVIEW_DECISION_CARDS)
  const queryClient = useQueryClient()
  // Synchronous, so a second press in the same frame finds the first one.
  const inFlight = useRef<string | null>(null)
  const list = useQuery({
    queryKey: DECISION_CARDS_QUERY_KEY,
    // Through the same apply as a frame, against the list held when the read answers
    // (read after the await): a read that answers late keeps the newer list.
    queryFn: async () => {
      const read = await decisionCardsApi.list()
      return applyDecisionCards(queryClient.getQueryData<DecisionCardList>(DECISION_CARDS_QUERY_KEY), read) as DecisionCardList
    },
    enabled: on,
    retry: false,
    staleTime: 5_000,
  })
  const send = useMutation({
    mutationFn: answerAnywhere,
    onMutate: ({ card }) => {
      const held = queryClient.getQueryData<DecisionCardList>(DECISION_CARDS_QUERY_KEY)
      const at = held?.cards.findIndex(c => c.card_id === card.card_id) ?? -1
      writeDecisionCards(queryClient, { take: card.card_id })
      return { at: at < 0 ? Number.MAX_SAFE_INTEGER : at, from: held && { epoch: held.epoch, seq: held.seq } }
    },
    onError: (e, { card }, ctx) => {
      // Back where it was, by the same rule as every other update (applyDecisionCards).
      if (stillOpen(refusalOf(e))) writeDecisionCards(queryClient, { putBack: card, at: ctx?.at ?? 0, from: ctx?.from })
      void queryClient.invalidateQueries({ queryKey: DECISION_CARDS_QUERY_KEY })
    },
    onSettled: () => {
      inFlight.current = null
    },
  })
  const cards = on ? (list.data?.cards ?? []) : []
  // Only a read that never produced a list: a failed re-read keeps the list it had.
  const listFailed = on && list.isError && list.data === undefined
  // A re-read failed while a list is held: the cards stay, and the tray says they may
  // be out of date, so a held list never passes for a fresh one.
  const listStale = on && list.isError && list.data !== undefined
  const refusal = send.isError && send.variables
    ? { cardId: send.variables.card.card_id, refusal: refusalOf(send.error) }
    : null
  /** Send *answerId* for *card*; false when another answer is still on its way. */
  const answer = (card: DecisionCard, answerId: string): boolean => {
    if (inFlight.current !== null) return false
    inFlight.current = card.card_id
    send.mutate({ card, answerId })
    return true
  }
  return { on, cards, listFailed, listStale, sending: send.isPending, refusal, answer, dismissRefusal: () => send.reset() }
}
