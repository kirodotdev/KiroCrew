import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { SHORTCUTS_ENABLED_KEY, useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import { answerMoveToBackground } from '../lib/moveToBackgroundShortcut'
import { shortcutEntry } from '../lib/shortcutRegistry'
import { renderHookWithProviders, createTestStore } from './helpers'

/* The move-to-background chord (Alt+Shift+B; Control+Shift+B on macOS): the page keydown handler
   claims it only while an open chat answers it (its engine can move a call,
   `pages/chat/backgroundTasks/moveAllToBackground.ts`); otherwise it falls
   through as it does without the feature. */

let undo: (() => void) | null = null

beforeEach(() => localStorage.clear())
afterEach(() => { undo?.(); undo = null })

function setup(opts: { enabled?: boolean; remoteCrew?: boolean } = {}) {
  if (opts.enabled === false) localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
  const store = opts.remoteCrew
    ? createTestStore({ instances: { ...createTestStore().getState().instances, activeId: 'cd-1' } })
    : createTestStore()
  renderHookWithProviders(() => useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() }), { store })
}

/** Dispatch the chord; true when something claimed it. */
function press(init: KeyboardEventInit = {}): boolean {
  const event = new KeyboardEvent('keydown', { key: 'B', code: 'KeyB', altKey: true, shiftKey: true, cancelable: true, bubbles: true, ...init })
  return !document.dispatchEvent(event)
}

describe('move-to-background defaults', () => {
  it('is Control+Shift+B on macOS, where Option+Shift+B types a character, and Alt+Shift+B elsewhere', () => {
    const entry = shortcutEntry('move-to-background')
    expect(entry?.defaults.mac).toEqual({ key: 'b', ctrl: true, shift: true })
    expect(entry?.defaults.other).toEqual({ key: 'b', alt: true, shift: true })
  })
})

describe('move-to-background chord', () => {
  it('falls through when no open chat can move a call', () => {
    setup()
    expect(press()).toBe(false)
  })

  it('moves once per press while a chat answers, and a held key moves nothing more', () => {
    const answer = vi.fn()
    undo = answerMoveToBackground(answer)
    setup()
    expect(press()).toBe(true)
    expect(press({ repeat: true })).toBe(true)
    expect(answer).toHaveBeenCalledTimes(1)
  })

  it('falls through under a remote Crew, whose local chat is hidden but still answers', () => {
    const answer = vi.fn()
    undo = answerMoveToBackground(answer)
    setup({ remoteCrew: true })
    expect(press()).toBe(false)
    expect(answer).not.toHaveBeenCalled()
  })

  it('does nothing with shortcuts turned off', () => {
    const answer = vi.fn()
    undo = answerMoveToBackground(answer)
    setup({ enabled: false })
    press()
    expect(answer).not.toHaveBeenCalled()
  })

  it('an undo leaves a newer answer in place', () => {
    const first = vi.fn()
    const second = vi.fn()
    const undoFirst = answerMoveToBackground(first)
    undo = answerMoveToBackground(second)
    undoFirst()
    setup()
    expect(press()).toBe(true)
    expect(second).toHaveBeenCalledTimes(1)
    expect(first).not.toHaveBeenCalled()
  })
})
