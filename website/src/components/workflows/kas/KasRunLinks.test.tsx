import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { api } from '../../../api/client'
import MarkdownRenderer from '../../MarkdownRenderer'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { kasRow } from '../../../test/kasFixtures'
import { KasRunLinkScope } from './KasRunLinks'
import { getKasSelection, resetKasSelections } from './kasSelection'

afterEach(() => {
  vi.restoreAllMocks()
  resetKasSelections()
})

describe('KasRunLinkScope', () => {
  it("turns the ids of the chat's own runs into chips that open the run in its side panel", async () => {
    // Given: Kiro Workflows on, one run of chat-1 and one of another chat
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [
        kasRow({ workflowId: 'wf_80c2030b6116f322', name: 'build-run-12', slotKey: 'chat-1' }),
        kasRow({ workflowId: 'wf_1111111111111111', name: 'elsewhere', slotKey: 'chat-2' }),
      ],
      approvals: [],
      questions: [],
      revision: 1,
    })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [] })
    const store = createTestStore()
    // When: chat-1's text names both runs
    renderWithProviders(
      <KasRunLinkScope slotKey="chat-1">
        <MarkdownRenderer content={'Mine `wf_80c2030b6116f322`, theirs `wf_1111111111111111`.'} />
      </KasRunLinkScope>,
      { store },
    )
    // Then: its own run is a chip named by the run, the other chat's stays a copy chip
    const chip = await screen.findByRole('button', { name: 'Open build-run-12 in the Workflows panel' })
    expect(screen.getByText('wf_1111111111111111')).toHaveAttribute('data-chip-action', 'copy')
    // and a click selects that run in chat-1's Workflows tab
    fireEvent.click(chip)
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'wf_80c2030b6116f322' })
    expect(store.getState().chat.activityTab).toBe('workflows')
  })
})
