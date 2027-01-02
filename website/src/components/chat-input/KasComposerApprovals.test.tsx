import { describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../api/client'
import { DOCK_CARD_ATTR, DOCK_CARD_MAX_H } from '../../pages/chat/composerDockMetrics'
import { renderWithProviders } from '../../test/helpers'
import { kasApproval, kasRow } from '../../test/kasFixtures'
import { namedCeiling } from '../../test/namedCeiling'
import { runStartClock, runTitle, stepName } from '../workflows/kas/kasModel'
import { KasComposerApprovals } from './KasComposerApprovals'

/** The engine probe, then the live state, then the chat's own run list: the reads these waits follow. */
const stateRead = () => namedCeiling('KAS_STATE_READ', 5000)

/** Render the composer's approvals for chat-abc, whose run holds one step approval with Allow once and Reject. */
async function renderHeldApproval() {
  const approval = kasApproval({ options: kasApproval().options.filter(o => o.kind !== 'allow_always') })
  vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
  vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow()], approvals: [approval], questions: [], revision: 1 })
  const answer = vi.spyOn(api, 'kasAnswerApproval').mockResolvedValue({ answered: true })
  renderWithProviders(<KasComposerApprovals slotId="chat-abc" />)
  expect(await screen.findByRole('region', { name: /Run shell command/ }, stateRead())).toHaveTextContent('npm test -- --run')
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

  it('names the run and the step that ask, and tells two runs of one workflow apart', async () => {
    // Given: two runs of the same workflow, each waiting on a step's command
    const first = kasRow({ workflowId: 'wf-1', startedAt: '2026-01-02T03:04:05Z', createdAt: '2026-01-02T03:04:05Z' })
    const second = kasRow({ workflowId: 'wf-2', startedAt: '2026-01-02T03:09:07Z', createdAt: '2026-01-02T03:09:07Z' })
    const asks = [kasApproval({ title: 'npm test -- --run' }), kasApproval({ key: 'ap-2', workflowId: 'wf-2', title: 'npm test -- --run' })]
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [first, second], approvals: asks, questions: [], revision: 1 })
    // When: both wait above the composer
    renderWithProviders(<KasComposerApprovals slotId="chat-abc" />)
    // Then: each title names its run, the time that run began and the step
    const step = stepName(first.nodes, 'review')
    for (const row of [first, second]) {
      expect(await screen.findByText(`Needs your approval: ${runTitle(row)} · ${runStartClock(row)} · ${step}`, undefined, stateRead())).toBeInTheDocument()
    }
    expect(screen.getAllByTestId('kas-approval-detail').map(e => e.textContent)).toEqual(['Shell command', 'Shell command'])
  })

  it('names the file a Read File request asks for', async () => {
    // Given: a step's read request, whose title does not name the file
    const approval = kasApproval({ title: 'Read File', command: null, path: 'docs/note.txt' })
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow()], approvals: [approval], questions: [], revision: 1 })
    // When: it waits above the composer
    renderWithProviders(<KasComposerApprovals slotId="chat-abc" />)
    // Then: the card names the file beside the title
    const card = await screen.findByRole('region', { name: /Read File/ }, stateRead())
    expect(within(card).getByTestId('kas-approval-subject')).toHaveTextContent('docs/note.txt')
  })

  it('keeps a long request inside the pane, as the chat\'s own approval card does', async () => {
    // Given/When: a step approval waits above the composer
    await renderHeldApproval()
    // Then: the stack is one of the composer's measured cards, scrolls, and has their height cap
    const stack = screen.getByTestId('kas-composer-approvals')
    expect(stack).toHaveAttribute(DOCK_CARD_ATTR)
    expect(stack).toHaveClass('overflow-y-auto', DOCK_CARD_MAX_H)
  })
})
