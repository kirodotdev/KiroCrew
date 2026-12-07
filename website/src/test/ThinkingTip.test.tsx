import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { StrictMode, useMemo, type ReactNode, type SetStateAction } from 'react'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import '../i18n/all'
import ChatFooter from '../pages/chat/ChatFooter'
import { pickExploratoryTip, ThinkingTipController, TIP_DELAY_MS, uniformIndex, useThinkingTip, useThinkingTipEnv, type ExploratoryTip, type ThinkingTipRowFn } from '../pages/chat/ThinkingTip'
import { ThinkingTipRow, tipRuns } from '../pages/chat/ThinkingTipView'
import { __resetTipSurfaceArbitrationForTest, tipServerTurnIdentityKey, tipServerTurnKeyForSlot, tipTurnOpenerKey, useTipSurfaceArbitration, type TipSurfaceArbitration } from '../pages/chat/tipSurfaceArbitration'
import { api } from '../api/client'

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
  <ThinkingTipRow statusRow={statusRow} tip={tip} loadError={loadError} onShown={onShown} onDismiss={onDismiss} dismissError={null} />
)

afterEach(() => {
  vi.restoreAllMocks()
  __resetTipSurfaceArbitrationForTest()
  viewport.phone = false
  pointer.touch = false
  lang.resolved = 'en'
  voice.fail = false
})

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

function mockApi(opts: { optedOut?: boolean; tips?: ExploratoryTip[] } = {}) {
  const feedback = vi.spyOn(api, 'tipsFeedback').mockResolvedValue({ ok: true })
  vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true, opted_out: !!opts.optedOut, cadence_hours: 6 })
  vi.spyOn(api, 'tipsExploratory').mockResolvedValue({ tips: opts.tips ?? [SIDE] })
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: {} } as Awaited<ReturnType<typeof api.kirocrewConfig>>)
  const next = vi.spyOn(api, 'tipsNext')
  return { feedback, next }
}

function wrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

const ENV: ReadonlySet<string> = new Set(['desktop'])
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
const StrictModeWrapper = ({ children }: { children: ReactNode }) => (
  <StrictMode>{children}</StrictMode>
)

describe('useTipSurfaceArbitration', () => {
  const serverTurn = (turn: number, turnGen = 'gateway-a', incarnation = 'slot-a') =>
    tipServerTurnIdentityKey(turnGen, turn, incarnation)!
  const pendingTurn = (turn: number, turnGen = 'gateway-a', incarnation = 'slot-a') =>
    tipServerTurnKeyForSlot({
      turn_lineage_pending: true,
      turn_lineage_pending_gen: turnGen,
      turn_lineage_pending_turn: turn,
      incarnation,
    })!

  it('uses the lineage-stable slots field and does not fall back to a raw retry counter', () => {
    const first = tipServerTurnKeyForSlot({
      turn_gen: 'gateway-a',
      turn_lineage: 6,
      incarnation: 'slot-a',
    })
    const recovered = tipServerTurnKeyForSlot({
      turn_gen: 'gateway-a',
      turn_lineage: 6,
      incarnation: 'slot-a',
    })
    expect(recovered).toBe(first)
    expect(tipServerTurnKeyForSlot({
      turn_gen: 'gateway-a',
      incarnation: 'slot-a',
    })).toBeNull()
    expect(tipServerTurnKeyForSlot({
      turn_lineage_pending: true,
    })).not.toBeNull()
    expect(pendingTurn(7)).not.toBe(
      tipServerTurnKeyForSlot({ turn_lineage_pending: true }),
    )
  })

  it('derives opener identity from drained queue id, send id, client id, server id, timestamp, then index', () => {
    const opener = (meta: Record<string, unknown>, ts?: string) => ({
      role: 'user',
      content: 'hello',
      cls: 'msg msg-u',
      ts,
      meta,
    })
    expect(tipTurnOpenerKey(opener({ sendId: 'send-a', clientTs: 'client-a', mid: 'mid-a' }, 'ts-a'), 1))
      .toBe(tipTurnOpenerKey(opener({ sendId: 'send-a', clientTs: 'client-b', mid: 'mid-b' }, 'ts-b'), 2))
    expect(tipTurnOpenerKey(opener({ drainedQueueId: 'queue-a', sendId: 'send-a', clientTs: 'client-a', mid: 'mid-a' }, 'ts-a'), 1))
      .toBe(tipTurnOpenerKey(opener({ drainedQueueId: 'queue-a', sendId: 'send-b', clientTs: 'client-b', mid: 'mid-b' }, 'ts-b'), 2))
    expect(tipTurnOpenerKey(opener({ clientTs: 'client-a', mid: 'mid-a' }, 'ts-a'), 1))
      .toBe(tipTurnOpenerKey(opener({ clientTs: 'client-a', mid: 'mid-b' }, 'ts-b'), 2))
    expect(tipTurnOpenerKey(opener({ mid: 'mid-a' }, 'ts-a'), 1))
      .toBe(tipTurnOpenerKey(opener({ mid: 'mid-a' }, 'ts-b'), 2))
    expect(tipTurnOpenerKey(opener({}, 'ts-a'), 1))
      .toBe(tipTurnOpenerKey(opener({}, 'ts-a'), 2))
    expect(tipTurnOpenerKey(opener({}), 1))
      .not.toBe(tipTurnOpenerKey(opener({}), 2))
  })

  it('uses the concrete turn opener and resets once when the next opener becomes live', () => {
    const exploratory = {}
    const curated = {}
    const { result, rerender } = renderHook(
      ({ running, turnKey }) => useTipSurfaceArbitration(running, 's1', turnKey),
      { initialProps: { running: false, turnKey: 'user-old' } },
    )
    expect(result.current.scopeKey).toBeNull()

    // A remote opener can arrive one render before the running flag.
    rerender({ running: false, turnKey: 'user-a' })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, turnKey: 'user-a' })
    const firstScope = result.current.scopeKey
    expect(firstScope).not.toBeNull()
    expect(result.current.claim(firstScope!, 'exploratory', exploratory)).toBe(true)
    // The same mounted placement may re-check its own claim.
    expect(result.current.claim(firstScope!, 'exploratory', exploratory)).toBe(true)
    expect(result.current.consume(firstScope!, 'exploratory', exploratory)).toBe(true)
    expect(result.current.claim(firstScope!, 'exploratory', exploratory)).toBe(false)
    // A remounted instance of even the winning placement cannot consume it twice.
    expect(result.current.claim(firstScope!, 'exploratory', {})).toBe(false)
    // Dismissal does not call a release: the other placement still loses.
    expect(result.current.claim(firstScope!, 'curated', curated)).toBe(false)

    // Unrelated store churn cannot reopen arbitration.
    rerender({ running: true, turnKey: 'user-a' })
    expect(result.current.scopeKey).toBe(firstScope)

    // Queue promotion writes a new concrete opener.
    rerender({ running: true, turnKey: 'user-b' })
    const queuedScope = result.current.scopeKey
    expect(queuedScope).not.toBe(firstScope)
    expect(result.current.claim(firstScope!, 'exploratory', exploratory)).toBe(false)
    expect(result.current.claim(queuedScope!, 'curated', curated)).toBe(true)
  })

  it('opens once when an opener precedes its authoritative server advance', () => {
    const claimant = {}
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(1),
        },
      },
    )

    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(1) })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2) })
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    expect(result.current.claim(scope!, 'exploratory', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'exploratory', claimant)).toBe(true)

    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2) })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'curated', {})).toBe(false)
  })

  it('uses a changed server turn when a responsive queued run reuses its opener', () => {
    const first = {}
    const second = {}
    const { result, rerender } = renderHook(
      ({ running, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', 'user-a', true, serverTurnKey),
      {
        initialProps: {
          running: false,
          serverTurnKey: serverTurn(1),
        },
      },
    )
    rerender({ running: true, serverTurnKey: serverTurn(2) })
    const firstScope = result.current.scopeKey
    expect(firstScope).not.toBeNull()
    expect(result.current.claim(firstScope!, 'exploratory', first)).toBe(true)
    expect(result.current.consume(firstScope!, 'exploratory', first)).toBe(true)

    // Responsive queue handoff can remain continuously running and retain the
    // row stamped queuedEntryId, so only the authoritative server turn moves.
    rerender({ running: true, serverTurnKey: serverTurn(3) })
    const secondScope = result.current.scopeKey
    expect(secondScope).not.toBe(firstScope)
    expect(result.current.claim(secondScope!, 'curated', second)).toBe(true)
  })

  it('uses a changed server turn to open a regenerated run with the same request row', () => {
    const { result, rerender } = renderHook(
      ({ running, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', 'user-a', true, serverTurnKey),
      {
        initialProps: {
          running: false,
          serverTurnKey: serverTurn(1),
        },
      },
    )
    expect(result.current.scopeKey).toBeNull()

    // Regenerate starts no new opener row. The stale identity alone remains
    // suppressed until task assignment publishes the successor generation.
    rerender({ running: true, serverTurnKey: serverTurn(1) })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, serverTurnKey: serverTurn(2) })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('invalidates an unconsumed server-first scope when a later opener is ambiguous', () => {
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(1),
        },
      },
    )

    rerender({ running: true, turnKey: 'user-a', serverTurnKey: serverTurn(2) })
    const priorScope = result.current.scopeKey
    expect(priorScope).not.toBeNull()
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2) })
    expect(result.current.scopeKey).toBeNull()

    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(3) })
    const nextScope = result.current.scopeKey
    expect(nextScope).not.toBeNull()
    expect(nextScope).not.toBe(priorScope)
  })

  it('keeps a consumed server-first latch until the next authoritative advance', () => {
    const first = {}
    const second = {}
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(1),
        },
      },
    )

    rerender({ running: true, turnKey: 'user-a', serverTurnKey: serverTurn(2) })
    const priorScope = result.current.scopeKey
    expect(result.current.claim(priorScope!, 'exploratory', first)).toBe(true)
    expect(result.current.consume(priorScope!, 'exploratory', first)).toBe(true)

    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2) })
    expect(result.current.scopeKey).toBe(priorScope)
    expect(result.current.claim(priorScope!, 'curated', second)).toBe(false)

    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(3) })
    const nextScope = result.current.scopeKey
    expect(nextScope).not.toBe(priorScope)
    expect(result.current.claim(nextScope!, 'curated', second)).toBe(true)
  })

  it('ignores a regressive slots snapshot instead of reopening the running turn', () => {
    const claimant = {}
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(1),
        },
      },
    )
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2) })
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    expect(result.current.claim(scope!, 'curated', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'curated', claimant)).toBe(true)

    // A delayed HTTP fetch may land after the live row and briefly restore the
    // predecessor. Neither the stale row nor the live correction opens again.
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(1) })
    expect(result.current.scopeKey).toBe(scope)
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2) })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'exploratory', {})).toBe(false)
  })

  it('opens only the latest scope when the authoritative lineage skips ahead', () => {
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(1),
        },
      },
    )
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(1) })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(3) })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('does not treat an unseen foreign gateway snapshot as a forward boundary', () => {
    const claimant = {}
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(1, 'gateway-b'),
        },
      },
    )
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2, 'gateway-b') })
    const scope = result.current.scopeKey
    expect(result.current.claim(scope!, 'exploratory', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'exploratory', claimant)).toBe(true)

    // This process generation was never observed locally, so an opaque token
    // cannot prove whether it is old or new. It must not reset the latch.
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(7, 'gateway-a') })
    expect(result.current.scopeKey).toBe(scope)
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2, 'gateway-b') })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'curated', {})).toBe(false)
  })

  it('rebases a gateway generation only after idle and opens on its successor', () => {
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(7, 'gateway-a'),
        },
      },
    )
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(8, 'gateway-a') })
    const beforeRestart = result.current.scopeKey
    expect(beforeRestart).not.toBeNull()

    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(1, 'gateway-b') })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: false, turnKey: 'user-b', serverTurnKey: serverTurn(1, 'gateway-b') })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(1, 'gateway-b') })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2, 'gateway-b') })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('rebases a gateway generation observed while already idle before its first turn', () => {
    const { result, rerender } = renderHook(
      ({ running, turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          serverTurnKey: serverTurn(7, 'gateway-a'),
        },
      },
    )

    // The websocket reconnect does not reload or reactivate an already-idle
    // slot, so the new process generation must rebase this settled baseline.
    rerender({ running: false, turnKey: 'user-a', serverTurnKey: serverTurn(1, 'gateway-b') })
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: pendingTurn(2, 'gateway-b') })
    expect(result.current.scopeKey).toBeNull()

    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2, 'gateway-b') })
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    rerender({ running: true, turnKey: 'user-b', serverTurnKey: serverTurn(2, 'gateway-b') })
    expect(result.current.scopeKey).toBe(scope)
  })

  it('establishes a cold running server identity as a baseline without showing', () => {
    const { result, rerender } = renderHook(
      ({ serverTurnKey }) =>
        useTipSurfaceArbitration(true, 's1', 'user-a', true, serverTurnKey),
      { initialProps: { serverTurnKey: serverTurn(1) } },
    )
    expect(result.current.scopeKey).toBeNull()
    rerender({ serverTurnKey: serverTurn(2) })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('opens a cold reservation on its sole admitted identity', () => {
    const pending = pendingTurn(4)
    const { result, rerender } = renderHook(
      ({ turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(true, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          turnKey: 'user-old',
          serverTurnKey: pending,
        },
      },
    )
    expect(result.current.scopeKey).toBeNull()

    // The SDK appends the request row before the model turn is admitted.
    rerender({ turnKey: 'user-new', serverTurnKey: pending })
    expect(result.current.scopeKey).toBeNull()

    // The ordered reservation names the inclusive admission boundary, so the
    // first matching lineage is enough; no artificial successor is required.
    rerender({ turnKey: 'user-new', serverTurnKey: serverTurn(4) })
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    rerender({ turnKey: 'user-new', serverTurnKey: serverTurn(4) })
    expect(result.current.scopeKey).toBe(scope)
  })

  it('keeps an ordered boundary through stale same-generation snapshots', () => {
    const { result, rerender } = renderHook(
      ({ serverTurnKey }) =>
        useTipSurfaceArbitration(true, 's1', 'user-new', true, serverTurnKey),
      { initialProps: { serverTurnKey: pendingTurn(4) } },
    )

    rerender({ serverTurnKey: serverTurn(3) })
    expect(result.current.scopeKey).toBeNull()
    rerender({ serverTurnKey: serverTurn(4) })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('keeps an ordered boundary through a foreign stale snapshot', () => {
    const { result, rerender } = renderHook(
      ({ serverTurnKey }) =>
        useTipSurfaceArbitration(true, 's1', 'user-new', true, serverTurnKey),
      { initialProps: { serverTurnKey: pendingTurn(4, 'gateway-b') } },
    )

    rerender({ serverTurnKey: serverTurn(3, 'gateway-a') })
    expect(result.current.scopeKey).toBeNull()
    rerender({ serverTurnKey: serverTurn(4, 'gateway-b') })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('does not open an ordered raw retry whose visible lineage stays below its floor', () => {
    const { result, rerender } = renderHook(
      ({ running, serverTurnKey }) =>
        useTipSurfaceArbitration(running, 's1', 'user-a', true, serverTurnKey),
      {
        initialProps: {
          running: false,
          serverTurnKey: serverTurn(4),
        },
      },
    )

    rerender({ running: true, serverTurnKey: pendingTurn(5) })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, serverTurnKey: serverTurn(4) })
    expect(result.current.scopeKey).toBeNull()
  })

  it('opens when admission arrives before its concrete opener', () => {
    const { result, rerender } = renderHook(
      ({ turnKey, serverTurnKey }) =>
        useTipSurfaceArbitration(true, 's1', turnKey, true, serverTurnKey),
      {
        initialProps: {
          turnKey: null as string | null,
          serverTurnKey: pendingTurn(4),
        },
      },
    )

    rerender({ turnKey: null, serverTurnKey: serverTurn(4) })
    expect(result.current.scopeKey).toBeNull()
    rerender({ turnKey: 'user-new', serverTurnKey: serverTurn(4) })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('does not reset a consumed legacy winner when ordered identity appears', () => {
    const claimant = {}
    const { result, rerender } = renderHook(
      ({ serverTurnKey }) =>
        useTipSurfaceArbitration(true, 's1', 'user-a', true, serverTurnKey),
      { initialProps: { serverTurnKey: null as string | null } },
    )
    const scope = result.current.scopeKey
    expect(result.current.claim(scope!, 'exploratory', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'exploratory', claimant)).toBe(true)

    rerender({
      serverTurnKey: tipServerTurnKeyForSlot({ turn_lineage_pending: true }),
    })
    expect(result.current.scopeKey).toBe(scope)
    rerender({ serverTurnKey: pendingTurn(2) })
    expect(result.current.scopeKey).toBe(scope)
    rerender({ serverTurnKey: serverTurn(2) })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'curated', {})).toBe(false)

    rerender({ serverTurnKey: serverTurn(3) })
    expect(result.current.scopeKey).not.toBe(scope)
  })

  it('adopts the first server identity without resetting a legacy opener scope', () => {
    const { result, rerender } = renderHook(
      ({ serverTurnKey }) =>
        useTipSurfaceArbitration(true, 's1', 'user-a', true, serverTurnKey),
      { initialProps: { serverTurnKey: null as string | null } },
    )
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    rerender({ serverTurnKey: serverTurn(1) })
    expect(result.current.scopeKey).toBe(scope)
  })

  it('keeps the winner across a remount and clears it after an observed idle boundary', () => {
    const firstClaimant = {}
    const first = renderHook(() =>
      useTipSurfaceArbitration(true, 's1', 'user-a'),
    { wrapper: StrictModeWrapper })
    const scope = first.result.current.scopeKey
    expect(scope).not.toBeNull()
    expect(first.result.current.claim(scope!, 'exploratory', firstClaimant)).toBe(true)
    first.unmount()

    const second = renderHook(
      ({ running, turnKey }) => useTipSurfaceArbitration(running, 's1', turnKey),
      {
        initialProps: { running: true, turnKey: 'user-a' },
        wrapper: StrictModeWrapper,
      },
    )
    expect(second.result.current.scopeKey).toBe(scope)
    expect(second.result.current.claim(scope!, 'exploratory', {})).toBe(false)
    expect(second.result.current.claim(scope!, 'curated', {})).toBe(false)

    second.rerender({ running: false, turnKey: 'user-a' })
    expect(second.result.current.scopeKey).toBeNull()
    // The next run can be reported before its opener row. Do not reopen the
    // completed turn's scope from that stale key.
    second.rerender({ running: true, turnKey: 'user-a' })
    expect(second.result.current.scopeKey).toBeNull()

    second.rerender({ running: true, turnKey: 'user-b' })
    const nextScope = second.result.current.scopeKey
    expect(nextScope).not.toBe(scope)
    expect(second.result.current.claim(nextScope!, 'curated', {})).toBe(true)
  })

  it('waits for the selected slot identity before creating its first scope', () => {
    const { result, rerender } = renderHook(
      ({ turnKey, identityReady }) =>
        useTipSurfaceArbitration(true, 's1', turnKey, identityReady),
      {
        initialProps: {
          turnKey: 'cached-user',
          identityReady: false,
        },
        wrapper: StrictModeWrapper,
      },
    )
    expect(result.current.scopeKey).toBeNull()

    rerender({ turnKey: 'current-user', identityReady: true })
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    const exploratory = {}
    expect(result.current.claim(scope!, 'exploratory', exploratory)).toBe(true)

    // Settling the selected slot again with the same identity is idempotent.
    rerender({ turnKey: 'current-user', identityReady: true })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'curated', {})).toBe(false)
  })

  it('re-baselines a fresh authoritative idle activation before the next run', () => {
    const { result, rerender } = renderHook(
      ({ running, turnKey, identityReady }) =>
        useTipSurfaceArbitration(running, 's1', turnKey, identityReady),
      {
        initialProps: {
          running: false,
          turnKey: 'user-a',
          identityReady: true,
        },
      },
    )
    expect(result.current.scopeKey).toBeNull()

    // Leave and reload the same slot. Its authoritative idle transcript has
    // legitimately rewound to another visible opener.
    rerender({ running: false, turnKey: 'user-a', identityReady: false })
    rerender({ running: false, turnKey: 'user-old', identityReady: true })
    expect(result.current.scopeKey).toBeNull()

    // Running can land before the next opener; the reloaded idle opener must
    // remain only a baseline, not become a bogus scope.
    rerender({ running: true, turnKey: 'user-old', identityReady: true })
    expect(result.current.scopeKey).toBeNull()
    rerender({ running: true, turnKey: 'user-b', identityReady: true })
    expect(result.current.scopeKey).not.toBeNull()
  })

  it('keeps a consumed registry scope consumed across temporary identity loading', () => {
    const claimant = {}
    const { result, rerender } = renderHook(
      ({ identityReady }) =>
        useTipSurfaceArbitration(true, 's1', 'user-a', identityReady),
      { initialProps: { identityReady: true } },
    )
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    expect(result.current.claim(scope!, 'curated', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'curated', claimant)).toBe(true)

    rerender({ identityReady: false })
    expect(result.current.scopeKey).toBeNull()
    rerender({ identityReady: true })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'curated', claimant)).toBe(false)
  })

  it('keeps a consumed scope through A to B to A hydration of the same sent opener', () => {
    const liveOpener = {
      role: 'user',
      content: 'hello',
      cls: 'msg msg-u',
      ts: 'client-time',
      meta: { sendId: 'send-a', clientTs: 'client-time', optimistic: true },
    }
    const hydratedOpener = {
      role: 'user',
      content: 'hello',
      cls: 'msg msg-u',
      ts: 'server-time',
      meta: { sendId: 'send-a', mid: 'server-mid-a' },
    }
    const liveKey = tipTurnOpenerKey(liveOpener, 0)
    const hydratedKey = tipTurnOpenerKey(hydratedOpener, 7)
    expect(hydratedKey).toBe(liveKey)

    const claimant = {}
    const { result, rerender } = renderHook(
      ({ slotKey, turnKey, identityReady }) =>
        useTipSurfaceArbitration(true, slotKey, turnKey, identityReady),
      {
        initialProps: {
          slotKey: 's1',
          turnKey: liveKey,
          identityReady: true,
        },
      },
    )
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    expect(result.current.claim(scope!, 'exploratory', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'exploratory', claimant)).toBe(true)

    rerender({ slotKey: 's2', turnKey: 'other-turn', identityReady: true })
    expect(result.current.scopeKey).not.toBe(scope)
    // The cached render while switching back is not authoritative.
    rerender({ slotKey: 's1', turnKey: liveKey, identityReady: false })
    expect(result.current.scopeKey).toBeNull()
    // The authoritative A reload has a server timestamp and mid but is still
    // the send that opened this turn.
    rerender({ slotKey: 's1', turnKey: hydratedKey, identityReady: true })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'curated', {})).toBe(false)
  })

  it('keeps a consumed scope when a queued opener is promoted then hydrated', () => {
    const promotedOpener = {
      role: 'user',
      content: 'run next',
      cls: 'msg msg-u',
      ts: 'queue-time',
      meta: { sendId: 'send-queued', queueId: 'queue-a' },
    }
    const hydratedOpener = {
      role: 'user',
      content: 'run next',
      cls: 'msg msg-u',
      ts: 'server-time',
      meta: { sendId: 'send-queued', mid: 'server-mid-queued' },
    }
    const promotedKey = tipTurnOpenerKey(promotedOpener, 3)
    const hydratedKey = tipTurnOpenerKey(hydratedOpener, 9)
    expect(hydratedKey).toBe(promotedKey)

    const claimant = {}
    const { result, rerender } = renderHook(
      ({ turnKey }) => useTipSurfaceArbitration(true, 's1', turnKey),
      { initialProps: { turnKey: promotedKey } },
    )
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    expect(result.current.claim(scope!, 'curated', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'curated', claimant)).toBe(true)

    rerender({ turnKey: hydratedKey })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'exploratory', {})).toBe(false)
  })

  it('keeps a no-sendId queue-pop scope consumed when its persisted row hydrates', () => {
    const promotedOpener = {
      role: 'user',
      content: 'message from a peer',
      cls: 'msg msg-u',
      ts: 'queue-time',
      meta: { drainedQueueId: 'peer-queue-a', relay: { kind: 'crew' } },
    }
    const hydratedOpener = {
      role: 'user',
      content: 'message from a peer',
      cls: 'msg msg-u',
      ts: 'server-time',
      meta: { drainedQueueId: 'peer-queue-a', mid: 'server-mid-peer' },
    }
    const promotedKey = tipTurnOpenerKey(promotedOpener, 3)
    const hydratedKey = tipTurnOpenerKey(hydratedOpener, 9)
    expect(hydratedKey).toBe(promotedKey)

    const claimant = {}
    const { result, rerender } = renderHook(
      ({ slotKey, turnKey, identityReady }) =>
        useTipSurfaceArbitration(true, slotKey, turnKey, identityReady),
      {
        initialProps: {
          slotKey: 's1',
          turnKey: promotedKey,
          identityReady: true,
        },
      },
    )
    const scope = result.current.scopeKey
    expect(scope).not.toBeNull()
    expect(result.current.claim(scope!, 'exploratory', claimant)).toBe(true)
    expect(result.current.consume(scope!, 'exploratory', claimant)).toBe(true)

    rerender({ slotKey: 's2', turnKey: 'other-turn', identityReady: true })
    expect(result.current.scopeKey).not.toBe(scope)
    rerender({ slotKey: 's1', turnKey: promotedKey, identityReady: false })
    expect(result.current.scopeKey).toBeNull()
    rerender({ slotKey: 's1', turnKey: hydratedKey, identityReady: true })
    expect(result.current.scopeKey).toBe(scope)
    expect(result.current.claim(scope!, 'curated', {})).toBe(false)
  })

  it('suppresses both placements when no concrete turn opener is observable', () => {
    const { result, rerender } = renderHook(
      ({ turnKey }) => useTipSurfaceArbitration(true, 's1', turnKey),
      { initialProps: { turnKey: null as string | null } },
    )
    expect(result.current.scopeKey).toBeNull()

    rerender({ turnKey: 'user-a' })
    expect(result.current.scopeKey).not.toBeNull()
  })
})

describe('useThinkingTip', () => {
  fakeClock()

  it('picks one tip per turn, reports it shown once, and drops it at turn end', async () => {
    const { feedback, next } = mockApi()
    const { result, rerender } = renderHook(({ running }) => useThinkingTip(running, 's1', false, ENV), {
      initialProps: { running: true }, wrapper: wrapper(),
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

  it('claims only when shown and drops the candidate when the composer already won', async () => {
    const { feedback } = mockApi()
    const arbitration: TipSurfaceArbitration = {
      scopeKey: 's1#1',
      claim: vi.fn((_scope, owner) => owner === 'curated'),
      consume: vi.fn(() => true),
    }
    const { result } = renderHook(
      () => useThinkingTip(true, 's1', false, ENV, null, arbitration),
      { wrapper: wrapper() },
    )
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    expect(arbitration.claim).not.toHaveBeenCalled()
    expect(arbitration.consume).not.toHaveBeenCalled()
    act(() => { result.current.onShown() })
    expect(arbitration.claim).toHaveBeenCalledWith('s1#1', 'exploratory', expect.any(Object))
    expect(arbitration.consume).not.toHaveBeenCalled()
    expect(result.current.tip).toBeNull()
    expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(0)
  })

  it('claims and consumes a visible exploratory placement exactly once', async () => {
    const { feedback } = mockApi()
    const claim = vi.fn(() => true)
    const consume = vi.fn(() => true)
    const { result } = renderHook(
      () => useThinkingTip(
        true,
        's1',
        false,
        ENV,
        null,
        { scopeKey: 's1#1', claim, consume },
      ),
      { wrapper: wrapper() },
    )

    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    expect(claim).not.toHaveBeenCalled()
    act(() => { result.current.onShown(); result.current.onShown() })
    expect(claim).toHaveBeenCalledTimes(1)
    expect(consume).toHaveBeenCalledTimes(1)
    expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(1)
  })

  it('does not show or report the winning exploratory tip again after a remount', async () => {
    const { feedback } = mockApi()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const SharedWrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    )
    const claimAttempts = vi.fn()
    const useSubject = () => {
      const arbitration = useTipSurfaceArbitration(true, 's1', 'user-a')
      const observed = useMemo<TipSurfaceArbitration>(() => ({
        scopeKey: arbitration.scopeKey,
        claim: (...args) => {
          claimAttempts(...args)
          return arbitration.claim(...args)
        },
        consume: arbitration.consume,
      }), [arbitration])
      return useThinkingTip(true, 's1', false, ENV, null, observed)
    }

    const first = renderHook(useSubject, { wrapper: SharedWrapper })
    await pastDelay()
    await waitFor(() => expect(first.result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { first.result.current.onShown() })
    expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(1)
    const firstClaimCount = claimAttempts.mock.calls.length
    first.unmount()

    const second = renderHook(useSubject, { wrapper: SharedWrapper })
    await pastDelay()
    await waitFor(() => expect(second.result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { second.result.current.onShown() })
    expect(claimAttempts.mock.calls.length).toBeGreaterThan(firstClaimCount)
    expect(second.result.current.tip).toBeNull()
    expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(1)
  })

  it('does not consume the same slot scope again after switching A to B to A', async () => {
    const { feedback } = mockApi()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const SharedWrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    )
    const claimAttempts = vi.fn()
    const { result, rerender } = renderHook(
      ({ slotKey, turnKey }) => {
        const arbitration = useTipSurfaceArbitration(true, slotKey, turnKey)
        const observed = useMemo<TipSurfaceArbitration>(() => ({
          scopeKey: arbitration.scopeKey,
          claim: (...args) => {
            claimAttempts(slotKey, ...args)
            return arbitration.claim(...args)
          },
          consume: arbitration.consume,
        }), [arbitration, slotKey])
        return useThinkingTip(true, slotKey, false, ENV, null, observed)
      },
      {
        initialProps: { slotKey: 'slot-a', turnKey: 'user-a' },
        wrapper: SharedWrapper,
      },
    )

    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })

    rerender({ slotKey: 'slot-b', turnKey: 'user-b' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(2)

    rerender({ slotKey: 'slot-a', turnKey: 'user-a' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    expect(claimAttempts.mock.calls.filter(c => c[0] === 'slot-a')).toHaveLength(2)
    expect(result.current.tip).toBeNull()
    expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(2)
  })

  it('does not claim cached data while exploratory tips are blocked', () => {
    mockApi()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    qc.setQueryData(['tipsStatus'], { enabled_config: true, opted_out: false, cadence_hours: 6 })
    qc.setQueryData(['tips-exploratory'], { tips: [SIDE] })
    const claim = vi.fn(() => true)
    const { result } = renderHook(
      () => useThinkingTip(
        true,
        's1',
        true,
        ENV,
        null,
        { scopeKey: 's1#1', claim, consume: vi.fn(() => true) },
      ),
      {
        wrapper: ({ children }: { children: ReactNode }) => (
          <QueryClientProvider client={qc}>{children}</QueryClientProvider>
        ),
      },
    )

    expect(claim).not.toHaveBeenCalled()
    expect(result.current.tip).toBeNull()
  })

  it('drops the old pick when the shared arbitration scope advances', async () => {
    mockApi()
    const claim = vi.fn((scope: string, owner: string) => scope === 's1#1' && owner === 'exploratory')
    const consume = vi.fn(() => true)
    const { result, rerender } = renderHook(
      ({ scopeKey }) => useThinkingTip(
        true,
        's1',
        false,
        ENV,
        null,
        { scopeKey, claim, consume } as TipSurfaceArbitration,
      ),
      { initialProps: { scopeKey: 's1#1' }, wrapper: wrapper() },
    )
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)

    rerender({ scopeKey: 's1#2' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    expect(claim).toHaveBeenCalledWith('s1#2', 'exploratory', expect.any(Object))
    expect(result.current.tip).toBeNull()
  })

  it('does not show a dismissed tip again', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderHook(({ running }) => useThinkingTip(running, 's1', false, ENV), {
      initialProps: { running: true }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { result.current.dismiss() })
    expect(feedback).toHaveBeenCalledWith(SIDE.id, 'dismiss')
    expect(result.current.tip).toBeNull()
    rerender({ running: false })
    rerender({ running: true })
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
    const { result, rerender } = renderHook(({ env }) => useThinkingTip(true, 's1', false, env), {
      initialProps: { env: withMic }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(VOICE.id), CHAIN_TIMEOUT)
    rerender({ env: ENV })
    await act(async () => {})
    expect(result.current.tip).toBeNull()
  })

  // Turn ids: `running` flips with a local send before this turn's own id
  // arrives, so the slot still carries the id it had while idle.
  const renderTurns = (initial: { running: boolean; turnId: string }) =>
    renderHook(({ running, turnId }) => useThinkingTip(running, 's1', false, ENV, turnId), {
      initialProps: initial, wrapper: wrapper(),
    })
  const shownCount = (feedback: ReturnType<typeof mockApi>['feedback']) =>
    feedback.mock.calls.filter(c => c[1] === 'shown').length

  it('keeps one pick and one shown event when the turn id arrives after the send', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderTurns({ running: false, turnId: 'g:1' })
    // The bank is loaded before the send, so only the turn rule holds the pick.
    await waitFor(() => expect(api.tipsExploratory).toHaveBeenCalled(), CHAIN_TIMEOUT)
    await act(async () => {})
    rerender({ running: true, turnId: 'g:1' })
    await pastDelay()
    // Still the last turn's id: no pick for it.
    expect(result.current.tip).toBeNull()
    rerender({ running: true, turnId: 'g:2' })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    act(() => { result.current.onShown() })
    rerender({ running: true, turnId: 'g:2' })
    await act(async () => {})
    act(() => { result.current.onShown() })
    expect(shownCount(feedback)).toBe(1)
  })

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
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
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
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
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
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.loadError).toBe('chunk failed'), CHAIN_TIMEOUT)
    expect(result.current.tip).toBeNull()
  })

  it('names a failed config read beside the tip', async () => {
    mockApi()
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('HTTP 500'))
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await waitFor(() => expect(result.current.loadError).toBe('HTTP 500'), CHAIN_TIMEOUT)
  })

  it('shows no tip when the dashboard language is not English', async () => {
    const { feedback } = mockApi()
    lang.resolved = 'zh-CN'
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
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
    const { result, rerender } = renderHook(({ slot }) => useThinkingTip(true, slot, false, ENV), {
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
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { result.current.dismiss() })
    expect(result.current.tip?.id).toBe(SIDE.id)
    expect(result.current.dismissError).toBe('gateway unreachable')
  })

  it('drops a failed dismiss notice when the turn ends', async () => {
    const { feedback } = mockApi()
    feedback.mockRejectedValueOnce(new Error('gateway unreachable'))
    const { result, rerender } = renderHook(({ running }) => useThinkingTip(running, 's1', false, ENV), {
      initialProps: { running: true }, wrapper: wrapper(),
    })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    await act(async () => { result.current.dismiss() })
    expect(result.current.dismissError).toBe('gateway unreachable')
    rerender({ running: false })
    rerender({ running: true })
    await pastDelay()
    await waitFor(() => expect(result.current.tip?.id).toBe(SIDE.id), CHAIN_TIMEOUT)
    expect(result.current.dismissError).toBeNull()
  })

  it('names a failed load while the turn runs, but not a gateway without the route', async () => {
    mockApi()
    vi.mocked(api.tipsExploratory).mockRejectedValue(new Error('HTTP 503'))
    const failed = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
    await waitFor(() => expect(failed.result.current.loadError).toBe('HTTP 503'), CHAIN_TIMEOUT)
    expect(failed.result.current.tip).toBeNull()
    vi.mocked(api.tipsExploratory).mockRejectedValue(Object.assign(new Error('Not Found'), { status: 404 }))
    const old = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
    await waitFor(() => expect(api.tipsExploratory).toHaveBeenCalledTimes(2), CHAIN_TIMEOUT)
    await act(async () => {})
    expect(old.result.current.loadError).toBeNull()
  })

  it('drops a failed tip load once tips are switched off', async () => {
    mockApi()
    vi.mocked(api.tipsExploratory).mockRejectedValue(new Error('HTTP 503'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrap = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrap })
    await waitFor(() => expect(result.current.loadError).toBe('HTTP 503'), CHAIN_TIMEOUT)
    // What Settings writes when the user turns Feature Tips off.
    act(() => { qc.setQueryData(['tipsStatus'], { enabled_config: true, opted_out: true, cadence_hours: 6 }) })
    await waitFor(() => expect(result.current.loadError).toBeNull(), CHAIN_TIMEOUT)
  })

  it('shows nothing when tips are switched off', async () => {
    const { feedback } = mockApi({ optedOut: true })
    const fetchTips = vi.mocked(api.tipsExploratory)
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
    await act(async () => {})
    expect(result.current.tip).toBeNull()
    expect(fetchTips).not.toHaveBeenCalled()
    expect(feedback).not.toHaveBeenCalled()
  })

  it('shows nothing while blocked', async () => {
    mockApi()
    const { result } = renderHook(() => useThinkingTip(true, 's1', true, ENV), { wrapper: wrapper() })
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
    const { result } = renderHook(() => useThinkingTip(true, 's1', false, ENV), { wrapper: wrapper() })
    await settled()
    await advance(TIP_DELAY_MS - 1)
    expect(result.current.tip).toBeNull()
    await advance(1)
    expect(result.current.tip?.id).toBe(SIDE.id)
  })

  it('does not claim before the delay or report shown when the composer already won', async () => {
    const { feedback } = mockApi()
    const claim = vi.fn((_scope: string, owner: string) => owner === 'curated')
    const consume = vi.fn(() => true)
    const { result } = renderHook(
      () => useThinkingTip(
        true,
        's1',
        false,
        ENV,
        null,
        { scopeKey: 's1#1', claim, consume },
      ),
      { wrapper: wrapper() },
    )
    await settled()
    await advance(TIP_DELAY_MS - 1)
    expect(result.current.tip).toBeNull()
    expect(claim).not.toHaveBeenCalled()
    expect(consume).not.toHaveBeenCalled()

    await advance(1)
    expect(result.current.tip?.id).toBe(SIDE.id)
    act(() => { result.current.onShown() })
    expect(claim).toHaveBeenCalledWith('s1#1', 'exploratory', expect.any(Object))
    expect(consume).not.toHaveBeenCalled()
    expect(result.current.tip).toBeNull()
    expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(0)
  })

  it('reports no shown event for a turn that ends before TIP_DELAY_MS', async () => {
    const { feedback } = mockApi()
    const { result, rerender } = renderHook(({ running }) => useThinkingTip(running, 's1', false, ENV), {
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
    let row: ThinkingTipRowFn | null = null
    const onChange = (next: SetStateAction<ThinkingTipRowFn | null>) => { row = typeof next === 'function' ? next(row) : next }
    const Wrap = wrapper()
    const props = { slotKey: 's1', localKey: 's1', blocked: false, turnId: null, projectDir: null, splitSend: true, onChange }
    const { rerender } = render(<Wrap><ThinkingTipController running {...props} /></Wrap>)
    await pastDelay()
    await waitFor(() => expect(row).not.toBeNull(), CHAIN_TIMEOUT)
    const drawn = render(<>{row!(<span>Thinking…</span>)}</>)
    expect(drawn.getByTestId('thinking-tip-text').textContent).toContain('Side question?')
    drawn.unmount()
    rerender(<Wrap><ThinkingTipController running={false} {...props} /></Wrap>)
    await waitFor(() => expect(row).toBeNull())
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
  fakeClock()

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
      expect(screen.getByText('Thinking…')).toBeInTheDocument()
    } finally {
      restore()
    }
  })

  it('an overlong phone candidate leaves arbitration available to the composer', async () => {
    viewport.phone = true
    const restore = stubWidths(500, 360)
    try {
      const { feedback } = mockApi()
      const claim = vi.fn((_scope: string, owner: string) => owner === 'curated')
      const consume = vi.fn(() => true)
      const arbitration: TipSurfaceArbitration = {
        scopeKey: 's1#1',
        claim,
        consume,
      }
      function Harness() {
        const thinking = useThinkingTip(true, 's1', false, ENV, null, arbitration)
        return (
          <ChatFooter
            {...base}
            running
            thinkingTipRow={thinking.tip
              ? tipRow({ tip: thinking.tip, onShown: thinking.onShown, onDismiss: thinking.dismiss })
              : null}
          />
        )
      }
      const Wrap = wrapper()
      render(<Wrap><Harness /></Wrap>)

      await pastDelay()
      await waitFor(() => expect(screen.getByTestId('thinking-tip').dataset.fits).toBe('false'), CHAIN_TIMEOUT)
      expect(claim).not.toHaveBeenCalled()
      expect(consume).not.toHaveBeenCalled()
      expect(feedback.mock.calls.filter(c => c[1] === 'shown')).toHaveLength(0)
      expect(claim('s1#1', 'curated', {})).toBe(true)
    } finally {
      restore()
    }
  })

  it('remeasures before claiming when the same tip changes from desktop to phone', () => {
    const restore = stubWidths(500, 360)
    try {
      const onShown = vi.fn()
      const row = tipRow({ tip: SIDE, onShown })
      const { rerender } = render(<ChatFooter {...base} running thinkingTipRow={row} />)
      expect(onShown).toHaveBeenCalledTimes(1)

      viewport.phone = true
      rerender(<ChatFooter {...base} running thinkingTipRow={tipRow({ tip: SIDE, onShown })} />)
      expect(screen.getByTestId('thinking-tip').dataset.fits).toBe('false')
      expect(onShown).toHaveBeenCalledTimes(1)
    } finally {
      restore()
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
