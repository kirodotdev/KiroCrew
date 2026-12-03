import { describe, it, expect, vi, onTestFinished } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { BAR_TOUCH_TARGET_PX, barStackMaxWidth, chipRowBudget, useBarStackCap, type Span } from './useBarStackCap'
import { useCrewChipRowBudget } from '../../components/crewChipRowFit'

// Control boxes measured on the Bots page phone bar (B035 repro, Chromium,
// coarse pointer). The drawer toggle is 34px wide; with a remote crew the
// icon-only crew chip and the switcher caret sit before it. The trail's first
// control is the history search opener.
const BARS = {
  390: { toggle: 8, toggleWithCrew: 66, search: 276, panel: 310 },
  360: { toggle: 8, toggleWithCrew: 66, search: 246, panel: 280 },
} as const
const BUTTON = 34
/** The chip's `min-w-[7rem]` floor. */
const CHIP_MIN = 112

const box = (left: number, width = BUTTON): Span => ({ left, right: left + width })
const hit = (s: Span): Span => {
  const w = Math.max(s.right - s.left, BAR_TOUCH_TARGET_PX)
  const mid = (s.left + s.right) / 2
  return { left: mid - w / 2, right: mid + w / 2 }
}
const overlaps = (a: Span, b: Span) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0

describe('barStackMaxWidth', () => {
  for (const width of [390, 360] as const) {
    for (const remote of [false, true]) {
      it(`keeps the name chip off both side groups' touch targets at ${width}px ${remote ? 'with' : 'without'} a remote crew`, () => {
        const bar = BARS[width]
        const toggle = box(remote ? bar.toggleWithCrew : bar.toggle)
        const trail = [box(bar.search), box(bar.panel)]
        const cap = barStackMaxWidth(width / 2, { left: 0, right: width }, [toggle], trail)
        // A long name fills the cap; a short one sits at the chip's floor.
        for (const chip of [Math.max(CHIP_MIN, cap), CHIP_MIN]) {
          const stack = { left: width / 2 - chip / 2, right: width / 2 + chip / 2 }
          expect(overlaps(stack, hit(toggle))).toBe(false)
          for (const control of trail) expect(overlaps(stack, hit(control))).toBe(false)
        }
        // The chip's floor still fits, so the cap never has to give way to it here.
        expect(cap).toBeGreaterThanOrEqual(CHIP_MIN)
      })
    }
  }

  it('is set by the nearer side, so a wide lead narrows the stack on both sides', () => {
    // The 12rem cap assumed 96px a side; the crew switcher's full "Local" label
    // put the drawer toggle at 103-137 at 360px.
    expect(barStackMaxWidth(180, { left: 0, right: 360 }, [box(103)], [box(246)])).toBe(68)
    expect(barStackMaxWidth(180, { left: 0, right: 360 }, [box(66)], [box(246)])).toBe(114)
  })

  it('falls back to the header edges when a side has no control', () => {
    expect(barStackMaxWidth(195, { left: 40, right: 350 }, [], [])).toBe(302)
  })

  it('never goes negative', () => {
    expect(barStackMaxWidth(100, { left: 0, right: 200 }, [box(90)], [])).toBe(0)
  })
})

describe('chipRowBudget', () => {
  // B039 repro, Chromium: pinned chips are 34px with a 4px gap from x=42, and
  // the drawer toggle sits 28px past the row (the caret and its gap). Each chip
  // moves the toggle and the header's left edge with it.
  const bar = (rowWidth: number) => {
    const toggle = 42 + rowWidth + 28
    return { toggle: box(toggle), header: { left: toggle, right: toggle + 200 } }
  }
  const budget = (width: number, rowWidth: number) => {
    const { toggle, header } = bar(rowWidth)
    return chipRowBudget(rowWidth, width / 2, CHIP_MIN, header, [toggle])
  }

  it('is the same whatever width the row has when measured, so the fit settles', () => {
    for (const width of [360, 390, 414, 500]) {
      expect(new Set([0, 34, 72, 110].map(row => budget(width, row))).size).toBe(1)
    }
  })

  it('leaves the toggle touch target clear of the floor, and room for as many chips as fit', () => {
    // 34px per chip plus the 4px gap after each but the last.
    const whole = (b: number) => (b < 34 ? 0 : 1 + Math.floor((b - 34) / 38))
    expect([360, 390, 414, 500].map(width => whole(budget(width, 72)))).toEqual([0, 0, 1, 2])
    for (const width of [360, 390, 414, 500]) {
      const n = whole(budget(width, 72))
      const row = n === 0 ? 0 : 34 * n + 4 * (n - 1)
      const floor = { left: width / 2 - CHIP_MIN / 2, right: width / 2 + CHIP_MIN / 2 }
      expect(overlaps(hit(bar(row).toggle), floor)).toBe(false)
    }
  })

  it('never goes negative', () => {
    expect(chipRowBudget(0, 100, CHIP_MIN, { left: 90, right: 200 }, [box(90)])).toBe(0)
  })
})

describe('useBarStackCap', () => {
  it("publishes the shell chip row's budget while the bar is on, and withdraws it after", () => {
    // jsdom lays nothing out: the boxes are the 390px bar with two pinned chips.
    const el = (tag: string, id: string, ...kids: HTMLElement[]) => {
      const node = document.createElement(tag)
      node.dataset.testid = id
      node.append(...kids)
      return node
    }
    const shell = el(
      'div',
      'shell',
      el('div', 'topbar-lead', el('div', 'crew-chip-row')),
      el('header', 'bar', el('div', 'lead', el('button', 'toggle')), el('div', 'trail')),
    )
    document.body.appendChild(shell)
    const boxes: Record<string, [number, number]> = { 'crew-chip-row': [42, 114], bar: [142, 390], toggle: [142, 176] }
    const spy = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      const [left, right] = boxes[this.getAttribute('data-testid') ?? ''] ?? [0, 0]
      return { left, right, width: right - left, top: 0, bottom: 34, height: 34, x: left, y: 0, toJSON: () => ({}) } as DOMRect
    })
    const docEl = document.documentElement
    Object.defineProperty(docEl, 'clientWidth', { configurable: true, value: 390 })
    onTestFinished(() => {
      spy.mockRestore()
      delete (docEl as { clientWidth?: number }).clientWidth
      shell.remove()
    })
    const ref = (id: string) => ({ current: shell.querySelector<HTMLElement>(`[data-testid="${id}"]`) })
    const { result, rerender } = renderHook(
      ({ on }) => ({ cap: useBarStackCap(on, ref('bar'), ref('lead'), ref('trail')), budget: useCrewChipRowBudget() }),
      { initialProps: { on: true } },
    )
    // 195 - 56 - 4 - 181 leaves -46px, so the 72px row may keep 26px: no chip.
    expect(result.current.budget).toBe(26)
    act(() => rerender({ on: false }))
    expect(result.current.budget).toBeNull()
  })
})
