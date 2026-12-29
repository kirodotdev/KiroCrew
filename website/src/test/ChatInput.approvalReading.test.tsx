import { describe, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { defaultProps, stateWithApproval } from './approvalCardFixtures'

vi.mock('../api/client', () => ({
  api: {
    approvalReading: vi.fn(() => Promise.resolve({
      ok: true, raw: 'ls /tmp', losses: [], unchecked: false,
      steps: [{ title: { k: 's.show', a: { path: '/tmp' } }, lines: [] }],
    })),
    spawnList: vi.fn(() => Promise.resolve({ agents: [] })),
    sharedCrewCapabilities: vi.fn(() => Promise.resolve(null)),
    sharedCrewMode: vi.fn(() => Promise.resolve(null)),
    sharedCrewPeople: vi.fn(() => Promise.resolve(null)),
    sharedCrewViewer: vi.fn(() => Promise.resolve(null)),
  },
  ApiError: class extends Error {},
}))

describe('the card once its reading arrives', () => {
  it('keeps no command box from while it was loading', async () => {
    // A call with arguments beside its command: the arguments box shows while the
    // reading loads, next to the reading view.
    const state = stateWithApproval()
    Object.assign(state.chat!.messages[1].meta!, {
      reading_id: 'r1',
      tool_input: JSON.stringify({ command: 'ls /tmp', description: 'List the files' }),
    })
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })

    await screen.findByTestId('approval-reading')

    await waitFor(() => expect(screen.queryByTestId('approval-command')).toBeNull())
    expect(screen.queryByTestId('approval-input')).toBeNull()
    expect(screen.getAllByTestId('approval-reading')).toHaveLength(1)
  })
})
