/**
 * An agent start refused because an update removed the install the gateway runs
 * from (`install_removed`) fails the same way on every retry until Kiro Crew
 * restarts. Its card names the path and the restart, and offers no Resume; an
 * ordinary interrupted error row keeps its Resume.
 */
import { describe, it, expect } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { useChatPaneRenderers } from '../components/ChatPaneTranscript'
import { resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { newestErrorOwnsRecovery } from '../pages/chat/transcriptRenderers'
import type { ChatMessage } from '../types'

const PATH = '/Users/me/.toolbox/tools/kirocrew/0.14.1.1/bin/python3.12'

const installRemoved = {
  role: 'error',
  cls: '',
  content: `Kiro Crew was updated, and the version this copy runs from (${PATH}) was removed, so it cannot start an agent.`,
  meta: { notice: 'install_removed', notice_args: { path: PATH } },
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
  it('names the path and the restart, and offers no Resume', () => {
    renderWithProviders(<Pane row={installRemoved} />)
    const card = screen.getByTestId('error-card')
    expect(card).toHaveTextContent(PATH)
    expect(card).toHaveTextContent('kirocrew restart')
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
  })

  it('leaves Resume on an ordinary interrupted error row', () => {
    renderWithProviders(<Pane row={ordinary} />)
    expect(screen.getByTestId('error-card-continue')).toBeInTheDocument()
  })

  it('takes the composer Resume away while it is the newest state, and only then', () => {
    const user = { role: 'user', cls: '', content: 'hi' } as ChatMessage
    const reply = { role: 'assistant', cls: '', content: 'hello' } as ChatMessage
    expect(newestErrorOwnsRecovery([user, installRemoved])).toBe(true)
    expect(newestErrorOwnsRecovery([user, installRemoved, reply])).toBe(false)
    expect(newestErrorOwnsRecovery([user, ordinary])).toBe(false)
  })
})
