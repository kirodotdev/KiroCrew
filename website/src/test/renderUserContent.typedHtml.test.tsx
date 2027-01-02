// HTML a person typed is text the agent reads as written, so the message shows
// it as written. An agent's reply keeps drawing the tags the sanitizer allows.

import { describe, it, expect } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import MarkdownRenderer from '../components/MarkdownRenderer'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'

const show = (content: string, meta?: Record<string, unknown>) =>
  render(<>{renderUserContent({ content, meta })}</>).container

describe('HTML in a typed message', () => {
  it('shows inline tags as typed', () => {
    const box = show('Is <b>name</b> right, or <i>name?')
    expect(box).toHaveTextContent('Is <b>name</b> right, or <i>name?')
    expect(box.querySelector('b, i')).toBeNull()
  })

  it('shows a block of HTML as typed, and folds nothing', () => {
    const box = show('Fix this:\n\n<details>\n<summary>More</summary>\nhidden part\n</details>\n\nthanks')
    for (const part of ['<details>', '<summary>More</summary>', 'hidden part', '</details>', 'thanks']) {
      expect(box).toHaveTextContent(part)
    }
    expect(box.querySelector('details')).toBeNull()
  })

  it('shows a tag inside a quote and a list as typed', () => {
    const box = show('> <div>quoted</div>\n\n- <kbd>K</kbd>')
    expect(box.querySelector('blockquote')).toHaveTextContent('<div>quoted</div>')
    expect(box.querySelector('li')).toHaveTextContent('<kbd>K</kbd>')
  })

  it('keeps the Markdown around it, and a marker comment stays hidden', () => {
    const box = show('**bold** and `<u>code</u>`\n\n<!-- plan_task_id:7 -->')
    expect(box.querySelector('strong')).toHaveTextContent('bold')
    expect(box.querySelector('code')).toHaveTextContent('<u>code</u>')
    expect(box).not.toHaveTextContent('plan_task_id')
  })

  it('hides only the comment, not the tags on its line', () => {
    const box = show('<!-- note --><b>name</b>')
    expect(box).toHaveTextContent('<b>name</b>')
    expect(box).not.toHaveTextContent('note')
    expect(show('<div title="<!--">kept</div>')).toHaveTextContent('<div title="<!--">kept</div>')
  })

  it('keeps a protocol tag that a person wrote about', () => {
    expect(show('Why did <tool_use>lookup</tool_use> appear?')).toHaveTextContent('Why did <tool_use>lookup</tool_use> appear?')
  })

  it('shows it as typed in an opened paste too', () => {
    const block: PasteBlock = { id: 'p1', seq: 1, lines: 1, content: 'pasted <b>tag</b>' }
    const box = show(`see\n${formatToken(block)}`, { pastes: [block] })
    fireEvent.click(screen.getByRole('button', { expanded: false }))
    expect(box).toHaveTextContent('pasted <b>tag</b>')
  })

  it('an agent reply with the same text still draws the tag', () => {
    show('same <b>words</b>')
    const { container } = render(<MarkdownRenderer content={'same <b>words</b>'} softBreaks />)
    expect(container.querySelector('b')).toHaveTextContent('words')
  })
})
