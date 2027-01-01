/**
 * An agent start refused because an update removed the install the gateway runs
 * from (`install_removed`) fails the same way on every retry until Kiro Crew
 * restarts. Its card says to restart Kiro Crew and offers no Resume; an
 * ordinary interrupted error row keeps its Resume.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { useChatPaneRenderers } from '../components/ChatPaneTranscript'
import { resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { newestErrorOwnsRecovery } from '../pages/chat/transcriptRenderers'
import type { ChatMessage } from '../types'

// The app loads the error card on first use (lazyErrorCard.tsx); these specs read the loaded card.
vi.mock('../pages/chat/lazyErrorCard', async () => ({ ErrorCard: (await import('../pages/chat/ErrorCard')).ErrorCard }))

const installRemoved = {
  role: 'error',
  cls: '',
  content: 'The files Kiro Crew is running from were removed. Restart Kiro Crew, then send your message again.',
  meta: { notice: 'install_removed', notice_args: { restart: 1 } },
} as ChatMessage

const ordinary = { role: 'error', cls: '', content: 'The agent process exited unexpectedly.' } as ChatMessage

function Pane({ row }: { row: ChatMessage }) {
  const { renderers } = useChatPaneRenderers({
    slotKey: 's1',
    busyMode: 'split',
    crewmateTranscript: undefined,
    messages: [row],
    resume: { continuable: true, interrupted: true, continuing: false, onContinue: () => {} },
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

describe('a start on a removed install', () => {
  it('says to restart, offers no Resume, and no button where the pane cannot drive the gateway', () => {
    renderWithProviders(<Pane row={installRemoved} />)
    const card = screen.getByTestId('error-card')
    expect(card).toHaveTextContent('The files Kiro Crew is running from were removed. Restart Kiro Crew, then send your message again.')
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
    expect(screen.queryByTestId('error-card-restart-gateway')).toBeNull()
  })

  it('leaves Resume on an ordinary interrupted error row', () => {
    renderWithProviders(<Pane row={ordinary} />)
    expect(screen.getByTestId('error-card-continue')).toBeInTheDocument()
  })

  it('takes the composer Resume away while it is the newest state, and only then', () => {
    const user = { role: 'user', cls: '', content: 'hi' } as ChatMessage
    const reply = { role: 'assistant', cls: '', content: 'hello' } as ChatMessage
    expect(newestErrorOwnsRecovery([user, installRemoved])).toBe(true)
    const compacted = { role: 'assistant', content: 'Auto-compacted at 70%.', meta: { kind: 'compaction' } } as typeof reply
    expect(newestErrorOwnsRecovery([user, installRemoved, compacted])).toBe(true)
    expect(newestErrorOwnsRecovery([user, installRemoved, reply])).toBe(false)
    expect(newestErrorOwnsRecovery([user, ordinary])).toBe(false)
    const card = { role: 'assistant', cls: '', content: '[Subagent completion event]\nAgent `7c2e91ab` failed: lost to gateway restart' } as ChatMessage
    expect(newestErrorOwnsRecovery([user, installRemoved, card])).toBe(true)
  })
})
