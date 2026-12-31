import { describe, it, expect, beforeEach, onTestFinished, vi } from 'vitest'
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))
import { render as rtlRender, fireEvent, screen, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NotificationsPanel } from '../pages/settings/NotificationsPanel'
import { __resetForTests, playPreset, presetForKind, loadSoundSettings } from '../hooks/useNotificationSound'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

// The rail mounts one item at a time. The primary toggle, volume and "Test
// sound" live on the Sound item (the default here); the per-category grid on
// Per-category sounds; the channels list on Sources. Each case renders at the
// item whose controls it drives.
function render(ui: React.ReactElement, sub = 'sound') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return rtlRender(<MemoryRouter initialEntries={[`/settings?tab=notifications&sub=${sub}`]}><QueryClientProvider client={qc}>{ui}</QueryClientProvider></MemoryRouter>)
}

// Mock only playPreset: the panel's Test buttons and dropdown previews call it,
// and the assertions below need to observe the (preset, volume) pair without
// touching the Web Audio API. Everything else (loadSoundSettings, persistence)
// stays real so the tests exercise the actual settings round-trip.
vi.mock('../hooks/useNotificationSound', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useNotificationSound')>()
  return { ...actual, playPreset: vi.fn() }
})

// Mock the push hook so PushSection renders deterministically (supported, not
// subscribed) without needing serviceWorker/PushManager in the test DOM.
const mockPush = {
  supported: true,
  needsInstall: false,
  subscribed: false,
  busy: false,
  error: null as string | null,
  subscribe: vi.fn(() => Promise.resolve()),
  unsubscribe: vi.fn(() => Promise.resolve()),
}
vi.mock('../hooks/usePushSubscription', () => ({
  usePushSubscription: () => mockPush,
}))

const STORAGE_KEY = 'mc-notification-sound'

// Stub AudioContext to prevent real Web Audio calls during component render.
beforeEach(() => {
  localStorage.clear()
  __resetForTests()
  vi.mocked(playPreset).mockClear()
  ;(window as unknown as { AudioContext: unknown }).AudioContext = vi.fn(() => ({
    state: 'running',
    currentTime: 0,
    destination: {},
    resume: vi.fn(() => Promise.resolve()),
    createOscillator: vi.fn(() => ({ connect: vi.fn(), disconnect: vi.fn(), start: vi.fn(), stop: vi.fn(), type: '', frequency: { value: 0 }, onended: null })),
    createGain: vi.fn(() => ({ gain: { setValueAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() }, connect: vi.fn(), disconnect: vi.fn() })),
  }))
})

describe('NotificationsPanel', () => {
  it('renders with defaults (toggle on, volume 35%, chime fallback)', () => {
    const { container, unmount } = render(<NotificationsPanel />, 'sound')

    // Toggle uses role="switch" with aria-checked
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    expect(toggle.getAttribute('aria-checked')).toBe('true')

    const slider = container.querySelector('input[type="range"]') as HTMLInputElement | null
    expect(slider).not.toBeNull()
    expect(slider!.value).toBe('35')
    unmount()

    // Default fallback displayed in the "all" category selector, which lives on
    // the Per-category sounds item.
    const { container: pc } = render(<NotificationsPanel />, 'percategory')
    expect(pc.textContent).toContain('Chime')
  })

  it('clicking the primary toggle persists enabled=false to localStorage', () => {
    render(<NotificationsPanel />)
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    fireEvent.click(toggle)
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!)
    expect(saved.enabled).toBe(false)
  })

  it('mutes sounds until a chosen time, reads Off once the mute runs out, and Off ends one early', () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    const start = new Date(2026, 10, 6, 21, 0).getTime()
    vi.setSystemTime(start)
    render(<NotificationsPanel />)
    const mute = () => screen.getByRole('combobox', { name: 'Mute sounds' })
    const choose = (name: RegExp) => { fireEvent.click(mute()); fireEvent.click(screen.getByRole('option', { name })) }
    expect(mute().textContent).toBe('Off')

    choose(/^For 1 hour$/)
    expect(loadSoundSettings().mutedUntil).toBe(start + 3_600_000)
    expect(mute().textContent).toMatch(/^Muted until /)
    act(() => { vi.advanceTimersByTime(3_600_000) })
    expect(mute().textContent).toBe('Off')

    choose(/^Until /)
    expect(loadSoundSettings().mutedUntil).toBe(new Date(2026, 10, 7, 8, 0).getTime())
    choose(/^Off$/)
    expect(loadSoundSettings().mutedUntil).toBeUndefined()
    expect(mute().textContent).toBe('Off')
  })

  it('sets weekly sound hours per day, keeps a day\'s end after its start, and keeps the days when switched off', () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date(2026, 10, 28, 10, 0)) // a Saturday, outside the default hours
    render(<NotificationsPanel />)
    const hoursSwitch = () => screen.getByRole('switch', { name: 'Play sounds only during set hours' })
    const choose = (combobox: string, option: RegExp) => {
      fireEvent.click(screen.getByRole('combobox', { name: combobox }))
      fireEvent.click(screen.getByRole('option', { name: option }))
    }
    expect(hoursSwitch().getAttribute('aria-checked')).toBe('false')
    expect(screen.queryByRole('switch', { name: 'Sound on Monday' })).toBeNull()

    fireEvent.click(hoursSwitch())
    const workday = { from: 8 * 60, to: 18 * 60 }
    expect(loadSoundSettings().schedule).toEqual({ on: true, days: [workday, workday, workday, workday, workday, null, null] })
    expect(screen.getByRole('combobox', { name: 'Monday: sound from' }).textContent).toMatch(/^8:00\sAM$/)
    expect(screen.getByRole('switch', { name: 'Sound on Saturday' }).getAttribute('aria-checked')).toBe('false')
    // Outside the hours is not a timed mute, so that select still reads Off.
    expect(screen.getByRole('combobox', { name: 'Mute sounds' }).textContent).toBe('Off')

    choose('Monday: sound from', /^7:00\sPM$/)
    expect(loadSoundSettings().schedule?.days[0]).toEqual({ from: 19 * 60, to: 19 * 60 + 30 })
    fireEvent.click(screen.getByRole('switch', { name: 'Sound on Saturday' }))
    choose('Saturday: sound until', /^1:00\sPM$/)
    expect(loadSoundSettings().schedule?.days[5]).toEqual({ from: 8 * 60, to: 13 * 60 })
    fireEvent.click(screen.getByRole('switch', { name: 'Sound on Tuesday' }))
    expect(loadSoundSettings().schedule?.days[1]).toBeNull()

    const days = loadSoundSettings().schedule?.days
    fireEvent.click(hoursSwitch())
    expect(loadSoundSettings().schedule).toEqual({ on: false, days })
    expect(screen.queryByRole('switch', { name: 'Sound on Monday' })).toBeNull()
  })

  it('chooses the shortest turn that earns a desktop toast, stays locked until the toast is on, and keeps a saved odd value visible', () => {
    render(<NotificationsPanel />, 'alerts')
    const minTurn = () => screen.getByRole('combobox', { name: 'Only notify for longer turns' })
    expect(minTurn().textContent).toBe('Every turn')
    expect(minTurn().hasAttribute('data-disabled')).toBe(true)
    // The locked row names the switch that unlocks it, and drops the line once it is on.
    const lock = 'Turn on Notify when a background chat finishes to change this.'
    expect(screen.getByText(lock)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('switch', { name: /Notify when a background chat finishes/i }))
    expect(minTurn().hasAttribute('data-disabled')).toBe(false)
    expect(screen.queryByText(lock)).toBeNull()
    fireEvent.click(minTurn())
    fireEvent.click(screen.getByRole('option', { name: /1\s+minute/ }))
    expect(localStorage.getItem('mc-notify-min-turn-seconds')).toBe('60')
    expect(minTurn().textContent).toMatch(/1\s+minute/)

    fireEvent.click(minTurn())
    fireEvent.click(screen.getByRole('option', { name: /^Every turn$/ }))
    expect(localStorage.getItem('mc-notify-min-turn-seconds')).toBe('0')
  })

  it('Silence chats opened by Bots and scheduled jobs starts off and saves each flip to this browser', () => {
    render(<NotificationsPanel />, 'alerts')
    const quiet = () => screen.getByRole('switch', { name: /Silence chats opened by Bots and scheduled jobs/ })
    expect(quiet().getAttribute('aria-checked')).toBe('false')
    fireEvent.click(quiet())
    expect(localStorage.getItem('mc-notify-quiet-worker-chats')).toBe('1')
    expect(quiet().getAttribute('aria-checked')).toBe('true')
    fireEvent.click(quiet())
    expect(localStorage.getItem('mc-notify-quiet-worker-chats')).toBe('0')
    expect(quiet().getAttribute('aria-checked')).toBe('false')
  })

  it('shows a saved length that is not one of the presets', () => {
    localStorage.setItem('mc-notify-min-turn-seconds', '45')
    render(<NotificationsPanel />, 'alerts')
    expect(screen.getByRole('combobox', { name: 'Only notify for longer turns' }).textContent).toMatch(/45\s+seconds/)
  })

  it('changing volume persists the new value (0.5) to localStorage', () => {
    const { container } = render(<NotificationsPanel />)
    const slider = container.querySelector('input[type="range"]') as HTMLInputElement
    fireEvent.change(slider, { target: { value: '50' } })
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!)
    expect(saved.volume).toBe(0.5)
  })

  it('loads seeded cron override from localStorage on initial render', () => {
    // Seed with an existing cron override before render
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      enabled: true,
      volume: 0.35,
      perCategory: { all: 'chime', cron: 'ding' },
    }))
    render(<NotificationsPanel />, 'percategory')
    expect(screen.getByRole('combobox', { name: 'Cron' }).textContent).toBe('Ding')
  })

  it('renders the Agent messages row and loads its seeded override', () => {
    // Seed the exact configuration the row exists for: silent default,
    // audible agent messages.
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      enabled: true,
      volume: 0.35,
      perCategory: { all: 'none', agent: 'ding' },
    }))
    render(<NotificationsPanel />, 'percategory')
    expect(screen.getAllByText('Proactive agent messages').length).toBeGreaterThan(0)
    expect(screen.getByRole('combobox', { name: 'Proactive agent messages' }).textContent).toBe('Ding')
  })

  it('describes the turn sound as a conversation handoff, not an every-turn chime', () => {
    const { container } = render(<NotificationsPanel />, 'percategory')
    // The chime fires when a conversation hands control back to the user, so
    // the row must not promise audio on every turn. A turn that stops on a
    // question or an error plays the approval sound instead, and the tip says
    // so. The sentence is the row's info tip (its `title` while closed).
    expect(screen.getByText('Conversation handoffs')).toBeTruthy()
    expect(
      screen.getByTitle(
        'When a conversation finishes and hands control back to you. A turn that stops on a question or an error uses the “Approvals and questions” sound instead.',
      ),
    ).toBeTruthy()
    expect(container.textContent).not.toContain('pauses for your input')
    expect(container.textContent).not.toContain('Agent replies')
    expect(container.textContent).not.toContain('finishes a turn in any chat')
  })

  it('describes the approval sound as covering questions too', () => {
    const { container } = render(<NotificationsPanel />, 'percategory')
    // A question card, and a turn that stops on an error, play the same
    // attention sound as a tool approval, so the row names them instead of
    // reading as tool-approval-only.
    expect(screen.getByText('Approvals and questions')).toBeTruthy()
    expect(screen.getByTitle('When the agent needs a tool approval or an answer, or a turn stops on an error')).toBeTruthy()
    expect(container.textContent).not.toContain('Tool approval requests')
  })

  it('persists volume=0 when slider is at 0 (enforces quiet mode)', () => {
    const { container } = render(<NotificationsPanel />)
    const slider = container.querySelector('input[type="range"]') as HTMLInputElement
    fireEvent.change(slider, { target: { value: '0' } })
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!)
    expect(saved.volume).toBe(0)
  })

  it('disabling via toggle + loading again shows disabled state', () => {
    render(<NotificationsPanel />)
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-checked')).toBe('false')
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!)
    expect(saved.enabled).toBe(false)
  })

  it('Test buttons are disabled when primary toggle is off', () => {
    // Flip the primary toggle off on the Sound item; it persists enabled=false.
    const { unmount } = render(<NotificationsPanel />, 'sound')
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    fireEvent.click(toggle) // disable
    expect(toggle.getAttribute('aria-checked')).toBe('false')
    unmount()

    // The per-category Test buttons read that persisted state on their own item.
    render(<NotificationsPanel />, 'percategory')
    const testBtns = screen.getAllByRole('button', { name: 'Test' })
    expect(testBtns.length).toBeGreaterThan(0)
    testBtns.forEach(btn => expect((btn as HTMLButtonElement).disabled).toBe(true))
  })

  it('Test sound button plays the fallback preset at the current volume', () => {
    render(<NotificationsPanel />)
    const btn = screen.getByRole('button', { name: 'Test sound' })
    expect((btn as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(btn)
    expect(playPreset).toHaveBeenCalledTimes(1)
    expect(playPreset).toHaveBeenCalledWith('chime', 0.35)
  })

  it('Test sound button uses the user-selected fallback preset and volume', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      enabled: true,
      volume: 0.6,
      perCategory: { all: 'ding' },
    }))
    render(<NotificationsPanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Test sound' }))
    expect(playPreset).toHaveBeenCalledWith('ding', 0.6)
  })

  it('Test sound button is disabled when sound is off, volume is 0, or fallback is none', () => {
    // Sound disabled
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: false, volume: 0.35, perCategory: { all: 'chime' } }))
    const first = render(<NotificationsPanel />)
    expect((screen.getByRole('button', { name: 'Test sound' }) as HTMLButtonElement).disabled).toBe(true)
    first.unmount()

    // Volume at 0
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0, perCategory: { all: 'chime' } }))
    const second = render(<NotificationsPanel />)
    expect((screen.getByRole('button', { name: 'Test sound' }) as HTMLButtonElement).disabled).toBe(true)
    second.unmount()

    // Fallback preset set to none
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'none' } }))
    render(<NotificationsPanel />)
    const btn = screen.getByRole('button', { name: 'Test sound' }) as HTMLButtonElement
    expect(btn.disabled).toBe(true)
    fireEvent.click(btn)
    expect(playPreset).not.toHaveBeenCalled()
  })

  it("names Smart notification's sound on each row that plays it, and only while it is on", () => {
    const off = render(<NotificationsPanel />, 'percategory')
    const row = (name: RegExp) => screen.getByRole('combobox', { name })
    expect(row(/^Cron/).textContent).toBe('Use default')
    expect(screen.queryByText(/^Smart notification is on/)).toBeNull()
    off.unmount()

    localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'pop' } }))
    render(<NotificationsPanel />, 'percategory')
    expect(row(/^Approvals and questions/).textContent).toBe('Knock (Smart notification)')
    // A stopped dictation waits on nobody, so it keeps the sound of the Default row, which says so.
    expect(row(/^Interrupted dictation/).textContent).toBe('Use default')
    expect(screen.getByText(/^Smart notification is on, so only Interrupted dictation plays this sound/)).toBeTruthy()
    // Going back to it from a row's own sound plays it.
    fireEvent.click(row(/^Cron/))
    fireEvent.click(screen.getByRole('option', { name: 'Knock (Smart notification)' }))
    expect(loadSoundSettings().perCategory.cron).toBeUndefined()
    expect(playPreset).toHaveBeenLastCalledWith('knock', 0.35)
  })

  it('says "Use default" with Smart notification on when the Default row is silent, because the row is too', () => {
    localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'none' } }))
    render(<NotificationsPanel />, 'percategory')
    expect(screen.getByRole('combobox', { name: /^Cron/ }).textContent).toBe('Use default')
  })

  it("Test sound plays Smart notification's sound while it is on", () => {
    localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    render(<NotificationsPanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Test sound' }))
    expect(playPreset).toHaveBeenCalledWith('knock', 0.35)
  })

  it('approval-row preview matches runtime (presetForKind): plays pulse with no override', () => {
    // Category rows render in CATEGORY_ROWS order:
    // all, turn, dictation, agent, cron, approval, hook, heartbeat, subagent, taskrunner, skills
    // The per-row Test button plays `effective`, which now goes through
    // presetForKind — so approval with no override must play its built-in
    // 'pulse', exactly what runtime plays, not the 'all' fallback.
    render(<NotificationsPanel />, 'percategory')
    const rowTestBtns = screen.getAllByRole('button', { name: 'Test' })
    const approvalIdx = 5
    fireEvent.click(rowTestBtns[approvalIdx])
    const settings = loadSoundSettings()
    expect(presetForKind('approval', settings)).toBe('pulse')
    expect(playPreset).toHaveBeenCalledWith('pulse', settings.volume)
  })

  it('interrupted-dictation row follows the all-categories sound like the other rows', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'blip' } }))
    render(<NotificationsPanel />, 'percategory')
    expect(screen.getByRole('combobox', { name: 'Interrupted dictation' }).textContent).toBe('Use default')
    const rowTestBtns = screen.getAllByRole('button', { name: 'Test' })
    const dictationIdx = 2
    fireEvent.click(rowTestBtns[dictationIdx])
    expect(playPreset).toHaveBeenCalledWith('blip', 0.35)
  })

  it('does not adopt a change into local state when persistence fails (quota)', () => {
    render(<NotificationsPanel />)
    // Make the underlying write fail as a persistent quota error.
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('quota', 'QuotaExceededError')
    })
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    fireEvent.click(toggle) // attempt enabled -> false
    // Save failed: local state must not have adopted the change, so the switch
    // still reads checked. (The persisted value is also unchanged.)
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    setSpy.mockRestore()
  })

  it('reloads the rendered panel when another window writes the sound settings (storage event)', () => {
    // Panel mounts on defaults: sound enabled, chime fallback.
    render(<NotificationsPanel />)
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    expect(toggle.getAttribute('aria-checked')).toBe('true')

    // A DIFFERENT window persists new settings (sound off) then the browser
    // delivers a cross-window `storage` event to this window. The panel must
    // reload from localStorage and re-render, not keep showing its stale state.
    const next = JSON.stringify({ enabled: false, volume: 0.35, perCategory: { all: 'chime' } })
    localStorage.setItem(STORAGE_KEY, next)
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: STORAGE_KEY,
        newValue: next,
        storageArea: localStorage,
      }))
    })
    expect(toggle.getAttribute('aria-checked')).toBe('false')
  })

  it('honors a cross-window clear() (storage event with key=null)', () => {
    // Mount on a non-default (sound off) so a reset to DEFAULTS is observable.
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: false, volume: 0.35, perCategory: { all: 'chime' } }))
    render(<NotificationsPanel />)
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    expect(toggle.getAttribute('aria-checked')).toBe('false')

    // A whole-store clear() in another window fires a storage event with
    // key === null. loadSoundSettings() then returns DEFAULTS (enabled=true).
    localStorage.clear()
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: null,
        newValue: null,
        storageArea: localStorage,
      }))
    })
    expect(toggle.getAttribute('aria-checked')).toBe('true')
  })

  it('ignores storage events for unrelated keys and non-localStorage areas', () => {
    render(<NotificationsPanel />)
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })
    expect(toggle.getAttribute('aria-checked')).toBe('true')

    // Persist a change that WOULD flip the toggle if adopted, but announce it
    // under an unrelated key — the panel must ignore it.
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: false, volume: 0.35, perCategory: { all: 'chime' } }))
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: 'some-other-key',
        newValue: 'x',
        storageArea: localStorage,
      }))
    })
    expect(toggle.getAttribute('aria-checked')).toBe('true')

    // Same for a write to a different storageArea (e.g. sessionStorage).
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: STORAGE_KEY,
        newValue: JSON.stringify({ enabled: false, volume: 0.35, perCategory: { all: 'chime' } }),
        storageArea: sessionStorage,
      }))
    })
    expect(toggle.getAttribute('aria-checked')).toBe('true')
  })

  it('a local edit preserves a newer persisted field the panel render snapshot never saw', () => {
    // Panel mounts on defaults (volume 0.35). Its React render snapshot now
    // holds volume=0.35 and never re-renders for what follows.
    render(<NotificationsPanel />)
    const toggle = screen.getByRole('switch', { name: /Play sound on new notifications/i })

    // Another window advances the VOLUME to 0.8 and persists it WITHOUT a
    // storage event reaching this panel (event dropped, or the write happened
    // between renders). The panel's local `settings` is now stale: it still
    // thinks volume is 0.35.
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0.8, perCategory: { all: 'chime' } }))

    // The user toggles sound OFF in this panel. A stale-state write would
    // spread the panel's old snapshot and clobber volume back to 0.35. Deriving
    // from a fresh persisted snapshot must keep volume=0.8 while only flipping
    // enabled.
    fireEvent.click(toggle)
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!)
    expect(saved.enabled).toBe(false)
    expect(saved.volume).toBe(0.8)
  })

  it('a local edit preserves a newer persisted per-category override the snapshot never saw', () => {
    // Panel mounts on defaults; render snapshot has perCategory { all: 'chime' }.
    const { container } = render(<NotificationsPanel />)

    // Another window adds a cron override the panel's render snapshot never saw.
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'ding' },
    }))

    // A local edit (volume slider) must fold onto the FRESH persisted snapshot,
    // preserving the newer cron override rather than dropping it back to the
    // stale { all: 'chime' } the panel last rendered.
    const slider = container.querySelector('input[type="range"]') as HTMLInputElement
    fireEvent.change(slider, { target: { value: '55' } })
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!)
    expect(saved.volume).toBe(0.55)
    expect(saved.perCategory.cron).toBe('ding')
    expect(saved.perCategory.all).toBe('chime')
  })

  it('renders the push toggle and calls subscribe on enable', () => {
    render(<NotificationsPanel />, 'alerts')
    const toggle = screen.getByRole('switch', { name: /Notify me even when .* is closed/i })
    expect(toggle.getAttribute('aria-checked')).toBe('false')
    fireEvent.click(toggle)
    expect(mockPush.subscribe).toHaveBeenCalledOnce()
  })

  it('disables the push toggle and describes it with the blocked hint when permission is denied', () => {
    const g = globalThis as unknown as { Notification?: unknown }
    const original = g.Notification
    g.Notification = { permission: 'denied', requestPermission: vi.fn(() => Promise.resolve('denied')) }
    mockPush.subscribe.mockClear()
    try {
      render(<NotificationsPanel />, 'alerts')
      const toggle = screen.getByRole('switch', { name: /Notify me even when .* is closed/i })
      expect(toggle.getAttribute('aria-disabled')).toBe('true')
      const describedBy = toggle.getAttribute('aria-describedby')
      expect(describedBy).toBeTruthy()
      // The row's own text is described first; the blocked hint is the last id.
      const hint = document.getElementById(describedBy!.split(' ').pop()!)
      // The hint is a SHORT back-reference to the System notifications row above
      // (#23984), not a second copy of that row's full "blocked" sentence: the
      // same page already shows the full sentence once, and repeating it read
      // as two separate problems.
      expect(hint?.textContent).toBe('Blocked in your browser — see above.')
      expect(screen.getAllByText(/Turn it back on in the site's permission settings/i)).toHaveLength(1)
      fireEvent.click(toggle)
      fireEvent.keyDown(toggle, { key: ' ' })
      expect(mockPush.subscribe).not.toHaveBeenCalled()
    } finally {
      if (original === undefined) delete g.Notification
      else g.Notification = original
    }
  })

  // The hook sets `busy` only inside subscribe()/unsubscribe() and leaves
  // `subscribed` as it was until the call ends, so the pair tells the two
  // directions apart with no extra state (#23984).
  it('says "Turning on…" under the disabled push toggle while subscribing', () => {
    mockPush.busy = true
    mockPush.subscribed = false
    try {
      render(<NotificationsPanel />, 'alerts')
      const toggle = screen.getByRole('switch', { name: /Notify me even when .* is closed/i })
      expect(toggle.getAttribute('aria-disabled')).toBe('true')
      // The switch shows where it is going, matching the line under it.
      expect(toggle.getAttribute('aria-checked')).toBe('true')
      const status = screen.getByRole('status')
      expect(status.textContent).toBe('Turning on…')
    } finally {
      mockPush.busy = false
    }
  })

  it('says "Turning off…" under the disabled push toggle while unsubscribing', () => {
    mockPush.busy = true
    mockPush.subscribed = true
    try {
      render(<NotificationsPanel />, 'alerts')
      const toggle = screen.getByRole('switch', { name: /Notify me even when .* is closed/i })
      expect(toggle.getAttribute('aria-disabled')).toBe('true')
      expect(toggle.getAttribute('aria-checked')).toBe('false')
      const status = screen.getByRole('status')
      expect(status.textContent).toBe('Turning off…')
    } finally {
      mockPush.busy = false
      mockPush.subscribed = false
    }
  })

  it('keeps an empty status region under the push toggle when nothing is in flight', () => {
    render(<NotificationsPanel />, 'alerts')
    screen.getByRole('switch', { name: /Notify me even when .* is closed/i })
    expect(screen.getByTestId('push-busy-status').textContent).toBe('')
  })

  // A live region that mounts already holding its text is not announced by
  // every screen reader, so the same element must exist before it is filled.
  it('fills the already-mounted status region when a subscribe starts', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const tree = () => (
      <MemoryRouter initialEntries={['/settings?tab=notifications&sub=alerts']}>
        <QueryClientProvider client={qc}><NotificationsPanel /></QueryClientProvider>
      </MemoryRouter>
    )
    const view = rtlRender(tree())
    const before = screen.getByTestId('push-busy-status')
    mockPush.busy = true
    try {
      view.rerender(tree())
      const after = screen.getByTestId('push-busy-status')
      expect(after).toBe(before)
      expect(after.textContent).toBe('Turning on…')
    } finally {
      mockPush.busy = false
    }
  })
})
