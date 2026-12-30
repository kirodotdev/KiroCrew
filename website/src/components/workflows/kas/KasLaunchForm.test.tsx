import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'

import { renderWithProviders } from '../../../test/helpers'
import type { KasRecipe } from '../../../api/client'
import { KasLaunchForm } from './KasLaunchForm'

function recipe(over: Partial<KasRecipe> = {}): KasRecipe {
  return {
    name: 'R',
    source: '/p/.kiro/workflows/r.workflow.json',
    description: null,
    builtIn: false,
    readOnly: false,
    tier: null,
    inputs: [{ name: 'task', type: 'prompt' }],
    plan: [],
    stepCount: 1,
    loop: null,
    validationError: null,
    scope: 'workspace',
    group: 'workspace',
    launchable: true,
    ...over,
  }
}

const launchBtn = () =>
  within(screen.getByTestId('kas-launch-form'))
    .getAllByRole('button')
    .find(b => (b as HTMLButtonElement).type === 'submit') as HTMLButtonElement

describe('KasLaunchForm — required inputs (gap 17)', () => {
  it('blocks Launch until every declared input is filled', async () => {
    renderWithProviders(<KasLaunchForm recipe={recipe()} project="/p" idPrefix="t" />)
    await screen.findByTestId('kas-launch-form')
    expect(launchBtn()).toBeDisabled()
    expect(screen.getByTestId('kas-input-required-task')).toBeTruthy()
    expect(screen.getByTestId('kas-inputs-required-hint')).toBeTruthy()

    fireEvent.change(screen.getByLabelText(/task/i), { target: { value: 'do the thing' } })
    expect(launchBtn()).not.toBeDisabled()
    expect(screen.queryByTestId('kas-input-required-task')).toBeNull()
  })

  it('blocks Launch for a recipe KAS listed without a source (gap 18)', async () => {
    renderWithProviders(
      <KasLaunchForm recipe={recipe({ source: null, launchable: false, inputs: [] })} project="/p" idPrefix="t" />,
    )
    await screen.findByTestId('kas-launch-form')
    expect(launchBtn()).toBeDisabled()
    expect(screen.getByTestId('kas-not-launchable')).toBeTruthy()
  })
})

describe('KasLaunchForm — humanized input labels (CX r8)', () => {
  it('shows a readable label with the raw name and type as a muted hint', async () => {
    renderWithProviders(
      <KasLaunchForm recipe={recipe({ inputs: [{ name: 'pr_url', type: 'string' }] })} project="/p" idPrefix="t" />,
    )
    await screen.findByTestId('kas-launch-form')
    // Raw name and type are kept, but as a muted mono hint after the label.
    expect(screen.getByTestId('kas-input-hint-pr_url')).toHaveTextContent('pr_url · string')
    // The humanized name ("PR URL") is what labels the field.
    expect(screen.getByLabelText(/PR URL/)).toBeTruthy()
  })
})

describe('KasLaunchForm: an input named like something every object inherits', () => {
  it.each(['constructor', 'toString', '__proto__'])('%s starts empty, is required, and is sent as typed', async name => {
    // Given: a workflow whose only input has that name, and a gateway that takes the launch
    vi.spyOn(api, 'chatFolders').mockResolvedValue([{ id: 'f-wf', name: 'Workflows' }])
    vi.spyOn(api, 'createChatSlot').mockResolvedValue({ key: 'chat-new' } as never)
    vi.spyOn(api, 'chatSlotProject').mockResolvedValue({} as never)
    const launch = vi.spyOn(api, 'kasLaunchRun').mockResolvedValue({ slot: 'chat-new', workflowId: 'wf-9' })
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [{ name, type: 'string' }] })} project="/p" idPrefix="t" />)
    // Then: the field is empty and Run waits for it
    const field = document.getElementById(`t-input-${name}`) as HTMLInputElement
    expect(field.value).toBe('')
    expect(launchBtn()).toBeDisabled()
    // When: the person fills it and runs the workflow
    fireEvent.change(field, { target: { value: 'typed' } })
    expect(field.value).toBe('typed')
    fireEvent.click(launchBtn())
    // Then: the launch carries it under its own name
    await waitFor(() => expect(launch).toHaveBeenCalledTimes(1))
    expect(JSON.stringify(launch.mock.calls[0][0].inputs)).toBe(`{"${name}":"typed"}`)
  })
})

describe('KasLaunchForm: a failed launch', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("is titled Couldn't start the run, with the reason", async () => {
    // Given: a launch whose chat folder cannot be read
    vi.spyOn(api, 'chatFolders').mockRejectedValue(new Error('folders unavailable'))
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [] })} project="/p" idPrefix="t" />)
    await screen.findByTestId('kas-launch-form')
    // When: the person launches it
    fireEvent.click(launchBtn())
    // Then: the notice's title says the run did not start, and its message says why
    const reason = await screen.findByText('folders unavailable')
    expect(reason.closest('[role="alert"]')).toHaveTextContent("Couldn't start the run")
  })
})
