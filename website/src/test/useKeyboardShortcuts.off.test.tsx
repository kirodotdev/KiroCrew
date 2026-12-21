/**
 * `useKeyboardShortcuts({ off: true })`: the window answers no shell chord, the
 * ones that ignore `disabled` included (Settings, the shortcuts reference) and
 * the capture-phase chords a focused terminal would otherwise lose. Escape
 * still stops a reply being read aloud.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act } from '@testing-library/react'
import { useKeyboardShortcuts, IS_MAC } from '../hooks/useKeyboardShortcuts'
import { PANEL_TOGGLE_SHORTCUTS_KEY } from '../lib/panelToggleShortcuts'
import { renderHookWithProviders, createTestStore } from './helpers'

const navigate = vi.hoisted(() => vi.fn())
vi.mock('react-router-dom', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  useNavigate: () => navigate,
}))

const mod = IS_MAC ? { metaKey: true } : { ctrlKey: true }

function setup(off: boolean) {
  const handlers = { onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn(), onToggleTerminal: vi.fn() }
  const store = createTestStore({ chat: { ...createTestStore().getState().chat, voicePlaying: true } })
  renderHookWithProviders(() => useKeyboardShortcuts({ ...handlers, off }), { store })
  return handlers
}

/** True when a listener claimed the keystroke. */
function press(target: EventTarget, init: KeyboardEventInit): boolean {
  let claimed = false
  act(() => { claimed = !target.dispatchEvent(new KeyboardEvent('keydown', { cancelable: true, bubbles: true, ...init })) })
  return claimed
}

beforeEach(() => {
  localStorage.clear()
  navigate.mockReset()
  // The terminal toggle bound to mod+J, a chord the capture-phase seam takes from a shell.
  localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ terminal: { key: 'j', mod: true } }))
})

describe.each([
  [false, 'answers'],
  [true, 'leaves alone'],
] as const)('off: %s', (off, verb) => {
  it(`${verb} the shortcuts reference, new chat and Settings`, () => {
    const h = setup(off)
    expect(press(document, { code: 'Slash', key: '/', ...mod })).toBe(!off)
    expect(press(document, { code: 'KeyN', key: 'n', ...mod })).toBe(!off)
    expect(press(document, IS_MAC ? { code: 'Comma', key: ',', metaKey: true } : { code: 'Comma', key: ',', altKey: true })).toBe(!off)
    expect(h.onToggleShortcutsModal).toHaveBeenCalledTimes(off ? 0 : 1)
    expect(h.onNewChat).toHaveBeenCalledTimes(off ? 0 : 1)
    expect(navigate).toHaveBeenCalledTimes(off ? 0 : 1)
  })

  it(`${verb} the terminal chord from inside a terminal`, () => {
    const h = setup(off)
    const term = document.createElement('div')
    term.className = 'xterm'
    document.body.appendChild(term)
    // xterm.js consumes the keys it knows, so only the capture-phase listener can hear this one.
    term.addEventListener('keydown', e => e.stopPropagation())
    press(term, { code: 'KeyJ', key: 'j', ...mod })
    expect(h.onToggleTerminal).toHaveBeenCalledTimes(off ? 0 : 1)
    term.remove()
  })

  it('stops a reply being read aloud on Escape', () => {
    setup(off)
    const stops = vi.fn()
    window.addEventListener('voice-stop', stops)
    press(document, { key: 'Escape', code: 'Escape' })
    window.removeEventListener('voice-stop', stops)
    expect(stops).toHaveBeenCalledTimes(1)
  })
})
