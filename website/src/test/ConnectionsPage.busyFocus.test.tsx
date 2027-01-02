// Keyboard-focus retention for the Connections buttons that run something. A native `disabled` takes a control out
// of the tab order, so a real browser drops the focus of the keyboard user who
// just pressed it; jsdom keeps focus on a disabled button, so the tab-order half
// is pinned on the ATTRIBUTE (aria-disabled, not disabled) the way the Test
// button's coverage does. The buttons split two ways:
//
//   - Disconnect (in the panel) and the return-address relay stay mounted while
//     they run, so they stay focusable in place and refuse a second press.
//   - Connect UNMOUNTS when its sign-in starts, so focus is handed to the Cancel
//     that takes its place.
//
// The api mock and the beforeEach are copied from ConnectionsPage.coverage.test.tsx,
// whose header explains the seams.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, waitFor, within, act } from '@testing-library/react'

const mcpServers = vi.fn()
const mcpProbe = vi.fn()
const mcpApply = vi.fn()
const mcpCustomAdd = vi.fn()
const mcpCustomGet = vi.fn()
const mcpCustomUpdate = vi.fn()
const mcpOAuthRelay = vi.fn()
const connectionsMint = vi.fn()
const connectionsMintState = vi.fn()
const connectionsPremint = vi.fn()
const connectionsStatus = vi.fn()
const connectionsCancel = vi.fn()
const connectionsDisconnect = vi.fn()
const connectionsTest = vi.fn()

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
  api: {
    mcpServers: (...a: unknown[]) => mcpServers(...a),
    mcpProbe: (...a: unknown[]) => mcpProbe(...a),
    mcpApply: (...a: unknown[]) => mcpApply(...a),
    mcpCustomAdd: (...a: unknown[]) => mcpCustomAdd(...a),
    mcpCustomGet: (...a: unknown[]) => mcpCustomGet(...a),
    mcpCustomUpdate: (...a: unknown[]) => mcpCustomUpdate(...a),
    mcpOAuthRelay: (...a: unknown[]) => mcpOAuthRelay(...a),
    connectionsMint: (...a: unknown[]) => connectionsMint(...a),
    connectionsMintState: (...a: unknown[]) => connectionsMintState(...a),
    connectionsPremint: (...a: unknown[]) => connectionsPremint(...a),
    connectionsStatus: (...a: unknown[]) => connectionsStatus(...a),
    connectionsCancel: (...a: unknown[]) => connectionsCancel(...a),
    connectionsDisconnect: (...a: unknown[]) => connectionsDisconnect(...a),
    connectionsTest: (...a: unknown[]) => connectionsTest(...a),
    connectionsAppManifests: () => Promise.resolve({ schema_version: 1, apps: {} }),
    connectionsOAuthClients: () => Promise.resolve({ clients: [] }),
  },
}))

import { banner, server, mount, card, deferred, dialog, openPanel, openRelay } from './ConnectionsPage.coverageTestUtils'

const connected = [server({ accountLabel: 'ada@example.com' })]
// A sign-in a chat opened: the card waits, with an address to finish it at.
const waiting = [server({ status: 'unknown' })]
const waitingChat = { chat: { messages: [banner('notion', { oauth_url: 'https://mcp.notion.com/authorize' })] } }

beforeEach(() => {
  mcpServers.mockReset().mockResolvedValue([])
  mcpProbe.mockReset().mockResolvedValue([])
  mcpApply.mockReset().mockResolvedValue({ ok: true })
  mcpCustomAdd.mockReset().mockResolvedValue({ ok: true, added: [], enabled: true })
  mcpCustomGet.mockReset().mockResolvedValue({
    name: 'notion',
    spec: { url: 'https://old.example/mcp', scopes: ['read'], clientId: 'client-1' },
    enabled: true,
  })
  mcpCustomUpdate.mockReset().mockResolvedValue({ ok: true, name: 'notion' })
  mcpOAuthRelay.mockReset().mockResolvedValue({ ok: true })
  connectionsMint.mockReset().mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 'tok1' })
  connectionsMintState.mockReset().mockResolvedValue({ slug: 'notion', state: 'minting', token: 'tok1' })
  connectionsPremint.mockReset().mockResolvedValue({ ok: true, preminting: ['notion'] })
  connectionsStatus.mockReset().mockResolvedValue({ schema_version: 1, connections: [] })
  connectionsCancel.mockReset().mockResolvedValue({ ok: true, slug: 'notion', dropped: true })
  connectionsDisconnect.mockReset().mockResolvedValue({
    ok: true, grantRemoved: true, grantSurviving: [], entryRemoved: true, grantSharedWith: [],
  })
  connectionsTest.mockReset().mockResolvedValue({
    schema_version: 1, slug: 'notion', verdict: 'usable', code: 'tools_available', toolCount: 2,
  })
})

describe('Connections buttons keep keyboard focus while busy', () => {
  it('keeps Disconnect in place while it runs, and refuses a second press', async () => {
    const pending = deferred<unknown>()
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockReturnValue(pending.promise)
    mount()

    const disconnect = within(await openPanel('notion')).getByRole('button', { name: 'Disconnect' })
    disconnect.focus()
    fireEvent.click(disconnect)
    fireEvent.click(within(await dialog()).getByRole('button', { name: 'Disconnect' }))

    // aria-disabled, not disabled, so the button keeps its place in the tab
    // order; jsdom does not drop focus from a disabled button, so the tab-order
    // half is pinned on the attribute itself.
    await waitFor(() => expect(disconnect).toHaveAttribute('aria-disabled', 'true'))
    expect(disconnect).not.toBeDisabled()
    expect(disconnect).toHaveAttribute('aria-busy', 'true')
    // The confirm hands focus back to the button that opened it.
    await waitFor(() => expect(disconnect).toHaveFocus())

    fireEvent.click(disconnect)
    expect(connectionsDisconnect).toHaveBeenCalledTimes(1)

    await act(async () => { pending.resolve({ ok: true, grantRemoved: true, grantSurviving: [], entryRemoved: true, grantSharedWith: [] }) })
  })

  it('keeps focus on the pressed Finish while the relay runs, and keeps the address field focusable', async () => {
    const pending = deferred<unknown>()
    mcpServers.mockResolvedValue(waiting)
    mcpOAuthRelay.mockReturnValue(pending.promise)
    mount(waitingChat)

    const input = await openRelay('notion')
    fireEvent.change(input, { target: { value: 'http://127.0.0.1:4321/?code=one-time' } })
    const finish = within(card('notion')).getByRole('button', { name: 'Finish' })
    finish.focus()
    fireEvent.click(finish)

    await waitFor(() => expect(mcpOAuthRelay).toHaveBeenCalledTimes(1))
    expect(finish).not.toBeDisabled()
    expect(finish).toHaveAttribute('aria-disabled', 'true')
    expect(finish).toHaveAttribute('aria-busy', 'true')
    expect(finish).toHaveFocus()
    // The address field stays focusable (readOnly, not disabled) so a keyboard
    // user who submitted it is not dropped either.
    expect(input).not.toBeDisabled()
    expect(input).toHaveAttribute('readonly')

    // A second submit while relaying is refused.
    fireEvent.click(finish)
    expect(mcpOAuthRelay).toHaveBeenCalledTimes(1)

    await act(async () => { pending.resolve({ ok: true }) })
  })

  /** Press Connect the way a keyboard does. A real browser drops focus to the page
   *  when the pressed button unmounts, and so does jsdom. */
  async function press() {
    const connect = await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect Notion' }))
    connect.focus()
    fireEvent.click(connect)
  }

  it('hands focus to Cancel when Connect gives way to the sign-in', async () => {
    mount()
    await press()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    await waitFor(() => expect(within(card('notion')).getByRole('button', { name: 'Cancel' })).toHaveFocus())
  })

  it('leaves focus alone when the user has already moved on', async () => {
    const mint = deferred<unknown>()
    connectionsMint.mockReturnValue(mint.promise)
    const { getByRole } = mount()
    await press()
    await waitFor(() => expect(connectionsMint).toHaveBeenCalled())
    const search = getByRole('textbox', { name: 'Search connections' })
    search.focus()

    await act(async () => { mint.resolve({ ok: true, slug: 'notion', state: 'minting', token: 'tok1' }) })
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    expect(search).toHaveFocus()
  })
})
