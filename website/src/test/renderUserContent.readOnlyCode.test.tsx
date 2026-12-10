// Chat code blocks carry Copy and no edit button, in a user's own message and
// in an agent reply. Each block has one action row, its sticky header, so a
// 30-line block shows each action exactly once. A shell block adds Run in
// terminal beside Copy.

import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import MarkdownRenderer from '../components/MarkdownRenderer'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'

vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreCode: ({ file }: { file: { contents: string } }) => <div data-testid="pierre-mounted">{file.contents}</div>,
}))

const EDIT = 'Edit code block'
const COPY = 'Copy'
const FENCE = '```ts\n' + Array.from({ length: 30 }, (_, i) => `const line${i} = ${i}`).join('\n') + '\n```'

afterEach(() => {
  setTerminalEnabledFlag(false)
})

describe('chat code blocks are copy-only', () => {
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

  it('the same block in an agent reply shows copy once, and no edit button', () => {
    render(<MarkdownRenderer content={FENCE} />)
    expect(screen.getAllByLabelText(COPY)).toHaveLength(1)
    expect(screen.queryAllByLabelText(EDIT)).toHaveLength(0)
  })

  it('a tall shell block in an agent reply shows Run in terminal and Copy once each', () => {
    setTerminalEnabledFlag(true)
    const shell = '```bash\n' + Array.from({ length: 30 }, (_, i) => `echo ${i}`).join('\n') + '\n```'
    render(<MarkdownRenderer content={shell} />)
    expect(screen.getAllByLabelText('Run in terminal')).toHaveLength(1)
    expect(screen.getAllByLabelText(COPY)).toHaveLength(1)
  })
})
