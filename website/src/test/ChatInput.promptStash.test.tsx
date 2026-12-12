import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { MessageQuote } from '../chat-core/composer/messageQuote'
import ChatInput from '../components/ChatInput'
import { queuedSendStash } from '../hooks/useQueuedMessageActions'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'
import {
  PROMPT_STASH_MAX,
  PROMPT_STASH_MAX_BYTES,
  addStashEntry,
  loadPromptStash,
  makeStashEntry,
  promptStashBytes,
  promptStashKey,
  removePromptStashKeys,
  removeStashEntry,
  withPromptStashLock,
} from '../utils/promptStash'
import { SlotProvider } from '../providers/SlotContext'
import { renderWithProviders } from './helpers'

const paste: PasteBlock = { id: 'stash-paste', seq: 1, lines: 3, content: 'one\ntwo\nthree' }

function Host({
  slotId = 'chat-1', initial = '', initialBlocks = [] as PasteBlock[], lexical = false,
  withPlusMenu = false, pendingFiles = [] as string[], promptStash = true,
  send, pendingQuote = null, uploading = false, holdSend = false,
  knowledgeChip, typingLock = null,
}: {
  slotId?: string; initial?: string; initialBlocks?: PasteBlock[]; lexical?: boolean
  withPlusMenu?: boolean; pendingFiles?: string[]; promptStash?: boolean
  pendingQuote?: MessageQuote | null; uploading?: boolean; holdSend?: boolean
  knowledgeChip?: ReactNode
  typingLock?: { holderName: string; holderInitials: string } | null
  /** A host send: it clears the composer optimistically, as ChatPage and
   *  ChatPane do, and returns its delivery verdict. */
  send?: () => void | Promise<boolean>
}) {
  const [value, setValue] = useState(initial)
  const [blocks, setBlocks] = useState<PasteBlock[]>(initialBlocks)
  return (
    <SlotProvider slotId={slotId || null}>
      <ChatInput
        value={value}
        onChange={setValue}
        onSend={send ? () => { setValue(''); return send() } : vi.fn()}
        pasteBlocks={blocks}
        onPasteBlocksChange={setBlocks}
        lexicalComposer={lexical}
        onUploadFiles={withPlusMenu ? vi.fn() : undefined}
        pendingFiles={pendingFiles}
        pendingQuote={pendingQuote}
        uploading={uploading}
        holdSend={holdSend}
        knowledgeChip={knowledgeChip}
        promptStash={promptStash}
        typingLock={typingLock}
      />
      <output data-testid="blocks">{blocks.map(b => b.id).join(',')}</output>
    </SlotProvider>
  )
}

/** One draft per session, put back from the host's own effect as ChatPage
 *  does. A parent's effect runs after the composer's, so the commit that
 *  switches sessions still shows the draft of the session left. */
function PerSessionDraftHost({ slotId, send }: { slotId: string; send: () => Promise<boolean> }) {
  const drafts = useRef(new Map<string, string>())
  const [value, setValue] = useState('')
  useEffect(() => { setValue(drafts.current.get(slotId) ?? '') }, [slotId])
  const change = (next: string) => { drafts.current.set(slotId, next); setValue(next) }
  return (
    <SlotProvider slotId={slotId}>
      <ChatInput value={value} onChange={change} onSend={() => { change(''); return send() }} promptStash />
    </SlotProvider>
  )
}

const pressStash = (el: Element) => fireEvent.keyDown(el, { key: 's', ctrlKey: true })
const openPlusMenu = async (expectMenu = true) => {
  fireEvent.click(screen.getByTitle('Add files & options'))
  if (expectMenu) await screen.findByTestId('prompt-stash-menu')
}
const seedStash = (slot: string, entries: ReturnType<typeof makeStashEntry>[]) => {
  for (const entry of entries) expect(addStashEntry(slot, entry)).toBe(true)
}

const originalLocksDescriptor = Object.getOwnPropertyDescriptor(navigator, 'locks')
function installSerialPromptStashLocks() {
  let tail = Promise.resolve<unknown>(undefined)
  const request = vi.fn((_name: string, callback: () => unknown | PromiseLike<unknown>) => {
    const result = tail.then(callback)
    tail = result.then(() => undefined, () => undefined)
    return result
  })
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request } })
  return request
}

beforeEach(() => {
  localStorage.clear()
})
afterEach(() => {
  queuedSendStash.clear()
  if (originalLocksDescriptor) Object.defineProperty(navigator, 'locks', originalLocksDescriptor)
  else Reflect.deleteProperty(navigator, 'locks')
})

describe('ChatInput prompt stash', () => {
  // Another collaborator holds the typing lease: the composer is read-only and
  // its draft must be kept until the lease ends, so the chord neither stashes
  // (which would clear it) nor restores (which would replace it).
  it('does not stash a typing-locked draft on the chord', async () => {
    renderWithProviders(<Host initial="kept under the lock" typingLock={{ holderName: 'Alice', holderInitials: 'A' }} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    expect(input).toHaveValue('kept under the lock')
    expect(loadPromptStash('chat-1')).toEqual([])
  })

  it('does not restore into a typing-locked composer on the chord', async () => {
    seedStash('chat-1', [makeStashEntry('stashed earlier', [])])
    renderWithProviders(<Host typingLock={{ holderName: 'Alice', holderInitials: 'A' }} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    expect(input).toHaveValue('')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['stashed earlier'])
  })

  it('stashes the draft with Ctrl+S, clears the composer and shows the count', async () => {
    renderWithProviders(<Host initial="half-written prompt" />)
    const input = screen.getByRole('textbox')
    const notPrevented = pressStash(input)
    expect(notPrevented).toBe(false)
    expect(input).toHaveValue('')
    expect(await screen.findByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent('Draft stashed.')
    // A visible confirmation that survives the clearing edit the stash made,
    // then goes on the user's next edit.
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Stashed. Ctrl+S in an empty message input brings it back.')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['half-written prompt'])
    fireEvent.change(input, { target: { value: 'next' } })
    expect(screen.queryByTestId('prompt-stash-notice')).toBeNull()
  })

  it('refuses a stash past the byte budget with its own message and keeps the draft', async () => {
    // Another session's two 200 KB drafts leave ~112 KB of the budget; the
    // 150 KB draft here does not fit, so it is refused and nothing is evicted.
    const fill = 'x'.repeat(200 * 1024)
    seedStash('chat-other', [makeStashEntry(fill, []), makeStashEntry(fill, [])])
    const draft = 'y'.repeat(150 * 1024)
    renderWithProviders(<Host initial={draft} />)
    const input = screen.getByRole('textbox')

    pressStash(input)

    expect(input).toHaveValue(draft)
    const status = await screen.findByTestId('prompt-stash-status')
    expect(status).toHaveTextContent('Couldn’t stash: the stash is at its size limit. Your draft is still in the message input. Discard a stashed draft to make room.')
    expect(status).not.toHaveTextContent('browser storage is full')
    expect(screen.queryByRole('alert')).toBeNull()
    expect(loadPromptStash('chat-1')).toEqual([])
    expect(loadPromptStash('chat-other')).toHaveLength(2)
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('the stash is at its size limit')

    // A draft that fits still stashes, and the refusal clears.
    fireEvent.change(input, { target: { value: 'small enough' } })
    pressStash(input)
    await waitFor(() => expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['small enough']))
    expect(input).toHaveValue('')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows the count in the status line, outside the button cluster', async () => {
    seedStash('chat-1', [makeStashEntry('kept', [])])
    renderWithProviders(<Host />)
    const count = await screen.findByTestId('prompt-stash-count')
    // The count is its own button on the status line (ChatInput.promptStashLine.test.tsx),
    // not a member of the composer's bottom row.
    expect(count.tagName).toBe('BUTTON')
    expect(count).toHaveTextContent('1 draft stashed')
    expect(count).toHaveAttribute('title', expect.stringContaining('Ctrl+S'))
    expect(count.parentElement).toHaveAttribute('data-testid', 'prompt-stash-status-line')
    expect(screen.getByTestId('composer-bottom-row')).not.toContainElement(count)
    expect(screen.queryByTestId('prompt-stash-badge')).toBeNull()
  })

  it('does not paint a visible status line when the stash and notice are empty', () => {
    renderWithProviders(<Host />)
    expect(screen.queryByTestId('prompt-stash-status-line')).toBeNull()
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent('')
    expect(screen.getByTestId('prompt-stash-status-text')).toBeEmptyDOMElement()
  })

  it('restores the latest entry with Ctrl+S on an empty composer', async () => {
    seedStash('chat-1', [makeStashEntry('older', [], 1), makeStashEntry('newer', [], 2)])
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    expect(await screen.findByTestId('prompt-stash-count')).toHaveTextContent('2 drafts stashed')
    // Two or more drafts open the list; Enter takes its highlighted entry, the latest.
    pressStash(input)
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Enter' })
    expect(input).toHaveValue('newer')
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['older', 'newer'])
    // A plain restore says so on screen, not only in the live region.
    const notice = await screen.findByTestId('prompt-stash-notice')
    expect(notice).toHaveTextContent('Stashed draft restored. 1 draft is still stashed.')
    expect(notice.className).toContain('text-text')
    // Emptying the composer is not proof the draft was used (a voice
    // auto-submit clears it the same way), so it hands the pending copy back
    // to the stash instead of deleting it: both entries stay stored and the
    // count shows both again.
    act(() => { fireEvent.change(input, { target: { value: '' } }) })
    expect(await screen.findByTestId('prompt-stash-count')).toHaveTextContent('2 drafts stashed')
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['older', 'newer'])
    // Two or more drafts open the list; Enter takes its highlighted entry, the latest.
    pressStash(input)
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Enter' })
    expect(input).toHaveValue('newer')
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
  })

  it('keeps the restored stash entry through edits until the draft leaves the composer', async () => {
    seedStash('chat-1', [makeStashEntry('safe copy', [])])
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')

    pressStash(input)

    expect(input).toHaveValue('safe copy')
    expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['safe copy'])
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()

    // The composer's own draft save is debounced and can fail on quota or
    // never run if the tab dies, so an edit must not delete the only stored
    // copy. A lock request granted after the edit runs after any removal the
    // edit queued, so it is a barrier rather than a guess at a delay.
    fireEvent.change(input, { target: { value: 'safe copy edited' } })
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['safe copy'])
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()

    // Emptying the composer hands the copy back to the stash; it is never
    // deleted by an inference from the composer's contents.
    fireEvent.change(input, { target: { value: '' } })
    expect(await screen.findByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['safe copy'])
  })

  it('hands the entry back when a restored draft is edited down to whitespace, so restore finds it', async () => {
    seedStash('chat-1', [makeStashEntry('only draft', [])])
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    await waitFor(() => expect(input).toHaveValue('only draft'))
    // Whitespace is an empty draft everywhere else in the stash, so it must
    // release the pending copy here too.
    fireEvent.change(input, { target: { value: '  \n ' } })
    expect(await screen.findByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
    pressStash(input)
    await waitFor(() => expect(input).toHaveValue('only draft'))
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['only draft'])
  })

  // A send's composer clear is optimistic. The entry goes only when the host
  // confirms delivery; a refusal, a rejection or a host with no verdict keeps
  // it in storage, where a reload finds it.
  it.each([
    ['refuses', () => Promise.resolve(false)],
    ['rejects', () => Promise.reject(new Error('503'))],
    ['returns no verdict', () => undefined],
  ] as const)('keeps a restored entry when the host send %s', async (_label, verdict) => {
    seedStash('chat-1', [makeStashEntry('sent once', [])])
    const send = vi.fn(verdict)
    renderWithProviders(<Host send={send} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    expect(input).toHaveValue('sent once')

    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' })
    expect(send).toHaveBeenCalledTimes(1)
    expect(input).toHaveValue('')
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['sent once'])
    // Not delivered, so it is shown as stashed again.
    expect(await screen.findByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
  })

  // A failed send puts the text back in the composer (`restoreComposerAfterFailedSend`).
  // That draft is still the restored entry, so a confirmed resend must remove
  // it, and a re-stash must not store a second copy. Both orders are covered:
  // the host restoring before its verdict settles, and after. A draft edited
  // before the send comes back as sent, not as it was restored.
  it.each([
    ['before', 'retry me', true],
    ['after', 'retry me', false],
    ['before', 'retry me, edited', true],
    ['after', 'retry me, edited', false],
  ] as const)(
    'removes the entry when a send fails, the host restores the draft %s the verdict, and the resend of "%s" is confirmed',
    async (_label, sent, restoreFirst) => {
      seedStash('chat-1', [makeStashEntry('retry me', [])])
      let verdict: (ok: boolean) => void = () => {}
      const send = vi.fn(() => new Promise<boolean>((resolve) => { verdict = resolve }))
      renderWithProviders(<Host send={send} />)
      const input = screen.getByRole('textbox')
      pressStash(input)
      await waitFor(() => expect(input).toHaveValue('retry me'))
      if (sent !== 'retry me') fireEvent.change(input, { target: { value: sent } })
      fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' })
      expect(input).toHaveValue('')
      const restore = () => fireEvent.change(input, { target: { value: sent } })
      if (restoreFirst) restore()
      await act(async () => { verdict(false); await withPromptStashLock(() => undefined) })
      if (!restoreFirst) restore()
      // The draft is back in the input, so it is not also counted as stashed.
      await waitFor(() => expect(screen.queryByTestId('prompt-stash-count')).toBeNull())
      fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' })
      expect(send).toHaveBeenCalledTimes(2)
      await act(async () => { verdict(true); await withPromptStashLock(() => undefined) })
      await waitFor(() => expect(loadPromptStash('chat-1')).toEqual([]))
    },
  )

  it('re-stashing a failed send\'s restored draft replaces its entry instead of copying it', async () => {
    seedStash('chat-1', [makeStashEntry('park again', [])])
    const send = vi.fn(() => Promise.resolve(false))
    renderWithProviders(<Host send={send} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    await waitFor(() => expect(input).toHaveValue('park again'))
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' })
    await act(async () => { await withPromptStashLock(() => undefined) })
    fireEvent.change(input, { target: { value: 'park again' } })
    pressStash(input)
    await waitFor(() => expect(input).toHaveValue(''))
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['park again'])
  })

  it('removes a restored entry once the host confirms delivery, and hides it while in flight', async () => {
    seedStash('chat-1', [makeStashEntry('delivered', [])])
    let confirm: (ok: boolean) => void = () => {}
    const send = vi.fn(() => new Promise<boolean>((resolve) => { confirm = resolve }))
    renderWithProviders(<Host send={send} />)
    const input = screen.getByRole('textbox')
    pressStash(input)

    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' })
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['delivered'])
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()

    await act(async () => { confirm(true) })
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1')).toEqual([])
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()
  })

  // The parked claim is recognised by the draft the composer last held, so an
  // edit made before leaving the session still comes back as that claim.
  it.each([
    ['as restored', null],
    ['after an edit', 'round trip, edited'],
  ] as const)('removes a restored entry after a session round trip once the host confirms delivery, %s', async (_label, edit) => {
    // GPT on 14c91e38efeb: the slot change dropped the restore claim, so the
    // confirmed send left the sent draft stashed, ready to be sent again.
    seedStash('chat-1', [makeStashEntry('round trip', [])])
    let confirm: (ok: boolean) => void = () => {}
    const send = vi.fn(() => new Promise<boolean>((resolve) => { confirm = resolve }))
    const view = renderWithProviders(<Host send={send} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    expect(input).toHaveValue('round trip')
    if (edit) fireEvent.change(input, { target: { value: edit } })

    view.rerender(<Host send={send} slotId="chat-2" />)
    view.rerender(<Host send={send} slotId="chat-1" />)
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()

    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter', code: 'Enter' })
    await act(async () => { confirm(true) })
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1')).toEqual([])
  })

  it('removes a restored entry after a round trip through a session with its own draft, put back after the switch', async () => {
    seedStash('chat-1', [makeStashEntry('from A', [])])
    let confirm: (ok: boolean) => void = () => {}
    const send = vi.fn(() => new Promise<boolean>((resolve) => { confirm = resolve }))
    const view = renderWithProviders(<PerSessionDraftHost slotId="chat-1" send={send} />)
    const input = () => screen.getByRole('textbox')
    pressStash(input())
    await waitFor(() => expect(input()).toHaveValue('from A'))
    view.rerender(<PerSessionDraftHost slotId="chat-2" send={send} />)
    expect(input()).toHaveValue('')
    fireEvent.change(input(), { target: { value: 'from B' } })

    // The commit that switches back still shows chat-2's draft.
    view.rerender(<PerSessionDraftHost slotId="chat-1" send={send} />)
    expect(input()).toHaveValue('from A')
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()

    fireEvent.keyDown(input(), { key: 'Enter', code: 'Enter' })
    await act(async () => { confirm(true) })
    await act(async () => { await withPromptStashLock(() => undefined) })
    expect(loadPromptStash('chat-1')).toEqual([])
  })

  it('keeps the pending copy when re-stashing the restored draft fails', () => {
    seedStash('chat-1', [makeStashEntry('safe copy', [])])
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox')
    pressStash(input)

    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    try {
      pressStash(input)
      expect(input).toHaveValue('safe copy')
      expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['safe copy'])
    } finally {
      setItem.mockRestore()
    }
  })

  it('disables menu restore over a draft while the chord still stashes it', async () => {
    seedStash('chat-1', [makeStashEntry('older', [], 1), makeStashEntry('newer', [], 2)])
    renderWithProviders(<Host initial="typing now" withPlusMenu />)
    await openPlusMenu()
    expect(screen.getByTestId('prompt-stash-menu-stash')).toBeEnabled()
    const restore = screen.getByTestId('prompt-stash-menu-restore')
    expect(restore).toBeDisabled()
    expect(restore).toHaveTextContent('Restore stashed draft')
    expect(restore).toHaveTextContent('Stash or send your draft first.')
    fireEvent.click(restore)
    expect(screen.getByRole('textbox')).toHaveValue('typing now')
    expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['older', 'newer'])

    pressStash(screen.getByRole('textbox'))
    expect(screen.getByRole('textbox')).toHaveValue('')
    expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['older', 'newer', 'typing now'])
  })

  it('stashes from the + menu under an async lock when the host passes no paste blocks', async () => {
    installSerialPromptStashLocks()
    function BareHost() {
      const [value, setValue] = useState('menu draft')
      return (
        <SlotProvider slotId="chat-1">
          <ChatInput value={value} onChange={setValue} onSend={vi.fn()} onUploadFiles={vi.fn()} promptStash />
        </SlotProvider>
      )
    }
    renderWithProviders(<BareHost />)
    await openPlusMenu()
    fireEvent.click(screen.getByTestId('prompt-stash-menu-stash'))
    await waitFor(() => {
      expect(screen.getByRole('textbox')).toHaveValue('')
      expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['menu draft'])
    })
  })

  it('uses one origin-wide lock to keep different-slot stashes within the byte budget', async () => {
    const request = installSerialPromptStashLocks()
    const fill = 'x'.repeat(400 * 1024)
    seedStash('chat-fill', [makeStashEntry(fill, [])])
    const draftA = 'a'.repeat(60 * 1024)
    const draftB = 'b'.repeat(60 * 1024)
    renderWithProviders(
      <>
        <Host slotId="chat-a" initial={draftA} />
        <Host slotId="chat-b" initial={draftB} />
      </>,
    )
    const inputs = screen.getAllByRole('textbox')

    pressStash(inputs[0])
    pressStash(inputs[1])

    await waitFor(() => {
      expect(inputs[0]).toHaveValue('')
      expect(inputs[1]).toHaveValue(draftB)
      expect(loadPromptStash('chat-a')).toHaveLength(1)
      expect(loadPromptStash('chat-b')).toEqual([])
    })
    expect(promptStashBytes()).toBeLessThanOrEqual(PROMPT_STASH_MAX_BYTES)
    expect(request).toHaveBeenCalledTimes(2)
    expect(request.mock.calls.every(([name]) => name === 'mc-prompt-stash')).toBe(true)
    expect(screen.getAllByTestId('prompt-stash-status').some(
      status => status.textContent?.includes('the stash is at its size limit'),
    )).toBe(true)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('rolls back an unlocked write when a concurrent slot write crosses the byte budget', async () => {
    const fill = 'x'.repeat(400 * 1024)
    seedStash('chat-fill', [makeStashEntry(fill, [])])
    const draft = 'a'.repeat(60 * 1024)
    const concurrent = makeStashEntry('b'.repeat(60 * 1024), [])
    const concurrentKey = `${promptStashKey('chat-concurrent')}${concurrent.id}`
    const { id: _id, ...storedConcurrent } = concurrent
    renderWithProviders(<Host slotId="chat-a" initial={draft} />)
    const input = screen.getByRole('textbox')
    const originalSetItem = Storage.prototype.setItem
    let injected = false
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      Reflect.apply(originalSetItem, this, [key, value])
      if (!injected && key.startsWith(promptStashKey('chat-a'))) {
        injected = true
        Reflect.apply(originalSetItem, this, [concurrentKey, JSON.stringify(storedConcurrent)])
      }
    })
    try {
      pressStash(input)

      expect(await screen.findByTestId('prompt-stash-status')).toHaveTextContent('the stash is at its size limit')
      expect(screen.queryByRole('alert')).toBeNull()
      expect(input).toHaveValue(draft)
      expect(loadPromptStash('chat-a')).toEqual([])
      expect(loadPromptStash('chat-concurrent').map(entry => entry.id)).toEqual([concurrent.id])
      expect(promptStashBytes()).toBeLessThanOrEqual(PROMPT_STASH_MAX_BYTES)
    } finally {
      setItem.mockRestore()
    }
  })

  it('offers a confirmed clear of other sessions\' drafts when the byte budget refuses a stash', async () => {
    // Entries a session deleted in another tab or by retention left behind:
    // nothing can restore them from here, yet they fill the shared budget.
    seedStash('chat-gone', [makeStashEntry('x'.repeat(500 * 1024), [])])
    const draft = 'a'.repeat(60 * 1024)
    renderWithProviders(<Host slotId="chat-a" initial={draft} />)
    const input = screen.getByRole('textbox')

    pressStash(input)

    expect(await screen.findByTestId('prompt-stash-status')).toHaveTextContent('the stash is at its size limit')
    expect(input).toHaveValue(draft)
    const offer = await screen.findByTestId('prompt-stash-clear-others')
    expect(offer).toHaveTextContent('Clear 1 draft stashed in other sessions')

    // The first press only asks again; nothing is deleted yet.
    fireEvent.click(offer)
    const confirm = await screen.findByTestId('prompt-stash-clear-others-confirm')
    expect(confirm).toHaveTextContent('Delete 1 stashed draft for good')
    expect(loadPromptStash('chat-gone')).toHaveLength(1)

    // A draft another tab stashes after the offer was counted is not part of it.
    seedStash('chat-later', [makeStashEntry('stashed after the offer', [])])
    fireEvent.click(confirm)

    await waitFor(() => expect(loadPromptStash('chat-gone')).toEqual([]))
    expect(loadPromptStash('chat-later').map(entry => entry.text)).toEqual(['stashed after the offer'])
    expect(screen.queryByTestId('prompt-stash-clear-others')).toBeNull()
    expect(await screen.findByTestId('prompt-stash-notice')).toHaveTextContent('Deleted 1 draft stashed in other sessions')

    pressStash(input)
    await waitFor(() => expect(input).toHaveValue(''))
    expect(loadPromptStash('chat-a').map(entry => entry.text)).toEqual([draft])
  })

  it('offers no clear of other sessions when deleting them would still not make room', async () => {
    // Opus on d6b9ecb4aecd: 400 KB here plus 150 KB stays over 512 KB with the
    // other session's 10 KB gone, so the offer would delete it for nothing.
    const fill = 'x'.repeat(200 * 1024)
    seedStash('chat-1', [makeStashEntry(fill, []), makeStashEntry(fill, [])])
    seedStash('chat-other', [makeStashEntry('o'.repeat(10 * 1024), [])])
    const draft = 'y'.repeat(150 * 1024)
    renderWithProviders(<Host initial={draft} />)
    const input = screen.getByRole('textbox')

    pressStash(input)

    expect(await screen.findByTestId('prompt-stash-status')).toHaveTextContent('the stash is at its size limit')
    expect(input).toHaveValue(draft)
    expect(screen.queryByTestId('prompt-stash-clear-others')).toBeNull()
    expect(loadPromptStash('chat-other')).toHaveLength(1)
  })

  it('says a draft over the whole size limit cannot be stashed, without advising a discard', async () => {
    seedStash('chat-other', [makeStashEntry('o'.repeat(10 * 1024), [])])
    const draft = 'z'.repeat(520 * 1024)
    renderWithProviders(<Host initial={draft} />)
    const input = screen.getByRole('textbox')

    pressStash(input)

    const status = await screen.findByTestId('prompt-stash-status')
    expect(status).toHaveTextContent('Couldn’t stash: this draft is larger than the stash can hold. Your draft is still in the message input.')
    expect(status).not.toHaveTextContent('Discard')
    expect(input).toHaveValue(draft)
    expect(screen.queryByTestId('prompt-stash-clear-others')).toBeNull()
  })

  it('stacks the refusal over the clear offer and count so a narrow composer does not clip them', async () => {
    // GPT on 6fcd323abf: one local stashed draft plus a refusal caused by other
    // sessions puts the offer and the count on the row with the notice. Both
    // were shrink-0, so at 320px their widths overflowed ChatInput's
    // overflow-hidden wrapper. jsdom has no layout, so pin the classes that
    // make the row wrap and let the offer's label wrap.
    seedStash('chat-a', [makeStashEntry('kept here', [])])
    seedStash('chat-gone', [makeStashEntry('x'.repeat(500 * 1024), [])])
    renderWithProviders(<Host slotId="chat-a" initial={'a'.repeat(60 * 1024)} />)

    pressStash(screen.getByRole('textbox'))

    const offer = await screen.findByTestId('prompt-stash-clear-others')
    const line = screen.getByTestId('prompt-stash-status-line')
    expect(screen.getByTestId('prompt-stash-count')).toBeInTheDocument()
    expect(line).toHaveClass('flex-wrap')
    expect(screen.getByTestId('prompt-stash-notice')).toHaveClass('basis-full')
    expect(offer).not.toHaveClass('shrink-0')
    expect(offer).toHaveClass('min-w-0', 'break-words')
  })

  it('keeps pending consumption local to each composer during concurrent restores', async () => {
    const request = installSerialPromptStashLocks()
    seedStash('chat-1', [makeStashEntry('restore once', [])])
    renderWithProviders(
      <>
        <Host />
        <Host />
      </>,
    )
    const inputs = screen.getAllByRole('textbox')

    pressStash(inputs[0])
    pressStash(inputs[1])

    await waitFor(() => {
      expect(inputs.map(input => (input as HTMLTextAreaElement).value)).toEqual(['restore once', 'restore once'])
      expect(loadPromptStash('chat-1').map(entry => entry.text)).toEqual(['restore once'])
    })
    expect(request).toHaveBeenCalledTimes(2)
    expect(request.mock.calls.every(([name]) => name === 'mc-prompt-stash')).toBe(true)
  })

  it('disables Stash and hides Restore and Discard on an empty stash', async () => {
    renderWithProviders(<Host withPlusMenu />)
    await openPlusMenu()
    const stash = screen.getByTestId('prompt-stash-menu-stash')
    expect(stash).toBeDisabled()
    // An empty box says why on its own: one line, no note, no tooltip.
    expect(stash).toHaveTextContent(/^Stash draft$/)
    expect(stash).not.toHaveAttribute('title')
    // With nothing stashed, Restore and Discard are not shown at all.
    expect(screen.queryByTestId('prompt-stash-menu-restore')).toBeNull()
    expect(screen.queryByTestId('prompt-stash-menu-discard')).toBeNull()
  })

  it('disables the stash item at the cap', async () => {
    seedStash('chat-1', Array.from({ length: PROMPT_STASH_MAX }, (_, i) => makeStashEntry(`d${i}`, [])))
    renderWithProviders(<Host initial="one too many" withPlusMenu />)
    await openPlusMenu()
    const stash = screen.getByTestId('prompt-stash-menu-stash')
    expect(stash).toBeDisabled()
    expect(stash).toHaveTextContent(`Stash full (${PROMPT_STASH_MAX}). Discard a stashed draft to make room.`)
    const restore = screen.getByTestId('prompt-stash-menu-restore')
    expect(restore).toBeDisabled()
    expect(restore).toHaveTextContent('Stash or send your draft first.')
    // The way out of a full stash does not cost the draft in the input.
    expect(screen.getByTestId('prompt-stash-menu-discard')).toBeEnabled()
  })

  it('refreshes a composer in this tab when another composer here clears its entries', async () => {
    seedStash('chat-b', Array.from({ length: PROMPT_STASH_MAX }, (_, i) => makeStashEntry(`b${i}`, [], i + 1)))
    renderWithProviders(<Host slotId="chat-b" initial="waiting to stash" withPlusMenu />)
    expect(await screen.findByTestId('prompt-stash-count')).toHaveTextContent(`${PROMPT_STASH_MAX} drafts stashed`)
    // `storage` never fires in the document that wrote, so this is the path a
    // "Clear other sessions" in a second pane takes.
    const keys = Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i) ?? '')
      .filter(key => key.startsWith(promptStashKey('chat-b')))
    expect(keys).toHaveLength(PROMPT_STASH_MAX)
    await act(async () => { await removePromptStashKeys(keys) })
    await waitFor(() => expect(screen.queryByTestId('prompt-stash-count')).toBeNull())
    await openPlusMenu()
    expect(screen.getByTestId('prompt-stash-menu-stash')).toBeEnabled()
  })

  it('discards the latest entry at the cap without touching the draft, then stashes it', async () => {
    seedStash('chat-1', Array.from({ length: PROMPT_STASH_MAX }, (_, i) => makeStashEntry(`d${i}`, [], i + 1)))
    renderWithProviders(<Host initial="keep me" withPlusMenu />)
    const input = screen.getByRole('textbox')
    await openPlusMenu()
    fireEvent.click(screen.getByTestId('prompt-stash-menu-discard'))
    await waitFor(() => expect(loadPromptStash('chat-1')).toHaveLength(PROMPT_STASH_MAX - 1))
    expect(loadPromptStash('chat-1').map(e => e.text)).not.toContain(`d${PROMPT_STASH_MAX - 1}`)
    expect(input).toHaveValue('keep me')
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent(`Stashed draft discarded. ${PROMPT_STASH_MAX - 1} drafts are still stashed.`)
    pressStash(input)
    await waitFor(() => expect(input).toHaveValue(''))
    expect(loadPromptStash('chat-1').map(e => e.text)).toContain('keep me')
  })

  it('discards a restored draft that is still unchanged, clears the input, and undoes it', async () => {
    seedStash('chat-1', [makeStashEntry('older', [], 1), makeStashEntry('changed my mind', [], 2)])
    renderWithProviders(<Host withPlusMenu />)
    const input = screen.getByRole('textbox')
    // Two or more drafts open the list; Enter takes its highlighted entry, the latest.
    pressStash(input)
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Enter' })
    await waitFor(() => expect(input).toHaveValue('changed my mind'))
    await openPlusMenu()
    fireEvent.click(screen.getByTestId('prompt-stash-menu-discard'))
    await waitFor(() => expect(input).toHaveValue(''))
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['older'])
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
    // The discard is offered back while its notice shows, with the entry's
    // own id and time, so it returns to the top of the stack.
    fireEvent.click(screen.getByTestId('prompt-stash-undo-discard'))
    await waitFor(() => expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['older', 'changed my mind']))
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('The discarded draft is back in the stash.')
    expect(screen.queryByTestId('prompt-stash-undo-discard')).toBeNull()
    // Two or more drafts open the list; Enter takes its highlighted entry, the latest.
    pressStash(input)
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Enter' })
    await waitFor(() => expect(input).toHaveValue('changed my mind'))
  })

  it('keeps Undo and the discarded draft when the stash fills before Undo, then undoes once there is room', async () => {
    seedStash('chat-1', [makeStashEntry('discard me', [], 1)])
    renderWithProviders(<Host withPlusMenu />)
    await openPlusMenu()
    fireEvent.click(screen.getByTestId('prompt-stash-menu-discard'))
    await waitFor(() => expect(loadPromptStash('chat-1')).toEqual([]))
    // Another tab fills the session's stash inside the Undo window.
    const others = Array.from({ length: PROMPT_STASH_MAX }, (_, i) => makeStashEntry(`other ${i}`, [], 10 + i))
    seedStash('chat-1', others)
    fireEvent.click(await screen.findByTestId('prompt-stash-undo-discard'))
    expect(await screen.findByTestId('prompt-stash-error')).toHaveTextContent('Couldn’t put the draft back')
    expect(screen.getByTestId('prompt-stash-undo-discard')).toBeInTheDocument()
    expect(removeStashEntry('chat-1', others[0].id)).toBe(true)
    fireEvent.click(screen.getByTestId('prompt-stash-undo-discard'))
    await waitFor(() => expect(loadPromptStash('chat-1').map(e => e.text)).toContain('discard me'))
    expect(screen.queryByTestId('prompt-stash-undo-discard')).toBeNull()
  })

  it('reaches the discard row from an overflow menu on a pointer composer with no + menu', async () => {
    seedStash('chat-1', Array.from({ length: PROMPT_STASH_MAX }, (_, i) => makeStashEntry(`d${i}`, [], i + 1)))
    // No `withPlusMenu`: the host passes no `onUploadFiles`, as a crew window does.
    renderWithProviders(<Host initial="one too many" />)
    expect(screen.queryByTitle('Add files & options')).toBeNull()
    const trigger = await screen.findByTestId('composer-more-trigger')
    fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const discard = await screen.findByTestId('prompt-stash-menu-discard')
    fireEvent.click(discard)
    await waitFor(() => expect(loadPromptStash('chat-1')).toHaveLength(PROMPT_STASH_MAX - 1))
    expect(screen.getByRole('textbox')).toHaveValue('one too many')
  })

  it('discards the latest stored entry, not an edited restored draft, and drops Undo on the next edit', async () => {
    seedStash('chat-1', [makeStashEntry('older', [], 1), makeStashEntry('restored', [], 2)])
    renderWithProviders(<Host withPlusMenu />)
    const input = screen.getByRole('textbox')
    // Two or more drafts open the list; Enter takes its highlighted entry, the latest.
    pressStash(input)
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Enter' })
    await waitFor(() => expect(input).toHaveValue('restored'))
    fireEvent.change(input, { target: { value: 'restored, then edited' } })
    await openPlusMenu()
    fireEvent.click(screen.getByTestId('prompt-stash-menu-discard'))
    await waitFor(() => expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['restored']))
    // Edits exist only in the input, so the input and its safe copy stay.
    expect(input).toHaveValue('restored, then edited')
    expect(await screen.findByTestId('prompt-stash-undo-discard')).toBeInTheDocument()
    fireEvent.change(input, { target: { value: 'restored, then edited again' } })
    expect(screen.queryByTestId('prompt-stash-undo-discard')).toBeNull()
  })

  it('leaves the chord and every stash surface absent when opted out', async () => {
    seedStash('chat-1', [makeStashEntry('main composer draft', [])])
    renderWithProviders(<Host initial="off-record draft" withPlusMenu promptStash={false} />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(true)
    expect(input).toHaveValue('off-record draft')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['main composer draft'])
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()
    expect(screen.queryByTestId('prompt-stash-status')).toBeNull()
    await openPlusMenu(false)
    expect(screen.queryByTestId('prompt-stash-menu')).toBeNull()
  })

  it('does not render the stash items without a session', async () => {
    renderWithProviders(<Host slotId="" withPlusMenu />)
    await openPlusMenu(false)
    expect(screen.getByText('Upload file')).toBeInTheDocument()
    expect(screen.queryByTestId('prompt-stash-menu')).toBeNull()
  })

  it('refuses the chord and the menu items while attachments are pending, touching nothing', async () => {
    seedStash('chat-1', [makeStashEntry('kept', [])])
    renderWithProviders(<Host initial="text with a file" withPlusMenu pendingFiles={['/tmp/a.png']} />)
    const input = screen.getByRole('textbox')
    const docSave = vi.fn()
    document.addEventListener('keydown', docSave)
    try {
      expect(pressStash(input)).toBe(false)
      expect(docSave).not.toHaveBeenCalled()
    } finally {
      document.removeEventListener('keydown', docSave)
    }
    expect(input).toHaveValue('text with a file')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['kept'])
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Remove attachments to stash or restore.')
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent('Remove attachments to stash or restore.')
    await openPlusMenu()
    const stash = screen.getByTestId('prompt-stash-menu-stash')
    expect(stash).toBeDisabled()
    expect(stash).toHaveTextContent('Remove attachments to stash or restore.')
    const restore = screen.getByTestId('prompt-stash-menu-restore')
    expect(restore).toBeDisabled()
    // The disabled restore row names the same reason rather than the count.
    expect(restore).toHaveTextContent('Remove attachments to stash or restore.')
    expect(restore).not.toHaveAttribute('title')
  })

  it('refuses to restore over attachments even with an empty composer', () => {
    seedStash('chat-1', [makeStashEntry('kept', [])])
    renderWithProviders(<Host pendingFiles={['/tmp/a.png']} />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    expect(input).toHaveValue('')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['kept'])
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Remove attachments')
  })

  // The stash keeps text and paste blocks only. A staged quote or an upload in
  // flight left behind by a stash would ride the next send, and restoring the
  // draft would not bring it back, so both refuse like a pending file.
  it.each([
    ['a staged quote', { pendingQuote: { role: 'assistant', text: 'quoted reply' } as MessageQuote }],
    ['an upload in flight', { uploading: true }],
    ['a send held for an upload', { holdSend: true }],
    ['a selected knowledge chip', { knowledgeChip: <span>kb doc</span> }],
  ])('refuses stash and restore while %s is pending, touching nothing', (_label, extra) => {
    seedStash('chat-1', [makeStashEntry('kept', [])])
    const { unmount } = renderWithProviders(<Host initial="draft with context" {...extra} />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    expect(input).toHaveValue('draft with context')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['kept'])
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Remove attachments to stash or restore.')
    unmount()
    renderWithProviders(<Host {...extra} />)
    const empty = screen.getByRole('textbox')
    expect(pressStash(empty)).toBe(false)
    expect(empty).toHaveValue('')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['kept'])
  })

  it('follows another tab writing this session\'s stash', () => {
    renderWithProviders(<Host />)
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()
    seedStash('chat-1', [makeStashEntry('from another tab', [])])
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: promptStashKey('chat-1') }))
    })
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
    seedStash('chat-other', [makeStashEntry('unrelated', []), makeStashEntry('unrelated 2', [])])
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: promptStashKey('chat-other') }))
    })
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
  })

  it('keeps the stash across a remount, as after a reload', () => {
    const first = renderWithProviders(<Host initial="keep me" />)
    pressStash(screen.getByRole('textbox'))
    first.unmount()
    renderWithProviders(<Host />)
    pressStash(screen.getByRole('textbox'))
    expect(screen.getByRole('textbox')).toHaveValue('keep me')
  })

  it('stashes and restores the paste blocks behind the draft tokens', () => {
    renderWithProviders(<Host initial={`see ${formatToken(paste)}`} initialBlocks={[paste]} />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    expect(screen.getByTestId('blocks')).toHaveTextContent('')
    pressStash(input)
    expect(input).toHaveValue(`see ${formatToken(paste)}`)
    expect(screen.getByTestId('blocks')).toHaveTextContent('stash-paste')
  })

  it('refuses at the cap and leaves the draft in the composer', () => {
    seedStash('chat-1', Array.from({ length: PROMPT_STASH_MAX }, (_, i) => makeStashEntry(`d${i}`, [])))
    renderWithProviders(<Host initial="one too many" />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    expect(input).toHaveValue('one too many')
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent('The stash is full')
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent(`Stash full (${PROMPT_STASH_MAX}). Discard a stashed draft to make room.`)
    expect(screen.getByTestId('prompt-stash-notice').className).toContain('text-warn')
    fireEvent.change(input, { target: { value: 'one too many!' } })
    expect(screen.queryByTestId('prompt-stash-notice')).toBeNull()
    expect(loadPromptStash('chat-1')).toHaveLength(PROMPT_STASH_MAX)
  })

  it('rolls back only its own unlocked write when a concurrent tab fills the stack', () => {
    Reflect.deleteProperty(navigator, 'locks')
    seedStash('chat-1', Array.from({ length: PROMPT_STASH_MAX - 1 }, (_, i) => makeStashEntry(`d${i}`, [])))
    renderWithProviders(<Host initial="racing draft" />)
    const input = screen.getByRole('textbox')
    const concurrent = makeStashEntry('concurrent winner', [])
    const originalSetItem = Storage.prototype.setItem
    let injected = false
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      Reflect.apply(originalSetItem, this, [key, value])
      if (!injected && key.startsWith(promptStashKey('chat-1'))) {
        injected = true
        Reflect.apply(originalSetItem, this, [
          `${promptStashKey('chat-1')}${concurrent.id}`,
          JSON.stringify({ text: concurrent.text, blocks: concurrent.blocks, t: concurrent.t }),
        ])
      }
    })
    try {
      pressStash(input)
    } finally {
      setSpy.mockRestore()
    }

    expect(input).toHaveValue('racing draft')
    expect(loadPromptStash('chat-1')).toHaveLength(PROMPT_STASH_MAX)
    expect(loadPromptStash('chat-1').map(entry => entry.text)).toContain('concurrent winner')
    expect(loadPromptStash('chat-1').map(entry => entry.text)).not.toContain('racing draft')
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent('The stash is full')
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent(`Stash full (${PROMPT_STASH_MAX}). Discard a stashed draft to make room.`)
  })

  it('keeps an unlocked stash when a concurrent tab adds a draft below the cap', () => {
    // GPT on 89ec31f115ae: any interleaved add read as a full stack, so a
    // valid stash was rolled back with "Stash full" over a near-empty stash.
    Reflect.deleteProperty(navigator, 'locks')
    renderWithProviders(<Host initial="first tab draft" />)
    const input = screen.getByRole('textbox')
    const concurrent = makeStashEntry('second tab draft', [])
    const originalSetItem = Storage.prototype.setItem
    let injected = false
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      Reflect.apply(originalSetItem, this, [key, value])
      if (!injected && key.startsWith(promptStashKey('chat-1'))) {
        injected = true
        Reflect.apply(originalSetItem, this, [
          `${promptStashKey('chat-1')}${concurrent.id}`,
          JSON.stringify({ text: concurrent.text, blocks: concurrent.blocks, t: concurrent.t }),
        ])
      }
    })
    try {
      pressStash(input)
    } finally {
      setSpy.mockRestore()
    }

    expect(input).toHaveValue('')
    expect(loadPromptStash('chat-1').map(entry => entry.text).sort()).toEqual(['first tab draft', 'second tab draft'])
    expect(screen.getByTestId('prompt-stash-status')).not.toHaveTextContent('The stash is full')
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('2')
  })

  it('serializes concurrent stashes at nine entries so one succeeds and one is refused', async () => {
    const request = installSerialPromptStashLocks()
    seedStash('chat-1', Array.from({ length: PROMPT_STASH_MAX - 1 }, (_, i) => makeStashEntry(`d${i}`, [])))
    renderWithProviders(
      <>
        <Host initial="first racing draft" />
        <Host initial="second racing draft" />
      </>,
    )
    const inputs = screen.getAllByRole('textbox')

    pressStash(inputs[0])
    pressStash(inputs[1])

    await waitFor(() => {
      expect(loadPromptStash('chat-1')).toHaveLength(PROMPT_STASH_MAX)
      expect(inputs.map(input => (input as HTMLTextAreaElement).value).sort()).toEqual(['', 'second racing draft'])
    })
    expect(loadPromptStash('chat-1').map(entry => entry.text)).toContain('first racing draft')
    expect(loadPromptStash('chat-1').map(entry => entry.text)).not.toContain('second racing draft')
    expect(screen.getAllByTestId('prompt-stash-status').some(status => status.textContent?.includes('The stash is full'))).toBe(true)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('keeps the draft and shows an error when storage refuses the write', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    try {
      renderWithProviders(<Host initial="do not lose me" />)
      const input = screen.getByRole('textbox')
      pressStash(input)
      expect(input).toHaveValue('do not lose me')
      const error = screen.getByTestId('prompt-stash-error')
      expect(error).toHaveTextContent('Couldn’t stash the draft')
      // Spoken once: the alert announces itself, so the polite live region
      // must not carry a second copy of the same text.
      expect(error).toHaveAttribute('role', 'alert')
      const polite = screen.getByTestId('prompt-stash-status')
      expect(polite).toHaveAttribute('aria-live', 'polite')
      expect(polite).not.toHaveTextContent('Couldn’t stash the draft')
      expect(polite).toHaveTextContent('')
      expect(screen.getByTestId('prompt-stash-status-text')).toBeEmptyDOMElement()
      // The recovery half must stay visible on a phone: no one-line clamp on
      // this message, and so no tooltip standing in for the clipped text.
      expect(error).toHaveTextContent('Your draft is still in the message input.')
      const message = within(error).getByText(/Your draft is still in the message input/)
      expect(message.className).not.toContain('truncate')
      expect(message).not.toHaveAttribute('title')
      expect(within(error).queryByRole('button')).toBeNull()
      expect(error.className).not.toContain('max-sm:hidden')
      expect(error.parentElement).toHaveClass('text-left')
      expect(screen.queryByTestId('prompt-stash-count')).toBeNull()
      fireEvent.change(input, { target: { value: 'do not lose me!' } })
      expect(screen.queryByTestId('prompt-stash-error')).toBeNull()
    } finally {
      setItem.mockRestore()
    }
  })

  it('keeps each session its own stack', () => {
    seedStash('chat-other', [makeStashEntry('other session', [])])
    renderWithProviders(<Host />)
    expect(screen.queryByTestId('prompt-stash-count')).toBeNull()
    pressStash(screen.getByRole('textbox'))
    expect(screen.getByRole('textbox')).toHaveValue('')
    expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent('Nothing is stashed')
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Nothing is stashed. Press Ctrl+S while the message input has text to stash it.')
  })

  it('does not reach document-level Cmd/Ctrl+S handlers when it claims the chord', () => {
    const docSave = vi.fn()
    document.addEventListener('keydown', docSave)
    try {
      renderWithProviders(<Host initial="draft" />)
      pressStash(screen.getByRole('textbox'))
      expect(docSave).not.toHaveBeenCalled()
    } finally {
      document.removeEventListener('keydown', docSave)
    }
  })

  it('passes a no-op press to document save handlers unprevented, then cancels the browser save dialog', () => {
    const docSave = vi.fn()
    document.addEventListener('keydown', docSave)
    try {
      const seenPrevented: boolean[] = []
      docSave.mockImplementation((ev: Event) => { seenPrevented.push(ev.defaultPrevented) })
      renderWithProviders(<Host />)
      // Document handlers see it unprevented; the browser default is still
      // cancelled afterwards, at window.
      expect(pressStash(screen.getByRole('textbox'))).toBe(false)
      expect(docSave).toHaveBeenCalledTimes(1)
      expect(seenPrevented).toEqual([false])
    } finally {
      document.removeEventListener('keydown', docSave)
    }
  })

  it('teaches the gesture in a neutral tone when an empty press finds nothing stashed', async () => {
    renderWithProviders(<Host />)
    pressStash(screen.getByRole('textbox'))
    const notice = await screen.findByTestId('prompt-stash-notice')
    expect(notice).toHaveTextContent('Nothing is stashed. Press Ctrl+S while the message input has text to stash it.')
    expect(notice.className).toContain('text-text')
    expect(notice.className).not.toContain('text-warn')
  })

  it('does not cancel a later, unrelated keydown after a no-op press', async () => {
    renderWithProviders(<Host />)
    pressStash(screen.getByRole('textbox'))
    // The hook drops its one-shot cancel listener in a 0 ms timer. A 0 ms timer
    // queued after it fires after it, so this waits exactly for that cleanup.
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(fireEvent.keyDown(document.body, { key: 'a' })).toBe(true)
  })

  it('ignores key auto-repeat: a held chord stashes once and does not restore on the repeats', () => {
    renderWithProviders(<Host initial="held down" />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    expect(input).toHaveValue('')
    // The repeats see an empty composer over a one-entry stack, which a fresh
    // press would restore. They are still claimed (no browser save dialog
    // while the key is down) but act on nothing.
    for (let i = 0; i < 3; i++) {
      expect(fireEvent.keyDown(input, { key: 's', ctrlKey: true, repeat: true })).toBe(false)
    }
    expect(input).toHaveValue('')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['held down'])
    expect(screen.getByTestId('prompt-stash-count')).toHaveTextContent('1 draft stashed')
    expect(screen.getByTestId('prompt-stash-notice')).toHaveTextContent('Stashed. Ctrl+S in an empty message input brings it back.')
    // Releasing and pressing again is a new press, and restores.
    expect(pressStash(input)).toBe(false)
    expect(input).toHaveValue('held down')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['held down'])
  })

  it('claims a repeat over pending attachments without re-announcing the refusal', () => {
    const docSave = vi.fn()
    document.addEventListener('keydown', docSave)
    try {
      renderWithProviders(<Host initial="draft" pendingFiles={['a.txt']} />)
      const input = screen.getByRole('textbox')
      expect(pressStash(input)).toBe(false)
      expect(screen.getByTestId('prompt-stash-status')).toHaveTextContent('Remove attachments to stash or restore.')
      expect(fireEvent.keyDown(input, { key: 's', ctrlKey: true, repeat: true })).toBe(false)
      expect(docSave).not.toHaveBeenCalled()
      expect(input).toHaveValue('draft')
      expect(loadPromptStash('chat-1')).toEqual([])
    } finally {
      document.removeEventListener('keydown', docSave)
    }
  })

  it('announces a word-for-word repeated refusal again, but not on a held-key repeat', () => {
    // React bails out of a state update that sets the same string, so the live
    // region's text node would never change and the second refusal would be
    // silent. The node holding the text is keyed per announcement instead.
    seedStash('chat-1', Array.from({ length: PROMPT_STASH_MAX }, (_, i) => makeStashEntry(`d${i}`, [])))
    renderWithProviders(<Host initial="one too many" />)
    const input = screen.getByRole('textbox')
    const region = screen.getByTestId('prompt-stash-status')

    expect(pressStash(input)).toBe(false)
    const first = screen.getByTestId('prompt-stash-status-text')
    expect(first).toHaveTextContent('The stash is full')
    expect(region.childNodes).toHaveLength(1)

    // A held key repeats the press; the refusal is not re-announced.
    expect(fireEvent.keyDown(input, { key: 's', ctrlKey: true, repeat: true })).toBe(false)
    expect(screen.getByTestId('prompt-stash-status-text')).toBe(first)

    // Release and press again: same words, new text node, so it is spoken again.
    expect(pressStash(input)).toBe(false)
    const second = screen.getByTestId('prompt-stash-status-text')
    expect(second).not.toBe(first)
    expect(first.isConnected).toBe(false)
    expect(second).toHaveTextContent('The stash is full')
    // Replaced, not duplicated: the region still holds exactly one copy.
    expect(region.childNodes).toHaveLength(1)
    expect(region.textContent?.match(/The stash is full/g)).toHaveLength(1)
    expect(input).toHaveValue('one too many')
  })

  it('re-announces a repeated attachments refusal on a second press', () => {
    renderWithProviders(<Host initial="draft" pendingFiles={['a.txt']} />)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(false)
    const first = screen.getByTestId('prompt-stash-status-text')
    expect(first).toHaveTextContent('Remove attachments to stash or restore.')
    expect(fireEvent.keyDown(input, { key: 's', ctrlKey: true, repeat: true })).toBe(false)
    expect(screen.getByTestId('prompt-stash-status-text')).toBe(first)
    expect(pressStash(input)).toBe(false)
    const second = screen.getByTestId('prompt-stash-status-text')
    expect(second).not.toBe(first)
    expect(second).toHaveTextContent('Remove attachments to stash or restore.')
    expect(screen.getByTestId('prompt-stash-status').childNodes).toHaveLength(1)
  })

  it('leaves Ctrl+S alone outside the composer, and inside a composer with no session', () => {
    renderWithProviders(<Host initial="draft" slotId="" />)
    expect(pressStash(document.body)).toBe(true)
    const input = screen.getByRole('textbox')
    expect(pressStash(input)).toBe(true)
    expect(input).toHaveValue('draft')
  })

  it('does not touch the queued-send stash', () => {
    queuedSendStash.set('q1', { raw: 'queued', files: [], sent: 'queued' })
    renderWithProviders(<Host initial="draft" />)
    const input = screen.getByRole('textbox')
    pressStash(input)
    pressStash(input)
    expect(queuedSendStash.get('q1')?.raw).toBe('queued')
    expect(queuedSendStash.size).toBe(1)
  })

  it('works in the Lexical composer too', async () => {
    renderWithProviders(<Host initial="lexical draft" lexical />)
    // components/chat-input/engine.tsx loads LexicalComposerInput through React.lazy.
    const input = await screen.findByRole('textbox', undefined, { timeout: 5_000 })
    await waitFor(() => expect(input).toHaveAttribute('data-lexical-composer'))
    act(() => { pressStash(input) })
    await waitFor(() => expect(input).toHaveTextContent(''))
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['lexical draft'])
    act(() => { pressStash(input) })
    await waitFor(() => expect(input).toHaveTextContent('lexical draft'))
  })

  // Lexical routes UNDO_COMMAND to the host history (`onHistoryStep`), so a
  // restore must reseed that history in this composer too, or Ctrl+Z empties
  // the composer and the pending stash entry is consumed with the draft.
  it('does not let Ctrl+Z undo a restore in the Lexical composer', async () => {
    renderWithProviders(<Host initial="lexical restore" lexical />)
    const input = await screen.findByRole('textbox', undefined, { timeout: 5_000 })
    await waitFor(() => expect(input).toHaveAttribute('data-lexical-composer'))
    act(() => { pressStash(input) })
    await waitFor(() => expect(input).toHaveTextContent(''))
    act(() => { pressStash(input) })
    await waitFor(() => expect(input).toHaveTextContent('lexical restore'))
    act(() => { fireEvent.keyDown(input, { key: 'z', code: 'KeyZ', ctrlKey: true }) })
    await act(async () => {})
    expect(input).toHaveTextContent('lexical restore')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['lexical restore'])
  })

  it('does not let Ctrl+Z undo a restore while its safe copy is pending', () => {
    renderWithProviders(<Host />)
    const input = screen.getByRole('textbox') as HTMLTextAreaElement
    fireEvent.change(input, { target: { value: 'restore me' } })
    pressStash(input) // stash: composer cleared, one entry
    expect(input).toHaveValue('')
    pressStash(input) // restore: entry remains pending in storage
    expect(input).toHaveValue('restore me')
    expect(loadPromptStash('chat-1').map(e => e.text)).toEqual(['restore me'])
    // The restore reseeded the undo base, so there is nothing to step back to.
    fireEvent.keyDown(input, { key: 'z', ctrlKey: true })
    expect(input).toHaveValue('restore me')
    // Typing continues from the restored text rather than an emptied composer.
    fireEvent.change(input, { target: { value: 'restore me!' } })
    expect(input).toHaveValue('restore me!')
    // And a real edit made after the restore still undoes back to it.
    fireEvent.change(input, { target: { value: '' } })
    fireEvent.keyDown(input, { key: 'z', ctrlKey: true })
    expect(input).toHaveValue('restore me!')
  })

})
