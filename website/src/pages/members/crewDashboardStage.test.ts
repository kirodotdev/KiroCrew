/**
 * A Dashboard click that drafts into a Bot's own chat shows that chat on the
 * Bot page; the text stays in that chat and never reaches the shared channel.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'

vi.mock('../chat/composerFocus', () => ({ revealComposer: vi.fn() }))

import { __resetPaneDraftsForTests, readPaneDraft } from '../../utils/chatPaneDrafts'
import { botMessagingView, getBotMessagingDraft, setBotMessagingDraft, useBotMessagingView, useOwnChatEndsOnBotSwitch } from './botMessaging/useBotMessaging'
import { stageDashboardDraft } from './crewDashboardStage'
import { act, renderHook } from '@testing-library/react'

const ownChat = () => renderHook(() => useBotMessagingView()).result.current.ownChat

afterEach(() => {
  botMessagingView.endVisit()
  setBotMessagingDraft('home-momo', '')
  __resetPaneDraftsForTests()
})

describe('stageDashboardDraft', () => {
  // momo's page is the one on screen.
  beforeEach(() => { renderHook(() => useOwnChatEndsOnBotSwitch('momo')) })

  it('a Dashboard prompt (and Refresh, which sends the same way) drafts in the Bot\'s own chat and shows it', () => {
    setBotMessagingDraft('home-momo', 'channel draft')
    stageDashboardDraft('member-momo', 'momo', 'Refresh the board', false)
    expect(readPaneDraft('member-momo').text).toBe('Refresh the board')
    expect(ownChat()).toBe('momo')
    // Private: the channel's own draft is untouched and holds nothing of it.
    expect(getBotMessagingDraft('home-momo')).toBe('channel draft')
  })

  it('a card reply adds after what is there, and shows the chat', () => {
    stageDashboardDraft('member-momo', 'momo', 'First', true)
    stageDashboardDraft('member-momo', 'momo', 'Second', true)
    expect(readPaneDraft('member-momo').text).toContain('First')
    expect(readPaneDraft('member-momo').text).toContain('Second')
    expect(ownChat()).toBe('momo')
  })

  it('a late refusal for a Bot the reader has left restores its draft and moves no view', () => {
    renderHook(() => useOwnChatEndsOnBotSwitch('other'))
    act(() => { botMessagingView.showOwnChat('other') })
    stageDashboardDraft('member-momo', 'momo', 'Refresh the board', false)
    expect(readPaneDraft('member-momo').text).toBe('Refresh the board')
    // The Bot on screen keeps its own view.
    expect(ownChat()).toBe('other')
  })
})
