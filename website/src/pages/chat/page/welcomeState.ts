import type { MutableRefObject } from 'react'

import type { pendingQuestionFor } from '../../../store/chatSlice'
import type { ChatMessage } from '../../../types'
import type { useKnowledgeFetch } from '../useKnowledgeFetch'

interface WelcomeStateOptions {
  messages: ChatMessage[]
  slotRunning: boolean
  slotLoading: boolean
  /** True while send() is creating the session it will send into. */
  sendingRef: MutableRefObject<boolean>
  knowledgeFetch: ReturnType<typeof useKnowledgeFetch>
  pendingQuestion: ReturnType<typeof pendingQuestionFor>
}

/** Whether the empty-transcript welcome screen shows. */
export function useWelcomeState({ messages, slotRunning, slotLoading, sendingRef, knowledgeFetch, pendingQuestion }: WelcomeStateOptions) {
  /* `!pendingQuestion`: the welcome hero is vertically centred in the empty
     transcript, which is the same space the question card occupies above the
     composer -- with both mounted they visibly overlap. An agent that asks
     before producing any output is a real case (it happens on the very first
     turn), so the card wins and the welcome content stands down. */
  const isWelcomeState = messages.length === 0 && !slotRunning && !slotLoading && !sendingRef.current && !knowledgeFetch.results.length && !knowledgeFetch.loading && !knowledgeFetch.pendingKnowledge && !pendingQuestion
  return { isWelcomeState }
}
