/**
 * Which windows load as a frame without the dashboard's chrome: the pop-out
 * windows, and the desktop agent's panel. An embedded pane is a frame too.
 */
import { describe, expect, it } from 'vitest'
import { DESKTOP_AGENT_PANEL_PATH, isDesktopAgentPanelPath, isFramedOrEmbeddedPath, isFramedWindowPath } from './framedWindow'

describe('isFramedWindowPath', () => {
  it('frames the pop-outs and the desktop agent panel', () => {
    expect(isFramedWindowPath('/popout/chat')).toBe(true)
    expect(isFramedWindowPath(DESKTOP_AGENT_PANEL_PATH)).toBe(true)
    expect(DESKTOP_AGENT_PANEL_PATH).toBe('/desktop-agent')
  })

  it('leaves every dashboard page in the shell', () => {
    expect(isFramedWindowPath('/')).toBe(false)
    expect(isFramedWindowPath('/settings/computer-use')).toBe(false)
    expect(isFramedWindowPath('/desktop-agent-history')).toBe(false)
    expect(isFramedWindowPath('/popout')).toBe(false)
    expect(isFramedWindowPath('/embed/chat')).toBe(false)
  })
})

describe('isDesktopAgentPanelPath', () => {
  it('is the panel only', () => {
    expect(isDesktopAgentPanelPath('/desktop-agent')).toBe(true)
    expect(isDesktopAgentPanelPath('/popout/chat')).toBe(false)
    expect(isDesktopAgentPanelPath('/desktop-agent-history')).toBe(false)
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
