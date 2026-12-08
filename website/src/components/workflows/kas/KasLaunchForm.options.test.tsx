import { describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'

import { api, type KasRecipe } from '../../../api/client'
import { waitForMenuFocusRestore } from '../../../test/focusRestore'
import { renderWithProviders } from '../../../test/helpers'
import { KasLaunchForm } from './KasLaunchForm'

const recipe = { name: 'R', source: '/p/r.workflow.json', inputs: [], validationError: null, launchable: true } as KasRecipe

/** Render the form for a recipe with no inputs, with a model list, the Workflows folder and a launch the gateway accepts. */
function renderAcceptedLaunch() {
  vi.spyOn(api, 'models').mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-b' }])
  vi.spyOn(api, 'chatFolders').mockResolvedValue([{ id: 'f-wf', name: 'Workflows' }])
  vi.spyOn(api, 'createChatSlot').mockResolvedValue({ key: 'chat-new' } as never)
  vi.spyOn(api, 'chatSlotProject').mockResolvedValue({} as never)
  const launch = vi.spyOn(api, 'kasLaunchRun').mockResolvedValue({ slot: 'chat-new', workflowId: 'wf-9' })
  renderWithProviders(<KasLaunchForm recipe={recipe} project="/p" idPrefix="t" />)
  return launch
}

async function pick(select: string, option: string) {
  fireEvent.click(screen.getByRole('combobox', { name: select }))
  fireEvent.click(await screen.findByRole('option', { name: option }))
  await waitForMenuFocusRestore()
}

describe('KasLaunchForm: launch options', () => {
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

  it('says the run started and offers its chat', async () => {
    // Given: the launch form
    renderAcceptedLaunch()
    // When: the person runs the recipe
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    // Then: the form says the run started in a new chat and offers Open chat
    expect(await screen.findByRole('status')).toHaveTextContent('Started in a new chat.')
    expect(screen.getByRole('button', { name: 'Open chat' })).toBeInTheDocument()
  })
})
