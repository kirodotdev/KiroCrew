import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, within } from '@testing-library/react'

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

  it.each(['constructor', '__proto__', 'toString'])('asks for an input named %s like any other', name => {
    // Given / When: the form of a recipe that declares that input
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [{ name, type: 'string' }] })} project="/p" idPrefix="t" />)
    // Then: its field starts empty and Launch waits for it, then the typed value counts
    const field = screen.getByRole('textbox')
    expect(field).toHaveValue('')
    expect(launchBtn()).toBeDisabled()
    fireEvent.change(field, { target: { value: 'x' } })
    expect(field).toHaveValue('x')
    expect(launchBtn()).toBeEnabled()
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
