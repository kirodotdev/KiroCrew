/**
 * The bell's Continue in Task Runner leads to a run paused on a step that asked the
 * person something. The link names the step, and the page opens it where the answer is
 * typed: the step's description, with what it asked read above.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, getConfig, render, screen, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import ProjectsPage from '../pages/ProjectsPage'
import { i18nT } from '../i18n/t'
import { __resetSmartNotificationForTests, keepSmartNotification } from '../utils/smartNotification'
import type { ProjectRun, TaskDetail } from '../types'

vi.mock('../pages/aidlc/DagView', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../pages/aidlc/DagView')>()),
  default: () => <div data-testid="dag-view" />,
}))
vi.mock('../components/AgentSelector', () => ({ default: () => <div /> }))

const runs = vi.hoisted(() => ({ list: [] as unknown[], saved: [] as unknown[][], renamed: [] as unknown[][], executed: [] as unknown[], ready: null as Promise<void> | null, answered: null as Promise<void> | null }))
vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'taskRunnerStatus') return vi.fn(async () => { await runs.ready; return { running: false, available: true, runs: runs.list } })
      if (prop === 'approvals') return vi.fn(async () => [])
      if (prop === 'renameTaskRun') return vi.fn(async (...args: unknown[]) => { runs.renamed.push(args); return { ok: true } })
      // A plan and a discard answer when the test lets them.
      if (prop === 'planTask') return vi.fn(async () => { await runs.answered; return { ok: true, task_id: 'planned' } })
      if (prop === 'deleteTaskRun') return vi.fn(async () => { await runs.answered; return { ok: true } })
      if (prop === 'executePlan') return vi.fn(async (id: string) => { runs.executed.push(id); return { ok: true } })
      if (prop === 'updateTask') return vi.fn(async (...args: unknown[]) => { runs.saved.push(args); return { ok: true, ...(args[2] as object) } })
      return vi.fn().mockResolvedValue({ ok: true })
    },
  }),
}))

const step = (index: number, over: Partial<TaskDetail> = {}): TaskDetail => ({
  index, title: `Step ${index}`, description: `do ${index}`, status: 'pending', error: '', result: '', attempts: 0, depends_on: [], requires_approval: false, ...over,
} as TaskDetail)

const run = (id: string, name: string): ProjectRun => ({
  task_id: id, name, running: false, status: 'paused',
  tasks: 2, completed: 1, failed: 0, skipped: 0, current_task: 2,
  spec: '', spec_name: 'spec', error: '', tokens_used: 0, replan_count: 0,
  task_details: [step(1, { status: 'passed' }), step(2, { title: `Pick for ${name}`, description: `do 2 for ${name}`, error: `Waiting on input: which fruit for ${name}?` })],
  started_at: 0, finished_at: 0, work_dir: '', branch_name: '', spec_content: '# spec',
  lessons_learned: [], commits: 0, original_input: 'idea', source: 'text', groups: [[1], [2]],
})

const show = (at: string) => render(
  <Provider store={createTestStore()}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>
        <MemoryRouter initialEntries={[at]}>
          <NavigationLeaveGuardProvider>
            <Link to="/projects?applied=fruit&step=2">bell</Link>
            <Link to="/projects?applied=fruit">bell, no step</Link>
            <Link to="/projects?applied=other&step=2">bell, other run</Link>
            <ProjectsPage />
          </NavigationLeaveGuardProvider>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
const field = () => screen.queryByLabelText('Task description')
const pick = (name: string) => fireEvent.click(screen.getByRole('button', { name: i18nT('pages.projectsPage.open_project', { name }) }))

/** Press *name* in the dialog, and wait until it has closed and the page can be used again. */
const answer = async (name: string) => {
  const button = within(await screen.findByRole('dialog')).getByRole('button', { name })
  await act(async () => { fireEvent.click(button) })
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
}

// The bell that leads here is Smart notification's.
afterEach(() => { __resetSmartNotificationForTests() })

describe('Task Runner opened at the step that asked', () => {
  beforeEach(() => { sessionStorage.clear(); localStorage.clear(); keepSmartNotification(true); runs.saved = []; runs.renamed = []; runs.ready = null; runs.list = [run('fruit', 'Fruit order'), run('other', 'Other run')] })

  it("puts the caret in that step's description, under its question", async () => {
    show('/projects?applied=fruit&step=2')
    await waitFor(() => expect(field()).toHaveFocus())
    expect(field()).toHaveValue('do 2 for Fruit order')
    expect(screen.getByTestId('task-question')).toHaveTextContent('which fruit for Fruit order?')
    expect(screen.getByRole('button', { name: /Resume/ })).toBeEnabled()
  })

  it('opens it again when the same link is followed again', async () => {
    show('/projects?applied=fruit&step=2')
    await waitFor(() => expect(field()).toHaveFocus())
    field()!.blur()
    fireEvent.click(screen.getByText('bell'))
    await waitFor(() => expect(field()).toHaveFocus())
  })

  it('follows a link pressed on another run, and opens no step for a run chosen by hand', async () => {
    show('/projects?applied=other')
    await screen.findByTestId('dag-view')
    expect(field()).toBeNull()
    fireEvent.click(screen.getByText('bell'))
    await waitFor(() => expect(field()).toHaveFocus())
    expect(screen.getByTestId('task-question')).toHaveTextContent('Fruit order')
    pick('Other run')
    await waitFor(() => expect(field()).toBeNull())
    pick('Fruit order')
    await waitFor(() => expect(screen.getAllByText('Fruit order').length).toBeGreaterThan(1))
    expect(field()).toBeNull()
  })

  it('opens a run that pauses while the list read before the link is on its way', async () => {
    let release = () => {}
    runs.ready = new Promise<void>(resolve => { release = resolve })
    runs.list = [run('other', 'Other run')]
    show('/projects')
    fireEvent.click(screen.getByText('bell'))
    await act(async () => { release() })
    await screen.findByRole('button', { name: i18nT('pages.projectsPage.open_project', { name: 'Other run' }) })
    expect(field()).toBeNull()
    runs.list = [run('fruit', 'Fruit order'), run('other', 'Other run')]
    await waitFor(() => expect(field()).toHaveFocus(), { timeout: 8000 })
    expect(screen.getByTestId('task-question')).toHaveTextContent('Fruit order')
  }, 15_000)

  it.each([true, false])('shows and saves the text of the run it leads to, with the same step of another run open (setting on at the start: %s)', async on => {
    keepSmartNotification(on)
    show('/projects?applied=fruit')
    await screen.findByTestId('dag-view')
    pick('Other run')
    await waitFor(() => expect(screen.getByTestId('project-name-trigger')).toHaveTextContent('Other run'))
    act(() => { keepSmartNotification(true) })
    fireEvent.click(screen.getByText('bell, other run'))
    await waitFor(() => expect(field()).toHaveValue('do 2 for Other run'))
    fireEvent.click(screen.getByText('bell'))
    await waitFor(() => expect(screen.getByTestId('task-question')).toHaveTextContent('Fruit order'))
    expect(field()).toHaveValue('do 2 for Fruit order')
    expect(field()).toHaveFocus()
    fireEvent.change(field()!, { target: { value: 'do 2 for Fruit order: apples' } })
    fireEvent.click(screen.getByRole('button', { name: /Save/ }))
    await waitFor(() => expect(runs.saved).toEqual([
      ['fruit', 2, { title: 'Pick for Fruit order', description: 'do 2 for Fruit order: apples', depends_on: [] }],
    ]))
  })

  it('asks before it drops what was typed for another run while the linked one loaded', async () => {
    show('/projects?applied=other&step=2')
    await waitFor(() => expect(field()).toHaveFocus())
    // Nothing is typed at the press, so nothing is asked then.
    const press = async () => {
      let loaded = () => {}
      runs.ready = new Promise<void>(r => { loaded = r })
      fireEvent.click(screen.getByText('bell'))
      expect(screen.queryByRole('dialog')).toBeNull()
      return async () => { await act(async () => { loaded() }) }
    }
    const loaded = await press()
    fireEvent.change(field()!, { target: { value: 'half an answer' } })
    await loaded()
    await answer(i18nT('components.confirmDialog.cancel'))
    expect(field()).toHaveValue('half an answer')
    expect(screen.getByTestId('task-question')).toHaveTextContent('Other run')

    fireEvent.change(field()!, { target: { value: 'do 2 for Other run' } })
    const again = await press()
    fireEvent.change(field()!, { target: { value: 'half an answer' } })
    await again()
    await answer(i18nT('pages.artifactDetailPage.discard_changes_button'))
    await waitFor(() => expect(field()).toHaveValue('do 2 for Fruit order'))
    expect(field()).toHaveFocus()
  })

  describe('with an answer typed while the page was about to show something else', () => {
    const planned = () => ({ ...run('planned', 'New plan'), status: 'planned' }) as ProjectRun
    const title = () => screen.getByTestId('project-name-trigger')
    const later = () => {
      let done = () => {}
      runs.answered = new Promise<void>(r => { done = r })
      return async () => { await act(async () => { done() }) }
    }
    /** Type the moment the step shows its text: in the same task as the commit that shows it,
     *  before React runs that commit's effects, as a person typing at once does. The wait runs
     *  in Testing Library's async wrapper, as `waitFor` does, so the page renders on its own. */
    const type = () => getConfig().asyncWrapper(() => new Promise<void>(resolve => {
      const typeOnce = () => {
        const shown = field()
        if (!shown || (shown as HTMLTextAreaElement).value !== 'do 2 for Fruit order') return false
        watcher.disconnect()
        fireEvent.change(shown, { target: { value: 'half an answer' } })
        resolve()
        return true
      }
      const watcher = new MutationObserver(() => { typeOnce() })
      onTestFinished(() => watcher.disconnect())
      if (!typeOnce()) watcher.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true })
    }))
    /** Plan or run an idea, and answer a step from the bell before the plan is ready. */
    const planThenAnswer = async (how: 'Plan' | 'Run', on = true) => {
      const ready = later()
      show('/projects')
      fireEvent.change(await screen.findByLabelText(i18nT('pages.projectsPage.describe_your_task')), { target: { value: 'an idea' } })
      fireEvent.click(screen.getByRole('button', { name: i18nT(how === 'Plan' ? 'pages.projectsPage.plan' : 'pages.projectsPage.run') }))
      fireEvent.click(screen.getByText('bell'))
      await type()
      act(() => { keepSmartNotification(on) })
      runs.list = [...runs.list, planned()]
      await ready()
    }
    beforeEach(() => { runs.answered = null; runs.executed = [] })

    it.each(['Plan', 'Run'] as const)('asks before a finished plan replaces it, and starts nothing when it stays (%s)', async how => {
      await planThenAnswer(how)
      await answer(i18nT('components.confirmDialog.cancel'))
      expect(field()).toHaveValue('half an answer')
      // The plan is in the list, and opening it by hand does not start it.
      pick('New plan')
      await answer(i18nT('pages.artifactDetailPage.discard_changes_button'))
      await waitFor(() => expect(title()).toHaveTextContent('New plan'))
      expect(runs.executed).toEqual([])
    })

    it('opens and starts the plan when what was typed is given up', async () => {
      await planThenAnswer('Run')
      await answer(i18nT('pages.artifactDetailPage.discard_changes_button'))
      await waitFor(() => expect(runs.executed).toEqual(['planned']))
      expect(title()).toHaveTextContent('New plan')
    })

    it('with Smart notification off, opens the finished plan at once, as before', async () => {
      await planThenAnswer('Plan', false)
      await waitFor(() => expect(title()).toHaveTextContent('New plan'))
      expect(screen.queryByRole('dialog')).toBeNull()
    })

    it('asks before a plan found after a reload replaces it', async () => {
      sessionStorage.setItem('tr-planning', '1')
      runs.list = [...runs.list, planned()]
      show('/projects?applied=fruit&step=2')
      await type()
      expect(await screen.findByRole('dialog', undefined, { timeout: 5000 })).toBeInTheDocument()
      await answer(i18nT('components.confirmDialog.cancel'))
      expect(field()).toHaveValue('half an answer')
    })

    it.each([true, false])('keeps it when the discard of the run open before is answered (setting on: %s)', async on => {
      keepSmartNotification(on)
      runs.list = [...runs.list, planned()]
      const discarded = later()
      show('/projects?applied=planned')
      fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.projectsPage.discard') }))
      fireEvent.click(screen.getByText('bell, no step'))
      await waitFor(() => expect(title()).toHaveTextContent('Fruit order'))
      await discarded()
      if (on) expect(title()).toHaveTextContent('Fruit order')
      else await waitFor(() => expect(screen.queryByTestId('project-name-trigger')).toBeNull())
    })
  })

  it('never gives the run it leads to the name being typed for another one', async () => {
    keepSmartNotification(false)
    show('/projects?applied=other')
    fireEvent.click(await screen.findByTestId('project-name-trigger'))
    fireEvent.change(screen.getByTestId('project-rename-input'), { target: { value: 'Half a na' } })
    // Turned on meanwhile: what is being typed stays.
    act(() => { keepSmartNotification(true) })
    expect(screen.getByTestId('project-rename-input')).toHaveValue('Half a na')
    fireEvent.click(screen.getByText('bell'))
    await waitFor(() => expect(field()).toHaveFocus())
    expect(screen.queryByTestId('project-rename-input')).toBeNull()
    expect(runs.renamed).toEqual([['other', 'Half a na']])
  })

  it('keeps the Idea tab the person chose when they open another run', async () => {
    show('/projects?applied=other')
    const tabs = () => within(screen.getByRole('tablist', { name: 'Project view' }))
    await screen.findByTestId('dag-view')
    fireEvent.click(tabs().getByRole('tab', { name: 'Idea' }))
    pick('Fruit order')
    await waitFor(() => expect(screen.getByTestId('project-name-trigger')).toHaveTextContent('Fruit order'))
    expect(tabs().getByRole('tab', { selected: true })).toHaveTextContent('Idea')
  })
})

describe('Task Runner opened from the bell on a phone', () => {
  beforeEach(() => {
    sessionStorage.clear(); localStorage.clear(); keepSmartNotification(true); runs.ready = null; runs.list = [run('fruit', 'Fruit order'), run('other', 'Other run')]
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query.includes('max-width'), media: query, addEventListener: () => {}, removeEventListener: () => {},
    }))
  })
  afterEach(() => { vi.unstubAllGlobals() })

  const listed = () => screen.queryByRole('button', { name: i18nT('pages.projectsPage.open_project', { name: 'Other run' }) })

  it('with Smart notification off, a link opens the run and leaves the list open, as before', async () => {
    keepSmartNotification(false)
    show('/projects')
    fireEvent.click(await screen.findByRole('button', { name: 'Expand sidebar' }))
    await waitFor(() => expect(listed()).not.toBeNull())
    fireEvent.click(screen.getByText('bell, no step'))
    await waitFor(() => expect(screen.getByTestId('project-name-trigger')).toHaveTextContent('Fruit order'))
    expect(listed()).not.toBeNull()
  })

  it.each(['bell', 'bell, no step'])('shows the run in place of the open list (%s)', async link => {
    show('/projects')
    fireEvent.click(await screen.findByRole('button', { name: 'Expand sidebar' }))
    await waitFor(() => expect(listed()).not.toBeNull())
    fireEvent.click(screen.getByText(link))
    await waitFor(() => expect(screen.getByTestId('project-name-trigger')).toHaveTextContent('Fruit order'))
    expect(listed()).toBeNull()
    expect(screen.getByRole('button', { name: /Resume/ })).toBeVisible()
  })
})
