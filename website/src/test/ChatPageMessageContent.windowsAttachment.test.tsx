import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'

// Only an attachment card carries this marker; an inline chip has none.
const cardsIn = (root: HTMLElement) => [...root.querySelectorAll<HTMLElement>('[data-sent-attach-card]')]

// A sent message shows each inline attachment once: as its chip, not also as a card.
describe('renderUserContent with a mixed-separator Windows path', () => {
  it('renders a working inline chip and no extra attachment card', () => {
    const p = 'C:/repo\\src\\a.ts'
    const onFileOpen = vi.fn()
    const { container } = render(<>{renderUserContent({
      content: `see [attached_file 1] ${p} please`,
      meta: { files: [p] },
      onFileOpen,
    })}</>)
    const chip = screen.getByText('@a.ts')
    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith(p)
    expect(cardsIn(container).length).toBe(0)
  })

  it('still renders a card for a listed file the text never references', () => {
    const p = 'C:/repo\\src\\a.ts'
    const other = 'C:\\repo\\notes.md'
    const { container } = render(<>{renderUserContent({
      content: `see [attached_file 1] ${p} please`,
      meta: { files: [p, other] },
      onFileOpen: () => {},
    })}</>)
    const cards = cardsIn(container)
    expect(cards.length).toBe(1)
    expect(cards[0].textContent).toContain('notes.md')
  })

  it('keeps a card for a mention past the inline chip cap', () => {
    const files = Array.from({ length: 21 }, (_, i) => `C:/repo\\src\\f${i + 1}.ts`)
    const content = files.map((p, i) => `see [attached_file ${i + 1}] ${p} please`).join('\n')
    const { container } = render(<>{renderUserContent({ content, meta: { files }, onFileOpen: () => {} })}</>)
    expect(screen.getAllByRole('button', { name: /^Open file C:\/repo\\src\\f\d+\.ts$/ })
      .filter(el => el.textContent?.startsWith('@')).length).toBe(20)
    const cards = cardsIn(container)
    expect(cards.length).toBe(1)
    expect(cards[0].textContent).toContain('f21.ts')
  })

  it('keeps a card for a marker whose label the text does not set off as a chip', () => {
    const p = 'C:/repo\\src\\a.ts'
    const { container } = render(<>{renderUserContent({
      content: `x[attached_file 1] ${p} more`,
      meta: { files: [p] },
      onFileOpen: () => {},
    })}</>)
    const cards = cardsIn(container)
    expect(cards.length).toBe(1)
    expect(cards[0].textContent).toContain('a.ts')
  })
})

// A sent card draws the composer tile's face: a type glyph and a type label (#49109).
describe('sent attachment card', () => {
  it('shows the file type the composer tile showed, not a paperclip', () => {
    const files = ['/home/u/talk.md', '/home/u/slides-v2.pptx']
    const { container } = render(<>{renderUserContent({ content: 'are these the two', meta: { files }, onFileOpen: () => {} })}</>)
    const cards = cardsIn(container)
    expect(cards.map(c => c.textContent)).toEqual(['talk.mdMD', 'slides-v2.pptxPPTX'])
    expect(container.querySelector('svg.lucide-paperclip')).toBeNull()
    for (const card of cards) expect(card.querySelector('[data-testid="attach-tile-label"]')).not.toBeNull()
  })

  it('draws the cards above the text, where the composer tray sits', () => {
    const { container } = render(<>{renderUserContent({ content: 'are these the two', meta: { files: ['/home/u/talk.md'] }, onFileOpen: () => {} })}</>)
    const card = cardsIn(container)[0]
    const text = screen.getByText('are these the two')
    expect(card.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('keeps the cards above the text in a message with a paste chip', () => {
    const block = { id: 'p1', seq: 1, lines: 2, content: 'one\ntwo' }
    const { container } = render(<>{renderUserContent({ content: 'before [ Paste #1 · 2 lines ] after', meta: { files: ['/home/u/talk.md'], pastes: [block] }, onFileOpen: () => {} })}</>)
    const card = cardsIn(container)[0]
    const text = screen.getByText('before', { exact: false })
    expect(card.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})
