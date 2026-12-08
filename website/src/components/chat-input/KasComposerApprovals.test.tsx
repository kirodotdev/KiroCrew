import { describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'

import { api } from '../../api/client'
import { renderWithProviders } from '../../test/helpers'
import { kasApproval, kasRow } from '../../test/kasFixtures'
import { KasComposerApprovals } from './KasComposerApprovals'

/** Render the composer's approvals for chat-abc, whose run holds one step approval with Allow once and Reject. */
async function renderHeldApproval() {
  const approval = kasApproval({ options: kasApproval().options.filter(o => o.kind !== 'allow_always') })
  vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
  vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow()], approvals: [approval], questions: [], revision: 1 })
  const answer = vi.spyOn(api, 'kasAnswerApproval').mockResolvedValue({ answered: true })
  renderWithProviders(<KasComposerApprovals slotId="chat-abc" />)
  expect(await screen.findByRole('region', { name: 'Run shell command' })).toHaveTextContent('npm test -- --run')
  return answer
}

describe('KasComposerApprovals', () => {
  it('allows a held step approval from above the composer', async () => {
    // Given: the chat's run waits on a step approval
    const answer = await renderHeldApproval()
    // When: the person allows it
    fireEvent.click(screen.getByRole('button', { name: 'Allow once' }))
    // Then: the approval is answered with the allow option
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-allow'))
  })

  it('rejects a held step approval from above the composer', async () => {
    // Given: the chat's run waits on a step approval
    const answer = await renderHeldApproval()
    // When: the person rejects it
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    // Then: the approval is answered with the reject option
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-reject'))
  })
})
