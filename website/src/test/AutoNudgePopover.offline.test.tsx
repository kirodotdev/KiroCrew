/**
 * A goal editor left open as an embedded pane goes offline sends no loop write:
 * the press is refused before the request, so nothing is queued and replayed on
 * reconnect.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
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

  it('refuses Start loop offline before any loop request is sent', async () => {
    const { store } = renderWithProviders(
      <AutoNudgePopover slotKey="chat-1-100" loop={null} open onOpenChange={() => {}} onChange={() => {}} onFired={() => {}} />,
    )
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    fireEvent.change(screen.getByPlaceholderText(/Describe what you want the agent to accomplish/i), { target: { value: 'ship it' } })
    const fetchMock = vi.mocked(fetch)
    fetchMock.mockClear()
    fireEvent.click(screen.getByRole('button', { name: /Start loop/i }))
    // The refusal is shown in place: the press was handled.
    await waitFor(() => expect(screen.getByText(/reconnect/i)).toBeTruthy())
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/api/autonudge') && !String(u).includes('/slot/'))).toBe(false)
  })

  it('refuses at once, so the editor never turns busy on a press made offline', () => {
    const { store } = renderWithProviders(
      <AutoNudgePopover slotKey="chat-1-100" loop={null} open onOpenChange={() => {}} onChange={() => {}} onFired={() => {}} />,
    )
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    fireEvent.change(screen.getByPlaceholderText(/Describe what you want the agent to accomplish/i), { target: { value: 'ship it' } })
    const start = screen.getByRole('button', { name: /Start loop/i })
    fireEvent.click(start)
    expect(screen.getByText(/reconnect/i)).toBeTruthy()
    expect((start as HTMLButtonElement).disabled).toBe(false)
  })
})
