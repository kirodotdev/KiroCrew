import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'

import { api, type KasRecipe } from '../../../api/client'
import { waitForMenuFocusRestore } from '../../../test/focusRestore'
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

/** Render the form for a recipe with no inputs, with a model list, the Workflows folder and a launch the gateway accepts. */
function renderAcceptedLaunch(store = createTestStore()) {
  vi.spyOn(api, 'models').mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-b' }])
  vi.spyOn(api, 'chatFolders').mockResolvedValue([{ id: 'f-wf', name: 'Workflows' }])
  vi.spyOn(api, 'createChatSlot').mockResolvedValue({ key: 'chat-new' } as never)
  vi.spyOn(api, 'chatSlotProject').mockResolvedValue({} as never)
  const launch = vi.spyOn(api, 'kasLaunchRun').mockResolvedValue({ slot: 'chat-new', workflowId: 'wf-9' })
  renderWithProviders(<KasLaunchForm recipe={recipe} project="/p" idPrefix="t" />, { store })
  return launch
}

async function pick(select: string, option: string) {
  fireEvent.click(screen.getByRole('combobox', { name: select }))
  fireEvent.click(await screen.findByRole('option', { name: option }))
  await waitForMenuFocusRestore()
}

describe('KasLaunchForm: launch options', () => {
  afterEach(() => {
    navigate.mockReset()
  })

  it('starts the run with the name, model and effort set under Launch options', async () => {
    // Given: the launch form
    const launch = renderAcceptedLaunch()
    // When: the person opens Launch options, names the run, picks a model and an effort, and runs it
    fireEvent.click(screen.getByRole('button', { name: 'Launch options' }))
    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Nightly' } })
    await pick('Model', 'model-b')
    await pick('Effort', 'High')
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    // Then: the run starts in the new chat under that name, on that model and effort
    await waitFor(() =>
      expect(launch).toHaveBeenCalledWith({ slot: 'chat-new', source: recipe.source, name: 'Nightly', runLabel: 'Nightly', model: 'model-b', effort: 'high' }),
    )
  })

  it('opens the new chat the run started in', async () => {
    // Given: the launch form, whose launch creates chat-new and starts the run there
    const store = createTestStore()
    const dispatch = vi.spyOn(store, 'dispatch')
    renderAcceptedLaunch(store)
    // When: the person runs the recipe
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    // Then: the dashboard switches to chat-new on the chat page, and the form shows no started line or Open chat button
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('/chat'))
    expect(dispatch).toHaveBeenCalledWith({ type: 'test/switchSlot', payload: { key: 'chat-new', announceOnMissing: true, gesture: true } })
    expect(screen.queryByText('Started in a new chat.')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Open chat' })).toBeNull()
  })
})
