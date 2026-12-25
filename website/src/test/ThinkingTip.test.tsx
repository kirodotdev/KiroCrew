import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { useLayoutEffect, useState, type ReactNode, type SetStateAction } from 'react'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import '../i18n/all'
import ChatFooter from '../pages/chat/ChatFooter'
import { pickExploratoryTip, pickMomentTip, ThinkingTipController, TIP_DELAY_MS, uniformIndex, useThinkingTip, useThinkingTipEnv, type ExploratoryTip, type ThinkingTipRowValue } from '../pages/chat/ThinkingTip'
import { ThinkingTip, ThinkingTipRow, tipRuns } from '../pages/chat/ThinkingTipView'
import { api } from '../api/client'
import { __resetForTests as resetDrafts, saveDrafts } from '../utils/chatDrafts'
import { noteComposerDraftPresence } from '../utils/composerDraftPresence'
import { SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'
import { claimTipSurface, tipSurfaceAvailable, useTipSurfaceScope } from '../pages/chat/tipSurfaceArbitration'
import { TipCard, useTipTrigger, type Tip } from '../components/TipCard'

// The phone breakpoint, switched per test.
const viewport = vi.hoisted(() => ({ phone: false }))
vi.mock('../hooks/useIsMobile', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => viewport.phone,
}))
// A touch screen (coarse pointer or no hover), switched per test.
const pointer = vi.hoisted(() => ({ touch: false }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => pointer.touch }))
// The recorder module the microphone check loads lazily; `fail` makes that
// load reject, as a chunk that cannot be fetched does.
const voice = vi.hoisted(() => ({ fail: false }))
vi.mock('../hooks/useVoiceInput', () => ({
  get voiceInputSupported() {
    if (voice.fail) throw new Error('chunk failed')
    return false
  },
}))
// The dashboard language, switched per test.
const lang = vi.hoisted(() => ({ resolved: 'en' }))
vi.mock('../i18n/LanguageProvider', async (importOriginal) => {
  const real = await importOriginal<typeof import('../i18n/LanguageProvider')>()
  return { ...real, useLanguage: () => ({ ...real.useLanguage(), resolved: lang.resolved }) }
})

const SIDE: ExploratoryTip = { id: 'e07-side-chat', body: '**Side question?** Type `/side` or `/btw`.', requires: [] }
const VOICE: ExploratoryTip = { id: 'e09-voice-input', body: '**Want to dictate?** Press **Voice input**.', requires: ['microphone'] }
const base = { stopping: false, state: '', lastRole: 'user' }
// ChatFooter draws the tip through the row builder ThinkingTipController
// hands up; these tests build it directly.
const tipRow = ({ tip = null, loadError = null, onShown = () => {}, onDismiss = () => {} }: {
  tip?: ExploratoryTip | null; loadError?: string | null; onShown?: () => void; onDismiss?: () => void
}) => (statusRow: ReactNode) => (
  <ThinkingTipRow
    statusRow={statusRow}
    tip={tip}
    loadError={loadError}
    onShown={() => { onShown(); return true }}
    onDismiss={onDismiss}
    dismissError={null}
  />
)

afterEach(() => { vi.restoreAllMocks(); viewport.phone = false; pointer.touch = false; lang.resolved = 'en'; voice.fail = false })

describe('tipRuns', () => {
  it('splits bold and code runs and keeps the words', () => {
    expect(tipRuns(SIDE.body)).toEqual([
      { kind: 'bold', text: 'Side question?' },
      { kind: 'text', text: ' Type ' },
      { kind: 'code', text: '/side' },
      { kind: 'text', text: ' or ' },
      { kind: 'code', text: '/btw' },
      { kind: 'text', text: '.' },
    ])
  })
})

describe('pickExploratoryTip', () => {
  it('skips dismissed tips and tips whose requirement is not met', () => {
    const env = new Set<string>()
    expect(pickExploratoryTip([SIDE, VOICE], env, new Set(), n => n - 1)).toBe(SIDE)
    expect(pickExploratoryTip([SIDE, VOICE], env, new Set([SIDE.id]))).toBeNull()
    expect(pickExploratoryTip([SIDE, VOICE], new Set(['microphone']), new Set(), n => n - 1)).toBe(VOICE)
    expect(pickExploratoryTip([{ ...SIDE, requires: ['unknown-key'] }], new Set(['desktop']), new Set())).toBeNull()
  })
})

const STEER: ExploratoryTip = { id: 'e03-steer-or-queue', body: '**Typing while it works?** Use Steer or Queue.', requires: [], when: ['turn_draft'] }

describe('pickMomentTip', () => {
  it('picks only a tip marked for the moment, still honouring requirements and dismissals', () => {
    const env = new Set<string>()
    expect(pickMomentTip([SIDE, STEER], env, new Set(), n => n - 1)).toBe(STEER)
    expect(pickMomentTip([SIDE, STEER], env, new Set([STEER.id]))).toBeNull()
    expect(pickMomentTip([SIDE, { ...STEER, requires: ['split_send'] }], env, new Set())).toBeNull()
    expect(pickMomentTip([SIDE], env, new Set())).toBeNull()
  })
})

describe('uniformIndex', () => {
  it('redraws a value in the uneven top slice and stays in range', () => {
    const draws = [2 ** 32 - 1, 7]
    const spy = vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
      ;(a as unknown as Uint32Array)[0] = draws.shift() ?? 0
      return a
    })
    // 2**32 - 1 is above the largest multiple of 3, so it is redrawn; 7 % 3 = 1.
    expect(uniformIndex(3)).toBe(1)
    expect(spy).toHaveBeenCalledTimes(2)
  })
})

describe('ChatFooter thinking tip', () => {
  it('shows the tip after "Thinking…" while the turn runs, and hides it when the turn ends', () => {
    const onShown = vi.fn()
    const row = tipRow({ tip: SIDE, onShown })
    const { rerender } = render(<ChatFooter {...base} running thinkingTipRow={row} />)
    expect(screen.getByText('Thinking…')).toBeInTheDocument()
    const text = screen.getByTestId('thinking-tip-text')
    expect(text.textContent).toBe('Tip: Side question? Type /side or /btw.')
    // 2-A: a bold accent "Tip:" label, and no divider between the row and the tip.
    const label = screen.getByTestId('thinking-tip-label')
    expect(label.textContent).toBe('Tip:')
    expect(label.className).not.toContain('font-bold')
    expect(label.className).toContain('text-accent')
    expect(screen.getByTestId('thinking-tip').querySelector('.w-px')).toBeNull()
    expect(text.querySelector('strong:not([data-testid])')?.textContent).toBe('Side question?')
    expect([...text.querySelectorAll('kbd')].map(c => c.textContent)).toEqual(['/side', '/btw'])
    // A long tip is never cut off: the row wraps it onto its own line.
    expect(text.className).not.toContain('truncate')
    expect(screen.getByTestId('thinking-tip').parentElement?.className).toContain('flex-wrap')
    expect(onShown).toHaveBeenCalledTimes(1)
    rerender(<ChatFooter {...base} running={false} thinkingTipRow={row} />)
    expect(screen.queryByTestId('thinking-tip')).toBeNull()
  })

  it('leaves the row as it was without a tip', () => {
    render(<ChatFooter {...base} running />)
    expect(screen.queryByTestId('thinking-tip')).toBeNull()
    expect(screen.getByRole('status').parentElement?.className).toBe('py-2.5')
  })

  it('names a failed tip load beside "Thinking…" when there is no tip', () => {
    render(<ChatFooter {...base} running thinkingTipRow={tipRow({ loadError: 'HTTP 503' })} />)
    expect(screen.getByText('Thinking…')).toBeInTheDocument()
    expect(screen.getByTestId('thinking-tip-load-error')).toBeInTheDocument()
  })

  it('names a refresh that failed beside a tip already shown', () => {
    // The tip stays from the earlier read; the later read failed.
    render(<ChatFooter {...base} running thinkingTipRow={tipRow({ tip: SIDE, loadError: 'HTTP 503' })} />)
    expect(screen.getByTestId('thinking-tip-text')).toBeInTheDocument()
    expect(screen.getByTestId('thinking-tip-load-error')).toBeInTheDocument()
  })

  it('dismisses from the hover x', () => {
    const onDismiss = vi.fn()
    render(<ChatFooter {...base} running thinkingTipRow={tipRow({ tip: SIDE, onDismiss })} />)
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss tip' }))
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })
})

function mockApi(opts: { optedOut?: boolean; tips?: ExploratoryTip[]; contextual?: boolean; bank?: Promise<{ tips: ExploratoryTip[]; contextual?: boolean }> } = {}) {
  const feedback = vi.spyOn(api, 'tipsFeedback').mockResolvedValue({ ok: true })
  vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true, opted_out: !!opts.optedOut, cadence_hours: 6 })
  vi.spyOn(api, 'tipsExploratory').mockImplementation(() => opts.bank ?? Promise.resolve({ tips: opts.tips ?? [SIDE], ...(opts.contextual ? { contextual: true } : {}) }))
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: {} } as Awaited<ReturnType<typeof api.kirocrewConfig>>)
  const next = vi.spyOn(api, 'tipsNext')
  return { feedback, next }
}

function wrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

const ENV: ReadonlySet<string> = new Set(['desktop'])
const TURN_ID = 'g:1'
// The pick waits on a chain: tipsStatus settles, then tipsExploratory is
// enabled and settles, then the turn and pick effects run. A loaded worker can
// take that past waitFor's one-second default.
const CHAIN_TIMEOUT = { timeout: 5000 }
// A turn shows its tip only after TIP_DELAY_MS. The hook tests run on a fake
// clock that also follows real time, so the queries still settle, and move it
// past the delay themselves: no test waits on the delay for real.
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
// The turn's delay starts once tips are known to be on, the render that also
// enables the bank read; wait for that read, then let the effects run.
const loaded = async () => { await waitFor(() => expect(api.tipsExploratory).toHaveBeenCalled(), CHAIN_TIMEOUT); await advance(0) }
const pastDelay = async () => { await loaded(); await advance(TIP_DELAY_MS) }
const fakeClock = () => {
  beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }) })
  afterEach(() => { vi.useRealTimers() })
}

describe('useThinkingTip', () => {
  fakeClock()

  it('picks one tip per turn, reports it shown once, and drops it at turn end', async () => {
    const { feedback, next } = mockApi()
    const { result, rerender } = renderHook(({ running, turnId }) => useThinkingTip(running, 's1', false, ENV, turnId), {
      initialProps: { running: true, turnId: 'g:1' }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown(); result.current.onShown() })
    expect(feedback).toHaveBeenCalledTimes(1)
    expect(feedback).toHaveBeenCalledWith(SIDE.id, 'shown')
    rerender({ running: false })
    expect(result.current.tip).toBeNull()
    // The card above the composer has its own fetch; this row never asks for it.
    expect(next).not.toHaveBeenCalled()
  })

  describe('with contextual tips on (the gateway marks a tip with `when`)', () => {
    afterEach(() => { resetDrafts() })

    it('shows the typing tip, and reports it as context, when the composer holds a draft', async () => {
      const { feedback } = mockApi({ tips: [SIDE, STEER], contextual: true })
      saveDrafts({ s1: 'steer it this way' })
      // Draw 0 would pick SIDE without the draft; the draft is what swaps it.
      vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
        ;(a as unknown as Uint32Array)[0] = 0
        return a
      })
      const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(STEER.id), CHAIN_TIMEOUT)
      act(() => { result.current.onShown() })
      expect(feedback).toHaveBeenCalledWith(STEER.id, 'shown', 'context')
    })

    it('sees typing the composer has not saved yet', async () => {
      const { feedback } = mockApi({ tips: [SIDE, STEER], contextual: true })
      vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
        ;(a as unknown as Uint32Array)[0] = 0
        return a
      })
      // Nothing saved: the 300 ms save has not run, but the composer reports text.
      noteComposerDraftPresence('s1', 'typing right now')
      const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(STEER.id), CHAIN_TIMEOUT)
      act(() => { result.current.onShown() })
      expect(feedback).toHaveBeenCalledWith(STEER.id, 'shown', 'context')
    })

    it('trusts an emptied composer over a draft still waiting to be saved away', async () => {
      mockApi({ tips: [SIDE, STEER], contextual: true })
      vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
        ;(a as unknown as Uint32Array)[0] = 0
        return a
      })
      saveDrafts({ s1: 'old text' })
      noteComposerDraftPresence('s1', '')
      const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    })

    it('keeps the random pick, reported as rotation, when the composer is empty', async () => {
      const { feedback } = mockApi({ tips: [SIDE, { ...STEER, requires: ['split_send'] }], contextual: true })
      const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
      act(() => { result.current.onShown() })
      expect(feedback).toHaveBeenCalledWith(SIDE.id, 'shown', 'rotation')
    })

    it('keeps the random pick when the draft is in another chat', async () => {
      mockApi({ tips: [SIDE, STEER], contextual: true })
      saveDrafts({ other: 'typing elsewhere' })
      vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
        ;(a as unknown as Uint32Array)[0] = 0
        return a
      })
      const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    })
  })

  describe('contextual accounting and timing', () => {
    afterEach(() => { resetDrafts() })

    it('still reports the pick as rotation once the typing tip is gone from the bank', async () => {
      // The gateway says contextual: true although no tip carries `when` any more.
      const { feedback } = mockApi({ tips: [SIDE], contextual: true })
      const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
      act(() => { result.current.onShown() })
      expect(feedback).toHaveBeenCalledWith(SIDE.id, 'shown', 'rotation')
    })

    it('keeps contextual selection after another tip is dismissed from the cached bank', async () => {
      const { feedback } = mockApi({ tips: [SIDE, STEER], contextual: true })
      vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
        ;(a as unknown as Uint32Array)[0] = 0
        return a
      })
      const { result, rerender } = renderHook(({ running, turnId }) => useThinkingTip(running, 's1', false, ENV, turnId), {
        initialProps: { running: true, turnId: 'g:1' }, wrapper: wrapper(),
      })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
      await act(async () => { result.current.dismiss() })
      rerender({ running: false, turnId: 'g:1' })
      // The next turn starts with a draft in the composer.
      saveDrafts({ s1: 'steer it this way' })
      rerender({ running: true, turnId: 'g:2' })
      await pastDelay()
      await waitFor(() => expect(result.current.tip?.id).toBe(STEER.id), CHAIN_TIMEOUT)
      act(() => { result.current.onShown() })
      expect(feedback).toHaveBeenLastCalledWith(STEER.id, 'shown', 'context')
    })

    it('shows the typing tip when the bank arrives after the delay and the composer holds a draft', async () => {
      let arrive: (v: { tips: ExploratoryTip[]; contextual: boolean }) => void = () => {}
      const bank = new Promise<{ tips: ExploratoryTip[]; contextual: boolean }>(res => { arrive = res })
      const { feedback } = mockApi({ bank })
      saveDrafts({ s1: 'steer it this way' })
      vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
        ;(a as unknown as Uint32Array)[0] = 0
        return a
      })
      const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
      await pastDelay()
      expect(result.current.tip).toBeNull()
      await act(async () => { arrive({ tips: [SIDE, STEER], contextual: true }) })
      await waitFor(() => expect(result.current.tip?.id).toBe(STEER.id), CHAIN_TIMEOUT)
      act(() => { result.current.onShown() })
      expect(feedback).toHaveBeenCalledWith(STEER.id, 'shown', 'context')
    })
  })

  it('does not show a dismissed tip again', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderHook(({ running, turnId }) => useThinkingTip(running, 's1', false, ENV, turnId), {
      initialProps: { running: true, turnId: 'g:1' }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { result.current.dismiss() })
    expect(feedback).toHaveBeenCalledWith(SIDE.id, 'dismiss')
    expect(result.current.tip).toBeNull()
    rerender({ running: false, turnId: 'g:1' })
    rerender({ running: true, turnId: 'g:2' })
    await pastDelay()
    expect(result.current.tip).toBeNull()
  })

  it('hides the tip, and picks no other, when the screen loses its control mid-turn', async () => {
    mockApi({ tips: [VOICE, SIDE] })
    // Draw 0: the first eligible tip, VOICE.
    vi.spyOn(crypto, 'getRandomValues').mockImplementation(<T extends ArrayBufferView | null>(a: T): T => {
      ;(a as unknown as Uint32Array)[0] = 0
      return a
    })
    const withMic: ReadonlySet<string> = new Set(['desktop', 'microphone'])
    const { result, rerender } = renderHook(({ env }) => useThinkingTip(true, 's1', false, env, TURN_ID), {
      initialProps: { env: withMic }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(VOICE.id), CHAIN_TIMEOUT)
    rerender({ env: ENV })
    await act(async () => {})
    expect(result.current.tip).toBeNull()
  })

  const renderTurns = (initial: { running: boolean; turnId: string }) =>
    renderHook(({ running, turnId }) => useThinkingTip(running, 's1', false, ENV, running ? turnId : null), {
      initialProps: initial, wrapper: wrapper(),
    })
  const shownCount = (feedback: ReturnType<typeof mockApi>['feedback']) =>
    feedback.mock.calls.filter(c => c[1] === 'shown').length

  it('gives a queued next turn of the same chat a fresh pick and a new shown event', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderTurns({ running: false, turnId: 'g:1' })
    await waitFor(() => expect(api.tipsStatus).toHaveBeenCalled(), CHAIN_TIMEOUT)
    // Let the read's reply land inside act: on the fake clock it waits for a timer.
    await advance(0)
    rerender({ running: true, turnId: 'g:1' })
    rerender({ running: true, turnId: 'g:2' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    // The queued send starts the next turn without the chat ever going idle.
    rerender({ running: true, turnId: 'g:3' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    expect(result.current.tip?.id).toBe(SIDE.id)
    expect(shownCount(feedback)).toBe(2)
  })

  it('picks once for a turn started elsewhere, then again for its queued next turn', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderTurns({ running: false, turnId: 'g:1' })
    await waitFor(() => expect(api.tipsStatus).toHaveBeenCalled(), CHAIN_TIMEOUT)
    await advance(0)
    // Another tab starts the chat: running and the new id arrive together.
    rerender({ running: true, turnId: 'g:2' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    rerender({ running: true, turnId: 'g:3' })
    await act(async () => {})
    act(() => { result.current.onShown() })
    expect(shownCount(feedback)).toBe(2)
  })

  it('treats the first id change as the next turn when it opens on a chat already running', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderTurns({ running: true, turnId: 'g:5' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    rerender({ running: true, turnId: 'g:6' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    expect(result.current.tip?.id).toBe(SIDE.id)
    expect(shownCount(feedback)).toBe(2)
  })

  it('names a shown report that failed beside the tip and sends it again on the next mount', async () => {
    const { feedback } = mockApi()
    feedback.mockRejectedValueOnce(new Error('gateway unreachable'))
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { result.current.onShown() })
    expect(result.current.dismissError).toBe('gateway unreachable')
    await act(async () => { result.current.onShown() })
    expect(shownCount(feedback)).toBe(2)
    expect(result.current.dismissError).toBeNull()
  })

  it('names a recorder chunk that failed to load, instead of silently dropping the Voice input tip', async () => {
    mockApi({ tips: [] })
    voice.fail = true
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.loadError).toBe('chunk failed'), CHAIN_TIMEOUT)
    expect(result.current.tip).toBeNull()
  })

  it('names a failed config read beside the tip', async () => {
    mockApi()
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('HTTP 500'))
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await waitFor(() => expect(result.current.loadError).toBe('HTTP 500'), CHAIN_TIMEOUT)
  })

  it('shows no tip when the dashboard language is not English', async () => {
    const { feedback } = mockApi()
    lang.resolved = 'zh-CN'
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await waitFor(() => expect(api.tipsStatus).toHaveBeenCalled(), CHAIN_TIMEOUT)
    await act(async () => {})
    expect(result.current.tip).toBeNull()
    expect(api.tipsExploratory).not.toHaveBeenCalled()
    expect(feedback).not.toHaveBeenCalled()
  })

  it('hides a dismissed tip even after a switch to another running chat before the reply', async () => {
    const { feedback } = mockApi()
    let resolve: (v: { ok: true }) => void = () => {}
    feedback.mockImplementation((_id, action) => action === 'dismiss'
      ? new Promise(r => { resolve = r })
      : Promise.resolve({ ok: true }))
    const { result, rerender } = renderHook(({ slot }) => useThinkingTip(true, slot, false, ENV, TURN_ID), {
      initialProps: { slot: 's1' }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.dismiss() })
    rerender({ slot: 's2' })
    // The only tip is picked again for the new chat's turn.
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { resolve({ ok: true }) })
    expect(result.current.tip).toBeNull()
  })

  it('keeps the tip and names the failure when the dismiss is not saved', async () => {
    const { feedback } = mockApi()
    feedback.mockRejectedValueOnce(new Error('gateway unreachable'))
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { result.current.dismiss() })
    expect(result.current.tip?.id).toBe(SIDE.id)
    expect(result.current.dismissError).toBe('gateway unreachable')
  })

  it('drops a failed dismiss notice when the turn ends', async () => {
    const { feedback } = mockApi()
    feedback.mockRejectedValueOnce(new Error('gateway unreachable'))
    const { result, rerender } = renderHook(({ running, turnId }) => useThinkingTip(running, 's1', false, ENV, turnId), {
      initialProps: { running: true, turnId: 'g:1' }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { result.current.dismiss() })
    expect(result.current.dismissError).toBe('gateway unreachable')
    rerender({ running: false, turnId: 'g:1' })
    rerender({ running: true, turnId: 'g:2' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    expect(result.current.dismissError).toBeNull()
  })

  it('names a failed load while the turn runs, but not a gateway without the route', async () => {
    mockApi()
    vi.mocked(api.tipsExploratory).mockRejectedValue(new Error('HTTP 503'))
    const failed = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await waitFor(() => expect(failed.result.current.loadError).toBe('HTTP 503'), CHAIN_TIMEOUT)
    expect(failed.result.current.tip).toBeNull()
    vi.mocked(api.tipsExploratory).mockRejectedValue(Object.assign(new Error('Not Found'), { status: 404 }))
    const old = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await waitFor(() => expect(api.tipsExploratory).toHaveBeenCalledTimes(2), CHAIN_TIMEOUT)
    await act(async () => {})
    expect(old.result.current.loadError).toBeNull()
  })

  it('drops a failed tip load once tips are switched off', async () => {
    mockApi()
    vi.mocked(api.tipsExploratory).mockRejectedValue(new Error('HTTP 503'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrap = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrap })
    await waitFor(() => expect(result.current.loadError).toBe('HTTP 503'), CHAIN_TIMEOUT)
    // What Settings writes when the user turns Feature Tips off.
    act(() => { qc.setQueryData(['tipsStatus'], { enabled_config: true, opted_out: true, cadence_hours: 6 }) })
    await waitFor(() => expect(result.current.loadError).toBeNull(), CHAIN_TIMEOUT)
  })

  it('shows nothing when tips are switched off', async () => {
    const { feedback } = mockApi({ optedOut: true })
    const fetchTips = vi.mocked(api.tipsExploratory)
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await act(async () => {})
    expect(result.current.tip).toBeNull()
    expect(fetchTips).not.toHaveBeenCalled()
    expect(feedback).not.toHaveBeenCalled()
  })

  it('shows nothing while blocked', async () => {
    mockApi()
    const { result } = renderHook(() => useThinkingTip(true, 's1', true, ENV, TURN_ID), { wrapper: wrapper() })
    await act(async () => {})
    expect(result.current.tip).toBeNull()
    expect(api.tipsExploratory).not.toHaveBeenCalled()
  })
})

describe('thinking tip timing', () => {
  // A plain fake clock: only the test moves it, so each step stops exactly
  // where it says, however slow the host is. The mocked reads settle on it
  // through zero-length steps, so the turn's delay starts at fake time 0.
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })
  const settled = async () => {
    for (let i = 0; i < 50 && !vi.mocked(api.tipsExploratory).mock.calls.length; i++) await advance(0)
    expect(api.tipsExploratory).toHaveBeenCalled()
    await advance(0)
  }

  it('shows nothing before the turn has run TIP_DELAY_MS, then the tip', async () => {
    mockApi()
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV, TURN_ID), { wrapper: wrapper() })
    await settled()
    await advance(TIP_DELAY_MS - 1)
    expect(result.current.tip).toBeNull()
    expect(tipSurfaceAvailable(TURN_ID)).toBe(true)
    await advance(1)
    expect(result.current.tip?.id).toBe(SIDE.id)
  })

  it('reports no shown event for a turn that ends before TIP_DELAY_MS', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderHook(({ running }) => useThinkingTip(running, 's1', false, ENV, TURN_ID), {
      initialProps: { running: true }, wrapper: wrapper(),
    })
    await settled()
    await advance(TIP_DELAY_MS - 1)
    rerender({ running: false })
    await advance(TIP_DELAY_MS)
    expect(result.current.tip).toBeNull()
    expect(feedback).not.toHaveBeenCalled()
  })

  it('starts TIP_DELAY_MS again for the next turn', async () => {
    mockApi()
    const { result, rerender } = renderHook(({ turnId }) => useThinkingTip(true, 's1', false, ENV, turnId), {
      initialProps: { turnId: 'g:1' }, wrapper: wrapper(),
    })
    await settled()
    await advance(TIP_DELAY_MS)
    expect(result.current.tip).not.toBeNull()
    rerender({ turnId: 'g:2' })
    await advance(TIP_DELAY_MS - 1)
    expect(result.current.tip).toBeNull()
    await advance(1)
    expect(result.current.tip?.id).toBe(SIDE.id)
  })
})

describe('ThinkingTipController', () => {
  fakeClock()

  it('hands the running turn\'s tip up, and none once the turn ends', async () => {
    mockApi()
    let value: ThinkingTipRowValue | null = null
    const onChange = (next: SetStateAction<ThinkingTipRowValue | null>) => { value = typeof next === 'function' ? next(value) : next }
    const Wrap = wrapper()
    const props = { slotKey: 's1', localKey: 's1', blocked: false, turnId: TURN_ID, projectDir: null, splitSend: true, onChange }
    const { rerender } = render(<Wrap><ThinkingTipController running {...props} /></Wrap>)
    await pastDelay()
    await waitFor(() => expect(value).not.toBeNull(), CHAIN_TIMEOUT)
    const drawn = render(<>{value!.row(<span>Thinking…</span>)}</>)
    expect(drawn.getByTestId('thinking-tip-text').textContent).toContain('Side question?')
    drawn.unmount()
    rerender(<Wrap><ThinkingTipController running={false} {...props} /></Wrap>)
    await waitFor(() => expect(value).toBeNull())
  })

  it('hands a load failure up while a running slot awaits turn identity', async () => {
    mockApi()
    vi.mocked(api.tipsExploratory).mockRejectedValue(new Error('HTTP 503'))
    let value: ThinkingTipRowValue | null = null
    const onChange = (next: SetStateAction<ThinkingTipRowValue | null>) => { value = typeof next === 'function' ? next(value) : next }
    const Wrap = wrapper()
    render(<Wrap><ThinkingTipController
      running
      slotKey="s1"
      localKey="s1"
      blocked={false}
      turnId={null}
      projectDir={null}
      splitSend
      onChange={onChange}
    /></Wrap>)
    await loaded()
    await waitFor(() => expect(value).not.toBeNull(), CHAIN_TIMEOUT)
    expect(value).toMatchObject({ slotKey: 's1', scope: null })
    const drawn = render(<>{value!.row(<span>Thinking…</span>)}</>)
    expect(drawn.getByTestId('thinking-tip-load-error')).toHaveTextContent('HTTP 503')
    expect(drawn.queryByTestId('thinking-tip')).toBeNull()
  })

  it('reclaims after A to B to A when B never draws a placement', async () => {
    mockApi()
    let value: ThinkingTipRowValue | null = null
    const onChange = (next: SetStateAction<ThinkingTipRowValue | null>) => { value = typeof next === 'function' ? next(value) : next }
    const Wrap = wrapper()
    const props = (slotKey: string) => ({
      slotKey, localKey: slotKey, blocked: false, turnId: `${slotKey}:${TURN_ID}`,
      projectDir: null, splitSend: true, onChange,
    })
    const { rerender } = render(<Wrap><ThinkingTipController running {...props('s1')} /></Wrap>)
    await pastDelay()
    await waitFor(() => expect(value).not.toBeNull(), CHAIN_TIMEOUT)
    const first = render(<>{value!.row(<span>Thinking…</span>)}</>)
    expect(first.getByTestId('thinking-tip')).not.toHaveClass('invisible')
    first.unmount()

    // B becomes eligible, but its placement never renders and therefore never
    // claims. Returning to A must still forget A's component-local win.
    rerender(<Wrap><ThinkingTipController running {...props('s2')} /></Wrap>)
    await pastDelay()
    await waitFor(() => expect(value).not.toBeNull(), CHAIN_TIMEOUT)
    rerender(<Wrap><ThinkingTipController running {...props('s1')} /></Wrap>)
    await pastDelay()
    await waitFor(() => expect(value).not.toBeNull(), CHAIN_TIMEOUT)

    const returned = render(<>{value!.row(<span>Thinking…</span>)}</>)
    expect(returned.getByTestId('thinking-tip')).toHaveClass('invisible')
    await waitFor(() => expect(value).toBeNull(), CHAIN_TIMEOUT)
  })

  it('the parent rejects an old row in the slot-change commit before controller effects', async () => {
    mockApi()
    const commits: Array<{ scope: string | null; tipVisible: boolean }> = []
    function Host({ slotKey, turnId }: { slotKey: string; turnId: string | null }) {
      const [value, setValue] = useState<ThinkingTipRowValue | null>(null)
      const scope = turnId
      const row = value?.slotKey === slotKey && value.scope === scope ? value.row : null
      useLayoutEffect(() => {
        commits.push({ scope, tipVisible: !!document.querySelector('[data-testid="thinking-tip"]:not(.invisible)') })
      }, [scope])
      return <>
        <ThinkingTipController
          running
          slotKey={slotKey}
          localKey={slotKey}
          blocked={false}
          turnId={turnId}
          projectDir={null}
          splitSend
          onChange={setValue}
        />
        <ChatFooter {...base} running thinkingTipRow={row} />
      </>
    }
    const Wrap = wrapper()
    const { rerender } = render(<Wrap><Host slotKey="s1" turnId={`s1:${TURN_ID}`} /></Wrap>)
    await pastDelay()
    await waitFor(() => expect(screen.getByTestId('thinking-tip')).not.toHaveClass('invisible'), CHAIN_TIMEOUT)

    commits.length = 0
    rerender(<Wrap><Host slotKey="s2" turnId={`s2:${TURN_ID}`} /></Wrap>)
    expect(commits).toContainEqual({ scope: `s2:${TURN_ID}`, tipVisible: false })
    expect(screen.queryByTestId('thinking-tip')).toBeNull()

    commits.length = 0
    rerender(<Wrap><Host slotKey="s2" turnId={null} /></Wrap>)
    expect(commits).toContainEqual({ scope: null, tipVisible: false })
    expect(screen.queryByTestId('thinking-tip')).toBeNull()
  })
})

describe('tip placements share one turn claim', () => {
  fakeClock()

  const composerTip: Tip = {
    id: 'composer-tip', feature: 'Test', title: 'Composer tip', body: 'Body', why: '', doc: '', cta_prompt: '',
  }
  function BothPlacements({ rawTurnId = TURN_ID }: { rawTurnId?: string | null }) {
    const turnId = useTipSurfaceScope({
      slotKey: 's1',
      rawTurnId,
      running: true,
      dashboardRunning: true,
      provisional: false,
    })
    const thinking = useThinkingTip(true, 's1', false, ENV, turnId)
    const composer = useTipTrigger(true, false, 's1', false, turnId)
    return <>
      {thinking.tip && <ThinkingTipRow
        statusRow={<span>Thinking…</span>}
        tip={thinking.tip}
        loadError={thinking.loadError}
        onShown={thinking.onShown}
        onDismiss={thinking.dismiss}
        dismissError={thinking.dismissError}
      />}
      {composer.tip && <TipCard tip={composer.tip} onDismiss={composer.dismiss} />}
    </>
  }
  const renderBoth = (rawTurnId: string | null = TURN_ID) => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <MemoryRouter>
        <QueryClientProvider client={qc}><BothPlacements rawTurnId={rawTurnId} /></QueryClientProvider>
      </MemoryRouter>,
    )
  }

  it('shows only thinking for an identity-less run after 3s and no composer after 10s or dismissal', async () => {
    const { next } = mockApi()
    next.mockResolvedValue({ tip: composerTip, glow: true })
    renderBoth(null)

    await pastDelay()
    await waitFor(() => expect(screen.getByTestId('thinking-tip')).not.toHaveClass('invisible'), CHAIN_TIMEOUT)
    await advance(7001)
    expect(screen.queryByTestId('tip-card')).toBeNull()
    expect(next).not.toHaveBeenCalled()

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Dismiss tip' })) })
    await waitFor(() => expect(screen.queryByTestId('thinking-tip')).toBeNull(), CHAIN_TIMEOUT)
    expect(screen.queryByTestId('tip-card')).toBeNull()
  })

  it('falls back to the composer when the phone thinking candidate cannot render', async () => {
    viewport.phone = true
    localStorage.clear()
    const restore = stubWidths(500, 360)
    try {
      const { next } = mockApi()
      next.mockResolvedValue({ tip: composerTip, glow: true })
      renderBoth()

      await pastDelay()
      const thinking = await screen.findByTestId('thinking-tip', {}, CHAIN_TIMEOUT)
      expect(thinking).toHaveClass('invisible')
      expect(thinking.dataset.fits).toBe('false')

      await advance(7001)
      await waitFor(() => expect(screen.getByTestId('tip-card')).toBeInTheDocument(), CHAIN_TIMEOUT)
      expect(screen.getByTestId('thinking-tip')).toHaveClass('invisible')
      expect(next).toHaveBeenCalledTimes(1)
    } finally {
      restore()
    }
  })

  it('keeps the Split View chord off the tip while Split View is off', async () => {
    const SPLIT: ExploratoryTip = { id: 'e01-split-view', body: '**Two chats?** Turn on **Split View**.', requires: [], shortcut: 'split-view' }
    for (const on of [false, true]) {
      mockApi({ tips: [SPLIT] })
      vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { session_grid: on } } as Awaited<ReturnType<typeof api.kirocrewConfig>>)
      let value: ThinkingTipRowValue | null = null
      const onChange = (next: SetStateAction<ThinkingTipRowValue | null>) => { value = typeof next === 'function' ? next(value) : next }
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      // Use a fresh concrete turn for each half so the first claim does not
      // consume the second half's surface.
      const props = { slotKey: 's1', localKey: 's1', blocked: false, turnId: `split:${Number(on)}`, projectDir: null, splitSend: true, onChange }
      const { unmount } = render(<QueryClientProvider client={qc}><ThinkingTipController running {...props} /></QueryClientProvider>)
      await pastDelay()
      await waitFor(() => expect(value).not.toBeNull(), CHAIN_TIMEOUT)
      // The config read can land after the tip: wait for it, let the controller
      // hand up the row that follows it, then draw that row once. The same
      // steps must draw the chord when Split View is on.
      await waitFor(() => expect(qc.getQueryState(['kirocrewConfig'])?.status).toBe('success'), CHAIN_TIMEOUT)
      await advance(0)
      const drawn = render(<>{value!.row(<span>Thinking…</span>)}</>)
      expect(!!drawn.queryByTestId('thinking-tip-shortcut')).toBe(on)
      drawn.unmount()
      unmount()
    }
  })
})

describe('useThinkingTipEnv', () => {
  it('offers the Steer / Queue tip only where the composer has the split send menu', () => {
    const run = (splitSend: boolean) => renderHook(
      () => useThinkingTipEnv({ projectDir: null, localSession: true, splitSend }), { wrapper: wrapper() },
    ).result.current
    expect(run(true).has('split_send')).toBe(true)
    // A crew worker's composer is steer-only.
    expect(run(false).has('split_send')).toBe(false)
  })

  it('offers the shell command tip only in a chat that runs on this machine', () => {
    const run = (localSession: boolean) => renderHook(
      () => useThinkingTipEnv({ projectDir: null, localSession, splitSend: true }), { wrapper: wrapper() },
    ).result.current
    expect(run(true).has('local_session')).toBe(true)
    expect(run(false).has('local_session')).toBe(false)
  })

  it('offers the Focus mode tip only where the shell offers focus mode', () => {
    const run = () => renderHook(
      () => useThinkingTipEnv({ projectDir: null, localSession: true, splitSend: true }), { wrapper: wrapper() },
    ).result.current
    expect(run().has('focus_mode')).toBe(true)
    // A touch screen at desktop width: still the desktop form, but no focus mode.
    pointer.touch = true
    const touch = run()
    expect(touch.has('desktop')).toBe(true)
    expect(touch.has('focus_mode')).toBe(false)
    const focusTip: ExploratoryTip = { id: 'e14-focus-mode', body: 'x', requires: ['focus_mode'] }
    expect(pickExploratoryTip([focusTip, SIDE], touch, new Set(), () => 0)).toBe(SIDE)
    pointer.touch = false
    viewport.phone = true
    expect(run().has('focus_mode')).toBe(false)
  })

  it('offers the stash tip only while its chord is drawn', () => {
    const run = () => renderHook(
      () => useThinkingTipEnv({ projectDir: null, localSession: true, splitSend: true }), { wrapper: wrapper() },
    ).result.current
    expect(run().has('stash_shortcut')).toBe(true)
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    expect(run().has('stash_shortcut')).toBe(false)
  })
})

/** Give every element the same layout widths for one test: the tip's natural
 *  width and the width of the line it sits on. */
function stubWidths(natural: number, line: number) {
  const offset = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
  const client = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth')
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get: () => natural })
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => line })
  return () => {
    if (offset) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', offset)
    else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    if (client) Object.defineProperty(HTMLElement.prototype, 'clientWidth', client)
    else delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientWidth
  }
}

describe('thinking tip on a phone', () => {
  it('takes its own full-width line under "Thinking…", on one line, with no divider', () => {
    viewport.phone = true
    const restore = stubWidths(280, 360)
    try {
      const onShown = vi.fn()
      render(<ChatFooter {...base} running thinkingTipRow={tipRow({ tip: SIDE, onShown })} />)
      const tip = screen.getByTestId('thinking-tip')
      expect(tip.dataset.fits).toBe('true')
      expect(tip.className).toContain('basis-full')
      expect(tip.querySelector('.w-px')).toBeNull()
      expect(screen.getByTestId('thinking-tip-text').className).toContain('whitespace-nowrap')
      expect(screen.getByRole('button', { name: 'Dismiss tip' })).toBeInTheDocument()
      expect(onShown).toHaveBeenCalledTimes(1)
    } finally {
      restore()
    }
  })

  it('shows nothing, and does not count it shown, when the tip would not fit on one line', () => {
    viewport.phone = true
    const restore = stubWidths(500, 360)
    try {
      const onShown = vi.fn()
      render(<ChatFooter {...base} running thinkingTipRow={tipRow({ tip: SIDE, onShown })} />)
      const tip = screen.getByTestId('thinking-tip')
      expect(tip.dataset.fits).toBe('false')
      expect(tip.firstElementChild?.className).toContain('invisible')
      expect(screen.queryByRole('button', { name: 'Dismiss tip' })).toBeNull()
      expect(onShown).not.toHaveBeenCalled()
      expect(claimTipSurface(TURN_ID)).toBe(true)
      expect(screen.getByText('Thinking…')).toBeInTheDocument()
    } finally {
      restore()
    }
  })

  it('keeps a losing candidate invisible before paint', () => {
    const onShown = vi.fn(() => false)
    render(
      <ThinkingTipRow
        statusRow={<span>Thinking…</span>}
        tip={SIDE}
        loadError={null}
        onShown={onShown}
        onDismiss={vi.fn()}
        dismissError={null}
      />,
    )
    expect(onShown).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('thinking-tip').className).toContain('invisible')
  })

  it('remeasures an overlong candidate and claims only after it fits', () => {
    viewport.phone = true
    let natural = 500
    let resize: () => void = () => {}
    const oldObserver = globalThis.ResizeObserver
    const offset = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    const client = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get: () => natural })
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 360 })
    globalThis.ResizeObserver = class {
      constructor(callback: ResizeObserverCallback) { resize = () => callback([], this) }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    try {
      const onShown = vi.fn(() => true)
      render(<ThinkingTip tip={SIDE} onShown={onShown} onDismiss={vi.fn()} />)
      expect(onShown).not.toHaveBeenCalled()
      expect(screen.getByTestId('thinking-tip').className).toContain('invisible')

      natural = 280
      act(() => { resize() })
      expect(onShown).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('thinking-tip').className).not.toContain('invisible')
    } finally {
      globalThis.ResizeObserver = oldObserver
      if (offset) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', offset)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
      if (client) Object.defineProperty(HTMLElement.prototype, 'clientWidth', client)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientWidth
    }
  })

  it('offers the tips a phone can use and leaves out the desktop-only ones', () => {
    viewport.phone = true
    const env = renderHook(
      () => useThinkingTipEnv({ projectDir: null, localSession: true, splitSend: true }), { wrapper: wrapper() },
    ).result.current
    expect(env.has('desktop')).toBe(false)
    expect(env.has('split_send')).toBe(true)
    const desktopOnly: ExploratoryTip = { id: 'e01-split-view', body: 'x', requires: ['desktop'] }
    expect(pickExploratoryTip([desktopOnly, SIDE], env, new Set(), () => 0)).toBe(SIDE)
  })
})
