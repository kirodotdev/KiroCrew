import { describe, it, expect } from 'vitest'
import { CHAT_DOCK_FLOOR_VAR, topDownDockTop } from '../pages/chat/composerDockMetrics'

describe('topDownDockTop', () => {
  it('keeps the given top while the pane has room, and lifts the dock by its floor when it has not', () => {
    expect(topDownDockTop(0)).toBe('min(0px, calc(100% - var(--chat-dock-floor, 0px)))')
    expect(topDownDockTop(40)).toBe('min(40px, calc(100% - var(--chat-dock-floor, 0px)))')
  })

  it('reads the floor variable the metrics hook publishes, with a 0px fallback before the first measurement', () => {
    expect(CHAT_DOCK_FLOOR_VAR).toBe('--chat-dock-floor')
    expect(topDownDockTop(24)).toContain(`var(${CHAT_DOCK_FLOOR_VAR}, 0px)`)
  })
})
