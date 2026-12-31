/**
 * Which windows load as a frame without the dashboard's chrome: the pop-out
 * windows, the desktop agent's panel and its permission guide. An embedded
 * pane is a frame too.
 */
import { describe, expect, it } from 'vitest'
import { DESKTOP_AGENT_PANEL_PATH, PERMISSION_GUIDE_PATH, isDesktopAgentWindowPath, isFramedOrEmbeddedPath, isFramedWindowPath } from './framedWindow'

describe('isFramedWindowPath', () => {
  it('frames the pop-outs, the desktop agent panel and its permission guide', () => {
    expect(isFramedWindowPath('/popout/chat')).toBe(true)
    expect(isFramedWindowPath(DESKTOP_AGENT_PANEL_PATH)).toBe(true)
    expect(isFramedWindowPath(PERMISSION_GUIDE_PATH)).toBe(true)
    expect(DESKTOP_AGENT_PANEL_PATH).toBe('/desktop-agent')
    // The desktop app's guide window loads this path (runtime/permission-guide/guide-window.js).
    expect(PERMISSION_GUIDE_PATH).toBe('/desktop-agent/guide')
  })

  it('leaves every dashboard page in the shell', () => {
    expect(isFramedWindowPath('/')).toBe(false)
    expect(isFramedWindowPath('/settings/computer-use')).toBe(false)
    expect(isFramedWindowPath('/desktop-agent-history')).toBe(false)
    expect(isFramedWindowPath('/popout')).toBe(false)
    expect(isFramedWindowPath('/embed/chat')).toBe(false)
  })
})

describe('isDesktopAgentWindowPath', () => {
  it('is the panel and the permission guide only', () => {
    expect(isDesktopAgentWindowPath('/desktop-agent')).toBe(true)
    expect(isDesktopAgentWindowPath('/desktop-agent/guide')).toBe(true)
    expect(isDesktopAgentWindowPath('/popout/chat')).toBe(false)
    expect(isDesktopAgentWindowPath('/desktop-agent-history')).toBe(false)
    expect(isDesktopAgentWindowPath('/desktop-agent/guide/x')).toBe(false)
    expect(isDesktopAgentWindowPath('/desktop-agent/other')).toBe(false)
  })
})

describe('isFramedOrEmbeddedPath', () => {
  it('adds the embedded panes to the frames', () => {
    expect(isFramedOrEmbeddedPath('/embed/chat/a')).toBe(true)
    expect(isFramedOrEmbeddedPath('/popout/chat/a')).toBe(true)
    expect(isFramedOrEmbeddedPath('/desktop-agent')).toBe(true)
    expect(isFramedOrEmbeddedPath('/chat/a')).toBe(false)
    expect(isFramedOrEmbeddedPath('/embed')).toBe(false)
  })
})
