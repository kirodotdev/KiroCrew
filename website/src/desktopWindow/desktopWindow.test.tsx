/**
 * The document a desktop-hosted app window loads.
 *
 * It mounts exactly the module the app's manifest declares for the window the
 * shell opened, and only with the shell's bridge present. Every other case
 * renders nothing and asks the shell to close the window, and an app list or a
 * bundle that fails closes it too: the shell reveals a window only on `ready()`,
 * so no fallback card is ever painted over the user's desktop. An app's SDK
 * navigation never moves the document URL the shell checks every message by.
 * A mounted window runs the dashboard's live socket, so an SDK chat panel in it
 * can send.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { fireEvent, render, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { renderWithProviders } from '../test/helpers'
import { askAppConfirm } from '../lib/appConfirm'
import {
  declaredDesktopWindow,
  desktopWindowBridge,
  desktopWindowTarget,
  type DesktopWindowBridge,
} from './desktopWindowTarget'

const hosted = vi.hoisted(() => ({ props: [] as Record<string, unknown>[] }))
const apps = vi.hoisted(() => ({ rows: [] as unknown[], fail: null as Error | null, reads: 0 }))
const socket = vi.hoisted(() => ({ mounts: 0 }))

const launch = vi.hoisted(() => ({ next: {} as Record<string, unknown>, to: '/chat' }))
/** What the SDK's `openChat` stages before it navigates; this one is never too old to claim. */
const stage = (over: Record<string, unknown>) => {
  (window as { __mc_chat_launch?: unknown }).__mc_chat_launch = { ...over, ts: Infinity }
}

/** Stands in for the app: its entry, a button that runs its SDK `navigate('/chat')`, and a few other navigations. */
function HostedApp({ entry }: { entry: ReactNode }) {
  const navigate = useNavigate()
  const location = useLocation()
  return (
    <div data-testid="hosted-app">
      {entry}
      <button type="button" onClick={() => navigate('/chat')}>go</button>
      <button type="button" aria-label="setting" onClick={() => navigate('/settings/chat?highlight=key%3Ax#part')} />
      <button type="button" aria-label="replace" onClick={() => navigate('/settings/chat', { replace: true })} />
      <button type="button" aria-label="own view" onClick={() => navigate('/embed/chat?crew=a&key=b')} />
      <button type="button" aria-label="open chat" onClick={() => { stage(launch.next); navigate(launch.to) }} />
      <a href="/settings/security/redaction">plain</a>
      <a href="/artifacts/my-page?tab=a#part" target="_blank" rel="noreferrer"><b>blank</b></a>
      <a href="/chat" onClick={e => e.preventDefault()}>handled</a>
      <a href="/api/file" download>download</a>
      <a href="#part">fragment</a>
      <a href="/embed/sessions">embed</a>
      <a href="https://example.com/settings">elsewhere</a>
      <a href={`blob:${window.location.origin}/1`}>blob</a>
      <i data-testid="at" data-at={location.pathname + location.search} />
    </div>
  )
}

vi.mock('../components/AppHost', () => ({
  default: (props: Record<string, unknown>) => {
    hosted.props.push(props)
    return <HostedApp entry={props.entry as ReactNode} />
  },
}))

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => {
    socket.mounts += 1
    return {}
  },
}))

vi.mock('../api/client', async () => {
  const actual = await vi.importActual<typeof import('../api/client')>('../api/client')
  return {
    ...actual,
    api: { ...actual.api, listApps: () => (apps.reads++, apps.fail ? Promise.reject(apps.fail) : Promise.resolve(apps.rows)) },
  }
})

import DesktopWindowRoot, { DesktopWindowPage } from './DesktopWindowRoot'

/** Chain: the page's `useQuery` -> mocked `api.listApps()` settles -> the effect or the mount it drives. */
const APP_LIST_TIMEOUT_MS = 5_000

function bridge(over: Partial<DesktopWindowBridge> = {}): DesktopWindowBridge {
  return {
    level: 1,
    app: 'pets',
    window: 'pet',
    kind: 'overlay',
    ready: vi.fn(),
    close: vi.fn(),
    open: vi.fn(),
    setHitRegions: vi.fn(),
    setFocusable: vi.fn(),
    onShortcut: vi.fn(() => () => {}),
    ...over,
  }
}

const DESKTOP = { windows: [{ id: 'pet', entry: 'desktop/pet.mjs', kind: 'overlay' }] }

function row(over: Record<string, unknown> = {}) {
  return { name: 'pets', version: '1.0.0', enabled: true, manifest: { name: 'pets', desktop: DESKTOP }, ...over }
}

describe('desktopWindowTarget', () => {
  it('reads the app and window from the hosted document path only', () => {
    expect(desktopWindowTarget('/popout/desktop/pets/pet')).toEqual({ app: 'pets', window: 'pet' })
    for (const path of [
      '/popout/desktop/pets',
      '/popout/desktop/pets/pet/extra',
      '/popout/desktop/Pets/pet',
      '/popout/desktop/pets/../x',
      '/popout/desktop/pets/pet.html',
      '/popout/app/pets',
      '/chat',
    ]) {
      expect(desktopWindowTarget(path)).toBeNull()
    }
  })
})

describe('desktopWindowBridge', () => {
  const target = { app: 'pets', window: 'pet' }

  it('accepts the shell bridge describing this window', () => {
    const b = bridge()
    expect(desktopWindowBridge(target, { kirocrewDesktopWindow: b })).toBe(b)
  })

  it('refuses a missing, foreign, partial or level-0 bridge', () => {
    expect(desktopWindowBridge(target, {})).toBeNull()
    expect(desktopWindowBridge(target, { kirocrewDesktopWindow: bridge({ app: 'other' }) })).toBeNull()
    expect(desktopWindowBridge(target, { kirocrewDesktopWindow: bridge({ window: 'panel' }) })).toBeNull()
    expect(desktopWindowBridge(target, { kirocrewDesktopWindow: bridge({ level: 0 }) })).toBeNull()
    const partial = { ...bridge(), ready: undefined }
    expect(desktopWindowBridge(target, { kirocrewDesktopWindow: partial })).toBeNull()
  })
})

describe('declaredDesktopWindow', () => {
  it('finds a declared window by id and nothing else', () => {
    expect(declaredDesktopWindow({ desktop: DESKTOP }, 'pet')).toEqual({ id: 'pet', entry: 'desktop/pet.mjs', kind: 'overlay' })
    expect(declaredDesktopWindow({ desktop: DESKTOP }, 'panel')).toBeNull()
    expect(declaredDesktopWindow({ desktop: { windows: 'x' } }, 'pet')).toBeNull()
    expect(declaredDesktopWindow(null, 'pet')).toBeNull()
  })
})

describe('DesktopWindowPage', () => {
  beforeEach(() => {
    hosted.props = []
    apps.fail = null
    socket.mounts = 0
  })

  it("draws the dashboard's own dialog in a panel, so a question of the SDK is not answered no unseen", async () => {
    apps.rows = [row({ manifest: { name: 'pets', desktop: { windows: [{ ...DESKTOP.windows[0], kind: 'panel' }] } } })]
    const { findByTestId, findByRole } = renderWithProviders(<DesktopWindowPage target={{ app: 'pets', window: 'pet' }} bridge={bridge()} />)
    await findByTestId('hosted-app', {}, { timeout: APP_LIST_TIMEOUT_MS })
    const answer = askAppConfirm({ title: 'Delete it?', confirmLabel: 'Delete chat' })
    fireEvent.click(await findByRole('button', { name: 'Delete chat' }))
    await expect(answer).resolves.toBe(true)
  })

  it.each(['overlay', 'background'])('answers a question no in an %s window, where nobody could', async kind => {
    apps.rows = [row({ manifest: { name: 'pets', desktop: { windows: [{ ...DESKTOP.windows[0], kind }] } } })]
    const { findByTestId, queryByRole } = renderWithProviders(<DesktopWindowPage target={{ app: 'pets', window: 'pet' }} bridge={bridge()} />)
    await findByTestId('hosted-app', {}, { timeout: APP_LIST_TIMEOUT_MS })
    await expect(askAppConfirm({ title: 'Delete it?', confirmLabel: 'Delete chat' })).resolves.toBe(false)
    expect(queryByRole('dialog')).toBeNull()
  })

  it("mounts the declared window's entry and reports a failure as a close", async () => {
    apps.rows = [row()]
    const b = bridge()
    const { findByTestId } = renderWithProviders(<DesktopWindowPage target={{ app: 'pets', window: 'pet' }} bridge={b} />)
    expect((await findByTestId('hosted-app', {}, { timeout: APP_LIST_TIMEOUT_MS })).textContent).toContain('desktop/pet.mjs')
    const props = hosted.props.at(-1)!
    expect((props.app as { name: string }).name).toBe('pets')
    expect(b.close).not.toHaveBeenCalled()
    ;(props.onFailure as (e: unknown) => void)(new Error('boom'))
    expect(b.close).toHaveBeenCalledTimes(1)
    expect(document.body.style.background).toBe('transparent')
    expect(socket.mounts).toBeGreaterThan(0)
  })

  it.each([
    ['a window the app does not declare', [row()], 'panel'],
    ['a disabled app', [row({ enabled: false })], 'pet'],
    ['an app that is not installed', [], 'pet'],
  ])('renders nothing and closes for %s', async (_label, rows, windowId) => {
    apps.rows = rows
    const b = bridge({ window: windowId })
    const { queryByTestId } = renderWithProviders(<DesktopWindowPage target={{ app: 'pets', window: windowId }} bridge={b} />)
    await waitFor(() => expect(b.close).toHaveBeenCalled(), { timeout: APP_LIST_TIMEOUT_MS })
    expect(queryByTestId('hosted-app')).toBeNull()
    expect(hosted.props).toEqual([])
    expect(socket.mounts).toBe(0)
  })

  it('reads the app list again when an app changed, and keeps the window when that read fails', async () => {
    apps.rows = [row()]
    const b = bridge()
    renderWithProviders(<DesktopWindowPage target={{ app: 'pets', window: 'pet' }} bridge={b} />)
    await waitFor(() => expect(hosted.props.length).toBeGreaterThan(0), { timeout: APP_LIST_TIMEOUT_MS })
    const last = () => hosted.props[hosted.props.length - 1].app as { approvedGrants?: unknown }

    apps.rows = [row({ approvedGrants: { events: ['pets:move'] } })]
    window.dispatchEvent(new Event('mc:apps-changed'))
    await waitFor(() => expect(last().approvedGrants).toEqual({ events: ['pets:move'] }), { timeout: APP_LIST_TIMEOUT_MS })

    apps.fail = new Error('gateway restarting')
    const before = apps.reads
    window.dispatchEvent(new Event('mc:apps-changed'))
    await waitFor(() => expect(apps.reads).toBeGreaterThan(before), { timeout: APP_LIST_TIMEOUT_MS })
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(b.close).not.toHaveBeenCalled()

    apps.fail = null
    apps.rows = [row({ enabled: false })]
    window.dispatchEvent(new Event('mc:apps-changed'))
    await waitFor(() => expect(b.close).toHaveBeenCalled(), { timeout: APP_LIST_TIMEOUT_MS })
  })

  it('closes the window when the app list cannot be read', async () => {
    apps.fail = new Error('HTTP 500')
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const b = bridge()
    const { queryByTestId } = renderWithProviders(<DesktopWindowPage target={{ app: 'pets', window: 'pet' }} bridge={b} />)
    await waitFor(() => expect(b.close).toHaveBeenCalledTimes(1), { timeout: APP_LIST_TIMEOUT_MS })
    expect(queryByTestId('hosted-app')).toBeNull()
    expect(String(errorSpy.mock.calls[0]?.[0])).toContain('[DesktopWindow] pets/pet')
    errorSpy.mockRestore()
  })
})

describe('DesktopWindowRoot', () => {
  const PATH = '/popout/desktop/pets/pet'
  let prevPath: string

  beforeEach(() => {
    hosted.props = []
    apps.fail = null
    apps.rows = [row()]
    prevPath = window.location.pathname
    window.history.replaceState(null, '', PATH)
  })

  afterEach(() => {
    window.history.replaceState(null, '', prevPath)
    delete (window as { kirocrewDesktopWindow?: unknown }).kirocrewDesktopWindow
  })

  it('hands a followed link to the shell each time and stays where it was', async () => {
    const openRoute = vi.fn()
    ;(window as { kirocrewDesktopWindow?: unknown }).kirocrewDesktopWindow = bridge({ openRoute })
    const { findByRole, getByTestId } = render(<DesktopWindowRoot target={{ app: 'pets', window: 'pet' }} />)
    const link = await findByRole('button', { name: 'setting' }, { timeout: APP_LIST_TIMEOUT_MS })
    expect(openRoute).not.toHaveBeenCalled()
    for (const times of [1, 2]) {
      fireEvent.click(link)
      await waitFor(() => expect(openRoute).toHaveBeenCalledTimes(times))
      await waitFor(() => expect(getByTestId('at').dataset.at).toBe(PATH))
    }
    expect(openRoute.mock.calls).toEqual([['/settings/chat?highlight=key%3Ax#part'], ['/settings/chat?highlight=key%3Ax#part']])
    expect(window.location.pathname).toBe(PATH)
  })

  /** jsdom cannot follow a link, so what is left alone is stopped after the page's own listener. */
  function keepLinksHere() {
    const prevented: boolean[] = []
    const stop = (e: Event) => { prevented.push(e.defaultPrevented); e.preventDefault() }
    window.addEventListener('click', stop)
    onTestFinished(() => window.removeEventListener('click', stop))
    return prevented
  }

  it('hands over a plain link and a new-tab link, once the page left them alone', async () => {
    const openRoute = vi.fn()
    ;(window as { kirocrewDesktopWindow?: unknown }).kirocrewDesktopWindow = bridge({ openRoute })
    const { findByText, getByText } = render(<DesktopWindowRoot target={{ app: 'pets', window: 'pet' }} />)
    const plain = await findByText('plain', {}, { timeout: APP_LIST_TIMEOUT_MS })
    const prevented = keepLinksHere()
    fireEvent.click(plain)
    fireEvent.click(getByText('blank'))
    expect(openRoute.mock.calls).toEqual([['/settings/security/redaction'], ['/artifacts/my-page?tab=a#part']])
    expect(prevented).toEqual([true, true])
    fireEvent.click(plain, { ctrlKey: true })
    fireEvent.click(plain, { metaKey: true })
    fireEvent.click(plain, { shiftKey: true })
    fireEvent.click(plain, { altKey: true })
    fireEvent.click(plain, { button: 1 })
    for (const name of ['handled', 'download', 'fragment', 'embed', 'elsewhere', 'blob']) fireEvent.click(getByText(name))
    expect(openRoute).toHaveBeenCalledTimes(2)
    expect(prevented.slice(2)).toEqual([false, false, false, false, false, true, false, false, false, false, false])
  })

  it('leaves every link alone under a shell with no openRoute', async () => {
    ;(window as { kirocrewDesktopWindow?: unknown }).kirocrewDesktopWindow = bridge()
    const { findByText } = render(<DesktopWindowRoot target={{ app: 'pets', window: 'pet' }} />)
    const plain = await findByText('plain', {}, { timeout: APP_LIST_TIMEOUT_MS })
    const prevented = keepLinksHere()
    fireEvent.click(plain)
    expect(prevented).toEqual([false])
  })

  it.each([
    ['a message', { message: 'hi' }, '/chat', []],
    ['a message for a chat', { message: 'hi', slotKey: 'chat-1' }, '/chat?sid=chat-1', []],
    ['a new chat', { autoSend: false }, '/chat?new=1', []],
    ['only a chat', { slotKey: 'chat-1' }, '/chat?sid=chat-1', [['/chat?sid=chat-1']]],
  ])('opens the dashboard for a chat launch only when nothing is lost: %s', async (_label, next, to, opened) => {
    launch.next = next
    launch.to = to
    const openRoute = vi.fn()
    ;(window as { kirocrewDesktopWindow?: unknown }).kirocrewDesktopWindow = bridge({ openRoute })
    const { findByRole, getByTestId } = render(<DesktopWindowRoot target={{ app: 'pets', window: 'pet' }} />)
    fireEvent.click(await findByRole('button', { name: 'open chat' }, { timeout: APP_LIST_TIMEOUT_MS }))
    // The launch is claimed by the hand-over's own effect, whichever way it decides.
    await waitFor(() => expect((window as { __mc_chat_launch?: unknown }).__mc_chat_launch).toBeUndefined())
    await waitFor(() => expect(getByTestId('at').dataset.at).toBe(PATH))
    expect(openRoute.mock.calls).toEqual(opened)
  })

  it.each([
    ["the chat panel's own view", 'own view', '/embed/chat?crew=a&key=b'],
    ['a rewrite of the address, which no one followed', 'replace', '/settings/chat'],
  ])('keeps %s in the window', async (_label, name, at) => {
    const openRoute = vi.fn()
    ;(window as { kirocrewDesktopWindow?: unknown }).kirocrewDesktopWindow = bridge({ openRoute })
    const { findByRole, getByTestId } = render(<DesktopWindowRoot target={{ app: 'pets', window: 'pet' }} />)
    fireEvent.click(await findByRole('button', { name }, { timeout: APP_LIST_TIMEOUT_MS }))
    await waitFor(() => expect(getByTestId('at').dataset.at).toBe(at))
    expect(openRoute).not.toHaveBeenCalled()
  })

  it("keeps the document on the window's own path when the app navigates", async () => {
    const b = bridge()
    ;(window as { kirocrewDesktopWindow?: unknown }).kirocrewDesktopWindow = b
    const { findByRole } = render(<DesktopWindowRoot target={{ app: 'pets', window: 'pet' }} />)
    fireEvent.click(await findByRole('button', { name: 'go' }, { timeout: APP_LIST_TIMEOUT_MS }))
    expect(window.location.pathname).toBe(PATH)
    expect(b.close).not.toHaveBeenCalled()
  })
})
