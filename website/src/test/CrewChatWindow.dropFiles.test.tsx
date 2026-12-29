/**
 * The crew chat window has no upload route (an upload would land on this
 * machine, not the crew's), so a dropped file cannot attach. The window must
 * say so wherever the file lands, composer or transcript, instead of doing
 * nothing, and nothing may reach the peer.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'

const mocks = vi.hoisted(() => ({
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(),
  instancesApprovalState: vi.fn(), uploadFiles: vi.fn(),
}))
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (!(prop in t)) t[prop] = vi.fn().mockResolvedValue(prop === 'slashCommands' ? [] : {})
      return t[prop]
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))

import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import { openCrewWindow, closeCrewWindow, useCrewWindow, writeCrewDraft } from '../pages/chat/crew-window/crewWindowStore'

class FakeEventSource {
  static CLOSED = 2
  readyState = 0
  close = vi.fn()
  addEventListener() {}
}

function Host() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : null
}

const PEER_ROW_WAIT = { timeout: 5000 }
const REFUSED = "Files can't be attached in this window. To share the file, drop it on the crew's own dashboard."

beforeEach(() => {
  vi.stubGlobal('EventSource', FakeEventSource)
  sessionStorage.clear()
  writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
  const slotRow = { key: 'k1', title: 'Build fix', running: false, interrupted: false, turn: 1 }
  const detail = { running: false, messages: [{ role: 'user', content: 'hi', ts: 't1' }] }
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  mocks.crewPeerGet.mockImplementation((_id: string, path: string) =>
    Promise.resolve(path === 'api/chat/slots?crew=all' ? [slotRow] : detail))
  mocks.crewPeerPost.mockResolvedValue({ ok: true })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
})

afterEach(() => {
  act(() => { closeCrewWindow() })
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

function renderWindow() {
  const store = createTestStore({
    instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>,
  )
}

/** An OS file drag, as the browser reports it on drop. */
function fileTransfer(...names: string[]) {
  const files = names.map(name => new File(['px'], name, { type: 'image/png' }))
  return { types: ['Files'], files, items: files.map(file => ({ kind: 'file', type: file.type, getAsFile: () => file })), dropEffect: 'none' }
}

function dropOn(target: Element, dataTransfer: object) {
  fireEvent.dragEnter(target, { dataTransfer })
  fireEvent.dragOver(target, { dataTransfer })
  return fireEvent.drop(target, { dataTransfer })
}

describe('CrewChatWindow file drop', () => {
  it("says a file dropped on the composer cannot attach here and points at the crew's own dashboard", async () => {
    renderWindow()
    const composer = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' }, PEER_ROW_WAIT)
    dropOn(composer, fileTransfer('screenshot.png'))
    expect(screen.getByTestId('crew-window-drop-refused')).toHaveTextContent(REFUSED)
    expect(mocks.uploadFiles).not.toHaveBeenCalled()
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
  })

  it('says the same for several files dropped on the transcript, and the notice can be dismissed', async () => {
    renderWindow()
    const row = await screen.findByText('hi', undefined, PEER_ROW_WAIT)
    dropOn(row, fileTransfer('a.png', 'b.png'))
    expect(screen.getAllByTestId('crew-window-drop-refused')).toHaveLength(1)
    expect(screen.getByTestId('crew-window-drop-refused')).toHaveTextContent(REFUSED)
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByTestId('crew-window-drop-refused')).toBeNull()
    expect(mocks.uploadFiles).not.toHaveBeenCalled()
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
  })

  it('leaves a text drag alone', async () => {
    renderWindow()
    const row = await screen.findByText('hi', undefined, PEER_ROW_WAIT)
    dropOn(row, { types: ['text/plain'], files: [], items: [], getData: () => 'some text', dropEffect: 'none' })
    expect(screen.queryByTestId('crew-window-drop-refused')).toBeNull()
  })
})
