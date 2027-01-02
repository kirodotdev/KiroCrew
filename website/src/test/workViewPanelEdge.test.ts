import { describe, expect, it } from 'vitest'
import { LAYOUT_SETTLE_MS, viewAfterPanelEdge } from '../pages/chat/workLayout'

const LONG_AGO = LAYOUT_SETTLE_MS + 1

describe('viewAfterPanelEdge', () => {
  it('a panel that is open when a resize enters one-view leaves the chat showing', () => {
    // The flag flips right after the layout change (phone form restores it): chat stays.
    expect(viewAfterPanelEdge(true, false, true, 'chat', 50)).toBeNull()
    // No flip at all while narrowing with the panel open.
    expect(viewAfterPanelEdge(true, true, true, 'chat', 50)).toBeNull()
  })
  it('a toggle while already in one-view shows the panel, and closing returns to chat', () => {
    expect(viewAfterPanelEdge(true, false, true, 'chat', LONG_AGO)).toBe('panel')
    expect(viewAfterPanelEdge(true, true, false, 'panel', LONG_AGO)).toBe('chat')
    expect(viewAfterPanelEdge(true, true, false, 'list', LONG_AGO)).toBeNull()
  })
  it('does nothing outside one-view', () => {
    expect(viewAfterPanelEdge(false, false, true, 'chat', LONG_AGO)).toBeNull()
  })
})
