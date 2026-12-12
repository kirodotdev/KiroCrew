import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createElement, type ReactNode } from 'react'
import { act, render, renderHook as rtlRenderHook, screen, waitFor } from '@testing-library/react'
import tipBank from '../../../src/kiro_crew/data/tips_exploratory.json'
import { SHORTCUT_OVERRIDES_KEY, shortcutEntry } from '../lib/shortcutRegistry'

function stubPlatform(platform: string): void {
  Object.defineProperty(navigator, 'platform', { configurable: true, value: platform })
}

/** Fresh modules, so the platform frozen at module load follows `platform`. */
async function load(platform: string, splitView = true) {
  vi.resetModules()
  stubPlatform(platform)
  const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query')
  const { api } = await import('../api/client')
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { session_grid: splitView } } as never)
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: new QueryClient() }, children)
  const { SHORTCUTS_ENABLED_KEY, SHORTCUTS_ENABLED_EVENT } = await import('../hooks/useKeyboardShortcuts')
  const { useTipShortcutCaps, TIP_SHORTCUT_ALIASES } = await import('../hooks/useTipShortcutCaps')
  const { ThinkingTipRow } = await import('../pages/chat/ThinkingTipView')
  const { setPanelToggleBinding } = await import('../lib/panelToggleShortcuts')
  const setEnabled = (on: boolean) => {
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, on ? '1' : '0')
    window.dispatchEvent(new Event(SHORTCUTS_ENABLED_EVENT))
  }
  return { useTipShortcutCaps, TIP_SHORTCUT_ALIASES, ThinkingTipRow, setPanelToggleBinding, setEnabled, wrapper, QueryClient, QueryClientProvider }
}

type Loaded = Awaited<ReturnType<typeof load>>
const rh = <T,>(t: Loaded, fn: () => T) => rtlRenderHook(fn, { wrapper: t.wrapper })

beforeEach(() => localStorage.clear())
afterEach(() => { localStorage.clear(); stubPlatform('Linux x86_64') })

describe('useTipShortcutCaps', () => {
  it('names the terminal toggle in Windows/Linux and macOS glyphs', async () => {
    const other = await load('Linux x86_64')
    expect(rh(other, () => other.useTipShortcutCaps('toggle-terminal')).result.current).toEqual(['Ctrl', '`'])
    const mac = await load('MacIntel')
    expect(rh(mac, () => mac.useTipShortcutCaps('toggle-terminal')).result.current).toEqual(['⌃`'])
  })

  it('follows a rebound action', async () => {
    const t = await load('Linux x86_64')
    act(() => { t.setPanelToggleBinding('terminal', { key: 'j', mod: true }) })
    expect(rh(t, () => t.useTipShortcutCaps('toggle-terminal')).result.current).toEqual(['Ctrl', 'J'])
    localStorage.setItem(SHORTCUT_OVERRIDES_KEY, JSON.stringify({ 'toggle-focus-mode': { key: 'y', alt: true } }))
    expect(rh(t, () => t.useTipShortcutCaps('toggle-focus-mode')).result.current).toEqual(['Alt', 'Y'])
  })

  it('shows nothing for an unbound action', async () => {
    const t = await load('Linux x86_64')
    act(() => { t.setPanelToggleBinding('terminal', null) })
    expect(rh(t, () => t.useTipShortcutCaps('toggle-terminal')).result.current).toBeNull()
    localStorage.setItem(SHORTCUT_OVERRIDES_KEY, JSON.stringify({ 'toggle-focus-mode': null }))
    expect(rh(t, () => t.useTipShortcutCaps('toggle-focus-mode')).result.current).toBeNull()
  })

  it('shows nothing while shortcuts are off, and returns when they are on again', async () => {
    const t = await load('Linux x86_64')
    t.setEnabled(false)
    const { result } = rh(t, () => ({
      terminal: t.useTipShortcutCaps('toggle-terminal'),
      split: t.useTipShortcutCaps('split-view'),
      bar: t.useTipShortcutCaps('open-command-bar'),
      stash: t.useTipShortcutCaps('stash-prompt'),
    }))
    expect(result.current).toEqual({ terminal: null, split: null, bar: null, stash: null })
    act(() => t.setEnabled(true))
    await waitFor(() => expect(result.current.split).not.toBeNull())
    expect(result.current).toEqual({ terminal: ['Ctrl', '`'], split: ['Ctrl', 'D'], bar: ['Ctrl', 'K'], stash: ['Ctrl', 'S'] })
  })

  it('reads the Command Bar gesture: macOS default, a custom chord, none for double-Shift', async () => {
    const mac = await load('MacIntel')
    expect(rh(mac, () => mac.useTipShortcutCaps('open-command-bar')).result.current).toEqual(['⌘K'])
    const split = rh(mac, () => mac.useTipShortcutCaps('split-view'))
    await waitFor(() => expect(split.result.current).toEqual(['⌘D']))
    localStorage.setItem('mc-quicksearch-shortcut', JSON.stringify({ mode: 'custom', custom: { key: 'p', mod: true, shift: true } }))
    const t = await load('Linux x86_64')
    expect(rh(t, () => t.useTipShortcutCaps('open-command-bar')).result.current).toEqual(['Ctrl', 'Shift', 'P'])
    localStorage.setItem('mc-quicksearch-shortcut', JSON.stringify({ mode: 'double-shift' }))
    expect(rh(t, () => t.useTipShortcutCaps('open-command-bar')).result.current).toBeNull()
  })

  it('shows nothing when the tip names no action or an unknown one', async () => {
    const t = await load('Linux x86_64')
    expect(rh(t, () => t.useTipShortcutCaps(undefined)).result.current).toBeNull()
    expect(rh(t, () => t.useTipShortcutCaps('no-such-action')).result.current).toBeNull()
  })

  it('resolves every action the shipped tips name', async () => {
    const t = await load('Linux x86_64')
    const named = tipBank.tips.flatMap(tip => ('shortcut' in tip ? [tip.shortcut as string] : []))
    expect(named.length).toBeGreaterThan(5)
    for (const action of named) {
      expect(shortcutEntry(action) !== undefined || t.TIP_SHORTCUT_ALIASES.includes(action), action).toBe(true)
      const { result } = rh(t, () => t.useTipShortcutCaps(action))
      await waitFor(() => expect(result.current, action).not.toBeNull())
    }
  })

  it('keeps chords out of every shipped tip body', () => {
    for (const tip of tipBank.tips) expect(tip.body, tip.id).not.toMatch(/⌘|⌥|⌃|\b(Ctrl|Alt)\+/)
  })
})

describe('ThinkingTipRow shortcut', () => {
  const tip = { id: 'e04-terminal', body: '**Need a shell?** Open **Terminal** in the navigation rail.', requires: [], shortcut: 'toggle-terminal' }
  const row = async (platform: string, withShortcut = true) => {
    const t = await load(platform)
    render(
      <t.QueryClientProvider client={new t.QueryClient()}>
        <t.ThinkingTipRow statusRow={null} tip={withShortcut ? tip : { ...tip, shortcut: undefined }} loadError={null} onShown={() => {}} onDismiss={() => {}} dismissError={null} />
      </t.QueryClientProvider>,
    )
    return t
  }

  it('draws the live chord as keycaps after the text', async () => {
    await row('MacIntel')
    expect([...screen.getByTestId('thinking-tip-shortcut').querySelectorAll('kbd')].map(k => k.textContent)).toEqual(['⌃`'])
  })

  it('draws no chord when shortcuts are off or the tip names none', async () => {
    const t = await row('Linux x86_64')
    act(() => t.setEnabled(false))
    expect(screen.queryByTestId('thinking-tip-shortcut')).toBeNull()
    expect(screen.getByTestId('thinking-tip-text').textContent).toContain('navigation rail.')
  })

  it('draws no chord for a tip without a shortcut', async () => {
    await row('Linux x86_64', false)
    expect(screen.queryByTestId('thinking-tip-shortcut')).toBeNull()
  })
})
