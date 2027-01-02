/** The launch form of a Kiro Agent workflow asks before its typed inputs or
 *  options are lost, whichever way the person leaves it. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useLocation, useNavigate } from 'react-router-dom'

import { api, type KasRecipe } from '../api/client'
import { NavigationLeaveGuardProvider, useGuardedLeave, useNavigationStakeNow } from '../components/NavigationLeaveGuard'
import SidePanelLayout from '../components/SidePanelLayout'
import { KasTaskRunnerWorkflowsTab, useKasTaskRunnerWorkflows } from '../components/workflows/kas/KasTaskRunnerSection'
import { KAS_PROJECT_STORAGE_KEY } from '../components/workflows/kas/KasWorkflowsPanel'
import { i18nT } from '../i18n/t'
import WorkflowLibraryTab from '../pages/overview/WorkflowLibraryTab'
import ProjectsPage from '../pages/ProjectsPage'
import { setActiveSlot } from '../store/chatSlice'
import type { ProjectRun } from '../types'
import { renderWithProviders } from './helpers'
import { kasRow } from './kasFixtures'

const recipe = (name: string): KasRecipe => ({
  name,
  source: `/p/.kiro/workflows/${name}.workflow.json`,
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
})
const REVIEW = recipe('Review')
const DEPLOY = recipe('Deploy')

const DISCARD = i18nT('pages.artifactDetailPage.discard_unsaved_changes')
const DISCARD_BUTTON = i18nT('pages.artifactDetailPage.discard_changes_button')
const CANCEL = i18nT('components.confirmDialog.cancel')

const engine = (name: 'kiro_agent' | 'crew_scripts') => screen.getByRole('radio', { name: i18nT(`apps.workflows.kas.${name}`) })
const form = () => screen.getByTestId('kas-launch-form')
const task = () => within(form()).getByRole('textbox', { name: /task/i })
const fill = (value: string) => fireEvent.change(task(), { target: { value } })
const launchButton = () => within(form()).getByRole('button', { name: i18nT('apps.workflows.kas.launch') })
const where = () => screen.getByTestId('where').textContent
const pickRecipe = (name: string) => fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${name}`) }))

const answer = async (label: string) => {
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(DISCARD)).toBeInTheDocument()
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: label })) })
}
const noDialog = () => expect(screen.queryByRole('dialog')).toBeNull()
const reloadIsStopped = () => {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

/** The parts of the app around the page: an app link, and whether Back would ask. */
function AppShell() {
  const leave = useGuardedLeave()
  const navigate = useNavigate()
  const atStake = useNavigationStakeNow()
  return (
    <>
      <button onClick={() => leave(() => navigate('/schedule'), '/schedule')}>app link</button>
      <button onClick={event => { event.currentTarget.dataset.stake = String(atStake()) }}>back asks</button>
      <span data-testid="where">{useLocation().pathname}</span>
    </>
  )
}
/** A page, which the app takes away with everything typed in it once its route is left. */
function Page({ at, children }: { at: string; children: ReactNode }) {
  return useLocation().pathname === at ? children : null
}
/** Run, and choose another chat before the launch answers, so the run's chat does not take the page away. */
const launchAndStay = async ({ store, queryClient }: Pick<Awaited<ReturnType<typeof openCustomize>>, 'store' | 'queryClient'>) => {
  fireEvent.click(launchButton())
  act(() => { store.dispatch(setActiveSlot('chat-other')) })
  await waitFor(() => expect(queryClient.getMutationCache().getAll().at(-1)?.state.status).toBe('success'))
}
const backAsks = () => {
  const probe = screen.getByRole('button', { name: 'back asks' })
  fireEvent.click(probe)
  return probe.dataset.stake === 'true'
}

async function openCustomize() {
  const view = renderWithProviders(
    <NavigationLeaveGuardProvider>
      <AppShell />
      <Page at="/capabilities">
        <SidePanelLayout
          title="Customize"
          tabs={[
            { key: 'workflows', label: 'Workflows tab', icon: null },
            { key: 'other', label: 'Other tab', icon: null },
          ]}
          rememberKey="lw-l"
        >
          {tab => (tab === 'workflows' ? <WorkflowLibraryTab /> : <div data-testid="other-pane" />)}
        </SidePanelLayout>
      </Page>
    </NavigationLeaveGuardProvider>,
    { route: '/capabilities?tab=workflows' },
  )
  await screen.findByTestId('kas-launch-form')
  return view
}

/** The Task Runner page's Workflows tab, with its state from the page's hook. */
function TaskRunnerTab() {
  return <KasTaskRunnerWorkflowsTab workflows={useKasTaskRunnerWorkflows()} />
}

async function openTaskRunner(page = <TaskRunnerTab />) {
  renderWithProviders(
    <NavigationLeaveGuardProvider>
      <AppShell />
      {page}
    </NavigationLeaveGuardProvider>,
    { route: '/projects' },
  )
  await pickInTaskRunner('Review')
  await screen.findByTestId('kas-launch-form')
}
const taskRunnerPicker = () => screen.getByRole('combobox', { name: i18nT('apps.workflows.kas.recipe') })
async function pickInTaskRunner(name: string) {
  await waitFor(() => expect(taskRunnerPicker()).toBeEnabled())
  fireEvent.click(taskRunnerPicker())
  fireEvent.click(await screen.findByRole('option', { name }))
}

beforeEach(() => {
  localStorage.setItem(KAS_PROJECT_STORAGE_KEY, '/p')
  vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
  vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 })
  vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [kasRow()], approvals: [], revision: 1 })
  vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [REVIEW, DEPLOY] })
  vi.spyOn(api, 'kasRecipeDetail').mockResolvedValue({ recipe: REVIEW, steps: [], definitionAvailable: true })
  vi.spyOn(api, 'workflowDefinitions').mockResolvedValue({ definitions: [] })
  vi.spyOn(api, 'chatFolders').mockResolvedValue([{ id: 'f-wf', name: 'Workflows' }])
  vi.spyOn(api, 'createChatSlot').mockResolvedValue({ key: 'chat-new' } as never)
  vi.spyOn(api, 'chatSlotProject').mockResolvedValue({} as never)
  vi.spyOn(api, 'kasLaunchRun').mockResolvedValue({ slot: 'chat-new', workflowId: 'wf-9' })
})

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
  sessionStorage.clear()
})

/** Each way out of the form in Customize, and what shows that the person got there. */
const WAYS_OUT: [string, () => void, () => void | Promise<unknown>][] = [
  ['the switch to Crew scripts', () => fireEvent.click(engine('crew_scripts')), () => waitFor(() => expect(engine('crew_scripts')).toBeChecked())],
  ['another workflow', () => pickRecipe('Deploy'), () => waitFor(() => expect(screen.getByRole('button', { name: /^Deploy/ })).toHaveAttribute('aria-pressed', 'true'))],
  ['another Customize tab', () => fireEvent.click(screen.getAllByText('Other tab')[0]), () => screen.findByTestId('other-pane')],
  ['a link of the app', () => fireEvent.click(screen.getByRole('button', { name: 'app link' })), () => waitFor(() => expect(where()).toBe('/schedule'))],
  [
    "a step of a run below, which opens the run's chat",
    () => fireEvent.click(within(screen.getByTestId('kas-run-card')).getByRole('button', { name: /Plan/ })),
    () => waitFor(() => expect(where()).toBe('/chat')),
  ],
]

describe('the launch form in Customize > Workflows', () => {
  it.each(WAYS_OUT)('asks before %s, stays on Cancel, and goes there on Discard', async (_way, go, arrived) => {
    await openCustomize()
    await screen.findByTestId('kas-run-card')
    fill('fix the login page')
    go()
    await answer(CANCEL)
    await waitFor(noDialog)
    expect(task()).toHaveValue('fix the login page')
    expect(where()).toBe('/capabilities')
    go()
    await answer(DISCARD_BUTTON)
    await arrived()
    expect(screen.queryByDisplayValue('fix the login page')).toBeNull()
  })

  it.each(WAYS_OUT)('does not ask before %s when nothing was typed', async (_way, go, arrived) => {
    await openCustomize()
    await screen.findByTestId('kas-run-card')
    go()
    await arrived()
    noDialog()
  })

  it('hands the focus back to the switch after Cancel', async () => {
    await openCustomize()
    fill('fix the login page')
    fireEvent.click(engine('crew_scripts'))
    await answer(CANCEL)
    await waitFor(noDialog)
    expect(engine('kiro_agent')).toBeChecked()
    expect(engine('kiro_agent')).toHaveFocus()
  })

  it('stops a reload and the Back button only while it holds text', async () => {
    await openCustomize()
    expect([reloadIsStopped(), backAsks()]).toEqual([false, false])
    fill('fix the login page')
    expect([reloadIsStopped(), backAsks()]).toEqual([true, true])
    fill('')
    expect([reloadIsStopped(), backAsks()]).toEqual([false, false])
  })

  it('asks about a run name typed under the options alone', async () => {
    await openCustomize()
    fireEvent.click(screen.getByTestId('kas-launch-options-toggle'))
    fireEvent.change(screen.getByLabelText(i18nT('apps.workflows.kas.launch_name')), { target: { value: 'nightly' } })
    fireEvent.click(engine('crew_scripts'))
    await answer(CANCEL)
    expect(screen.getByLabelText(i18nT('apps.workflows.kas.launch_name'))).toHaveValue('nightly')
  })
})

describe('a name typed under New workflow', () => {
  const nameField = () => document.getElementById('kas-new-recipe-name') as HTMLInputElement
  const typeName = async (value: string) => {
    await openCustomize()
    fireEvent.click(screen.getByTestId('kas-recipe-new'))
    fireEvent.change(nameField(), { target: { value } })
  }

  it('is asked about on the switch, and kept on Cancel', async () => {
    await typeName('my-flow')
    fireEvent.click(engine('crew_scripts'))
    await answer(CANCEL)
    expect(nameField()).toHaveValue('my-flow')
    await waitFor(noDialog)
    fireEvent.click(engine('crew_scripts'))
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(engine('crew_scripts')).toBeChecked())
  })

  it('stays, with no question, when another workflow is picked', async () => {
    await typeName('my-flow')
    pickRecipe('Deploy')
    await waitFor(() => expect(screen.getByRole('button', { name: /^Deploy/ })).toHaveAttribute('aria-pressed', 'true'))
    noDialog()
    expect(nameField()).toHaveValue('my-flow')
  })

  it('stays beside typed launch text when the second question is cancelled', async () => {
    // Given: a typed name and a typed input
    await typeName('my-flow')
    fill('fix the login page')
    // When: the person agrees to lose one of them and then stays for the other
    fireEvent.click(engine('crew_scripts'))
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(screen.getAllByRole('dialog')).toHaveLength(1))
    await answer(CANCEL)
    // Then: both are still there
    expect(engine('kiro_agent')).toBeChecked()
    expect(nameField()).toHaveValue('my-flow')
    expect(task()).toHaveValue('fix the login page')
  })

  it('keeps its open question once the workflow is created, and Discard goes where the person asked', async () => {
    // Given: a create that is out, and a press on Crew scripts meanwhile
    let finish: () => void = () => {}
    vi.spyOn(api, 'kasCreateRecipe').mockReturnValue(new Promise(resolve => { finish = () => resolve({ source: DEPLOY.source } as never) }))
    await typeName('my-flow')
    fireEvent.click(screen.getByTestId('kas-recipe-create'))
    fireEvent.click(engine('crew_scripts'))
    await screen.findByRole('dialog')
    // When: the workflow is created before the answer
    await act(async () => { finish() })
    await waitFor(() => expect(nameField()).toBeNull())
    // Then: the question is still there and its answer counts
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(engine('crew_scripts')).toBeChecked())
  })

  it('opens the workflow it created with no question about the name', async () => {
    const created = recipe('my-flow')
    vi.spyOn(api, 'kasCreateRecipe').mockImplementation(async () => {
      vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [REVIEW, DEPLOY, created] })
      return { source: created.source as string } as never
    })
    await typeName('my-flow')
    fireEvent.click(screen.getByTestId('kas-recipe-create'))
    await waitFor(() => expect(screen.getByRole('button', { name: /^my-flow/ })).toHaveAttribute('aria-pressed', 'true'))
    noDialog()
  })
})

describe('the launch form while the list under it is read again', () => {
  const readAgain = async (recipes: KasRecipe[]) => {
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes })
    await act(async () => { fireEvent.click(screen.getByTestId('kas-recipe-refresh')) })
  }

  it('keeps the typed text when the file is gone, with Run off, until another workflow is picked', async () => {
    // Given: text typed for Review
    await openCustomize()
    fill('fix the login page')
    // When: its file was renamed and the list is read again
    await readAgain([recipe('Audit'), DEPLOY])
    // Then: the text stays, and Run says there is no file
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Review/ })).toBeNull())
    expect(task()).toHaveValue('fix the login page')
    expect(launchButton()).toBeDisabled()
    expect(within(form()).getByText(i18nT('apps.workflows.kas.not_launchable'))).toBeInTheDocument()
    expect(screen.queryByTestId('kas-recipe-delete')).toBeNull()
    // When: another workflow is picked and the text discarded
    pickRecipe('Deploy')
    await answer(DISCARD_BUTTON)
    // Then: its own empty form is there, and works
    await waitFor(() => expect(task()).toHaveValue(''))
    fill('deploy it')
    expect(launchButton()).toBeEnabled()
  })

  it('keeps the typed text when another workflow now comes first', async () => {
    await openCustomize()
    fill('fix the login page')
    await readAgain([recipe('Audit'), REVIEW, DEPLOY])
    expect(await screen.findByRole('button', { name: /^Audit/ })).toHaveAttribute('aria-pressed', 'false')
    expect(task()).toHaveValue('fix the login page')
    expect(launchButton()).toBeEnabled()
  })

  it('stays on the launched workflow when another one comes first', async () => {
    // Given: the workflow that opened by itself, launched
    const view = await openCustomize()
    fill('fix the login page')
    await readAgain([recipe('Audit'), REVIEW, DEPLOY])
    await launchAndStay(view)
    // Then: its form stays
    await waitFor(() => expect(reloadIsStopped()).toBe(false))
    expect(screen.getByRole('button', { name: /^Review/ })).toHaveAttribute('aria-pressed', 'true')
    expect(task()).toHaveValue('fix the login page')
  })

  it('stays on a workflow launched with nothing typed when another one comes first', async () => {
    const plain = { ...REVIEW, inputs: [] }
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [plain, DEPLOY] })
    await launchAndStay(await openCustomize())
    await readAgain([recipe('Audit'), plain, DEPLOY])
    expect(await screen.findByRole('button', { name: /^Audit/ })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: /^Review/ })).toHaveAttribute('aria-pressed', 'true')
  })

  it('does not ask about launched text when the file lists its inputs in another order', async () => {
    const branch = { name: 'branch', type: 'string' }
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [{ ...REVIEW, inputs: [...REVIEW.inputs, branch] }] })
    const view = await openCustomize()
    fill('fix the login page')
    fireEvent.change(within(form()).getByRole('textbox', { name: /branch/i }), { target: { value: 'main' } })
    await launchAndStay(view)
    await readAgain([{ ...REVIEW, inputs: [branch, ...REVIEW.inputs] }])
    await waitFor(() => expect(within(form()).getAllByRole('textbox')[0]).toHaveValue('main'))
    fireEvent.click(engine('crew_scripts'))
    await waitFor(() => expect(engine('crew_scripts')).toBeChecked())
    noDialog()
  })

  it('sends only the inputs the workflow has now', async () => {
    const branch = { name: 'branch', type: 'string' }
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [{ ...REVIEW, inputs: [...REVIEW.inputs, branch] }] })
    await openCustomize()
    fill('fix the login page')
    fireEvent.change(within(form()).getByRole('textbox', { name: /branch/i }), { target: { value: 'old-branch' } })
    await readAgain([REVIEW])
    await waitFor(() => expect(within(form()).queryByRole('textbox', { name: /branch/i })).toBeNull())
    fireEvent.click(launchButton())
    await waitFor(() => expect(api.kasLaunchRun).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.kasLaunchRun).mock.calls[0][0].inputs).toEqual({ task: 'fix the login page' })
  })

  it('a finished Delete leaves the workflow picked meanwhile, and its text', async () => {
    let finish: () => void = () => {}
    vi.spyOn(api, 'kasDeleteRecipe').mockReturnValue(new Promise(resolve => { finish = () => resolve({ deleted: true } as never) }))
    await openCustomize()
    fireEvent.click(screen.getByTestId('kas-recipe-delete'))
    const dialog = await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: /delete/i })) })
    await waitFor(noDialog)
    pickRecipe('Deploy')
    fill('deploy it')
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [recipe('Audit'), DEPLOY] })
    await act(async () => { finish() })
    expect(await screen.findByRole('button', { name: /^Audit/ })).toBeInTheDocument()
    expect(task()).toHaveValue('deploy it')
  })
})

describe('the launch form around a launch', () => {
  it('no longer asks about text a run has taken, and asks again once it is changed', async () => {
    const view = await openCustomize()
    fill('fix the login page')
    await launchAndStay(view)
    await waitFor(() => expect(reloadIsStopped()).toBe(false))
    expect(task()).toHaveValue('fix the login page')
    fill('fix the logout page')
    fireEvent.click(engine('crew_scripts'))
    await answer(CANCEL)
    fill('fix the login page')
    fireEvent.click(engine('crew_scripts'))
    await waitFor(() => expect(engine('crew_scripts')).toBeChecked())
    noDialog()
  })

  it('asks while the launch is out, and after it was refused', async () => {
    let refuse: (error: Error) => void = () => {}
    vi.spyOn(api, 'kasLaunchRun').mockReturnValue(new Promise((_, reject) => { refuse = reject }))
    await openCustomize()
    fill('fix the login page')
    fireEvent.click(launchButton())
    await waitFor(() => expect(api.kasLaunchRun).toHaveBeenCalledTimes(1))
    fireEvent.click(engine('crew_scripts'))
    await answer(CANCEL)
    await act(async () => { refuse(new Error('engine is busy')) })
    expect(await screen.findByText('engine is busy')).toBeInTheDocument()
    fireEvent.click(engine('crew_scripts'))
    await answer(CANCEL)
    expect(task()).toHaveValue('fix the login page')
  })
})

describe('the launch form in the Task Runner', () => {
  it('asks before a link of the app, and goes there on Discard', async () => {
    await openTaskRunner()
    fill('fix the login page')
    fireEvent.click(screen.getByRole('button', { name: 'app link' }))
    await answer(CANCEL)
    expect(where()).toBe('/projects')
    expect(task()).toHaveValue('fix the login page')
    await waitFor(noDialog)
    fireEvent.click(screen.getByRole('button', { name: 'app link' }))
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(where()).toBe('/schedule'))
  })

  it('asks before another workflow, and opens it on Discard', async () => {
    await openTaskRunner()
    fill('fix the login page')
    await pickInTaskRunner('Deploy')
    await answer(CANCEL)
    expect(taskRunnerPicker()).toHaveTextContent('Review')
    expect(task()).toHaveValue('fix the login page')
    await waitFor(noDialog)
    await pickInTaskRunner('Deploy')
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(taskRunnerPicker()).toHaveTextContent('Deploy'))
    expect(task()).toHaveValue('')
  })

  it('asks before a run picked in the list beside it, and opens that run on Discard', async () => {
    const planned = {
      task_id: 'r1', name: 'Tidy docs', running: false, status: 'planned', tasks: 0, completed: 0, failed: 0, skipped: 0,
      current_task: 0, spec: '', spec_name: 'spec', error: '', tokens_used: 0, replan_count: 0, task_details: [], groups: [],
      started_at: 0, finished_at: 0, work_dir: '', branch_name: '', spec_content: '# spec', lessons_learned: [], commits: 0,
      original_input: 'idea', source: 'text',
    } as unknown as ProjectRun
    vi.spyOn(api, 'taskRunnerStatus').mockResolvedValue({ running: false, available: true, runs: [planned] } as never)
    sessionStorage.setItem('tr-mode', 'workflows')
    await openTaskRunner(<ProjectsPage />)
    const run = await screen.findByRole('button', { name: i18nT('pages.projectsPage.open_project', { name: 'Tidy docs' }) })
    fill('fix the login page')
    fireEvent.click(run)
    await answer(CANCEL)
    expect(task()).toHaveValue('fix the login page')
    await waitFor(noDialog)
    fireEvent.click(run)
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(screen.queryByTestId('kas-launch-form')).toBeNull())
    noDialog()
  })

  it.each([
    ['another tab of the Task Runner', () => screen.getByRole('radio', { name: i18nT('pages.projectsPage.compose') })],
    ['New Task', () => screen.getByRole('button', { name: i18nT('pages.projectsPage.new_task') })],
  ])('asks before %s, stays on Cancel, and goes there on Discard', async (_way, control) => {
    // Given: the Task Runner on its Workflows tab, with an input typed in the launch form
    vi.spyOn(api, 'taskRunnerStatus').mockResolvedValue({ running: false, available: true, runs: [] } as never)
    sessionStorage.setItem('tr-mode', 'workflows')
    await openTaskRunner(<ProjectsPage />)
    fill('fix the login page')
    // When: the person goes there, and cancels
    fireEvent.click(control())
    await answer(CANCEL)
    // Then: the form is still there with their text
    expect(task()).toHaveValue('fix the login page')
    await waitFor(noDialog)
    // When: they go there again, and discard
    fireEvent.click(control())
    await answer(DISCARD_BUTTON)
    // Then: Compose is open
    await waitFor(() => expect(screen.getByRole('radio', { name: i18nT('pages.projectsPage.compose') })).toBeChecked())
    expect(screen.queryByTestId('kas-launch-form')).toBeNull()
  })
})
