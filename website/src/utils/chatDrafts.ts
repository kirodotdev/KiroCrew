/**
 * Per-slot chat draft persistence. Drafts survive tab close, refresh, and
 * browser crashes via localStorage. Thin instance of `createSlotDraftStore`
 *; all behavior (TTL, LRU, byte-aware eviction, corruption guards,
 * quota-safe write order) lives in the factory.
 */
import { createSlotDraftStore } from './slotDraftStore'
import { forgetSendRecovery } from './sendRecoveryStore'
import { DRAFT_MAX_ENTRIES, DRAFT_MAX_STORE_BYTES, DRAFT_TTL_MS, DRAFT_SAVE_DEBOUNCE_MS } from './draftConstants'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { isExternalPrefill, restoreExternalPrefill } from './externalPrefill'

export { DRAFT_MAX_ENTRIES, DRAFT_TTL_MS, DRAFT_SAVE_DEBOUNCE_MS }
export const DRAFTS_KEY = 'mc-chat-drafts'

/**
 * Merge a handed-off prompt into whatever the composer already holds.
 *
 * Every path that seeds the composer via `setPendingInput` goes through the same
 * consumer, and that consumer REPLACES the draft and persists the replacement —
 * so a plain set silently destroys unsent text the user was mid-way through
 * typing, unrecoverably. Both hand-off paths (a follow-up card's "add to this
 * session", and the error → agent hand-off) therefore append instead.
 *
 * One implementation on purpose: this was duplicated at the two call sites, which
 * is how the two behaviours drift.
 */
// A blank line separates the two, because a handed-off prompt is multi-line
// prose, not a word to concatenate. Built by concatenation rather than a
// template literal so the only literal here is this separator — punctuation, not
// user-visible copy.
const PARAGRAPH_BREAK = '\n\n'

/** `text` without the trailing newline run at its end, and nothing before it.
 *
 *  Deliberately NOT `/\s+$/`. Two trailing SPACES are a Markdown hard line break,
 *  so a blanket trailing-whitespace strip rewrites the last line of a draft the
 *  user is still holding — the composer keeps its text verbatim, and the merge
 *  below is not the place to edit it. Only the trailing NEWLINES have to go, and
 *  only because the paragraph break is about to supply them.
 *
 *  The cut therefore STARTS at the first newline of the trailing whitespace.
 *  Starting it at the first whitespace instead reaches back across the spaces
 *  that precede that newline and eats exactly the hard break this exists to
 *  protect — `"line  \n"` would come out as `"line"`. Whitespace that follows a
 *  newline is inside the run and does go, and a `\r` just before the first
 *  newline goes too, so a CRLF draft does not leave its `\r` behind.
 *
 *  A scan, not a regex: the equivalent `/(?:\r?\n[^\S\n]*)+$/` can split a run
 *  of CRLFs in exponentially many ways, so a few dozen CRLFs followed by more
 *  text hang the tab. */
export function trimTrailingNewlines(text: string): string {
  let start = text.length
  while (start > 0 && /\s/.test(text[start - 1])) start--
  const nl = text.indexOf('\n', start)
  if (nl < 0) return text
  return text.slice(0, nl > start && text[nl - 1] === '\r' ? nl - 1 : nl)
}

export function mergeIntoDraft(draft: string | null | undefined, prompt: string): string {
  const existing = draft ?? ''
  if (!existing.trim()) return prompt
  // Nothing to append. Without this the draft grows a trailing paragraph break the
  // user did not type — harmless at the two hand-off call sites, which always carry
  // prose, but the composer merges whatever the server hands back and an edited
  // queue entry can be emptied to nothing.
  if (!prompt.trim()) return existing
  return trimTrailingNewlines(existing) + PARAGRAPH_BREAK + prompt
}

/** Put `text` in front of whatever the composer already holds, which follows
 *  whole after a paragraph break. For a token that only works at the start of a
 *  message (`@prompt`, `@knowledge`), which `mergeIntoDraft`'s append would
 *  turn into plain text. */
export function putFirstInDraft(draft: string | null | undefined, text: string): string {
  const existing = draft ?? ''
  if (!existing.trim()) return text
  if (!text.trim()) return existing
  return trimTrailingNewlines(text) + PARAGRAPH_BREAK + existing
}

/** Add a dashboard page's reply to the composer, after anything already there.
 *
 *  A person answers several cards on one page in one message, so each reply
 *  appends as its own paragraph. A reply already present as a whole paragraph is
 *  not added again: a card shown again after a reload, or reopened with Undo,
 *  offers the same choice twice. Matched on the whole paragraph only, so a
 *  reply that merely occurs inside text the person wrote is still added. */
export function mergeReplyIntoDraft(draft: string | null | undefined, reply: string): string {
  const existing = draft ?? ''
  const want = reply.trim()
  if (want && existing.split(/\r?\n[^\S\n]*\r?\n/).some(p => p.trim() === want)) return existing
  return mergeIntoDraft(existing, reply)
}

/** Join text the user typed during a create onto what the new session's
 *  composer already holds (its stored draft, or a launcher prefill).
 *
 *  Unlike `mergeIntoDraft`, the typed text is never dropped, even when it is
 *  whitespace only: the old session gets its pre-create draft back, so any
 *  character left out here belongs to no draft. */
export function appendTypedText(existing: string, typed: string): string {
  if (!existing.trim()) return existing + typed
  return trimTrailingNewlines(existing) + PARAGRAPH_BREAK + typed
}

/**
 * Should the dashboard ChatPage's single-session composer consume a Side Chat
 * hand-off staged in `chat.mainComposerAppend`?
 *
 * A hand-off names the slot it belongs to. ChatPage consumes it only when the
 * staged slot is the one it is showing — a Crew Member hand-off (consumed by
 * that member's ChatPane) is left alone rather than leaking into the dashboard
 * composer.
 *
 * The `splitMode` guard is the important one. In split view ChatPage unmounts
 * its single composer and the SessionGridView renders a ChatPane per cell; the
 * anchor pane's `slotKey` IS `activeSlot`, so the slot match alone is true for
 * BOTH this consumer and that pane. Both would then merge the same hand-off in
 * one flush — the pane shows it while ChatPage also persists it into the hidden
 * single-session draft, resurfacing as a duplicate when split view collapses.
 * While split view is active the grid pane is the sole consumer, so ChatPage
 * must skip. See website/src/pages/chat/page/composerHost.ts (the mainComposerAppend effect).
 */
export function chatPageShouldConsumeHandoff(
  splitMode: boolean,
  activeSlot: string | null | undefined,
  staged: { slot: string } | null | undefined,
): boolean {
  if (splitMode) return false
  if (!staged) return false
  if (!activeSlot || staged.slot !== activeSlot) return false
  return true
}

/**
 * Put the payload of a send the server never accepted back into the composer.
 *
 * The same append-merge as `mergeIntoDraft` — a send is in flight for seconds and
 * the user can type in that window, so neither payload may overwrite the other —
 * with one rule the hand-off paths do not need: an exact duplicate is not
 * appended twice. A synchronously rejected create can land before React flushes
 * the composer clear, so the payload may already be sitting there.
 *
 * Deduped ONLY on exact equality. A whitespace-delimited occurrence is not proof
 * the payload was already restored — a draft like "please run tests first"
 * contains the distinct payload "run tests" — and treating it as restored drops
 * the message. Equality still covers the case this guard exists for, and errs
 * toward a visible duplicate rather than silent loss.
 *
 * One implementation for every recovery site — ChatPage's failed create and its
 * failed send, and ChatPane's own restore, which serves both a failed send and a
 * failed question-card fallback — for the same reason `mergeIntoDraft` is
 * shared: separate spellings of one rule are how the surfaces drift apart.
 */
export function mergeRecoveredDraft(keep: string | null | undefined, payload: string): string {
  const existing = keep ?? ''
  if (existing.trim() && existing.trim() === payload.trim()) return existing
  return mergeIntoDraft(existing, payload)
}

/**
 * The text the user typed while a new session was being created, or null.
 *
 * The composer stays bound to the old session until the create resolves, so
 * those keystrokes land in the old session's draft. `baseline` is what the
 * composer held when the create started; `current` is what it holds when the new
 * session activates. Only text APPENDED to the baseline counts as typed for the
 * new session. Any other change (the user edited the old draft itself) returns
 * null and stays with the old session, which is what happened before this carry
 * existed, so the rule can move text but never lose it.
 *
 * The appended text moves verbatim, whitespace included. Trimming a leading
 * separator would also eat indentation or blank lines the user meant, and the
 * old session gets its baseline back, so any character dropped here would
 * belong to no draft.
 */
export function typedDuringCreate(baseline: string, current: string): string | null {
  if (current === baseline || !current.startsWith(baseline)) return null
  return current.slice(baseline.length)
}

/** Recovered sends merged into each slot's draft, HELD WITH the text they were merged into (a load publishes a stored entry's ids whether or not its text is adopted, so a tab keeping its own older draft must not read them as describing THAT text) and written by the same save as it (`encode`). */
const appliedIds = new Map<string, { text: string; ids: Set<string> }>()

/** `slot`'s ids when `text` is the draft they describe: `setDraft` carries them through every edit of it, so another tab's different draft never reads them. */
const heldIds = (slot: string, text: string): Set<string> | undefined => { const held = appliedIds.get(slot); return held?.text === text ? held.ids : undefined }

/** A stored entry is the text, or `{ text, applied, external }` once recovered sends were merged into it or a link put it there. */
function sanitizeDraft(v: unknown, slot: string): string | null {
  if (typeof v === 'string') return v || null
  if (!v || typeof v !== 'object') return null
  const { text, applied, external } = v as { text?: unknown; applied?: unknown; external?: unknown }
  if (typeof text !== 'string' || !text) return null
  // Text a link put in the composer keeps asking before it is sent after a reload (utils/externalPrefill).
  if (external === true) restoreExternalPrefill(slot)
  const held = appliedIds.get(slot)
  if (Array.isArray(applied) && (!held || held.text === text)) {
    const ids = held?.ids ?? new Set<string>()
    for (const id of applied) if (typeof id === 'string' && id) ids.add(id)
    if (ids.size) appliedIds.set(slot, { text, ids })
  }
  return text
}

const store = createSlotDraftStore<string>({
  key: DRAFTS_KEY,
  storage: 'local',
  ttlMs: DRAFT_TTL_MS,
  maxEntries: DRAFT_MAX_ENTRIES,
  maxStoreBytes: DRAFT_MAX_STORE_BYTES,
  sanitize: sanitizeDraft,
  encode: (slot, text) => {
    const ids = heldIds(slot, text)
    const external = isExternalPrefill(slot)
    if (!ids?.size && !external) return text
    return { text, ...(ids?.size ? { applied: [...ids] } : {}), ...(external ? { external: true } : {}) }
  },
})

/** Record that recovered sends `ids` were merged into `slot`'s draft, which now reads `text`. */
export function markDraftApplied(slot: string, ids: readonly string[], text: string): void {
  if (!slot || !ids.length) return
  const held = heldIds(slot, text) ?? new Set<string>()
  for (const id of ids) held.add(id)
  appliedIds.set(slot, { text, ids: held })
}

/** Whether recovered send `sendId` is already in `text` — the draft the CALLER holds for `slot`, since only it knows whether the stored text was adopted. */
export const isDraftApplied = (slot: string, sendId: string, text: string): boolean => heldIds(slot, text)?.has(sendId) === true

/** The ids follow edits of the text they describe, and go when it does. */
export function setDraft(drafts: Record<string, string>, slot: string, value: string): void {
  const held = appliedIds.get(slot)
  const follows = held?.text === (drafts[slot] ?? '')
  store.set(drafts, slot, value)
  const now = drafts[slot] ?? ''
  if (held && follows && (now || !held.text)) held.text = now
  else if (!now) { for (const id of held?.ids ?? []) forgetSendRecovery(slot, id); appliedIds.delete(slot) }
}

/** For a send taking `slot`'s draft `text`: the recovered sends leaving with it. */
export function takeDraftApplied(slot: string, text: string): string[] {
  const ids = heldIds(slot, text)
  appliedIds.delete(slot)
  return ids ? [...ids] : []
}

export const loadDrafts = store.load
export const peekDrafts = store.peek
export const saveDrafts = store.save
export const draftStamp = store.stamp
export const draftsSaveFailed = store.lastSaveFailed
export const __resetForTests = (): void => { appliedIds.clear(); store.__resetForTests() }
registerModuleStateReset(__resetForTests)
