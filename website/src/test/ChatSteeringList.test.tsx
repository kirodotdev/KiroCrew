/**
 * "Steering in this chat", under the Context breakdown tab: one list item per
 * steering file, each saying where the file comes from, when it applies, and
 * whether it reaches this chat, as text a screen reader reads too.
 */
import { describe, it, expect, afterEach, onTestFinished, vi } from 'vitest'
import { act, render, screen, cleanup, waitFor, within } from '@testing-library/react'

import { ApiError } from '../api/apiError'
import type { ChatSteering } from '../api/client/chatSlotSettings'
import { ChatSteeringList, ChatSteeringListView } from '../pages/ChatSteeringList'
import { pendingSteeringReveal, requestSteeringReveal } from '../lib/chatSteeringReveal'
import { sseSlots, updateSlot } from '../store/dashboardSlice'
import { createTestStore, renderWithProviders } from './helpers'

const steeringMock = vi.fn()
const switchMock = vi.fn()
vi.mock('../api/client', () => ({
  api: {
    chatSlotSteering: (slot: string) => steeringMock(slot),
    chatSlotSteeringSwitch: (slot: string, path: string, off: boolean) => switchMock(slot, path, off),
  },
}))

afterEach(() => {
  cleanup()
  steeringMock.mockReset()
  switchMock.mockReset()
})

const data: ChatSteering = {
  provider: 'codex',
  files: [
    { name: 'style.md', path: '~/.kiro/steering/style.md', source: 'global', applies: 'always', reaches: 'no', reason: 'harness_has_no_path' },
    { name: 'own.md', path: '~/standards/own.md', source: 'folder', applies: 'always', reaches: 'yes', reason: '' },
    { name: 'review.md', path: '~/p/.kiro/steering/review.md', source: 'project', applies: 'manual', reaches: 'harness', reason: 'harness_native' },
  ],
}

describe('ChatSteeringListView', () => {
  it('names the section and lists one item per file', () => {
    render(<ChatSteeringListView data={data} />)
    const section = screen.getByRole('region', { name: 'Steering in this chat' })
    const items = within(section).getAllByRole('listitem')
    expect(items.map(item => within(item).getByText(/\.md$/).textContent)).toEqual(['style.md', 'own.md', 'review.md'])
  })

  it('says plainly when a file does not reach the chat, and why', () => {
    render(<ChatSteeringListView data={data} />)
    const [style, own, review] = screen.getAllByRole('listitem')
    expect(style).toHaveTextContent('Global · Always applies')
    expect(style).toHaveTextContent("Not included: this chat's agent harness doesn't load global or project steering")
    expect(own).toHaveTextContent('Folder · Always applies')
    expect(own).toHaveTextContent('Included in this chat')
    expect(review).toHaveTextContent('Project · Applies when asked for')
    expect(review).toHaveTextContent('Loaded by the agent harness')
  })

  it('says project steering is off in a chat with no project, unless Project rows came anyway', () => {
    const notice = "Project steering isn't loaded: this chat has no project."
    const globalOnly: ChatSteering = { provider: 'codex', files: [data.files[0]] }
    const { rerender } = render(<ChatSteeringListView data={globalOnly} noProject />)
    expect(screen.getByText(notice)).toBeInTheDocument()
    rerender(<ChatSteeringListView data={data} noProject />)
    expect(screen.queryByText(notice)).toBeNull()
    rerender(<ChatSteeringListView data={globalOnly} />)
    expect(screen.queryByText(notice)).toBeNull()
  })

  it('shows an empty state instead of an empty list', () => {
    render(<ChatSteeringListView data={{ provider: 'kas', files: [] }} />)
    expect(screen.queryByRole('list')).toBeNull()
    expect(screen.getByText('No steering files apply to this chat.')).toBeInTheDocument()
  })
})

describe('ChatSteeringList', () => {
  it('takes the no-project notice from the chat\'s own project', async () => {
    steeringMock.mockResolvedValue({ provider: 'codex', files: [] })
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'chat-1', messages: 0, running: false, project: '' }] as never))
    renderWithProviders(<ChatSteeringList slot="chat-1" />, { store })
    await screen.findByText(/this chat has no project/)
    act(() => {
      store.dispatch(updateSlot({ key: 'chat-1', project: '/p/one' }))
    })
    // The new project re-keys the read: wait for the list it answers, not the gap before it.
    await vi.waitFor(() => expect(steeringMock).toHaveBeenCalledTimes(2))
    await screen.findByText('No steering files apply to this chat.')
    expect(screen.queryByText(/this chat has no project/)).toBeNull()
  })

  it('reads the list again when the chat moves to another project', async () => {
    steeringMock.mockResolvedValue({ provider: 'codex', files: [] })
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'chat-1', messages: 0, running: false, project: '/p/one' }] as never))
    renderWithProviders(<ChatSteeringList slot="chat-1" />, {
      store,
      queryDefaults: { staleTime: Infinity },
    })
    await screen.findByText('No steering files apply to this chat.')
    expect(steeringMock).toHaveBeenCalledTimes(1)
    act(() => {
      store.dispatch(updateSlot({ key: 'chat-1', project: '/p/two' }))
    })
    await vi.waitFor(() => expect(steeringMock).toHaveBeenCalledTimes(2))
  })

  it('brings the list into view and rings it for a moment when a link asked for it', async () => {
    // Restored when the test ends, even when an assertion times out; restoreMocks undoes the spy.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    steeringMock.mockResolvedValue(data)
    const scrolled: ScrollIntoViewOptions[] = []
    vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(function (this: HTMLElement, arg?: boolean | ScrollIntoViewOptions) {
      if (this.tagName === 'H3') scrolled.push(arg as ScrollIntoViewOptions)
    })
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'chat-1', messages: 0, running: false, project: '/p' }] as never))
    // Another chat's request is not this list's.
    requestSteeringReveal('chat-2')
    const { unmount } = renderWithProviders(<ChatSteeringList slot="chat-1" />, { store })
    await screen.findByText('style.md')
    expect(screen.getByTestId('chat-steering-reveal')).not.toHaveAttribute('data-revealed')
    expect(scrolled).toEqual([])
    unmount()
    requestSteeringReveal('chat-1')
    renderWithProviders(<ChatSteeringList slot="chat-1" />, { store })
    await screen.findByText('style.md')
    await waitFor(() => expect(screen.getByTestId('chat-steering-reveal')).toHaveAttribute('data-revealed', 'true'))
    // The heading is centered, and the request is spent.
    expect(scrolled[0]).toEqual({ block: 'center', behavior: 'smooth' })
    expect(pendingSteeringReveal()).toBeNull()
    act(() => { vi.advanceTimersByTime(2100) })
    expect(screen.getByTestId('chat-steering-reveal')).not.toHaveAttribute('data-revealed')
  })

  function rekeyMidReveal() {
    let answer: (v: ChatSteering) => void = () => {}
    steeringMock.mockResolvedValueOnce(data).mockImplementationOnce(() => new Promise<ChatSteering>(r => { answer = r }))
    const headings: HTMLElement[] = []
    vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(function (this: HTMLElement) {
      if (this.tagName === 'H3' && !headings.includes(this)) headings.push(this)
    })
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'chat-1', messages: 0, running: false, project: '/p' }] as never))
    requestSteeringReveal('chat-1')
    const { rerender } = renderWithProviders(<ChatSteeringList slot="chat-1" />, { store })
    // The trace lands: its revision re-keys this read, and the list is drawn anew.
    const rekey = async () => {
      rerender(<ChatSteeringList slot="chat-1" revision={3} />)
      await waitFor(() => expect(screen.queryByText('style.md')).toBeNull())
      await act(async () => { answer(data) })
      await screen.findByText('style.md')
    }
    return { headings, rekey }
  }

  it('centers the list again when the breakdown above re-keys its read mid-reveal', async () => {
    const { headings, rekey } = rekeyMidReveal()
    await waitFor(() => expect(headings).toHaveLength(1))
    await rekey()
    await waitFor(() => expect(headings).toHaveLength(2))
    expect(headings[1].isConnected).toBe(true)
  })

  it('leaves the reader where they scrolled when the list is drawn again', async () => {
    const { headings, rekey } = rekeyMidReveal()
    await waitFor(() => expect(headings).toHaveLength(1))
    act(() => { window.dispatchEvent(new WheelEvent('wheel', { deltaY: 120 })) })
    expect(screen.getByTestId('chat-steering-reveal')).not.toHaveAttribute('data-revealed')
    await rekey()
    expect(headings).toHaveLength(1)
  })

  it('drops the request when the reader scrolls before the rows arrive', async () => {
    let answer: (v: ChatSteering) => void = () => {}
    steeringMock.mockImplementationOnce(() => new Promise<ChatSteering>(r => { answer = r }))
    const scrolled: Element[] = []
    vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(function (this: HTMLElement) { scrolled.push(this) })
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'chat-1', messages: 0, running: false, project: '/p' }] as never))
    requestSteeringReveal('chat-1')
    renderWithProviders(<ChatSteeringList slot="chat-1" />, { store })
    await waitFor(() => expect(steeringMock).toHaveBeenCalledTimes(1))
    act(() => { window.dispatchEvent(new WheelEvent('wheel', { deltaY: 120 })) })
    expect(pendingSteeringReveal()).toBeNull()
    await act(async () => { answer(data) })
    await screen.findByText('style.md')
    expect(screen.getByTestId('chat-steering-reveal')).not.toHaveAttribute('data-revealed')
    expect(scrolled).toEqual([])
  })

  it('drops a request whose read failed, so a later visit does not jump', async () => {
    steeringMock.mockRejectedValue(new Error('boom'))
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'chat-1', messages: 0, running: false, project: '/p' }] as never))
    requestSteeringReveal('chat-1')
    renderWithProviders(<ChatSteeringList slot="chat-1" />, { store })
    await screen.findByText('boom')
    await waitFor(() => expect(pendingSteeringReveal()).toBeNull())
  })

  it('jumps rather than glides, and does not fade, for reduced motion', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation(q => ({
      matches: q.includes('reduce'), media: q, onchange: null,
      addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
    }) as MediaQueryList)
    const scrolled: ScrollIntoViewOptions[] = []
    vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(function (this: HTMLElement, arg?: boolean | ScrollIntoViewOptions) {
      if (this.tagName === 'H3') scrolled.push(arg as ScrollIntoViewOptions)
    })
    steeringMock.mockResolvedValue(data)
    const store = createTestStore()
    store.dispatch(sseSlots([{ key: 'chat-1', messages: 0, running: false, project: '/p' }] as never))
    requestSteeringReveal('chat-1')
    renderWithProviders(<ChatSteeringList slot="chat-1" />, { store })
    await screen.findByText('style.md')
    await waitFor(() => expect(screen.getByTestId('chat-steering-reveal')).toHaveAttribute('data-revealed', 'true'))
    expect(scrolled[0]).toEqual({ block: 'center', behavior: 'auto' })
    expect(screen.getByTestId('chat-steering-reveal').className).not.toContain('transition')
  })
})

describe('switching a file off for this chat', () => {
  const crewWritten = { name: 'style.md', path: '~/.kiro/steering/style.md', source: 'global' as const, applies: 'always' as const }

  it('switches a file Crew writes off, and the row says so', async () => {
    const off = { provider: 'claude_code', files: [{ ...crewWritten, reaches: 'no', reason: 'switched_off', switch: 'off' }] }
    steeringMock
      .mockResolvedValueOnce({ provider: 'claude_code', files: [{ ...crewWritten, reaches: 'yes', reason: '', switch: 'on' }] })
      .mockResolvedValue(off)
    switchMock.mockResolvedValue(off)
    renderWithProviders(<ChatSteeringList slot="chat-1" />)
    const toggle = await screen.findByRole('switch', { name: 'Use style.md in this chat' })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    act(() => toggle.click())
    expect(switchMock).toHaveBeenCalledWith('chat-1', '~/.kiro/steering/style.md', true)
    await screen.findByText('Switched off for this chat')
    expect(screen.getByRole('switch', { name: 'Use style.md in this chat' })).toHaveAttribute('aria-checked', 'false')
  })

  it('reads the shown list again after a save, in case it was re-keyed meanwhile', async () => {
    const off = { provider: 'claude_code', files: [{ ...crewWritten, reaches: 'no', reason: 'switched_off', switch: 'off' }] }
    steeringMock
      .mockResolvedValueOnce({ provider: 'claude_code', files: [{ ...crewWritten, reaches: 'yes', reason: '', switch: 'on' }] })
      .mockResolvedValue(off)
    switchMock.mockResolvedValue(off)
    renderWithProviders(<ChatSteeringList slot="chat-1" />)
    const toggle = await screen.findByRole('switch', { name: 'Use style.md in this chat' })
    expect(steeringMock).toHaveBeenCalledTimes(1)
    act(() => toggle.click())
    await vi.waitFor(() => expect(switchMock).toHaveBeenCalledTimes(1))
    await vi.waitFor(() => expect(steeringMock).toHaveBeenCalledTimes(2))
  })

  it('says in plain words why a switch failed, and reads the list again when it moved', async () => {
    steeringMock.mockResolvedValue({ provider: 'claude_code', files: [{ ...crewWritten, reaches: 'yes', reason: '', switch: 'on' }] })
    const body = JSON.stringify({ error: 'raw server text', code: 'session_changed' })
    switchMock.mockRejectedValue(new ApiError(409, 'raw server text', body))
    renderWithProviders(<ChatSteeringList slot="chat-1" />)
    const toggle = await screen.findByRole('switch', { name: 'Use style.md in this chat' })
    expect(steeringMock).toHaveBeenCalledTimes(1)
    act(() => toggle.click())
    await screen.findByText(
      'This chat moved to another session while saving, so nothing changed. The list is up to date now. Try again.',
    )
    expect(screen.queryByText('raw server text')).toBeNull()
    await vi.waitFor(() => expect(steeringMock).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('switch', { name: 'Use style.md in this chat' })).toHaveAttribute('aria-checked', 'true')
  })

  it('reads the list again after a failed save, which may still have applied', async () => {
    steeringMock
      .mockResolvedValueOnce({ provider: 'claude_code', files: [{ ...crewWritten, reaches: 'yes', reason: '', switch: 'on' }] })
      .mockResolvedValue({ provider: 'claude_code', files: [{ ...crewWritten, reaches: 'no', reason: 'switched_off', switch: 'off' }] })
    const body = JSON.stringify({ error: 'raw server text', code: 'write_failed' })
    switchMock.mockRejectedValue(new ApiError(500, 'raw server text', body))
    renderWithProviders(<ChatSteeringList slot="chat-1" />)
    const toggle = await screen.findByRole('switch', { name: 'Use style.md in this chat' })
    act(() => toggle.click())
    await screen.findByText('The switch may not have been saved. The list now shows what is stored.')
    await screen.findByText('Switched off for this chat')
    expect(steeringMock).toHaveBeenCalledTimes(2)
  })

  it('reads the list again when the reply is lost, since the save may have applied', async () => {
    steeringMock
      .mockResolvedValueOnce({ provider: 'claude_code', files: [{ ...crewWritten, reaches: 'yes', reason: '', switch: 'on' }] })
      .mockResolvedValue({ provider: 'claude_code', files: [{ ...crewWritten, reaches: 'no', reason: 'switched_off', switch: 'off' }] })
    switchMock.mockRejectedValue(new TypeError('Failed to fetch'))
    renderWithProviders(<ChatSteeringList slot="chat-1" />)
    const toggle = await screen.findByRole('switch', { name: 'Use style.md in this chat' })
    act(() => toggle.click())
    await screen.findByText('Switched off for this chat')
    expect(steeringMock).toHaveBeenCalledTimes(2)
  })

  it('offers no switch where the harness loads the file, and says why', () => {
    render(<ChatSteeringListView
      data={{ provider: 'kas', files: [{ ...crewWritten, reaches: 'harness', reason: 'harness_native', switch: 'unavailable' }] }}
      onSwitch={() => {}}
    />)
    expect(screen.queryByRole('switch')).toBeNull()
    expect(screen.getByText("Can't be switched off here: the agent harness loads this file itself")).toBeInTheDocument()
  })
})
