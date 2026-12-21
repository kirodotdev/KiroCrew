/**
 * The `move-to-background` shortcut's hand-off between the keyboard handler
 * and the open chat (`pages/chat/backgroundTasks/moveAllToBackground.ts`).
 *
 * The keyboard handler cannot tell whether the open chat's engine can move a
 * call, so the chat registers an answer while it can, and the handler claims
 * the chord only then. With none registered the chord falls through.
 */

let answerer: (() => void) | null = null

/** Register *answer* for the chord; returns the undo, which leaves a newer answer alone. */
export function answerMoveToBackground(answer: () => void): () => void {
  answerer = answer
  return () => { if (answerer === answer) answerer = null }
}

/** Whether an open chat answers the chord now. */
export function moveToBackgroundAnswered(): boolean {
  return answerer !== null
}

/** Ask the open chat to move its running shell calls. A held key's repeat asks nothing. */
export function requestMoveToBackground(repeat: boolean): void {
  if (!repeat) answerer?.()
}
