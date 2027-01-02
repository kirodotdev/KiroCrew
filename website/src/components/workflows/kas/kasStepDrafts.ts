/**
 * The replies being written to workflow steps, one per step instance, for the
 * life of the page.
 *
 * A step's composer is mounted only while its chat is on screen, and a click on
 * another step, the back arrow or another side-panel tab unmounts it, so the
 * text, a send on its way and a refusal are held here: the box is as the person
 * left it when they come back, and a reply already on its way is not sent twice.
 * The key is the step instance's own (`kasStepComposerSlot`), so a reply never
 * shows in, or is sent from, another step's box. In memory only, like the run
 * and step a chat's panel shows (`kasSelection.ts`).
 */
import { useCallback, useSyncExternalStore } from 'react'

export interface KasStepDraft {
  text: string
  /** The text is on its way to the step. */
  sending: boolean
  /** Why the last send failed; the text is still here. */
  error: string | null
}

const EMPTY: KasStepDraft = { text: '', sending: false, error: null }
const drafts = new Map<string, KasStepDraft>()
const listeners = new Set<() => void>()

function emit() {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** The text in the box of `key` right now, for a caller outside a render. */
export function kasStepDraftText(key: string): string {
  return drafts.get(key)?.text ?? ''
}

export function writeKasStepDraft(key: string, text: string): void {
  drafts.set(key, { ...(drafts.get(key) ?? EMPTY), text })
  emit()
}

/** What the box holds besides the reply just *sent*: words dictated at its caret, which
 *  can be inside that reply. The whole text when the reply is not in it any more. */
function unsentWords(now: string, sent: string): string {
  let head = 0
  while (head < sent.length && now[head] === sent[head]) head += 1
  const tail = sent.slice(head)
  if (now.length < sent.length || !now.endsWith(tail)) return now
  return now.slice(head, now.length - tail.length).trim()
}

/**
 * Send the draft of `key` through `post`, which gets the trimmed text. Resolves
 * true once the step took it, and the sent text is then gone; a refusal keeps the
 * text and its reason. False at once when there is nothing to send or a send of
 * this draft is out.
 */
export async function sendKasStepDraft(key: string, post: (text: string) => Promise<unknown>): Promise<boolean> {
  const draft = drafts.get(key)
  const text = draft?.text.trim()
  if (!draft || !text || draft.sending) return false
  drafts.set(key, { ...draft, sending: true, error: null })
  emit()
  try {
    await post(text)
  } catch (error) {
    drafts.set(key, { ...(drafts.get(key) ?? draft), sending: false, error: error instanceof Error ? error.message : String(error) })
    emit()
    return false
  }
  // Dictated words can land in the box while the reply is on its way; they stay.
  const rest = unsentWords(drafts.get(key)?.text ?? '', draft.text)
  if (rest) drafts.set(key, { ...EMPTY, text: rest })
  else drafts.delete(key)
  emit()
  return true
}

/** The start of every step composer's slot key (`kasStepComposerSlot`), which no chat's key has. */
export const KAS_STEP_SLOT_PREFIX = 'kas-step:'

/** The composer's slot key for one step instance. A chat's key never starts
 *  `kas-step:`, so the composer's per-slot reads come back empty. */
export function kasStepComposerSlot(workflowId: string, path: string): string {
  return KAS_STEP_SLOT_PREFIX + JSON.stringify([workflowId, path])
}

const boxes = new Map<string, () => void>()

/** Say how to put the caret in the box of `key`, while that box is on screen. */
export function registerKasStepBox(key: string, focus: () => void): () => void {
  boxes.set(key, focus)
  return () => {
    if (boxes.get(key) === focus) boxes.delete(key)
  }
}

/** Put the caret in the box of `key`, for a press on "Reply" whose step is open
 *  already. A step that the press opens takes the caret as it mounts. */
export function focusKasStepBox(key: string): void {
  boxes.get(key)?.()
}

/**
 * Put a transcript that arrived after its step's box was left into that step's
 * draft, `append` building the text from the one there. False for any other
 * key, whose text is the caller's to place.
 */
export function deliverKasStepTranscript(slot: string, append: (base: string) => string): boolean {
  if (!slot.startsWith(KAS_STEP_SLOT_PREFIX)) return false
  writeKasStepDraft(slot, append(kasStepDraftText(slot)))
  return true
}

/** Forget `key` when the box was left with nothing in it. */
export function dropBlankKasStepDraft(key: string): void {
  const draft = drafts.get(key)
  if (!draft || draft.sending || draft.text.trim()) return
  drafts.delete(key)
  emit()
}

/** The draft of `key`, kept current. */
export function useKasStepDraft(key: string): KasStepDraft {
  const read = useCallback(() => drafts.get(key) ?? EMPTY, [key])
  return useSyncExternalStore(subscribe, read, read)
}

/** Whether the box of `key` holds a reply not sent yet. An erased one is no reply. */
export function useKasStepReplyStarted(key: string | null): boolean {
  const read = useCallback(() => {
    const draft = key ? drafts.get(key) : undefined
    return !!draft && (draft.sending || !!draft.text.trim())
  }, [key])
  return useSyncExternalStore(subscribe, read, read)
}

/** Test seam: forget every draft. */
export function resetKasStepDrafts(): void {
  drafts.clear()
  emit()
}
