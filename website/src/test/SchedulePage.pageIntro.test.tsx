import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useLocation } from 'react-router-dom'
import { createConnectedTestStore, createTestStore, renderWithProviders } from './helpers'
import { sseDisconnected } from '../store/dashboardSlice'
import SchedulePage from '../pages/SchedulePage'
import { api } from '../api/client'
import { DURABLE_PREF_KEYS } from '../lib/uiPrefsKeys'
import { PREVIEW_FIRST_RUN_CARDS, PREVIEW_FLAG_EVENT } from '../utils/previewFlags'

vi.mock('../api/client', () => ({
  api: {
    viewerOwnerOk: vi.fn(),
    createChatSlot: vi.fn(),
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotHistory: vi.fn().mockResolvedValue({ messages: [], has_more: false, total: 0 }),
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    models: vi.fn().mockResolvedValue([]),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))
const desktop = vi.hoisted(() => ({ app: false, closeAction: 'background', closeActionSupported: false }))
vi.mock('../hooks/useCloseAction', () => ({ useCloseAction: () => desktop }))
vi.mock('../lib/electron', async original => ({ ...(await original<object>()), get isElectron() { return desktop.app } }))
const frame = vi.hoisted(() => ({ embedded: false }))
vi.mock('../lib/embedded', async original => ({ ...(await original<object>()), isEmbeddedPane: () => frame.embedded }))

const TITLE ='New here? What a schedule is'
const PROMPT = 'Every weekday at 8:45, brief me on my open pull requests'
const CLOSED = 'kirocrew:page-intro-dismissed:schedule'
const OFF = 'kirocrew:page-intro-dismissed:all'
const mocked = vi.mocked(api)

const guide = () => screen.queryByRole('region', { name: TITLE })
const press = (name: string) => fireEvent.click(within(guide()!).getByRole('button', { name }))
const Where = () => <span data-testid="where">{useLocation().pathname}</span>

function visit(store = createConnectedTestStore()) {
  const view = renderWithProviders(<><SchedulePage /><Where /></>, { store, route: '/schedule' })
  // Drawn at once: the page waits for nothing.
  expect(screen.getByTestId('page-title')).toBeInTheDocument()
  return { ...view, store, notice: () => store.getState().chat.agentSwitchNotice }
}

beforeEach(() => {
  vi.clearAllMocks()
  window.history.replaceState(null, '', '/schedule')
  localStorage.setItem(PREVIEW_FIRST_RUN_CARDS, '1')
  Object.assign(desktop, { app: false, closeAction: 'background', closeActionSupported: false })
  frame.embedded = false
  mocked.createChatSlot.mockReset()
  mocked.crons.mockResolvedValue({ jobs: [] } as never)
  mocked.viewerOwnerOk.mockResolvedValue(true)
})
afterEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
  window.history.replaceState(null, '', '/')
})

describe('the page guide of Schedule', () => {
  it('leaves the page as it is, and asks nothing, with the preview off', async () => {
    localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
    visit()
    await act(async () => {})
    expect(guide()).toBeNull()
    expect(mocked.viewerOwnerOk).not.toHaveBeenCalled()
  })

  it('is not in an embedded pane', async () => {
    frame.embedded = true
    visit()
    await act(async () => {})
    expect(guide()).toBeNull()
  })

  it('goes when the preview is switched off, and stays away for the visit when it is on again', async () => {
    visit()
    await act(async () => {})
    const flip = (on: boolean) => act(() => { window.dispatchEvent(new CustomEvent(PREVIEW_FLAG_EVENT, { detail: { key: PREVIEW_FIRST_RUN_CARDS, on } })) })
    expect(guide()).toBeInTheDocument()
    flip(false)
    expect(guide()).toBeNull()
    flip(true)
    expect(guide()).toBeNull()
  })

  it('is drawn together with the page, above its content, with jobs too', async () => {
    mocked.crons.mockResolvedValue({ jobs: [{ id: 'a', name: 'Morning digest', schedule: 'every 1d', message: 'x', enabled: true }] } as never)
    visit()
    expect(guide()).toHaveTextContent('A schedule runs a task on a timer and reports back, even when this window is closed. Example: a brief on your pull requests every weekday at 8:45.')
    const job = await screen.findByText('Morning digest')
    expect(guide()!.compareDocumentPosition(job) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it.each([
    ['quits it', 'quit', true, ' while Crew is running. Example:'],
    ['is not known yet', 'background', false, ' while Crew is running. Example:'],
    ['keeps it running', 'background', true, ', even when this window is closed. Example:'],
  ])('in the desktop app, where the close button %s, says when schedules run', async (_, closeAction, closeActionSupported, text) => {
    Object.assign(desktop, { app: true, closeAction, closeActionSupported })
    visit()
    await act(async () => {})
    expect(guide()).toHaveTextContent(`A schedule runs a task on a timer and reports back${text}`)
  })

  it.each([
    ['Close this guide', CLOSED, OFF],
    ['Turn off page guides', OFF, CLOSED],
  ])('%s: stores the answer, moves the focus to the content, and stays closed', async (button, key, other) => {
    const first = visit()
    await act(async () => {})
    const content = guide()!.parentElement!.parentElement
    press(button)
    expect(guide()).toBeNull()
    expect(content).toHaveFocus()
    // jsdom keeps the focus on an element that lost its tabindex; a browser does not.
    expect(content).toHaveAttribute('tabindex', '-1')
    expect(localStorage.getItem(key)).toBe('1')
    expect(localStorage.getItem(other)).toBeNull()
    expect(DURABLE_PREF_KEYS).toContain(key)
    expect(first.notice()).toBeNull()
    first.unmount()

    visit()
    await act(async () => {})
    expect(guide()).toBeNull()
  })

  it('counts a stored value it cannot read as not closed, and stores the next answer in its place', async () => {
    localStorage.setItem(CLOSED, '{broken')
    const { notice } = visit()
    await act(async () => {})
    expect(notice()).toBeNull()
    press('Close this guide')
    expect(localStorage.getItem(CLOSED)).toBe('1')
  })

  it('goes for this visit, says so, and is back at the next when the browser refuses to save', async () => {
    const first = visit()
    await act(async () => {})
    const refused = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage is off') })
    press('Close this guide')
    refused.mockRestore()
    expect(guide()).toBeNull()
    expect(first.notice()).toMatchObject({ message: "Couldn't save your choice. Close the page guide again on your next visit.", error: true })
    first.unmount()

    visit()
    await act(async () => {})
    expect(guide()).toBeInTheDocument()
  })

  it('goes, without a notice, once the gateway says the viewer is a teammate', async () => {
    let say = (_: boolean) => {}
    mocked.viewerOwnerOk.mockImplementation(() => new Promise(resolve => { say = resolve }))
    const { notice } = visit()
    await waitFor(() => expect(mocked.viewerOwnerOk).toHaveBeenCalled())
    expect(guide()).toBeInTheDocument()
    await act(async () => say(false))
    await waitFor(() => expect(guide()).toBeNull())
    expect(notice()).toBeNull()
  })

  it('Set one up in chat opens a new chat with the message in its box, not sent, and answers nothing', async () => {
    mocked.createChatSlot.mockResolvedValue({ key: 'new-chat', title: 'New chat' } as never)
    visit()
    press('Set one up in chat')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/chat'))
    // Where the message box takes its text from once the chat is on screen.
    const stored = [localStorage, sessionStorage].flatMap(s => Array.from({ length: s.length }, (_, i) => s.getItem(s.key(i)!)))
    expect(stored.join('\n')).toContain(PROMPT)
    expect([localStorage.getItem(CLOSED), localStorage.getItem(OFF)]).toEqual([null, null])
    expect(guide()).toBeInTheDocument()
  })

  it('Set one up in chat is off and says why while the gateway is away', async () => {
    const { store, notice } = visit(createTestStore())
    press('Set one up in chat')
    expect(notice()).toEqual({ message: 'Connecting to the gateway…' })

    act(() => { store.dispatch(sseDisconnected()) })
    expect(notice()).toBeNull()
    const off = within(guide()!).getByRole('button', { name: 'Set one up in chat disabled — gateway offline' })
    expect(off).toHaveAttribute('aria-disabled', 'true')
    expect(within(guide()!).getByRole('button', { name: 'Close this guide' })).toBeEnabled()
    fireEvent.click(off)
    await act(async () => {})
    expect(notice()).toEqual({ message: 'Gateway offline — reconnect to create sessions' })
    expect(mocked.createChatSlot).not.toHaveBeenCalled()
  })

  it('stays on Schedule and says so when the chat cannot be created', async () => {
    mocked.createChatSlot.mockRejectedValue(new Error('no room'))
    const { notice } = visit()
    press('Set one up in chat')
    await waitFor(() => expect(notice()).toMatchObject({ message: 'no room', error: true }))
    expect(screen.getByTestId('where')).toHaveTextContent('/schedule')
    expect(guide()).toBeInTheDocument()
  })
})
