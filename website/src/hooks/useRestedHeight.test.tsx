import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { useRef } from 'react'
import { HEIGHT_REST_MS } from '../utils/afterQuiet'
import { useRestedHeight } from './useRestedHeight'

// Nothing is laid out here: each height is set on the box and its delivery fired by hand.
let deliver: () => void = () => {}
class HandFiredResizeObserver {
  constructor(callback: () => void) { deliver = callback }
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

let renders: number[] = []
let reads = 0
let px = 0
function Host() {
  const ref = useRef<HTMLDivElement>(null)
  renders.push(useRestedHeight(ref))
  return <div ref={ref} data-testid="box" />
}
const mount = () => {
  const view = render(<Host />)
  Object.defineProperty(screen.getByTestId('box'), 'clientHeight', { configurable: true, get: () => { reads += 1; return px } })
  renders = []
  return view
}
const resizeTo = (to: number) => act(() => { px = to; deliver() })
const pass = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  vi.stubGlobal('ResizeObserver', HandFiredResizeObserver)
  reads = 0
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('useRestedHeight', () => {
  it('gives the first height at once, and does not count a box that has none yet', () => {
    mount()
    resizeTo(0)
    expect(renders).toEqual([])
    resizeTo(600)
    expect(renders).toEqual([600])
  })

  it('renders once, with the last height, for a box that is resized again and again', () => {
    mount()
    resizeTo(600)
    for (let h = 590; h >= 500; h -= 10) { resizeTo(h); pass(16) }
    expect(renders).toEqual([600])
    pass(HEIGHT_REST_MS)
    expect(renders).toEqual([600, 500])
    pass(HEIGHT_REST_MS * 5)
    expect(renders).toEqual([600, 500])
  })

  it('reads nothing more once it is gone', () => {
    const { unmount } = mount()
    resizeTo(600)
    resizeTo(500)
    unmount()
    reads = 0
    pass(HEIGHT_REST_MS * 5)
    expect(reads).toBe(0)
    expect(vi.getTimerCount()).toBe(0)
  })
})
