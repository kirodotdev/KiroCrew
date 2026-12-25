/**
 * Edit & resend on a message that holds code (#44637): Edit opens each fence
 * as a code editor between text boxes, and Send resends the joined draft,
 * byte for byte when nothing changed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within, act } from '@testing-library/react'
import { forwardRef, useImperativeHandle, useRef, type ComponentProps } from 'react'
import { i18next } from '../i18n/all'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { ReadOnlyCodeCtx } from '../components/markdown/contexts'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn().mockResolvedValue(undefined), copyCode: vi.fn().mockResolvedValue(true) }))
vi.mock('../utils/shareUrl', () => ({ copySessionLink: vi.fn().mockResolvedValue(undefined) }))
// The editor stands in as a textarea seeded with the file; its handle focuses
// it, and `data-overflow` shows how it was told to draw long lines.
vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreEditor: forwardRef(function MockEditor({ file, options, onChange }: { file: { name: string; contents: string }; options?: { overflow?: string }; onChange: (v: string) => void }, ref) {
    const ta = useRef<HTMLTextAreaElement>(null)
    useImperativeHandle(ref, () => ({ jumpToLine: () => ta.current?.focus(), focus: () => ta.current?.focus() }))
    return <textarea ref={ta} aria-label={`editor ${file.name}`} data-overflow={options?.overflow ?? 'scroll'} defaultValue={file.contents} onChange={e => onChange(e.target.value)} />
  }),
}))

import UserMessage from '../pages/chat/UserMessage'

const DRAFT = 'Fix this:\r\n```py\r\nx = 1\r\ny = 2\r\n```\r\nthanks'

const renderContent = (text: string) => (
  <ReadOnlyCodeCtx.Provider value={true}><MarkdownRenderer content={text} softBreaks /></ReadOnlyCodeCtx.Provider>
)

function mount(props: Partial<ComponentProps<typeof UserMessage>> = {}) {
  const onEditResend = vi.fn<(index: number, ts: string, text: string) => boolean | void>()
  render(<UserMessage content={DRAFT} renderContent={renderContent} canEdit messageIndex={0} messageTs="t1" onEditResend={onEditResend} {...props} />)
  return { onEditResend }
}

const edit = () => fireEvent.click(screen.getByTitle('Edit & Resend'))
const codeEditors = () => screen.getAllByRole('textbox', { name: /^editor / })
const send = () => fireEvent.click(screen.getByRole('button', { name: /Send/ }))
const wrapToggles = () => screen.getAllByTestId('edit-code-wrap-toggle')

beforeEach(() => { vi.clearAllMocks() })

describe('Edit on a message that holds code', () => {
  it('opens code parts between prose text boxes, the first box focused', () => {
    mount()
    edit()
    expect(codeEditors()[0]).toHaveValue('x = 1\ny = 2')
    const boxes = screen.getAllByRole('textbox', { name: 'Edit message' })
    expect(boxes.map(t => (t as HTMLTextAreaElement).value)).toEqual(['Fix this:', 'thanks'])
    expect(boxes[0]).toHaveFocus()
  })

  it('names a fence without a language in the reader language', async () => {
    mount({ content: '```\nx\n```' })
    edit()
    try {
      await act(async () => { await i18next.changeLanguage('es') })
      expect(within(screen.getByTestId('edit-code-part')).getByText('código')).toBeInTheDocument()
    } finally {
      await act(async () => { await i18next.changeLanguage('en') })
    }
  })
})

describe('Send and Cancel in the code view', () => {
  it('resends the draft byte for byte when nothing changed', () => {
    const { onEditResend } = mount()
    edit()
    send()
    expect(onEditResend).toHaveBeenCalledWith(0, 't1', DRAFT)
  })

  it('writes an edited line back with the block line ending, text untouched', () => {
    const { onEditResend } = mount()
    edit()
    fireEvent.change(codeEditors()[0], { target: { value: 'x = 10\ny = 2' } })
    send()
    expect(onEditResend).toHaveBeenCalledWith(0, 't1', 'Fix this:\r\n```py\r\nx = 10\r\ny = 2\r\n```\r\nthanks')
  })

  it('keeps the editor and the edit when the resend is refused', () => {
    const { onEditResend } = mount()
    onEditResend.mockReturnValue(false)
    edit()
    fireEvent.change(codeEditors()[0], { target: { value: 'z' } })
    send()
    expect(codeEditors()[0]).toHaveValue('z')
  })

  it('Cancel closes the editor and sends nothing', () => {
    const { onEditResend } = mount()
    edit()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryAllByRole('textbox')).toHaveLength(0)
    expect(onEditResend).not.toHaveBeenCalled()
  })
})

describe('Cmd/Ctrl+Up while the code view is open', () => {
  it('returns focus to the field last focused there', () => {
    const props = { content: DRAFT, renderContent, canEdit: true, messageIndex: 0, messageTs: 't1', onEditResend: vi.fn() }
    const { rerender } = render(<UserMessage {...props} />)
    edit()
    const [editor] = codeEditors()
    editor.focus()
    editor.blur()
    rerender(<UserMessage {...props} editRequest={1} />)
    expect(editor).toHaveFocus()
  })
})

describe('keys in a code part', () => {
  it('Cmd/Ctrl+Enter sends; Esc never cancels', () => {
    const { onEditResend } = mount()
    edit()
    const [editor] = codeEditors()
    fireEvent.keyDown(editor, { key: 'Escape' })
    expect(codeEditors()).toHaveLength(1)
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true })
    expect(onEditResend).toHaveBeenCalledWith(0, 't1', DRAFT)
  })

  it('Esc then Tab never reaches the editor, so focus can leave', () => {
    mount()
    edit()
    const [editor] = codeEditors()
    const seen: string[] = []
    editor.addEventListener('keydown', e => seen.push(e.key))
    fireEvent.keyDown(editor, { key: 'Tab' })
    fireEvent.keyDown(editor, { key: 'Escape' })
    fireEvent.keyDown(editor, { key: 'Tab' })
    expect(seen).toEqual(['Tab', 'Escape'])
  })
})

describe('the Code view | Plain text switch', () => {
  it('switches a mixed-direction draft between views without changing the text', () => {
    const content = 'שלום AWS (123).\n```py\nx = 1\ny = 2\n```\nEnglish.'
    const { onEditResend } = mount({ content })
    edit()
    for (const field of screen.getAllByRole('textbox', { name: 'Edit message' })) {
      expect(field).toHaveAttribute('dir', 'auto')
      expect(field).toHaveStyle({ unicodeBidi: 'plaintext', textAlign: 'start' })
    }
    expect(screen.getByTestId('edit-code-part')).toHaveAttribute('dir', 'ltr')
    const views = screen.getByRole('radiogroup', { name: 'Editor view' })
    fireEvent.click(within(views).getByRole('radio', { name: 'Plain text' }))
    const field = screen.getByRole('textbox', { name: 'Edit message' })
    expect(field).toHaveValue(content)
    expect(field).toHaveAttribute('dir', 'auto')
    fireEvent.click(within(views).getByRole('radio', { name: 'Code view' }))
    expect(codeEditors()[0]).toHaveValue('x = 1\ny = 2')
    send()
    expect(onEditResend).toHaveBeenCalledWith(0, 't1', content)
  })

  it('a message without code keeps the single text box and no switch', () => {
    mount({ content: 'just words' })
    edit()
    expect(screen.getByRole('textbox', { name: 'Edit message' })).toHaveValue('just words')
    expect(screen.queryByRole('radiogroup', { name: 'Editor view' })).toBeNull()
  })
})

describe('long lines in a code part', () => {
  it('scroll until Wrap lines is pressed, and the press keeps the edit', () => {
    const { onEditResend } = mount()
    edit()
    const [editor] = codeEditors()
    const [toggle] = wrapToggles()
    expect(editor).toHaveAttribute('data-overflow', 'scroll')
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(toggle).toHaveAttribute('title', 'Wrap lines')

    fireEvent.change(editor, { target: { value: 'x = 10\ny = 2' } })
    fireEvent.click(toggle)
    expect(codeEditors()[0]).toBe(editor)
    expect(editor).toHaveAttribute('data-overflow', 'wrap')
    expect(editor).toHaveValue('x = 10\ny = 2')
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(toggle).toHaveAttribute('title', 'Unwrap lines')

    fireEvent.click(toggle)
    expect(editor).toHaveAttribute('data-overflow', 'scroll')
    send()
    expect(onEditResend).toHaveBeenCalledWith(0, 't1', 'Fix this:\r\n```py\r\nx = 10\r\ny = 2\r\n```\r\nthanks')
  })

  it('wrap from the start when the chat already wraps its code blocks', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ codeWrap: 'wrap' }))
    mount()
    edit()
    expect(codeEditors()[0]).toHaveAttribute('data-overflow', 'wrap')
    expect(wrapToggles()[0]).toHaveAttribute('aria-pressed', 'true')
  })

  it('wrap by default in a prose fence, as its read-only block does', () => {
    mount({ content: '```md\nwords\n```\n```py\nx\n```' })
    edit()
    expect(codeEditors().map(e => e.getAttribute('data-overflow'))).toEqual(['wrap', 'scroll'])
  })

  it('share one choice with every editor and with the code blocks in the transcript', () => {
    mount({ content: '```py\nx\n```\n```js\ny\n```' })
    edit()
    fireEvent.click(wrapToggles()[0])
    expect(codeEditors().map(e => e.getAttribute('data-overflow'))).toEqual(['wrap', 'wrap'])
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    for (const toggle of screen.getAllByTestId('code-block-wrap-toggle')) expect(toggle).toHaveAttribute('aria-pressed', 'true')
  })

  it('still wrap, and say the choice lasts only until a reload, when the storage refuses it', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage disabled') })
    try {
      mount()
      edit()
      fireEvent.click(wrapToggles()[0])
      expect(codeEditors()[0]).toHaveAttribute('data-overflow', 'wrap')
      expect(screen.getByRole('alert')).toHaveTextContent("Couldn't save the line wrap choice in this browser. It applies until you reload.")
      fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
      expect(screen.queryByRole('alert')).toBeNull()
    } finally {
      setItem.mockRestore()
    }
  })
})
