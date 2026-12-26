/**
 * In an embedded pane, a session menu left open as the pane goes offline
 * closes, and it does not open again until the pane is back: its rows (New
 * chat, Rename, sign-in) write to the gateway.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    mcpActive: vi.fn().mockResolvedValue([]),
    mcpServers: vi.fn().mockResolvedValue([]),
    kirocrewConfig: vi.fn().mockResolvedValue({}),
    channelTargets: vi.fn().mockResolvedValue([]),
    slackChannels: vi.fn().mockResolvedValue([]),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))
vi.mock('../chat-core/transport/sendTurn', () => ({ sendTurn: vi.fn() }))

import { ChatHeaderMenu } from '../pages/chat/ChatHeaderMenu'
import type { RootState } from '../store'

describe('ChatHeaderMenu offline', () => {
  it('closes on the drop, refuses to reopen offline and opens again online', async () => {
    const store = createTestStore({
      dashboard: {
        status: {}, connected: true, slots: [{ key: 'chat-1-100' }], approvalMode: 'normal',
        channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
        sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      } as unknown as RootState['dashboard'],
    })
    const newChat = vi.fn()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}><Provider store={store}><ThemeProvider><MemoryRouter>
        <ChatHeaderMenu activeSlot="chat-1-100" agent="default" triggerLabel="My chat"
          newSessionHere={{ label: 'New chat', onSelect: newChat }} />
      </MemoryRouter></ThemeProvider></Provider></QueryClientProvider>,
    )
    act(() => { store.dispatch(sseConnected()) })
    const trigger = screen.getByTestId('session-title-menu')
    fireEvent.keyDown(trigger, { key: 'Enter' })
    expect(await screen.findByText('New chat')).toBeInTheDocument()

    act(() => { store.dispatch(sseDisconnected()) })
    await waitFor(() => expect(screen.queryByText('New chat')).toBeNull())
    fireEvent.keyDown(trigger, { key: 'Enter' })
    fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' })
    expect(screen.queryByText('New chat')).toBeNull()
    expect(newChat).not.toHaveBeenCalled()

    act(() => { store.dispatch(sseConnected()) })
    fireEvent.keyDown(trigger, { key: 'Enter' })
    expect(await screen.findByText('New chat')).toBeInTheDocument()
  })
})
