/**
 * InstancesViewport: the pane a switch brings to the front takes the keyboard
 * (#55285), as a relay pane does in the desktop shell. Without it a chord typed
 * right after a switch reached a page no longer on screen (the hidden pane, or
 * the host under the covering viewport), and did nothing until a click.
 *
 * The mocks are copies of InstancesViewport.paneLoad.test.tsx's: a vi.mock
 * factory applies only to the file it is written in.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import InstancesViewport from '../components/InstancesViewport'
import { setActiveId, setWarm } from '../store/instancesSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    listInstances: vi.fn(),
    connectInstance: vi.fn().mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' }),
    disconnectInstance: vi.fn().mockResolvedValue({}),
    refreshInstanceToken: vi.fn().mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' }),
  },
}))
import { api } from '../api/client'

function crew(id: string, port: number) {
  return {
    id,
    name: id,
    ssh_host: `${id}-alias`,
    remote_port: 7777,
    local_port: port,
    ttl: '20h',
    remote_bin: '',
    status: { instance_id: id, state: 'connected', local_port: port, remote_port: 7777 },
  }
}

/** Two warm panes, cd-1 in front; `ready` names the panes whose SPA has announced itself. */
function mount(ready: Record<string, boolean>) {
  const store = createTestStore({
    instances: {
      warm: { 'cd-1': { port: 7778, token: 'tok' }, 'cd-2': { port: 7779, token: 'tok2' } },
      activeId: 'cd-1', mru: ['cd-1', 'cd-2'], unread: {}, ready,
    },
  })
  renderWithProviders(<InstancesViewport />, { store })
  return store
}

const frame = (id: string) => screen.getByTitle(id)

async function announceReady(port: number, extra: Record<string, unknown> = {}) {
  await act(async () => {
    window.dispatchEvent(new MessageEvent('message', { data: { type: 'mc-embedded-ready', v: 1, ...extra }, origin: `http://127.0.0.1:${port}` }))
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), crew('cd-2', 7779)], warm_set_cap: 5 })
  vi.mocked(api.connectInstance).mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' } as never)
  vi.mocked(api.refreshInstanceToken).mockReset().mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' } as never)
})

describe('InstancesViewport gives the pane in front the keyboard (#55285)', () => {
  it('a switch moves the keyboard into the pane now in front', () => {
    const store = mount({ 'cd-1': true, 'cd-2': true })
    expect(document.activeElement).toBe(frame('cd-1'))

    act(() => { store.dispatch(setActiveId('cd-2')) })
    expect(document.activeElement).toBe(frame('cd-2'))
  })

  it('a switch to Local takes the keyboard off the hidden pane', () => {
    const store = mount({ 'cd-1': true })
    act(() => { frame('cd-1').focus() })

    act(() => { store.dispatch(setActiveId(null)) })
    expect(document.activeElement).toBe(document.body)
  })

  it('a pane still loading takes the keyboard once it says it is ready', async () => {
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    // The hidden pane lets go at once; the loading one is not focused yet.
    expect(document.activeElement).toBe(document.body)

    await announceReady(7779)
    expect(document.activeElement).toBe(frame('cd-2'))
  })

  it('a background pane that loads moves no focus', async () => {
    mount({ 'cd-1': true })
    expect(document.activeElement).toBe(frame('cd-1'))

    await announceReady(7779)
    expect(document.activeElement).toBe(frame('cd-1'))
  })

  it('a switch while the window is in the background gives the pane the keyboard once the window is back', () => {
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(false)
    try {
      const store = mount({ 'cd-1': true, 'cd-2': true })
      act(() => { store.dispatch(setActiveId('cd-2')) })
      expect(document.activeElement).toBe(document.body)

      hasFocus.mockReturnValue(true)
      act(() => { window.dispatchEvent(new Event('focus')) })
      expect(document.activeElement).toBe(frame('cd-2'))
    } finally {
      hasFocus.mockRestore()
    }
  })

  it('a pane under a host dialog takes the keyboard only once the dialog closes', async () => {
    const dialog = document.body.appendChild(document.createElement('div'))
    dialog.setAttribute('role', 'dialog')
    const input = dialog.appendChild(document.createElement('input'))
    try {
      const store = mount({ 'cd-1': true })
      act(() => { input.focus() })
      act(() => { store.dispatch(setActiveId('cd-2')) })
      await announceReady(7779)
      expect(document.activeElement).toBe(input)

      await act(async () => { dialog.remove() })
      expect(document.activeElement).toBe(frame('cd-2'))
    } finally {
      dialog.remove()
    }
  })

  it.each(['data-local-pane', 'data-local-overlay-root'])('a layer hidden with the local pane (%s) does not hold the keyboard back', marker => {
    const root = document.body.appendChild(document.createElement('div'))
    root.setAttribute(marker, '')
    root.appendChild(document.createElement('div')).setAttribute('role', 'dialog')
    try {
      const store = mount({ 'cd-1': true, 'cd-2': true })
      act(() => { store.dispatch(setActiveId('cd-2')) })
      expect(document.activeElement).toBe(frame('cd-2'))
    } finally {
      root.remove()
    }
  })

  it('a pane the error panel covers does not take the keyboard', async () => {
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    // Never loaded: there is no page to read, so the panel covers it.
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    expect(await screen.findByText(/Connection error/i)).toBeInTheDocument()
    expect(document.activeElement).toBe(document.body)
  })

  it('a pane that reads offline keeps its page, the keyboard and a tunnel Retry when its tunnel drops', async () => {
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779, { offlineReading: true })
    expect(screen.queryByTestId('instances-viewport-panel-error')).not.toBeInTheDocument()
    expect(document.activeElement).toBe(frame('cd-2'))
    const card = await screen.findByTestId('instances-viewport-kept-pane-tunnel')
    expect(screen.getByTestId('instances-viewport-kept-pane-error')).toHaveTextContent('ssh unreachable')
    expect(card).toHaveTextContent('Reconnect')
  })

  it('a kept pane whose tunnel is disconnected, with no error, still gets the card', async () => {
    const off = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'disconnected', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), off], warm_set_cap: 5 })
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779, { offlineReading: true })
    expect(await screen.findByTestId('instances-viewport-kept-pane-tunnel')).toHaveTextContent('Reconnect')
    expect(screen.queryByTestId('instances-viewport-panel-error')).not.toBeInTheDocument()
  })

  it('the card goes the moment the pane says it is back online', async () => {
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779, { offlineReading: true })
    await screen.findByTestId('instances-viewport-kept-pane-tunnel')
    await act(async () => {
      window.dispatchEvent(new MessageEvent('message', { data: { type: 'mc-pane-online', v: 1, online: true }, origin: 'http://127.0.0.1:7779' }))
    })
    expect(screen.queryByTestId('instances-viewport-kept-pane-tunnel')).not.toBeInTheDocument()
  })

  it('a new outage the hub sees first shows the card again, past the last online report', async () => {
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779, { offlineReading: true })
    await act(async () => {
      window.dispatchEvent(new MessageEvent('message', { data: { type: 'mc-pane-online', v: 1, online: true }, origin: 'http://127.0.0.1:7779' }))
    })
    await act(async () => { await Promise.resolve() })
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    // The pane still says online (its socket has not noticed yet); its report
    // only asks the hub to poll, and the poll now sees the tunnel down.
    await act(async () => {
      window.dispatchEvent(new MessageEvent('message', { data: { type: 'mc-pane-online', v: 1, online: true }, origin: 'http://127.0.0.1:7779' }))
    })
    expect(await screen.findByTestId('instances-viewport-kept-pane-tunnel')).toBeInTheDocument()
  })

  it('an automatic same-port reconnect does not navigate the kept page either', async () => {
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779, { offlineReading: true })
    await screen.findByTestId('instances-viewport-kept-pane-tunnel')
    const before = frame('cd-2').getAttribute('src')
    // The hub's own auto-connect writes a fresh token on the same port.
    act(() => { store.dispatch(setWarm({ id: 'cd-2', conn: { port: 7779, token: 'tok-auto' } })) })
    expect(frame('cd-2').getAttribute('src')).toBe(before)
    expect(store.getState().instances.ready['cd-2']).toBe(true)
  })

  it('a background pane keeps its page across the hub automatic same-port reconnect', async () => {
    // cd-2 loads and announces it reads offline while cd-1 stays in front.
    const store = createTestStore({
      instances: {
        warm: { 'cd-1': { port: 7778, token: 'tok' }, 'cd-2': { port: 7779, token: 'tok2' } },
        activeId: 'cd-1', mru: ['cd-1', 'cd-2'], unread: {}, ready: { 'cd-1': true },
      },
    })
    const { queryClient } = renderWithProviders(<InstancesViewport />, { store })
    await announceReady(7779, { offlineReading: true })
    // Its tunnel drops while it is in the background, and the hub reconnects it.
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    // The hub's next poll reads the tunnel down.
    await act(async () => { await queryClient.refetchQueries({ queryKey: ['instances'] }) })
    await waitFor(() => {
      const data = queryClient.getQueryData<{ instances: { id: string; status?: { state?: string } }[] }>(['instances'])
      expect(data?.instances.find(i => i.id === 'cd-2')?.status?.state).toBe('error')
    })
    const before = frame('cd-2').getAttribute('src')
    act(() => { store.dispatch(setWarm({ id: 'cd-2', conn: { port: 7779, token: 'tok-auto' } })) })
    expect(frame('cd-2').getAttribute('src')).toBe(before)
  })

  it('an auth-recovery mint reaches the kept page even if a render re-arms the hold first', async () => {
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    let mint!: (v: unknown) => void
    vi.mocked(api.refreshInstanceToken).mockReturnValueOnce(new Promise(r => { mint = r }) as never)
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779, { offlineReading: true })
    await screen.findByTestId('instances-viewport-kept-pane-tunnel')
    // The page asks for a fresh credential; a tab switch re-renders before it lands.
    await act(async () => {
      window.dispatchEvent(new MessageEvent('message', { data: { type: 'mc-auth-expired' }, origin: 'http://127.0.0.1:7779', source: (frame('cd-2') as HTMLIFrameElement).contentWindow }))
    })
    expect(api.refreshInstanceToken).toHaveBeenCalled()
    act(() => { store.dispatch(setActiveId('cd-1')) })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await act(async () => { mint({ state: 'connected', local_port: 7779, token: 'tok-auth' }) })
    await waitFor(() => expect(frame('cd-2').getAttribute('src')).toContain('tok-auth'))
  })

  it('Reconnect on the same port re-mints the tunnel without navigating the kept page', async () => {
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    vi.mocked(api.connectInstance).mockResolvedValue({ state: 'connected', local_port: 7779, token: 'tok-new' } as never)
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779, { offlineReading: true })
    const before = frame('cd-2').getAttribute('src')
    const card = await screen.findByTestId('instances-viewport-kept-pane-tunnel')
    await act(async () => { card.querySelector('button')!.click() })
    expect(api.connectInstance).toHaveBeenCalled()
    expect(frame('cd-2').getAttribute('src')).toBe(before)
    // The page never left, so it is still ready: no "Loading pane" over it.
    expect(store.getState().instances.ready['cd-2']).toBe(true)
  })

  it('a pane from an older crew, which does not read offline, still gets the panel', async () => {
    const down = { ...crew('cd-2', 7779), status: { instance_id: 'cd-2', state: 'error', error: 'ssh unreachable', local_port: 7779, remote_port: 7777 } }
    vi.mocked(api.listInstances).mockResolvedValue({ instances: [crew('cd-1', 7778), down], warm_set_cap: 5 })
    const store = mount({ 'cd-1': true })
    act(() => { store.dispatch(setActiveId('cd-2')) })
    await announceReady(7779)
    expect(await screen.findByText(/Connection error/i)).toBeInTheDocument()
    expect(screen.queryByTestId('instances-viewport-kept-pane-tunnel')).not.toBeInTheDocument()
  })
})
