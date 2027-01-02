/**
 * A positive signal for the answer control's absence. The control reads the
 * switch and the two-step viewer check; this probe observes the same queries
 * and renders `note-feedback-gate-settled` once every required read has
 * answered, in the same commit as any control it would show. A test that awaits
 * it can then assert a control is NOT there without racing the reads.
 */
import { screen } from '@testing-library/react'
import { useQueryClient } from '@tanstack/react-query'
import { useNoteFeedbackGate } from '../components/notifications/NoteFeedback'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'

export function NoteFeedbackGateProbe() {
  const client = useQueryClient()
  const gate = useNoteFeedbackGate()
  const owner = client.getQueryState([...sharedCrewKeys.viewer, 'owner-ok'])
  const teammate = client.getQueryState([...sharedCrewKeys.viewer, 'teammate-admitted'])
  const viewerSettled = owner?.data === true || (owner?.data === false && teammate?.status === 'success')
  const settled = gate.switchQuery.isSuccess && viewerSettled
  return settled ? <span data-testid="note-feedback-gate-settled" data-on={String(gate.on)} /> : null
}

export const noteFeedbackGateSettled = () => screen.findByTestId('note-feedback-gate-settled')
