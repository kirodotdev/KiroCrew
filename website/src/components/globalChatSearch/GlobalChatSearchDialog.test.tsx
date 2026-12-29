import type { ReactNode } from 'react'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { renderWithProviders } from '../../test/helpers'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../NavigationLeaveGuard'

const mocks = vi.hoisted(() => ({
  sessionsSearchMessages: vi.fn(),
  resumeChatSlot: vi.fn(),
  copyToClipboard: vi.fn(),
}))

vi.mock('../../utils/clipboard', () => ({ copyToClipboard: mocks.copyToClipboard }))

vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return {
    ...real,
    api: new Proxy(real.api, {
      get(target, prop, receiver) {
        if (prop === 'sessionsSearchMessages') return mocks.sessionsSearchMessages
        if (prop === 'resumeChatSlot') return mocks.resumeChatSlot
        return Reflect.get(target, prop, receiver)
      },
    }),
  }
})

import GlobalChatSearchDialog, { sinceFor } from './GlobalChatSearchDialog'
import { closeGlobalChatSearch, openGlobalChatSearch } from './globalChatSearchStore'
import { matchRanges } from './highlight'
import { markCrewWindowShown } from '../../pages/chat/crew-window/crewWindowStore'
import { clearMessageJump, usePendingMessageJump } from '../../lib/pendingMessageJump'
import { resolveMsgIndex } from '../../utils/shareUrl'

const RESPONSE = {
  results: [
    {
      key: 'chat-1-abc',
      title: 'Retry budget',
      agent: 'research',
      modified: 1_700_000_000,
      hit_count: 3,
      hits: [
        { index: 4, role: 'user', ts: '2026-11-01T10:00:00Z', mid: 'm-4', snippet: 'where is the retry budget' },
        { index: 5, role: 'assistant', ts: '2026-11-01T10:00:05Z', mid: 'm-5', snippet: 'the retry budget is 3' },
      ],
    },
  ],
}

function JumpProbe() {
  const jump = usePendingMessageJump()
  return <output data-testid="jump">{jump ? `${jump.slotKey}|${jump.ts}|${jump.mid}` : ''}</output>
}

beforeEach(() => {
  mocks.sessionsSearchMessages.mockResolvedValue(RESPONSE)
  mocks.resumeChatSlot.mockResolvedValue({ ok: true, key: 'chat-1-abc', messages: [], next_before: 0, total: 0 })
  mocks.copyToClipboard.mockResolvedValue(true)
})

afterEach(() => {
  act(() => {
    closeGlobalChatSearch()
    clearMessageJump(null)
  })
  vi.clearAllMocks()
})

async function openAndType(text: string) {
  renderWithProviders(<><GlobalChatSearchDialog /><JumpProbe /></>, { route: '/settings' })
  act(() => openGlobalChatSearch())
  const input = await screen.findByRole('textbox', { name: 'Search all chats' })
  fireEvent.change(input, { target: { value: text } })
  return input
}

describe('GlobalChatSearchDialog', () => {
  it('lists every matching message grouped by chat, with the leftover count', async () => {
    await openAndType('retry budget')

    expect(await screen.findByText('Retry budget')).toBeInTheDocument()
    const options = await screen.findAllByRole('option')
    expect(options).toHaveLength(2)
    expect(screen.getByText('1 more match in this chat')).toBeInTheDocument()
    expect(mocks.sessionsSearchMessages).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: 'retry budget' }),
      expect.anything(),
    )
  })

  it("marks the spans the gateway sent, not the words that were typed", async () => {
    mocks.sessionsSearchMessages.mockResolvedValue({
      results: [{
        key: 'chat-1-abc',
        title: 'Flags',
        hit_count: 2,
        hits: [
          { index: 1, role: 'user', ts: '2026-11-01T10:00:00Z', snippet: 'git push --force to main', marks: [[9, 16]] },
          { index: 2, role: 'user', ts: '2026-11-01T10:00:05Z', snippet: 'wir mögen STRASSE, Straße', marks: [[10, 17], [19, 25]] },
        ],
      }],
    })
    await openAndType('--force strasse')

    const options = await screen.findAllByRole('option')
    expect([...options[0].querySelectorAll('mark')].map(m => m.textContent)).toEqual(['--force'])
    expect([...options[1].querySelectorAll('mark')].map(m => m.textContent)).toEqual(['STRASSE', 'Straße'])
  })

  it('marks the typed words when the gateway sent no spans, and skips a span it cannot slice', async () => {
    mocks.sessionsSearchMessages.mockResolvedValue({
      results: [{
        key: 'chat-1-abc',
        title: 'Old gateway',
        hit_count: 2,
        hits: [
          { index: 1, role: 'user', ts: '2026-11-01T10:00:00Z', snippet: 'the retry budget' },
          { index: 2, role: 'user', ts: '2026-11-01T10:00:05Z', snippet: 'the retry budget', marks: [[40, 50], [4, 9]] },
        ],
      }],
    })
    await openAndType('budget')

    const options = await screen.findAllByRole('option')
    expect([...options[0].querySelectorAll('mark')].map(m => m.textContent)).toEqual(['budget'])
    expect([...options[1].querySelectorAll('mark')].map(m => m.textContent)).toEqual(['retry'])
  })

  it('does not search below the minimum length', async () => {
    await openAndType('r')

    expect(await screen.findByText('Type at least 2 characters to search')).toBeInTheDocument()
    expect(mocks.sessionsSearchMessages).not.toHaveBeenCalled()
  })

  it('shows the hint, not a blank list, when the field is empty', async () => {
    await openAndType('')

    expect(await screen.findByText('Type at least 2 characters to search')).toBeInTheDocument()
  })

  it.each(['Enter', 'click', 'copy'])('ignores the previous query’s hit on %s after replacing the input', async action => {
    const input = await openAndType('retry budget')
    const [hit] = await screen.findAllByRole('option')
    const [copy] = screen.getAllByRole('button', { name: 'Copy link to message' })
    mocks.sessionsSearchMessages.mockResolvedValue({ results: [] })

    input.focus()
    fireEvent.change(input, { target: { value: 'different' } })
    expect(hit).toBeDisabled()
    expect(copy).toBeDisabled()
    if (action === 'Enter') fireEvent.keyDown(input, { key: 'Enter' })
    else await userEvent.click(action === 'copy' ? copy! : hit!, { delay: null })

    expect(input).toHaveFocus()
    expect(mocks.resumeChatSlot).not.toHaveBeenCalled()
    expect(mocks.copyToClipboard).not.toHaveBeenCalled()
    expect(await screen.findByText('No messages match')).toBeVisible()
  })

  it('lets Enter open the new result after a click on a stale hit', async () => {
    const input = await openAndType('retry budget')
    const [oldHit] = await screen.findAllByRole('option')
    mocks.sessionsSearchMessages.mockResolvedValue({ results: [{
      key: 'chat-2', title: 'Deployment', hit_count: 1,
      hits: [{ index: 0, role: 'user', ts: '2026-11-02T10:00:00Z', snippet: 'release checklist' }],
    }] })
    mocks.resumeChatSlot.mockResolvedValue({ ok: true, key: 'chat-2', messages: [], next_before: 0, total: 0 })

    input.focus()
    fireEvent.change(input, { target: { value: 'release' } })
    await userEvent.click(oldHit!, { delay: null })
    expect(await screen.findByRole('option', { name: /release checklist/ })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Copy link to message' })).toBeEnabled()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(mocks.resumeChatSlot).toHaveBeenCalledWith('chat-2', 'Deployment'))
  })

  it('opens the chosen chat and asks the chat page to jump to that message', async () => {
    const input = await openAndType('retry budget')
    await screen.findAllByRole('option')

    fireEvent.keyDown(input, { key: 'ArrowDown' })
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' })
      await mocks.resumeChatSlot.mock.results[0]?.value
    })

    await waitFor(() => expect(screen.getByTestId('jump').textContent).toBe('chat-1-abc|2026-11-01T10:00:05Z|m-5'))
    expect(mocks.resumeChatSlot).toHaveBeenCalledWith('chat-1-abc', 'Retry budget')
    expect(screen.queryByRole('textbox', { name: 'Search all chats' })).not.toBeInTheDocument()
  })

  it('requests no jump when the resume did not put the chat on screen', async () => {
    mocks.resumeChatSlot.mockResolvedValue({ ok: true, key: 'chat-1-abc', surface: 'app', messages: [], next_before: 0, total: 0 })
    const input = await openAndType('retry budget')
    await screen.findAllByRole('option')

    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' })
      await mocks.resumeChatSlot.mock.results[0]?.value
    })

    await waitFor(() => expect(mocks.resumeChatSlot).toHaveBeenCalled())
    expect(screen.getByTestId('jump').textContent).toBe('')
  })

  it('stays open and says so when the chat cannot be opened', async () => {
    mocks.resumeChatSlot.mockRejectedValue(new Error('boom'))
    const input = await openAndType('retry budget')
    await screen.findAllByRole('option')

    fireEvent.keyDown(input, { key: 'Enter' })

    expect(await screen.findByText('Could not open that chat')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Search all chats' })).toBeInTheDocument()
    expect(screen.getByTestId('jump').textContent).toBe('')
  })

  it('a dismissed open leaves the next dialog alone when it answers', async () => {
    let answer!: (v: unknown) => void
    mocks.resumeChatSlot.mockReturnValue(new Promise(r => { answer = r }))
    const input = await openAndType('retry budget')
    await screen.findAllByRole('option')
    fireEvent.keyDown(input, { key: 'Enter' })
    act(() => closeGlobalChatSearch())
    act(() => openGlobalChatSearch())
    const again = await screen.findByRole('textbox', { name: 'Search all chats' })
    fireEvent.change(again, { target: { value: 'another' } })

    await act(async () => {
      answer({ ok: true, key: 'chat-1-abc', messages: [], next_before: 0, total: 0 })
      await Promise.resolve()
    })

    expect(screen.getByRole('textbox', { name: 'Search all chats' })).toHaveValue('another')
    expect(screen.getByTestId('jump').textContent).toBe('')
  })

  it('asks a page holding unsaved work first, and opens nothing when it refuses', async () => {
    function Refusing({ children }: { children: ReactNode }) {
      useRegisterNavigationLeaveGuard(() => false)
      return <>{children}</>
    }
    renderWithProviders(
      <NavigationLeaveGuardProvider><Refusing><GlobalChatSearchDialog /><JumpProbe /></Refusing></NavigationLeaveGuardProvider>,
      { route: '/settings' },
    )
    act(() => openGlobalChatSearch())
    const input = await screen.findByRole('textbox', { name: 'Search all chats' })
    fireEvent.change(input, { target: { value: 'retry budget' } })
    await screen.findAllByRole('option')

    fireEvent.keyDown(input, { key: 'Enter' })

    expect(mocks.resumeChatSlot).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox', { name: 'Search all chats' })).toBeInTheDocument()
  })

  it('closes a crew window covering the chat it opens, so the jump is seen', async () => {
    const closeCover = vi.fn()
    const unmark = markCrewWindowShown(closeCover)
    try {
      const input = await openAndType('retry budget')
      await screen.findAllByRole('option')
      await act(async () => {
        fireEvent.keyDown(input, { key: 'Enter' })
        await mocks.resumeChatSlot.mock.results[0]?.value
      })
      await waitFor(() => expect(screen.getByTestId('jump').textContent).toBe('chat-1-abc|2026-11-01T10:00:00Z|m-4'))
      expect(closeCover).toHaveBeenCalledTimes(1)
    } finally {
      unmark()
    }
  })

  it('copies the message link of a hit without opening the chat', async () => {
    // Ranked rows carry the transcript stem; the link must name the slot key.
    mocks.sessionsSearchMessages.mockResolvedValue({ results: [{ ...RESPONSE.results[0]!, key: 'dashboard_chat-1-abc' }] })
    await openAndType('retry budget')
    const buttons = await screen.findAllByRole('button', { name: 'Copy link to message' })
    expect(buttons).toHaveLength(2)

    // A press on the button must not take focus from the search field.
    expect(fireEvent.mouseDown(buttons[1]!)).toBe(false)
    fireEvent.mouseUp(buttons[1]!)
    await act(async () => { fireEvent.click(buttons[1]!) })

    expect(mocks.copyToClipboard).toHaveBeenCalledTimes(1)
    const url = new URL(mocks.copyToClipboard.mock.calls[0]![0] as string)
    expect(url.pathname).toBe('/chat/retry-budget')
    expect(url.searchParams.get('sid')).toBe('chat-1-abc')
    expect(url.searchParams.get('msg')).toBe('2026-11-01T10:00:05Z')
    expect(url.searchParams.get('mid')).toBe('m-5')
    // The same link the chat's own jump resolves: by mid first, then by ts.
    const messages = [{ ts: '2026-11-01T10:00:00Z', meta: { mid: 'm-4' } }, { ts: '2026-11-01T10:00:05Z', meta: { mid: 'm-5' } }]
    expect(resolveMsgIndex(messages, url.searchParams.get('msg')!, url.searchParams.get('mid'))).toBe(1)
    expect(await screen.findByText('Copied')).toBeInTheDocument()
    expect(mocks.resumeChatSlot).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox', { name: 'Search all chats' })).toBeInTheDocument()
  })

  it('names a persistent cron chat by its tab, as the chat\'s own Copy link to message does', async () => {
    mocks.sessionsSearchMessages.mockResolvedValue({ results: [{ ...RESPONSE.results[0]!, key: 'cron_0a1b2c3d' }] })
    await openAndType('retry budget')
    const [first] = await screen.findAllByRole('button', { name: 'Copy link to message' })

    await act(async () => { fireEvent.click(first!) })

    const url = new URL(mocks.copyToClipboard.mock.calls[0]![0] as string)
    expect(url.searchParams.get('sid')).toBe('cron-0a1b2c3d')
  })

  it('offers no link for a hit without a timestamp', async () => {
    mocks.sessionsSearchMessages.mockResolvedValue({
      results: [{
        ...RESPONSE.results[0]!,
        hits: [
          { index: 1, role: 'user', snippet: 'no timestamp here retry' },
          { index: 2, role: 'user', ts: '2026-11-01T10:00:00Z', snippet: 'has one retry' },
        ],
      }],
    })
    await openAndType('retry')

    expect(await screen.findAllByRole('option')).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: 'Copy link to message' })).toHaveLength(1)
  })

  it('tells the person when the clipboard refuses the link', async () => {
    mocks.copyToClipboard.mockResolvedValue(false)
    await openAndType('retry budget')
    const [first] = await screen.findAllByRole('button', { name: 'Copy link to message' })

    await act(async () => { fireEvent.click(first!) })

    expect(await screen.findByTestId('global-chat-search-copy-error')).toBeInTheDocument()
    expect(screen.queryByText('Copied')).not.toBeInTheDocument()
  })

  it('tells a refused copy on a hit far down the list outside the scrolling list, with no check on the row', async () => {
    mocks.copyToClipboard.mockResolvedValue(false)
    const hits = Array.from({ length: 12 }, (_, i) => ({
      index: i, role: 'user', ts: `2026-11-01T10:00:${String(i).padStart(2, '0')}Z`, mid: `m-${i}`, snippet: `retry budget hit ${i}`,
    }))
    mocks.sessionsSearchMessages.mockResolvedValue({ results: [{ ...RESPONSE.results[0]!, hit_count: 12, hits }] })
    await openAndType('retry budget')
    const buttons = await screen.findAllByRole('button', { name: 'Copy link to message' })
    expect(buttons).toHaveLength(12)
    const last = buttons[11]!

    await act(async () => { fireEvent.click(last) })

    const notice = await screen.findByTestId('global-chat-search-copy-error')
    const list = screen.getByRole('listbox', { name: 'Search results' })
    // The notice is not a child of the list that scrolls, so it cannot be scrolled out of view.
    expect(list).not.toContainElement(notice)
    expect(notice.closest('[aria-live="polite"]')).not.toBeNull()
    // The row shows no check and says nothing was copied.
    expect(last.querySelector('.lucide-check')).toBeNull()
    expect(last).toHaveAttribute('title', 'Copy link to message')
    expect(screen.queryByText('Copied')).not.toBeInTheDocument()
  })

  it('says so when nothing matches', async () => {
    mocks.sessionsSearchMessages.mockResolvedValue({ results: [] })
    await openAndType('nothing here')

    expect(await screen.findByText('No messages match')).toBeInTheDocument()
  })
})

describe('sinceFor', () => {
  const now = Date.UTC(2026, 10, 16, 15, 0, 0)

  it('maps each date preset to a lower bound in seconds', () => {
    expect(sinceFor('any', now)).toBeUndefined()
    expect(sinceFor('week', now)).toBe(now / 1000 - 7 * 86_400)
    expect(sinceFor('month', now)).toBe(now / 1000 - 30 * 86_400)
    const today = sinceFor('today', now)!
    expect(today).toBeLessThanOrEqual(now / 1000)
    expect(now / 1000 - today).toBeLessThan(86_400)
  })
})

describe('matchRanges', () => {
  it('marks each query word, merges overlaps and skips excluded and one-letter words', () => {
    expect(matchRanges('Retry the retry budget', 'retry -the a')).toEqual([[0, 5], [10, 15]])
    expect(matchRanges('abcabc', 'abc bca')).toEqual([[0, 6]])
  })
})
