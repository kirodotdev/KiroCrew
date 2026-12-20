/**
 * The phone top bar carries a waiting jump's older-messages spinner after the
 * session title when no pinned card is shown (ChatPage hands it in), so the
 * sign never floats over the transcript; with none handed in, nothing extra.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, cleanup, within } from '@testing-library/react'
import type { ComponentProps, ReactNode } from 'react'

vi.mock('../pages/chat/ChatHeaderMenu', () => ({
  ChatHeaderMenu: ({ triggerLabel }: { triggerLabel: ReactNode }) => <div data-testid="header-menu">{triggerLabel}</div>,
}))
vi.mock('../pages/chat/SessionTitleControl', () => ({ default: () => <div data-testid="title-editor" /> }))
vi.mock('../components/UpdatePill', () => ({ default: () => null }))
vi.mock('../components/ConcurrencyCutChip', () => ({
  ConcurrencyCutLiveRegion: () => null,
  ConcurrencyCutDot: () => null,
  ConcurrencyCutMenuItem: () => null,
}))
vi.mock('../components/milestones/MilestonesIndicator', () => ({ default: () => null }))
vi.mock('../components/milestones/MilestonesMenuItem', () => ({ default: () => null }))

import MobileTopBar from '../pages/chat/page/MobileTopBar'
import type { ChatSlot } from '../types'

type Props = ComponentProps<typeof MobileTopBar>

const KEY = 'chat-1-1792348860'
let slot: HTMLElement
let trail: HTMLElement

function props(over: Partial<Props>): Props {
  return {
    topbarSlot: slot,
    topbarTrailSlot: trail,
    embedMode: undefined,
    topbarSessionsToggle: <button type="button">toggle</button>,
    activeSlot: KEY,
    splitMode: false,
    splitFeatureEnabled: true,
    title: KEY,
    editingTitle: false,
    setEditingTitleSlot: vi.fn(),
    showActionError: vi.fn(),
    setActionError: vi.fn(),
    currentSlot: { key: KEY, title: 'New Session…' } as ChatSlot,
    sidebarAutoHidden: { current: true },
    openSidebar: vi.fn(),
    effectiveMode: 'normal',
    sidebarOnScreen: false,
    activePoppedOut: false,
    focusActivePopout: vi.fn(),
    openActivePopout: vi.fn(),
    activityOpen: false,
    toggleAct: vi.fn(),
    splitAnchorForActive: null,
    activeIsSplitAnchor: false,
    enterSplit: vi.fn(),
    mobileNewSessionItem: undefined,
    dispatch: vi.fn() as never,
    personSlots: [],
    ...over,
  }
}

beforeEach(() => {
  slot = document.createElement('div')
  trail = document.createElement('div')
  document.body.append(slot, trail)
})
afterEach(() => {
  cleanup()
  slot.remove()
  trail.remove()
})

describe('the phone top bar spinner', () => {
  it('draws the spinner after the title, in the title cell, only when handed one', () => {
    const view = render(<MobileTopBar {...props({})} />)
    expect(screen.queryByTestId('the-spinner')).toBeNull()
    view.rerender(<MobileTopBar {...props({ spinner: <span data-testid="the-spinner" /> })} />)
    const title = within(slot).getByTestId('mobile-topbar-title')
    const spinner = screen.getByTestId('the-spinner')
    expect(title.contains(spinner)).toBe(true)
    expect(within(title).getByTestId('header-menu').compareDocumentPosition(spinner) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})
