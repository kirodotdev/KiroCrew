import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import AssistantMessage from '../pages/chat/AssistantMessage'
import MarkdownRenderer from '../components/MarkdownRenderer'
import QuoteCard from '../pages/chat/QuoteCard'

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

  it('draws one break per line at the streaming edge, not a second one from the reveal fade', () => {
    const { container } = render(<MarkdownRenderer content={'1\n2\n3'} streaming glow smooth softBreaks />)
    const reveal = [...container.querySelectorAll('.ft-word')]
    expect(reveal.length).toBeGreaterThan(0)
    expect(reveal.filter(span => span.textContent?.includes('\n'))).toHaveLength(0)
    expect(container.querySelectorAll('br').length).toBe(2)
  })

  it('adds no break between paragraphs or list items', () => {
    const { container } = render(<AssistantMessage content={'First.\n\nSecond.\n\n- a\n- b'} isStreaming={false} slotRunning={false} />)
    const bubble = container.querySelector('[data-testid="message-bubble"]')
    expect(bubble?.querySelectorAll('li').length).toBe(2)
    expect(bubble?.querySelector('br')).toBeNull()
  })

  it('keeps the line breaks of a quoted reply in the sent quote card', () => {
    const { getByTestId } = render(<QuoteCard quote={{ role: 'assistant', text: '1\n2\n3' }} variant="sent" />)
    expect(getByTestId('quote-card-body').querySelectorAll('br').length).toBe(2)
  })
})
