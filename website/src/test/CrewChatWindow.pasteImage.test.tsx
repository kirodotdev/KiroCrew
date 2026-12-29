/**
 * The crew chat window has no upload route (an upload would land on this
 * machine, not the crew's), so a pasted image cannot attach. The composer must
 * say so instead of doing nothing, and nothing may reach the peer.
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

describe('CrewChatWindow image paste', () => {
  it("says a pasted image cannot attach here and points at the crew's own dashboard", async () => {
    renderWindow()
    const composer = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' }, PEER_ROW_WAIT)
    const file = new File(['px'], 'screenshot.png', { type: 'image/png' })
    fireEvent.paste(composer, {
      clipboardData: {
        types: ['Files'],
        items: [{ kind: 'file', type: 'image/png', getAsFile: () => file }],
        getData: () => '',
      },
    })
    expect(screen.getByTestId('paste-files-refused')).toHaveTextContent("Files can't be attached in this window. To share the file, paste it on the crew's own dashboard.")
    expect(mocks.uploadFiles).not.toHaveBeenCalled()
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
  })
})
