import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createRef, useState } from 'react'
import type { MutableRefObject, RefObject } from 'react'
import { $createRangeSelection, $getRoot, $getSelection, $isRangeSelection, $setSelection, type ElementNode, CAN_REDO_COMMAND, CAN_UNDO_COMMAND, COMMAND_PRIORITY_LOW, CONTROLLED_TEXT_INSERTION_COMMAND, COPY_COMMAND, KEY_ARROW_DOWN_COMMAND, KEY_ARROW_UP_COMMAND, KEY_BACKSPACE_COMMAND, KEY_DELETE_COMMAND, KEY_ENTER_COMMAND, KEY_MODIFIER_COMMAND, INSERT_LINE_BREAK_COMMAND, PASTE_COMMAND, REDO_COMMAND, UNDO_COMMAND, type LexicalCommand, type LexicalEditor } from 'lexical'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LexicalComposerInput from '../components/LexicalComposerInput'
import { IS_MAC } from '../hooks/useKeyboardShortcuts'
import type { ComposerControl } from '../components/composerControl'
import type { PromptHistoryItem } from '../components/composerPromptHistory'
import type { HeldPromptRecall, HeldRecall, HeldRecallReplay } from '../components/chat-input/heldPromptRecall'
import { expandAll, formatToken, type PasteBlock } from '../utils/pasteTokens'
import { quoteIntoDraft } from '../chat-core/composer/quoteDraft'
import { FENCED_PYTHON, PYTHON_PASTE } from './codePasteSamples'
import { loadChatConfig, saveChatConfig } from '../pages/chat/ChatSettings'
import { focusComposerElement } from '../pages/chat/composerFocus'

const block: PasteBlock = {
  id: 'paste-1',
  seq: 1,
  lines: 4,
  content: 'alpha\nbeta\ngamma\ndelta',
}
const legacyPasteToken = '[ Paste #1 · 4 lines ]'
const newerPaste: PasteBlock = { id: '', seq: 1, lines: 4, content: 'newer\npaste\nblock\ncontent' }
const olderPaste: PasteBlock = { id: '', seq: 1, lines: 4, content: 'older\npaste\nblock\ncontent' }

it('uses plaintext bidi for newline-separated mixed-script paragraphs without rewriting text', async () => {
  const value = 'שלום @agent (123)\nEnglish שלום\n123 — עברית'
  render(<ControlledHost initial={value} />)
  const input = screen.getByRole('textbox', { name: 'Message input' })
  await waitFor(() => {
    const paragraphs = input.querySelectorAll('p')
    expect(Array.from(paragraphs, p => p.getAttribute('dir'))).toEqual(['auto'])
    expect(paragraphs[0]).toHaveClass('[unicode-bidi:plaintext]', 'text-start')
    expect(input.querySelectorAll('br')).toHaveLength(2)
    expect(screen.getByTestId('value').textContent).toBe(value)
  })
})

async function dispatchAtEnd<T>(editor: LexicalEditor, command: LexicalCommand<T>, payload: T) {
  act(() => { editor.update(() => $getRoot().selectEnd(), { discrete: true }) })
  await new Promise<void>(resolve => setTimeout(resolve, 0))
  // Lexical commits a dispatched command's update in a microtask: flush it inside act.
  await act(async () => { editor.dispatchCommand(command, payload) })
}

/** Selects from two characters into the draft's first text to three into its last. */
function selectPartOfDraft(editor: LexicalEditor) {
  act(() => {
    editor.update(() => {
      const paragraph = $getRoot().getFirstChildOrThrow()
      const first = paragraph.getFirstChildOrThrow()
      const last = paragraph.getLastChildOrThrow()
      first.select(2, 2)
      const selection = $getSelection()
      if (!$isRangeSelection(selection)) throw new Error('range selection expected')
      selection.focus.set(last.getKey(), 3, 'text')
    }, { discrete: true })
  })
}

function ControlledHost({
  initial = '',
  initialBlocks = [] as PasteBlock[],
  onSend = vi.fn(),
  editorRef,
  controlRef,
  onUploadFiles,
  onSelectionChange,
  sentMessages,
  historyScope,
  heldRecall,
  showFullPastes,
  readOnly,
  onEditLastRequest,
  onMentionKey,
  onEndUndoBurst,
}: {
  initial?: string
  initialBlocks?: PasteBlock[]
  onSend?: () => void
  editorRef?: RefObject<LexicalEditor | null>
  controlRef?: MutableRefObject<ComposerControl | null>
  onUploadFiles?: (files: File[]) => void
  onSelectionChange?: (selection: { start: number; end: number }) => void
  /** Prompt texts (the host wraps each one as an id-less history entry) or entries. */
  sentMessages?: Array<string | PromptHistoryItem>
  historyScope?: string
  heldRecall?: HeldPromptRecall
  showFullPastes?: boolean
  readOnly?: boolean
  onEditLastRequest?: () => void
  onMentionKey?: (text: string, selStart: number, selEnd: number, key: string, mods: { meta: boolean; ctrl: boolean; alt: boolean; shift: boolean }) => { value: string; caret: number } | null
  onEndUndoBurst?: () => void
}) {
  const [value, setValue] = useState(initial)
  const [blocks, setBlocks] = useState(initialBlocks)
  const [own, setOwn] = useState<boolean>()
  return (
    <>
      <LexicalComposerInput
        value={value}
        blocks={blocks}
        onChange={(next, byPerson) => { setValue(next); setOwn(byPerson) }}
        onBlocksChange={setBlocks}
        showFullPastes={showFullPastes}
        readOnly={readOnly}
        onSend={onSend}
        ariaLabel="Message input"
        placeholder="Write a message"
        editorRef={editorRef}
        controlRef={controlRef}
        onUploadFiles={onUploadFiles}
        onSelectionChange={onSelectionChange}
        sentMessages={sentMessages?.map(m => (typeof m === 'string' ? { text: m } : m))}
        historyScope={historyScope}
        heldRecall={heldRecall}
        onEditLastRequest={onEditLastRequest}
        onMentionKey={onMentionKey}
        onEndUndoBurst={onEndUndoBurst}
      />
      <output data-testid="value" data-own={own}>{value}</output>
      <output data-testid="blocks">{JSON.stringify(blocks)}</output>
    </>
  )
}

describe('LexicalComposerInput', () => {
  beforeEach(() => {
    vi.useRealTimers()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('hydrates canonical markers as true inline non-editable chips', () => {
    render(<ControlledHost initial={`before ${formatToken(block)} after`} initialBlocks={[block]} />)
    const chip = screen.getByTestId('paste-token-1')
    expect(chip).toHaveTextContent('Paste #1 · 4 lines')
    expect(chip).not.toHaveTextContent('[ Paste')
    expect(chip).toHaveAttribute('contenteditable', 'false')
    expect(screen.getByRole('textbox')).toHaveAttribute('data-lexical-composer')
  })

  it('reports ordinary typing through the controlled value contract', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    await dispatchAtEnd(editorRef.current!, CONTROLLED_TEXT_INSERTION_COMMAND, 'hello')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hello'))
    expect(screen.getByTestId('value')).toHaveAttribute('data-own', 'true')
  })

  it('collapses a large paste into the canonical marker and PasteBlock sidecar', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const payload = 'one\ntwo\nthree\nfour'
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: { getData: (type: string) => type === 'text/plain' ? payload : '', types: ['text/plain'] },
    })
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, event)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toMatch(/\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 4 lines \]/))
    expect(screen.getByTestId('blocks').textContent).toContain(payload.replaceAll('\n', '\\n'))
    expect(screen.getByTestId('paste-token-1')).toBeInTheDocument()
  })

  it('anchors the preview to the real Lexical node element', async () => {
    vi.useFakeTimers()
    render(<ControlledHost initial={formatToken(block)} initialBlocks={[block]} />)
    const chip = screen.getByTestId('paste-token-1')
    const host = chip.parentElement as HTMLElement
    const rect = { left: 42, top: 18, right: 142, bottom: 38, width: 100, height: 20, x: 42, y: 18, toJSON: () => ({}) }
    vi.spyOn(host, 'getBoundingClientRect').mockReturnValue(rect as DOMRect)
    fireEvent.pointerEnter(chip, { pointerType: 'mouse' })
    await act(async () => { await vi.advanceTimersByTimeAsync(300) })
    const preview = screen.getByTestId('lexical-paste-preview-1')
    expect(preview).toHaveStyle({ left: '42px', top: '42px' })
  })

  it('a touch tap does not open the preview on hover; the tap itself toggles it', async () => {
    vi.useFakeTimers()
    render(<ControlledHost initial={formatToken(block)} initialBlocks={[block]} />)
    const chip = screen.getByTestId('paste-token-1')
    fireEvent.pointerEnter(chip, { pointerType: 'touch' })
    fireEvent.mouseEnter(chip)
    await act(async () => { await vi.advanceTimersByTimeAsync(300) })
    expect(screen.queryByTestId('lexical-paste-preview-1')).toBeNull()
    fireEvent.click(chip)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('lexical-paste-preview-1')).toBeInTheDocument()
  })

  it('keyboard focus still previews', async () => {
    vi.useFakeTimers()
    render(<ControlledHost initial={formatToken(block)} initialBlocks={[block]} />)
    fireEvent.focus(screen.getByTestId('paste-token-1'))
    await act(async () => { await vi.advanceTimersByTimeAsync(300) })
    expect(screen.getByTestId('lexical-paste-preview-1')).toBeInTheDocument()
  })

  it('applies parent-driven controlled value and sidecar updates', async () => {
    const { rerender } = render(
      <LexicalComposerInput
        value="plain"
        blocks={[]}
        onChange={vi.fn()}
        onBlocksChange={vi.fn()}
        onSend={vi.fn()}
        ariaLabel="Message input"
        placeholder="Write a message"
      />,
    )
    rerender(
      <LexicalComposerInput
        value={formatToken(block)}
        blocks={[block]}
        onChange={vi.fn()}
        onBlocksChange={vi.fn()}
        onSend={vi.fn()}
        ariaLabel="Message input"
        placeholder="Write a message"
      />,
    )
    expect(await screen.findByTestId('paste-token-1')).toBeInTheDocument()
  })

  it('keeps the caret in the text when the host replaces the value, so the next typed text adds no blank lines', async () => {
    const editorRef = createRef<LexicalEditor>()
    function QuoteHost() {
      const [value, setValue] = useState('')
      return (
        <>
          <LexicalComposerInput value={value} blocks={[]} onChange={setValue} onBlocksChange={vi.fn()} onSend={vi.fn()} ariaLabel="Message input" placeholder="Write a message" editorRef={editorRef} />
          <button onClick={() => setValue(prev => quoteIntoDraft(prev, 'a quoted line'))}>Quote</button>
          <output data-testid="value">{JSON.stringify(value)}</output>
        </>
      )
    }
    render(<QuoteHost />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const editor = editorRef.current!
    // The user has typed, so the editor holds a caret when the quote arrives.
    await dispatchAtEnd(editor, CONTROLLED_TEXT_INSERTION_COMMAND, 'first comment')
    fireEvent.click(screen.getByRole('button', { name: 'Quote' }))
    const quoted = 'first comment\n\n> a quoted line\n\n'
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(JSON.stringify(quoted)))
    // Typed without moving the caret first: a caret left on the root would put
    // this text in a second paragraph, which reads back as two more newlines.
    act(() => { editor.dispatchCommand(CONTROLLED_TEXT_INSERTION_COMMAND, 'second comment') })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(JSON.stringify(quoted + 'second comment')))
    expect(editor.getEditorState().read(() => $getRoot().getChildrenSize())).toBe(1)
  })

  it('does not give a caret to an editor that had none when the host replaces the value', async () => {
    const editorRef = createRef<LexicalEditor>()
    const props = { blocks: [], onChange: vi.fn(), onBlocksChange: vi.fn(), onSend: vi.fn(), ariaLabel: 'Message input', placeholder: 'Write a message', editorRef }
    const { rerender } = render(<LexicalComposerInput value="plain" {...props} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    rerender(<LexicalComposerInput value="pushed by the host" {...props} />)
    expect(editorRef.current!.getEditorState().read(() => $getSelection())).toBeNull()
  })

  // A selection Quote reaches an editor that holds no caret, then the shared
  // focus helper reveals the composer. The next typed text belongs on the
  // Quote's blank line, below any text the draft already held.
  it.each([
    ['an empty draft', ''],
    ['a draft that already held text', 'PRE'],
  ])('focusing after a Quote into %s types below the quote', async (_, before) => {
    const editorRef = createRef<LexicalEditor>()
    function QuoteHost() {
      const [value, setValue] = useState(before)
      return (
        <>
          <LexicalComposerInput value={value} blocks={[]} onChange={setValue} onBlocksChange={vi.fn()} onSend={vi.fn()} ariaLabel="Message input" placeholder="Write a message" editorRef={editorRef} />
          <button onClick={() => setValue(prev => quoteIntoDraft(prev, 'selected text'))}>Quote</button>
          <output data-testid="value">{JSON.stringify(value)}</output>
        </>
      )
    }
    render(<QuoteHost />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const editor = editorRef.current!
    expect(editor.getEditorState().read(() => $getSelection())).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Quote' }))
    const quoted = quoteIntoDraft(before, 'selected text')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(JSON.stringify(quoted)))
    act(() => { focusComposerElement(screen.getByRole('textbox', { name: 'Message input' })) })
    await act(async () => { editor.dispatchCommand(CONTROLLED_TEXT_INSERTION_COMMAND, 'XYZ') })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(JSON.stringify(`${quoted}XYZ`)))
  })

  it('copies and cuts selected paste chips as expanded text', async () => {
    const user = userEvent.setup()
    render(<ControlledHost initial={formatToken(block)} initialBlocks={[block]} />)
    const chip = screen.getByTestId('paste-token-1')
    await user.click(chip)
    const clipboard = { setData: vi.fn() }
    fireEvent.copy(screen.getByRole('textbox'), { clipboardData: clipboard })
    expect(clipboard.setData).toHaveBeenCalledWith('text/plain', block.content)
    fireEvent.cut(screen.getByRole('textbox'), { clipboardData: clipboard })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(''))
    expect(screen.getByTestId('blocks')).toHaveTextContent('[]')
  })

  it('deletes a selected paste chip atomically', async () => {
    const user = userEvent.setup()
    render(<ControlledHost initial={`x${formatToken(block)}y`} initialBlocks={[block]} />)
    await user.click(screen.getByTestId('paste-token-1'))
    await user.keyboard('{Backspace}')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('xy'))
    expect(screen.queryByTestId('paste-token-1')).not.toBeInTheDocument()
  })

  // #23148: the Lexical composer (reached via Style Markdown While Typing) must
  // expand a collapsed paste on double-click, matching the textarea composer.
  it('expands a paste chip to its full text on double-click and drops the block', async () => {
    render(<ControlledHost initial={`x${formatToken(block)}y`} initialBlocks={[block]} />)
    fireEvent.doubleClick(screen.getByTestId('paste-token-1'))
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`x${block.content}y`))
    expect(screen.queryByTestId('paste-token-1')).not.toBeInTheDocument()
    expect(screen.getByTestId('blocks')).toHaveTextContent('[]')
  })

  // A real double-click is click, click, dblclick: userEvent.dblClick sends the
  // whole sequence, so each click handler runs before the dblclick one does.
  // While read-only, none of them may touch the editor state.
  it('does not change the editor on a real double-click while read-only', async () => {
    const user = userEvent.setup()
    const editorRef = createRef<LexicalEditor>()
    const { rerender } = render(
      <ControlledHost initial={`x${formatToken(block)}y`} initialBlocks={[block]} editorRef={editorRef} />,
    )
    rerender(
      <ControlledHost initial={`x${formatToken(block)}y`} initialBlocks={[block]} editorRef={editorRef} readOnly />,
    )
    await waitFor(() => expect(editorRef.current?.isEditable()).toBe(false))
    const chip = screen.getByTestId('paste-token-1')
    const blocksBefore = screen.getByTestId('blocks').textContent
    const updateSpy = vi.spyOn(editorRef.current!, 'update')
    await user.dblClick(chip)
    expect(updateSpy).not.toHaveBeenCalled()
    expect(screen.getByTestId('value').textContent).toBe(`x${formatToken(block)}y`)
    expect(screen.getByTestId('blocks').textContent).toBe(blocksBefore)
    expect(blocksBefore).toContain(block.id)
    expect(screen.getByTestId('paste-token-1')).toBeInTheDocument()
  })

  it('keeps the read-only editor focusable so keys can still stop or send a capture', async () => {
    const editorRef = createRef<LexicalEditor>()
    const { rerender } = render(<ControlledHost initial="hello" editorRef={editorRef} />)
    const root = screen.getByLabelText('Message input')
    expect(root).not.toHaveAttribute('tabindex')
    rerender(<ControlledHost initial="hello" editorRef={editorRef} readOnly />)
    await waitFor(() => expect(editorRef.current?.isEditable()).toBe(false))
    expect(root).toHaveAttribute('tabindex', '0')
    act(() => root.focus())
    expect(document.activeElement).toBe(root)
  })

  it('a single click on a paste chip still only selects it, never expands', async () => {
    const user = userEvent.setup()
    render(<ControlledHost initial={`x${formatToken(block)}y`} initialBlocks={[block]} />)
    await user.click(screen.getByTestId('paste-token-1'))
    expect(screen.getByTestId('paste-token-1')).toBeInTheDocument()
    expect(screen.getByTestId('value').textContent).toBe(`x${formatToken(block)}y`)
  })

  // #18186: the Lexical composer must delete a staged @mention as one atomic
  // unit, matching the textarea composer (#17929). The editor hands the flat
  // text + flat selection to the shared `onMentionKey` handler (mentionKeyEdit)
  // and applies the whole-value result. These exercise the wiring + the
  // range-removal/caret application; mentionKeyEdit's own span logic is covered
  // by the textarea/fileTokens suites. The stub below reproduces exactly what
  // mentionKeyEdit returns for the single staged mention `@src/main.ts`.
  describe('atomic staged-mention delete (#18186)', () => {
    const MENTION = '@src/main.ts'
    // A faithful one-mention stand-in for mentionKeyEdit: find the mention span,
    // and for a Backspace/Delete on/next to it (or a selection overlapping it)
    // return the text with the whole mention (and one adjacent space) removed.
    // The word-delete chord (Ctrl/Alt, not Cmd) deletes the adjacent mention
    // whole and also eats whitespace between the caret and the token, mirroring
    // the real mentionKeyEdit's `wordDelete` branch.
    const mentionKeyEditForSrcMain = (
      text: string, selStart: number, selEnd: number, key: string,
      mods: { meta: boolean; ctrl: boolean; alt: boolean; shift: boolean },
    ): { value: string; caret: number } | null => {
      if (key !== 'Backspace' && key !== 'Delete') return null
      if (key === 'Delete' && mods.shift && selStart !== selEnd) return null
      const wordDelete = (mods.alt || mods.ctrl) && !mods.meta
      if (mods.meta) return null
      if (!wordDelete && (mods.alt || mods.ctrl)) return null
      const at = text.indexOf(MENTION)
      if (at < 0) return null
      const end = at + MENTION.length
      const hasSelection = selStart !== selEnd
      const onlySpaceBetween = (a: number, b: number) => {
        for (let i = a; i < b; i++) if (text[i] !== ' ' && text[i] !== '\t') return false
        return true
      }
      const take = hasSelection
        ? selStart < end && selEnd > at
        : wordDelete
          ? key === 'Backspace'
            ? (selStart > at && selStart <= end) || (selStart > end && onlySpaceBetween(end, selStart))
            : (selStart >= at && selStart < end) || (selStart < at && onlySpaceBetween(selStart, at))
          : key === 'Backspace'
            ? selStart > at && selStart <= end
            : selStart >= at && selStart < end
      if (!take) return null
      if (!hasSelection && wordDelete) {
        if (key === 'Backspace' && selStart > end) {
          return { value: text.slice(0, at) + text.slice(selStart), caret: at }
        }
        if (key === 'Delete' && selStart < at) {
          return { value: text.slice(0, selStart) + text.slice(end), caret: selStart }
        }
      }
      let s = hasSelection ? Math.min(selStart, at) : at
      let e = hasSelection ? Math.max(selEnd, end) : end
      if (e < text.length && text[e] === ' ') e++
      else if (s > 0 && text[s - 1] === ' ') s--
      return { value: text.slice(0, s) + text.slice(e), caret: s }
    }

    const setCaret = async (controlRef: MutableRefObject<ComposerControl | null>, pos: number) => {
      await waitFor(() => expect(controlRef.current).not.toBeNull())
      act(() => controlRef.current!.setSelection(pos, pos, { focus: true }))
    }

    it('Backspace with the caret just past a mention removes the whole mention and its chip would unstage', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      // Caret immediately after `@src/main.ts` (index 3 + 12 == 15).
      await setCaret(controlRef, 3 + MENTION.length)
      const event = new KeyboardEvent('keydown', { key: 'Backspace', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_BACKSPACE_COMMAND, event) })
      // The whole mention (and one adjacent space) is gone — never the
      // half-reference `@src/main.t` a one-character delete would leave.
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
    })

    it('Backspace with the caret inside a mention removes it whole', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 3 + 6) // mid-mention
      const event = new KeyboardEvent('keydown', { key: 'Backspace', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_BACKSPACE_COMMAND, event) })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
    })

    it('Delete with the caret just before a mention removes it whole', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 3) // at the `@`
      const event = new KeyboardEvent('keydown', { key: 'Delete', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_DELETE_COMMAND, event) })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
    })

    it('a selection overlapping a mention removes the whole mention, not a fragment', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      // Select from inside "hi " across into the middle of the mention.
      await waitFor(() => expect(controlRef.current).not.toBeNull())
      act(() => controlRef.current!.setSelection(1, 3 + 6, { focus: true }))
      const event = new KeyboardEvent('keydown', { key: 'Backspace', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_BACKSPACE_COMMAND, event) })
      // "h" + (the selection, the whole mention, and its trailing space all
      // consumed) -> "hthere" — never a fragment like "h @src/main."
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hthere'))
    })

    it('a Backspace that touches no staged mention leaves the mention intact (handler declines)', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hello ${MENTION}`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 5) // after "hello", nowhere near the mention
      const event = new KeyboardEvent('keydown', { key: 'Backspace', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_BACKSPACE_COMMAND, event) })
      // The mention handler returns null and does NOT remove the mention: a
      // delete away from any staged mention is an ordinary edit the editor's
      // own delete owns (jsdom does not simulate that native one-char delete on
      // a dispatched command, so the value is simply left untouched here).
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(`hello ${MENTION}`))
    })

    it('ends the undo burst before removing the mention, so Ctrl+Z does not swallow prior typing', async () => {
      // The structural delete must get its own undo step: without ending the
      // host's typing burst, a short mention deleted within the burst window
      // merges into the current typing snapshot and one Ctrl+Z would undo both
      // the mention and the text typed just before it (Opus 5.5 / GPT review).
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const onEndUndoBurst = vi.fn()
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} onEndUndoBurst={onEndUndoBurst} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 3 + MENTION.length)
      const event = new KeyboardEvent('keydown', { key: 'Backspace', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_BACKSPACE_COMMAND, event) })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
      expect(onEndUndoBurst).toHaveBeenCalledTimes(1)
    })

    // Points below drive the editor with REAL keydowns on the content-editable
    // (fireEvent.keyDown), not a hand-dispatched KEY_BACKSPACE_COMMAND, so
    // Lexical 0.50.0's own keydown shortcut table runs and maps each chord to
    // the command this file now registers on: a word-delete chord (Alt/Ctrl +
    // Backspace/Delete) -> DELETE_WORD_COMMAND, a plain or forward delete ->
    // DELETE_CHARACTER_COMMAND. A test that only dispatched KEY_BACKSPACE_COMMAND
    // would skip that table and stay green even if the registration missed the
    // chord (the gap finding 1 closed).
    const editable = () => screen.getByRole('textbox')
    // Lexical's word-delete chord is Option (altKey) on Apple and Ctrl elsewhere
    // (its CONTROL_OR_ALT mask, derived from navigator.platform at import). The
    // editor's own IS_MAC reads the same platform in this process, so firing this
    // modifier matches whatever Lexical routes to DELETE_WORD_COMMAND on the
    // running platform — the Linux CI runner (Ctrl) and a mac dev box (Alt) both.
    const wordDeleteMod = IS_MAC ? { altKey: true } : { ctrlKey: true }

    it('word-delete chord just past a mention removes the whole mention (DELETE_WORD_COMMAND backward)', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 3 + MENTION.length)
      // Alt+Backspace on mac / Ctrl+Backspace elsewhere -> DELETE_WORD_COMMAND(isBackward=true).
      fireEvent.keyDown(editable(), { key: 'Backspace', ...wordDeleteMod })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
    })

    it('word-delete chord just before a mention removes the whole mention (DELETE_WORD_COMMAND forward)', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 3) // at the `@`
      // Alt+Delete on mac / Ctrl+Delete elsewhere -> DELETE_WORD_COMMAND(isBackward=false).
      fireEvent.keyDown(editable(), { key: 'Delete', ...wordDeleteMod })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
    })

    it('a plain Backspace keydown inside a mention removes it whole via DELETE_CHARACTER_COMMAND', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 3 + MENTION.length)
      // Plain Backspace -> KEY_BACKSPACE_COMMAND -> DELETE_CHARACTER_COMMAND(true).
      fireEvent.keyDown(editable(), { key: 'Backspace' })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
    })

    // #35447: the read-only twin of the keydown above. A read-only editor is
    // not editable, and Lexical dispatches no key command then, so neither the
    // mention handler nor any other key edit reaches the draft.
    it('a plain Backspace keydown inside a mention leaves it alone while read-only (#35447)', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const onMentionKey = vi.fn(mentionKeyEditForSrcMain)
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={onMentionKey} readOnly />)
      await waitFor(() => expect(editorRef.current?.isEditable()).toBe(false))
      await setCaret(controlRef, 3 + MENTION.length)
      fireEvent.keyDown(editable(), { key: 'Backspace' })
      expect(onMentionKey).not.toHaveBeenCalled()
      expect(screen.getByTestId('value').textContent).toBe(initial)
    })

    it('a plain Delete keydown just before a mention removes it whole via DELETE_CHARACTER_COMMAND', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await setCaret(controlRef, 3) // at the `@`
      // Plain Delete -> KEY_DELETE_COMMAND -> DELETE_CHARACTER_COMMAND(false).
      fireEvent.keyDown(editable(), { key: 'Delete' })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there'))
    })

    it('a plain Backspace keydown away from any mention deletes exactly one character (no over-delete)', async () => {
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      // Mention first so onMentionKey is wired; the caret sits in plain text
      // far from it, so the handler declines and Lexical's own character delete
      // runs — removing exactly one character, never spilling into the mention.
      const initial = `${MENTION} hello`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      // Caret just after the "o" of "hello" (end of value), away from the mention.
      await setCaret(controlRef, initial.length)
      fireEvent.keyDown(editable(), { key: 'Backspace' })
      // Exactly one char gone: "hello" -> "hell"; the mention is untouched.
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(`${MENTION} hell`))
    })

    it('one undo restores the whole mention as a unit; a second undo then reverts the earlier typing', async () => {
      // The user-facing promise of the atomic delete + endUndoBurst: one Ctrl+Z
      // brings the mention back whole and does NOT also undo the text typed just
      // before it. endUndoBurst is wired to the host's history commit so the
      // delete lands in its own undo step.
      const editorRef = createRef<LexicalEditor>()
      const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
      // Host wiring: the composer is controlled, so reproduce the real end-undo
      // seam by committing the current editor state as a discrete snapshot
      // before the structural delete, exactly as the production host does.
      const initial = `hi ${MENTION} there`
      render(<ControlledHost initial={initial} editorRef={editorRef} controlRef={controlRef} onMentionKey={mentionKeyEditForSrcMain} onEndUndoBurst={() => {}} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      // Type a character so there is a prior typing step for the second undo to
      // reach: append " x" at the end.
      await setCaret(controlRef, initial.length)
      await dispatchAtEnd(editorRef.current!, CONTROLLED_TEXT_INSERTION_COMMAND, ' x')
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(`hi ${MENTION} there x`))
      // Delete the mention atomically with a real Backspace keydown.
      await setCaret(controlRef, 3 + MENTION.length)
      fireEvent.keyDown(editable(), { key: 'Backspace' })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hi there x'))
      // One undo brings the whole mention back — not a single character.
      act(() => { editorRef.current!.dispatchCommand(UNDO_COMMAND, undefined) })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(`hi ${MENTION} there x`))
      // A second undo reverts the earlier typing, not the mention.
      act(() => { editorRef.current!.dispatchCommand(UNDO_COMMAND, undefined) })
      await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(`hi ${MENTION} there`))
    })
  })

  it('supports undo and redo through Lexical history', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    let canUndo = false
    let canRedo = false
    const unregisterUndo = editorRef.current!.registerCommand(CAN_UNDO_COMMAND, value => { canUndo = value; return false }, COMMAND_PRIORITY_LOW)
    const unregisterRedo = editorRef.current!.registerCommand(CAN_REDO_COMMAND, value => { canRedo = value; return false }, COMMAND_PRIORITY_LOW)
    await dispatchAtEnd(editorRef.current!, CONTROLLED_TEXT_INSERTION_COMMAND, 'hello')
    await waitFor(() => expect(canUndo).toBe(true))
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hello'))
    act(() => { editorRef.current!.dispatchCommand(UNDO_COMMAND, undefined) })
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(''))
    await waitFor(() => expect(canRedo).toBe(true))
    act(() => { editorRef.current!.dispatchCommand(REDO_COMMAND, undefined) })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('hello'))
    unregisterUndo()
    unregisterRedo()
  })

  it('copies a mixed partial range without mutating editor content or history', async () => {
    const editorRef = createRef<LexicalEditor>()
    const initial = `before ${formatToken(block)} after`
    render(<ControlledHost initial={initial} initialBlocks={[block]} editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    let canUndo = false
    const unregisterUndo = editorRef.current!.registerCommand(
      CAN_UNDO_COMMAND,
      value => { canUndo = value; return false },
      COMMAND_PRIORITY_LOW,
    )
    selectPartOfDraft(editorRef.current!)
    const clipboard = { setData: vi.fn() }
    const event = new Event('copy', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', { value: clipboard })
    await act(async () => { editorRef.current!.dispatchCommand(COPY_COMMAND, event) })
    expect(clipboard.setData).toHaveBeenCalledWith('text/plain', `fore ${block.content} af`)
    expect(screen.getByTestId('value')).toHaveTextContent(initial)
    expect(canUndo).toBe(false)
    unregisterUndo()
  })

  it.each([
    ['two plain lines', 'first line\nsecond line', [], 'rst line\nsec'],
    ['a paste chip', `before ${formatToken(block)} after`, [block], `fore ${block.content} af`],
  ])('keeps undone text ready to redo after copying across %s', async (_case, initial, initialBlocks, copied) => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost initial={initial} initialBlocks={initialBlocks} editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    await dispatchAtEnd(editorRef.current!, CONTROLLED_TEXT_INSERTION_COMMAND, ' typed')
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`${initial} typed`))
    act(() => { editorRef.current!.dispatchCommand(UNDO_COMMAND, undefined) })
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(initial))
    selectPartOfDraft(editorRef.current!)
    const clipboard = { setData: vi.fn() }
    const event = new Event('copy', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', { value: clipboard })
    await act(async () => { editorRef.current!.dispatchCommand(COPY_COMMAND, event) })
    expect(clipboard.setData).toHaveBeenCalledWith('text/plain', copied)
    act(() => { editorRef.current!.dispatchCommand(REDO_COMMAND, undefined) })
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`${initial} typed`))
  })

  describe('copying a chip writes the text the draft sends', () => {
    const fenced: PasteBlock = { id: 'paste-f', seq: 2, lines: 14, content: FENCED_PYTHON }

    async function copyAll(initial: string, blocks: PasteBlock[]): Promise<string> {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost initial={initial} initialBlocks={blocks} editorRef={editorRef} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      act(() => {
        editorRef.current!.update(() => {
          const paragraph = $getRoot().getFirstChildOrThrow<ElementNode>()
          paragraph.select(0, paragraph.getChildrenSize())
        }, { discrete: true })
      })
      const clipboard = { setData: vi.fn() }
      const event = new Event('copy', { cancelable: true }) as ClipboardEvent
      Object.defineProperty(event, 'clipboardData', { value: clipboard })
      await act(async () => { editorRef.current!.dispatchCommand(COPY_COMMAND, event) })
      return clipboard.setData.mock.calls.at(-1)?.[1] as string
    }

    it.each([
      ['after text', `Why?${formatToken(fenced)}`],
      ['between text', `see ${formatToken(fenced)} please`],
    ])('copies a fenced chip %s as the wire text', async (_case, initial) => {
      const copied = await copyAll(initial, [fenced])
      expect(copied).toBe(expandAll(initial, [fenced]))
      expect(copied).toContain(`\n${FENCED_PYTHON}`)
    })

    it('copies a prose chip between text unchanged', async () => {
      expect(await copyAll(`see ${formatToken(block)} please`, [block])).toBe(`see ${block.content} please`)
    })
  })

  it('does not send when Enter commits an IME composition', async () => {
    const onSend = vi.fn()
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost initial="draft" onSend={onSend} editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const event = new KeyboardEvent('keydown', { key: 'Enter' })
    Object.defineProperties(event, { isComposing: { value: true }, keyCode: { value: 229 } })
    act(() => { editorRef.current!.dispatchCommand(KEY_ENTER_COMMAND, event) })
    expect(onSend).not.toHaveBeenCalled()
    expect(screen.getByTestId('value')).toHaveTextContent('draft')
  })

  it('does not send on the WebKit commit Enter that lands after compositionend', async () => {
    // On WebKit the keydown that COMMITS a candidate arrives AFTER
    // `compositionend` with `isComposing` already false, so the native flags
    // alone cannot identify it — only the shared post-composition latch can.
    vi.useFakeTimers()
    try {
      const onSend = vi.fn()
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost initial="draft" onSend={onSend} editorRef={editorRef} />)
      expect(editorRef.current).not.toBeNull()
      const root = editorRef.current!.getRootElement()!
      fireEvent.compositionStart(root)
      fireEvent.compositionEnd(root)
      const commitEnter = new KeyboardEvent('keydown', { key: 'Enter', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_ENTER_COMMAND, commitEnter) })
      expect(onSend).not.toHaveBeenCalled()
      // Past the post-composition window the same keystroke is a real send.
      act(() => { vi.advanceTimersByTime(60) })
      const plainEnter = new KeyboardEvent('keydown', { key: 'Enter', cancelable: true })
      act(() => { editorRef.current!.dispatchCommand(KEY_ENTER_COMMAND, plainEnter) })
      expect(onSend).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('exposes canonical selection offsets across paste-token nodes', async () => {
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const onSelectionChange = vi.fn()
    const initial = `before ${formatToken(block)} after`
    render(
      <ControlledHost
        initial={initial}
        initialBlocks={[block]}
        controlRef={controlRef}
        onSelectionChange={onSelectionChange}
      />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(2, initial.length - 2, { focus: true }))
    expect(controlRef.current!.getSelection()).toEqual({ start: 2, end: initial.length - 2 })
    await waitFor(() => expect(onSelectionChange).toHaveBeenCalledWith({
      start: 2,
      end: initial.length - 2,
    }))
    expect(screen.getByRole('textbox')).toHaveFocus()
  })

  it('prefers text/plain over incidental clipboard images and never imports rich HTML', async () => {
    const editorRef = createRef<LexicalEditor>()
    const onUploadFiles = vi.fn()
    render(<ControlledHost editorRef={editorRef} onUploadFiles={onUploadFiles} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const image = new File(['px'], 'image.png', { type: 'image/png' })
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: {
        types: ['text/plain', 'text/html', 'Files'],
        items: [{ kind: 'file', type: 'image/png', getAsFile: () => image }],
        getData: (type: string) => type === 'text/plain' ? 'plain text' : '<b>rich</b>',
      },
    })
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, event)
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('plain text'))
    expect(screen.getByTestId('value')).not.toHaveTextContent('rich')
    expect(onUploadFiles).not.toHaveBeenCalled()
  })

  it('uploads image-only clipboard data instead of inserting editor content', async () => {
    const editorRef = createRef<LexicalEditor>()
    const onUploadFiles = vi.fn()
    render(<ControlledHost editorRef={editorRef} onUploadFiles={onUploadFiles} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const image = new File(['px'], 'photo.png', { type: 'image/png' })
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: {
        types: ['Files'],
        items: [{ kind: 'file', type: 'image/png', getAsFile: () => image }],
        getData: () => '',
      },
    })
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, event)
    expect(onUploadFiles).toHaveBeenCalledWith([image])
    expect(screen.getByTestId('value')).toHaveTextContent('')
  })

  it('normalizes trailing blank lines before creating a paste sidecar', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: {
        types: ['text/plain'],
        items: [],
        getData: () => 'one\ntwo\nthree\nfour\n\n',
      },
    })
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, event)
    await waitFor(() => expect(screen.getByTestId('paste-token-1')).toBeInTheDocument())
    expect(screen.getByTestId('blocks').textContent).toContain('one\\ntwo\\nthree\\nfour')
    expect(screen.getByTestId('blocks').textContent).not.toContain('four\\n\\n')
  })

  it.each([
    ['Ctrl+Shift+V', { key: 'V', code: 'KeyV', ctrlKey: true, shiftKey: true }],
    ['Cmd+Option+Shift+V', { key: '◊', code: 'KeyV', metaKey: true, altKey: true, shiftKey: true }],
  ])('keeps a %s raw paste inline and preserves trailing blanks', async (_chord, init) => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    act(() => {
      editorRef.current!.dispatchCommand(KEY_MODIFIER_COMMAND, new KeyboardEvent('keydown', init))
    })
    const payload = 'one\ntwo\nthree\nfour\n\n'
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: { types: ['text/plain'], items: [], getData: () => payload },
    })
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, event)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(payload))
    expect(screen.getByTestId('blocks')).toHaveTextContent('[]')
    expect(screen.queryByTestId('paste-token-1')).not.toBeInTheDocument()
  })

  it.each([
    ['Cmd+Option+V', { key: '√', code: 'KeyV', metaKey: true, altKey: true }],
    ['Ctrl+Alt+Shift+V', { key: 'V', code: 'KeyV', ctrlKey: true, altKey: true, shiftKey: true }],
  ])('still collapses a large paste after %s', async (_chord, init) => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    act(() => {
      editorRef.current!.dispatchCommand(KEY_MODIFIER_COMMAND, new KeyboardEvent('keydown', init))
    })
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: { types: ['text/plain'], items: [], getData: () => 'one\ntwo\nthree\nfour' },
    })
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, event)
    await waitFor(() => expect(screen.getByTestId('paste-token-1')).toBeInTheDocument())
  })

  it('keeps a large paste inline when showFullPastes is on', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} showFullPastes />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    const payload = 'one\ntwo\nthree\nfour'
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: { types: ['text/plain'], items: [], getData: () => payload },
    })
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, event)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(payload))
    expect(screen.getByTestId('blocks')).toHaveTextContent('[]')
    expect(screen.queryByTestId('paste-token-1')).not.toBeInTheDocument()
  })

  describe('code paste', () => {
    const codePaste = (text: string) => {
      const event = new Event('paste', { cancelable: true }) as ClipboardEvent
      Object.defineProperty(event, 'clipboardData', {
        value: { types: ['text/plain'], items: [], getData: (type: string) => (type === 'text/plain' ? text : '') },
      })
      return event
    }
    const blocks = () => JSON.parse(screen.getByTestId('blocks').textContent ?? '[]') as PasteBlock[]

    it('stores a code paste as a fenced block behind the chip', async () => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(screen.getByTestId('paste-token-1')).toBeInTheDocument())
      expect(blocks()).toEqual([expect.objectContaining({ lines: 14, content: FENCED_PYTHON })])
    })

    describe('with Paste Code as a Code Block off', () => {
      beforeEach(() => {
        localStorage.setItem('mc-chat-config', JSON.stringify({ fencePastedCode: false }))
      })

      it('stores a code paste as plain text behind the chip', async () => {
        const editorRef = createRef<LexicalEditor>()
        render(<ControlledHost editorRef={editorRef} />)
        await waitFor(() => expect(editorRef.current).not.toBeNull())
        await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
        await waitFor(() => expect(screen.getByTestId('paste-token-1')).toBeInTheDocument())
        expect(blocks()).toEqual([expect.objectContaining({ lines: 14, content: PYTHON_PASTE })])
      })

      it('inserts a code paste as plain text when showFullPastes is on', async () => {
        const editorRef = createRef<LexicalEditor>()
        render(<ControlledHost editorRef={editorRef} initial="Why?" showFullPastes />)
        await waitFor(() => expect(editorRef.current).not.toBeNull())
        await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
        await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`Why?${PYTHON_PASTE}`))
        expect(blocks()).toEqual([])
      })
    })

    it('follows Paste Code as a Code Block when it changes after mount', async () => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(blocks()).toEqual([expect.objectContaining({ content: FENCED_PYTHON })]))
      act(() => { saveChatConfig({ ...loadChatConfig(), fencePastedCode: false }) })
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(blocks()).toHaveLength(2))
      expect(blocks()[1]).toEqual(expect.objectContaining({ content: PYTHON_PASTE }))
    })

    it.each([
      ['a clean paste', PYTHON_PASTE],
      ['a paste with trailing blank lines', `${PYTHON_PASTE}\n\n`],
    ])('inserts the fenced text for %s when showFullPastes is on', async (_case, text) => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} initial="Why?" showFullPastes />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(text))
      await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`Why?\n${FENCED_PYTHON}`))
      expect(blocks()).toEqual([])
    })

    it('starts the fenced text on the line the caret is on when that line is empty', async () => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} initial={'Why?\n'} showFullPastes />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`Why?\n${FENCED_PYTHON}`))
    })

    it.each([
      ['text on both sides', 'Why does this fail? It returns False.', 20, `Why does this fail? \n${FENCED_PYTHON}\nIt returns False.`],
      ['the end of a line with text below', 'Why does this fail?\nThanks', 19, `Why does this fail?\n${FENCED_PYTHON}\nThanks`],
    ])('puts the fenced text on lines of its own at %s when showFullPastes is on', async (_case, initial, caret, expected) => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} initial={initial} showFullPastes />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      const editor = editorRef.current!
      act(() => {
        editor.update(() => {
          const node = $getRoot().getAllTextNodes()[0]
          const selection = $createRangeSelection()
          selection.anchor.set(node.getKey(), caret, 'text')
          selection.focus.set(node.getKey(), caret, 'text')
          $setSelection(selection)
          editor.dispatchCommand(PASTE_COMMAND, codePaste(PYTHON_PASTE))
        }, { discrete: true })
      })
      await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(expected))
    })

    it('keeps a paste after a bare quote prefix plain', async () => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} initial="> " showFullPastes />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`> ${PYTHON_PASTE}`))
    })

    it('pastes code as it is after Ctrl+Shift+V', async () => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(blocks()).toEqual([expect.objectContaining({ content: FENCED_PYTHON })]))
      act(() => {
        editorRef.current!.dispatchCommand(KEY_MODIFIER_COMMAND, new KeyboardEvent('keydown', { key: 'V', code: 'KeyV', ctrlKey: true, shiftKey: true }))
      })
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(screen.getByTestId('value').textContent?.endsWith(PYTHON_PASTE) ?? false).toBe(true))
      expect(screen.getByTestId('value').textContent).not.toContain('```')
      expect(blocks()).toHaveLength(1)
    })

    it('one undo takes the fenced paste back out', async () => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} initial="Why?" />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
      await waitFor(() => expect(blocks()).toEqual([expect.objectContaining({ content: FENCED_PYTHON })]))
      act(() => { editorRef.current!.dispatchCommand(UNDO_COMMAND, undefined) })
      await waitFor(() => expect(screen.getByTestId('value').textContent).toBe('Why?'))
    })

    // A closed fence, then text. Points are [text node, offset]: the start of
    // `x = 1` is inside the fence, the end of `after` is past it. The
    // selection is built in the same update as the paste, because jsdom's DOM
    // selection keeps no direction for the editor to read back.
    const draft = '```python\nx = 1\n```\nafter'
    it.each([
      ['a selection that starts inside the fence', ['x = 1', 0], ['after', 5], PYTHON_PASTE],
      ['a backwards selection that starts inside the fence', ['after', 5], ['x = 1', 0], PYTHON_PASTE],
      ['a caret after the closed fence', ['after', 5], ['after', 5], FENCED_PYTHON],
    ] as const)('reads the draft before %s', async (_case, anchor, focus, stored) => {
      const editorRef = createRef<LexicalEditor>()
      render(<ControlledHost editorRef={editorRef} initial={draft} />)
      await waitFor(() => expect(editorRef.current).not.toBeNull())
      const editor = editorRef.current!
      act(() => {
        editor.update(() => {
          const textNode = (text: string) => $getRoot().getAllTextNodes().find(node => node.getTextContent() === text)!
          const selection = $createRangeSelection()
          selection.anchor.set(textNode(anchor[0]).getKey(), anchor[1], 'text')
          selection.focus.set(textNode(focus[0]).getKey(), focus[1], 'text')
          $setSelection(selection)
          editor.dispatchCommand(PASTE_COMMAND, codePaste(PYTHON_PASTE))
        }, { discrete: true })
      })
      await waitFor(() => expect(blocks()).toEqual([expect.objectContaining({ content: stored })]))
    })

    const fencedBlock: PasteBlock = { id: 'paste-code', seq: 1, lines: 14, content: FENCED_PYTHON }
    const fencedToken = formatToken(fencedBlock)
    it.each([
      ['right after text', `Why?${fencedToken}`, `Why?\n${FENCED_PYTHON}`],
      ['mid-line', `See ${fencedToken} please`, `See \n${FENCED_PYTHON}\n please`],
      ['between matching typed fences', `\`\`\`\n${fencedToken}\n\`\`\``, `\`\`\`\n${FENCED_PYTHON}\n\`\`\``],
      ['inside a longer typed fence', `\`\`\`\`markdown\n${fencedToken}\n\`\`\`\``, `\`\`\`\`markdown\n${FENCED_PYTHON}\n\`\`\`\``],
    ])('opens a fenced chip %s the way the textarea does', async (_case, initial, expected) => {
      render(<ControlledHost initial={initial} initialBlocks={[fencedBlock]} />)
      fireEvent.doubleClick(await screen.findByTestId('paste-token-1'))
      await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(expected))
      expect(blocks()).toEqual([])
    })
  })

  it.each(['Enter', ' '])('opens a selected token preview on %s activation', async key => {
    const editorRef = createRef<LexicalEditor>()
    const onSend = vi.fn()
    render(<ControlledHost initial={formatToken(block)} initialBlocks={[block]} editorRef={editorRef} onSend={onSend} />)
    const chip = screen.getByTestId('paste-token-1')
    chip.focus()
    fireEvent.keyDown(chip, { key })
    expect(await screen.findByTestId('lexical-paste-preview-1')).toBeInTheDocument()
    expect(chip).toHaveAttribute('aria-expanded', 'true')
    expect(chip.getAttribute('aria-label')).toContain(chip.getAttribute('title') || '')
    expect(chip.getAttribute('aria-label')).toContain('Paste #1 · 4 lines')
    // The chip's action is a PREVIEW toggle, not the transcript chip's inline
    // expand/collapse — the accessible name must say what it actually does.
    expect(chip.getAttribute('title')).toBe('Hide paste preview')
    // Chip activation must stay the chip's: the same keystroke must never
    // reach the editor's send-on-Enter handler and submit the draft.
    expect(onSend).not.toHaveBeenCalled()
    fireEvent.keyDown(chip, { key: 'Backspace' })
    await waitFor(() => expect(screen.queryByTestId('paste-token-1')).not.toBeInTheDocument())
  })

  it('navigates prompt history and returns to the empty composer with canonical caret placement', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    render(
      <ControlledHost
        initial=""
        editorRef={editorRef}
        controlRef={controlRef}
        sentMessages={['first', 'second']}
      />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    act(() => {
      editorRef.current!.dispatchCommand(
        KEY_ARROW_UP_COMMAND,
        new KeyboardEvent('keydown', { key: 'ArrowUp' }),
      )
    })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('second'))
    await waitFor(() => expect(controlRef.current!.getSelection()).toEqual({ start: 6, end: 6 }))
    // It can be an option the person clicked, so it does not count as their own words.
    expect(screen.getByTestId('value')).not.toHaveAttribute('data-own')
    act(() => {
      editorRef.current!.dispatchCommand(
        KEY_ARROW_DOWN_COMMAND,
        new KeyboardEvent('keydown', { key: 'ArrowDown' }),
      )
    })
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(''))
    await waitFor(() => expect(controlRef.current!.getSelection()).toEqual({ start: 0, end: 0 }))
  })

  function pressArrow(editor: LexicalEditor, key: 'ArrowUp' | 'ArrowDown', init: KeyboardEventInit = {}): boolean {
    let handled = false
    act(() => {
      handled = editor.dispatchCommand(
        key === 'ArrowUp' ? KEY_ARROW_UP_COMMAND : KEY_ARROW_DOWN_COMMAND,
        new KeyboardEvent('keydown', { key, ...init }),
      )
    })
    return handled
  }

  it('holds an ↑ that needs the chat server prompts and lands it once they are read', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    let replay: HeldRecallReplay | null = null
    const heldRecall: HeldPromptRecall = {
      join: vi.fn(() => false),
      hold: vi.fn((_text, r) => { replay = r; return true }),
      drop: vi.fn(),
    }
    render(<ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={[]} heldRecall={heldRecall} />)
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    expect(heldRecall.hold).toHaveBeenCalledWith('', expect.any(Function), true)
    expect(screen.getByTestId('value').textContent).toBe('')
    // The held ↑ lands only while the editor still has focus.
    act(() => editorRef.current!.getRootElement()!.focus())
    act(() => replay!([{ text: 'one' }, { text: 'two' }], { text: '', keys: ['older'] }))
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe('two'))
  })

  it('replays held keys to the older paste blocks when legacy token text repeats', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    let replay: HeldRecallReplay | null = null
    let held: HeldRecall | null = null
    const heldRecall: HeldPromptRecall = {
      join: vi.fn(key => {
        if (!held) return false
        held.keys.push(key)
        return true
      }),
      hold: vi.fn((text, callback, pastLoaded) => {
        if (!pastLoaded) return false
        replay = callback
        held = { text, keys: ['older'] }
        return true
      }),
      drop: vi.fn(),
    }
    const fullHistory: PromptHistoryItem[] = [
      { text: legacyPasteToken, id: 'old', pastes: [olderPaste] },
      { text: 'between', id: 'middle' },
      { text: legacyPasteToken, id: 'new', pastes: [newerPaste] },
    ]
    const host = (sentMessages: PromptHistoryItem[]) => (
      <ControlledHost
        editorRef={editorRef}
        controlRef={controlRef}
        sentMessages={sentMessages}
        heldRecall={heldRecall}
      />
    )
    const { rerender } = render(host([fullHistory[2]]))
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    act(() => editorRef.current!.getRootElement()!.focus())
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('blocks').textContent).toBe(JSON.stringify([newerPaste])))
    await waitFor(() => expect(controlRef.current!.getSelection()).toEqual({ start: legacyPasteToken.length, end: legacyPasteToken.length }))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)

    const replayed = held!
    held = null
    rerender(host(fullHistory))
    act(() => replay!(fullHistory, replayed))
    await waitFor(() => expect(screen.getByTestId('blocks').textContent).toBe(JSON.stringify([olderPaste])))
    expect(screen.getByTestId('value').textContent).toBe(legacyPasteToken)
    await waitFor(() => expect(controlRef.current!.getSelection()).toEqual({ start: legacyPasteToken.length, end: legacyPasteToken.length }))
    expect(pressArrow(editorRef.current!, 'ArrowDown')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe('between'))
  })

  async function holdFirstArrow() {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    let replay: HeldRecallReplay | null = null
    const heldRecall: HeldPromptRecall = {
      join: vi.fn(() => false),
      hold: vi.fn((_text, r) => { replay = r; return true }),
      drop: vi.fn(),
    }
    const host = (readOnly?: boolean) => (
      <ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={[]} heldRecall={heldRecall} readOnly={readOnly} />
    )
    const { rerender } = render(host())
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    expect(replay).not.toBeNull()
    const land = () => {
      act(() => replay!([{ text: 'one' }, { text: 'two' }], { text: '', keys: ['older'] }))
      // Commit any update the replay queued, so a recall it wrote shows now.
      act(() => editorRef.current!.update(() => {}, { discrete: true }))
    }
    return { editor: editorRef.current!, land, setReadOnly: () => rerender(host(true)) }
  }

  it('a held ↑ lands nothing in an editor that lost focus', async () => {
    const { editor, land } = await holdFirstArrow()
    act(() => editor.getRootElement()!.focus())
    act(() => editor.getRootElement()!.blur())
    land()
    expect(screen.getByTestId('value').textContent).toBe('')
  })

  it('a held ↑ lands nothing in an editor that turned read-only', async () => {
    const { editor, land, setReadOnly } = await holdFirstArrow()
    setReadOnly()
    await waitFor(() => expect(editor.isEditable()).toBe(false))
    act(() => editor.getRootElement()!.focus())
    expect(editor.getRootElement()!.contains(document.activeElement)).toBe(true)
    land()
    expect(screen.getByTestId('value').textContent).toBe('')
  })

  it('a held ↑ lands nothing once the editor text changed', async () => {
    const { editor, land } = await holdFirstArrow()
    await dispatchAtEnd(editor, CONTROLLED_TEXT_INSERTION_COMMAND, 'draft')
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe('draft'))
    act(() => editor.getRootElement()!.focus())
    land()
    expect(screen.getByTestId('value').textContent).toBe('draft')
  })

  it('lands at once an ↑ the loaded prompts answer, while it still starts the read', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const heldRecall: HeldPromptRecall = {
      join: vi.fn(() => false),
      hold: vi.fn((_text, _replay, pastLoaded) => pastLoaded),
      drop: vi.fn(),
    }
    render(<ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={['one', 'two']} heldRecall={heldRecall} />)
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    expect(heldRecall.hold).toHaveBeenCalledWith('', expect.any(Function), false)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe('two'))
  })

  it('replays a held ↓ at the caret the person left on the oldest multi-line prompt', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const oldest = 'line1\nline2'
    let replay: HeldRecallReplay | null = null
    const heldRecall: HeldPromptRecall = {
      join: vi.fn(() => false),
      hold: vi.fn((_text, r, pastLoaded) => { if (pastLoaded) replay = r; return pastLoaded }),
      drop: vi.fn(),
    }
    render(<ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={[oldest, 'newest']} heldRecall={heldRecall} />)
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^newest$/))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(oldest))
    await act(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())))
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    expect(replay).not.toBeNull()
    // The read finds nothing older; the held ↓ would move the caret from line 1, so it steps nothing.
    act(() => editorRef.current!.getRootElement()!.focus())
    act(() => replay!([{ text: oldest }, { text: 'newest' }], { text: oldest, keys: ['older', 'newer'] }))
    await act(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())))
    expect(screen.getByTestId('value').textContent).toBe(oldest)
  })

  it('recalls a sent prompt with its paste blocks, so its token comes back as a chip', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    render(
      <ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={['plain', { text: `see ${formatToken(block)}`, pastes: [block] }]} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('paste-token-1')).toBeInTheDocument())
    expect(screen.getByTestId('blocks').textContent).toBe(JSON.stringify([block]))
    // An older entry with no pastes leaves none of this entry's blocks behind.
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^plain$/))
    expect(screen.getByTestId('blocks').textContent).toBe('[]')
  })

  it('leaves the caret at the end of a recall and walks a multi-line prompt by line', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const recalled = 'line1\nline2\nline3'
    render(
      <ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={['first', recalled, 'third']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^third$/))
    await waitFor(() => expect(controlRef.current!.getSelection()).toEqual({ start: 5, end: 5 }))
    // ↑ from the end of a one-line recall steps older with no Home press.
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(recalled))
    await waitFor(() => expect(controlRef.current!.getSelection()).toEqual({ start: recalled.length, end: recalled.length }))
    // Last and middle lines: ↑ moves the caret; first and middle lines: ↓ does.
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(false)
    act(() => controlRef.current!.setSelection(8))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(false)
    expect(pressArrow(editorRef.current!, 'ArrowDown')).toBe(false)
    act(() => controlRef.current!.setSelection(3))
    expect(pressArrow(editorRef.current!, 'ArrowDown')).toBe(false)
    expect(screen.getByTestId('value').textContent).toBe(recalled)
    // Anywhere on the first line, ↑ steps older.
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^first$/))
    await waitFor(() => expect(controlRef.current!.getSelection()).toEqual({ start: 5, end: 5 }))
    // ↓ from the end steps newer at once, and lands on the recall's last line.
    expect(pressArrow(editorRef.current!, 'ArrowDown')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(recalled))
    act(() => controlRef.current!.setSelection(14))
    expect(pressArrow(editorRef.current!, 'ArrowDown')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^third$/))
  })

  it('keeps the caret in place when ↑ on the oldest multi-line prompt has nowhere older to go', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const oldest = 'line1\nline2'
    render(
      <ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={[oldest, 'newest']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^newest$/))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(oldest))
    act(() => controlRef.current!.setSelection(3))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(true)
    // Let any deferred caret move run before asserting it did not happen.
    await act(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())))
    expect(screen.getByTestId('value').textContent).toBe(oldest)
    expect(controlRef.current!.getSelection()).toEqual({ start: 3, end: 3 })
  })

  it('keeps the recalled prompt when older history loads in front mid-browse', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const { rerender } = render(
      <ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={['first', 'second', 'third']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('third'))
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('second'))
    rerender(
      <ControlledHost editorRef={editorRef} controlRef={controlRef} sentMessages={['zero', 'first', 'second', 'third']} />,
    )
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^first$/))
  })

  it('ends browsing when the history scope changes, so another slot never gets this draft', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const { rerender } = render(
      <ControlledHost initial="" editorRef={editorRef} controlRef={controlRef} historyScope="a" sentMessages={['same']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('same'))
    rerender(
      <ControlledHost initial="" editorRef={editorRef} controlRef={controlRef} historyScope="b" sentMessages={['other', 'same']} />,
    )
    act(() => controlRef.current!.setSelection('same'.length))
    expect(pressArrow(editorRef.current!, 'ArrowDown')).toBe(false)
    expect(screen.getByTestId('value')).toHaveTextContent(/^same$/)
  })

  it('moves the caret instead of recalling once a recalled prompt is edited', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    render(
      <ControlledHost initial="" editorRef={editorRef} controlRef={controlRef} sentMessages={['first', 'second']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('second'))
    await dispatchAtEnd(editorRef.current!, CONTROLLED_TEXT_INSERTION_COMMAND, '!')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('second!'))
    act(() => controlRef.current!.setSelection('second!'.length))
    expect(pressArrow(editorRef.current!, 'ArrowDown')).toBe(false)
    expect(screen.getByTestId('value')).toHaveTextContent('second!')
  })

  it('never recalls over a typed draft, held or fresh, even with the caret at its start', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    render(
      <ControlledHost initial={'draft line 1\nline 2'} editorRef={editorRef} controlRef={controlRef} sentMessages={['first', 'second']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(3))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(false)
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp', { repeat: true })).toBe(false)
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(false)
    expect(screen.getByTestId('value').textContent).toBe('draft line 1\nline 2')
  })

  it('keeps a paste chip draft and its content when ↑ is pressed', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    render(
      <ControlledHost initial={formatToken(block)} initialBlocks={[block]} editorRef={editorRef} controlRef={controlRef} sentMessages={['first', 'second']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    expect(pressArrow(editorRef.current!, 'ArrowUp')).toBe(false)
    expect(screen.getByTestId('paste-token-1')).toBeInTheDocument()
    expect(screen.getByTestId('value').textContent).toBe(formatToken(block))
    expect(JSON.parse(screen.getByTestId('blocks').textContent!)).toEqual([block])
  })

  it('keeps walking history on auto-repeat once a prompt is recalled', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    render(
      <ControlledHost initial="" editorRef={editorRef} controlRef={controlRef} sentMessages={['first', 'second']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp')
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('second'))
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp', { repeat: true })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(/^first$/))
  })

  it('recalls on an auto-repeat ↑ from an empty composer', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    render(
      <ControlledHost initial="" editorRef={editorRef} controlRef={controlRef} sentMessages={['first', 'second']} />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    pressArrow(editorRef.current!, 'ArrowUp', { repeat: true })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('second'))
  })

  it('fires the edit-last-message request on ⌘↑/Ctrl+↑ from an empty composer (#11402)', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const onEditLastRequest = vi.fn()
    render(
      <ControlledHost
        initial=""
        editorRef={editorRef}
        controlRef={controlRef}
        sentMessages={['first', 'second']}
        onEditLastRequest={onEditLastRequest}
      />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => {
      editorRef.current!.dispatchCommand(
        KEY_ARROW_UP_COMMAND,
        new KeyboardEvent('keydown', { key: 'ArrowUp', ctrlKey: true, cancelable: true }),
      )
    })
    await waitFor(() => expect(onEditLastRequest).toHaveBeenCalledTimes(1))
    // The chord is claimed, so the plain-↑ history recall must not have run.
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent(''))
  })

  it('does not fire the edit-last-message request when the composer has content', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const onEditLastRequest = vi.fn()
    render(
      <ControlledHost
        initial="draft text"
        editorRef={editorRef}
        controlRef={controlRef}
        sentMessages={['first', 'second']}
        onEditLastRequest={onEditLastRequest}
      />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => {
      editorRef.current!.dispatchCommand(
        KEY_ARROW_UP_COMMAND,
        new KeyboardEvent('keydown', { key: 'ArrowUp', ctrlKey: true, cancelable: true }),
      )
    })
    expect(onEditLastRequest).not.toHaveBeenCalled()
    // Unclaimed: with content the chord must do nothing (not even recall).
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('draft text'))
  })

  it('leaves plain ↑ history recall untouched alongside the ⌘↑ binding', async () => {
    const editorRef = createRef<LexicalEditor>()
    const controlRef: MutableRefObject<ComposerControl | null> = { current: null }
    const onEditLastRequest = vi.fn()
    render(
      <ControlledHost
        initial=""
        editorRef={editorRef}
        controlRef={controlRef}
        sentMessages={['first', 'second']}
        onEditLastRequest={onEditLastRequest}
      />,
    )
    await waitFor(() => expect(controlRef.current).not.toBeNull())
    act(() => controlRef.current!.setSelection(0))
    act(() => {
      editorRef.current!.dispatchCommand(
        KEY_ARROW_UP_COMMAND,
        new KeyboardEvent('keydown', { key: 'ArrowUp' }),
      )
    })
    await waitFor(() => expect(screen.getByTestId('value')).toHaveTextContent('second'))
    expect(onEditLastRequest).not.toHaveBeenCalled()
  })

})

describe('LexicalComposerInput chip context', () => {
  const openBlock: PasteBlock = {
    id: 'open-fence',
    seq: 1,
    lines: 3,
    content: '```python\na = 1\nb = 2',
  }

  const codePaste = (text: string) => {
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: {
        types: ['text/plain'],
        items: [],
        getData: (type: string) => type === 'text/plain' ? text : '',
      },
    })
    return event
  }

  it('keeps code plain after an open-fence chip and a line break', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(
      <ControlledHost
        initial={formatToken(openBlock)}
        initialBlocks={[openBlock]}
        editorRef={editorRef}
      />,
    )
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    await dispatchAtEnd(editorRef.current!, INSERT_LINE_BREAK_COMMAND, false)
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`${formatToken(openBlock)}\n`))
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
    await waitFor(() => {
      const blocks = JSON.parse(screen.getByTestId('blocks').textContent ?? '[]') as PasteBlock[]
      expect(blocks).toHaveLength(2)
    })
    const blocks = JSON.parse(screen.getByTestId('blocks').textContent ?? '[]') as PasteBlock[]
    expect(blocks[0]).toEqual(openBlock)
    expect(blocks[1]).toEqual(expect.objectContaining({ content: PYTHON_PASTE }))
  })
})

describe('LexicalComposerInput code paste: terminal draft', () => {
  const codePaste = (text: string) => {
    const event = new Event('paste', { cancelable: true }) as ClipboardEvent
    Object.defineProperty(event, 'clipboardData', {
      value: { types: ['text/plain'], items: [], getData: (type: string) => (type === 'text/plain' ? text : '') },
    })
    return event
  }

  it('stores a code paste into a `! ` draft as it was pasted', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} initial="! " />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
    await waitFor(() => expect(screen.getByTestId('paste-token-1')).toBeInTheDocument())
    const blocks = JSON.parse(screen.getByTestId('blocks').textContent ?? '[]') as PasteBlock[]
    expect(blocks).toEqual([expect.objectContaining({ content: PYTHON_PASTE })])
  })

  it('inserts a code paste into a `! ` draft as it was pasted when showFullPastes is on', async () => {
    const editorRef = createRef<LexicalEditor>()
    render(<ControlledHost editorRef={editorRef} initial="! " showFullPastes />)
    await waitFor(() => expect(editorRef.current).not.toBeNull())
    await dispatchAtEnd(editorRef.current!, PASTE_COMMAND, codePaste(PYTHON_PASTE))
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(`! ${PYTHON_PASTE}`))
  })
})
