import { describe, it, expect } from 'vitest'
import type { ChatMessage } from '../types'
import {
  defaultMessageRenderers,
  mergeRenderers,
  resolveRenderer,
  type MessageRenderer,
  type MessageRenderContext,
} from '../app-sdk/messageRenderers'

const marker: ChatMessage = {
  role: 'section_marker',
  content: '— End of section: item-42 —',
  meta: { label: 'item-42' },
} as ChatMessage

// The page's own fallback: anything it resolves to instead draws a visible bubble.
const bubble: MessageRenderer = {
  id: 'bubble',
  roles: ['user', 'assistant', 'streaming', 'inject'],
  render: () => 'bubble',
}

describe('section_marker rows before the showSectionMarkers setting ships', () => {
  it('are claimed by the default registry and draw nothing', () => {
    const entry = resolveRenderer(marker, defaultMessageRenderers)
    expect(entry?.id).toBe('section_marker')
    expect(entry?.render(marker, {} as MessageRenderContext)).toBeNull()
  })

  it('do not fall through to the page bubble once the page merges its own entries', () => {
    const entry = resolveRenderer(marker, mergeRenderers([bubble])) ?? bubble
    expect(entry.id).toBe('section_marker')
    expect(entry.render(marker, {} as MessageRenderContext)).toBeNull()
  })
})
