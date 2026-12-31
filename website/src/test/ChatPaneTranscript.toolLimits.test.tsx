/**
 * A bot's own chat on the Members page draws through `ChatPane`, so its
 * tool-limits card offers "Open <bot>" only when the host's opener reaches the
 * pane's renderers (`useChatPaneRenderers` -> `onOpenCapabilities`).
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { useChatPaneRenderers } from '../components/ChatPaneTranscript'
import { resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { newestErrorOwnsRecovery } from '../pages/chat/transcriptRenderers'
import type { ChatPaneProps } from '../components/ChatPaneProps'
import type { ChatMessage } from '../types'

// The app loads the error card on first use (lazyErrorCard.tsx); these specs read the loaded card.
vi.mock('../pages/chat/lazyErrorCard', async () => ({ ErrorCard: (await import('../pages/chat/ErrorCard')).ErrorCard }))

const toolLimits = {
  role: 'error',
  cls: '',
  content: 'capability_tool_limits_unsupported: x',
  meta: { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex' }, member: 'reviewer' },
} as ChatMessage

// The row a chat with its own harness pick (or no bot's own chat) gets: no member.
const toolLimitsPicked = {
  ...toolLimits,
  meta: { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex', picked: 1 } },
} as ChatMessage

function Pane({ onOpenCapabilities, row = toolLimits, resumable = false }: {
  onOpenCapabilities?: ChatPaneProps['onOpenCapabilities']
  row?: ChatMessage
  resumable?: boolean
}) {
  const { renderers } = useChatPaneRenderers({
    slotKey: 'member-reviewer',
    busyMode: 'split',
    crewmateTranscript: undefined,
    messages: [row],
    onOpenCapabilities,
    resume: { continuable: resumable, interrupted: resumable, continuing: false, onContinue: () => {} },
  })
  const ctx = {
    index: 0,
    messages: [row],
    running: false,
    key: 'k0',
    hideCardOwnedOAuth: false,
    autoDeniedIds: new Set<string>(),
    wrapper: (children) => children,
    row: (children) => children,
  } as MessageRenderContext
  return <>{resolveRenderer(row, renderers)?.render(row, ctx)}</>
}

describe('a tool-limits card in a bot chat pane', () => {
  it('opens the bot through the host', () => {
    const open = vi.fn()
    renderWithProviders(<Pane onOpenCapabilities={open} />)
    fireEvent.click(screen.getByTestId('error-card-open-bot'))
    expect(open).toHaveBeenCalledWith('reviewer', 'profile')
  })

  it('opens Settings → Agent Harness for a chat that is not a bot\'s', () => {
    const open = vi.fn()
    renderWithProviders(<Pane onOpenCapabilities={open} row={toolLimitsPicked} />)
    fireEvent.click(screen.getByTestId('error-card-open-agent-harness'))
    expect(open).toHaveBeenCalledWith('', 'harness')
  })

  it('offers no button where the host cannot open settings', () => {
    renderWithProviders(<Pane />)
    expect(screen.getByTestId('error-card')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-open-bot')).toBeNull()
  })

  it('offers no Agent Harness button where the host cannot open settings', () => {
    renderWithProviders(<Pane row={toolLimitsPicked} />)
    expect(screen.getByTestId('error-card')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-open-agent-harness')).toBeNull()
  })

  // Until the harness changes, Resume would be refused again: the row names the step.
  it.each([
    ['a bot chat', toolLimits],
    ['a picked chat', toolLimitsPicked],
  ])('offers no Resume in %s, even when the turn can be resumed', (_label, row) => {
    // No opener, so the bot-chat row draws the generic card too.
    renderWithProviders(<Pane row={row} resumable />)
    expect(screen.getByTestId('error-card')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
  })

  it('keeps the composer from urging Resume under the newest such row', () => {
    const legacy = { role: 'error', cls: '', content: 'capability_tool_limits_unsupported: Codex can\u2019t turn off single MCP tools.' } as ChatMessage
    const user = { role: 'user', content: 'try again' } as ChatMessage
    expect(newestErrorOwnsRecovery([toolLimits])).toBe(true)
    expect(newestErrorOwnsRecovery([toolLimitsPicked])).toBe(true)
    expect(newestErrorOwnsRecovery([legacy])).toBe(true)
    expect(newestErrorOwnsRecovery([toolLimitsPicked, user])).toBe(false)
  })
})
