/**
 * A Bot's chat shows time as a line between messages (`withTimeBreak`), whose
 * look-back counts every `user` row as one that drew it. A Kiro Workflows
 * marker row is a `user` row, so it draws the line when it opens a group, as
 * the person's own messages do, and the reply after it reads in its group.
 */
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, screen, within } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { fmtMessageTime } from '../pages/chat/messageTime'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'

// The marker row is `KasTurnMarkerRow` in `kasChatParts.tsx`, a `lazyRetry` of
// `import('./KasTurnMarker')`: the first test to draw one waits for that import
// and the Suspense commit, which a loaded worker can take past findBy's 1000ms default.
const MARKER_CHUNK = namedCeiling('MARKER_CHUNK', 5000)

vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <div>{content}</div> }))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

afterEach(() => cleanup())

const at = (min: number, sec = 0) => new Date(Date.UTC(2026, 11, 5, 10, min, sec)).toISOString()
const msg = (role: string, content: string, ts: string, meta?: ChatMessage['meta']) => ({ role, content, cls: '', ts, meta }) as ChatMessage
const chat = (markerAt: number) => [
  msg('user', 'Run the deploy checks.', at(0)),
  msg('assistant', 'Starting the workflow.', at(0, 20)),
  msg('user', `[Workflow \`deploy\` completed] Kiro Agent's reply follows (observe ${'a'.repeat(32)})`, at(markerAt), { kas_marker: true }),
  msg('assistant', 'All checks passed.', at(markerAt, 10)),
]

/** Draws `rows` and answers the time line shown above each row, or null. */
async function timeLines(rows: ChatMessage[], bot: boolean): Promise<(string | null)[]> {
  const renderers = mergeRenderers(createTranscriptRenderers(bot ? { slot: 'member-scout', crewmate: { name: 'scout' }, crewmateTranscript: () => rows } : { slot: 's1' }))
  renderWithProviders(<>{rows.map((m, index) => {
    const ctx: MessageRenderContext = { index, messages: rows, running: false, key: `k${index}`, hideCardOwnedOAuth: false, autoDeniedIds: new Set<string>(), wrapper: (c: ReactNode) => c, row: (c: ReactNode) => c }
    return <div key={index} data-testid={`row-${index}`}>{resolveRenderer(m, renderers)?.render(m, ctx)}</div>
  })}</>)
  expect(await within(screen.getByTestId('row-2')).findByTestId('kas-turn-marker', {}, MARKER_CHUNK)).toBeInTheDocument()
  return rows.map((_, i) => within(screen.getByTestId(`row-${i}`)).queryByTestId('crewmate-time-divider')?.textContent ?? null)
}

describe("a workflow marker row in a Bot's chat", () => {
  it('shows the time above a marker 5 minutes or more after the last message, and none above the reply after it', async () => {
    expect(await timeLines(chat(12), true)).toEqual([fmtMessageTime(at(0)), null, fmtMessageTime(at(12)), null])
  })

  it('adds no time line for a marker less than 5 minutes after the last message', async () => {
    expect(await timeLines(chat(3), true)).toEqual([fmtMessageTime(at(0)), null, null, null])
  })

  it("draws no time line in a chat that is not a Bot's", async () => {
    expect(await timeLines(chat(12), false)).toEqual([null, null, null, null])
  })
})

describe('a row that claims a workflow event', () => {
  const event = { type: 'outcome', name: 'deploy', status: 'completed', durationSecs: 4 }
  const drawnBy = (role: string) => resolveRenderer(msg(role, 'please stop', at(0), { kas_event: event }), mergeRenderers(createTranscriptRenderers({ slot: 's1' })))?.id

  it("is the gateway's notice on a notice row, and the person's own message on a user row", () => {
    expect(drawnBy('notice')).toBe('kas_event_marker')
    expect(drawnBy('user')).toBe(resolveRenderer(msg('user', 'please stop', at(0)), mergeRenderers(createTranscriptRenderers({ slot: 's1' })))?.id)
    expect(drawnBy('user')).not.toBe('kas_event_marker')
  })
})
