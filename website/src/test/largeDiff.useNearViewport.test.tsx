import { act, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useNearViewport } from '../components/largeDiff/useNearViewport'

function Probe() {
  const [ref, near] = useNearViewport<HTMLDivElement>()
  return <div ref={ref} data-testid="probe">{near ? 'near' : 'far'}</div>
}

/** An observer the test drives: it records what it watches and reports what the test says. */
class FakeObserver {
  static last: FakeObserver | null = null
  observed: Element[] = []
  disconnected = false
  options: IntersectionObserverInit | undefined
  constructor(private readonly callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {
    this.options = options
    FakeObserver.last = this
  }
  observe(el: Element) { this.observed.push(el) }
  disconnect() { this.disconnected = true }
  report(isIntersecting: boolean) {
    this.callback([{ isIntersecting } as IntersectionObserverEntry], this as unknown as IntersectionObserver)
  }
}

describe('largeDiff useNearViewport', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    FakeObserver.last = null
  })

  it('counts everything as near where there is no IntersectionObserver', () => {
    vi.stubGlobal('IntersectionObserver', undefined)
    render(<Probe />)
    expect(screen.getByTestId('probe')).toHaveTextContent('near')
  })

  it('follows the element in and back out of the margin, and stops watching on unmount', () => {
    vi.stubGlobal('IntersectionObserver', FakeObserver)
    const { unmount } = render(<Probe />)
    const observer = FakeObserver.last!
    expect(screen.getByTestId('probe')).toHaveTextContent('far')
    expect(observer.observed).toEqual([screen.getByTestId('probe')])
    expect(observer.options?.rootMargin).toBe('800px 0px')
    act(() => observer.report(true))
    expect(screen.getByTestId('probe')).toHaveTextContent('near')
    // Scrolled away again: the hunk unmounts its patch, unlike the shared one-way hook.
    act(() => observer.report(false))
    expect(screen.getByTestId('probe')).toHaveTextContent('far')
    unmount()
    expect(observer.disconnected).toBe(true)
  })
})
