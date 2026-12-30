import { describe, it, expect, vi, beforeEach, afterEach, afterAll } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { MemoryRouter, Router, UNSAFE_createMemoryHistory as createMemoryHistory, useLocation, useNavigate } from 'react-router-dom'
import type { ReactNode } from 'react'
import { createElement } from 'react'
import { AGENT_SANDBOX_HIGHLIGHT_ANCHOR, COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR, DEFAULT_CREWMATE_HIGHLIGHT_ANCHOR, DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR, KIRO_SIGN_IN_HIGHLIGHT_ANCHOR, centerWhileSettling, useSettingHighlight } from './useSettingHighlight'
// At module scope: the first load of every catalog takes seconds, and more under
// host load, which is too long to spend inside one test's timeout.
import { i18next } from '../i18n/all'

// Mock scrollIntoView (not available in jsdom)
beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn()
})

// Three tests here install fake timers and restore them INLINE on their last
// line. An assertion that fails before that line leaves fake timers installed for
// every LATER test in the file, so one real failure reports as a cascade of
// unrelated timeouts and the actual cause is buried. Restoring here makes that
// impossible; it is idempotent when timers were never faked.
afterEach(() => {
  vi.useRealTimers()
})

function wrapper(initialEntries: string[]) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return createElement(MemoryRouter, { initialEntries }, children)
  }
}

describe('useSettingHighlight', () => {
  it('does nothing when no highlight param is present', () => {
    const { result } = renderHook(() => useSettingHighlight(), {
      wrapper: wrapper(['/settings?tab=display']),
    })
    expect(result.current).toBeUndefined()
  })

  it('leaves a highlight it does not own untouched, even with the anchor present', () => {
    // A page that redirects legacy links elsewhere (DeveloperPage) is still the
    // rendered element for the tick the URL already names the other page. It
    // must neither ring anything nor strip the param that page will consume.
    vi.useFakeTimers()
    const el = document.createElement('div')
    el.dataset.settingKey = KIRO_SIGN_IN_HIGHLIGHT_ANCHOR
    el.scrollIntoView = vi.fn()
    document.body.appendChild(el)
    const view = renderHook(() => {
      useSettingHighlight(false)
      return useLocation().search
    }, { wrapper: wrapper([`/settings/developer?highlight=key:${KIRO_SIGN_IN_HIGHLIGHT_ANCHOR}`]) })
    try {
      act(() => { vi.advanceTimersByTime(500) })
      expect(el.scrollIntoView).not.toHaveBeenCalled()
      expect(view.result.current).toContain('highlight=')
    } finally {
      view.unmount()
      el.remove()
      vi.clearAllTimers()
    }
  })

  it('strips unknown highlight ids from the URL', async () => {
    vi.useFakeTimers()
    let currentSearch = 'unset'

    function CaptureWrapper({ children }: { children: ReactNode }) {
      return createElement(
        MemoryRouter,
        { initialEntries: ['/settings?tab=display&highlight=nonexistent.setting'] },
        createElement(LocationProbe, null, children),
      )
    }
    function LocationProbe({ children }: { children?: ReactNode }) {
      currentSearch = useLocation().search
      return createElement('div', null, children)
    }

    renderHook(() => useSettingHighlight(), { wrapper: CaptureWrapper })
    act(() => {
      vi.advanceTimersByTime(150)
    })
    expect(currentSearch).not.toContain('highlight=')
    expect(currentSearch).toContain('tab=display')
    vi.useRealTimers()
  })

  it('highlights the Nth occurrence for duplicate labels', async () => {
    vi.useFakeTimers()

    // Create two elements with the same data-setting-label (simulates duplicate within a tab)
    const el1 = document.createElement('div')
    el1.setAttribute('data-setting-label', 'AWS Profile')
    document.body.appendChild(el1)
    const el2 = document.createElement('div')
    el2.setAttribute('data-setting-label', 'AWS Profile')
    document.body.appendChild(el2)

    // Find the registry entry with occurrence 2 for 'AWS Profile' (voice.aws-profile-2)
    const { SETTINGS_REGISTRY } = await import('../components/commandPalette/settingsRegistry.gen')
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'voice.aws-profile-2')
    // If this entry doesn't exist in the test environment, skip gracefully
    if (entry) {
      renderHook(() => useSettingHighlight(), {
        wrapper: wrapper([`/settings?tab=voice&highlight=voice.aws-profile-2`]),
      })
      act(() => {
        vi.advanceTimersByTime(150)
      })
      // The second element should get the highlight (occurrence=2 → index 1),
      // the first should not. Assert on the two highlight properties happy-dom
      // serializes faithfully — `outlineOffset` ('4px') AND `borderRadius`
      // ('8px') — rather than the `outline` shorthand: happy-dom mis-parses
      // `outline: 2px solid var(--accent)` (the var() throws off its shorthand
      // splitter), so `.style.outline` is unreliable there. Checking two distinct
      // highlight props (not just one) keeps the test tied to the highlight
      // actually applying, not an incidental single property.
      expect(el2.style.outlineOffset).toBe('4px')
      expect(el2.style.borderRadius).toBe('8px')
      expect(el1.style.outlineOffset).toBe('')
      expect(el1.style.borderRadius).toBe('')
    }

    document.body.removeChild(el1)
    document.body.removeChild(el2)
    vi.useRealTimers()
  })
})

describe('useSettingHighlight against the real registry and catalogs', () => {
  /*
   * Deliberately UNMOCKED, which is the whole point of this case.
   *
   * `useSettingHighlightKeyPrefix.test.ts` pins the same path with a stubbed
   * registry entry and a stubbed `i18nT`, so it proves the hook consults the key
   * and uses what it gets back. It cannot fail if the generator recorded the
   * WRONG key, or a key the shipped catalogs do not carry — both are supplied by
   * the mock. This one runs the real generated registry through the real
   * catalogs under a real language switch, so those two failures are reachable.
   */
  afterAll(async () => {
    await i18next.changeLanguage('en')
  })

  function settingControl(label: string, { configKey, settingId }: { configKey?: string; settingId?: string }) {
    const el = document.createElement('div')
    if (configKey) el.dataset.settingKey = configKey
    if (settingId) el.dataset.settingId = settingId
    el.dataset.settingLabel = label
    el.scrollIntoView = vi.fn()
    return el
  }

  it.each([
    { name: 'TTS with keyed STT', highlight: 'voice.provider-2', target: { settingId: 'voice.provider-2' }, sibling: { configKey: 'stt.provider' } },
    { name: 'TTS with unkeyed legacy row', highlight: 'voice.provider-2', target: { settingId: 'voice.provider-2' }, sibling: {} },
    { name: 'STT with explicit TTS', highlight: 'key:stt.provider', target: { configKey: 'stt.provider' }, sibling: { settingId: 'voice.provider-2' } },
    // Settings search links the STT row by its registry id, which has no settingId.
    { name: 'STT by its registry id with explicit TTS', highlight: 'voice.provider', target: { configKey: 'stt.provider' }, sibling: { settingId: 'voice.provider-2' } },
    // The one `key:` anchor that names NO registry entry and still waits: the
    // Kiro sign-in card, rendered only after its tab's config query. It is
    // authoritative before it mounts, exactly like
    // a declared UI identity; stripping it on the first tick would land every
    // deep link at the top of the pane with no ring. (An UNDECLARED unknown
    // key still strips at once: useSettingHighlightKeyPrefix.test.ts.)
    { name: 'the late-mounting sign-in anchor with no registry entry', highlight: `key:${KIRO_SIGN_IN_HIGHLIGHT_ANCHOR}`, target: { configKey: KIRO_SIGN_IN_HIGHLIGHT_ANCHOR }, sibling: { configKey: 'stt.provider' } },
    // The Default crewmate row (Developer → Config) mounts after its config
    // query the same way; the roster's `default` badge deep-links to it.
    { name: 'the late-mounting default-crewmate row with no registry entry', highlight: `key:${DEFAULT_CREWMATE_HIGHLIGHT_ANCHOR}`, target: { configKey: DEFAULT_CREWMATE_HIGHLIGHT_ANCHOR }, sibling: { configKey: 'stt.provider' } },
    // The desktop app's close-button row mounts only after its IPC read
    // (#12204), well past the first highlight tick.
    { name: 'the late-mounting desktop-app close row', highlight: 'display.keep-running-in-the-background-after-closing-the-window', target: { settingId: 'display.keep-running-in-the-background-after-closing-the-window' }, sibling: {} },
    // The Sandbox select (Developer → Config) also mounts after the config
    // query; Settings → Session Environments links to it under 'strict'.
    { name: 'the late-mounting agent sandbox row with no registry entry', highlight: `key:${AGENT_SANDBOX_HIGHLIGHT_ANCHOR}`, target: { configKey: AGENT_SANDBOX_HIGHLIGHT_ANCHOR }, sibling: { configKey: 'stt.provider' } },
    // The desktop agent's setup (Settings → Computer Use) mounts after its chunk and the
    // desktop app's answer; the chat's live card links to its screenshots switch.
    { name: 'the late-mounting desktop agent screenshots row with no registry entry', highlight: `key:${DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR}`, target: { configKey: DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR }, sibling: { configKey: 'computer_use.attach_screenshots' } },
    // The setup status (Settings → Computer Use) mounts after the config and the setup
    // reads; the chat's live card links to it without Screen Recording.
    { name: 'the late-mounting computer use status with no registry entry', highlight: `key:${COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR}`, target: { configKey: COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR }, sibling: { configKey: 'computer_use.attach_screenshots' } },
  ])('waits for the exact cold provider during $name', async ({ highlight, target, sibling }) => {
    vi.useFakeTimers()
    const otherProvider = settingControl('Provider', sibling)
    const targetProvider = settingControl('Provider', target)
    document.body.appendChild(otherProvider)
    const view = renderHook(() => {
      useSettingHighlight()
      return useLocation().search
    }, { wrapper: wrapper([`/settings/voice?highlight=${highlight}`]) })

    try {
      act(() => { vi.advanceTimersByTime(150) })
      expect(otherProvider.scrollIntoView).not.toHaveBeenCalled()
      expect(view.result.current).toContain('highlight=')

      // The configuration query settles after the initial highlight tick.
      await act(async () => { document.body.appendChild(targetProvider) })
      expect(targetProvider.scrollIntoView).toHaveBeenCalledTimes(1)
      expect(view.result.current).not.toContain('highlight=')
      // Consuming the URL must leave the highlight visible for its fade period.
      expect(targetProvider.style.outlineOffset).toBe('4px')

      await act(async () => { document.body.removeChild(otherProvider) })
      expect(targetProvider.scrollIntoView).toHaveBeenCalledTimes(1)
    } finally {
      view.unmount()
      otherProvider.remove()
      targetProvider.remove()
      vi.clearAllTimers()
    }
  })

  it.each(['navigation', 'unmount'])('abandons a pending UI target on %s', async (end) => {
    vi.useFakeTimers()
    const playback = settingControl('Provider', { settingId: 'voice.provider-2' })
    const preventSleep = settingControl('Prevent sleep while running', { configKey: 'dashboard.prevent_sleep' })
    const view = renderHook(() => {
      useSettingHighlight()
      return { search: useLocation().search, navigate: useNavigate() }
    }, { wrapper: wrapper(['/settings/voice?highlight=voice.provider-2']) })

    try {
      act(() => { vi.advanceTimersByTime(150) })
      expect(view.result.current.search).toContain('highlight=')
      if (end === 'unmount') view.unmount()
      else {
        act(() => {
          view.result.current.navigate('/settings/chat?highlight=key:dashboard.prevent_sleep&keep=1')
        })
        act(() => { vi.advanceTimersByTime(150) })
        expect(new URLSearchParams(view.result.current.search).get('highlight')).toBe('key:dashboard.prevent_sleep')
      }

      await act(async () => {
        document.body.append(playback, preventSleep)
      })
      expect(playback.scrollIntoView).not.toHaveBeenCalled()
      if (end === 'navigation') {
        expect(preventSleep.scrollIntoView).toHaveBeenCalledTimes(1)
        expect(view.result.current.search).toBe('?keep=1')
      } else expect(preventSleep.scrollIntoView).not.toHaveBeenCalled()
    } finally {
      view.unmount()
      playback.remove()
      preventSleep.remove()
      vi.clearAllTimers()
    }
  })

  // Settings search links every entry by its registry id. An entry with no
  // settingId is found by its config key, else its label: the Feishu App Secret is
  // a SecretField that carries only that label, the Slack row also its own config
  // key. Both panels render after a request, which can finish well past the first
  // probe tick.
  it.each([
    { name: 'a label-only secret field', id: 'channels.feishu-app-secret' },
    { name: 'a row carrying its own config key', id: 'channels.agent-sessions-slack' },
  ])('waits for $name whose panel mounts late', async ({ id }) => {
    const { SETTINGS_REGISTRY } = await import('../components/commandPalette/settingsRegistry.gen')
    const { i18nT } = await import('../i18n/t')
    const entry = SETTINGS_REGISTRY.find(e => e.id === id)
    expect(entry, `${id} must exist in the registry`).toBeTruthy()
    expect(entry!.settingId).toBeUndefined()
    const label = entry!.labelKey ? i18nT(entry!.labelKey as Parameters<typeof i18nT>[0]) : entry!.label
    const row = settingControl(label, { configKey: entry!.configKey })
    vi.useFakeTimers()
    const view = renderHook(() => {
      useSettingHighlight()
      return useLocation().search
    }, { wrapper: wrapper([`/settings/channels?channel=${entry!.params!.channel}&highlight=${id}`]) })

    try {
      act(() => { vi.advanceTimersByTime(300) })
      expect(row.scrollIntoView).not.toHaveBeenCalled()
      expect(view.result.current).toContain('highlight=')

      await act(async () => { document.body.appendChild(row) })
      expect(row.scrollIntoView).toHaveBeenCalledTimes(1)
      expect(row.style.outlineOffset).toBe('4px')
      expect(view.result.current).not.toContain('highlight=')
    } finally {
      view.unmount()
      row.remove()
      vi.clearAllTimers()
    }
  })

  it.each([
    { click: 'Slack in the channel list', to: '/settings/channels/slack' },
    // A tab click names no pane; the list writes its first one, Slack, in later.
    { click: 'the Channels tab', to: '/settings/channels' },
  ])('does not ring the same label on a sibling pane a pending link rides to ($click)', async ({ to }) => {
    // Discord's "Folder name" row renders only while its folder filing is on, so the
    // link can still be waiting when the user clicks away. That click keeps the
    // query string, and Slack's row carries the same label.
    const { SETTINGS_REGISTRY } = await import('../components/commandPalette/settingsRegistry.gen')
    const { i18nT } = await import('../i18n/t')
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'channels.folder-name-discord')
    expect(entry, 'channels.folder-name-discord must exist in the registry').toBeTruthy()
    expect(entry!.settingId).toBeUndefined()
    const slackRow = settingControl(i18nT(entry!.labelKey as Parameters<typeof i18nT>[0]), {})
    vi.useFakeTimers()
    const view = renderHook(() => {
      useSettingHighlight()
      return { search: useLocation().search, navigate: useNavigate() }
    }, { wrapper: wrapper(['/settings/channels/discord?highlight=channels.folder-name-discord']) })

    try {
      act(() => { vi.advanceTimersByTime(150) })
      expect(view.result.current.search).toContain('highlight=')
      act(() => { view.result.current.navigate(`${to}?highlight=channels.folder-name-discord`) })
      await act(async () => { document.body.appendChild(slackRow) })
      act(() => { vi.advanceTimersByTime(150) })
      expect(slackRow.scrollIntoView).not.toHaveBeenCalled()
      expect(slackRow.style.outlineOffset).toBe('')
      // The link is kept for Discord's own pane.
      expect(view.result.current.search).toContain('highlight=')
    } finally {
      view.unmount()
      slackRow.remove()
      vi.clearAllTimers()
    }
  })

  it('a late row does not overwrite a navigation that is still pending', async () => {
    // The user clicks another tab while a search link still waits for its panel.
    // BrowserRouter applies that click in a transition, so the row can mount
    // while the old location is still rendered, and a strip built from it would
    // replace the click's entry with the page the user just left.
    const { SETTINGS_REGISTRY } = await import('../components/commandPalette/settingsRegistry.gen')
    const { i18nT } = await import('../i18n/t')
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'channels.feishu-app-secret')
    expect(entry, 'channels.feishu-app-secret must exist in the registry').toBeTruthy()
    expect(entry!.settingId).toBeUndefined()
    expect(entry!.configKey).toBeUndefined()
    const row = settingControl(i18nT(entry!.labelKey as Parameters<typeof i18nT>[0]), {})
    vi.useFakeTimers()
    const history = createMemoryHistory({
      initialEntries: [`/settings/channels?channel=${entry!.params!.channel}&highlight=${entry!.id}`],
    })
    // The router keeps rendering this location, as BrowserRouter does while a
    // click's navigation is still in its transition.
    const at = history.location
    const view = renderHook(() => useSettingHighlight(), {
      wrapper: ({ children }: { children: ReactNode }) => createElement(Router, { location: at, navigator: history }, children),
    })

    try {
      act(() => { vi.advanceTimersByTime(150) })
      expect(history.location.search).toContain('highlight=')
      act(() => { history.push('/settings/display') })
      await act(async () => { document.body.appendChild(row) })
      act(() => { vi.advanceTimersByTime(150) })
      expect(row.scrollIntoView).not.toHaveBeenCalled()
      expect(history.location.pathname + history.location.search).toBe('/settings/display')
      expect(history.index).toBe(1)
    } finally {
      view.unmount()
      row.remove()
      vi.clearAllTimers()
    }
  })

  it('highlights a control whose rendered label is translated', async () => {
    // `/all` for the Japanese catalog: `../i18n` registers English only, so the
    // switch below would fall back to English and the label match would be
    // self-consistently wrong.
    const { i18nT } = await import('../i18n/t')
    const { SETTINGS_REGISTRY } = await import('../components/commandPalette/settingsRegistry.gen')

    // `general.language` carries no configKey, so the label-derived id is its
    // only route — and it is one of the anchors the curated tips pool ships.
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'general.language')
    expect(entry, 'general.language must exist in the registry').toBeTruthy()
    expect(entry!.labelKey, 'the generator must record its catalog key').toBeTruthy()

    await i18next.changeLanguage('ja')
    const translated = i18nT(entry!.labelKey as Parameters<typeof i18nT>[0])
    // Two guards, because the DOM label below is derived from this same call:
    // without them a self-consistent wrong answer would satisfy the match.
    //
    //  - not the English label: proves the active locale is really in play.
    //  - not the key itself: `i18nT` returns the raw key when NEITHER the active
    //    catalog nor English carries it, so this is what fails if the generator
    //    ever records a key the shipped catalogs do not have.
    expect(translated).not.toBe(entry!.label)
    expect(translated).not.toBe(entry!.labelKey)

    const el = document.createElement('div')
    el.setAttribute('data-setting-label', translated)
    document.body.appendChild(el)

    vi.useFakeTimers()
    renderHook(() => useSettingHighlight(), {
      wrapper: wrapper(['/settings/general?highlight=general.language']),
    })
    act(() => {
      vi.advanceTimersByTime(150)
    })

    // The same two properties the duplicate-label case asserts on, for the same
    // happy-dom shorthand reason.
    expect(el.style.outlineOffset).toBe('4px')
    expect(el.style.borderRadius).toBe('8px')

    vi.useRealTimers()
    document.body.removeChild(el)
  })
})

describe('centerWhileSettling', () => {
  it('keeps a highlighted row centered when the page grows above it, and leaves nothing behind', () => {
    const el = document.createElement('div')
    el.setAttribute('data-setting-key', 'agent.strands_model')
    let top = 2654
    Object.defineProperty(el, 'offsetTop', { configurable: true, get: () => top })
    document.body.appendChild(el)
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useSettingHighlight(), {
      wrapper: wrapper(['/settings/agent?highlight=key%3Aagent.strands_model']),
    })
    act(() => { vi.advanceTimersByTime(150) })
    const scroll = vi.mocked(Element.prototype.scrollIntoView)
    expect(scroll.mock.calls).toEqual([[{ block: 'center', behavior: 'smooth' }]])
    top += 741
    act(() => { vi.advanceTimersByTime(50) })
    expect(scroll).toHaveBeenCalledTimes(2)
    expect(scroll).toHaveBeenLastCalledWith({ block: 'center', behavior: 'auto' })
    unmount()
    expect(vi.getTimerCount()).toBe(0)
    vi.useRealTimers()
    el.remove()
  })

  // A row whose layout position the test moves, and a clock the test steps one
  // frame at a time, so nothing here waits on real frames.
  function settleKit() {
    const el = document.createElement('div')
    document.body.appendChild(el)
    let top = 100
    Object.defineProperty(el, 'offsetTop', { configurable: true, get: () => top })
    const scroll = vi.fn()
    el.scrollIntoView = scroll
    const frames: Array<() => void> = []
    let now = 0
    const cancel = centerWhileSettling(el, { raf: cb => frames.push(cb), caf: () => {}, now: () => now })
    const frame = () => { now += 16; frames.shift()?.() }
    return { el, scroll, frame, cancel, push: (px: number) => { top += px } }
  }

  it('centers smoothly, then re-centers only when content above pushes the row down', () => {
    const kit = settleKit()
    expect(kit.scroll.mock.calls).toEqual([[{ block: 'center', behavior: 'smooth' }]])
    kit.frame()
    kit.frame()
    expect(kit.scroll).toHaveBeenCalledTimes(1)
    kit.push(741)
    kit.frame()
    expect(kit.scroll).toHaveBeenCalledTimes(2)
    expect(kit.scroll).toHaveBeenLastCalledWith({ block: 'center', behavior: 'auto' })
    kit.frame()
    expect(kit.scroll).toHaveBeenCalledTimes(2)
    kit.cancel()
    kit.el.remove()
  })

  it('gives way to the reader scrolling on their own', () => {
    const kit = settleKit()
    kit.frame()
    window.dispatchEvent(new WheelEvent('wheel', { deltaY: 40 }))
    kit.push(741)
    kit.frame()
    kit.frame()
    expect(kit.scroll).toHaveBeenCalledTimes(1)
    kit.el.remove()
  })
})
