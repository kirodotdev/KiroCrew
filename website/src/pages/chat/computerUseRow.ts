/**
 * Which transcript rows the live desktop card (`ComputerUseLiveCard`) anchors on.
 * Kept apart from the card, so the transcript can tell a Computer Use turn
 * without loading the card itself (`lazyLiveCards.tsx`).
 */
import type { ChatMessage } from '../../types'
import { stepFromRow } from '../desktop-agent/desktopAgentSteps'

/** Whether a row is a Computer Use call the card shows (never `computer_end_turn`). */
export function isComputerUseToolMessage(msg: ChatMessage): boolean {
  return stepFromRow(msg, 0) !== null
}
