/**
 * Task edits typed into a planned run's task panel are unsaved until Save. Opening
 * another run or New task from the rail, the run's Chat button, an in-app route
 * change and a reload must ask before they drop them, as the Prompts tab and the
 * artifact editor do.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { namedCeiling } from './namedCeiling'
import { ThemeProvider } from '../hooks/useTheme'
import { i18nT } from '../i18n/t'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation } from '../components/NavigationLeaveGuard'
import type { ProjectRun, TaskDetail } from '../types'

vi.mock('../pages/aidlc/DagView', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../pages/aidlc/DagView')>()),
  default: ({ nodes, onNodeClick }: { nodes: { id: string }[]; onNodeClick: (id: string) => void }) => (
    <div data-testid="dag-view">
      {nodes.map((n) => (
        <div key={n.id}>
          <button type="button" onClick={() => onNodeClick(n.id)}>{`pick-${n.id}`}</button>
        </div>
      ))}
    </div>
  ),
}))
vi.mock('../pages/aidlc/PhasedView', () => ({ default: () => <div data-testid="phased-view" /> }))
vi.mock('../components/AgentSelector', () => ({ default: () => <div /> }))

const runs = vi.hoisted(() => ({ list: [] as unknown[], toChat: (() => Promise.resolve({ ok: true, slot: 'task-review-1' })) as () => Promise<unknown> }))
vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'taskRunnerStatus') return vi.fn(async () => ({ running: false, available: true, runs: runs.list }))
      if (prop === 'approvals') return vi.fn(async () => [])
      if (prop === 'taskRunToChat') return () => runs.toChat()
      return vi.fn().mockResolvedValue({ ok: true })
    },
  }),
}))

const task = (index: number, title: string, description: string): TaskDetail => ({
  index, title, description, status: 'pending', error: '', result: '', attempts: 0, depends_on: [], requires_approval: false,
} as TaskDetail)

const run = (id: string, name: string): ProjectRun => ({
  task_id: id, name, running: false, status: 'planned',
  tasks: 2, completed: 0, failed: 0, skipped: 0, current_task: 0,
  spec: '', spec_name: 'spec', error: '', tokens_used: 0, replan_count: 0,
  task_details: [task(1, 'Setup', `${name} setup description`), task(2, 'Build', `${name} build description`)],
  started_at: 0, finished_at: 0, work_dir: '', branch_name: '', spec_content: '# spec',
  lessons_learned: [], commits: 0, original_input: 'idea', source: 'text', groups: [[1], [2]],
})

const TYPED = 'A long, careful rewrite of the setup step that the person has not saved yet.'
const DISCARD = i18nT('pages.artifactDetailPage.discard_unsaved_changes')
const DISCARD_BUTTON = i18nT('pages.artifactDetailPage.discard_changes_button')
const CANCEL = i18nT('components.confirmDialog.cancel')

// The rail renders after the first status fetch resolves and the page commits it.
const RAIL_READY = () => namedCeiling('RAIL_READY', 5000)
// The task panel mounts after the DAG pick, then fills the draft from the run.
const PANEL_READY = () => namedCeiling('PANEL_READY', 5000)
// The confirm dialog renders on the commit after the click sets its state.
const DIALOG_OPEN = () => namedCeiling('DIALOG_OPEN', 5000)
// Discard clears the edits on the commit after the dialog resolves.
const EDITS_CLEARED = () => namedCeiling('EDITS_CLEARED', 5000)

import ProjectsPage from '../pages/ProjectsPage'

let mayLeave: () => boolean = () => true
/** Ask the shell's leave guard the way a sidebar click does, inside act: the guard may open a dialog. */
const askToLeave = () => {
  let allowed = true
  act(() => { allowed = mayLeave() })
  return allowed
}
function MayLeaveProbe() {
  mayLeave = useMayLeaveForNavigation()
  return null
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <NavigationLeaveGuardProvider>
            <MemoryRouter>
              <MayLeaveProbe />
              <ProjectsPage />
            </MemoryRouter>
          </NavigationLeaveGuardProvider>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

const openRun = async (name: string) =>
  fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.projectsPage.open_project', { name }) }, RAIL_READY()))
const descriptionBox = () => screen.getByLabelText(i18nT('pages.aidlc.taskDetailPanel.task_description')) as HTMLTextAreaElement
/** Whether a reload would be held right now; asks nobody, unlike `mayLeave`. */
const unloadBlocked = () => {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}
/** Answer the confirm dialog. Async act, because the answer resolves a promise whose
 *  continuation (switching the run, clearing the edits) sets state a microtask later. */
const answer = async (label: string) => {
  const button = within(await screen.findByRole('dialog', undefined, DIALOG_OPEN())).getByRole('button', { name: label })
  await act(async () => { fireEvent.click(button) })
}

async function editAlphaTaskOne() {
  renderPage()
  await openRun('Alpha')
  fireEvent.click(await screen.findByRole('button', { name: 'pick-1' }, PANEL_READY()))
  await waitFor(() => expect(descriptionBox().value).toBe('Alpha setup description'), PANEL_READY())
  fireEvent.change(descriptionBox(), { target: { value: TYPED } })
  expect(descriptionBox().value).toBe(TYPED)
}

beforeEach(() => {
  runs.list = [run('run-a', 'Alpha'), run('run-b', 'Beta')]
  runs.toChat = () => Promise.resolve({ ok: true, slot: 'task-review-1' })
})

describe('ProjectsPage keeps unsaved task edits until the person agrees to leave the run', () => {
  it('asks before another run replaces the run holding unsaved edits, and keeps them on Cancel', async () => {
    await editAlphaTaskOne()
    await openRun('Beta')
    expect(await screen.findByText(DISCARD, undefined, DIALOG_OPEN())).toBeInTheDocument()
    await answer(CANCEL)
    expect(descriptionBox().value).toBe(TYPED)
  })

  it('opens the other run when the person agrees to discard', async () => {
    await editAlphaTaskOne()
    await openRun('Beta')
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.aidlc.taskDetailPanel.task_description'))).toBeNull(), PANEL_READY())
    fireEvent.click(await screen.findByRole('button', { name: 'pick-1' }, PANEL_READY()))
    await waitFor(() => expect(descriptionBox().value).toBe('Beta setup description'), PANEL_READY())
  })

  it('asks before New task replaces the run holding unsaved edits', async () => {
    await editAlphaTaskOne()
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.projectsPage.new_task')) }))
    expect(await screen.findByText(DISCARD, undefined, DIALOG_OPEN())).toBeInTheDocument()
    await answer(CANCEL)
    expect(descriptionBox().value).toBe(TYPED)
  })

  it('warns before the page unloads with unsaved task edits', async () => {
    await editAlphaTaskOne()
    expect(unloadBlocked()).toBe(true)
  })

  it('does not ask when nothing was edited, or once the edit is typed back', async () => {
    renderPage()
    await openRun('Alpha')
    fireEvent.click(await screen.findByRole('button', { name: 'pick-1' }, PANEL_READY()))
    await waitFor(() => expect(descriptionBox().value).toBe('Alpha setup description'), PANEL_READY())
    fireEvent.change(descriptionBox(), { target: { value: TYPED } })
    fireEvent.change(descriptionBox(), { target: { value: 'Alpha setup description' } })
    await openRun('Beta')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(unloadBlocked()).toBe(false)
  })

  it('asks when the edit is on the second task and another task of the run was opened since', async () => {
    renderPage()
    await openRun('Alpha')
    fireEvent.click(await screen.findByRole('button', { name: 'pick-2' }, PANEL_READY()))
    await waitFor(() => expect(descriptionBox().value).toBe('Alpha build description'), PANEL_READY())
    fireEvent.change(descriptionBox(), { target: { value: TYPED } })
    fireEvent.click(screen.getByRole('button', { name: 'pick-1' }))
    await waitFor(() => expect(descriptionBox().value).toBe('Alpha setup description'), PANEL_READY())
    await openRun('Beta')
    expect(await screen.findByText(DISCARD, undefined, DIALOG_OPEN())).toBeInTheDocument()
    await answer(CANCEL)
    fireEvent.click(screen.getByRole('button', { name: 'pick-2' }))
    await waitFor(() => expect(descriptionBox().value).toBe(TYPED), PANEL_READY())
  })

  it('asks before an in-app route change drops unsaved task edits, and lets the next one through after Discard', async () => {
    await editAlphaTaskOne()
    expect(askToLeave()).toBe(false)
    expect(await screen.findByText(DISCARD, undefined, DIALOG_OPEN())).toBeInTheDocument()
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(unloadBlocked()).toBe(false), EDITS_CLEARED())
    expect(askToLeave()).toBe(true)
    // The panel's own draft goes with the edits: reopened, the task reads as saved.
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.aidlc.taskDetailPanel.task_description'))).toBeNull(), PANEL_READY())
    fireEvent.click(screen.getByRole('button', { name: 'pick-1' }))
    await waitFor(() => expect(descriptionBox().value).toBe('Alpha setup description'), PANEL_READY())
  })

  it('stops asking once the edit is saved', async () => {
    await editAlphaTaskOne()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.aidlc.taskDetailPanel.save') }))
    await waitFor(() => expect(unloadBlocked()).toBe(false), EDITS_CLEARED())
    await openRun('Beta')
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it("asks before the run's Chat button leaves for chat with unsaved task edits", async () => {
    await editAlphaTaskOne()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.projectsPage.chat') }))
    expect(await screen.findByText(DISCARD, undefined, DIALOG_OPEN())).toBeInTheDocument()
    await answer(CANCEL)
    expect(descriptionBox().value).toBe(TYPED)
  })

  it('asks before Chat leaves when the edit was typed while its request ran', async () => {
    let answerToChat: (body: unknown) => void = () => {}
    runs.toChat = () => new Promise(resolve => { answerToChat = resolve })
    renderPage()
    await openRun('Alpha')
    fireEvent.click(await screen.findByRole('button', { name: 'pick-1' }, PANEL_READY()))
    await waitFor(() => expect(descriptionBox().value).toBe('Alpha setup description'), PANEL_READY())
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.projectsPage.chat') }))
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.change(descriptionBox(), { target: { value: TYPED } })
    answerToChat({ ok: true, slot: 'task-review-1' })
    expect(await screen.findByText(DISCARD, undefined, DIALOG_OPEN())).toBeInTheDocument()
    await answer(CANCEL)
    expect(descriptionBox().value).toBe(TYPED)
  })
})
