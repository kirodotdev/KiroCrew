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

/** The id of a reply the owner typed: the send's `message` is the answer. No Bot's answer can have it. */
export const TYPED_ANSWER_ID = '_typed'
/** The owner will not answer the card. The gateway words it for the Bot; no Bot's answer can have it. */
export const DECLINED_ANSWER_ID = '_declined'

/** The owner socket frame that carries the whole open list. */
export const DECISION_CARDS_WS_EVENT = 'decision_cards_changed'

export const DECISION_CARDS_QUERY_KEY = ['decision-cards'] as const
/** One question of a card (`sameQuestion`): the Bot can withdraw a card and open another under its id. */
export const decisionCardPageKey = (cardId: string, question = '') => ['decision-card-page', cardId, question] as const

export interface DecisionAnswer {
  id: string
  /** The button's words, which are what goes out. */
  label: string
  /** What happens if the person picks it, in one sentence. */
  effect?: string
  /** A few words that tell it from the others, such as its size. */
  hint?: string
  recommended?: boolean
  /** It cannot be taken back: the person picks it and presses Send, and no answer beside it is recommended. */
  final?: boolean
  /** The card's page holds a picture of it (`CardPage.pictures`). */
  has_picture?: boolean
}

/** A card's own colours, as `#rrggbb`, and how its corners and its title are drawn (`cardLook`). */
export interface CardLook {
  surface: string
  ink: string
  muted: string
  accent: string
  radius?: number
  title?: 'sans' | 'serif'
}

/** What the gateway sends of a card only when it is asked: the page its Bot wrote or drew, the
 *  drawing behind the card (an SVG), and a picture for each answer that has one, as an `<img>` takes it. */
export interface CardPage { html: string; art?: string; pictures?: Readonly<Record<string, string>> }

/** A real picture the card shows, by its file's name (`cardImages`), and its size in pixels. */
export interface CardImage { file: string; width: number; height: number; caption?: string }

/** Where an open card's picture is read, and an answered one's: its chat keeps its own copy. */
export const openPictureUrl = (cardId: string) => (file: string): string => `/api/decision-cards/${encodeURIComponent(cardId)}/picture/${encodeURIComponent(file)}`
export const answeredPictureUrl = (slot: string) => (file: string): string => `/api/chat/slots/${encodeURIComponent(slot)}/card-picture/${encodeURIComponent(file)}`

const PICTURE_FILE = /^[0-9a-f]{32}\.webp$/
/** The pictures of a card or an answered face, without any this tab cannot draw. */
export function cardImages(v: unknown): CardImage[] {
  return !Array.isArray(v) ? [] : v.filter((i): i is CardImage => {
    const m = i as Partial<CardImage> | null
    return !!m && typeof m.file === 'string' && PICTURE_FILE.test(m.file) && Number(m.width) > 0 && Number(m.height) > 0
      && (m.caption === undefined || typeof m.caption === 'string')
  })
}

/** Answers' pictures as an `<img>` takes them: a `data:` URL as it is, a kept file (`file:<name>`) by its address. */
export function answerPictures(v: unknown, url: (file: string) => string): Readonly<Record<string, string>> | undefined {
  if (!v || typeof v !== 'object') return undefined
  return Object.fromEntries(Object.entries(v).flatMap(([id, p]: [string, unknown]) => {
    if (typeof p !== 'string') return []
    if (p.startsWith('data:image/')) return [[id, p]]
    return p.startsWith('file:') && PICTURE_FILE.test(p.slice(5)) ? [[id, url(p.slice(5))]] : []
  }))
}

/** One reading the card draws large, before and after. */
export interface BigReading { name: string; now: string; to: string }

/** One thing that is set now, and what it becomes. */
export interface SettingChange { name: string; now: string; to: string }

export interface TimelineRow {
  name: string
  /** 24-hour `HH:MM`; a `to` earlier than its `from` is the next day. */
  from: string
  to: string
  /** Where the row starts instead, if the person says yes. */
  move_to?: string
}

/** The facts a card draws as a picture, checked by the gateway (`decision_card_chart`). */
export type CardChartData =
  | { type: 'checks'; rows: { name: string; state: 'ok' | 'bad'; note?: string }[] }
  | { type: 'changes'; rows: SettingChange[] }
  | { type: 'scale'; unit?: string; limit: number; to?: number; values: number[] }
  | { type: 'timeline'; rows: TimelineRow[] }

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
  has_body?: boolean
  /** A drawing stands behind the card. */
  has_art?: boolean
  /** Its page is a drawing, shown in a locked frame (`CardFrame`), not text. */
  drawn?: boolean
  look?: CardLook
  chart?: CardChartData
  big?: BigReading
  images?: CardImage[]
  created_at?: string
  expires_at?: string
}

/** Whether there is a page, a backdrop or a picture to read for *card*. */
export const hasPage = (card: DecisionCard): boolean => card.has_body === true || card.has_art === true || card.answers.some(a => a.has_picture === true)

/** A page read's body as a page; null when it holds nothing of one. *url*: `answerPictures`. */
function parsePage(body: unknown, url: (file: string) => string): CardPage | null {
  const b = body as { html?: unknown; art?: unknown; pictures?: unknown } | null
  if (!b || typeof b !== 'object') return null
  const html = typeof b.html === 'string' ? b.html : ''
  const art = typeof b.art === 'string' ? b.art : undefined
  const pictures = answerPictures(b.pictures, url)
  return html || art || pictures ? { html, ...(art ? { art } : {}), ...(pictures ? { pictures } : {}) } : null
}

/** Whether this tab knows how to draw *v*. */
export function isCardChart(v: CardChartData): boolean {
  return v.type === 'checks' || v.type === 'changes' || v.type === 'scale' || v.type === 'timeline'
}

function isAnswer(v: unknown): v is DecisionAnswer {
  const a = v as Partial<DecisionAnswer> | null
  return !!a && typeof a.id === 'string' && typeof a.label === 'string'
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

/**
 * One update of the held list: a list from the gateway (a read or a frame), or an
 * answered card leaving it (`take`).
 */
export type DecisionCardsUpdate =
  | DecisionCardList
  | { take: Pick<DecisionCard, 'card_id' | 'open_id'> }

/** Whether *a* and *b* are the same open of the same card. */
export function sameOpen(a: Pick<DecisionCard, 'card_id' | 'open_id'>, b: Pick<DecisionCard, 'card_id' | 'open_id'>): boolean {
  return a.card_id === b.card_id && a.open_id === b.open_id
}

/**
 * Whether *a* and *b* ask the same question. The gateway gives a card another `open_id`
 * when its answer did not go through; only a card the Bot opened anew has another
 * `created_at`.
 */
export function sameQuestion(
  a: Pick<DecisionCard, 'card_id' | 'open_id' | 'created_at'>,
  b: Pick<DecisionCard, 'card_id' | 'open_id' | 'created_at'>,
): boolean {
  return sameOpen(a, b) || (a.card_id === b.card_id && a.created_at !== undefined && a.created_at === b.created_at)
}

/**
 * The one function every update of the list goes through, with one rule: the gateway's
 * newest list wins. A list from the gateway replaces the held one when it comes from
 * another gateway run (another `epoch`) or names a higher `seq` in the same run, so a
 * read that answers after a newer frame, or a frame older than a read, changes nothing.
 * A take keeps the held version, so a read of that same version cannot undo it.
 */
export function applyDecisionCards(
  held: DecisionCardList | undefined,
  update: DecisionCardsUpdate,
): DecisionCardList | undefined {
  // The exact open that was answered: a replacement under the same card id stays.
  if ('take' in update) return held && { ...held, cards: held.cards.filter(c => !sameOpen(c, update.take)) }
  if (!held) return update
  // Another epoch is another gateway run: the one this tab reaches now (the old run's
  // reads and frames end with it), whatever its wall clock says, so it replaces the list.
  const newer = update.epoch !== held.epoch || update.seq > held.seq
  return newer ? update : held
}

/** The chat row an answered card is drawn from. A row just drawn from a frame has no `mid` yet. */
export interface AnsweredRow {
  slot: string
  cardId: string
  mid?: string
  ts?: string
}

/** One line of the cards answered last (`decision_cards_recent.py`). */
export interface RecentAnswer {
  slot: string
  owner_name: string
  title: string
  how: 'picked' | 'typed' | 'declined'
  /** The label of the answer that was picked. */
  answer: string
  /** Where its row stands in the chat; both empty while it waits for its Bot's turn. */
  ts: string
  mid: string
  waiting: boolean
}

export const decisionCardsApi = {
  recent: async (): Promise<RecentAnswer[]> => {
    const { get, j } = apiTransport
    return (await get('/api/decision-cards/recent').then(j) as { answers: RecentAnswer[] }).answers
  },
  /** *signal* aborts the read: a reconnect cancels one the old gateway run was answering. */
  list: async (signal?: AbortSignal): Promise<DecisionCardList> => {
    const { get, getWithSignal, j } = apiTransport
    const read = signal ? getWithSignal('/api/decision-cards', signal) : get('/api/decision-cards')
    const list = parseList(await read.then(j))
    if (!list) throw new Error('decision cards: the list has no version')
    return list
  },
  /** The card's own page as its Bot wrote it (checked and redacted when it opened). */
  page: async (cardId: string, openId = ''): Promise<CardPage> => {
    const { get, j } = apiTransport
    const open = openId ? `?open=${encodeURIComponent(openId)}` : ''
    return parsePage(await get(`/api/decision-cards/${encodeURIComponent(cardId)}/frame${open}`).then(j), openPictureUrl(cardId)) ?? { html: '' }
  },
  /** The page of an answered card the chat left out (`page_held`), from its own row. */
  answeredPage: async ({ slot, cardId, mid, ts }: AnsweredRow): Promise<CardPage> => {
    const { get, j } = apiTransport
    const at = new URLSearchParams({ ...(mid ? { mid } : {}), ...(ts ? { ts } : {}) })
    const page = parsePage(await get(`/api/chat/slots/${encodeURIComponent(slot)}/answered-card/${encodeURIComponent(cardId)}/page?${at}`).then(j), answeredPictureUrl(slot))
    if (!page) throw new Error('answered card: the page is missing')
    return page
  },
  /** Answer *card* with *answerId*: one chat send into the card's own thread. *steer* is
   *  what the composer's default Send would do there now (`slotBusySteer`): with it a
   *  busy Bot's turn takes the answer as a steer, without it the answer queues. *typed*: the
   *  owner's own words, for `TYPED_ANSWER_ID`. */
  answer: async (card: Pick<DecisionCard, 'card_id' | 'slot' | 'open_id'>, answerId: string, steer: true | 'auto' | undefined, signal: AbortSignal, typed = ''): Promise<void> => {
    const { postWithSignal, j } = apiTransport
    await postWithSignal('/api/chat?ws=1', {
      slot: card.slot,
      message: typed,
      origin: 'decision_card',
      // The open the person saw: an answer to a card replaced since is refused.
      decision: { card_id: card.card_id, answer_id: answerId, open_id: card.open_id },
      ...(steer ? { steer } : {}),
      // Echoed back by the gateway: the answer's row has no bubble of its own, so the
      // echo is the one way an open tab draws it (as `sendCardReply` does).
      meta: { sendId: mintSendId() },
    }, signal).then(j)
  },
}

/** The cards answered last: read at each opening of the list, and dropped with the tray. */
export const recentAnswersQuery = { queryKey: ['decision-cards-recent'] as const, queryFn: decisionCardsApi.recent, retry: false, staleTime: 0, gcTime: 0 }

/** One read of *card*'s page, kept for as long as the card is listed (`useDecisionCards`). A card
 *  back after an answer that did not go out has the same page, so it is not read again. */
export function decisionCardPageQuery(card: Pick<DecisionCard, 'card_id' | 'open_id' | 'created_at'>) {
  return {
    queryKey: decisionCardPageKey(card.card_id, card.created_at ?? card.open_id),
    queryFn: () => decisionCardsApi.page(card.card_id, card.open_id),
    retry: false,
    staleTime: Infinity,
  }
}

/** One read of the page the chat left out of *row*: it never changes once the card is answered. */
export function answeredPageQuery(row: AnsweredRow) {
  return {
    // A Bot may open a card again under its old id: with no `mid` yet, the row's time tells the two apart.
    queryKey: ['answered-card-page', row.slot, row.cardId, row.mid ?? `ts:${row.ts ?? ''}`] as const,
    queryFn: () => decisionCardsApi.answeredPage(row),
    retry: false,
    staleTime: Infinity,
  }
}

/** Apply *update* to the cached list through `applyDecisionCards`. */
export function writeDecisionCards(queryClient: QueryClient, update: DecisionCardsUpdate): void {
  queryClient.setQueryData<DecisionCardList | undefined>(DECISION_CARDS_QUERY_KEY, held => applyDecisionCards(held, update))
}

/** Read the list again. A read still out is cancelled first, never joined: it may be an
 *  older socket's, and after a restart its list would win over the new run's frames. A
 *  disabled query (the preview off) is not fetched. */
export function refreshDecisionCards(queryClient: QueryClient): void {
  void queryClient.cancelQueries({ queryKey: DECISION_CARDS_QUERY_KEY })
    .then(() => queryClient.invalidateQueries({ queryKey: DECISION_CARDS_QUERY_KEY }))
}

/**
 * One socket's part in keeping the list current; call it when the socket opens and call
 * what it returns on each of the socket's frames. The rule: the list is read only after
 * the gateway has registered this socket, so a card opened before that is in the read and
 * one opened after it is pushed to this socket. The open proves nothing (the gateway
 * registers the socket after the handshake); a frame does, since the gateway sends none
 * before registering, the connect snapshot first. So the open only cancels a read still
 * out, and the socket's first frame, whatever its type, starts the one read.
 */
export function decisionCardsSocket(queryClient: QueryClient): () => void {
  void queryClient.cancelQueries({ queryKey: DECISION_CARDS_QUERY_KEY })
  let due = true
  return () => {
    if (!due) return
    due = false
    refreshDecisionCards(queryClient)
  }
}

/** Fold one `decision_cards_changed` frame into the cache: it holds the whole list. */
export function applyDecisionCardsFrame(queryClient: QueryClient, data: unknown): void {
  const list = parseList(data)
  if (list) writeDecisionCards(queryClient, list)
}
