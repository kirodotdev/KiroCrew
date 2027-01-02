/**
 * The Permissions card's compact layout, as the desktop agent's panel shows it
 * under the summoned row: the title in muted words, 30 pt rows on the panel's
 * columns that put a wide action on the next line, Allow as the card's primary
 * pill and Allowed as the ok word, with the info tip kept. And
 * `useGrantsNeedPerson`, which the panel reads to widen the row above the
 * card: it shares the card's read and rereads nothing itself.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderHookWithProviders, renderWithProviders } from '../../test/helpers'
import { ARM_MS } from '../../components/pressArm'
import PermissionsCard, { useGrantsNeedPerson } from './PermissionsCard'

type Win = { computerUseGrantAPI?: { ask: (grant: string) => Promise<unknown>; state?: () => Promise<unknown>; onChanged?: (cb: () => void) => () => void } }
const win = window as unknown as Win

/** The desktop app's grant bridge, answering each read with *readings*. */
function withBridge(readings: Record<string, unknown> | (() => Promise<Record<string, unknown>>)) {
  const state = vi.fn(async () => (typeof readings === 'function' ? readings() : readings))
  const onChanged = vi.fn(() => () => {})
  win.computerUseGrantAPI = { ask: vi.fn(async () => 'asked'), state, onChanged }
  return { state, onChanged }
}

afterEach(() => {
  delete win.computerUseGrantAPI
  vi.restoreAllMocks()
})

describe('PermissionsCard: compact', () => {
  it('draws the panel\'s rows: the muted title, 30 pt rows at the words column, Allow as the primary pill', async () => {
    withBridge({ accessibility: 'granted', screen_recording: 'missing' })
    renderWithProviders(<PermissionsCard compact />)
    const card = await screen.findByTestId('permissions-card')
    expect(card).toHaveAttribute('data-compact', 'true')
    const title = card.firstElementChild as HTMLElement
    expect(title).toHaveTextContent(/^Permissions$/)
    expect(title).toHaveClass('h-5.5', 'pl-3.5', 'text-[12px]', 'text-muted')
    for (const grant of ['accessibility', 'screen_recording']) {
      expect(screen.getByTestId(`permissions-row-${grant}`)).toHaveClass('min-h-7.5', 'pl-3.5', 'pr-2')
      // The info tip stays beside the name macOS gives the pane.
      expect(within(screen.getByTestId(`permissions-row-${grant}`)).getByTestId(`permissions-hint-${grant}`)).toBeInTheDocument()
    }
    const allow = screen.getByTestId('permissions-allow-screen_recording')
    expect(allow).toHaveTextContent(/^Allow$/)
    expect(allow).toHaveClass('rounded-full', 'bg-accent', 'text-[12px]')
    const allowed = screen.getByTestId('permissions-on-accessibility')
    expect(allowed).toHaveTextContent(/^Allowed$/)
    expect(allowed).toHaveClass('text-ok-text', 'font-medium')
  })

  it('a row whose name and action do not fit puts the action on the next line, at the right end, and the name never shrinks under its tip', async () => {
    withBridge({ accessibility: 'missing', screen_recording: 'restart' })
    renderWithProviders(<PermissionsCard compact />)
    for (const grant of ['accessibility', 'screen_recording']) {
      const row = await screen.findByTestId(`permissions-row-${grant}`)
      expect(row).toHaveClass('flex-wrap', 'justify-end')
      // The name takes the row's room but keeps its own words' width: no
      // flex-1 basis and no min-w-0, so the action wraps before the name shrinks.
      const name = row.firstElementChild as HTMLElement
      expect(name).toHaveClass('grow')
      expect(name).not.toHaveClass('flex-1')
      expect(name).not.toHaveClass('min-w-0')
    }
  })

  it.each([
    ['Allow', { accessibility: 'granted', screen_recording: 'missing' }, 'permissions-allow-screen_recording'],
    ['the restart, which ends the app', { accessibility: 'granted', screen_recording: 'restart' }, 'permissions-restart-screen_recording'],
  ])('%s waits as an approval\'s Allow does: no press before its time, none by the second click of a double-click', async (_what, readings, id) => {
    withBridge(readings)
    const relaunch = vi.fn(async () => ({ ok: true }))
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = { relaunch }
    renderWithProviders(<PermissionsCard compact />)
    const action = await screen.findByTestId(id)
    const took = () => vi.mocked(win.computerUseGrantAPI!.ask).mock.calls.length + relaunch.mock.calls.length
    expect(action).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(action)
    await act(async () => {})
    expect(took()).toBe(0)
    await waitFor(() => expect(action).not.toHaveAttribute('aria-disabled'), { timeout: ARM_MS * 4 })
    fireEvent.click(action, { detail: 2 })
    await act(async () => {})
    expect(took()).toBe(0)
    fireEvent.click(action)
    await waitFor(() => expect(took()).toBe(1))
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })

  it('under Settings, which opens over nothing, Allow takes a press at once', async () => {
    withBridge({ accessibility: 'missing', screen_recording: 'granted' })
    renderWithProviders(<PermissionsCard />)
    const allow = await screen.findByTestId('permissions-allow-accessibility')
    expect(allow).not.toHaveAttribute('aria-disabled')
    fireEvent.click(allow)
    await waitFor(() => expect(win.computerUseGrantAPI!.ask).toHaveBeenCalledTimes(1))
  })

  it('without the prop, the card keeps its own layout', async () => {
    withBridge({ accessibility: 'missing', screen_recording: 'missing' })
    renderWithProviders(<PermissionsCard />)
    const card = await screen.findByTestId('permissions-card')
    expect(card).not.toHaveAttribute('data-compact')
    expect(screen.getByTestId('permissions-row-accessibility')).not.toHaveClass('min-h-7.5')
    expect(screen.getByTestId('permissions-allow-accessibility')).not.toHaveClass('bg-accent')
  })

  it('a read that fails keeps its error line and Retry at the words column', async () => {
    withBridge(async () => { throw new Error('gate') })
    renderWithProviders(<PermissionsCard compact onlyWhenNeeded />)
    const card = await screen.findByTestId('permissions-card')
    expect(card).toHaveAttribute('data-state', 'error')
    expect(screen.getByTestId('permissions-retry').parentElement).toHaveClass('pl-3.5')
  })
})

describe('useGrantsNeedPerson', () => {
  it.each([
    ['a grant is missing', { accessibility: 'granted', screen_recording: 'missing' }, 'Needs permission'],
    ['a grant waits for a restart', { accessibility: 'granted', screen_recording: 'restart' }, 'Restart Kiro Crew'],
    ['both grants are on', { accessibility: 'granted', screen_recording: 'granted' }, ''],
  ])('while %s it reads %s', async (_, readings, needed) => {
    withBridge(readings)
    const { result } = renderHookWithProviders(() => useGrantsNeedPerson())
    await waitFor(() => expect(result.current).toBe(needed))
  })

  it('says that the read failed, as the card then does, also while it reads again', async () => {
    let answer: () => Promise<Record<string, string>> = async () => { throw new Error('gate') }
    const { state } = withBridge(() => answer())
    const { result } = renderHookWithProviders(() => useGrantsNeedPerson())
    await waitFor(() => expect(result.current).toBe('Could not check permissions'))
    answer = () => new Promise(() => {})
    act(() => { window.dispatchEvent(new Event('focus')) })
    await waitFor(() => expect(state).toHaveBeenCalledTimes(2))
    expect(result.current).toBe('Could not check permissions')
  })

  it('says nothing with no bridge, and reads nothing', async () => {
    const { result } = renderHookWithProviders(() => useGrantsNeedPerson())
    await act(async () => {})
    expect(result.current).toBe('')
  })

  it('reads again on a focus with no card on screen, as the orb shows none', async () => {
    let readings = { accessibility: 'granted', screen_recording: 'granted' }
    const { state, onChanged } = withBridge(async () => readings)
    const { result } = renderHookWithProviders(() => useGrantsNeedPerson())
    await waitFor(() => expect(state).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(result.current).toBe(''))
    expect(onChanged).toHaveBeenCalledTimes(1)
    readings = { accessibility: 'missing', screen_recording: 'granted' }
    act(() => { window.dispatchEvent(new Event('focus')) })
    await waitFor(() => expect(result.current).toBe('Needs permission'))
    expect(state).toHaveBeenCalledTimes(2)
  })
})
