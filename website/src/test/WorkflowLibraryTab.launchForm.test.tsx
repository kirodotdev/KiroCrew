/** The launch form of a Kiro Agent workflow asks before its typed inputs or
 *  options are lost, whichever way the person leaves it. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useLocation, useNavigate } from 'react-router-dom'

import { api, type KasRecipe } from '../api/client'
import { NavigationLeaveGuardProvider, useGuardedLeave, useNavigationStakeNow } from '../components/NavigationLeaveGuard'
import SidePanelLayout from '../components/SidePanelLayout'
import KasTaskRunnerSection from '../components/workflows/kas/KasTaskRunnerSection'
import { KAS_PROJECT_STORAGE_KEY } from '../components/workflows/kas/KasWorkflowsPanel'
import { i18nT } from '../i18n/t'
import WorkflowLibraryTab from '../pages/overview/WorkflowLibraryTab'
import ProjectsPage from '../pages/ProjectsPage'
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
const backAsks = () => {
  const probe = screen.getByRole('button', { name: 'back asks' })
  fireEvent.click(probe)
  return probe.dataset.stake === 'true'
}

async function openCustomize() {
  renderWithProviders(
    <NavigationLeaveGuardProvider>
      <AppShell />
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
    </NavigationLeaveGuardProvider>,
    { route: '/capabilities?tab=workflows' },
  )
  await screen.findByTestId('kas-launch-form')
}

async function openTaskRunner(page = <KasTaskRunnerSection />) {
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
    () => fireEvent.click(within(screen.getByTestId('kas-run-card')).getByRole('button', { name: /Plan planner/ })),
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

describe('the launch form around a launch', () => {
  it('no longer asks about text a run has taken, and asks again once it is changed', async () => {
    await openCustomize()
    fill('fix the login page')
    fireEvent.click(launchButton())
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
})
