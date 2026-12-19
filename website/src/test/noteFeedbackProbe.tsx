/**
 * A positive signal for the answer control's absence. The control reads the
 * switch and the owner check; this probe observes the same two queries and
 * renders `note-feedback-gate-settled` once both have answered, in the same
 * commit as any control they would show. A test that awaits it can then assert
 * a control is NOT there without racing the reads.
 */
import { screen } from '@testing-library/react'
import { useNoteFeedbackGate } from '../components/notifications/NoteFeedback'

export function NoteFeedbackGateProbe() {
  const gate = useNoteFeedbackGate()
  const settled = gate.switchQuery.isSuccess && (gate.owner.owner || gate.owner.notOwner)
  return settled ? <span data-testid="note-feedback-gate-settled" data-on={String(gate.on)} /> : null
}

export const noteFeedbackGateSettled = () => screen.findByTestId('note-feedback-gate-settled')
