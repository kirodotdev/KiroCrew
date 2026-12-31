import { render, renderHook } from '@testing-library/react'
import { Suspense } from 'react'
import { beforeEach, describe, expect, it } from 'vitest'
import {
  __resetTipSurfaceArbitrationForTests,
  claimTipSurface,
  tipSurfaceAvailable,
  type TipSurfaceObservation,
  useTipSurfaceScope,
} from './tipSurfaceArbitration'

function observation(
  overrides: Partial<TipSurfaceObservation> = {},
): TipSurfaceObservation {
  return {
    slotKey: 'slot-a',
    slotIncarnation: 'inc-a',
    rawTurnId: 'g:1',
    running: true,
    dashboardRunning: true,
    provisional: false,
    ...overrides,
  }
}

function renderScope(initialProps: TipSurfaceObservation) {
  return renderHook(
    (props: TipSurfaceObservation) => useTipSurfaceScope(props),
    { initialProps },
  )
}

describe('tip surface arbitration', () => {
  beforeEach(__resetTipSurfaceArbitrationForTests)

  it('keeps concrete scopes stable and partitions claims by slot and incarnation', () => {
    const first = renderScope(observation())
    const scope = first.result.current
    first.rerender(observation())
    expect(first.result.current).toBe(scope)
    expect(claimTipSurface(scope)).toBe(true)
    expect(claimTipSurface(scope)).toBe(false)
    expect(tipSurfaceAvailable(scope)).toBe(false)

    const otherSlot = renderScope(observation({ slotKey: 'slot-b' })).result.current
    const otherIncarnation = renderScope(observation({ slotIncarnation: 'inc-b' })).result.current
    expect(otherSlot).not.toBe(scope)
    expect(otherIncarnation).not.toBe(scope)
    expect(claimTipSurface(otherSlot)).toBe(true)
    expect(claimTipSurface(otherIncarnation)).toBe(true)
  })

  it('opens one stable fallback only for a confirmed non-provisional run', () => {
    const rendered = renderScope(observation({
      rawTurnId: null,
      dashboardRunning: false,
    }))
    expect(rendered.result.current).toBeNull()

    rendered.rerender(observation({ rawTurnId: null, provisional: true }))
    expect(rendered.result.current).toBeNull()

    rendered.rerender(observation({ rawTurnId: null }))
    const fallback = rendered.result.current
    expect(fallback).not.toBeNull()
    rendered.rerender(observation({ rawTurnId: null }))
    expect(rendered.result.current).toBe(fallback)
  })

  it('aliases the first concrete identity to an identity-less fallback', () => {
    const rendered = renderScope(observation({ rawTurnId: null }))
    const fallback = rendered.result.current
    rendered.rerender(observation({ rawTurnId: 'g:1' }))
    expect(rendered.result.current).toBe(fallback)
  })

  it('does not let a suspended render consume the fallback alias', () => {
    const rendered = renderScope(observation({ rawTurnId: null }))
    const fallback = rendered.result.current
    expect(claimTipSurface(fallback)).toBe(true)

    const never = new Promise<never>(() => {})
    function SuspendedScope() {
      useTipSurfaceScope(observation({ rawTurnId: 'g:discarded' }))
      throw never
    }
    const suspended = render(
      <Suspense fallback={<div>waiting</div>}>
        <SuspendedScope />
      </Suspense>,
    )

    rendered.rerender(observation({ rawTurnId: 'g:committed' }))
    expect(rendered.result.current).toBe(fallback)
    expect(tipSurfaceAvailable(rendered.result.current)).toBe(false)
    suspended.unmount()
  })

  it('opens changed identities and never rearms a previously consumed identity', () => {
    const rendered = renderScope(observation({ rawTurnId: null }))
    const fallback = rendered.result.current
    rendered.rerender(observation({ rawTurnId: 'g:1' }))
    const first = rendered.result.current
    expect(first).toBe(fallback)
    expect(claimTipSurface(first)).toBe(true)

    rendered.rerender(observation({ rawTurnId: 'g:2' }))
    const second = rendered.result.current
    expect(second).not.toBe(first)
    expect(claimTipSurface(second)).toBe(true)

    rendered.rerender(observation({ rawTurnId: 'g:1' }))
    expect(rendered.result.current).toBe(first)
    expect(tipSurfaceAvailable(rendered.result.current)).toBe(false)
  })

  it('retains a concrete scope when the running row temporarily loses its identity', () => {
    const rendered = renderScope(observation())
    const concrete = rendered.result.current
    rendered.rerender(observation({ rawTurnId: null }))
    expect(rendered.result.current).toBe(concrete)
  })

  it('resets only after matching non-provisional chat and dashboard idle', () => {
    const rendered = renderScope(observation())
    const scope = rendered.result.current
    expect(claimTipSurface(scope)).toBe(true)

    rendered.rerender(observation({ running: false, dashboardRunning: true }))
    expect(rendered.result.current).toBeNull()
    rendered.rerender(observation())
    expect(rendered.result.current).toBe(scope)
    expect(tipSurfaceAvailable(scope)).toBe(false)

    rendered.rerender(observation({
      running: false,
      dashboardRunning: false,
      provisional: true,
    }))
    rendered.rerender(observation())
    expect(rendered.result.current).toBe(scope)
    expect(tipSurfaceAvailable(scope)).toBe(false)

    rendered.rerender(observation({ running: false, dashboardRunning: false }))
    expect(rendered.result.current).toBeNull()
    rendered.rerender(observation())
    expect(rendered.result.current).toBe(scope)
    expect(tipSurfaceAvailable(scope)).toBe(true)
  })

  it('opens a fresh scope when the slot incarnation changes', () => {
    const rendered = renderScope(observation())
    const first = rendered.result.current
    expect(claimTipSurface(first)).toBe(true)

    rendered.rerender(observation({ slotIncarnation: 'inc-b' }))
    expect(rendered.result.current).not.toBe(first)
    expect(tipSurfaceAvailable(rendered.result.current)).toBe(true)
  })
})
