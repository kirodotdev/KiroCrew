/**
 * The page guide of Discover (the `first_run_cards` preview): above both tabs as
 * one visit, a teammate's too, and its first button loses nothing typed in Sources.
 * `useAppsData` is a fixture; Sources is the real one.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Link, Route, Routes, useLocation } from 'react-router-dom'
import { createConnectedTestStore, renderHookWithProviders, renderWithProviders } from './helpers'
import { DURABLE_PREF_KEYS } from '../lib/uiPrefsKeys'
import { PREVIEW_FIRST_RUN_CARDS } from '../utils/previewFlags'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { usePageIntro } from '../hooks/usePageIntro'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import type { AppsData } from '../pages/apps/useAppsData'
import type { RegistryApp } from '../components/appstore/types'

const mocks = vi.hoisted(() => ({
  appsData: vi.fn(),
  viewerOwnerOk: vi.fn(),
  createChatSlot: vi.fn(),
  chatSlots: vi.fn(),
  chatSlotHistory: vi.fn(),
}))
vi.mock('../pages/apps/useAppsData', async importOriginal => {
  const orig = await importOriginal<typeof import('../pages/apps/useAppsData')>()
  return { ...orig, default: mocks.appsData }
})
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
  }),
}))
vi.mock('../rum', () => ({ recordEvent: vi.fn() }))
vi.mock('../components/AppIcon', () => ({ default: () => <div /> }))
vi.mock('../components/RegistryManager', () => ({ default: () => <div /> }))

import DiscoverPage from '../pages/apps/DiscoverPage'

const TITLE = 'New here? What apps are'
const PROMPT = 'Install Research Lab and research a topic'
const CLOSED = 'kirocrew:page-intro-dismissed:discover'
const SCHEDULE = 'kirocrew:page-intro-dismissed:schedule'
const OFF = 'kirocrew:page-intro-dismissed:all'
const PATH = '/workspace/apps/notes'

const board = {
  name: 'board', displayName: 'Board', description: 'Plan work.', version: '1.0.0',
  author: 'Kiro', tags: [], origin: 'builtin', installed: true, enabled: true,
} as unknown as RegistryApp

const guide = () => screen.queryByRole('region', { name: TITLE })
const press = (name: string) => fireEvent.click(within(guide()!).getByRole('button', { name }))
const sources = () => fireEvent.click(screen.getByRole('button', { name: 'Manage app sources' }))
const pathBox = () => screen.getByRole<HTMLInputElement>('textbox', { name: 'App directory path' })
const Where = () => <span data-testid="where">{useLocation().pathname}</span>
/** Whether Schedule would show its guide to a visit that starts now. */
const scheduleShows = () => renderHookWithProviders(() => usePageIntro('schedule')).result.current.shown

function visit() {
  const view = renderWithProviders(<>
    <Routes><Route path="/apps/*" element={<DiscoverPage />} /><Route path="*" element={<Link to="/apps">back</Link>} /></Routes>
    <Link to="/library">away</Link><Where />
  </>, { store: createConnectedTestStore(), route: '/apps' })
  expect(screen.getByRole('tablist')).toBeInTheDocument()
  return view
}

beforeEach(() => {
  vi.clearAllMocks()
  window.history.replaceState(null, '', '/apps')
  localStorage.setItem(PREVIEW_FIRST_RUN_CARDS, '1')
  mocks.appsData.mockReturnValue({
    apps: [], appsLoading: false, appsError: null, registryError: null, loading: false,
    browseApps: [board], featuredSections: [], categories: [], sources: [], registriesUnknown: false,
    registryFetchFailures: [], installedApps: [], updatables: [], announceAppsChanged: vi.fn(),
  } as unknown as AppsData)
  mocks.viewerOwnerOk.mockResolvedValue(true)
  mocks.createChatSlot.mockResolvedValue({ key: 'new-chat', title: 'New chat' })
  mocks.chatSlots.mockResolvedValue([])
  mocks.chatSlotHistory.mockResolvedValue({ messages: [], has_more: false, total: 0 })
})
afterEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  window.history.replaceState(null, '', '/')
})

describe('the page guide of Discover', () => {
  it('is above the tabs, on both of them as one visit', async () => {
    visit()
    const shown = guide()!
    expect(shown).toHaveTextContent('Apps add new things Crew can do, like deep research or a task queue.')
    expect(within(shown).getByRole('button', { name: 'Turn off page guides' })).toBeInTheDocument()
    expect(shown.compareDocumentPosition(screen.getByRole('tablist')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The scrolling element's first child, with the page title's left edge.
    expect(shown.parentElement).toHaveClass('pl-rail-offset-0', 'pr-rail-offset-0')
    expect(shown.parentElement!.previousElementSibling).toBeNull()

    const updates = screen.getByRole('tab', { name: 'Updates' })
    fireEvent.mouseDown(updates)
    fireEvent.mouseUp(updates)
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/apps/-/updates'))
    expect(guide()).toBe(shown)
  })

  it('leaves the page as it is with the preview off', () => {
    localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
    visit()
    expect(guide()).toBeNull()
    expect(screen.getByRole('tablist').closest('.overflow-y-auto')).not.toHaveAttribute('tabindex')
  })

  it('Close this guide: stores the answer of Discover, moves the focus to the content, and stays closed while Schedule keeps its guide', () => {
    const first = visit()
    const content = guide()!.parentElement!.parentElement
    press('Close this guide')
    expect(guide()).toBeNull()
    expect(content).toHaveFocus()
    expect(content).toHaveAttribute('tabindex', '-1')
    expect(localStorage.getItem(CLOSED)).toBe('1')
    expect([localStorage.getItem(SCHEDULE), localStorage.getItem(OFF)]).toEqual([null, null])
    expect(DURABLE_PREF_KEYS).toContain(CLOSED)
    first.unmount()

    visit()
    expect(guide()).toBeNull()
    expect(scheduleShows()).toBe(true)
  })

  it('Turn off page guides: closes the guide of both pages', () => {
    const first = visit()
    expect(scheduleShows()).toBe(true)
    press('Turn off page guides')
    expect(guide()).toBeNull()
    expect(localStorage.getItem(OFF)).toBe('1')
    expect(localStorage.getItem(CLOSED)).toBeNull()
    first.unmount()

    visit()
    expect(guide()).toBeNull()
    expect(scheduleShows()).toBe(false)
  })

  it('shows to a teammate, also one who comes from Schedule, and the teammate can close it', async () => {
    mocks.viewerOwnerOk.mockResolvedValue(false)
    const { queryClient } = visit()
    // What Schedule's visit leaves in the cache once the gateway said "not the owner".
    act(() => { queryClient.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], false) })
    await act(async () => {})
    expect(guide()).toBeInTheDocument()
    press('Close this guide')
    expect(guide()).toBeNull()
    expect(localStorage.getItem(CLOSED)).toBe('1')
  })

  it('Try one in chat opens a new chat with the message in its box, not sent, and the typed install path is there on the way back', async () => {
    const first = visit()
    sources()
    fireEvent.change(pathBox(), { target: { value: PATH } })
    sources()
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'App directory path' })).toBeNull())

    press('Try one in chat')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/chat'))
    // Where the message box takes its text from once the chat is on screen.
    const stored = [localStorage, sessionStorage].flatMap(s => Array.from({ length: s.length }, (_, i) => s.getItem(s.key(i)!)))
    expect(stored.join('\n')).toContain(PROMPT)
    expect([localStorage.getItem(CLOSED), localStorage.getItem(OFF)]).toEqual([null, null])
    first.unmount()

    window.history.replaceState(null, '', '/apps')
    visit()
    expect(guide()).toBeInTheDocument()
    sources()
    expect(pathBox()).toHaveValue(PATH)
  })

  it('Try one in chat is off and says why while the gateway is away, and on again after', async () => {
    const { store } = visit()
    act(() => { store.dispatch(sseDisconnected()) })
    const off = within(guide()!).getByRole('button', { name: 'Try one in chat disabled — gateway offline' })
    const why = 'Gateway offline — reconnect to create sessions'
    expect(off).toBeEnabled()
    expect(off).toHaveAttribute('aria-disabled', 'true')
    expect(off).toHaveAttribute('title', why)
    expect(within(guide()!).getByRole('button', { name: 'Turn off page guides' })).toBeEnabled()
    fireEvent.click(off)
    await act(async () => {})
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: why })

    act(() => { store.dispatch(sseConnected()) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(within(guide()!).getByRole('button', { name: 'Try one in chat' })).not.toHaveAttribute('aria-disabled')
  })

  it.each([
    ['opens the chat when the other tab was opened', '/apps/-/updates', '/chat'],
    ['opens the chat from `/apps/`, the address with a slash at its end,', '/apps/', '/chat'],
    ['leaves the user alone when Library was opened and Discover is still drawn', '/apps/library', '/apps'],
  ])('Try one in chat %s while the chat was made', async (_, browserAt, ends) => {
    let created = (_: { key: string; title: string }) => {}
    mocks.createChatSlot.mockImplementation(() => new Promise(resolve => { created = resolve }))
    const { store } = visit()
    press('Try one in chat')
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    // Where the browser is once the tab, or Library, is pressed.
    window.history.replaceState(null, '', browserAt)
    await act(async () => created({ key: 'new-chat', title: 'New chat' }))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent(ends))
    await act(async () => {})
    expect(screen.getByTestId('where')).toHaveTextContent(ends)
  })

  it.each([
    ['and the guide was closed meanwhile too', true, false],
    ['with the guide still there', false, false],
    ['on a later visit of the page, which that chat does not take away', false, true],
  ])('creates the chat and stays on Discover when Sources was opened meanwhile, %s', async (_, closeGuide, later) => {
    let created = (_: { key: string; title: string }) => {}
    mocks.createChatSlot.mockImplementation(() => new Promise(resolve => { created = resolve }))
    const { store } = visit()
    press('Try one in chat')
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    // The guide first: its focus move closes Sources, as a click outside it does.
    if (closeGuide) press('Close this guide')
    expect(!guide()).toBe(closeGuide)
    if (later) {
      fireEvent.click(screen.getByRole('link', { name: 'away' }))
      fireEvent.click(screen.getByRole('link', { name: 'back' }))
    }
    sources()
    fireEvent.change(pathBox(), { target: { value: PATH } })

    await act(async () => created({ key: 'new-chat', title: 'New chat' }))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    await act(async () => {})
    expect(screen.getByTestId('where')).toHaveTextContent('/apps')
    expect(pathBox()).toHaveValue(PATH)
  })
})
