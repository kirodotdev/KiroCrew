/**
 * A Bot's chat draws no turn stats line under a reply.
 *
 * The chat filters out the turn's tool steps, quiet wakes and say-nothing
 * replies (`filterCrewmateChat`), so the model, credits and elapsed time of
 * the whole turn describe work the reader cannot see and read as wrong next to
 * the short reply they do see. The crewmate `assistant` entry hands the SHARED
 * bubble (`renderAssistantBubble`) no stats; the SDK's own row, which the
 * single-chat page and the worker sessions draw, keeps the line, pinned here
 * too so the override cannot leak past the crewmate surface.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

afterEach(() => cleanup())

const REPLY: ChatMessage = {
  role: 'assistant',
  content: 'Done, the report is saved.',
  cls: '',
  ts: '2026-12-01T09:00:00Z',
  meta: { turn_stats: { elapsed_ms: 59_000, credits: 1.98, model: 'some-model' } },
} as ChatMessage

/** Identity `row`/`wrapper` so the entry returns the bubble itself. */
const ctx = (messages: ChatMessage[]): MessageRenderContext => ({
  index: 0,
  messages,
  running: false,
  key: 'k0',
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children) => children,
  row: (children) => children,
})

function draw(opts: Parameters<typeof createTranscriptRenderers>[0]) {
  const entry = resolveRenderer(REPLY, mergeRenderers(createTranscriptRenderers(opts)))
  expect(entry?.id).toBe('assistant')
  render(<>{entry!.render(REPLY, ctx([REPLY]))}</>)
}

describe("the turn stats line under a mate's reply", () => {
  it('is never drawn, and the reply text still is', () => {
    draw({ slot: 'member-radar', crewmate: { name: 'Radar' }, crewmateTranscript: () => [REPLY] })
    expect(screen.queryByTestId('turn-stats')).toBeNull()
    expect(screen.getByTestId('md')).toHaveTextContent('Done, the report is saved.')
  })

  it('is not drawn either when the host wires no unfiltered transcript', () => {
    draw({ slot: 'member-radar', crewmate: { name: 'Radar' } })
    expect(screen.queryByTestId('turn-stats')).toBeNull()
  })

  it('still draws on an ordinary transcript (the override is the mate entry only)', () => {
    draw({ slot: 's1' })
    expect(screen.getByTestId('turn-stats')).toBeInTheDocument()
  })
})
