/* The phone Bots page's budget for the pinned crew chip row, and the whole
 * chips the row keeps inside it. jsdom lays nothing out, so the hook's test
 * reads each element's box from `data-*` attributes. */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { act, render } from '@testing-library/react'
import { useRef } from 'react'
import { setCrewChipRowBudget, useCrewChipRowFit, wholeChipsWidth } from './crewChipRowFit'

const chips = (n: number) => Array.from({ length: n }, (_, i) => ({ left: i * 38, width: 34 }))

describe('wholeChipsWidth', () => {
  it('ends on the last chip that fits, never through one', () => {
    expect(wholeChipsWidth(chips(3), 26)).toBe(0)
    expect(wholeChipsWidth(chips(3), 34)).toBe(34)
    expect(wholeChipsWidth(chips(3), 71)).toBe(34)
    expect(wholeChipsWidth(chips(3), 72)).toBe(72)
    expect(wholeChipsWidth(chips(3), 500)).toBe(110)
    expect(wholeChipsWidth([], 50)).toBe(0)
  })
})

const LAYOUT = ['offsetLeft', 'offsetWidth', 'scrollWidth'] as const
const ATTR = { offsetLeft: 'l', offsetWidth: 'w', scrollWidth: 'sw' } as const

function Row({ n, enabled }: { n: number; enabled: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  const fit = useCrewChipRowFit(ref, String(n), enabled)
  return (
    <div ref={ref} data-testid="row" data-sw={n * 38 - 4} data-fit={fit === undefined ? 'none' : fit}>
      {chips(n).map((c, i) => (
        <span key={i} data-l={c.left} data-w={c.width} />
      ))}
    </div>
  )
}

describe('useCrewChipRowFit', () => {
  const native = new Map<string, PropertyDescriptor | undefined>()
  beforeEach(() => {
    for (const prop of LAYOUT) {
      native.set(prop, Object.getOwnPropertyDescriptor(HTMLElement.prototype, prop))
      Object.defineProperty(HTMLElement.prototype, prop, {
        configurable: true,
        get(this: HTMLElement) {
          return Number(this.dataset[ATTR[prop]] ?? 0)
        },
      })
    }
  })
  afterEach(() => {
    act(() => setCrewChipRowBudget(null))
    for (const prop of LAYOUT) {
      const d = native.get(prop)
      if (d) Object.defineProperty(HTMLElement.prototype, prop, d)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>)[prop]
    }
  })

  const fit = (el: HTMLElement) => el.querySelector('[data-testid="row"]')!.getAttribute('data-fit')

  it('caps the row at the whole chips the published budget holds, and lifts it with the budget', () => {
    const { container } = render(<Row n={3} enabled />)
    expect(fit(container)).toBe('none')
    act(() => setCrewChipRowBudget(80))
    expect(fit(container)).toBe('72')
    act(() => setCrewChipRowBudget(20))
    expect(fit(container)).toBe('0')
    // Room for every chip: no cap at all.
    act(() => setCrewChipRowBudget(110))
    expect(fit(container)).toBe('none')
    act(() => setCrewChipRowBudget(null))
    expect(fit(container)).toBe('none')
  })

  it('ignores a sub-pixel re-measure', () => {
    const { container } = render(<Row n={3} enabled />)
    act(() => setCrewChipRowBudget(72.4))
    expect(fit(container)).toBe('72')
    // Taken at its word this would drop the second chip (71.45 + 0.5 < 72).
    act(() => setCrewChipRowBudget(71.45))
    expect(fit(container)).toBe('72')
  })

  it('leaves the desktop row alone', () => {
    const { container } = render(<Row n={3} enabled={false} />)
    act(() => setCrewChipRowBudget(20))
    expect(fit(container)).toBe('none')
  })
})
