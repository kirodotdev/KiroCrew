/** The history search's hand-offs to the transcript beside it: the query it
 *  reports for the transcript's marks (`onQueryChange`) and "Show in chat"
 *  (`onShowInChat`) on a result row, by Shift+Enter and in the preview. */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { renderWithProviders } from '../../test/helpers'

const mocks = vi.hoisted(() => ({
  chatHistorySearch: vi.fn(),
  chatHistoryAround: vi.fn(),
  chatHistoryCounts: vi.fn(),
  mobile: false,
}))

vi.mock('../../hooks/useIsMobile', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/useIsMobile')>()),
  useIsMobile: () => mocks.mobile,
}))

vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return {
    ...real,
    api: new Proxy(real.api, {
      get(target, prop, receiver) {
        if (prop === 'chatHistorySearch') return mocks.chatHistorySearch
        if (prop === 'chatHistoryAround') return mocks.chatHistoryAround
        if (prop === 'chatHistoryCounts') return mocks.chatHistoryCounts
        return Reflect.get(target, prop, receiver)
      },
    }),
  }
})

import ChatHistorySearch, { canShowInChat } from './ChatHistorySearch'

const HITS = {
  hits: [
    { index: 40, role: 'assistant', ts: '2026-11-20T10:00:05Z', mid: 'm-40', snippet: 'the plum report is ready' },
    { index: 12, role: 'user', ts: '2026-11-18T09:00:00Z', mid: 'm-12', snippet: 'where is the plum report' },
  ],
  next_before: null,
  total: 50,
}
const AROUND = {
  messages: [{ role: 'assistant', content: 'the plum report is ready', cls: 'msg msg-a', ts: '2026-11-20T10:00:05Z', meta: { mid: 'm-40' } }],
  start: 40,
  end: 41,
  total: 50,
  has_earlier: false,
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 10, 23, 15, 0))
  mocks.chatHistorySearch.mockReset().mockResolvedValue(HITS)
  mocks.chatHistoryAround.mockReset().mockResolvedValue(AROUND)
  mocks.chatHistoryCounts.mockReset().mockReturnValue(new Promise(() => {}))
  mocks.mobile = false
})

afterEach(() => { vi.useRealTimers(); vi.clearAllMocks() })

function open({ onShowInChat, onQueryChange }: { onShowInChat?: ReturnType<typeof vi.fn>; onQueryChange?: ReturnType<typeof vi.fn> } = {}) {
  const onClose = vi.fn()
  const view = renderWithProviders(<ChatHistorySearch slotKey="chat-7" onClose={onClose} onShowInChat={onShowInChat} onQueryChange={onQueryChange} />)
  return { view, onClose, input: screen.getByRole('textbox', { name: 'Search this chat' }) }
}

describe('ChatHistorySearch reports its query for the transcript', () => {
  it('reports the settled query, nothing at once on clear, and nothing when it unmounts', async () => {
    const onQueryChange = vi.fn()
    const { view, input } = open({ onQueryChange })
    expect(onQueryChange).toHaveBeenLastCalledWith('')
    fireEvent.change(input, { target: { value: 'plum' } })
    await waitFor(() => expect(onQueryChange).toHaveBeenLastCalledWith('plum'))
    // One character is under the search's minimum: nothing is marked.
    fireEvent.change(input, { target: { value: 'p' } })
    await waitFor(() => expect(onQueryChange).toHaveBeenLastCalledWith(''))
    fireEvent.change(input, { target: { value: 'plum' } })
    await waitFor(() => expect(onQueryChange).toHaveBeenLastCalledWith('plum'))
    // Clearing the field takes the marks away now, not after the debounce.
    fireEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    expect(onQueryChange).toHaveBeenLastCalledWith('')
    fireEvent.change(input, { target: { value: 'report' } })
    await waitFor(() => expect(onQueryChange).toHaveBeenLastCalledWith('report'))
    onQueryChange.mockClear()
    view.unmount()
    expect(onQueryChange).toHaveBeenCalledWith('')
  })
})

describe('ChatHistorySearch "Show in chat"', () => {
  it('offers no control where the host has no transcript', async () => {
    const { input } = open()
    fireEvent.change(input, { target: { value: 'plum' } })
    await screen.findAllByRole('option')
    expect(screen.queryByTestId('chat-history-show-in-chat')).toBeNull()
    fireEvent.click(screen.getAllByRole('option')[0])
    await screen.findByTestId('chat-history-preview')
    expect(screen.queryByRole('button', { name: 'Show in chat' })).toBeNull()
  })

  it("shows a row's hit in the chat from the row, without opening the preview", async () => {
    const onShowInChat = vi.fn()
    const { input, onClose } = open({ onShowInChat })
    fireEvent.change(input, { target: { value: 'plum' } })
    const options = await screen.findAllByRole('option')
    const chips = screen.getAllByTestId('chat-history-show-in-chat')
    expect(chips).toHaveLength(2)
    // The option owns the action for both pointer and keyboard input. Its
    // description makes that second action discoverable without nesting a control.
    expect(chips[1]).toHaveAttribute('aria-hidden', 'true')
    expect(options[1]).toHaveAttribute('aria-keyshortcuts', 'Shift+Enter')
    const descriptionId = options[1].getAttribute('aria-describedby')
    expect(descriptionId).toBeTruthy()
    expect(document.getElementById(descriptionId!)).toHaveTextContent('Show in chat')
    expect(within(options[1]).getByText('Show in chat')).toBe(within(chips[1]).getByText('Show in chat'))
    fireEvent.click(chips[1])
    expect(onShowInChat).toHaveBeenCalledTimes(1)
    expect(onShowInChat).toHaveBeenCalledWith(HITS.hits[1])
    expect(screen.queryByTestId('chat-history-preview')).toBeNull()
    expect(options[1]).toHaveAttribute('aria-selected', 'true')
    expect(onClose).not.toHaveBeenCalled()
  })

  it('shows the active hit with Shift+Enter in the field or on the row, and plain Enter still previews', async () => {
    const onShowInChat = vi.fn()
    const { input } = open({ onShowInChat })
    fireEvent.change(input, { target: { value: 'plum' } })
    await screen.findAllByRole('option')
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true })
    expect(onShowInChat).toHaveBeenLastCalledWith(HITS.hits[1])
    expect(screen.queryByTestId('chat-history-preview')).toBeNull()
    fireEvent.keyDown(screen.getAllByRole('option')[0], { key: 'Enter', shiftKey: true })
    expect(onShowInChat).toHaveBeenLastCalledWith(HITS.hits[0])
    expect(onShowInChat).toHaveBeenCalledTimes(2)
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(await screen.findByTestId('chat-history-preview')).toBeInTheDocument()
    expect(onShowInChat).toHaveBeenCalledTimes(2)
  })

  it("shows the previewed hit from the preview's header and keeps the preview", async () => {
    const onShowInChat = vi.fn()
    const { input } = open({ onShowInChat })
    fireEvent.change(input, { target: { value: 'plum' } })
    fireEvent.click((await screen.findAllByRole('option'))[0])
    const button = await screen.findByRole('button', { name: 'Show in chat' })
    expect(screen.getByRole('button', { name: 'Back to results' }).parentElement).toBe(button.parentElement)
    fireEvent.click(button)
    expect(onShowInChat).toHaveBeenCalledWith(HITS.hits[0])
    expect(screen.getByTestId('chat-history-preview')).toBeInTheDocument()
  })

  it.each([[true, 1], [false, 0]])('on a phone (%s) Show in chat ends the search that covers the chat', async (mobile, closes) => {
    mocks.mobile = mobile
    const onShowInChat = vi.fn()
    const { input, onClose } = open({ onShowInChat })
    fireEvent.change(input, { target: { value: 'plum' } })
    await screen.findAllByRole('option')
    act(() => { fireEvent.click(screen.getAllByTestId('chat-history-show-in-chat')[0]) })
    expect(onShowInChat).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(closes)
  })

  it('offers nothing for a hit with neither an id nor a time to find it by', async () => {
    mocks.chatHistorySearch.mockResolvedValue({ hits: [{ index: 5, role: 'user', snippet: 'plum without a stamp' }], next_before: null, total: 6 })
    const onShowInChat = vi.fn()
    const { input } = open({ onShowInChat })
    fireEvent.change(input, { target: { value: 'plum' } })
    await screen.findAllByRole('option')
    expect(screen.queryByTestId('chat-history-show-in-chat')).toBeNull()
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true })
    expect(onShowInChat).not.toHaveBeenCalled()
    expect(canShowInChat({ index: 1, role: 'user', snippet: '', mid: 'm-1' })).toBe(true)
    expect(canShowInChat({ index: 1, role: 'user', snippet: '', ts: '2026-11-18T09:00:00Z' })).toBe(true)
  })
})
