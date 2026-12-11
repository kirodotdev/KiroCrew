// Task Runner workspace shell — matches the other builtin apps (Issue Radar as
// the reference):
//
//   * the page routes through BUILTIN_COMPONENT_REGISTRY rather than a hardcoded
//     <Route> in App.tsx,
//   * the run rail is a real resizable/collapsible column, present in every state,
//   * the page is full-bleed (no dashboard PageHeader, no page gutters),
//   * no loading state spins.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ProjectsPage from '../pages/ProjectsPage'
import { api } from '../api/client'
import { BUILTIN_COMPONENT_REGISTRY, hasBuiltinComponent } from '../apps/builtinRegistry'
import { hasPopoutPage } from '../pages/corePopoutPages'
import {
  COLLAPSED_RAIL_WIDTH, DEFAULT_RAIL_WIDTH, MAX_RAIL_WIDTH, MIN_RAIL_WIDTH,
  RAIL_COLLAPSED_KEY, RAIL_WIDTH_KEY, loadRailCollapsed, loadRailWidth,
} from '../pages/projectsLayout'
import type { ProjectRun } from '../types'

vi.mock('../pages/ProjectDetailPage', () => ({ default: () => <div data-testid="project-detail">Detail</div> }))
vi.mock('../components/AgentSelector', () => ({ default: () => <select data-testid="agent-select" aria-label="agent" /> }))

vi.mock('../api/client', () => ({
  api: {
    taskRunnerStatus: vi.fn().mockResolvedValue({ running: false, available: true, runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    refineStatus: vi.fn().mockResolvedValue({ status: 'idle', text: '', error: '' }),
    cancelTaskRunner: vi.fn().mockResolvedValue({ ok: true }),
    deleteTaskRun: vi.fn().mockResolvedValue({ ok: true }),
    planTask: vi.fn().mockResolvedValue({ ok: true, task_id: 'plan-1' }),
    cancelPlan: vi.fn().mockResolvedValue({ ok: true }),
    executePlan: vi.fn().mockResolvedValue({ ok: true }),
    refineTaskInput: vi.fn().mockResolvedValue({ ok: true }),
    refineCancel: vi.fn().mockResolvedValue({ ok: true }),
    createCron: vi.fn().mockResolvedValue({ ok: true }),
  },
}))

const run: ProjectRun = {
  task_id: 'run-1', name: 'Existing', running: false, status: 'completed',
  tasks: 2, completed: 2, failed: 0, skipped: 0, current_task: 2,
  spec: '', spec_name: '', error: '', tokens_used: 0, replan_count: 0,
  task_details: [], started_at: 0, finished_at: 0,
  work_dir: '', branch_name: '', spec_content: 'spec', lessons_learned: [],
  commits: 0, original_input: '', source: 'text', groups: [],
}

/** The overshoot the resize hook requires before it snaps (its DEFAULT_SLOP). */
const SLOP = 48

function drag(handle: HTMLElement, dx: number, id = 1) {
  fireEvent.pointerDown(handle, { clientX: 0, pointerId: id })
  fireEvent.pointerMove(handle, { clientX: dx, pointerId: id })
  fireEvent.pointerUp(handle, { clientX: dx, pointerId: id })
}

const railHandle = () => screen.getByRole('separator', { name: 'Resize sidebar' })

// Renders the page and waits for its mount load (api.taskRunnerStatus) to land, so the state update
// it causes happens inside the test rather than after it.
async function renderShell() {
  const result = renderWithProviders(<ProjectsPage />)
  await waitFor(() => expect(api.taskRunnerStatus).toHaveBeenCalled())
  return result
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  localStorage.clear()
})

describe('Task Runner as a core page, not a builtin app', () => {
  it('is out of the builtin app registry and still opens in a pop-out window', () => {
    // Task Runner stopped being the built-in app `projects`: App.tsx routes it
    // (through `lazyPage`, which brings its own Suspense and ErrorBoundary), and
    // the pop-out window renders it as a core page.
    expect(hasBuiltinComponent('/projects')).toBe(false)
    expect(BUILTIN_COMPONENT_REGISTRY['/projects']).toBeUndefined()
    expect(hasPopoutPage('/projects')).toBe(true)
  })
})

describe('Task Runner — workspace shell', () => {
  it('is full-bleed: no dashboard PageHeader', async () => {
    // The other builtin app pages own their whole viewport rather than sitting
    // under the generic title/subtitle block.
    await renderShell()
    expect(screen.queryByTestId('page-header')).not.toBeInTheDocument()
  })

  it('still names the app, in the rail instead of a page title', async () => {
    await renderShell()
    expect(screen.getByText('Task Runner')).toBeInTheDocument()
  })

  it('leaves the main landmark to the app shell', async () => {
    // The shell's own <main> already wraps every routed page, so a second one inside it
    // is a nested main landmark (axe landmark-main-is-top-level, landmark-no-duplicate-main).
    const { container } = await renderShell()
    expect(container.querySelector('main')).toBeNull()
  })

  it('shows the rail before any run exists', async () => {
    // The rail appears before any run exists, so the main column does not jump
    // sideways the moment the first run lands.
    renderWithProviders(<ProjectsPage />)
    expect(await screen.findByText('No runs yet')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /New Task/ })).toBeInTheDocument()
  })

  it('exposes the rail edge as an accessible vertical separator', async () => {
    await renderShell()
    const handle = railHandle()
    expect(handle.getAttribute('aria-orientation')).toBe('vertical')
  })
})

describe('Task Runner — rail resize and collapse', () => {
  it('widens the rail on drag and persists the new width', async () => {
    await renderShell()
    drag(railHandle(), 60)
    expect(loadRailWidth()).toBe(DEFAULT_RAIL_WIDTH + 60)
  })

  it('clamps the rail to its maximum', async () => {
    await renderShell()
    drag(railHandle(), 5000)
    expect(loadRailWidth()).toBe(MAX_RAIL_WIDTH)
  })

  it('collapses to the icon strip when dragged well past the minimum', async () => {
    renderWithProviders(<ProjectsPage />)
    // Past the minimum AND past the slop, so the snap fires rather than the
    // width just stopping at MIN_RAIL_WIDTH.
    drag(railHandle(), -(DEFAULT_RAIL_WIDTH - MIN_RAIL_WIDTH) - SLOP - 1)
    expect(loadRailCollapsed()).toBe(true)
    expect(await screen.findByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
  })

  it('does not collapse when the drag merely reaches the minimum', async () => {
    await renderShell()
    drag(railHandle(), -(DEFAULT_RAIL_WIDTH - MIN_RAIL_WIDTH))
    expect(loadRailCollapsed()).toBe(false)
    expect(loadRailWidth()).toBe(MIN_RAIL_WIDTH)
  })

  it('restores a collapsed rail from localStorage, at the stored open width', async () => {
    localStorage.setItem(RAIL_COLLAPSED_KEY, '1')
    localStorage.setItem(RAIL_WIDTH_KEY, '400')
    renderWithProviders(<ProjectsPage />)
    const expand = await screen.findByRole('button', { name: 'Expand sidebar' })
    // Collapsed: the strip is showing, and the run list is not.
    expect(screen.queryByRole('button', { name: /New Task/ })).not.toBeInTheDocument()
    fireEvent.click(expand)
    // Reopening returns the width the user had chosen, not the default.
    expect(loadRailWidth()).toBe(400)
    expect(await screen.findByRole('button', { name: /New Task/ })).toBeInTheDocument()
  })

  it('keeps the collapsed strip narrow', async () => {
    localStorage.setItem(RAIL_COLLAPSED_KEY, '1')
    await renderShell()
    const strip = screen.getByRole('button', { name: 'Expand sidebar' }).closest('aside')
    expect(strip).toHaveStyle({ width: `${COLLAPSED_RAIL_WIDTH}px` })
  })
})

describe('Task Runner — rail is keyboard operable', () => {
  it('exposes the handle as a focusable splitter reporting its position', async () => {
    await renderShell()
    const handle = railHandle()
    expect(handle).toHaveAttribute('tabindex', '0')
    expect(handle).toHaveAttribute('aria-valuenow', String(DEFAULT_RAIL_WIDTH))
    expect(handle).toHaveAttribute('aria-valuemin', String(MIN_RAIL_WIDTH))
    expect(handle).toHaveAttribute('aria-valuemax', String(MAX_RAIL_WIDTH))
  })

  it('resizes on arrow keys, with a coarser Shift step', async () => {
    await renderShell()
    fireEvent.keyDown(railHandle(), { key: 'ArrowRight' })
    expect(loadRailWidth()).toBe(DEFAULT_RAIL_WIDTH + 16)
    fireEvent.keyDown(railHandle(), { key: 'ArrowRight', shiftKey: true })
    expect(loadRailWidth()).toBe(DEFAULT_RAIL_WIDTH + 16 + 64)
    fireEvent.keyDown(railHandle(), { key: 'ArrowLeft' })
    expect(loadRailWidth()).toBe(DEFAULT_RAIL_WIDTH + 64)
  })

  it('leaves vertical arrows alone so the columns either side still scroll', async () => {
    await renderShell()
    const before = loadRailWidth()
    fireEvent.keyDown(railHandle(), { key: 'ArrowDown' })
    fireEvent.keyDown(railHandle(), { key: 'ArrowUp' })
    expect(loadRailWidth()).toBe(before)
  })

  it('collapses on a left step past the minimum, and reopens on a right step', async () => {
    renderWithProviders(<ProjectsPage />)
    // Walk in to the minimum, then one more step tips it over.
    for (let i = 0; i < 20; i++) fireEvent.keyDown(railHandle(), { key: 'ArrowLeft', shiftKey: true })
    expect(loadRailCollapsed()).toBe(true)
    expect(await screen.findByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
    // A collapsed rail must be reachable from the keyboard without the mouse.
    fireEvent.keyDown(railHandle(), { key: 'ArrowRight' })
    expect(loadRailCollapsed()).toBe(false)
    expect(await screen.findByRole('button', { name: /New Task/ })).toBeInTheDocument()
  })

  it('gives the collapsed strip a visible focus ring', async () => {
    localStorage.setItem(RAIL_COLLAPSED_KEY, '1')
    await renderShell()
    // It is the only keyboard route back to the expanded rail, so a Tab user
    // must be able to see it take focus.
    const expand = screen.getByRole('button', { name: 'Expand sidebar' })
    expect(expand.className).toContain('focus-ring')
    expect(expand.className).not.toContain('outline-hidden')
  })
})

describe('Task Runner — loading states do not spin', () => {  it('renders the planning banner without a rotating spinner', async () => {
    const { api: mockApi } = await import('../api/client')
    // Park planTask so the banner stays mounted while we inspect it.
    vi.mocked(mockApi.planTask).mockImplementation(() => new Promise(() => {}))
    const { container } = renderWithProviders(<ProjectsPage />)
    fireEvent.change(screen.getByPlaceholderText('Describe your task...'), {
      target: { value: 'ship the thing' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Plan/ }))
    expect(await screen.findByText(/Generating execution plan/)).toBeInTheDocument()
    expect(container.querySelector('.animate-spin')).toBeNull()
  })

  it('shows the refining state without a pulsing label', async () => {
    const { api: mockApi } = await import('../api/client')
    vi.mocked(mockApi.refineStatus).mockResolvedValue({ status: 'running', text: '', error: '' })
    const { container } = renderWithProviders(<ProjectsPage />)
    expect(await screen.findByText(/Refining/)).toBeInTheDocument()
    expect(container.querySelector('.animate-spin')).toBeNull()
    expect(container.querySelector('.animate-pulse')).toBeNull()
    // The motion moved into a shimmer placeholder instead.
    expect(container.querySelector('.skeleton')).not.toBeNull()
  })
})

describe('Task Runner — run rail contents', () => {
  it('lists runs and opens one in the main column', async () => {
    const { api: mockApi } = await import('../api/client')
    vi.mocked(mockApi.taskRunnerStatus).mockResolvedValue({ running: false, available: true, runs: [run] })
    renderWithProviders(<ProjectsPage />)
    fireEvent.click(await screen.findByRole('button', { name: /Open project Existing/ }))
    expect(await screen.findByTestId('project-detail')).toBeInTheDocument()
    // The rail survives opening a run — it is a column, not a drawer.
    expect(railHandle()).toBeInTheDocument()
  })
})
