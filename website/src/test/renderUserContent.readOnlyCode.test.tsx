// Fenced code in a user's own message is copy-only (#44635): the scratch
// editor behind EditableCodeBlock's pencil never writes back to the sent
// message, so the pencil must not appear there, in the header or in a tall
// block's footer. Agent replies keep it.
//
// happy-dom lays nothing out, so the block's measured height is stubbed on
// `.pierre-surface` (the node CodeBlock measures) before render, as
// CodeBlock.tallFooter.test.tsx does, to put every block past the tall-block
// threshold and draw its footer row.

import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import MarkdownRenderer from '../components/MarkdownRenderer'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'

vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreCode: ({ file }: { file: { contents: string } }) => <div data-testid="pierre-mounted">{file.contents}</div>,
}))

const EDIT = 'Edit code block'
const COPY = 'Copy'
const FENCE = '```ts\n' + Array.from({ length: 30 }, (_, i) => `const line${i} = ${i}`).join('\n') + '\n```'

const originalGetBoundingClientRect = HTMLElement.prototype.getBoundingClientRect

beforeEach(() => {
  HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
    const h = this.classList.contains('pierre-surface') ? 900 : 0
    return { height: h, width: 0, top: 0, left: 0, right: 0, bottom: h, x: 0, y: 0, toJSON() {} } as DOMRect
  }
})

afterEach(() => {
  HTMLElement.prototype.getBoundingClientRect = originalGetBoundingClientRect
})

describe('code blocks in a user message are copy-only', () => {
  it('a tall block in the message shows copy in header and footer, and no edit button', () => {
    render(<>{renderUserContent({ content: `look at this\n\n${FENCE}` })}</>)
    expect(screen.getAllByLabelText(COPY)).toHaveLength(2)
    expect(screen.queryAllByLabelText(EDIT)).toHaveLength(0)
  })

  it('an expanded paste chip draws its code copy-only too', () => {
    const block: PasteBlock = { id: 'p1', seq: 1, lines: 32, content: FENCE }
    render(<>{renderUserContent({ content: `see\n${formatToken(block)}\nthanks`, meta: { pastes: [block] } })}</>)
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    expect(screen.getAllByLabelText(COPY)).toHaveLength(2)
    expect(screen.queryAllByLabelText(EDIT)).toHaveLength(0)
  })

  it('the same block in an agent reply keeps its edit button in header and footer', () => {
    render(<MarkdownRenderer content={FENCE} />)
    expect(screen.getAllByLabelText(EDIT)).toHaveLength(2)
  })
})
