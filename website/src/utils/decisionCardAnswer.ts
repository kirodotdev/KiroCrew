/** A decision card's answer row: the gateway's words for the card, never the owner's
 *  own typed message. It answers its own card, not the open question, so it retires
 *  none, and it is never offered back for editing, recall or resending. Mirrors the
 *  backend's `answers_decision_card` (`slot_transcript.py`). */
export const answersDecisionCard = (meta?: Record<string, unknown> | null): boolean =>
  !!meta && typeof meta.decisionCardId === 'string' && meta.decisionCardId !== ''
