import { act, renderHook } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { setRailWidth } from '../../hooks/useRailWidth'
import { CHAT_PANE_MIN_W, useSidePanelSize } from './useSidePanelSize'

it('keeps the chat minimum when a half-turn changes the inset without resizing', ({ onTestFinished }) => {
  const winW = 951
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
  const ceiling = winW - railW - extraReserveW - CHAT_PANE_MIN_W
  expect(result.current.isBottom).toBe(false)
  expect(result.current.effectiveWidth).toBe(ceiling)

  act(() => {
    insetX = insetW
    window.dispatchEvent(new Event('orientationchange'))
  })

  expect(result.current.effectiveWidth).toBe(ceiling - insetW)
})
