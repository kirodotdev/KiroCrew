import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'

import { api, type KasRecipe } from '../../../api/client'
import { waitForMenuFocusRestore } from '../../../test/focusRestore'
import { renderWithProviders } from '../../../test/helpers'
import { KasLaunchForm, KasProjectDirInput } from './KasLaunchForm'

const recipe = { name: 'R', source: '/p/r.workflow.json', inputs: [], validationError: null, launchable: true } as KasRecipe

/** Render `ui` (the form for a recipe with no inputs), with a model list, the Workflows folder and a launch the gateway accepts. */
function renderAcceptedLaunch(ui = <KasLaunchForm recipe={recipe} project="/p" idPrefix="t" />) {
  vi.spyOn(api, 'models').mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-b' }])
  vi.spyOn(api, 'chatFolders').mockResolvedValue([{ id: 'f-wf', name: 'Workflows' }])
  vi.spyOn(api, 'createChatSlot').mockResolvedValue({ key: 'chat-new' } as never)
  vi.spyOn(api, 'chatSlotProject').mockResolvedValue({} as never)
  const launch = vi.spyOn(api, 'kasLaunchRun').mockResolvedValue({ slot: 'chat-new', workflowId: 'wf-9' })
  renderWithProviders(ui)
  return launch
}

/** The Project field above the form, wired as the workflows panel wires them. */
function WithProjectField() {
  const [draft, setDraft] = useState('')
  const [project, setProject] = useState('')
  return (
    <>
      <KasProjectDirInput id="t-dir" value={draft} onChange={setDraft} onCommit={setProject} />
      <KasLaunchForm recipe={recipe} project={project} idPrefix="t" />
    </>
  )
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

  it('runs in the folder typed under Project once Enter or leaving the field commits it', async () => {
    // Given: an empty Project field above the launch form
    renderAcceptedLaunch(<WithProjectField />)
    const field = screen.getByLabelText('Project')
    const run = screen.getByRole('button', { name: 'Run' })
    // When: the person types a folder and presses Enter (Run stays off until then)
    fireEvent.change(field, { target: { value: '/work/a' } })
    expect(run).toBeDisabled()
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(run).toBeEnabled()
    // When: they type another folder, leave the field and run
    fireEvent.change(field, { target: { value: ' /work/b ' } })
    fireEvent.blur(field)
    fireEvent.click(run)
    // Then: the run's chat is set to the folder committed last, trimmed
    await waitFor(() => expect(api.chatSlotProject).toHaveBeenCalledWith('chat-new', '/work/b'))
  })
})
