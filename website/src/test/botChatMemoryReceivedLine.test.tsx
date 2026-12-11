/**
 * The line a `memory.send` copy writes is visible in the receiving bot's chat.
 *
 * Ray's third live run: the gateway posted the row into the bot's own chat and
 * the history route returned it, but the bot's chat drew nothing, because a
 * bot's chat draws no notice rows (docs/decisions/2026-10-09-crewmate-chat-draws-messages-only.md).
 * The line is now a `card` row. This runs the bot chat's own row filter and its
 * own renderer chain over the rows as the history route returns them.
 */
import { afterEach, describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { store as reduxStore } from '../store'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { filterCrewmateChat } from '../components/chat/crewmateBubbles'
import { i18nT } from '../i18n/t'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

afterEach(() => cleanup())

const SLOT = 'member-alice-thread'

const row = (role: string, content: string, meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ts: '2026-12-06T10:00:00Z', meta } as unknown as ChatMessage)

/** The bot's chat as the history route returns it after a send landed. */
const HISTORY: ChatMessage[] = [
  row('user', 'What do you know about the billing project?'),
  row('assistant', 'Nothing yet.'),
  row('card', '7 memories arrived here from Slack Issues.', {
    card: { surface: 'received', id: 'r1', slot: SLOT, sender: 'Slack Issues', count: 7 },
  }),
]

const ctx = (messages: ChatMessage[], index: number): MessageRenderContext => ({
  index,
  messages,
  running: false,
  key: `k${index}`,
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: children => children,
  row: children => children,
})

describe("a bot's chat after memories were sent to it", () => {
  it('keeps the row and draws it as the received line', () => {
    const shown = filterCrewmateChat(HISTORY)
    const index = shown.findIndex(m => m.role === 'card')
    expect(index).toBe(2)
    const opts = { slot: SLOT, crewmate: { name: 'alice' }, crewmateTranscript: () => HISTORY }
    const entry = resolveRenderer(shown[index], mergeRenderers(createTranscriptRenderers(opts)))
    render(
      <Provider store={reduxStore}>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <MemoryRouter>{entry?.render(shown[index], ctx(shown, index))}</MemoryRouter>
        </QueryClientProvider>
      </Provider>,
    )
    expect(screen.getByTestId('memory-received-row')).toBeInTheDocument()
    expect(screen.getByTestId('memory-received-text').textContent).toBe(
      i18nT('components.changeCards.memory_received_from', { name: 'Slack Issues', count: 7, formatted: '7' }),
    )
  })
})
