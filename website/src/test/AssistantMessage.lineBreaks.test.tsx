import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import AssistantMessage from '../pages/chat/AssistantMessage'

describe('AssistantMessage line breaks', () => {
  it('keeps each line of a reply written one item per line', () => {
    const { container } = render(<AssistantMessage content={'1\n2\n3'} isStreaming={false} slotRunning={false} />)
    const bubble = container.querySelector('[data-testid="message-bubble"]')
    expect(bubble?.querySelectorAll('br').length).toBe(2)
    // mdast-util-to-hast emits a "\n" text node after each <br>.
    expect(bubble?.querySelector('p')?.textContent).toBe('1\n2\n3')
  })

  it('keeps the line breaks while the reply streams', () => {
    const { container } = render(<AssistantMessage content={'1\n2\n3\n'} isStreaming slotRunning />)
    expect(container.querySelector('[data-testid="message-bubble"]')?.querySelectorAll('br').length).toBe(2)
  })

  it('adds no break between paragraphs or list items', () => {
    const { container } = render(<AssistantMessage content={'First.\n\nSecond.\n\n- a\n- b'} isStreaming={false} slotRunning={false} />)
    const bubble = container.querySelector('[data-testid="message-bubble"]')
    expect(bubble?.querySelectorAll('li').length).toBe(2)
    expect(bubble?.querySelector('br')).toBeNull()
  })
})
