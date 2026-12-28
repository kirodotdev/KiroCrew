/**
 * Mate's change card or guide offer, drawn in the conversation at the point
 * it was proposed.
 *
 * The gateway records each proposal as a `card` row of the slot's transcript
 * (`dashboard/chat_cards.py`), so the row's position IS where the agent proposed
 * it, live and after a reload. The row carries only a reference -- surface, id,
 * kind, title and the last status the gateway recorded -- and nothing that
 * could authorize anything: the live card comes from the card store's own read
 * (`useChangeCards`, `card_update` frames) and the live offer from the guide
 * store's (GuideContext), so the card updates in place and every apply still
 * goes through the card's own plan and the gateway's hook.
 *
 * When the store no longer holds the card (finished more than a day ago, or
 * dismissed), the row's recorded status is drawn as a one-line result with no
 * actions. A repeated proposal of a pending card appends its row again at the end
 * of the chat; every earlier row of that card then draws "Shown again below". The
 * transcript is agent-writable, so a row is only ever matched to a card of THIS
 * slot; a row naming another slot draws its record line only.
 *
 * A third surface, `self`, is a change the crewmate made to its own record
 * (`update_self`): already applied, so it draws as one quiet line with an Undo
 * (`SelfChangeRow`). Its row carries what to draw and nothing that authorizes:
 * the undo is restored from the gateway's own record.
 *
 * A fourth surface, `lesson`, is a lesson the agent saved (`learn_add`): also
 * already applied, one row per write, drawn as one quiet line with a link to
 * the Memory page (`LessonSavedRow`).
 *
 * A fifth surface, `pinned`, is a change to the chat's pinned memory: a memory
 * pinned or unpinned, or one the chat is told about. The same quiet line
 * (`PinnedMemoryRow`); a pin the chat still holds opens the side panel at it. The pins themselves live in the
 * transcript's metadata line, never in a row.
 *
 * A sixth surface, `received`, is memories a `memory.send` card copied into this
 * bot's memory: the same quiet line naming the sender and the count (`MemoryReceivedRow`).
 *
 * A seventh surface, `waiting`, records a waiting-on-you ask being pinned or
 * closed: one quiet line with nothing to press (`WaitingHistoryRow`).
 */
import type { ChatMessage } from '../types'
import { useAppSelector } from '../store'
import { i18nT } from '../i18n/t'
import { CheckCircle2, AlertTriangle, RotateCcw, X, Clock, ArrowDown } from 'lucide-react'
import { CARD_FINISHED_STATUSES, type CardStatus } from '../api/cards'
import { useQuery } from '@tanstack/react-query'
import { membersRosterQuery } from '../api/membersQuery'
import { useChangeCards } from './useChangeCards'
import ChangeCard from './ChangeCard'
import { CardAuthorContext, cardProposer, useCardAuthor } from './cardAuthor'
import { useCardCorners } from './cardCorners'
import GuideOfferCard from '../guide/GuideOfferCard'
import ErrorNotice from '../components/ErrorNotice'
import { useHeldReadError } from '../utils/queryReadFailed'
import SelfChangeRow, { type SelfChangeRef, type SelfField } from './SelfChangeRow'
import LessonSavedRow, { PINNED_STATUSES, PinnedMemoryRow, type LessonSavedRef, type PinnedMemoryRef, type PinnedStatus } from './LessonSavedRow'
import MemoryReceivedRow, { type MemoryReceivedRef } from './MemoryReceivedRow'
import WaitingHistoryRow, { isWaitingHistoryStatus, type WaitingHistoryRef } from './WaitingHistoryRow'

export const CARD_ROLE = 'card'

export interface CardRef {
  surface: 'change' | 'guide'
  id: string
  slot: string
  kind: string
  title: string
  status: string
  /** A guide's recorded end reason, when it changes the result line. */
  reason?: string
  /** The gateway's recorded summary of how a change card ended. */
  summary?: string
}

const str = (v: unknown, max = 300) => (typeof v === 'string' ? v.slice(0, max) : '')

const SELF_FIELDS: readonly SelfField[] = ['display_name', 'description', 'avatar']

/** The row's self-change reference, or null when the row is not one. */
export function readSelfChangeRef(m: Pick<ChatMessage, 'role' | 'meta'>): SelfChangeRef | null {
  if (m.role !== CARD_ROLE) return null
  const raw = (m.meta as { card?: unknown } | undefined)?.card
  if (!raw || typeof raw !== 'object') return null
  const c = raw as Record<string, unknown>
  if (c.surface !== 'self') return null
  const id = str(c.id, 64)
  const fields = Array.isArray(c.fields)
    ? (c.fields.filter((f): f is SelfField => SELF_FIELDS.includes(f as SelfField)))
    : []
  if (!id || !fields.length) return null
  const pick = (v: unknown): Partial<Record<SelfField, unknown>> => {
    if (!v || typeof v !== 'object') return {}
    const o = v as Record<string, unknown>
    return Object.fromEntries(fields.filter(f => f in o).map(f => [f, o[f]]))
  }
  return {
    surface: 'self',
    id,
    slot: str(c.slot, 256),
    member: str(c.member, 128),
    name: str(c.name, 128),
    slug: str(c.slug, 128),
    fields,
    before: pick(c.before),
    after: pick(c.after),
    status: c.status === 'undone' ? 'undone' : 'applied',
    undoable: c.undoable !== false,
  }
}

/** A semantic lesson key, the only shape the row's link may carry. */
const LESSON_KEY = /^lesson\.[0-9a-f]{12,64}$/

/** The row's saved-lesson reference, or null when the row is not one. */
export function readLessonSavedRef(m: Pick<ChatMessage, 'role' | 'meta'>): LessonSavedRef | null {
  if (m.role !== CARD_ROLE) return null
  const raw = (m.meta as { card?: unknown } | undefined)?.card
  if (!raw || typeof raw !== 'object') return null
  const c = raw as Record<string, unknown>
  if (c.surface !== 'lesson') return null
  const id = str(c.id, 64)
  const rule = str(c.rule)
  if (!id || !rule) return null
  const key = typeof c.key === 'string' && LESSON_KEY.test(c.key) ? c.key : undefined
  // Mirror memory_stores.memory_store_name_defect's portable store-name shape.
  const store = typeof c.store === 'string' && /^[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?$/.test(c.store)
    && !/^(?:con|nul|aux|prn|com[1-9]|lpt[1-9])$/.test(c.store) ? c.store : undefined
  return { surface: 'lesson', id, slot: str(c.slot, 256), rule, status: c.status === 'enriched' ? 'updated' : 'saved', ...(key ? { key } : {}), ...(store ? { store } : {}) }
}

/** The row's pinned-memory change, or null when the row is not one. */
export function readPinnedMemoryRef(m: Pick<ChatMessage, 'role' | 'meta'>): PinnedMemoryRef | null {
  if (m.role !== CARD_ROLE) return null
  const raw = (m.meta as { card?: unknown } | undefined)?.card
  if (!raw || typeof raw !== 'object') return null
  const c = raw as Record<string, unknown>
  if (c.surface !== 'pinned') return null
  const id = str(c.id, 64)
  const text = str(c.text)
  const status = PINNED_STATUSES.find(s => s === c.status) as PinnedStatus | undefined
  // A pin and an unpin name a memory; the notices a send gives name none.
  if (!id || !status || ((status === 'pinned' || status === 'unpinned') && !text)) return null
  // The pin's ref sits beside the card (`pinned_memory.row_meta`), not in it.
  const ref = (m.meta as { memory?: unknown } | undefined)?.memory
  const m0 = ref && typeof ref === 'object' ? ref as Record<string, unknown> : null
  const memory = m0 && str(m0.kind, 16) && str(m0.id, 512) ? { kind: str(m0.kind, 16), id: str(m0.id, 512) } : undefined
  return { surface: 'pinned', id, slot: str(c.slot, 256), text, status, ...(memory ? { memory } : {}) }
}

/** The row's memories-received reference, or null when the row is not one. */
export function readMemoryReceivedRef(m: Pick<ChatMessage, 'role' | 'meta'>): MemoryReceivedRef | null {
  if (m.role !== CARD_ROLE) return null
  const raw = (m.meta as { card?: unknown } | undefined)?.card
  if (!raw || typeof raw !== 'object') return null
  const c = raw as Record<string, unknown>
  // An Undo that left none of the send's copies marks the row undone: no line.
  if (c.surface !== 'received' || c.status === 'undone') return null
  const id = str(c.id, 64)
  const count = c.count
  if (!id || typeof count !== 'number' || !Number.isSafeInteger(count) || count < 0) return null
  return { surface: 'received', id, slot: str(c.slot, 256), sender: str(c.sender, 128), count }
}

/** The row's waiting-on-you history reference, or null when the row is not one. */
export function readWaitingHistoryRef(m: Pick<ChatMessage, 'role' | 'meta'>): WaitingHistoryRef | null {
  if (m.role !== CARD_ROLE) return null
  const raw = (m.meta as { card?: unknown } | undefined)?.card
  if (!raw || typeof raw !== 'object') return null
  const c = raw as Record<string, unknown>
  if (c.surface !== 'waiting' || !isWaitingHistoryStatus(c.status)) return null
  const id = str(c.id, 64)
  const title = str(c.title)
  if (!id || !title) return null
  return { surface: 'waiting', id, slot: str(c.slot, 256), title, status: c.status }
}

/** The row's card reference, or null when the row does not carry a usable one. */
export function readCardRef(m: Pick<ChatMessage, 'role' | 'meta'>): CardRef | null {
  if (m.role !== CARD_ROLE) return null
  const raw = (m.meta as { card?: unknown } | undefined)?.card
  if (!raw || typeof raw !== 'object') return null
  const c = raw as Record<string, unknown>
  const surface = c.surface === 'change' || c.surface === 'guide' ? c.surface : null
  const id = str(c.id, 64)
  if (!surface || !id) return null
  const reason = str(c.reason, 32)
  const summary = str(c.summary)
  return { surface, id, slot: str(c.slot, 256), kind: str(c.kind, 64), title: str(c.title), status: str(c.status, 32), ...(reason ? { reason } : {}), ...(summary ? { summary } : {}) }
}

/** Whether a later row of *messages* draws the same change card again (a repeated proposal). */
export function changeCardShownAgainBelow(m: ChatMessage, messages: readonly ChatMessage[], index: number): boolean {
  const ref = readCardRef(m)
  if (ref?.surface !== 'change') return false
  return messages.slice(index + 1).some(later => {
    const next = readCardRef(later)
    return next?.surface === 'change' && next.id === ref.id
  })
}

/** A finished (or forgotten) change card, from the row's own record; or, when
 *  *moved*, the place a card was first drawn before a repeat drew it again below. */
export function CardRecordLine({ card, moved = false }: { card: CardRef; moved?: boolean }) {
  const corners = useCardCorners()
  const finished = CARD_FINISHED_STATUSES.has(card.status as CardStatus)
  // A recorded proposal the store no longer holds never finished: it lapsed.
  const status = moved ? 'moved' : finished ? card.status : 'expired'
  const title = card.title || card.kind
  const text = status === 'moved' ? i18nT('components.changeCards.result_moved', { title })
    : status === 'applied' ? i18nT('components.changeCards.result_applied', { title })
    : status === 'partial' ? card.summary || i18nT('components.changeCards.result_partial', { title })
    : status === 'undone' ? i18nT('components.changeCards.result_undone', { title })
    : status === 'cancelled' ? i18nT('components.changeCards.result_cancelled', { title })
    : status === 'failed' ? i18nT('components.changeCards.result_failed', { title })
    : i18nT('components.changeCards.result_expired', { title })
  const Icon = status === 'applied' ? CheckCircle2 : status === 'partial' || status === 'failed' ? AlertTriangle
    : status === 'undone' ? RotateCcw : status === 'cancelled' ? X : status === 'moved' ? ArrowDown : Clock
  const tone = status === 'applied' ? 'text-ok' : status === 'partial' || status === 'failed' ? 'text-warn' : 'text-muted'
  const muted = status !== 'applied' && status !== 'partial'
  return (
    <div
      data-testid="change-card-record"
      data-card-status={status}
      className={`${corners} border border-border bg-card text-card-fg px-4 py-1.5`}
    >
      <div className="flex min-h-11 items-center gap-2">
        <Icon size={16} className={`shrink-0 ${tone}`} aria-hidden="true" />
        <span className={`min-w-0 flex-1 break-words text-[13px] ${muted ? 'text-muted' : 'text-text'}`}>{text}</span>
      </div>
    </div>
  )
}

function ChangeCardRow({ card, slot }: { card: CardRef; slot: string | null }) {
  const own = !!slot && card.slot === slot
  const { cards, error, isSuccess: cardsRead, store, refresh, remove } = useChangeCards(own ? slot : null)
  const live = own ? cards.find(c => c.id === card.id && c.slot_key === slot) : undefined
  // The reason is labelled with whoever proposed the card: the crewmate whose
  // chat it came from, on any page, else the name this page already gives.
  const rosterRead = useQuery({ ...membersRosterQuery, enabled: !!live })
  const roster = rosterRead.data
  // Held through the 30s re-read of a failed roster, which clears `error`
  // while it runs: keyed on `error`, the notice would blink out for each re-read.
  const { error: rosterError } = useHeldReadError(rosterRead)
  const proposer = cardProposer(live?.slot_key, roster)
  // Always the same provider element, so the roster resolving only changes its
  // value: swapping a bare card for a wrapped one would remount it and drop
  // anything typed into it (a secret's value).
  const pageAuthor = useCardAuthor()
  if (live) {
    return (
      <>
        <CardAuthorContext.Provider value={proposer ?? pageAuthor}>
          <ChangeCard card={live} store={store} refresh={() => void refresh()} remove={remove} />
        </CardAuthorContext.Provider>
        {/* No hand-off: the card may hold a typed secret, and the composer beside it an unsent draft. */}
        <ErrorNotice
          className="mt-2"
          variant="inline"
          testId="change-card-roster-error"
          message={rosterError ? (rosterError instanceof Error && rosterError.message ? rosterError.message : String(rosterError)) : ''}
        />
      </>
    )
  }
  const finished = CARD_FINISHED_STATUSES.has(card.status as CardStatus)
  if (own && error) {
    // The store could not be read, so its silence says nothing: an unfinished
    // record is NOT drawn as expired, and the failure itself is shown.
    const message = error instanceof Error && error.message ? error.message : String(error)
    return (
      <div className="flex flex-col gap-2">
        {finished && <CardRecordLine card={card} />}
        {/* No hand-off: the row sits in the chat beside the composer, whose unsent draft the hand-off navigation would discard. */}
        <ErrorNotice variant="inline" testId="change-card-read-error" message={message} />
      </div>
    )
  }
  // Until the store answers, an unfinished record could still be a live card.
  if (own && !cardsRead && !finished) return null
  return <CardRecordLine card={card} />
}

export default function ConversationCard({ message, slot, shownAgainBelow = false }: { message: ChatMessage; slot?: string | null; shownAgainBelow?: boolean }) {
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const here = slot ?? activeSlot ?? null
  const self = readSelfChangeRef(message)
  if (self) {
    return (
      <div className="min-w-0" data-testid="conversation-card" data-card-surface="self" data-card-id={self.id}>
        <SelfChangeRow change={self} slot={here} />
      </div>
    )
  }
  const lesson = readLessonSavedRef(message)
  if (lesson) {
    return (
      <div className="min-w-0" data-testid="conversation-card" data-card-surface="lesson" data-card-id={lesson.id}>
        <LessonSavedRow lesson={lesson} />
      </div>
    )
  }
  const pinned = readPinnedMemoryRef(message)
  if (pinned) {
    return (
      <div className="min-w-0" data-testid="conversation-card" data-card-surface="pinned" data-card-id={pinned.id}>
        <PinnedMemoryRow entry={pinned} slot={here} />
      </div>
    )
  }
  const received = readMemoryReceivedRef(message)
  if (received) {
    return (
      <div className="min-w-0" data-testid="conversation-card" data-card-surface="received" data-card-id={received.id}>
        <MemoryReceivedRow entry={received} />
      </div>
    )
  }
  const waiting = readWaitingHistoryRef(message)
  if (waiting) {
    return (
      <div className="min-w-0" data-testid="conversation-card" data-card-surface="waiting" data-card-id={waiting.id}>
        <WaitingHistoryRow record={waiting} />
      </div>
    )
  }
  const card = readCardRef(message)
  if (!card) return null
  return (
    <div className="min-w-0" data-testid="conversation-card" data-card-surface={card.surface} data-card-id={card.id}>
      {/* Not one animated element: the two places are separate rows of a virtualised
          transcript, and the first is usually scrolled out of view. */}
      {card.surface === 'change'
        ? shownAgainBelow ? <CardRecordLine card={card} moved /> : <ChangeCardRow card={card} slot={here} />
        : <GuideOfferCard guideId={card.id} slotKey={here} recordedStatus={card.status} recordedReason={card.reason ?? null} />}
    </div>
  )
}
