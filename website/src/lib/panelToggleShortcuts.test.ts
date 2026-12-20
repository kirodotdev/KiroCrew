import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  DEFAULT_PANEL_TOGGLE_BINDINGS,
  isTerminalClearEvent,
  loadPanelToggleOverrides,
  matchPanelToggleEvent,
  PANEL_TOGGLE_IDS,
  PANEL_TOGGLES_SKIPPING_SHELL,
  PANEL_TOGGLE_SHORTCUTS_EVENT,
  PANEL_TOGGLE_SHORTCUTS_KEY,
  requestStopTurn,
  resolvePanelToggleBinding,
  STOP_TURN_EVENT,
  setPanelToggleBinding,
  TERMINAL_FOCUS_PANEL_TOGGLE_IDS,
  TERMINAL_PANEL_TOGGLE_IDS,
} from './panelToggleShortcuts'

afterEach(() => {
  localStorage.clear()
  vi.restoreAllMocks()
})

/** Minimal KeyboardEvent-shaped stub with all-false modifiers by default. */
type KE = Pick<KeyboardEvent, 'code' | 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>
const ke = (o: Partial<KE>): KE => ({
  code: '',
  key: '',
  metaKey: false,
  ctrlKey: false,
  altKey: false,
  shiftKey: false,
  ...o,
})

describe('defaults', () => {
  it('binds session panel to Cmd/Ctrl+B and side panel to Cmd/Ctrl+\\', () => {
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['session-panel']).toEqual({ key: 'b', mod: true })
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['side-panel']).toEqual({ key: '\\', mod: true })
  })

  it('ships the left sidebar unbound by default (opt-in)', () => {
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['left-sidebar']).toBeNull()
  })

  /* No free chord exists for these (#13396): Alt+` is chat-mru, and VS Code's
     Cmd+Shift+[ / ] sits beside the chat bracket chords, so the user picks one. */
  it('ships the terminal tab commands unbound', () => {
    for (const id of ['terminal-close', 'terminal-prev', 'terminal-next'] as const) {
      expect(DEFAULT_PANEL_TOGGLE_BINDINGS[id]).toBeNull()
    }
  })

  /* The terminal commands ship VS Code's chords, literal Control on every
     platform: Ctrl+` toggles, Ctrl+Shift+` adds a terminal. Each spends one shell
     keystroke (both skip the shell by design), so this assertion pins WHICH ones:
     changing them should be a deliberate, reviewed act. Cmd/Ctrl+J was rejected
     because it is ^J (accept-line) off macOS; ⌘` / ⌘⇧` are the macOS window
     cyclers. */
  it('ships the terminal commands on VS Code\'s Ctrl+` / Ctrl+Shift+` chords, skipping the shell', () => {
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['terminal']).toEqual({ key: '`', ctrl: true })
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['terminal-new']).toEqual({ key: '`', ctrl: true, shift: true })
    expect(PANEL_TOGGLES_SKIPPING_SHELL.has('terminal')).toBe(true)
    expect(PANEL_TOGGLES_SKIPPING_SHELL.has('terminal-new')).toBe(true)
  })

  it('routes Ctrl+` to the toggle and Ctrl+Shift+` (key "~") to new-terminal, on both platforms', () => {
    const toggle = { code: 'Backquote', key: '`', ctrlKey: true }
    const add = { code: 'Backquote', key: '~', ctrlKey: true, shiftKey: true }
    for (const mac of [true, false]) {
      expect(matchPanelToggleEvent(ke(toggle), {}, mac)).toBe('terminal')
      expect(matchPanelToggleEvent(ke(add), {}, mac)).toBe('terminal-new')
    }
    // ⌘` / ⌘⇧` on a Mac are the window cyclers, not these bindings.
    expect(matchPanelToggleEvent(ke({ ...toggle, ctrlKey: false, metaKey: true }), {}, true)).toBeNull()
    expect(matchPanelToggleEvent(ke({ ...add, ctrlKey: false, metaKey: true }), {}, true)).toBeNull()
  })

  it('lets the user clear either terminal default to unbound', () => {
    setPanelToggleBinding('terminal', null)
    setPanelToggleBinding('terminal-new', null)
    const overrides = loadPanelToggleOverrides()
    expect(matchPanelToggleEvent(ke({ code: 'Backquote', key: '`', ctrlKey: true }), overrides, true)).toBeNull()
    expect(matchPanelToggleEvent(ke({ code: 'Backquote', key: '~', ctrlKey: true, shiftKey: true }), overrides, true)).toBeNull()
  })

  it('keeps a chord stored with the shifted glyph ("~") matching', () => {
    localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'side-panel': { key: '~', mod: true, shift: true } }))
    const overrides = loadPanelToggleOverrides()
    expect(overrides['side-panel']).toEqual({ key: '`', mod: true, shift: true })
    expect(matchPanelToggleEvent(ke({ code: 'Backquote', key: '~', metaKey: true, shiftKey: true }), overrides, true)).toBe('side-panel')
  })

  it('keeps the bound defaults collision-free against each other', () => {
    const bound = PANEL_TOGGLE_IDS
      .map(id => DEFAULT_PANEL_TOGGLE_BINDINGS[id])
      .filter(c => c !== null)
      .map(c => JSON.stringify(c))
    expect(new Set(bound).size).toBe(bound.length)
  })

  it('covers exactly the known panel command ids', () => {
    expect([...PANEL_TOGGLE_IDS].sort()).toEqual(['copy-last-reply-command', 'copy-last-reply-markdown', 'copy-last-reply-rich', 'left-sidebar', 'quote-last-reply', 'recent-day', 'recent-off', 'recent-week', 'session-panel', 'side-panel', 'side-terminal', 'stop-turn', 'terminal', 'terminal-clear', 'terminal-close', 'terminal-new', 'terminal-next', 'terminal-prev'])
  })

  /* Clear terminal is answered by the focused terminal's own handler, never at
     the workbench, so it must not join the skip-shell set (whose capture
     listener would claim it with no action behind it) and must sort last, where
     a chord it shares cannot shadow another id in the first-match walk. */
  it('ships Clear terminal unbound, terminal-scoped, last, and outside the skip-shell set', () => {
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['terminal-clear']).toBeNull()
    expect(TERMINAL_FOCUS_PANEL_TOGGLE_IDS.has('terminal-clear')).toBe(true)
    expect(TERMINAL_PANEL_TOGGLE_IDS.has('terminal-clear')).toBe(true)
    expect(PANEL_TOGGLES_SKIPPING_SHELL.has('terminal-clear')).toBe(false)
    expect(PANEL_TOGGLE_IDS[PANEL_TOGGLE_IDS.length - 1]).toBe('terminal-clear')
  })

  /* Mirrors VS Code's `terminal.integrated.commandsToSkipShell`: only the commands
     that must survive terminal focus are listed, and everything else is conceded
     to the PTY. The terminal toggle qualifies because opening that panel focuses
     its own shell — conceding there makes the chord one-way; new-terminal is
     pressed from inside a shell to get a second one. The side-panel terminal
     toggle joins for the toggle's reason, and the tab commands because a shell
     is where the user is when they want the next tab. */
  it('lets ONLY the terminal commands skip the shell', () => {
    expect([...PANEL_TOGGLES_SKIPPING_SHELL]).toEqual(['terminal', 'terminal-new', 'terminal-close', 'terminal-prev', 'terminal-next', 'side-terminal'])
    for (const id of PANEL_TOGGLE_IDS) {
      if (!id.endsWith('terminal') && !id.startsWith('terminal')) expect(PANEL_TOGGLES_SKIPPING_SHELL.has(id)).toBe(false)
    }
  })
})

/* The Stop button is the one default way to stop a reply
   (docs/decisions/2026-12-08-a-person-may-bind-a-stop-key-in-settings-shortcuts.md),
   so the stop key ships with no chord, and a recorded one needs a modifier:
   a bare Escape is the side panel's and the pickers'. */
describe('stop-turn', () => {
  it('ships unbound and outside the terminal sets', () => {
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['stop-turn']).toBeNull()
    expect(TERMINAL_PANEL_TOGGLE_IDS.has('stop-turn')).toBe(false)
    expect(PANEL_TOGGLES_SKIPPING_SHELL.has('stop-turn')).toBe(false)
    expect(matchPanelToggleEvent(ke({ key: 'Escape', code: 'Escape' }), {}, true)).toBeNull()
  })

  it('refuses a bare Escape and keeps a chord with a modifier', () => {
    expect(setPanelToggleBinding('stop-turn', { key: 'Escape' })).toBe(false)
    expect(loadPanelToggleOverrides()['stop-turn']).toBeUndefined()
    expect(setPanelToggleBinding('stop-turn', { key: '.', mod: true, shift: true })).toBe(true)
    const overrides = loadPanelToggleOverrides()
    expect(matchPanelToggleEvent(ke({ key: '>', code: 'Period', metaKey: true, shiftKey: true }), overrides, true)).toBe('stop-turn')
  })

  it('reports a request as claimed only when a listener takes it', () => {
    expect(requestStopTurn(false)).toBe(false)
    const seen: boolean[] = []
    const take = (e: Event) => { seen.push((e as CustomEvent<{ repeat: boolean }>).detail.repeat); e.preventDefault() }
    window.addEventListener(STOP_TURN_EVENT, take)
    try {
      expect(requestStopTurn(true)).toBe(true)
    } finally {
      window.removeEventListener(STOP_TURN_EVENT, take)
    }
    expect(seen).toEqual([true])
  })
})

describe('isTerminalClearEvent', () => {
  it('never matches while unbound', () => {
    expect(isTerminalClearEvent(ke({ key: 'k', code: 'KeyK', metaKey: true }), {}, true)).toBe(false)
  })

  it('matches the bound chord with the platform primary modifier', () => {
    const overrides = { 'terminal-clear': { key: 'k', mod: true } }
    expect(isTerminalClearEvent(ke({ key: 'k', code: 'KeyK', metaKey: true }), overrides, true)).toBe(true)
    expect(isTerminalClearEvent(ke({ key: 'k', code: 'KeyK', ctrlKey: true }), overrides, false)).toBe(true)
    expect(isTerminalClearEvent(ke({ key: 'k', code: 'KeyK', ctrlKey: true }), overrides, true)).toBe(false)
  })

  /* Inside a terminal the other ids either yield to the shell or were taken by
     the capture-phase listener, so the clear chord must win regardless of list
     order — first-match would hand a shared Cmd+B to the session panel. */
  it('matches even when an earlier id shares the chord', () => {
    const overrides = { 'terminal-clear': { key: 'b', mod: true } }
    const e = ke({ key: 'b', code: 'KeyB', metaKey: true })
    expect(matchPanelToggleEvent(e, overrides, true)).toBe('session-panel')
    expect(isTerminalClearEvent(e, overrides, true)).toBe(true)
  })

  it('reads the stored overrides live by default', () => {
    const e = ke({ key: 'p', code: 'KeyP', metaKey: true, shiftKey: true })
    expect(isTerminalClearEvent(e, undefined, true)).toBe(false)
    localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'terminal-clear': { key: 'p', mod: true, shift: true } }))
    expect(isTerminalClearEvent(e, undefined, true)).toBe(true)
  })
})

describe('resolvePanelToggleBinding', () => {
  it('returns the code default when nothing is overridden', () => {
    expect(resolvePanelToggleBinding('session-panel', {})).toEqual({ key: 'b', mod: true })
  })

  it('returns a custom override in place of the default', () => {
    const override = { 'session-panel': { key: 'j', mod: true } } as const
    expect(resolvePanelToggleBinding('session-panel', override)).toEqual({ key: 'j', mod: true })
  })

  it('treats an explicit null override as unbound (not the default)', () => {
    expect(resolvePanelToggleBinding('session-panel', { 'session-panel': null })).toBeNull()
  })
})

describe('load / save round-trip', () => {
  it('returns an empty override map when nothing is stored', () => {
    expect(loadPanelToggleOverrides()).toEqual({})
  })

  it('round-trips a custom chord, normalized, without touching the other panels', () => {
    expect(setPanelToggleBinding('session-panel', { key: 'J', mod: true })).toBe(true)
    expect(loadPanelToggleOverrides()).toEqual({ 'session-panel': { key: 'j', mod: true } })
  })

  it('persists a null override so a cleared binding survives a reload', () => {
    expect(setPanelToggleBinding('session-panel', null)).toBe(true)
    expect(loadPanelToggleOverrides()).toEqual({ 'session-panel': null })
    // A cleared binding must stay cleared, never silently fall back to the default.
    expect(resolvePanelToggleBinding('session-panel', loadPanelToggleOverrides())).toBeNull()
  })

  it('refuses a non-null chord with no modifier and leaves storage untouched', () => {
    expect(setPanelToggleBinding('session-panel', { key: 'b' })).toBe(false)
    expect(loadPanelToggleOverrides()).toEqual({})
  })

  it('drops a malformed stored value back to no overrides', () => {
    localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, 'not json')
    expect(loadPanelToggleOverrides()).toEqual({})
  })

  it('drops only the invalid per-panel entries, keeping the valid ones', () => {
    localStorage.setItem(
      PANEL_TOGGLE_SHORTCUTS_KEY,
      JSON.stringify({ 'session-panel': { key: 'b' }, 'side-panel': { key: 'k', mod: true }, bogus: 1 }),
    )
    expect(loadPanelToggleOverrides()).toEqual({ 'side-panel': { key: 'k', mod: true } })
  })

  it('broadcasts a change event on save', () => {
    const spy = vi.fn()
    window.addEventListener(PANEL_TOGGLE_SHORTCUTS_EVENT, spy)
    setPanelToggleBinding('session-panel', { key: 'b', mod: true })
    expect(spy).toHaveBeenCalledTimes(1)
    window.removeEventListener(PANEL_TOGGLE_SHORTCUTS_EVENT, spy)
  })
})

describe('matchPanelToggleEvent', () => {
  it('matches the default session-panel chord (Cmd on macOS, Ctrl on Windows/Linux)', () => {
    expect(matchPanelToggleEvent(ke({ code: 'KeyB', metaKey: true }), {}, true)).toBe('session-panel')
    expect(matchPanelToggleEvent(ke({ code: 'KeyB', ctrlKey: true }), {}, false)).toBe('session-panel')
  })

  it('matches the default side-panel chord on the physical backslash key', () => {
    expect(matchPanelToggleEvent(ke({ code: 'Backslash', key: '\\', metaKey: true }), {}, true)).toBe('side-panel')
  })

  it('does not match the left sidebar by default (unbound), but does once bound', () => {
    expect(matchPanelToggleEvent(ke({ code: 'KeyS', metaKey: true, shiftKey: true }), {}, true)).toBeNull()
    const bound = { 'left-sidebar': { key: 's', mod: true, shift: true } } as const
    expect(matchPanelToggleEvent(ke({ code: 'KeyS', metaKey: true, shiftKey: true }), bound, true)).toBe('left-sidebar')
  })

  it('never matches an unbound (null) panel', () => {
    expect(matchPanelToggleEvent(ke({ code: 'KeyB', metaKey: true }), { 'session-panel': null }, true)).toBeNull()
  })

  it('rejects the opposite primary modifier', () => {
    // A Mac ⌃B must not satisfy a mod chord meant as ⌘B.
    expect(matchPanelToggleEvent(ke({ code: 'KeyB', ctrlKey: true }), {}, true)).toBeNull()
  })

  it('accepts and resolves a ctrl chord — literal Ctrl+` on a Mac', () => {
    expect(setPanelToggleBinding('terminal', { key: '`', ctrl: true })).toBe(true)
    const overrides = loadPanelToggleOverrides()
    expect(overrides['terminal']).toEqual({ key: '`', ctrl: true })
    expect(matchPanelToggleEvent(ke({ code: 'Backquote', key: '`', ctrlKey: true }), overrides, true)).toBe('terminal')
    // ⌘` is the macOS window cycler, not this binding.
    expect(matchPanelToggleEvent(ke({ code: 'Backquote', key: '`', metaKey: true }), overrides, true)).toBeNull()
  })
})
