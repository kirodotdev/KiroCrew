import { act, renderHook } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { setRailWidth } from '../../hooks/useRailWidth'
import { useSidePanelSize } from './useSidePanelSize'
import { GAP_PX, paneCeiling } from './workLayout'

it('keeps the chat minimum when a half-turn changes the inset without resizing', ({ onTestFinished }) => {
  const winW = 1351
  const railW = 74
  const insetW = 69
  const extraReserveW = 100
  vi.stubGlobal('innerWidth', winW)
  onTestFinished(() => vi.unstubAllGlobals())
  setRailWidth(railW)
  let insetX = 0
  const probe = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockImplementation(() => DOMRect.fromRect({ width: insetX }))
  onTestFinished(() => probe.mockRestore())

  const { result } = renderHook(() => useSidePanelSize({
    slot: '', extraReserveW, canDockBottom: true, expanded: true,
  }))
  const containerW = (inset: number) => winW - inset - railW - 2 * GAP_PX - (extraReserveW + GAP_PX)
  const ceiling = paneCeiling(containerW(0))
  expect(result.current.isBottom).toBe(false)
  expect(result.current.effectiveWidth).toBe(ceiling)

  act(() => {
    insetX = insetW
    window.dispatchEvent(new Event('orientationchange'))
  })

  // The inset narrows the work container, so the ceiling follows it.
  expect(result.current.effectiveWidth).toBe(paneCeiling(containerW(insetW)))
  expect(result.current.effectiveWidth).toBeLessThan(ceiling)
})
