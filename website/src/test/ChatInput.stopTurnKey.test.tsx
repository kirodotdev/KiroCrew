import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, act } from '@testing-library/react'
import { useState } from 'react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import { KILLING_ESCAPE_MS } from '../hooks/useStopEscapeHatch'
import { PANEL_TOGGLE_SHORTCUTS_KEY } from '../lib/panelToggleShortcuts'

// The user's stop-reply chord reaches the main chat's message box and presses
// its Stop (docs/decisions/2026-12-08-a-person-may-bind-a-stop-key-in-settings-shortcuts.md).
// The key follows the Stop control on screen (`composerSendSlot`): one test per
// row of the PR's state table. The crew-window row is in
// useKeyboardShortcuts.stopTurn.test.tsx. A bare Escape still stops nothing:
// ChatInput.escapeNoStop.test.tsx.

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': { key: '.', mod: true, shift: true } }))
})
afterEach(() => vi.useRealTimers())

function Box({ initial = '', ...props }: Partial<React.ComponentProps<typeof ChatInput>> & { initial?: string }) {
  const [value, setValue] = useState(initial)
  return <ChatInput value={value} onChange={setValue} onSend={vi.fn()} connected={true} {...props} />
}

function Host(props: Partial<React.ComponentProps<typeof ChatInput>> & { initial?: string }) {
  useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() })
  return <Box {...props} />
}

/** Press the chord in a message box; true when something claimed it. */
const pressIn = (box: HTMLElement = screen.getByRole('textbox')) =>
  !fireEvent.keyDown(box, { key: '>', code: 'Period', ctrlKey: true, shiftKey: true })

describe('ChatInput: the stop-reply chord follows the Stop control on screen', () => {
  it('no reply running: not claimed, stops nothing', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host onStop={onStop} stopShortcut />)
    expect(pressIn()).toBe(false)
    expect(onStop).not.toHaveBeenCalled()
  })

  it('Stop (armed): presses Stop and names the chord in its tooltip', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning onStop={onStop} stopShortcut />)
    expect(screen.getByTestId('stop-button-armed')).toHaveAttribute('title', 'Stop generation (Ctrl+Shift+.)')
    expect(pressIn()).toBe(true)
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('Stopping (stop queued): presses the spinner, as its click does', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning isQueued onStop={onStop} stopShortcut />)
    expect(screen.getByRole('button', { name: 'Stopping' })).toBeInTheDocument()
    expect(pressIn()).toBe(true)
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('Force stop (soft cancel pending): presses the force stop', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning stopState="soft_pending" onStop={onStop} stopShortcut />)
    expect(screen.getByTestId('stop-button-pulsing')).toBeInTheDocument()
    expect(pressIn()).toBe(true)
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('killing (disabled spinner): claimed, presses nothing', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning stopState="killing" onStop={onStop} stopShortcut />)
    expect(screen.getByTestId('stop-button-killing')).toBeDisabled()
    expect(pressIn()).toBe(true)
    expect(onStop).not.toHaveBeenCalled()
  })

  it('force reset (kill stalled 15 s): presses the force reset, as its click does', () => {
    vi.useFakeTimers()
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning stopState="killing" onStop={onStop} stopShortcut />)
    act(() => { vi.advanceTimersByTime(KILLING_ESCAPE_MS) })
    expect(screen.getByTestId('stop-button-escape-hatch')).toBeEnabled()
    expect(pressIn()).toBe(true)
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('declined force (press declined during compaction): presses the force stop, tooltip stays plain', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning stopDeclined onStop={onStop} stopShortcut />)
    expect(screen.getByTestId('stop-declined-hint')).toBeInTheDocument()
    expect(screen.getByTestId('stop-button-armed').getAttribute('title')).not.toContain('Ctrl+Shift+.')
    expect(pressIn()).toBe(true)
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('typed draft while running (steer/queue shown): not claimed, stops nothing', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning initial="carry on" canSteer onSteer={vi.fn()} onStop={onStop} stopShortcut />)
    expect(screen.queryByTestId('stop-button-armed')).toBeNull()
    expect(pressIn()).toBe(false)
    expect(onStop).not.toHaveBeenCalled()
  })

  it('compaction indicator: not claimed, stops nothing', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host compacting onStop={onStop} stopShortcut />)
    expect(screen.getByTestId('compacting-indicator')).toBeInTheDocument()
    expect(pressIn()).toBe(false)
    expect(onStop).not.toHaveBeenCalled()
  })

  it('side chat focused: presses the main chat\'s Stop, never the side chat\'s', () => {
    const mainStop = vi.fn()
    const sideStop = vi.fn()
    renderWithProviders(<><Host isRunning onStop={mainStop} stopShortcut /><Box isRunning onStop={sideStop} /></>)
    expect(pressIn(screen.getAllByRole('textbox')[1])).toBe(true)
    expect(mainStop).toHaveBeenCalledTimes(1)
    expect(sideStop).not.toHaveBeenCalled()
  })

  it('app embed / side chat\'s own composer: never answers, tooltip stays plain', () => {
    const onStop = vi.fn()
    renderWithProviders(<Host isRunning onStop={onStop} />)
    expect(screen.getByTestId('stop-button-armed')).toHaveAttribute('title', 'Stop generation')
    expect(pressIn()).toBe(false)
    expect(onStop).not.toHaveBeenCalled()
  })
})
