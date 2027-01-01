/**
 * A reply's More menu in an embedded pane that went offline: the fork entries
 * and Pin dim, say why, and refuse, as the row's Fork button does. A pin pressed
 * while the browser reads offline is sent now and fails, so nothing is replayed
 * by itself on reconnect.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { act, fireEvent, renderHook, screen } from '@testing-library/react'
import { QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { newQueryClient } from '../api/queryClient'
import { createElement, type ReactNode } from 'react'
import { renderWithProviders } from './helpers'
import { OfflineWatcher } from '../components/OfflineReading'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { useChatPins } from '../hooks/useChatPins'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div>{content}</div>,
}))
vi.mock('../api/pins', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/pins')>()
  return { PIN_PREVIEW_INPUT_MAX_CHARS: actual.PIN_PREVIEW_INPUT_MAX_CHARS, pinsApi: { list: vi.fn(), create: vi.fn(), remove: vi.fn() } }
})
import { pinsApi } from '../api/pins'

beforeEach(() => {
  vi.resetAllMocks()
  ;(pinsApi.list as ReturnType<typeof vi.fn>).mockResolvedValue({ pins: [] })
  ;(pinsApi.create as ReturnType<typeof vi.fn>).mockRejectedValue(new TypeError('Failed to fetch'))
})
afterEach(() => { onlineManager.setOnline(true) })

describe('reply More menu offline', () => {
  it('dims and refuses the fork entries and Pin', () => {
    const onFork = vi.fn(); const onForkWithModel = vi.fn(); const onForkWithMemoryMode = vi.fn(); const onTogglePin = vi.fn()
    const { store } = renderWithProviders(
      <AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} forkIndex={7} forkMessageId="row-42"
        onFork={onFork} onForkWithModel={onForkWithModel} onForkWithMemoryMode={onForkWithMemoryMode} forkDirectionChoice
        messageTs="2026-12-24T01:00:00Z" slotKey="s1" onTogglePin={onTogglePin} onQuoteMessage={() => {}} />,
    )
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    fireEvent.pointerDown(screen.getByTitle('More actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const ids = ['fork-from-here', 'fork-with-history', 'fork-with-model', 'fork-as-incognito', 'pin-menu-item']
    for (const id of ids) {
      const row = screen.getByTestId(id)
      expect(row.getAttribute('aria-disabled')).toBe('true')
      expect(row.hasAttribute('data-offline')).toBe(true)
      fireEvent.click(row)
    }
    expect(onFork).not.toHaveBeenCalled()
    expect(onForkWithModel).not.toHaveBeenCalled()
    expect(onForkWithMemoryMode).not.toHaveBeenCalled()
    expect(onTogglePin).not.toHaveBeenCalled()
  })

  it('sends a pin pressed while the browser reads offline, so it is never held for a replay', async () => {
    onlineManager.setOnline(false)
    // The pane's own client, whose default sends a write at once in an embedded pane.
    const qc = newQueryClient()
    const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)
    const { result } = renderHook(() => useChatPins('s1'), { wrapper })
    await act(async () => {
      await result.current.pinMessage({ mid: 'm-1', message_ts: '2026-12-24T01:00:00Z', role: 'assistant', preview: 'p' }).catch(() => {})
    })
    expect(pinsApi.create).toHaveBeenCalledTimes(1)
    expect(qc.getMutationCache().getAll().some(m => m.state.isPaused)).toBe(false)
  })
})

describe('Regenerate and the version on screen', () => {
  it('names the version this row pages to, and sends nothing while offline', () => {
    const onRegenerate = vi.fn()
    const { store } = renderWithProviders(<><OfflineWatcher />
      <AssistantMessage content="second" isStreaming={false} slotRunning={false} variantIdx={1}
        variants={[{ content: 'first' }, { content: 'second' }]} onRegenerate={onRegenerate} /></>)
    const press = () => fireEvent.click(screen.getByRole('button', { name: 'Regenerate response' }))
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(screen.getByRole('button', { name: 'Previous version' }))
    press()
    expect(onRegenerate.mock.calls).toEqual([[0]])
    act(() => { store.dispatch(sseDisconnected()) })
    press()
    expect(onRegenerate).toHaveBeenCalledTimes(1)
  })
})
