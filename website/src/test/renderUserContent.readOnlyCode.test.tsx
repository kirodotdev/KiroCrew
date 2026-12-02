// Fenced code in a user's own message is copy-only (#44635): the scratch
// editor behind EditableCodeBlock's pencil never writes back to the sent
// message, so the pencil must not appear there. Agent replies keep it. Each
// block has one action row, its sticky header (#44644), so a 30-line block
// shows Copy exactly once.

import { describe, it, expect, vi } from 'vitest'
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

describe('code blocks in a user message are copy-only', () => {
  it('a tall block in the message shows copy once, and no edit button', () => {
    render(<>{renderUserContent({ content: `look at this\n\n${FENCE}` })}</>)
    expect(screen.getAllByLabelText(COPY)).toHaveLength(1)
    expect(screen.queryAllByLabelText(EDIT)).toHaveLength(0)
  })

  it('an expanded paste chip draws its code copy-only too', () => {
    const block: PasteBlock = { id: 'p1', seq: 1, lines: 32, content: FENCE }
    render(<>{renderUserContent({ content: `see\n${formatToken(block)}\nthanks`, meta: { pastes: [block] } })}</>)
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    expect(screen.getAllByLabelText(COPY)).toHaveLength(1)
    expect(screen.queryAllByLabelText(EDIT)).toHaveLength(0)
  })

  it('the same block in an agent reply keeps its edit button, once', () => {
    render(<MarkdownRenderer content={FENCE} />)
    expect(screen.getAllByLabelText(EDIT)).toHaveLength(1)
  })
})
