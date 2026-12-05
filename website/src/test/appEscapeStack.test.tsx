/**
 * An app's Escape layer joins the dashboard's one Escape stack (#25202): the SDK
 * re-exports the host's own hooks, so an app layer and a core layer are asked in
 * one order and one press closes only the top one.
 */
import { fireEvent, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import * as sdk from '../app-sdk'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { useEscapeLayerAfterHandlers } from '../hooks/useEscapeLayerAfterHandlers'

const press = () => fireEvent.keyDown(document.body, { key: 'Escape', code: 'Escape' })

describe('app SDK Escape stack', () => {
  it('exports the host hooks and priorities, not a private copy', () => {
    expect(sdk.useEscapeLayer).toBe(useEscapeLayer)
    expect(sdk.useEscapeLayerAfterHandlers).toBe(useEscapeLayerAfterHandlers)
    expect(sdk.ESCAPE_PRIORITY).toBe(ESCAPE_PRIORITY)
    expect(sdk.APP_SDK_LEVEL).toBeGreaterThanOrEqual(49)
  })

  it('asks an app menu before a core flyout, and the flyout once the menu closes', () => {
    const flyout = vi.fn()
    const menu = vi.fn()
    const core = renderHook(() => useEscapeLayer(true, flyout, ESCAPE_PRIORITY.flyout))
    const app = renderHook(({ open }) => sdk.useEscapeLayer(open, menu, sdk.ESCAPE_PRIORITY.menu), { initialProps: { open: true } })
    try {
      press()
      expect(menu).toHaveBeenCalledTimes(1)
      expect(flyout).not.toHaveBeenCalled()
      app.rerender({ open: false })
      press()
      expect(flyout).toHaveBeenCalledTimes(1)
      expect(menu).toHaveBeenCalledTimes(1)
    } finally {
      app.unmount()
      core.unmount()
    }
  })

  it('orders an app layer by recency with a core layer of the same priority', () => {
    const coreMenu = vi.fn()
    const appMenu = vi.fn(() => 'pass' as const)
    const core = renderHook(() => useEscapeLayer(true, coreMenu, ESCAPE_PRIORITY.menu))
    const app = renderHook(() => sdk.useEscapeLayer(true, appMenu, sdk.ESCAPE_PRIORITY.menu))
    try {
      press()
      // The app's layer opened last, so it is asked first; it passes, so the core one takes.
      expect(appMenu).toHaveBeenCalledTimes(1)
      expect(coreMenu).toHaveBeenCalledTimes(1)
      expect(appMenu.mock.invocationCallOrder[0]).toBeLessThan(coreMenu.mock.invocationCallOrder[0])
    } finally {
      app.unmount()
      core.unmount()
    }
  })

  it('lets a core dialog over an app panel take the press first', () => {
    const panel = vi.fn()
    const dialog = vi.fn()
    const app = renderHook(() => sdk.useEscapeLayer(true, panel, sdk.ESCAPE_PRIORITY.panel))
    const core = renderHook(() => useEscapeLayer(true, dialog, ESCAPE_PRIORITY.dialog))
    try {
      press()
      expect(dialog).toHaveBeenCalledTimes(1)
      expect(panel).not.toHaveBeenCalled()
    } finally {
      core.unmount()
      app.unmount()
    }
  })
})
