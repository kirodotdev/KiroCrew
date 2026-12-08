import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'

import { api, type KasRecipe } from '../../../api/client'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { KasLaunchForm } from './KasLaunchForm'

const navigate = vi.fn()
vi.mock('react-router-dom', async importOriginal => ({
  ...(await importOriginal<typeof import('react-router-dom')>()),
  useNavigate: () => navigate,
}))

// A plain action stands in for the switch thunk so a test can read which chat
// was opened without driving the slot-detail fetch the real thunk makes.
vi.mock('../../../store/chatSlice', async importOriginal => ({
  ...(await importOriginal<typeof import('../../../store/chatSlice')>()),
  switchSlot: (arg: unknown) => ({ type: 'test/switchSlot', payload: arg }),
}))

const recipe = { name: 'R', source: '/p/r.workflow.json', inputs: [], validationError: null, launchable: true } as KasRecipe

describe('KasLaunchForm: a launch the gateway accepts', () => {
  afterEach(() => {
    navigate.mockReset()
  })

  it('opens the new chat the run started in', async () => {
    // Given: the launch form, whose launch creates chat-new in the Workflows folder and starts the run there
    vi.spyOn(api, 'chatFolders').mockResolvedValue([{ id: 'f-wf', name: 'Workflows' }])
    vi.spyOn(api, 'createChatSlot').mockResolvedValue({ key: 'chat-new' } as never)
    vi.spyOn(api, 'chatSlotProject').mockResolvedValue({} as never)
    vi.spyOn(api, 'kasLaunchRun').mockResolvedValue({ slot: 'chat-new', workflowId: 'wf-9' })
    const store = createTestStore()
    const dispatch = vi.spyOn(store, 'dispatch')
    renderWithProviders(<KasLaunchForm recipe={recipe} project="/p" idPrefix="t" />, { store })
    // When: the person runs the recipe
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    // Then: the dashboard switches to chat-new on the chat page, and the form shows no started line or Open chat button
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('/chat'))
    expect(dispatch).toHaveBeenCalledWith({ type: 'test/switchSlot', payload: { key: 'chat-new', announceOnMissing: true, gesture: true } })
    expect(screen.queryByText('Started in a new chat.')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Open chat' })).toBeNull()
  })
})
