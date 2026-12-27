/**
 * A goal editor left open as an embedded pane goes offline sends no loop write:
 * the press is refused before the request, so nothing is queued and replayed on
 * reconnect.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import AutoNudgePopover from '../components/AutoNudgePopover'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { __resetForTests } from '../utils/goalDrafts'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

describe('AutoNudgePopover in an offline embedded pane', () => {
  beforeEach(() => {
    localStorage.clear()
    __resetForTests()
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({ loop: null }) })) as unknown as typeof fetch)
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('disables Start loop offline, so no loop request is sent', () => {
    const { store } = renderWithProviders(
      <AutoNudgePopover slotKey="chat-1-100" loop={null} open onOpenChange={() => {}} onChange={() => {}} onFired={() => {}} />,
    )
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.change(screen.getByPlaceholderText(/Describe what you want the agent to accomplish/i), { target: { value: 'ship it' } })
    const start = screen.getByRole('button', { name: /Start loop/i }) as HTMLButtonElement
    expect(start.disabled).toBe(false)
    act(() => { store.dispatch(sseDisconnected()) })
    const fetchMock = vi.mocked(fetch)
    fetchMock.mockClear()
    expect(start.disabled).toBe(true)
    fireEvent.click(start)
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/api/autonudge') && !String(u).includes('/slot/'))).toBe(false)
  })
})
