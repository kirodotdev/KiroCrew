/**
 * The header menu is always mounted, but the loaded-tools set is drawn only in
 * its MCP submenu. A closed menu must not subscribe to the transcript: every
 * streamed chunk replaces the message list, and the scan parses each tool output.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    mcpActive: vi.fn().mockResolvedValue([{ name: 'github', enabled: true }]),
    mcpServers: vi.fn().mockResolvedValue([{ name: 'github', tools: ['search_issues'], disabledTools: [] }]),
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: { tool_search: true } }),
    channelTargets: vi.fn().mockResolvedValue([]),
    slackChannels: vi.fn().mockResolvedValue([]),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))
vi.mock('../chat-core/transport/sendTurn', () => ({ sendTurn: vi.fn() }))
const scans = vi.hoisted(() => ({ messages: 0, nonEmpty: 0 }))
vi.mock('../lib/mcpLoadedTools', async orig => {
  const actual = await orig<typeof import('../lib/mcpLoadedTools')>()
  return {
    ...actual,
    deriveLoadedMcpTools: (m: Parameters<typeof actual.deriveLoadedMcpTools>[0]) => {
      scans.messages += m.length
      if (m.length > 0) scans.nonEmpty++
      return actual.deriveLoadedMcpTools(m)
    },
  }
})

import { ChatHeaderMenu } from '../pages/chat/ChatHeaderMenu'
import { replaceMessages, updateStreamingMessage } from '../store/chatSlice'
import type { RootState } from '../store'

const toolRow = (i: number, tool: string, server: string) => ({
  role: 'tool', content: `tool ${i}`, cls: 'msg msg-tool',
  meta: { output: JSON.stringify({ tools: [{ tool_name: tool, server_name: server }] }) },
})

describe('ChatHeaderMenu transcript scan', () => {
  it('scans nothing while closed and one list when the MCP submenu opens', async () => {
    const store = createTestStore({
      dashboard: {
        status: {}, connected: true, slots: [{ key: 'chat-1-100' }], approvalMode: 'normal',
        channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
        sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      } as unknown as RootState['dashboard'],
    })
    const rows = Array.from({ length: 500 }, (_, i) => toolRow(i, `t${i}`, 'other'))
    store.dispatch(replaceMessages([...rows, toolRow(500, 'search_issues', 'github')] as never))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { container } = render(
      <QueryClientProvider client={qc}><Provider store={store}><ThemeProvider><MemoryRouter>
        <ChatHeaderMenu activeSlot="chat-1-100" agent="default" />
      </MemoryRouter></ThemeProvider></Provider></QueryClientProvider>,
    )
    for (let i = 0; i < 20; i++) await act(async () => { store.dispatch(updateStreamingMessage(`chunk ${i}`)) })
    expect(scans.messages).toBe(0)

    fireEvent.keyDown(container.querySelector('button')!, { key: 'Enter' })
    fireEvent.keyDown((await screen.findByText('MCP servers')).closest('[role="menuitem"]')!, { key: 'ArrowRight' })
    // The one tool_search row marks github's tool loaded: 1 of 1.
    expect(await screen.findByText('1/1')).toBeInTheDocument()
    expect(scans.nonEmpty).toBe(1)
    expect(scans.messages).toBe(store.getState().chat.messages.length)
  })
})
