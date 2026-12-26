/**
 * "Ask the agent" from the permission guide, through the REAL shell on both
 * sides of the desktop app.
 *
 * The guide's window (`/desktop-agent/guide`) is a small window under System
 * Settings and must never load the dashboard: its hard exit (`PermissionGuideHardExit`) hands the
 * prompts staged in this window to the desktop app (`permissionGuideAPI.handoff`),
 * from the tile notice's soft control and from the route boundary's hard one
 * after a crash alike. The main window hears them (`permissionGuideAPI.onHandoff`)
 * once the desktop app let it take them up, and stages them in its chat, after
 * its own leave check, as a pop-out's forwarded "Ask the agent" lands, and
 * answers whether it did: the desktop app closes the guide only on that yes.
 * From then on the hand-off has no deadline: a page that raises its own discard
 * dialog stages them once the person confirms, however long that takes, and a
 * newer hand-off meanwhile answers no and leaves that dialog alone. A page that
 * keeps its work stages nothing and answers no.
 */
import React from 'react'
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { useLocation } from 'react-router-dom'
import { renderWithProviders } from './helpers'
import App from '../App'
import SidePanelLayout, { useSidePanelLeaveGuard } from '../components/SidePanelLayout'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import { consumeChatHandoff } from '../utils/errorReport'

const crash = vi.hoisted(() => ({ on: false }))
const CRASH = 'the guide page threw'
vi.mock('../pages/desktop-agent/PermissionGuidePage', async (importOriginal) => {
  const real = await importOriginal<typeof import('../pages/desktop-agent/PermissionGuidePage')>()
  function MaybeCrashing() {
    if (crash.on) throw new Error(CRASH)
    return <real.default />
  }
  return { ...real, default: MaybeCrashing }
})
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page" /> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
// A page whose own themed discard dialog answers later, as the artifact
// editor's does: it refuses while it asks, and on Discard drops its edit and,
// when `resumes`, finishes the refused exit; the project page's shape does not
// resume. `armed` is the edit it opens with.
const discard = vi.hoisted(() => ({ armed: false, resumes: true, asked: 0 }))
vi.mock('../pages/SchedulePage', async () => {
  const { useRegisterNavigationLeaveGuard } = await import('../components/NavigationLeaveGuard')
  const { useConfirm } = await import('../components/ConfirmDialog')
  function SchedulePage() {
    const { confirm, confirmDialog } = useConfirm()
    const [edit, setEdit] = React.useState(discard.armed ? 'an unsaved edit' : '')
    useRegisterNavigationLeaveGuard(resume => {
      if (!edit) return true
      discard.asked += 1
      void confirm({ title: 'Discard unsaved changes?', confirmLabel: 'Discard changes' }).then(ok => {
        if (!ok) return
        setEdit('')
        if (discard.resumes) resume?.()
      })
      return false
    })
    return (
      <div data-testid="schedule-page">
        {edit && <span data-testid="schedule-edit">{edit}</span>}
        {confirmDialog}
      </div>
    )
  }
  return { default: SchedulePage }
})
// A page with an unsent draft behind the real leave guard, as navLeaveGuard's.
vi.mock('../pages/CapabilitiesPage', () => {
  function DraftPane() {
    const [draft, setDraft] = React.useState('')
    useSidePanelLeaveGuard(() => !draft || confirm('Discard unsaved changes?'))
    return <input aria-label="draft" value={draft} onChange={e => setDraft((e.target as HTMLInputElement).value)} />
  }
  return {
    default: () => (
      <SidePanelLayout title="Customize" tabs={[{ key: 'drafts', label: 'Drafts', icon: null }]} rememberKey="capabilities">
        {() => <DraftPane />}
      </SidePanelLayout>
    ),
  }
})
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {}, subscribeSubagents: () => {}, forceReconnect: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../hooks/useDashboardHealthProbe', () => ({ useDashboardHealthProbe: () => {} }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    approvals: vi.fn().mockResolvedValue([]),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class extends Error { status: number; constructor(s: number, m: string) { super(m); this.status = s } },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation(query => ({
    matches: false, media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})
globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver

const GUIDE = '/desktop-agent/guide?grant=accessibility'
/** Every routed page is a lazy chunk: a test waits for its page before it acts. */
const PAGE_READY = { timeout: 5000 }

/** Far longer than any wait the hand-off ever had: ten minutes. */
const LONG_AFTER_MS = 10 * 60 * 1000

type HeardHandoff = (prompts: unknown) => boolean | Promise<boolean>

function bridge(tile: unknown = null, handedOff = true) {
  const heard: HeardHandoff[] = []
  const api = {
    tile: vi.fn(async () => tile),
    drag: vi.fn(),
    close: vi.fn(),
    handoff: vi.fn(async (_prompts: string[]) => handedOff),
    onHandoff: vi.fn((cb: HeardHandoff) => {
      heard.push(cb)
      return () => { heard.splice(heard.indexOf(cb), 1) }
    }),
  }
  window.permissionGuideAPI = api
  return { api, heard }
}

function RouterProbe() {
  const location = useLocation()
  return <div data-testid="router-location">{`${location.pathname}${location.search}`}</div>
}

function renderWindow(route: string) {
  // The shell reads which window it is from the document's own address.
  window.history.replaceState(null, '', route)
  return renderWithProviders(
    <NavigationLeaveGuardProvider>
      <RouterProbe />
      <App />
    </NavigationLeaveGuardProvider>,
    { route },
  )
}

// Every chunk the two windows mount lazily, loaded once before the first render. A
// cached chunk resolves inside the next findBy; a cold one can land after a test's
// last wait, outside act().
beforeAll(async () => {
  await Promise.all([
    import('../pages/desktop-agent/PermissionGuidePage'),
    import('../pages/ChatPage'),
    import('../pages/SchedulePage'),
    import('../pages/CapabilitiesPage'),
    import('../components/ExternalOpenFailedNotice'),
    import('../selectionActions/SelectionActionLayer'),
    import('../components/remoteCrewsWindow'),
    import('../components/TeamCrewsGroup'),
    import('../components/KiroSignInNotice'),
    import('../components/KasEngineNotice'),
    import('../guide/GuideLayer'),
    import('../linkPreview/LinkPreviewLayer'),
    import('../components/StartupModules'),
    import('../messageActions/MessageActionLayer'),
    import('../linkOpen/LinkOpenLayer'),
  ])
}, 30_000)

/** Whether `answer` has settled, once every queued callback ran. */
async function settled(answer: boolean | Promise<boolean>): Promise<boolean> {
  let done = false
  void Promise.resolve(answer).then(() => { done = true })
  await act(async () => {})
  return done
}

/** Hand `prompts` to the main window's side once it took them up, as the desktop app does. */
function handOff(heard: HeardHandoff[], prompts: unknown): boolean | Promise<boolean> {
  let answer: boolean | Promise<boolean> = false
  act(() => { answer = heard[0](prompts) })
  return answer
}

/** The schedule page on screen with its edit, and the desktop app's listener in place. */
async function scheduleWithEdit(resumes = true) {
  discard.armed = true
  discard.resumes = resumes
  const { heard } = bridge()
  renderWindow('/schedule')
  await screen.findByTestId('schedule-edit', undefined, PAGE_READY)
  await waitFor(() => expect(heard).toHaveLength(1))
  return heard
}

beforeEach(() => {
  crash.on = false
  discard.armed = false
  discard.resumes = true
  discard.asked = 0
  sessionStorage.clear()
  localStorage.clear()
})

afterEach(() => {
  vi.useRealTimers()
  cleanup()
  delete window.permissionGuideAPI
  window.history.replaceState(null, '', '/')
})

describe('Ask the agent in the permission guide\'s window', () => {
  it('hands a failed read\'s prompt to the main window and keeps the guide where it is', async () => {
    const { api, heard } = bridge(null)
    renderWindow(GUIDE)
    fireEvent.click(await screen.findByRole('button', { name: 'Ask the agent' }, PAGE_READY))
    expect(api.handoff).toHaveBeenCalledTimes(1)
    expect(api.handoff).toHaveBeenCalledWith([expect.stringContaining('Could not load the icon to drag')])
    expect(consumeChatHandoff()).toBeNull()
    expect(screen.getByTestId('router-location')).toHaveTextContent(GUIDE)
    expect(screen.getByTestId('permission-guide-error')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-page')).toBeNull()
    expect(heard, 'the guide does not listen for the main window\'s side').toEqual([])
  })

  it('keeps its notice and Retry when the main window did not stage the prompt, and a second click hands off again', async () => {
    const { api } = bridge(null, false)
    renderWindow(GUIDE)
    fireEvent.click(await screen.findByRole('button', { name: 'Ask the agent' }, PAGE_READY))
    await waitFor(() => expect(api.handoff).toHaveBeenCalledTimes(1))
    await act(async () => { await api.handoff.mock.results[0].value })
    expect(screen.getByTestId('permission-guide-error')).toBeInTheDocument()
    expect(screen.getByTestId('permission-guide-retry')).toBeEnabled()
    expect(screen.getByTestId('router-location')).toHaveTextContent(GUIDE)
    fireEvent.click(screen.getByRole('button', { name: 'Ask the agent' }))
    expect(api.handoff).toHaveBeenCalledTimes(2)
    expect(api.handoff).toHaveBeenLastCalledWith([expect.stringContaining('Could not load the icon to drag')])
  })

  it('hands the crash card\'s prompt to the main window too', async () => {
    const { api } = bridge({ name: 'Kiro Crew', icon: '' })
    crash.on = true
    renderWindow(GUIDE)
    const ask = await screen.findByRole('button', { name: 'Ask the agent' }, PAGE_READY)
    expect(screen.getByText(CRASH)).toBeInTheDocument()
    fireEvent.click(ask)
    expect(api.handoff).toHaveBeenCalledTimes(1)
    expect(api.handoff).toHaveBeenCalledWith([expect.stringContaining(CRASH)])
    expect(screen.getByTestId('router-location')).toHaveTextContent(GUIDE)
  })
})

describe('the main window\'s side of the guide\'s hand-off', () => {
  it('stages the prompts in its chat and opens it', async () => {
    const { heard } = bridge()
    renderWindow('/schedule')
    await screen.findByTestId('schedule-page', undefined, PAGE_READY)
    await waitFor(() => expect(heard).toHaveLength(1))
    const answer = handOff(heard, ['Could not load the icon to drag'])
    await act(async () => { expect(await answer, 'the desktop app closes the guide on this answer').toBe(true) })
    await screen.findByTestId('chat-page', undefined, PAGE_READY)
    expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat$/)
    expect(consumeChatHandoff()).toBe('Could not load the icon to drag')
  })

  it('asks the page on screen once, and a yes stages the prompts and answers so', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)
    const { heard } = bridge()
    renderWindow('/capabilities?tab=drafts')
    fireEvent.change(await screen.findByLabelText('draft', undefined, PAGE_READY), { target: { value: 'half-written prompt' } })
    await waitFor(() => expect(heard).toHaveLength(1))
    const answer = handOff(heard, ['Could not load the icon to drag'])
    await act(async () => { expect(await answer).toBe(true) })
    expect(confirmSpy).toHaveBeenCalledTimes(1)
    await screen.findByTestId('chat-page', undefined, PAGE_READY)
    expect(consumeChatHandoff()).toBe('Could not load the icon to drag')
  })

  it('ignores anything that is not a list of prompts', async () => {
    const { heard } = bridge()
    renderWindow('/schedule')
    await screen.findByTestId('schedule-page', undefined, PAGE_READY)
    await waitFor(() => expect(heard).toHaveLength(1))
    const answers: Array<boolean | Promise<boolean>> = []
    for (const payload of [undefined, 'Could not load the icon to drag', [], [''], [1], { 0: 'x', length: 1 }]) answers.push(handOff(heard, payload))
    expect(answers).toEqual(Array(6).fill(false))
    expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/schedule$/)
    expect(consumeChatHandoff()).toBeNull()
  })

  it('asks the page on screen first, and a refusal with no question of its own stages nothing and answers no at once', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const { heard } = bridge()
    renderWindow('/capabilities?tab=drafts')
    const draft = await screen.findByLabelText('draft', undefined, PAGE_READY)
    fireEvent.change(draft, { target: { value: 'half-written prompt' } })
    await waitFor(() => expect(heard).toHaveLength(1))
    const answer = handOff(heard, ['Could not load the icon to drag'])
    expect(confirmSpy).toHaveBeenCalled()
    await act(async () => { expect(await answer, 'the guide stays, with its notice').toBe(false) })
    expect(screen.getByLabelText('draft')).toHaveValue('half-written prompt')
    expect(consumeChatHandoff()).toBeNull()
  })

  it('stages the prompts once the person confirms the page\'s own discard dialog, and only then answers yes', async () => {
    const heard = await scheduleWithEdit()
    const answer = handOff(heard, ['Could not load the icon to drag'])
    expect(discard.asked, 'asked once').toBe(1)
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await act(async () => { expect(await answer).toBe(true) })
    await screen.findByTestId('chat-page', undefined, PAGE_READY)
    expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat$/)
    expect(consumeChatHandoff()).toBe('Could not load the icon to drag')
  })

  it('a discard confirmed long after the hand-off arrived still opens the chat with the prompts', async () => {
    const heard = await scheduleWithEdit()
    // Every clock the hand-off could read, faked from before it arrives, run on
    // ten minutes while the page's dialog is up, and still faked at the Discard,
    // so a deadline read from any of them at the staging would refuse it.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance', 'Date'] })
    const answer = handOff(heard, ['Could not load the icon to drag'])
    await act(async () => {})
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(LONG_AFTER_MS) })
    expect(await settled(answer), 'no answer while the dialog is up, however long').toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }))
    await act(async () => { vi.advanceTimersByTime(0) })
    await act(async () => { expect(await answer, 'the work was discarded for this, so it lands').toBe(true) })
    vi.useRealTimers()
    await screen.findByTestId('chat-page', undefined, PAGE_READY)
    expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat$/)
    expect(consumeChatHandoff()).toBe('Could not load the icon to drag')
  })

  it('a newer hand-off while the page\'s dialog is up answers no and leaves that dialog to the first', async () => {
    const heard = await scheduleWithEdit()
    const older = handOff(heard, ['the first notice'])
    await screen.findByRole('dialog')
    const newer = handOff(heard, ['the second notice'])
    expect(await settled(newer), 'answered at once').toBe(true)
    expect(await newer, 'the guide stays, and the person can click again').toBe(false)
    expect(discard.asked, 'the page is not asked again').toBe(1)
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(await settled(older)).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }))
    await act(async () => { expect(await older).toBe(true) })
    await screen.findByTestId('chat-page', undefined, PAGE_READY)
    expect(consumeChatHandoff()).toBe('the first notice')
    expect(consumeChatHandoff()).toBeNull()
  })

  it('keeps the page when the person cancels its dialog: a no once they answered, and a later click asks again', async () => {
    const heard = await scheduleWithEdit()
    const answer = handOff(heard, ['Could not load the icon to drag'])
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await act(async () => { expect(await answer).toBe(false) })
    expect(screen.getByTestId('schedule-edit')).toHaveTextContent('an unsaved edit')
    expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/schedule$/)
    expect(consumeChatHandoff()).toBeNull()
    const again = handOff(heard, ['Could not load the icon to drag'])
    expect(discard.asked, 'the next click gets the page\'s question again').toBe(2)
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await act(async () => { expect(await again).toBe(true) })
    expect(consumeChatHandoff()).toBe('Could not load the icon to drag')
  })

  it('a page that does not resume after its discard answers no, and the next click stages at once', async () => {
    const heard = await scheduleWithEdit(false)
    const answer = handOff(heard, ['Could not load the icon to drag'])
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await act(async () => { expect(await answer, 'that page has the person repeat the exit').toBe(false) })
    await waitFor(() => expect(screen.queryByTestId('schedule-edit')).toBeNull())
    expect(consumeChatHandoff()).toBeNull()
    const again = handOff(heard, ['Could not load the icon to drag'])
    await act(async () => { expect(await again).toBe(true) })
    await screen.findByTestId('chat-page', undefined, PAGE_READY)
    expect(consumeChatHandoff()).toBe('Could not load the icon to drag')
  })
})
