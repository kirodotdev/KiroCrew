/**
 * A chat's "Use workflows" setting: read from the chat's selection-capabilities
 * answer, set for that chat with one post, the agent's read-back shown after it,
 * and the chat's value kept when the agent refuses.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import { useKasWorkflowLaunch } from './useKasWorkflowLaunch'

vi.mock('../../../api/client', () => ({
  api: { chatSlotSelectionCapabilities: vi.fn(), chatSlotWorkflowLaunch: vi.fn() },
}))

const readCapabilities = vi.mocked(api.chatSlotSelectionCapabilities)
const writeLaunch = vi.mocked(api.chatSlotWorkflowLaunch)

const OPTIONS = [
  { value: 'when-asked', name: 'When asked' },
  { value: 'large-tasks', name: 'Large tasks only' },
  { value: 'delegate-all', name: 'Delegate all work' },
]

function capabilities(value?: string) {
  return {
    known: true,
    backend: 'kas',
    ...(value === undefined ? {} : { workflow_launch: { value, options: OPTIONS } }),
  }
}

describe('useKasWorkflowLaunch', () => {
  let qc: QueryClient
  beforeEach(() => {
    readCapabilities.mockReset()
    writeLaunch.mockReset()
    qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  })
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)

  it("reads the chat's option from its selection capabilities", async () => {
    // Given: a chat whose session runs Large tasks only
    readCapabilities.mockResolvedValue(capabilities('large-tasks'))

    // When: the hook reads the chat
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })

    // Then: it gives the option and the value to show
    await waitFor(() => expect(result.current.setting).not.toBeNull())
    expect(readCapabilities).toHaveBeenCalledWith('chat-1', expect.any(AbortSignal))
    expect(result.current.setting).toEqual({ value: 'large-tasks', options: OPTIONS })
    expect(result.current.shownValue).toBe('large-tasks')
  })

  it('gives nothing for a chat that offers no option', async () => {
    // Given: a chat whose session offers no workflow use option
    readCapabilities.mockResolvedValue(capabilities())

    // When: the hook reads the chat
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })

    // Then: there is nothing to draw
    await waitFor(() => expect(readCapabilities).toHaveBeenCalled())
    await waitFor(() => expect(qc.getQueryData(['slot-selection-capabilities', 'chat-1'])).toBeDefined())
    expect(result.current.setting).toBeNull()
    expect(result.current.shownValue).toBeNull()
  })

  it("posts the pick for this chat and shows the agent's read-back", async () => {
    // Given: a chat on the default
    readCapabilities.mockResolvedValue(capabilities('when-asked'))
    writeLaunch.mockResolvedValue({ ok: true, workflow_launch: { value: 'delegate-all', options: OPTIONS } })
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('when-asked'))

    // When: the person picks As much as possible
    act(() => { result.current.choose('delegate-all') })

    // Then: the chat's write carries the value id and the read-back is what shows
    await waitFor(() => expect(result.current.pending).toBe(false))
    expect(writeLaunch).toHaveBeenCalledWith('chat-1', 'delegate-all')
    expect(result.current.setting?.value).toBe('delegate-all')
    expect(result.current.shownValue).toBe('delegate-all')
    expect(result.current.errorMessage).toBeNull()
    expect(result.current.notSaved).toBe(false)
  })

  it('shows a pick the session took but the gateway could not save as taken and not saved, until the next pick', async () => {
    // Given: a gateway that cannot save the person's pick
    readCapabilities.mockResolvedValue(capabilities('when-asked'))
    writeLaunch.mockResolvedValueOnce({ ok: true, workflow_launch: { value: 'delegate-all', options: OPTIONS }, not_saved: true })
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('when-asked'))

    // When: the person picks a value the live session takes
    act(() => { result.current.choose('delegate-all') })

    // Then: the chat shows it with no refusal, and the hook says it was not saved
    await waitFor(() => expect(result.current.notSaved).toBe(true))
    expect(result.current.shownValue).toBe('delegate-all')
    expect(result.current.errorMessage).toBeNull()

    // And: a later pick that is saved clears it
    writeLaunch.mockResolvedValueOnce({ ok: true, workflow_launch: { value: 'large-tasks', options: OPTIONS } })
    act(() => { result.current.choose('large-tasks') })
    await waitFor(() => expect(result.current.setting?.value).toBe('large-tasks'))
    expect(result.current.notSaved).toBe(false)
  })

  it('still says so after the menu that made the pick was closed and opened again', async () => {
    // Given: a pick the gateway could not save, made in a menu that then closed
    readCapabilities.mockResolvedValue(capabilities('delegate-all'))
    writeLaunch.mockResolvedValueOnce({ ok: true, workflow_launch: { value: 'delegate-all', options: OPTIONS }, not_saved: true })
    const first = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(first.result.current.setting?.value).toBe('delegate-all'))
    act(() => { first.result.current.choose('delegate-all') })
    await waitFor(() => expect(first.result.current.notSaved).toBe(true))
    first.unmount()

    // When: the menu opens again, for this chat and for another
    const again = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    const other = renderHook(() => useKasWorkflowLaunch('chat-2'), { wrapper })

    // Then: this chat's row still says new chats will not start on it
    expect(again.result.current.notSaved).toBe(true)
    expect(other.result.current.notSaved).toBe(false)
  })

  it('says nothing of the unsaved pick while the next one is on its way, nor once another chat saved one', async () => {
    // Given: a pick the gateway could not save
    readCapabilities.mockResolvedValue(capabilities('delegate-all'))
    writeLaunch.mockResolvedValueOnce({ ok: true, workflow_launch: { value: 'delegate-all', options: OPTIONS }, not_saved: true })
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('delegate-all'))
    act(() => { result.current.choose('delegate-all') })
    await waitFor(() => expect(result.current.notSaved).toBe(true))

    // When: the person picks another value, which the gateway has not answered
    let refuse: (reason: Error) => void = () => {}
    writeLaunch.mockReturnValueOnce(new Promise((_, reject) => { refuse = reject }))
    act(() => { result.current.choose('large-tasks') })

    // Then: the row names that value, so it does not say that it was not saved
    await waitFor(() => expect(result.current).toMatchObject({ pending: true, shownValue: 'large-tasks', notSaved: false }))
    await act(async () => { refuse(new Error('refused')) })
    await waitFor(() => expect(result.current.notSaved).toBe(true))

    // When: another chat's pick is saved
    writeLaunch.mockResolvedValueOnce({ ok: true, workflow_launch: { value: 'delegate-all', options: OPTIONS } })
    const other = renderHook(() => useKasWorkflowLaunch('chat-2'), { wrapper })
    act(() => { other.result.current.choose('delegate-all') })

    // Then: new chats start on a saved value again
    await waitFor(() => expect(result.current.notSaved).toBe(false))
  })

  it('still says so after a later pick the agent refused', async () => {
    // Given: a pick the gateway could not save
    readCapabilities.mockResolvedValue(capabilities('delegate-all'))
    writeLaunch.mockResolvedValueOnce({ ok: true, workflow_launch: { value: 'delegate-all', options: OPTIONS }, not_saved: true })
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('delegate-all'))
    act(() => { result.current.choose('delegate-all') })
    await waitFor(() => expect(result.current.notSaved).toBe(true))

    // When: the next pick is refused, so the chat keeps the first one
    writeLaunch.mockRejectedValueOnce(new Error('refused'))
    act(() => { result.current.choose('large-tasks') })
    await waitFor(() => expect(result.current.errorMessage).not.toBeNull())

    // Then: new chats still do not start on the value this chat keeps
    expect(result.current.notSaved).toBe(true)
  })

  it('shows a refusal that came after the menu closed when it opens again, and that once', async () => {
    // Given: a pick whose menu closes while the agent has not answered
    readCapabilities.mockResolvedValue(capabilities('when-asked'))
    let refuse: (reason: Error) => void = () => {}
    writeLaunch.mockReturnValueOnce(new Promise((_, reject) => { refuse = reject }))
    const first = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(first.result.current.setting?.value).toBe('when-asked'))
    act(() => { first.result.current.choose('large-tasks') })
    await waitFor(() => expect(first.result.current.pending).toBe(true))
    first.unmount()

    // When: the menu opens again before the answer, which then is a refusal
    const second = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    expect(second.result.current).toMatchObject({ pending: true, shownValue: 'large-tasks', errorMessage: null })
    second.unmount()
    await act(async () => { refuse(new Error('the agent did not answer')) })
    const third = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })

    // Then: the row says so and shows the chat's own value, and the next menu does not repeat it
    expect(third.result.current).toMatchObject({ pending: false, shownValue: 'when-asked' })
    expect(third.result.current.errorMessage).toContain('the agent did not answer')
    third.unmount()
    expect(renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper }).result.current.errorMessage).toBeNull()
  })

  it.each([
    ['a saved pick makes another chat with no session read its value again', false],
    ['a pick that could not be saved for new chats makes a chat on the same session read its value again', true],
  ])('%s', async (_, notSaved) => {
    // Given: this chat, another chat in view and a third one read earlier
    readCapabilities.mockResolvedValue(capabilities('when-asked'))
    qc.setQueryData(['slot-selection-capabilities', 'chat-3'], capabilities('when-asked'))
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    const other = renderHook(() => useKasWorkflowLaunch('chat-2'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('when-asked'))
    await waitFor(() => expect(other.result.current.setting?.value).toBe('when-asked'))
    readCapabilities.mockClear()

    // When: the person picks a value here, which the other chat's next read answers too
    readCapabilities.mockResolvedValue(capabilities('delegate-all'))
    writeLaunch.mockResolvedValue({
      ok: true,
      workflow_launch: { value: 'delegate-all', options: OPTIONS },
      ...(notSaved ? { not_saved: true } : {}),
    })
    act(() => { result.current.choose('delegate-all') })
    await waitFor(() => expect(result.current.setting?.value).toBe('delegate-all'))

    // Then: the pick re-reads the chat in view and marks the other stale; this chat keeps its read-back
    await waitFor(() => expect(other.result.current.setting?.value).toBe('delegate-all'))
    await waitFor(() => expect(qc.isFetching()).toBe(0))
    expect(readCapabilities.mock.calls.map(([slot]) => slot)).toEqual(['chat-2'])
    expect(qc.getQueryState(['slot-selection-capabilities', 'chat-3'])?.isInvalidated).toBe(true)
  })

  it('a saved pick starts another chat\'s first read again when it was still on its way', async () => {
    // Given: another chat whose first read, of the earlier value, has not answered
    let early: (body: Awaited<ReturnType<typeof api.chatSlotSelectionCapabilities>>) => void = () => {}
    readCapabilities.mockImplementation(slot =>
      slot === 'chat-2' ? new Promise(resolve => { early = resolve }) : Promise.resolve(capabilities('when-asked')))
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    const other = renderHook(() => useKasWorkflowLaunch('chat-2'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('when-asked'))

    // When: a pick is saved here, and only then does that read answer
    readCapabilities.mockResolvedValue(capabilities('delegate-all'))
    writeLaunch.mockResolvedValue({ ok: true, workflow_launch: { value: 'delegate-all', options: OPTIONS } })
    act(() => { result.current.choose('delegate-all') })
    await waitFor(() => expect(result.current.setting?.value).toBe('delegate-all'))
    await act(async () => early(capabilities('when-asked')))

    // Then: the other chat shows the value its next prompt runs on
    await waitFor(() => expect(other.result.current.setting?.value).toBe('delegate-all'))
  })

  it('keeps a pick with the chat it was made in when the surface moves to another chat', async () => {
    // Given: two chats on different values, and a pick for the first still on its way
    readCapabilities.mockImplementation(async slot => capabilities(slot === 'chat-1' ? 'when-asked' : 'large-tasks'))
    let answer: (body: Awaited<ReturnType<typeof api.chatSlotWorkflowLaunch>>) => void = () => {}
    writeLaunch.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const { result, rerender } = renderHook(({ slot }) => useKasWorkflowLaunch(slot), { wrapper, initialProps: { slot: 'chat-1' } })
    await waitFor(() => expect(result.current.shownValue).toBe('when-asked'))
    act(() => result.current.choose('delegate-all'))
    await waitFor(() => expect(result.current.pending).toBe(true))

    // When: the surface shows the second chat, then the first chat's pick is answered, unsaved
    rerender({ slot: 'chat-2' })
    await waitFor(() => expect(result.current.shownValue).toBe('large-tasks'))
    expect(result.current.pending).toBe(false)
    await act(async () => answer({ ok: true, not_saved: true, workflow_launch: { value: 'delegate-all', options: OPTIONS } }))

    // Then: the second chat keeps its value and says nothing of the pick; the first took it
    expect(result.current.shownValue).toBe('large-tasks')
    expect(result.current.notSaved).toBe(false)
    expect(qc.getQueryData(['slot-selection-capabilities', 'chat-1'])).toMatchObject({ workflow_launch: { value: 'delegate-all' } })
    rerender({ slot: 'chat-1' })
    expect(result.current.notSaved).toBe(true)
  })

  it('keeps the earlier value and says why when the agent refuses the pick', async () => {
    // Given: a chat whose agent refuses the change
    readCapabilities.mockResolvedValue(capabilities('when-asked'))
    writeLaunch.mockRejectedValue(new Error('Kiro Agent did not accept the change to Use workflows. This chat keeps its earlier setting.'))
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('when-asked'))

    // When: the person picks another value
    act(() => { result.current.choose('large-tasks') })

    // Then: the chat still shows its value and the person is told
    await waitFor(() => expect(result.current.errorMessage).not.toBeNull())
    expect(result.current.errorMessage).toContain('keeps its earlier setting')
    expect(result.current.setting?.value).toBe('when-asked')
    expect(result.current.shownValue).toBe('when-asked')
  })

  it("drops the option when the agent's reply no longer offers it", async () => {
    // Given: a chat whose agent answers the write without the option
    readCapabilities.mockResolvedValue(capabilities('when-asked'))
    writeLaunch.mockResolvedValue({ ok: true })
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })
    await waitFor(() => expect(result.current.setting?.value).toBe('when-asked'))

    // When: the person picks a value
    act(() => { result.current.choose('large-tasks') })

    // Then: the chat offers nothing any more
    await waitFor(() => expect(result.current.pending).toBe(false))
    expect(result.current.setting).toBeNull()
  })

  it("rides out a gateway restart on the read it shares with the composer's pickers", async () => {
    // Given: a read that goes unanswered twice while the gateway restarts, then answers
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })
    readCapabilities
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValue(capabilities('large-tasks'))

    // When: the hook reads the chat
    const { result } = renderHook(() => useKasWorkflowLaunch('chat-1'), { wrapper })

    // Then: the read is asked again until it is answered, and the chat's value shows
    await waitFor(() => expect(result.current.setting?.value).toBe('large-tasks'))
    expect(readCapabilities).toHaveBeenCalledTimes(3)
  })

  it('reads nothing without a chat', () => {
    // Given / When: no chat is open
    const { result } = renderHook(() => useKasWorkflowLaunch(null), { wrapper })

    // Then: nothing is read
    expect(readCapabilities).not.toHaveBeenCalled()
    expect(result.current.setting).toBeNull()
  })
})
