import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useShortcutPrefs } from '../components/ShortcutsModal'
import { MAC_CTRL_DIGITS_KEY, SHORTCUTS_ENABLED_EVENT, SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'

// Settings → Shortcuts and the Alt+K modal each mount this hook, and the modal
// opens over the Settings page, so two copies are alive at once.
describe('useShortcutPrefs with two mounted copies', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('shows shortcuts switched off in one copy as off in the other', () => {
    const settings = renderHook(() => useShortcutPrefs())
    const modal = renderHook(() => useShortcutPrefs())
    expect(settings.result.current.enabled).toBe(true)
    act(() => { modal.result.current.toggle(false) })
    expect(localStorage.getItem(SHORTCUTS_ENABLED_KEY)).toBe('0')
    expect(modal.result.current.enabled).toBe(false)
    expect(settings.result.current.enabled).toBe(false)
  })

  it('shows shortcuts switched back on in one copy as on in the other', () => {
    const settings = renderHook(() => useShortcutPrefs())
    const modal = renderHook(() => useShortcutPrefs())
    act(() => { settings.result.current.toggle(false) })
    expect(modal.result.current.enabled).toBe(false)
    act(() => { settings.result.current.toggle(true) })
    expect(settings.result.current.enabled).toBe(true)
    expect(modal.result.current.enabled).toBe(true)
  })

  it('shows the Ctrl-not-Option switch changed in one copy in the other', () => {
    const a = renderHook(() => useShortcutPrefs())
    const b = renderHook(() => useShortcutPrefs())
    act(() => { b.result.current.toggleMacCtrl(false) })
    expect(localStorage.getItem(MAC_CTRL_DIGITS_KEY)).toBe('0')
    expect(b.result.current.macCtrl).toBe(false)
    expect(a.result.current.macCtrl).toBe(false)
  })

  it('leaves the other switch as stored when one switch is changed', () => {
    const a = renderHook(() => useShortcutPrefs())
    const b = renderHook(() => useShortcutPrefs())
    act(() => { b.result.current.toggle(false) })
    expect(a.result.current.macCtrl).toBe(true)
    expect(b.result.current.macCtrl).toBe(true)
  })

  it('reads the stored values again when the change event fires', () => {
    const { result } = renderHook(() => useShortcutPrefs())
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    localStorage.setItem(MAC_CTRL_DIGITS_KEY, '0')
    act(() => { window.dispatchEvent(new Event(SHORTCUTS_ENABLED_EVENT)) })
    expect(result.current.enabled).toBe(false)
    expect(result.current.macCtrl).toBe(false)
  })

  it('stops listening for the change event when it unmounts', () => {
    const removed = vi.spyOn(window, 'removeEventListener')
    const { unmount } = renderHook(() => useShortcutPrefs())
    unmount()
    const names = removed.mock.calls.map(call => call[0])
    expect(names).toContain(SHORTCUTS_ENABLED_EVENT)
  })

  it('fires the change event once for each saved switch', () => {
    const a = renderHook(() => useShortcutPrefs())
    renderHook(() => useShortcutPrefs())
    const seen = vi.fn()
    window.addEventListener(SHORTCUTS_ENABLED_EVENT, seen)
    act(() => { a.result.current.toggle(false) })
    expect(seen).toHaveBeenCalledTimes(1)
    act(() => { a.result.current.toggleMacCtrl(false) })
    expect(seen).toHaveBeenCalledTimes(2)
    window.removeEventListener(SHORTCUTS_ENABLED_EVENT, seen)
  })

  it('keeps both switches at the stored value when storage refuses the save', () => {
    const a = renderHook(() => useShortcutPrefs())
    const b = renderHook(() => useShortcutPrefs())
    const seen = vi.fn()
    window.addEventListener(SHORTCUTS_ENABLED_EVENT, seen)
    const realSet = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, v) {
      if (k === SHORTCUTS_ENABLED_KEY) throw new DOMException('full', 'QuotaExceededError')
      return realSet.call(this, k, v)
    })
    act(() => { b.result.current.toggle(false) })
    window.removeEventListener(SHORTCUTS_ENABLED_EVENT, seen)
    expect(seen).not.toHaveBeenCalled()
    expect(localStorage.getItem(SHORTCUTS_ENABLED_KEY)).toBeNull()
    expect(b.result.current.enabled).toBe(true)
    expect(a.result.current.enabled).toBe(true)
    expect(b.result.current.saveError).toBeTruthy()
    expect(a.result.current.saveError).toBeNull()
  })
})
