import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useVisualViewport } from './useVisualViewport'

let vv: EventTarget & { height: number; offsetTop: number; scale: number }
beforeEach(() => {
  vv = Object.assign(new EventTarget(), { height: 600, offsetTop: 0, scale: 1 })
  vi.stubGlobal('visualViewport', vv)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const keyboard = (height: number) => act(() => { vv.height = height; vv.dispatchEvent(new Event('resize')) })

it('draws nothing again while it is off, and starts from what is seen when it is turned on', () => {
  let draws = 0
  const { result, rerender } = renderHook(({ on }) => { draws++; return useVisualViewport(on) }, { initialProps: { on: false } })
  const before = draws
  keyboard(300)
  expect(draws).toBe(before)
  // A drawer opened over a keyboard that is up already: no resize tells of that one.
  rerender({ on: true })
  expect(result.current.height).toBe(300)
  keyboard(600)
  expect(result.current.height).toBe(600)
})
