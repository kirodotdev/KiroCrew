/** Answer and dismiss for pinned asks.
 *
 *  An answer is an ordinary chat send of the chosen label or the typed note, with
 *  a claim naming its ask. The gateway checks that claim when the message is
 *  written, so the server's slot push removes the card. A queued receipt only
 *  clears this surface's in-flight state; every surface derives queued-answer
 *  state from the shared slot queue until that entry drains or is cancelled.
 *
 *  What a click left on an ask (in flight, refused, sent) is kept per slot outside
 *  any one component: the stack that sent an answer can unmount before the reply
 *  lands (its session's last ask cleared, the sidebar card closed), and every other
 *  stack for that slot still has to say the answer was refused. */
import { useCallback, useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { sendTurn, mintSendId } from '../../chat-core/transport/sendTurn'
import type { WaitingOnYouAsk } from '../../types'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { deleteWaitingDraftIfUnchanged, waitingDraftRevision, waitingOnYouConversationKey } from './drafts'

export type WaitingChoice = { label: string } | { text: string }

export interface WaitingAskState {
  busy?: boolean
  /** Catalog key of the sentence saying what to do now the last request did not land. */
  errorKey?: string
  /** The answer was sent or queued, or the ask dismissed. */
  settled?: boolean
  /** The ask's title, kept so a refusal can still be shown once the ask is gone. */
  title?: string
}

/** The message an answer sends: an action card answered with no note says
 *  what its button said. */
function choiceText(choice: WaitingChoice, emptyActionAnswer: string): string {
  return 'label' in choice ? choice.label : (choice.text.trim() || emptyActionAnswer)
}

/** What to do after the gateway refused an answer, by the refusal's `code`. Any
 *  other refusal gets the generic line: its server sentence is English and names
 *  a cause, not a next step. */
const REFUSAL_KEYS: Readonly<Record<string, string>> = {
  composer_locked: 'components.waitingOnYou.answer_refused_typing',
  waiting_on_you_stale: 'components.waitingOnYou.answer_refused_stale',
}

function refusalKey(body: Record<string, unknown>): string {
  const code = typeof body.code === 'string' ? body.code : ''
  return REFUSAL_KEYS[code] ?? 'components.waitingOnYou.answer_refused'
}

// Read synchronously at the click, so it is also the one-request-at-a-time guard:
// a double click must not send twice before React has rendered the first.
const askStates = new Map<string, Map<string, WaitingAskState>>()
const listeners = new Set<() => void>()
const NO_STATES: Readonly<Record<string, WaitingAskState>> = Object.freeze({})
const NO_CONVERSATIONS: ReadonlySet<string> = Object.freeze(new Set<string>())
// Rebuilt only after a write, so `useSyncExternalStore` sees a stable value between writes.
let snapshots = new Map<string, Readonly<Record<string, WaitingAskState>>>()
let noticeConversations: ReadonlySet<string> | null = null

function emit(): void {
  snapshots = new Map()
  noticeConversations = null
  for (const l of [...listeners]) l()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

function patchAsk(conversation: string, askId: string, next: WaitingAskState): void {
  const conversationStates = askStates.get(conversation) ?? new Map<string, WaitingAskState>()
  conversationStates.set(askId, { ...conversationStates.get(askId), ...next })
  askStates.set(conversation, conversationStates)
  emit()
}

function clearAsk(conversation: string, askId: string): void {
  if (askStates.get(conversation)?.delete(askId)) emit()
}

function conversationSnapshot(conversation: string): Readonly<Record<string, WaitingAskState>> {
  const cached = snapshots.get(conversation)
  if (cached) return cached
  const conversationStates = askStates.get(conversation)
  const value = conversationStates?.size ? Object.fromEntries(conversationStates) : NO_STATES
  snapshots.set(conversation, value)
  return value
}

function conversationsWithNotices(): ReadonlySet<string> {
  if (noticeConversations) return noticeConversations
  const found = new Set<string>()
  for (const [conversation, conversationStates] of askStates) {
    if ([...conversationStates.values()].some(s => s.errorKey)) found.add(conversation)
  }
  noticeConversations = found.size ? found : NO_CONVERSATIONS
  return noticeConversations
}

/** The conversations holding a refusal or failure their stack has not shown and cleared. */
export function useConversationsWithWaitingNotices(): ReadonlySet<string> {
  return useSyncExternalStore(subscribe, conversationsWithNotices)
}

export function __resetWaitingOnYouActionsForTests(): void {
  askStates.clear()
  emit()
}
registerModuleStateReset(__resetWaitingOnYouActionsForTests)

export function useWaitingOnYouActions(slot: string | null, incarnation?: string) {
  const { t } = useTranslation()
  const emptyActionAnswer = t('components.waitingOnYou.done')
  const conversation = slot ? waitingOnYouConversationKey(slot, incarnation) : null
  const states = useSyncExternalStore(subscribe, () => (conversation ? conversationSnapshot(conversation) : NO_STATES))
  const patch = useCallback((askId: string, next: WaitingAskState) => {
    if (conversation) patchAsk(conversation, askId, next)
  }, [conversation])
  const claim = useCallback((ask: WaitingOnYouAsk): boolean => {
    const current = conversation ? askStates.get(conversation)?.get(ask.ask_id) : undefined
    if (current?.busy || current?.settled) return false
    patch(ask.ask_id, { busy: true, errorKey: undefined, title: ask.title })
    return true
  }, [conversation, patch])
  /** Forget what a click left on an ask, once its notice is read. */
  const clear = useCallback((askId: string) => {
    if (conversation) clearAsk(conversation, askId)
  }, [conversation])

  const answer = useCallback((ask: WaitingOnYouAsk, choice: WaitingChoice) => {
    if (!slot || !claim(ask)) return
    const submittedDraft = waitingDraftRevision(slot, ask.ask_id, incarnation)
    // No `steer`: a busy agent queues the answer, so the turn it opens is the one
    // told which ask it answers.
    void sendTurn({
      message: choiceText(choice, emptyActionAnswer),
      slot,
      meta: { sendId: mintSendId(), waitingOnYouAnswer: { key: ask.key, ask_id: ask.ask_id } },
    }).then(receipt => {
      if (receipt.status === 'queued') {
        deleteWaitingDraftIfUnchanged(slot, ask.ask_id, submittedDraft, incarnation)
        patch(ask.ask_id, { busy: false })
        return
      }
      if (receipt.status === 'dispatched') {
        deleteWaitingDraftIfUnchanged(slot, ask.ask_id, submittedDraft, incarnation)
        patch(ask.ask_id, { busy: false, settled: true })
        return
      }
      if (receipt.status === 'refused') {
        patch(ask.ask_id, { busy: false, errorKey: refusalKey(receipt.body) })
        return
      }
      // The gateway may have taken the answer, so nothing here says it failed: the
      // draft stays, and the ask's own update says whether it was answered. A second
      // send to an ask already answered is refused by the gateway.
      if (receipt.status === 'unknown' || receipt.status === 'response-late') {
        patch(ask.ask_id, { busy: false })
        return
      }
      patch(ask.ask_id, { busy: false, errorKey: 'components.waitingOnYou.answer_failed' })
    })
  }, [slot, incarnation, patch, claim, emptyActionAnswer])

  const dismiss = useCallback((ask: WaitingOnYouAsk) => {
    if (!slot || !claim(ask)) return
    const submittedDraft = waitingDraftRevision(slot, ask.ask_id, incarnation)
    api.dismissWaitingOnYou(slot, ask.key, ask.ask_id).then(() => {
      deleteWaitingDraftIfUnchanged(slot, ask.ask_id, submittedDraft, incarnation)
      patch(ask.ask_id, { busy: false, settled: true })
    }).catch((err: unknown) => {
      // 409: the agent already replaced or withdrew it, so there is nothing left to dismiss.
      if (err instanceof ApiError && err.status === 409) {
        patch(ask.ask_id, { busy: false, settled: true })
        return
      }
      patch(ask.ask_id, { busy: false, errorKey: 'components.waitingOnYou.dismiss_failed' })
    })
  }, [slot, incarnation, patch, claim])

  return { states, answer, dismiss, clear }
}
