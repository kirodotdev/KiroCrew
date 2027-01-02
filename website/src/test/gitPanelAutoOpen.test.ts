/**
 * Tests for the Git panel auto-open-once logic.
 *
 * The auto-open behavior uses a localStorage marker keyed by slot+path
 * to ensure the git panel only opens once per session+project combination.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { usePaneLayoutState } from '../pages/chat/page/paneLayout'

/** `key`: the clicked chat that is being read while the page still shows the one before it. */
const opening = vi.hoisted(() => ({ key: null as string | null, held(): string | null { return this.key } }))
vi.mock('../pages/chat/ViewHold', () => ({ useViewHold: () => opening }))

const GIT_PANEL_KEY_PREFIX = 'mc-git-panel-opened:'

beforeEach(() => {
  localStorage.clear()
})

describe('git panel auto-open-once localStorage marker', () => {
  it('marker is absent initially', () => {
    const key = `${GIT_PANEL_KEY_PREFIX}slot-1:/home/user/project`
    expect(localStorage.getItem(key)).toBeNull()
  })

  it('setting the marker prevents re-triggering', () => {
    const slot = 'slot-1'
    const path = '/home/user/project'
    const key = `${GIT_PANEL_KEY_PREFIX}${slot}:${path}`

    // Simulate first open: set marker
    localStorage.setItem(key, '1')

    // Check on second mount: marker present, should not re-open
    expect(localStorage.getItem(key)).toBe('1')
  })

  it('different slots have independent markers', () => {
    const path = '/home/user/project'
    const keyA = `${GIT_PANEL_KEY_PREFIX}slot-a:${path}`
    const keyB = `${GIT_PANEL_KEY_PREFIX}slot-b:${path}`

    localStorage.setItem(keyA, '1')

    expect(localStorage.getItem(keyA)).toBe('1')
    expect(localStorage.getItem(keyB)).toBeNull()
  })

  it('different paths have independent markers', () => {
    const slot = 'slot-1'
    const keyA = `${GIT_PANEL_KEY_PREFIX}${slot}:/project-a`
    const keyB = `${GIT_PANEL_KEY_PREFIX}${slot}:/project-b`

    localStorage.setItem(keyA, '1')

    expect(localStorage.getItem(keyA)).toBe('1')
    expect(localStorage.getItem(keyB)).toBeNull()
  })
})

describe('the Git panel of a chat the person has just left', () => {
  it('does not open over the clicked chat, and opens on the next visit', () => {
    const openView = vi.fn()
    const noop = vi.fn()
    const pane = (activeSlot: string, _slotProject: string) => ({
      dispatch: noop as never, slots: [], activeSlot, autoOpenGitPanel: true, autoOpenGitPanelKnown: true,
      setSplitMode: noop, splitMode: false, setSplitAnchor: noop, tabsCtl: { openView, boardFirst: false } as never,
      splitFeatureEnabled: false, _slotProject, projectGit: { repo: 'repo' } as never, projectGitError: false,
      isMobile: false, sidePanelAlwaysOpen: false, sidePanelAlwaysOpenKnown: false, activityOpen: false,
    })
    opening.key = 'b'
    const { rerender } = renderHook(usePaneLayoutState, { initialProps: pane('a', '/work/repo') })
    expect(openView).not.toHaveBeenCalled()
    opening.key = null
    rerender(pane('b', ''))
    rerender(pane('a', '/work/repo'))
    expect(openView).toHaveBeenCalledTimes(1)
  })
})
