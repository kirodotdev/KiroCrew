/**
 * The replies typed on decision cards, one per question, in this browser. A draft outlives a closed
 * tray, another card, a send and a reload. A card that leaves the list says nothing of its draft: its
 * answer may be on its way from another tab, and be refused, or be cancelled later, and then the
 * question is back. So a draft goes by its age alone (`dropOldReplyDrafts`).
 * Each question has a key of its own, so two tabs that type on two cards never write over each other.
 */
import type { DecisionCard } from '../api/decisionCards'
import { registerDraftKeyPrefix } from '../lib/paneDraftMirror'

export interface ReplyDraft {
  text: string
  /** The box stands open on the card. */
  open: boolean
}

const PREFIX = 'mc-decision-reply:'
// A relayed pane's own storage ends with its document: its host keeps the drafts.
registerDraftKeyPrefix('local', PREFIX)

type Question = Pick<DecisionCard, 'card_id' | 'created_at' | 'open_id'>
/** One question, also when it is back under a new open (`sameQuestion`). */
const keyOf = (c: Question) => `${PREFIX}${c.card_id}:${c.created_at ?? c.open_id ?? ''}`

/** A day more than the gateway keeps a card open (`CARD_TTL_SECS`). */
const KEPT_MS = 8 * 24 * 60 * 60 * 1000

export function replyDraft(card: Question): ReplyDraft {
  try {
    const d = JSON.parse(localStorage.getItem(keyOf(card)) ?? 'null') as Partial<ReplyDraft> | null
    if (typeof d?.text === 'string') return { text: d.text, open: d.open === true }
  } catch { /* Not readable: as if nothing was typed. */ }
  return { text: '', open: false }
}

/** False when a full or blocked store did not take it: the box on screen still holds the words. */
export function saveReplyDraft(card: Question, draft: ReplyDraft): boolean {
  try {
    if (draft.text || draft.open) localStorage.setItem(keyOf(card), JSON.stringify({ ...draft, at: Date.now() }))
    else localStorage.removeItem(keyOf(card))
    return true
  } catch {
    return false
  }
}

/** Lets go of the drafts no open card can have any more, and of what cannot be read as one. */
export function dropOldReplyDrafts(): void {
  try {
    const keys = Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i) ?? '').filter(k => k.startsWith(PREFIX))
    for (const k of keys) {
      let at: unknown
      try { at = (JSON.parse(localStorage.getItem(k) ?? 'null') as { at?: unknown } | null)?.at } catch { /* Not a draft. */ }
      if (typeof at !== 'number' || Date.now() - at > KEPT_MS) localStorage.removeItem(k)
    }
  } catch { /* Blocked: nothing was kept there either. */ }
}
