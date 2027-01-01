import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import type { KasRecipe } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import { renderWithProviders } from '../../../test/helpers'
import { kasRow } from '../../../test/kasFixtures'
import KasWorkflowsPanel, { KAS_PROJECT_STORAGE_KEY } from './KasWorkflowsPanel'
import KasTaskRunnerSection from './KasTaskRunnerSection'
import { KAS_STATE_KEY } from './useKasWorkflows'
import { i18nT } from '../../../i18n/t'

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

describe('KasWorkflowsPanel recipes', () => {
  it('groups recipes, shows step prompts, and offers Refresh and New', async () => {
    renderWithProviders(<KasWorkflowsPanel />)
    // Both recipes list under their group headings, in their English text.
    expect(await screen.findByText('This project')).toBeTruthy()
    expect(screen.getByText('Global')).toBeTruthy()
    expect(screen.getAllByText('Local').length).toBeGreaterThan(0)
    expect(screen.getByText('Shared')).toBeTruthy()
    // The selected recipe's detail shows its per-step prompt text.
    expect(await screen.findByTestId('kas-recipe-steps')).toBeTruthy()
    expect(screen.getByText('Do the task.')).toBeTruthy()
    // Refresh and New controls are present.
    expect(screen.getByTestId('kas-recipe-refresh')).toBeTruthy()
    expect(screen.getByTestId('kas-recipe-new')).toBeTruthy()
  })

  it('creates a recipe through the New form', async () => {
    const create = vi.spyOn(api, 'kasCreateRecipe').mockResolvedValue({ name: 'my-wf', source: '/p/.kiro/workflows/my-wf.workflow.json' })
    renderWithProviders(<KasWorkflowsPanel />)
    fireEvent.click(await screen.findByTestId('kas-recipe-new'))
    const name = document.getElementById('kas-new-recipe-name') as HTMLInputElement
    fireEvent.change(name, { target: { value: 'my-wf' } })
    fireEvent.click(screen.getByTestId('kas-recipe-create'))
    await waitFor(() => expect(create).toHaveBeenCalledWith('/p', 'my-wf', 'workspace'))
  })

  it('takes no edit to the name or the scope while the workflow is being created', async () => {
    // Given: a create request that stays out until `refuse`
    let refuse: (error: Error) => void = () => {}
    vi.spyOn(api, 'kasCreateRecipe').mockReturnValue(new Promise((_, reject) => { refuse = reject }))
    renderWithProviders(<KasWorkflowsPanel />)
    fireEvent.click(await screen.findByTestId('kas-recipe-new'))
    const name = document.getElementById('kas-new-recipe-name') as HTMLInputElement
    const scope = screen.getByRole('combobox', { name: i18nT('apps.workflows.kas.new_recipe_scope') })
    fireEvent.change(name, { target: { value: 'my-wf' } })
    // When: the person creates it
    fireEvent.click(screen.getByTestId('kas-recipe-create'))
    // Then: neither field takes an edit the answer would discard
    await waitFor(() => expect(name).toBeDisabled())
    expect(scope).toBeDisabled()
    // When: the request is refused, both take edits again, with the name as typed
    await act(async () => { refuse(new Error('A workflow named my-wf exists.')) })
    await waitFor(() => expect(name).toBeEnabled())
    expect(scope).toBeEnabled()
    expect(name.value).toBe('my-wf')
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
    expect(screen.queryByText('No workflow runs yet.')).toBeNull()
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

  it('Dismiss takes away the notice of a refused Delete, and of a file that did not open', async () => {
    // Given: a refused Delete under its notice
    vi.spyOn(api, 'kasDeleteRecipe').mockRejectedValue(new Error('The workflow file is read-only.'))
    vi.spyOn(api, 'revealPath').mockRejectedValue(new ApiError(403, 'blocked'))
    vi.spyOn(console, 'error').mockImplementation(() => {})
    renderWithProviders(<KasWorkflowsPanel />)
    fireEvent.click(await screen.findByTestId('kas-recipe-delete'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /delete/i }))
    // When: the person dismisses it
    fireEvent.click(within(await alertWith('The workflow file is read-only.')).getByRole('button', { name: 'Dismiss' }))
    // Then: it is gone
    await waitFor(() => expect(screen.queryByText('The workflow file is read-only.')).toBeNull())
    // When: Edit then fails, and that notice is dismissed too
    fireEvent.click(screen.getByTestId('kas-recipe-edit'))
    const notice = await screen.findByText(i18nT('components.filePathMenu.reveal_blocked'))
    fireEvent.click(within(notice.closest('[role="alert"]') as HTMLElement).getByRole('button', { name: 'Dismiss' }))
    // Then: no notice is left
    await waitFor(() => expect(screen.queryByText(i18nT('components.filePathMenu.reveal_blocked'))).toBeNull())
  })
})

describe('KasWorkflowsPanel: the line above the project', () => {
  const WHERE = 'Each run opens a chat in the Workflows folder, and Kiro Agent posts a summary there when the run ends.'

  it.each([
    ['Customize', <KasWorkflowsPanel key="c" />],
    ['the Task Runner', <KasTaskRunnerSection key="t" />],
  ])('in %s says only where a run reports', async (_where, ui) => {
    renderWithProviders(ui)
    expect(await screen.findByText(WHERE)).toBeInTheDocument()
  })
})

describe('KasWorkflowsPanel: the runs of the project just picked', () => {
  it("shows that project's loading state, never the earlier project's runs", async () => {
    // Given: /p with a live run on screen, and /q whose runs stay out until `answer`
    let answer: () => void = () => {}
    vi.spyOn(api, 'kasRuns').mockImplementation(cwd =>
      cwd === '/p'
        ? Promise.resolve({ runs: [kasRow({ workflowId: 'wf-p', name: 'Run of p' })], approvals: [], revision: 1 })
        : new Promise(resolve => {
            answer = () => resolve({ runs: [kasRow({ workflowId: 'wf-q', name: 'Run of q' })], approvals: [], revision: 1 })
          }),
    )
    renderWithProviders(<KasWorkflowsPanel />)
    const runs = screen.getByRole('region', { name: 'Runs in this project' })
    expect(await within(runs).findByRole('article', { name: 'Run of p' })).toBeInTheDocument()
    // When: the person picks /q
    const field = screen.getByLabelText('Project')
    fireEvent.change(field, { target: { value: '/q' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    await waitFor(() => expect(api.kasRuns).toHaveBeenCalledWith('/q'))
    // Then: no run of /p, with its Pause and Stop, stands under it, and nothing says there are none
    expect(within(runs).queryByRole('article')).toBeNull()
    expect(within(runs).getByText('Loading…')).toBeInTheDocument()
    expect(within(runs).queryByTestId('kas-runs-empty')).toBeNull()
    // When: the answer arrives
    await act(async () => { answer() })
    // Then: /q's run is there
    expect(await within(runs).findByRole('article', { name: 'Run of q' })).toBeInTheDocument()
    expect(within(runs).queryByText('Loading…')).toBeNull()
  })

  it('keeps the runs on screen while the same project is read again for a new run', async () => {
    // Given: /p with one run on screen
    let answer: () => void = () => {}
    const first = kasRow({ workflowId: 'wf-1', name: 'First run' })
    const second = kasRow({ workflowId: 'wf-2', name: 'Second run' })
    vi.spyOn(api, 'kasRuns')
      .mockResolvedValueOnce({ runs: [first], approvals: [], revision: 1 })
      .mockReturnValue(new Promise(resolve => { answer = () => resolve({ runs: [first, second], approvals: [], revision: 2 }) }))
    const { queryClient } = renderWithProviders(<KasWorkflowsPanel />)
    await screen.findByRole('article', { name: 'First run' })
    await waitFor(() => expect(queryClient.getQueryState(KAS_STATE_KEY)?.status).toBe('success'))
    expect(api.kasRuns).toHaveBeenCalledTimes(1)
    // When: the live state learns of a second run, so the project is read again
    act(() => { queryClient.setQueryData(KAS_STATE_KEY, { runs: [second], approvals: [], revision: 2, recipesRevision: 1 }) })
    await waitFor(() => expect(api.kasRuns).toHaveBeenCalledTimes(2))
    // Then: the first run stays until the answer, which adds the second
    expect(screen.getByRole('article', { name: 'First run' })).toBeInTheDocument()
    await act(async () => { answer() })
    expect(await screen.findByRole('article', { name: 'Second run' })).toBeInTheDocument()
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
    expect(screen.queryByText('No workflow runs yet.')).toBeNull()
  })
})

describe('KasTaskRunnerSection: the runs of the picked project alone', () => {
  it("draws none of another project's runs, and the project's own that are not live", async () => {
    // Given: a live run of another project, and a saved run of /p
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow({ workflowId: 'wf-q', name: 'Run of q' })], approvals: [], revision: 1, recipesRevision: 1 })
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [kasRow({ workflowId: 'wf-p', name: 'Run of p' })], approvals: [], revision: 1 })
    // When: the section draws for /p
    renderWithProviders(<KasTaskRunnerSection />)
    // Then: only /p's run has a card
    expect(await screen.findByRole('article', { name: 'Run of p' })).toBeInTheDocument()
    expect(screen.queryByRole('article', { name: 'Run of q' })).toBeNull()
  })

  it('says it is loading, not that there are no runs, until the read is in', async () => {
    let answer: () => void = () => {}
    vi.spyOn(api, 'kasRuns').mockReturnValue(new Promise(resolve => { answer = () => resolve({ runs: [], approvals: [], revision: 1 }) }))
    renderWithProviders(<KasTaskRunnerSection />)
    expect(await screen.findByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-runs-empty')).toBeNull()
    await act(async () => { answer() })
    expect(await screen.findByTestId('kas-runs-empty')).toBeInTheDocument()
  })

  it('a refused list read does not also say the project has no workflows', async () => {
    vi.spyOn(api, 'kasRecipes').mockRejectedValue(new Error('workflow list unavailable'))
    renderWithProviders(<KasTaskRunnerSection />)
    await alertWith('workflow list unavailable')
    expect(screen.queryByText(i18nT('apps.workflows.kas.no_recipes'))).toBeNull()
  })
})
