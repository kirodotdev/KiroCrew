import React from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { SHORTCUTS_ENABLED_KEY, useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import { PANEL_TOGGLE_SHORTCUTS_KEY } from '../lib/panelToggleShortcuts'
import { useStopTurnShortcut } from '../components/chat-input/stopTurnShortcut'
import type { StopControlKind } from '../components/chat-input/stopControl'
import { closeCrewWindow, markCrewWindowShown, openCrewWindow } from '../pages/chat/crew-window/crewWindowStore'
import { StopControls } from '../components/chat-input/StopControls'
import { renderHookWithProviders, createTestStore } from './helpers'

/* The user's stop-reply chord (`stop-turn`, Settings → Shortcuts). Both halves
   run for real: the page keydown handler asks, the main chat's message box
   answers while a reply runs. Ctrl is the primary modifier in this
   environment, as in the other panel-toggle tests. */

beforeEach(() => localStorage.clear())

const bindStopToModShiftPeriod = () =>
  localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': { key: '.', mod: true, shift: true } }))

function Box({ owner = true, kind = 'stop', stop }: { owner?: boolean; kind?: StopControlKind; stop: () => void }) {
  const key = useStopTurnShortcut(owner, kind, stop)
  return <div data-testid="stop-key">{key ?? ''}</div>
}

function setup(box: React.ReactElement, opts: { enabled?: boolean } = {}) {
  if (opts.enabled === false) localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
  const store = createTestStore()
  renderHookWithProviders(() => useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() }), { store })
  render(box)
}

/** Dispatch the chord at `target`; true when something claimed it. */
function press(target: EventTarget = document, init: KeyboardEventInit = {}): boolean {
  const event = new KeyboardEvent('keydown', { key: '>', code: 'Period', ctrlKey: true, shiftKey: true, cancelable: true, bubbles: true, ...init })
  return !target.dispatchEvent(event)
}

describe('stop-turn chord', () => {
  it('stops the running reply once and claims the keystroke', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    setup(<Box stop={stop} />)
    expect(press()).toBe(true)
    expect(stop).toHaveBeenCalledTimes(1)
  })

  it('leaves the keystroke alone when no reply runs', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    setup(<Box kind="none" stop={stop} />)
    expect(press()).toBe(false)
    expect(stop).not.toHaveBeenCalled()
  })

  it('does nothing while unbound, Escape included', () => {
    const stop = vi.fn()
    setup(<Box stop={stop} />)
    expect(press()).toBe(false)
    expect(press(document, { key: 'Escape', code: 'Escape', ctrlKey: false, shiftKey: false })).toBe(false)
    expect(stop).not.toHaveBeenCalled()
  })

  it('claims a held key but presses Stop only for the first keydown', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    setup(<Box stop={stop} />)
    expect(press()).toBe(true)
    expect(press(document, { repeat: true })).toBe(true)
    expect(stop).toHaveBeenCalledTimes(1)
  })

  it('claims but presses nothing while the force stop runs', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    setup(<Box kind="killing" stop={stop} />)
    expect(press()).toBe(true)
    expect(stop).not.toHaveBeenCalled()
  })

  it('is not answered by a box that does not own the chord (a side chat)', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    setup(<Box owner={false} stop={stop} />)
    expect(press()).toBe(false)
    expect(stop).not.toHaveBeenCalled()
    expect(screen.getByTestId('stop-key').textContent).toBe('')
  })

  it('leaves the keystroke to the PTY inside an embedded terminal', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    setup(<Box stop={stop} />)
    const term = document.createElement('div')
    term.className = 'xterm'
    const inner = document.createElement('textarea')
    term.appendChild(inner)
    document.body.appendChild(term)
    try {
      expect(press(inner)).toBe(false)
    } finally {
      term.remove()
    }
    expect(stop).not.toHaveBeenCalled()
  })

  it('obeys the global "Enable shortcuts" switch', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    setup(<Box stop={stop} />, { enabled: false })
    expect(press()).toBe(false)
    expect(stop).not.toHaveBeenCalled()
  })

  it('is not answered while a crew window covers the main chat', () => {
    bindStopToModShiftPeriod()
    const stop = vi.fn()
    openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
    const unmark = markCrewWindowShown(closeCrewWindow)
    try {
      setup(<Box stop={stop} />)
      expect(press()).toBe(false)
    } finally {
      unmark()
      closeCrewWindow()
    }
    expect(stop).not.toHaveBeenCalled()
  })

  it('names the chord only while the armed Stop is shown', () => {
    bindStopToModShiftPeriod()
    setup(<Box kind="declined-force" stop={vi.fn()} />)
    expect(screen.getByTestId('stop-key').textContent).toBe('')
  })

  it('names the bound chord for the owning box only', () => {
    bindStopToModShiftPeriod()
    setup(<Box stop={vi.fn()} />)
    expect(screen.getByTestId('stop-key').textContent).toBe('Ctrl+Shift+.')
  })
})

describe('Stop tooltip', () => {
  it('names the chord when one is bound and stays plain otherwise', () => {
    const { rerender } = render(<StopControls stopState="idle" killingEscaped={false} stopWithTap={vi.fn()} stopKey="Ctrl+Shift+." />)
    expect(screen.getByTestId('stop-button-armed').getAttribute('title')).toBe('Stop generation (Ctrl+Shift+.)')
    rerender(<StopControls stopState="idle" killingEscaped={false} stopWithTap={vi.fn()} />)
    expect(screen.getByTestId('stop-button-armed').getAttribute('title')).toBe('Stop generation')
  })
})
