import { setQuestionNotice } from '../store/chatSlice'
import type { ChatState } from '../store/chatSlice'
import { answerRestoredNotice, answersAsText } from '../utils/questionAnswers'
import { restoreToComposer } from '../utils/composerRestore'

type PendingQuestion = ChatState['pendingQuestions'][string]

/** The unsent picks a retired blocking card holds, as composer text; '' when it holds none. */
export function questionDraftText(card: PendingQuestion | undefined): string {
  if (!card?.draftAnswers || !Object.keys(card.draftAnswers).length) return ''
  const text = answersAsText(card.draftAnswers)
  return text.trim() ? text : ''
}

/** The card named `id` (an ask_id, or a stateless card's server id) with its latest draft:
 *  the one on screen, else the one a newer card keeps off screen in `displacedQuestions`. */
export function questionCardById(chat: Pick<ChatState, 'pendingQuestions' | 'displacedQuestions'>, id: string): PendingQuestion | undefined {
  return Object.values(chat.pendingQuestions ?? {}).find(card => card.ask_id === id || (!card.ask_id && card.serverCardId === id))
    ?? Object.entries(chat.displacedQuestions ?? {}).filter(([, held]) => held[id])
      .map(([slot, held]) => ({ slot, ask_id: held[id].ask ? id : undefined, questions: [], ...held[id] }))[0]
}

/** Where a slot's handed-back drafts go when not to its chat composer: the desktop agent panel's field. */
const handBackTargets = new Map<string, (text: string) => void>()

/** Send `slot`'s handed-back drafts to `target` until the returned release is called. */
export function registerQuestionDraftTarget(slot: string, target: (text: string) => void): () => void {
  handBackTargets.set(slot, target)
  return () => { if (handBackTargets.get(slot) === target) handBackTargets.delete(slot) }
}

/** Hand a retired card's unsent picks to its composer (or the slot's registered target), with a slice notice that survives the chat_done refresh.
 *  `notice: false` skips the notice, whose words say the agent stopped waiting: wrong when the user dismissed. */
export function handBackQuestionDraft(card: PendingQuestion | undefined, dispatch: (action: unknown) => void, { notice = true } = {}): boolean {
  const text = questionDraftText(card)
  if (!card || !text) return false
  const target = handBackTargets.get(card.slot)
  if (target) target(text)
  else restoreToComposer(card.slot, text)
  if (notice) dispatch(setQuestionNotice({ slot: card.slot, message: answerRestoredNotice(card.questions), kind: 'restored' }))
  return true
}
