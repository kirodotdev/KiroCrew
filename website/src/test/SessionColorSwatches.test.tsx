/**
 * SessionColorSwatches — the shared colour-swatch row used as the colorSlot of
 * SessionActionsMenu on both the session-header dropdown and the sidebar row
 * menus. Tests the render (No-color + palette swatches) and the pick behaviour
 * (optimistic dispatch is exercised against the real store; persistence goes
 * through the mocked api; onPicked fires so a controlled menu can close).
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

const mocks = vi.hoisted(() => ({
  setSlotColor: vi.fn(),
  setSlotColorHex: vi.fn(),
  clearSlotColor: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
  }),
}))
// useSessionPalette reads CSS vars via useTheme (needs a ThemeProvider) — mock it
// to a fixed palette so this stays a focused unit test of the swatch behaviour.
const DEFAULT_PALETTE = ['#ff0000', '#00ff00', '#0000ff']
const palette = vi.hoisted(() => ({ colors: [] as string[] }))
vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({ paletteColors: palette.colors }),
}))

import { store } from '../store'
import { sseConnected, sseSlots } from '../store/dashboardSlice'
import SessionColorSwatches from '../components/SessionColorSwatches'

const SLOT = 'chat-color-1'
const RECENT_KEY = 'mc-session-colors-recent'
// SessionColorSwatches writes via useMutation, so it needs a QueryClientProvider.
const wrap = (ui: ReactNode) => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return { qc, ...render(<QueryClientProvider client={qc}><Provider store={store}>{ui}</Provider></QueryClientProvider>) }
}

beforeEach(() => {
  vi.resetAllMocks()
  palette.colors = DEFAULT_PALETTE
  store.dispatch(sseConnected())
  mocks.setSlotColor.mockResolvedValue({})
  mocks.setSlotColorHex.mockResolvedValue({})
  mocks.clearSlotColor.mockResolvedValue({})
})
afterEach(() => {
  store.dispatch(sseSlots([]))
})

describe('SessionColorSwatches', () => {
  it('renders a No-color button plus palette swatches', () => {
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    expect(screen.getByLabelText('No color')).toBeTruthy()
    expect(screen.getAllByRole('button').length).toBeGreaterThan(1)
  })

  it('picking a swatch persists via api.setSlotColor(slotKey, index) and fires onPicked', async () => {
    const onPicked = vi.fn()
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} onPicked={onPicked} />)
    fireEvent.click(screen.getAllByRole('button')[1]) // first palette colour = index 0
    await waitFor(() => expect(mocks.setSlotColor).toHaveBeenCalledWith(SLOT, 0))
    expect(onPicked).toHaveBeenCalled()
  })

  it('picking "No color" clears BOTH fields via api.clearSlotColor', async () => {
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={2} />)
    fireEvent.click(screen.getByLabelText('No color'))
    await waitFor(() => expect(mocks.clearSlotColor).toHaveBeenCalledWith(SLOT))
  })

  it('renders the custom-color cell and toggles the hex panel', () => {
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    const cell = screen.getByLabelText('Custom color')
    expect(cell.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(cell)
    expect(cell.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByLabelText('Hex color code')).toBeTruthy()
  })

  it('committing a hex via Enter persists lowercase through api.setSlotColorHex', async () => {
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    fireEvent.click(screen.getByLabelText('Custom color'))
    const hexInput = screen.getByLabelText('Hex color code') as HTMLInputElement
    fireEvent.change(hexInput, { target: { value: '#A1B2C3' } })
    fireEvent.keyDown(hexInput, { key: 'Enter' })
    await waitFor(() => expect(mocks.setSlotColorHex).toHaveBeenCalledWith(SLOT, '#a1b2c3'))
  })

  it('does not persist a malformed hex', async () => {
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    fireEvent.click(screen.getByLabelText('Custom color'))
    const hexInput = screen.getByLabelText('Hex color code') as HTMLInputElement
    fireEvent.change(hexInput, { target: { value: '#GGG' } })
    fireEvent.keyDown(hexInput, { key: 'Enter' })
    fireEvent.blur(hexInput)
    await new Promise(r => setTimeout(r, 20))
    expect(mocks.setSlotColorHex).not.toHaveBeenCalled()
  })

  it('debounces the native colour-input drag into a single PATCH', async () => {
    vi.useFakeTimers()
    try {
      wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
      fireEvent.click(screen.getByLabelText('Custom color'))
      const wheel = document.querySelector('input[type="color"]') as HTMLInputElement
      fireEvent.change(wheel, { target: { value: '#111111' } })
      fireEvent.change(wheel, { target: { value: '#222222' } })
      fireEvent.change(wheel, { target: { value: '#333333' } })
      // Async advance: flushes the debounce timer AND the react-query
      // microtask chain that carries mutate() -> mutationFn.
      await act(async () => { await vi.advanceTimersByTimeAsync(350) })
      expect(mocks.setSlotColorHex).toHaveBeenCalledTimes(1)
      expect(mocks.setSlotColorHex).toHaveBeenCalledWith(SLOT, '#333333')
    } finally {
      vi.useRealTimers()
    }
  })

  it('a committed custom colour comes back as a quick swatch that re-applies it', async () => {
    const first = wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    fireEvent.click(screen.getByLabelText('Custom color'))
    const hexInput = screen.getByLabelText('Hex color code') as HTMLInputElement
    fireEvent.change(hexInput, { target: { value: '#123456' } })
    fireEvent.keyDown(hexInput, { key: 'Enter' })
    await waitFor(() => expect(mocks.setSlotColorHex).toHaveBeenCalledWith(SLOT, '#123456'))
    // The open row never reflows: the colour joins the list when the menu closes.
    expect(screen.queryByRole('button', { name: /#123456/ })).toBeNull()
    first.unmount()

    const onPicked = vi.fn()
    wrap(<SessionColorSwatches slotKey="chat-color-2" colorIndex={null} onPicked={onPicked} />)
    fireEvent.click(screen.getByRole('button', { name: /#123456/ }))
    await waitFor(() => expect(mocks.setSlotColorHex).toHaveBeenCalledWith('chat-color-2', '#123456'))
    expect(onPicked).toHaveBeenCalled()
  })

  it('a wheel drag that commits at each pause adds only the colour it ends on', async () => {
    localStorage.setItem(RECENT_KEY, JSON.stringify(['#abcdef']))
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { unmount } = wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    fireEvent.click(screen.getByLabelText('Custom color'))
    const wheel = document.querySelector('input[type="color"]') as HTMLInputElement
    fireEvent.change(wheel, { target: { value: '#111111' } })
    await act(async () => { await vi.advanceTimersByTimeAsync(350) })
    fireEvent.change(wheel, { target: { value: '#222222' } })
    await act(async () => { await vi.advanceTimersByTimeAsync(350) })
    expect(mocks.setSlotColorHex).toHaveBeenCalledTimes(2)
    unmount()
    expect(JSON.parse(localStorage.getItem(RECENT_KEY) ?? '[]')).toEqual(['#222222', '#abcdef'])
  })

  it('a wheel colour whose commit a palette pick cancels is not recorded', () => {
    localStorage.setItem(RECENT_KEY, JSON.stringify(['#abcdef']))
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { unmount } = wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    fireEvent.click(screen.getByLabelText('Custom color'))
    const wheel = document.querySelector('input[type="color"]') as HTMLInputElement
    fireEvent.change(wheel, { target: { value: '#333333' } })
    fireEvent.click(screen.getByLabelText('No color'))
    unmount()
    expect(mocks.setSlotColorHex).not.toHaveBeenCalled()
    expect(JSON.parse(localStorage.getItem(RECENT_KEY) ?? '[]')).toEqual(['#abcdef'])
  })

  it('picking a recent colour moves it to the front once the menu closes', () => {
    localStorage.setItem(RECENT_KEY, JSON.stringify(['#abcdef', '#123456']))
    const { unmount } = wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    fireEvent.click(screen.getByRole('button', { name: /#123456/ }))
    unmount()
    expect(JSON.parse(localStorage.getItem(RECENT_KEY) ?? '[]')).toEqual(['#123456', '#abcdef'])
  })

  it('marks the wrapped swatch selected when the stored index exceeds the palette size', () => {
    palette.colors = ['#100000', '#200000', '#300000', '#400000', '#500000', '#600000', '#700000']
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={10} />)
    // [0] is No color, then the 7 swatches, then the custom cell.
    const swatches = screen.getAllByRole('button').slice(1, 8)
    const marked = swatches.flatMap((b, i) => (b.className.includes('border-text-strong') ? [i] : []))
    expect(marked).toEqual([3])
    expect(screen.getByLabelText('No color').className).toContain('border-transparent')
  })

  it('marks the custom cell active when a colorHex is set', () => {
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} colorHex="#a1b2c3" />)
    const cell = screen.getByLabelText('Custom color')
    expect(cell.className).toContain('border-text-strong')
    // And the No-color cell is NOT marked active.
    expect(screen.getByLabelText('No color').className).toContain('border-transparent')
  })

  it('a palette pick within the wheel debounce window cancels the pending hex commit', async () => {
    // Blocker regression: wheel drag -> palette click within 300ms. The
    // delayed hex PATCH must NOT run after (and overwrite) the palette pick.
    vi.useFakeTimers()
    try {
      wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
      fireEvent.click(screen.getByLabelText('Custom color'))
      const wheel = document.querySelector('input[type="color"]') as HTMLInputElement
      fireEvent.change(wheel, { target: { value: '#111111' } })
      // Immediate palette selection 100ms into the debounce window.
      await act(async () => { await vi.advanceTimersByTimeAsync(100) })
      fireEvent.click(screen.getAllByRole('button')[1])
      await act(async () => { await vi.advanceTimersByTimeAsync(500) })
      expect(mocks.setSlotColor).toHaveBeenCalledWith(SLOT, 0)
      expect(mocks.setSlotColorHex).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('blur without editing does not commit the seeded placeholder hex', async () => {
    wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={null} />)
    fireEvent.click(screen.getByLabelText('Custom color'))
    const hexInput = screen.getByLabelText('Hex color code') as HTMLInputElement
    hexInput.focus()
    fireEvent.blur(hexInput)
    await new Promise(r => setTimeout(r, 20))
    // Merely focusing and clicking away must not paint the session the
    // placeholder blue the draft is seeded with.
    expect(mocks.setSlotColorHex).not.toHaveBeenCalled()
  })

  const seedColour = () => store.dispatch(sseSlots([{ key: SLOT, color_index: 2, color_hex: null } as never]))

  it('failed clear does not roll back over a custom hex that landed afterwards', async () => {
    // The clear fails slowly, with a custom hex typed meanwhile. A clear and a hex both
    // leave the index null, so the late failure must not bring the old index back.
    seedColour()
    let rejectClear: (e: Error) => void = () => {}
    mocks.clearSlotColor.mockImplementation(() => new Promise((_r, rej) => { rejectClear = rej }))
    const { qc } = wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={2} />)
    fireEvent.click(screen.getByLabelText('No color'))
    await waitFor(() => expect(mocks.clearSlotColor).toHaveBeenCalledWith(SLOT))
    fireEvent.click(screen.getByLabelText('Custom color'))
    const hexInput = screen.getByLabelText('Hex color code') as HTMLInputElement
    fireEvent.change(hexInput, { target: { value: '#a1b2c3' } })
    fireEvent.keyDown(hexInput, { key: 'Enter' })
    await act(async () => { rejectClear(new Error('boom')) })
    await waitFor(() => expect(mocks.setSlotColorHex).toHaveBeenCalledWith(SLOT, '#a1b2c3'))
    // Barrier: both writes have settled, so a rollback, if any, has run.
    await waitFor(() => expect(qc.isMutating()).toBe(0))
    const slot = store.getState().dashboard.slots.find(s => s.key === SLOT)
    expect(slot?.color_hex).toBe('#a1b2c3')
    expect(slot?.color_index ?? null).toBe(null)
  })

  it('a superseded hex write does not roll back over a later write of the SAME value', async () => {
    // Two writes of one hex: the first fails slowly, the second succeeds. The row shows
    // that hex either way, so only which write it was says that the failure is stale.
    seedColour()
    let rejectFirst: (e: Error) => void = () => {}
    mocks.setSlotColorHex.mockImplementationOnce(() => new Promise((_r, rej) => { rejectFirst = rej }))
    const { qc } = wrap(<SessionColorSwatches slotKey={SLOT} colorIndex={2} />)
    fireEvent.click(screen.getByLabelText('Custom color'))
    const hexInput = screen.getByLabelText('Hex color code') as HTMLInputElement
    fireEvent.change(hexInput, { target: { value: '#a1b2c3' } })
    fireEvent.keyDown(hexInput, { key: 'Enter' })
    // Second commit of the same value while the first is still in flight.
    fireEvent.keyDown(hexInput, { key: 'Enter' })
    await waitFor(() => expect(mocks.setSlotColorHex).toHaveBeenCalledTimes(1))
    await act(async () => { rejectFirst(new Error('boom')) })
    await waitFor(() => expect(mocks.setSlotColorHex).toHaveBeenCalledTimes(2))
    // Barrier: both hex writes have settled, so a rollback, if any, has run.
    await waitFor(() => expect(qc.isMutating()).toBe(0))
    const after = store.getState().dashboard.slots.find(s => s.key === SLOT)
    expect(after?.color_hex).toBe('#a1b2c3')
    expect(after?.color_index ?? null).toBe(null)
  })
})
