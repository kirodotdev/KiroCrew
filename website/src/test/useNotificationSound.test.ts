import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import {
  loadSoundSettings,
  saveSoundSettings,
  playPreset,
  presetForKind,
  isSoundMuted,
  useNotificationSound,
  SMART_SOUND,
  SOUND_PRESETS,
  __resetForTests,
  type SoundSettings,
} from '../hooks/useNotificationSound'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { MC_SOUND_SETTINGS_CHANGED_EVENT, MC_NOTIFICATION_EVENT } from '../hooks/notificationEvent'

const STORAGE_KEY = 'mc-notification-sound'

// -- AudioContext mock ---------------------------------------------------------
// Note: the hook module caches a singleton AudioContext. Rather than fight that,
// we install a single shared mock and reset its internals between tests.

/** A gain the way Chrome keeps one: an event that is late is moved to now, and a value
 *  curve that then shares time with another event throws. */
function mockGain() {
  const events: { value: number; start: number; end: number; curve: boolean }[] = []
  const add = (value: number, at: number, length = 0, curve = false) => {
    const start = Math.max(at, mockCtx.renderTime)
    const event = { value, start, end: start + length, curve }
    if (events.some(e => (e.curve || curve) && e.start < event.end && event.start < e.end)) {
      throw new DOMException('overlaps setValueCurveAtTime', 'NotSupportedError')
    }
    events.push(event)
  }
  return {
    events,
    setValueAtTime: vi.fn((value: number, at: number) => add(value, at)),
    linearRampToValueAtTime: vi.fn((value: number, at: number) => add(value, at)),
    exponentialRampToValueAtTime: vi.fn((value: number, at: number) => add(value, at)),
    setValueCurveAtTime: vi.fn((curve: Float32Array, at: number, length: number) => add(curve.at(-1)!, at, length, true)),
  }
}
type MockGain = ReturnType<typeof mockGain>
const loudest = (gain: MockGain) => Math.max(...gain.events.map(e => e.value))

interface MockOsc { connect: ReturnType<typeof vi.fn>; disconnect: ReturnType<typeof vi.fn>; start: ReturnType<typeof vi.fn>; stop: ReturnType<typeof vi.fn>; type: string; frequency: { value: number }; onended: (() => void) | null }

const mockCtx = {
  state: 'running' as 'running' | 'suspended' | 'closed',
  currentTime: 0,
  /** Where the sound really is: past `currentTime` when the page was busy. */
  renderTime: 0,
  destination: {},
  resume: vi.fn(() => Promise.resolve()),
  createOscillator: vi.fn((): MockOsc => {
    const o: MockOsc = { connect: vi.fn(), disconnect: vi.fn(), start: vi.fn(), stop: vi.fn(), type: '', frequency: { value: 0 }, onended: null }
    return o
  }),
  createGain: vi.fn(() => ({
    gain: mockGain(),
    connect: vi.fn(),
    disconnect: vi.fn(),
  })),
}

;(window as unknown as { AudioContext: unknown }).AudioContext = vi.fn(function () { return mockCtx })

beforeEach(() => {
  localStorage.clear()
  __resetForTests()
  mockCtx.state = 'running'
  mockCtx.currentTime = 0
  mockCtx.renderTime = 0
  mockCtx.resume.mockClear()
  mockCtx.resume.mockImplementation(() => Promise.resolve())
  mockCtx.createOscillator.mockClear()
  mockCtx.createGain.mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

// -- loadSoundSettings ---------------------------------------------------------
describe('loadSoundSettings', () => {
  it('returns defaults when localStorage is empty', () => {
    const s = loadSoundSettings()
    expect(s.enabled).toBe(true)
    expect(s.volume).toBe(0.35)
    expect(s.perCategory.all).toBe('chime')
  })

  it('returns defaults when localStorage contains corrupted JSON', () => {
    localStorage.setItem(STORAGE_KEY, '{not valid json')
    const s = loadSoundSettings()
    expect(s.enabled).toBe(true)
    expect(s.volume).toBe(0.35)
  })

  it('merges partial settings with defaults', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: false }))
    const s = loadSoundSettings()
    expect(s.enabled).toBe(false)
    expect(s.volume).toBe(0.35)
    expect(s.perCategory.all).toBe('chime')
  })

  it('clamps volume to [0, 1]', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ volume: 5 }))
    expect(loadSoundSettings().volume).toBe(1)
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ volume: -3 }))
    expect(loadSoundSettings().volume).toBe(0)
  })

  it('rejects invalid preset values in perCategory (prevents runtime TypeError in playPreset)', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      perCategory: { all: 'BOGUS', cron: 'ding' },
    }))
    const s = loadSoundSettings()
    expect(s.perCategory.all).toBe('chime') // fell back to default
    expect(s.perCategory.cron).toBe('ding') // valid preset preserved
  })

  it('rejects unknown category keys in perCategory', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      perCategory: { all: 'ding', bogusCategory: 'chime' },
    }))
    const s = loadSoundSettings()
    expect(s.perCategory.all).toBe('ding')
    expect((s.perCategory as Record<string, unknown>).bogusCategory).toBeUndefined()
  })

  it('keeps a valid sound schedule, switched off or on, and drops one that is not', () => {
    const days = [{ from: 480, to: 1080 }, null, null, null, null, null, { from: 0, to: 1440 }]
    const load = (schedule: unknown) => {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ schedule }))
      return loadSoundSettings().schedule
    }
    expect(load({ on: true, days })).toEqual({ on: true, days })
    expect(load({ on: false, days })).toEqual({ on: false, days })
    // Switched off, a Tuesday 3:00 outside its hours still sounds.
    expect(isSoundMuted({ enabled: true, volume: 0.35, perCategory: {}, schedule: { on: false, days } }, new Date(2026, 10, 24, 3, 0).getTime())).toBe(false)
    for (const bad of [
      { on: true, days: days.slice(1) },
      { on: true, days: [{ from: 600, to: 600 }, ...days.slice(1)] },
      { on: true, days: [{ from: 480, to: 1441 }, ...days.slice(1)] },
      { on: true, days: [{ from: 7.5, to: 1080 }, ...days.slice(1)] },
      { on: 'yes', days },
    ]) {
      expect(load(bad)).toBeUndefined()
    }
  })

  it('ignores non-string preset values', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      perCategory: { all: 123, cron: null },
    }))
    const s = loadSoundSettings()
    expect(s.perCategory.all).toBe('chime') // default
    expect(s.perCategory.cron).toBeUndefined()
  })
})

// -- saveSoundSettings ---------------------------------------------------------
describe('saveSoundSettings', () => {
  it('writes to localStorage and dispatches change event', () => {
    const listener = vi.fn()
    window.addEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, listener)
    const s: SoundSettings = { enabled: true, volume: 0.5, perCategory: { all: 'ding' } }
    expect(saveSoundSettings(s)).toBe(true)
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY)!)).toEqual(s)
    expect(listener).toHaveBeenCalledTimes(1)
    window.removeEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, listener)
  })

  it('returns false and does NOT dispatch when persistence fails (quota)', () => {
    // A quota-dropped write must not announce a change: otherwise every mounted
    // useNotificationSound reloads and reads the OLD stored value, diverging
    // from what the user chose. safeSetItem swallows a persistent quota error
    // and returns false — simulate that by making setItem throw a
    // QuotaExceededError with no reclaimable keys present.
    const listener = vi.fn()
    window.addEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, listener)
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('quota', 'QuotaExceededError')
    })
    const s: SoundSettings = { enabled: true, volume: 0.5, perCategory: { all: 'ding' } }
    expect(saveSoundSettings(s)).toBe(false)
    expect(listener).not.toHaveBeenCalled()
    setSpy.mockRestore()
    window.removeEventListener(MC_SOUND_SETTINGS_CHANGED_EVENT, listener)
  })
})

// -- presetForKind -------------------------------------------------------------
describe('presetForKind', () => {
  const base: SoundSettings = { enabled: true, volume: 0.5, perCategory: { all: 'chime', cron: 'ding' } }

  it('returns "none" when disabled', () => {
    expect(presetForKind('cron', { ...base, enabled: false })).toBe('none')
  })

  it('returns category-specific preset when set', () => {
    expect(presetForKind('cron', base)).toBe('ding')
  })

  it('falls back to built-in category default when no category-specific preset', () => {
    expect(presetForKind('approval', base)).toBe('pulse')
  })

  it('falls back to "all" for undefined kind', () => {
    expect(presetForKind(undefined, base)).toBe('chime')
  })

  it('falls back to "all" for empty kind', () => {
    expect(presetForKind('', base)).toBe('chime')
  })

  it('ignores unknown kinds (does not cast silently)', () => {
    expect(presetForKind('totally-new-kind', base)).toBe('chime')
  })

  it('falls back to "chime" when perCategory.all is missing', () => {
    expect(presetForKind('anything', { ...base, perCategory: {} })).toBe('chime')
  })

  it('resolves the turn category with override and fallback', () => {
    expect(presetForKind('turn', base)).toBe('chime') // no override -> all
    expect(presetForKind('turn', { ...base, perCategory: { ...base.perCategory, turn: 'blip' } })).toBe('blip')
    expect(presetForKind('turn', { ...base, perCategory: { ...base.perCategory, turn: 'none' } })).toBe('none')
  })

  it('resolves the agent category with override and fallback', () => {
    // 'agent' is the kind on Agent Message feed notifications (system.agent
    // channel) — it must resolve its own override, not fall through as an
    // unknown kind, so "silent default + audible agent messages" works.
    expect(presetForKind('agent', base)).toBe('chime') // no override -> all
    expect(presetForKind('agent', { ...base, perCategory: { ...base.perCategory, agent: 'ding' } })).toBe('ding')
    expect(presetForKind('agent', { ...base, perCategory: { ...base.perCategory, all: 'none', agent: 'ding' } })).toBe('ding')
  })

  it('global all=none silences approval built-in pulse when approval has no override', () => {
    // The whole point of setting all=none is to silence everything. A built-in
    // category default (approval -> pulse) must NOT survive an explicit global
    // silence, or the setting reads as ignored.
    expect(presetForKind('approval', { ...base, perCategory: { all: 'none' } })).toBe('none')
  })

  it('an explicit approval override still wins over global all=none', () => {
    expect(presetForKind('approval', { ...base, perCategory: { all: 'none', approval: 'ding' } })).toBe('ding')
  })

  it('built-in approval pulse still applies when the global fallback is audible', () => {
    // Regression guard: the all=none rule must not disable the built-in default
    // when the fallback is a real preset.
    expect(presetForKind('approval', { ...base, perCategory: { all: 'chime' } })).toBe('pulse')
    expect(presetForKind('approval', { ...base, perCategory: {} })).toBe('pulse') // fallback chime
  })

  it('resolves the dictation category like the other categories: override, then the all-categories sound', () => {
    expect(presetForKind('dictation', base)).toBe('chime')
    expect(presetForKind('dictation', { ...base, perCategory: { ...base.perCategory, dictation: 'pop' } })).toBe('pop')
    expect(presetForKind('dictation', { ...base, perCategory: { ...base.perCategory, dictation: 'none' } })).toBe('none')
    expect(presetForKind('dictation', { ...base, perCategory: { all: 'none' } })).toBe('none')
  })
})

// -- playPreset ---------------------------------------------------------------
describe("Smart notification's own sound", () => {
  const base: SoundSettings = { enabled: true, volume: 0.35, perCategory: { all: 'chime' } }
  beforeEach(() => localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1'))

  it('is what every notification plays, approvals and finished turns too, but not dictation that stopped', () => {
    for (const kind of ['approval', 'turn', 'agent', 'cron', 'unknown', undefined]) {
      expect(presetForKind(kind, base)).toBe(SMART_SOUND)
    }
    expect(presetForKind('dictation', base)).toBe('chime')
  })

  it('plays only while Smart notification is on', () => {
    localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    expect(presetForKind('approval', base)).toBe('pulse')
    expect(presetForKind('agent', base)).toBe('chime')
  })

  it("yields to a category's own sound, to the switch, and to all=none", () => {
    expect(presetForKind('cron', { ...base, perCategory: { all: 'chime', cron: 'pop' } })).toBe('pop')
    expect(presetForKind('cron', { ...base, enabled: false })).toBe('none')
    expect(presetForKind('cron', { ...base, perCategory: { all: 'none' } })).toBe('none')
  })

  it('is short, and no overlap drives it past full scale', () => {
    playPreset(SMART_SOUND, 1)
    const oscs = mockCtx.createOscillator.mock.results.map(r => r.value as MockOsc)
    const steps = oscs.map(o => ({ start: o.start.mock.calls[0][0] as number, stop: o.stop.mock.calls[0][0] as number }))
    expect(Math.max(...steps.map(s => s.stop))).toBeLessThan(0.5)
    const peaks = mockCtx.createGain.mock.results.map(r => loudest(r.value.gain as MockGain))
    for (const at of steps) {
      const loud = steps.reduce((sum, s, i) => (s.start <= at.start && at.start < s.stop ? sum + peaks[i] : sum), 0)
      expect(loud).toBeLessThanOrEqual(1.1)
    }
  })
})

describe('playPreset', () => {
  it.each([0, 0.01, 0.02, 0.04, 0.08, 0.3])('schedules every note when the page is %d s late', late => {
    mockCtx.renderTime = late
    playPreset(SMART_SOUND, 0.5)
    expect(mockCtx.createOscillator).toHaveBeenCalledTimes(6)
    for (const { value } of mockCtx.createGain.mock.results) {
      expect((value.gain as MockGain).events.at(-1)!.value).toBe(0)
    }
    expect(mockCtx.createOscillator.mock.results.every(r => (r.value as MockOsc).stop.mock.calls.length === 1)).toBe(true)
  })

  it('no-ops for "none"', () => {
    playPreset('none', 0.5)
    expect(mockCtx.createOscillator).not.toHaveBeenCalled()
  })

  it('no-ops when volume <= 0', () => {
    playPreset('chime', 0)
    playPreset('chime', -0.1)
    expect(mockCtx.createOscillator).not.toHaveBeenCalled()
  })

  it('primes resume() when AudioContext is suspended and schedules oscillators after resume succeeds', async () => {
    mockCtx.state = 'suspended'
    // Simulate the browser transitioning to 'running' as part of resume()
    mockCtx.resume.mockImplementation(() => {
      mockCtx.state = 'running'
      return Promise.resolve()
    })
    playPreset('chime', 0.5)
    expect(mockCtx.resume).toHaveBeenCalledTimes(1)
    // Initially no oscillators (scheduling happens in the resume promise callback)
    expect(mockCtx.createOscillator).not.toHaveBeenCalled()
    // After the resume promise resolves, the tones get scheduled
    await Promise.resolve()
    await Promise.resolve()
    expect(mockCtx.createOscillator).toHaveBeenCalled()
  })

  it('does not schedule oscillators if resume() resolves without transitioning to running', async () => {
    mockCtx.state = 'suspended'
    mockCtx.resume.mockImplementation(() => Promise.resolve()) // stays suspended
    playPreset('chime', 0.5)
    await Promise.resolve()
    await Promise.resolve()
    expect(mockCtx.createOscillator).not.toHaveBeenCalled()
  })

  it('bails out when AudioContext is closed (does not throw InvalidStateError)', () => {
    mockCtx.state = 'closed'
    // Should not throw, and should not attempt to schedule oscillators
    expect(() => playPreset('chime', 0.5)).not.toThrow()
    expect(mockCtx.createOscillator).not.toHaveBeenCalled()
    // resume() is NOT called for closed — only for suspended
    expect(mockCtx.resume).not.toHaveBeenCalled()
  })

  it('recovers from closed state on next call (rebuilds AudioContext singleton)', () => {
    const AudioContextSpy = window.AudioContext as unknown as ReturnType<typeof vi.fn>
    const callsBefore = AudioContextSpy.mock.calls.length

    // First call sees 'closed' → should clear the singleton and bail out
    mockCtx.state = 'closed'
    playPreset('chime', 0.5)
    expect(mockCtx.createOscillator).not.toHaveBeenCalled()

    // Next call with a running context should build a fresh AudioContext
    // (singleton was cleared) and actually schedule oscillators.
    mockCtx.state = 'running'
    playPreset('chime', 0.5)
    expect(AudioContextSpy.mock.calls.length).toBeGreaterThan(callsBefore)
    expect(mockCtx.createOscillator).toHaveBeenCalled()
  })

  it('schedules oscillators for a valid preset when running', () => {
    playPreset('ding', 0.5)
    expect(mockCtx.createOscillator).toHaveBeenCalled()
  })

  it('schedules a perceptual-volume envelope with smooth attack and release', () => {
    mockCtx.currentTime = 2
    playPreset('ding', 0.5)

    const { events } = mockCtx.createGain.mock.results.at(-1)!.value.gain as MockGain
    const expectedPeak = (0.5 ** 1.5) * 0.98
    const expectedFloor = expectedPeak * 0.01
    const valueAt = (time: number) => {
      const next = events.findIndex(e => e.start >= time)
      const [from, to] = [events[Math.max(0, next - 1)], events[next]]
      return to.start === from.start ? to.value : from.value + (to.value - from.value) * (time - from.start) / (to.start - from.start)
    }

    // The attack: a smooth rise from nothing in the first 5 ms.
    expect(events[0]).toMatchObject({ value: 0, start: 2 })
    expect(valueAt(2.00125)).toBeLessThan(expectedPeak * 0.25)
    expect(valueAt(2.00375)).toBeGreaterThan(expectedPeak * 0.75)
    expect(valueAt(2.005)).toBeCloseTo(expectedPeak)
    // The decay to the floor, then a smooth release to nothing in the last 5 ms.
    const decay = mockCtx.createGain.mock.results.at(-1)!.value.gain.exponentialRampToValueAtTime.mock.calls[0]
    expect(decay[0]).toBeCloseTo(expectedFloor)
    expect(decay[1]).toBeCloseTo(2.445)
    expect(events.at(-1)!.value).toBe(0)
    expect(events.at(-1)!.start).toBeCloseTo(2.45)
    const times = events.map(e => e.start)
    expect(times).toEqual([...times].sort((x, y) => x - y))
  })

  it('applies extra headroom to the overlapping chime preset', () => {
    playPreset('chime', 0.5)
    expect(loudest(mockCtx.createGain.mock.results[0]!.value.gain as MockGain)).toBeCloseTo((0.5 ** 1.5) * 0.89)
  })

  it('disconnects oscillator and gain when onended fires (memory-leak guard)', () => {
    playPreset('ding', 0.5)
    const osc = mockCtx.createOscillator.mock.results.at(-1)!.value as MockOsc
    const gain = mockCtx.createGain.mock.results.at(-1)!.value as { disconnect: ReturnType<typeof vi.fn> }
    expect(osc.onended).toBeTypeOf('function')
    osc.onended!()
    expect(osc.disconnect).toHaveBeenCalled()
    expect(gain.disconnect).toHaveBeenCalled()
  })
})

// -- useNotificationSound hook: cooldown debounce ------------------------------
describe('useNotificationSound', () => {
  it('debounces notifications within 300ms cooldown', () => {
    let nowMs = 1000
    const perf = vi.spyOn(performance, 'now').mockImplementation(() => nowMs)

    const { unmount } = renderHook(() => useNotificationSound())
    const oscsBefore = mockCtx.createOscillator.mock.calls.length

    const dispatch = () => window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'cron' } }))

    nowMs = 1000; dispatch() // first call → plays
    const after1 = mockCtx.createOscillator.mock.calls.length
    nowMs = 1100; dispatch() // 100ms later → within cooldown, skipped
    const after2 = mockCtx.createOscillator.mock.calls.length
    nowMs = 1500; dispatch() // 500ms after first → past cooldown, plays
    const after3 = mockCtx.createOscillator.mock.calls.length

    expect(after1).toBeGreaterThan(oscsBefore) // first played
    expect(after2).toBe(after1)                // second was debounced
    expect(after3).toBeGreaterThan(after2)     // third played

    perf.mockRestore()
    unmount()
  })

  it('silent notification (preset=none) does not consume the cooldown window', () => {
    saveSoundSettings({ enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'none' } })
    let nowMs = 1000
    const perf = vi.spyOn(performance, 'now').mockImplementation(() => nowMs)
    const { unmount } = renderHook(() => useNotificationSound())
    const oscsBefore = mockCtx.createOscillator.mock.calls.length

    nowMs = 1000
    window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'cron' } }))
    expect(mockCtx.createOscillator.mock.calls.length).toBe(oscsBefore)

    nowMs = 1050
    window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'approval' } }))
    expect(mockCtx.createOscillator.mock.calls.length).toBeGreaterThan(oscsBefore)

    perf.mockRestore()
    unmount()
  })

  it('a timed mute silences notifications, approvals included, until it runs out', () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    const start = 1_700_000_000_000
    vi.setSystemTime(start)
    saveSoundSettings({ enabled: true, volume: 0.35, perCategory: { all: 'chime' }, mutedUntil: start + 60_000 })
    const { unmount } = renderHook(() => useNotificationSound())
    const before = mockCtx.createOscillator.mock.calls.length
    const dispatch = () => window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'approval' } }))

    dispatch()
    expect(mockCtx.createOscillator.mock.calls.length).toBe(before)

    vi.setSystemTime(start + 60_000)
    dispatch()
    expect(mockCtx.createOscillator.mock.calls.length).toBeGreaterThan(before)
    unmount()
  })

  it('weekly sound hours silence notifications outside the day\'s hours, approvals included', () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    // Clear of the 300 ms cooldown, which reads performance.now(), not Date.
    vi.spyOn(performance, 'now').mockReturnValue(10_000)
    const workday = { from: 8 * 60, to: 18 * 60 }
    // Monday first: Monday to Friday 8:00-18:00, no sound at the weekend.
    saveSoundSettings({ enabled: true, volume: 0.35, perCategory: { all: 'chime' }, schedule: { on: true, days: [workday, workday, workday, workday, workday, null, null] } })
    const { unmount } = renderHook(() => useNotificationSound())
    const plays = () => mockCtx.createOscillator.mock.calls.length
    const dispatchAt = (at: Date) => {
      vi.setSystemTime(at)
      window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'approval' } }))
    }
    const before = plays()

    dispatchAt(new Date(2026, 10, 28, 10, 0)) // Saturday 10:00
    dispatchAt(new Date(2026, 10, 24, 19, 0)) // Tuesday 19:00
    dispatchAt(new Date(2026, 10, 24, 18, 0)) // Tuesday 18:00, the end is not included
    expect(plays()).toBe(before)

    dispatchAt(new Date(2026, 10, 24, 10, 0)) // Tuesday 10:00
    expect(plays()).toBeGreaterThan(before)
    unmount()
  })

  it('unsubscribes on unmount', () => {
    const removeSpy = vi.spyOn(window, 'removeEventListener')
    const { unmount } = renderHook(() => useNotificationSound())
    unmount()
    expect(removeSpy).toHaveBeenCalledWith(MC_SOUND_SETTINGS_CHANGED_EVENT, expect.any(Function))
    expect(removeSpy).toHaveBeenCalledWith(MC_NOTIFICATION_EVENT, expect.any(Function))
    expect(removeSpy).toHaveBeenCalledWith('storage', expect.any(Function))
  })

  it('cross-tab storage event for the sound key reloads settings', () => {
    // Mount with the default (cron -> plays 'chime'). Another tab silences cron,
    // writes the key, and fires a `storage` event. The mounted hook must reload
    // and then treat a cron notification as silent.
    let nowMs = 1000
    const perf = vi.spyOn(performance, 'now').mockImplementation(() => nowMs)
    const { unmount } = renderHook(() => useNotificationSound())

    // Simulate the other tab's persisted value, then the DOM storage event.
    const next: SoundSettings = { enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'none' } }
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
    window.dispatchEvent(new StorageEvent('storage', {
      key: STORAGE_KEY, newValue: JSON.stringify(next), storageArea: localStorage,
    }))

    const before = mockCtx.createOscillator.mock.calls.length
    nowMs = 2000
    window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'cron' } }))
    expect(mockCtx.createOscillator.mock.calls.length).toBe(before) // reloaded -> cron silent

    perf.mockRestore()
    unmount()
  })

  it('ignores a storage event for a different key', () => {
    saveSoundSettings({ enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'none' } })
    let nowMs = 1000
    const perf = vi.spyOn(performance, 'now').mockImplementation(() => nowMs)
    const { unmount } = renderHook(() => useNotificationSound())

    // A different key silences cron in storage, but its storage event names an
    // unrelated key: the hook must NOT reload, so cron stays 'none' (from the
    // mount load) — verify by flipping cron audible in storage under the WRONG
    // key and confirming it is NOT picked up.
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'ding' } }))
    window.dispatchEvent(new StorageEvent('storage', {
      key: 'some-other-key', newValue: 'x', storageArea: localStorage,
    }))

    const before = mockCtx.createOscillator.mock.calls.length
    nowMs = 2000
    window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'cron' } }))
    expect(mockCtx.createOscillator.mock.calls.length).toBe(before) // not reloaded -> cron still silent

    perf.mockRestore()
    unmount()
  })

  it('ignores a storage event from a different storage area', () => {
    saveSoundSettings({ enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'none' } })
    let nowMs = 1000
    const perf = vi.spyOn(performance, 'now').mockImplementation(() => nowMs)
    const { unmount } = renderHook(() => useNotificationSound())

    // A sessionStorage write in a same-origin iframe also fires 'storage'; the
    // key matches but storageArea is not localStorage, so the hook must ignore
    // it and keep the mount-loaded cron='none'.
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ enabled: true, volume: 0.35, perCategory: { all: 'chime', cron: 'ding' } }))
    window.dispatchEvent(new StorageEvent('storage', {
      key: STORAGE_KEY, newValue: 'x', storageArea: sessionStorage,
    }))

    const before = mockCtx.createOscillator.mock.calls.length
    nowMs = 2000
    window.dispatchEvent(new CustomEvent(MC_NOTIFICATION_EVENT, { detail: { kind: 'cron' } }))
    expect(mockCtx.createOscillator.mock.calls.length).toBe(before) // ignored -> cron still silent

    perf.mockRestore()
    unmount()
  })
})

// -- SOUND_PRESETS invariant ---------------------------------------------------
describe('SOUND_PRESETS', () => {
  it('exports the expected preset names', () => {
    expect(SOUND_PRESETS).toEqual(['chime', 'ding', 'blip', 'pop', 'pulse'])
  })
})
