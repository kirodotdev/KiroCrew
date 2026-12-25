import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import type { KasRecipe } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import KasWorkflowsPanel, { KAS_PROJECT_STORAGE_KEY } from './KasWorkflowsPanel'
import KasTaskRunnerSection from './KasTaskRunnerSection'

function recipe(over: Partial<KasRecipe> = {}): KasRecipe {
  return {
    name: 'R',
    source: '/p/.kiro/workflows/r.workflow.json',
    description: null,
    builtIn: false,
    readOnly: false,
    tier: null,
    inputs: [],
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

const ws = recipe({ name: 'Local', source: '/p/.kiro/workflows/local.workflow.json', group: 'workspace', scope: 'workspace' })
const global = recipe({ name: 'Shared', source: '/home/u/.kiro/workflows/shared.workflow.json', group: 'global', scope: 'global' })

beforeEach(() => {
  localStorage.setItem(KAS_PROJECT_STORAGE_KEY, '/p')
  vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
  vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 })
  vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
  vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [ws, global] })
  vi.spyOn(api, 'kasRecipeDetail').mockResolvedValue({
    recipe: ws,
    steps: [{ nodeId: 'main', agent: 'wf-coder', prompt: 'Do the task.' }],
    definitionAvailable: true,
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('KasWorkflowsPanel recipes (gaps 16F, 18F, 27F)', () => {
  it('groups recipes, shows step prompts, and offers Refresh and New', async () => {
    renderWithProviders(<KasWorkflowsPanel />)
    // Both recipes list under their group headings, in their English text.
    expect(await screen.findByText('This project')).toBeTruthy()
    expect(screen.getByText('Global')).toBeTruthy()
    expect(screen.getAllByText('Local').length).toBeGreaterThan(0)
    expect(screen.getByText('Shared')).toBeTruthy()
    // The selected recipe's detail shows its per-step prompt text (gap 27F).
    expect(await screen.findByTestId('kas-recipe-steps')).toBeTruthy()
    expect(screen.getByText('Do the task.')).toBeTruthy()
    // Refresh (gap 16F) and New (gap 18F) controls are present.
    expect(screen.getByTestId('kas-recipe-refresh')).toBeTruthy()
    expect(screen.getByTestId('kas-recipe-new')).toBeTruthy()
  })

  it('creates a recipe through the New form (gap 18F)', async () => {
    const create = vi.spyOn(api, 'kasCreateRecipe').mockResolvedValue({ name: 'my-wf', source: '/p/.kiro/workflows/my-wf.workflow.json' })
    renderWithProviders(<KasWorkflowsPanel />)
    fireEvent.click(await screen.findByTestId('kas-recipe-new'))
    const name = document.getElementById('kas-new-recipe-name') as HTMLInputElement
    fireEvent.change(name, { target: { value: 'my-wf' } })
    fireEvent.click(screen.getByTestId('kas-recipe-create'))
    await waitFor(() => expect(create).toHaveBeenCalledWith('/p', 'my-wf', 'workspace'))
  })
})

/** The alert that holds `text`, for a notice whose title is checked beside its message. */
async function alertWith(text: string): Promise<HTMLElement> {
  const message = await screen.findByText(text)
  const alert = message.closest<HTMLElement>('[role="alert"]')
  if (!alert) throw new Error(`no alert holds ${text}`)
  return alert
}

describe('KasWorkflowsPanel: each failure under the notice, titled', () => {
  it("a failed read of the project's runs is titled Couldn't load the workflow runs", async () => {
    // Given: the project's run history read refused
    vi.spyOn(api, 'kasRuns').mockRejectedValue(new Error('run history unavailable'))
    // When: the panel draws
    renderWithProviders(<KasWorkflowsPanel />)
    // Then: the notice's title names the failed read
    expect(await alertWith('run history unavailable')).toHaveTextContent("Couldn't load the workflow runs")
  })

  it("a failed read of the workflow list is titled Couldn't load saved workflows", async () => {
    // Given: the workflow list read refused
    vi.spyOn(api, 'kasRecipes').mockRejectedValue(new Error('workflow list unavailable'))
    // When: the panel draws
    renderWithProviders(<KasWorkflowsPanel />)
    // Then: the notice's title names the failed read
    expect(await alertWith('workflow list unavailable')).toHaveTextContent("Couldn't load saved workflows")
  })

  it('a refused New workflow says a workflow request failed, then why', async () => {
    // Given: creating a workflow is refused
    vi.spyOn(api, 'kasCreateRecipe').mockRejectedValue(new Error('A workflow named my-wf exists.'))
    renderWithProviders(<KasWorkflowsPanel />)
    fireEvent.click(await screen.findByTestId('kas-recipe-new'))
    fireEvent.change(document.getElementById('kas-new-recipe-name') as HTMLInputElement, { target: { value: 'my-wf' } })
    // When: the person creates it
    fireEvent.click(screen.getByTestId('kas-recipe-create'))
    // Then: the notice carries the title and the refusal
    expect(await alertWith('A workflow named my-wf exists.')).toHaveTextContent('Workflow request failed')
  })

  it('a refused Delete says a workflow request failed, then why', async () => {
    // Given: deleting the selected workflow is refused
    vi.spyOn(api, 'kasDeleteRecipe').mockRejectedValue(new Error('The workflow file is read-only.'))
    renderWithProviders(<KasWorkflowsPanel />)
    // When: the person deletes it and confirms
    fireEvent.click(await screen.findByTestId('kas-recipe-delete'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /delete/i }))
    // Then: the notice carries the title and the refusal
    expect(await alertWith('The workflow file is read-only.')).toHaveTextContent('Workflow request failed')
  })
})

describe('KasTaskRunnerSection: each failed read under the notice, titled', () => {
  it("a failed read of the workflow list is titled Couldn't load saved workflows", async () => {
    // Given: the workflow list read refused
    vi.spyOn(api, 'kasRecipes').mockRejectedValue(new Error('workflow list unavailable'))
    // When: the Task Runner's Workflows section draws
    renderWithProviders(<KasTaskRunnerSection />)
    // Then: the notice's title names the failed read
    expect(await alertWith('workflow list unavailable')).toHaveTextContent("Couldn't load saved workflows")
  })

  it("a failed read of the runs is titled Couldn't load the workflow runs", async () => {
    // Given: the live state read refused
    vi.spyOn(api, 'kasState').mockRejectedValue(new Error('live state unavailable'))
    // When: the Task Runner's Workflows section draws
    renderWithProviders(<KasTaskRunnerSection />)
    // Then: the notice's title names the failed read
    expect(await alertWith('live state unavailable')).toHaveTextContent("Couldn't load the workflow runs")
  })
})
