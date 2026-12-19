/**
 * Decision cards: a Bot's question with one to four answers, kept by the gateway.
 *
 * The gateway is the authority. `GET /api/decision-cards` lists every open card and
 * the owner socket's `decision_cards_changed` frame carries the same list whenever it
 * changes; both land in one React Query cache. An answer is the ordinary chat send
 * with `origin: "decision_card"`: the gateway takes the words from the card.
 * Everything here runs only while the `decision_cards` Feature Preview is on.
 */
import type { QueryClient } from '@tanstack/react-query'
import { apiTransport } from './apiTransport'
import { mintSendId } from '../utils/sendDelivery'

/** The id of the answer that sends the card's `later_send` text. */
export const LATER_ANSWER_ID = 'later'

/** The owner socket frame that carries the whole open list. */
export const DECISION_CARDS_WS_EVENT = 'decision_cards_changed'

export const DECISION_CARDS_QUERY_KEY = ['decision-cards'] as const
/** One open of a card: the Bot can withdraw a card and open another under its id. */
export const decisionCardPageKey = (cardId: string, openId = '') => ['decision-card-page', cardId, openId] as const

export interface DecisionAnswer {
  id: string
  label: string
  send: string
  recommended?: boolean
}

export interface DecisionCard {
  card_id: string
  /** Which open of the card this is: a card opened again under its id is another question. */
  open_id?: string
  /** The chat slot the card answers into: the Bot's own DM thread. */
  slot: string
  owner_kind: string
  owner_name: string
  kind: string
  title: string
  subtitle?: string
  answers: DecisionAnswer[]
  later_send?: string
  has_later?: boolean
  has_body?: boolean
  created_at?: string
  expires_at?: string
}

function isAnswer(v: unknown): v is DecisionAnswer {
  const a = v as Partial<DecisionAnswer> | null
  return !!a && typeof a.id === 'string' && typeof a.label === 'string' && typeof a.send === 'string'
}

export function isDecisionCard(v: unknown): v is DecisionCard {
  const c = v as Partial<DecisionCard> | null
  return !!c && typeof c.card_id === 'string' && typeof c.slot === 'string'
    && typeof c.title === 'string' && Array.isArray(c.answers) && c.answers.every(isAnswer)
}

/** The open cards and the version the gateway gave them (`decision_cards.listing`). */
export interface DecisionCardList {
  /** The gateway run that counted `seq`; a restarted gateway has a higher one. */
  epoch: number
  seq: number
  cards: DecisionCard[]
}

/** A list body or frame as a versioned list, or null when it is not one. Bad cards are dropped. */
export function parseList(body: unknown): DecisionCardList | null {
  const b = body as { epoch?: unknown; seq?: unknown; cards?: unknown } | null
  if (!b || typeof b.epoch !== 'number' || typeof b.seq !== 'number' || !Array.isArray(b.cards)) return null
  return { epoch: b.epoch, seq: b.seq, cards: b.cards.filter(isDecisionCard) }
}

/** A list's version: the gateway run and its count of changes a read can see. */
export type DecisionCardsVersion = Pick<DecisionCardList, 'epoch' | 'seq'>

/**
 * One update of the held list: a list from the gateway (a read or a frame), a press
 * taking its card out at once (`take`), or a refused press putting it back (`putBack`,
 * with the version the press took it from and where it sat).
 */
export type DecisionCardsUpdate =
  | DecisionCardList
  | { take: string }
  | { putBack: DecisionCard; at: number; from: DecisionCardsVersion | undefined }

function sameVersion(a: DecisionCardsVersion | undefined, b: DecisionCardsVersion | undefined): boolean {
  return !!a && !!b && a.epoch === b.epoch && a.seq === b.seq
}

/**
 * The one function every update of the list goes through, with one rule: the gateway's
 * newest list wins. A list from the gateway replaces the held one when it comes from
 * another gateway run (another `epoch`) or names a higher `seq` in the same run, so a
 * read that answers after a newer frame, or a frame older than a read, changes nothing. A local edit keeps the held version, so a read of that
 * same version cannot undo it, and a put-back lands only while the held list is still
 * the version its press edited: a newer list is the truth and holds the card if it is
 * still open.
 */
export function applyDecisionCards(
  held: DecisionCardList | undefined,
  update: DecisionCardsUpdate,
): DecisionCardList | undefined {
  if ('take' in update) return held && { ...held, cards: held.cards.filter(c => c.card_id !== update.take) }
  if ('putBack' in update) {
    const card = update.putBack
    if (!held || !sameVersion(held, update.from) || held.cards.some(c => c.card_id === card.card_id)) return held
    const cards = [...held.cards]
    cards.splice(Math.min(Math.max(update.at, 0), cards.length), 0, card)
    return { ...held, cards }
  }
  if (!held) return update
  // Another epoch is another gateway run: the one this tab reaches now (the old run's
  // reads and frames end with it), whatever its wall clock says, so it replaces the list.
  const newer = update.epoch !== held.epoch || update.seq > held.seq
  return newer ? update : held
}

export const decisionCardsApi = {
  list: async (): Promise<DecisionCardList> => {
    const { get, j } = apiTransport
    const list = parseList(await get('/api/decision-cards').then(j))
    if (!list) throw new Error('decision cards: the list has no version')
    return list
  },
  /** The card's own page as its Bot wrote it (redacted when it opened). */
  page: async (cardId: string, openId = ''): Promise<string> => {
    const { get, j } = apiTransport
    const open = openId ? `?open=${encodeURIComponent(openId)}` : ''
    const body = await get(`/api/decision-cards/${encodeURIComponent(cardId)}/frame${open}`).then(j) as { html?: unknown }
    return typeof body?.html === 'string' ? body.html : ''
  },
  /** Answer *card* with *answerId*: one chat send into the card's own thread. */
  answer: async (card: Pick<DecisionCard, 'card_id' | 'slot' | 'open_id'>, answerId: string): Promise<void> => {
    const { post, j } = apiTransport
    await post('/api/chat?ws=1', {
      slot: card.slot,
      message: '',
      origin: 'decision_card',
      // The open the person saw: an answer to a card replaced since is refused.
      decision: { card_id: card.card_id, answer_id: answerId, open_id: card.open_id },
      // Echoed back by the gateway: the answer's row has no bubble of its own, so the
      // echo is the one way an open tab draws it (as `sendCardReply` does).
      meta: { sendId: mintSendId() },
    }).then(j)
  },
}

/** Apply *update* to the cached list through `applyDecisionCards`. */
export function writeDecisionCards(queryClient: QueryClient, update: DecisionCardsUpdate): void {
  queryClient.setQueryData<DecisionCardList | undefined>(DECISION_CARDS_QUERY_KEY, held => applyDecisionCards(held, update))
}

/** Fold one `decision_cards_changed` frame into the cache: it holds the whole list. */
export function applyDecisionCardsFrame(queryClient: QueryClient, data: unknown): void {
  const list = parseList(data)
  if (list) writeDecisionCards(queryClient, list)
}
