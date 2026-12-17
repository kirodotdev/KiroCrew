/**
 * The change cards of one chat slot.
 *
 * The gateway is the authority: this caches `GET /api/cards/pending?slot=` in
 * React Query and the socket folds every owner `card_update` frame into the
 * same cache (`applyCardUpdate`). A reconnect re-reads it, since frames are
 * one-shot.
 */
import { useCallback } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { cardsApi, cardsQueryKey, mergeCard, type Card } from '../api/cards'

const LIVE: ReadonlySet<string> = new Set(['pending', 'applying'])

/** How often a slot's cards are read again while one can change with no frame to
 *  this tab: a live card can expire server-side while the tab sleeps, and a read
 *  answered while a step ran can land after that step's end frame. */
export function cardsRereadMs(cards: readonly Card[]): number | false {
  return cards.some(c => LIVE.has(c.status) || c.step_running === true) ? 60_000 : false
}

export function useChangeCards(slot: string | null) {
  const queryClient = useQueryClient()
  const key = cardsQueryKey(slot)
  const { data: cards = [], error, isSuccess } = useQuery({
    queryKey: key,
    queryFn: () => cardsApi.pending(slot as string),
    enabled: !!slot,
    refetchOnWindowFocus: true,
    refetchInterval: q => cardsRereadMs(q.state.data ?? []),
    retry: false,
    staleTime: 5_000,
  })

  /** Fold a card the gateway just returned into the cache. */
  const store = useCallback((c: Card | null) => {
    if (c) queryClient.setQueryData<Card[]>(cardsQueryKey(c.slot_key), prev => mergeCard(prev, c))
  }, [queryClient])

  /** Re-read the slot's cards: the result of an apply or undo is the gateway's. */
  const refresh = useCallback(() => queryClient.invalidateQueries({ queryKey: cardsQueryKey(slot) }), [queryClient, slot])

  const remove = useCallback((id: string) => {
    queryClient.setQueryData<Card[]>(cardsQueryKey(slot), prev => (prev ?? []).filter(c => c.id !== id))
  }, [queryClient, slot])

  // `isSuccess` says `cards` is the slot's loaded list: while a failed first
  // read is re-read the query is pending again with no error, and the `[]`
  // default is not an answer.
  return { cards, error, isSuccess, store, refresh, remove }
}

export { CHANGE_CARDS_QUERY_PREFIX } from '../api/cards'
