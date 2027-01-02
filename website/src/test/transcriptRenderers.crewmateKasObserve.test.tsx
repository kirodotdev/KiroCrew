/**
 * The observe row a workflow's end writes draws nothing of its own: the
 * run-end notice before it is that turn's line, and a Bot's chat draws no
 * notices. A Bot's chat shows time as a line between messages, whose
 * look-back counts every `user` row as one that drew it, so there the observe
 * row draws its time line and nothing else, right above the Bot's reply, and
 * the unread divider still shows when the unseen messages start at it.
 */
import type { ReactNode } from 'react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { cleanup, screen, within } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { UNREAD_DIVIDER_ATTR } from '../app-sdk/NewMessagesDivider'
import { KasTurnMarkerRow } from '../components/workflows/kas/kasChatParts'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { fmtMessageTime } from '../pages/chat/messageTime'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'

vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <div data-testid="words">{content}</div> }))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

/** Time for the first load of the lazy `KasTurnMarkerRow` (kasChatParts.tsx, `import('./KasTurnMarker')`) on a loaded worker. */
const MARKER_CHUNK = namedCeiling('MARKER_CHUNK', 5000)

// The marker row is a lazy part: load it once, so a marker row an observe row
// drew would be in the DOM when each test's synchronous checks run.
beforeAll(async () => {
  renderWithProviders(<KasTurnMarkerRow />)
  expect(await screen.findByTestId('kas-turn-marker', {}, MARKER_CHUNK)).toBeInTheDocument()
  cleanup()
})

afterEach(() => cleanup())

const at = (min: number, sec = 0) => new Date(Date.UTC(2026, 11, 5, 10, min, sec)).toISOString()
const msg = (role: string, content: string, ts: string, meta?: ChatMessage['meta']) => ({ role, content, cls: '', ts, meta }) as ChatMessage
const chat = (endedAt: number) => [
  msg('user', 'Run the deploy checks.', at(0)),
  msg('assistant', 'Starting the workflow.', at(0, 20)),
  msg('user', `[Workflow \`deploy\` completed] Kiro Agent's reply follows (observe ${'a'.repeat(32)})`, at(endedAt), { kas_marker: true }),
  msg('assistant', 'All checks passed.', at(endedAt, 10)),
]

/** Draws `rows`, each in its own box in transcript order, and answers the
 *  time line shown in each box, or null. */
function timeLines(rows: ChatMessage[], bot: boolean): (string | null)[] {
  const renderers = mergeRenderers(createTranscriptRenderers(bot ? { slot: 'member-scout', crewmate: { name: 'scout' }, crewmateTranscript: () => rows } : { slot: 's1' }))
  renderWithProviders(<>{rows.map((m, index) => {
    const ctx: MessageRenderContext = { index, messages: rows, running: false, key: `k${index}`, hideCardOwnedOAuth: false, autoDeniedIds: new Set<string>(), wrapper: (c: ReactNode) => c, row: (c: ReactNode) => c }
    return <div key={index} data-testid={`row-${index}`}>{resolveRenderer(m, renderers)?.render(m, ctx)}</div>
  })}</>)
  return rows.map((_, i) => within(screen.getByTestId(`row-${i}`)).queryByTestId('crewmate-time-divider')?.textContent ?? null)
}

describe("the observe row of a workflow's end", () => {
  it("shows the time above the Bot's reply when the workflow ends 5 minutes or more after the last message", () => {
    // Given: a Bot's chat whose workflow ends 12 minutes after the last message, the Bot replying 10 seconds later
    // When: the chat is drawn
    const lines = timeLines(chat(12), true)
    // Then: the observe row's box, right above the reply, holds the time line and nothing else, and the reply has no second line
    expect(lines).toEqual([fmtMessageTime(at(0)), null, fmtMessageTime(at(12)), null])
    expect(screen.getByTestId('row-2').textContent).toBe(fmtMessageTime(at(12)))
    expect(screen.queryByTestId('kas-turn-marker')).toBeNull()
  })

  it('draws nothing when the workflow ends less than 5 minutes after the last message', () => {
    // Given: a Bot's chat whose workflow ends 3 minutes after the last message
    // When: the chat is drawn
    const lines = timeLines(chat(3), true)
    // Then: no time line after the first message, and the observe row's box is empty
    expect(lines).toEqual([fmtMessageTime(at(0)), null, null, null])
    expect(screen.getByTestId('row-2')).toBeEmptyDOMElement()
  })

  it("keeps the unread divider above the Bot's reply when the unseen messages start at the observe row", () => {
    // Given: a Bot's chat read up to "Starting the workflow.", its observe row (3 minutes later) and reply unseen
    const rows = chat(3)
    const renderers = createTranscriptRenderers({ slot: 'member-scout', crewmate: { name: 'scout' }, crewmateTranscript: () => rows })
    // When: the list is drawn with that unseen run
    const { container } = renderWithProviders(<ChatMessageList messages={rows} running={false} renderers={renderers} unreadRun={{ startId: at(3), count: 2 }} />)
    // Then: the divider sits between the seen reply and the unseen one
    const order = Array.from(container.querySelectorAll(`[${UNREAD_DIVIDER_ATTR}], [data-testid="words"]`))
      .map(el => (el.hasAttribute(UNREAD_DIVIDER_ATTR) ? '<divider>' : el.textContent))
    expect(order).toEqual(['Run the deploy checks.', 'Starting the workflow.', '<divider>', 'All checks passed.'])
  })

  it("draws nothing in a chat that is not a Bot's", () => {
    // Given: an ordinary chat whose workflow ends 12 minutes after the last message
    // When: the chat is drawn
    const lines = timeLines(chat(12), false)
    // Then: no time line anywhere, and the observe row's box is empty
    expect(lines).toEqual([null, null, null, null])
    expect(screen.getByTestId('row-2')).toBeEmptyDOMElement()
  })
})
