import { createContext, useContext, useEffect } from 'react'
import type { ChatMessage } from '../types'

/** The nearest `ChatPanel`'s listener for the transcript its chat page drew, or null
 *  outside a panel and under one with no `onStatus`. It is told `null` while the
 *  transcript is not loaded and when the chat page unmounts. */
export const ChatPanelTranscriptContext = createContext<((messages: readonly ChatMessage[] | null) => void) | null>(null)

/** Tells the nearest `ChatPanel` which messages the chat page's rows are drawn from.
 *  An effect, so it runs once that snapshot has committed: the transcript renders a
 *  deferred copy of the store's list, which can trail it by a render. */
export function useReportDrawnTranscript(messages: readonly ChatMessage[], loaded: boolean): void {
  const report = useContext(ChatPanelTranscriptContext)
  useEffect(() => {
    if (!report) return
    report(loaded ? messages : null)
    return () => report(null)
  }, [report, messages, loaded])
}

/** Rendered by the chat page beside its single-chat transcript, and only there: the
 *  page computes its rows in every layout, but a Split View grid or an empty state
 *  draws none of them, so the report lives and ends with the mounted transcript. */
export function DrawnTranscriptReport({ messages, loaded }: { messages: readonly ChatMessage[]; loaded: boolean }): null {
  useReportDrawnTranscript(messages, loaded)
  return null
}
