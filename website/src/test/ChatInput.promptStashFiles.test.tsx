import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { useEffect, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { MessageQuote } from '../chat-core/composer/messageQuote'
import ChatInput from '../components/ChatInput'
import { queuedSendStash } from '../hooks/useQueuedMessageActions'
import type { PasteBlock } from '../utils/pasteTokens'
import { addStashEntry, loadPromptStash, makeStashEntry, promptStashKey } from '../utils/promptStash'
import { SlotProvider } from '../providers/SlotContext'
import { stubFileKinds, type FileKindsReply } from './fileKindsStub'
import { renderWithProviders } from './helpers'

const SHOT = '/home/u/.kiro/crew/uploads/a1_shot.png'
const NOTES = '/home/u/.kiro/crew/uploads/b2_notes.txt'
const LOG = '/home/u/.kiro/crew/uploads/c3_run.log'

/** A host that keeps its staged files in state and lets the stash replace
 *  them, as ChatPage and the Composer root do. */
function Host({
  initial = '', initialFiles = [] as string[], lexical = false, withPlusMenu = false,
  pendingQuote = null, uploading = false, filesInLaterCommit = false,
}: {
  initial?: string; initialFiles?: string[]; lexical?: boolean; withPlusMenu?: boolean
  pendingQuote?: MessageQuote | null; uploading?: boolean
  /** Apply a replace of the files one commit after the text, as a host whose
   *  text lives in a separate store does. */
  filesInLaterCommit?: boolean
}) {
  const [value, setValue] = useState(initial)
  const [blocks, setBlocks] = useState<PasteBlock[]>([])
  const [files, setFiles] = useState<string[]>(initialFiles)
  const [nextFiles, setNextFiles] = useState<string[] | null>(null)
  useEffect(() => {
    if (nextFiles) { setFiles(nextFiles); setNextFiles(null) }
  }, [nextFiles])
  return (
    <SlotProvider slotId="chat-1">
      <ChatInput
        value={value}
        onChange={setValue}
        onSend={vi.fn()}
        pasteBlocks={blocks}
        onPasteBlocksChange={setBlocks}
        lexicalComposer={lexical}
        onUploadFiles={withPlusMenu ? vi.fn() : undefined}
        pendingFiles={files}
        onRemoveFile={p => setFiles(prev => prev.filter(f => f !== p))}
        onPendingFilesChange={filesInLaterCommit ? setNextFiles : setFiles}
        pendingQuote={pendingQuote}
        uploading={uploading}
        promptStash
      />
      <output data-testid="files">{files.join('|')}</output>
    </SlotProvider>
  )
}

/** Press and release, as a keyboard does. Returns whether the keydown was left
 *  unprevented, as `fireEvent` reports it. */
const pressStash = (el: Element) => {
  const init = { key: 's', code: 'KeyS', ctrlKey: true }
  const notPrevented = fireEvent.keyDown(el, init)
  fireEvent.keyUp(el, init)
  return notPrevented
}
const chip = (path: string) => screen.queryByRole('group', { name: path })
const stagedFiles = () => screen.getByTestId('files').textContent
const stored = () => loadPromptStash('chat-1')
const stashKeys = () => Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i) ?? '')
  .filter(k => k.startsWith(promptStashKey('chat-1')))

beforeEach(() => {
  localStorage.clear()
})
afterEach(() => {
  queuedSendStash.clear()
  vi.unstubAllGlobals()
})

describe('ChatInput prompt stash with staged files', () => {
  it('stashes the text with its files and brings both back', async () => {
    const probe = stubFileKinds()
    renderWithProviders(<Host initial="draft with a screenshot" initialFiles={[SHOT, NOTES]} />)
    const input = screen.getByRole('textbox')
    expect(chip(SHOT)).not.toBeNull()
    expect(pressStash(input)).toBe(false)
    expect(input).toHaveValue('')
    expect(chip(SHOT)).toBeNull()
    expect(chip(NOTES)).toBeNull()
    expect(stored().map(e => [e.text, e.files])).toEqual([['draft with a screenshot', [SHOT, NOTES]]])
    await waitFor(() => expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed'))

    expect(pressStash(input)).toBe(false)
    await waitFor(() => expect(input).toHaveValue('draft with a screenshot'))
    expect(chip(SHOT)).not.toBeNull()
    expect(chip(NOTES)).not.toBeNull()
    expect(probe).toHaveBeenCalledTimes(1)
    expect(probe).toHaveBeenCalledWith([SHOT, NOTES])
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent(/^Stashed draft restored\.$/)
  })

  it('keeps the notice when the host applies the files a commit after the text', async () => {
    stubFileKinds()
    renderWithProviders(<Host initial="split host" initialFiles={[SHOT]} filesInLaterCommit />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    await waitFor(() => expect(chip(SHOT)).toBeNull())
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Stashed. Ctrl+S in an empty message input brings it back.')
    pressStash(input)
    await waitFor(() => expect(chip(SHOT)).not.toBeNull())
    expect(input).toHaveValue('split host')
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent(/^Stashed draft restored\.$/)
    // The user's next edit takes the notice with it.
    fireEvent.change(input, { target: { value: 'split host, edited' } })
    await waitFor(() => expect(screen.queryByTestId('prompt-stash-notice')).toBeNull())
  })

  it('stashes and restores a draft of files alone', async () => {
    stubFileKinds()
    renderWithProviders(<Host initialFiles={[SHOT]} />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    expect(chip(SHOT)).toBeNull()
    expect(stored().map(e => [e.text, e.files])).toEqual([['', [SHOT]]])
    expect(pressStash(input)).toBe(false)
    await waitFor(() => expect(chip(SHOT)).not.toBeNull())
    expect(input).toHaveValue('')
  })

  it('leaves out a file the gateway reports gone and names it', async () => {
    const probe = stubFileKinds({ [SHOT]: 'missing', [NOTES]: 'file' })
    renderWithProviders(<Host initial="two files" initialFiles={[SHOT, NOTES]} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    pressStash(input)
    await waitFor(() => expect(input).toHaveValue('two files'))
    expect(chip(NOTES)).not.toBeNull()
    expect(chip(SHOT)).toBeNull()
    expect(stagedFiles()).toBe(NOTES)
    expect(probe).toHaveBeenCalledTimes(1)
    expect(probe).toHaveBeenCalledWith([SHOT, NOTES])
    const text = 'Stashed draft restored without a1_shot.png, which can no longer be found.'
    const notice = screen.getByTestId('prompt-stash-notice')
    expect(notice).toHaveTextContent(text)
    expect(notice.className).toContain('text-warn')
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent(text)
  })

  it.each<[string, FileKindsReply]>([
    ['a 500', { status: 500, body: { kinds: { [SHOT]: 'missing' } } }],
    ['a malformed 200 body', { body: 'not json' }],
    ['a reply that leaves the path out', { body: { kinds: {} } }],
    ['a rejected request', 'reject'],
  ])('keeps a file when the probe answers %s', async (_label, reply) => {
    const probe = stubFileKinds({}, reply)
    renderWithProviders(<Host initial="kept" initialFiles={[SHOT]} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    pressStash(input)
    await waitFor(() => expect(input).toHaveValue('kept'))
    expect(chip(SHOT)).not.toBeNull()
    expect(probe).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent(/^Stashed draft restored\.$/)
  })

  it('removes a files-only entry whose files are all gone and restores nothing', async () => {
    stubFileKinds({ [SHOT]: 'missing', [LOG]: 'missing' })
    expect(addStashEntry('chat-1', makeStashEntry('', [], 1, [SHOT, LOG]))).toBe(true)
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    const text = 'a1_shot.png and c3_run.log can no longer be found, and this stashed draft was removed.'
    await waitFor(() => expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent(text))
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent(text)
    expect(stashKeys()).toEqual([])
    expect(stagedFiles()).toBe('')
    expect(input).toHaveValue('')
  })

  it('abandons the restore when the user types while the probe is pending', async () => {
    let answer: (reply: FileKindsReply) => void = () => {}
    stubFileKinds({}, new Promise<FileKindsReply>(resolve => { answer = resolve }))
    expect(addStashEntry('chat-1', makeStashEntry('stashed text', [], 1, [SHOT]))).toBe(true)
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    fireEvent.change(input, { target: { value: 'typed meanwhile' } })
    await act(async () => { answer({ body: { kinds: { [SHOT]: 'file' } } }) })
    await act(async () => {})
    expect(input).toHaveValue('typed meanwhile')
    expect(chip(SHOT)).toBeNull()
    expect(stored().map(e => e.text)).toEqual(['stashed text'])
  })

  it('claims a second press while the probe is pending and does nothing more', async () => {
    let answer: (reply: FileKindsReply) => void = () => {}
    const probe = stubFileKinds({}, new Promise<FileKindsReply>(resolve => { answer = resolve }))
    expect(addStashEntry('chat-1', makeStashEntry('once', [], 1, [SHOT]))).toBe(true)
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    await waitFor(() => expect(probe).toHaveBeenCalledTimes(1))
    expect(pressStash(input)).toBe(false)
    await act(async () => { answer({ body: { kinds: { [SHOT]: 'file' } } }) })
    await waitFor(() => expect(input).toHaveValue('once'))
    expect(stagedFiles()).toBe(SHOT)
    expect(probe).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['a staged quote', { pendingQuote: { role: 'assistant', text: 'quoted reply' } as MessageQuote }],
    ['an upload in flight', { uploading: true }],
  ])('still refuses with a file and %s staged, storing nothing', (_label, extra) => {
    const probe = stubFileKinds()
    renderWithProviders(<Host initial="with context" initialFiles={[SHOT]} {...extra} />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    expect(input).toHaveValue('with context')
    expect(chip(SHOT)).not.toBeNull()
    expect(stashKeys()).toEqual([])
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Remove attachments to stash or restore.')
    expect(probe).not.toHaveBeenCalled()
  })

  it('does not restore while a file is staged', async () => {
    const probe = stubFileKinds()
    expect(addStashEntry('chat-1', makeStashEntry('stashed earlier', [], 1))).toBe(true)
    renderWithProviders(<Host initialFiles={[NOTES]} withPlusMenu />)
    fireEvent.click(screen.getByTitle('Add files & options'))
    await screen.findByTestId('prompt-stash-menu')
    expect(screen.getByTestId('prompt-stash-menu-restore')).toBeDisabled()
    fireEvent.click(screen.getByTestId('prompt-stash-menu-restore'))
    await act(async () => {})
    expect(screen.getByRole('textbox')).toHaveValue('')
    expect(stagedFiles()).toBe(NOTES)
    expect(stored().map(e => e.text)).toEqual(['stashed earlier'])
    expect(probe).not.toHaveBeenCalled()
  })

  it('clears the restored files with the text on a discard right after the restore', async () => {
    stubFileKinds()
    renderWithProviders(<Host initial="second thoughts" initialFiles={[SHOT]} withPlusMenu />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    pressStash(input)
    await waitFor(() => expect(chip(SHOT)).not.toBeNull())
    fireEvent.click(screen.getByTitle('Add files & options'))
    fireEvent.click(await screen.findByTestId('prompt-stash-menu-discard'))
    await waitFor(() => expect(input).toHaveValue(''))
    expect(chip(SHOT)).toBeNull()
    expect(stashKeys()).toEqual([])
  })

  it('names a files-only entry by its files in the list', async () => {
    stubFileKinds()
    expect(addStashEntry('chat-1', makeStashEntry('a text draft', [], 1))).toBe(true)
    expect(addStashEntry('chat-1', makeStashEntry('', [], 2, [SHOT, NOTES]))).toBe(true)
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    act(() => { pressStash(input) })
    await screen.findByRole('listbox')
    expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['a1_shot.png and b2_notes.txt', 'a text draft'])
  })

  it('stashes and restores a draft with a file in the Lexical composer', async () => {
    stubFileKinds()
    renderWithProviders(<Host initial="lexical with file" initialFiles={[SHOT]} lexical />)
    // components/chat-input/engine.tsx loads LexicalComposerInput through React.lazy.
    const input = await screen.findByRole('textbox', undefined, { timeout: 5_000 })
    await waitFor(() => expect(input).toHaveAttribute('data-lexical-composer'))
    act(() => { pressStash(input) })
    await waitFor(() => expect(input).toHaveTextContent(''))
    expect(chip(SHOT)).toBeNull()
    expect(stored().map(e => [e.text, e.files])).toEqual([['lexical with file', [SHOT]]])
    act(() => { pressStash(input) })
    await waitFor(() => expect(input).toHaveTextContent('lexical with file'))
    expect(chip(SHOT)).not.toBeNull()
  })
})
