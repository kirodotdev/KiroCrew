/** Off by default, a section_marker row draws nothing on either surface. ChatPage's
 *  unknown-role fallback is a bubble, so "nothing" must come from the row's own entry. */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, render, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

vi.mock('../api/client', () => ({
  api: {
    artifactSessionDocs: vi.fn(async () => ({ docs: [] })),
  },
}))

import ChatMessageList from '../app-sdk/ChatMessageList'
import { UNREAD_DIVIDER_ATTR } from '../app-sdk/NewMessagesDivider'
import { findUnreadRun } from '../chat-core/transcript/caughtUpMarker'
import { isSectionMarkerRow } from '../pages/chat/SectionMarkerRow'
import { loadChatConfig, saveChatConfig } from '../pages/chat/ChatSettings'
import { useTranscriptRendering } from '../pages/chat/page/transcriptRendering'
import type { TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

const marker: ChatMessage = {
  role: 'section_marker',
  content: '— End of section: item-41 —',
  cls: '',
  ts: '2026-03-20T14:41:09Z',
  meta: { label: 'item-41' },
} as ChatMessage

const setShown = (on: boolean) => {
  act(() => {
    expect(saveChatConfig({ ...loadChatConfig(), showSectionMarkers: on })).toBe(true)
  })
}

beforeEach(() => localStorage.clear())
afterEach(() => cleanup())

describe('the Show section markers setting', () => {
  it('is off for a reader who never chose it', () => {
    expect(loadChatConfig().showSectionMarkers).toBe(false)
  })

  it('reads a stored non-boolean as off', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ showSectionMarkers: 'yes' }))
    expect(loadChatConfig().showSectionMarkers).toBe(false)
  })
})

describe('the SDK transcript', () => {
  it('draws no element at all for a marker while the setting is off', () => {
    const { container } = render(<ChatMessageList messages={[marker]} running={false} />)
    expect(container.querySelector('[data-testid="section-marker-row"]')).toBeNull()
    expect(container.textContent).not.toContain('item-41')
  })

  it('draws the divider once the setting is on', () => {
    setShown(true)
    const { container } = render(<ChatMessageList messages={[marker]} running={false} />)
    const row = container.querySelector('[data-testid="section-marker-row"]')
    expect(row).not.toBeNull()
    expect(row!.textContent).toContain('End of section: item-41')
  })

  it('follows the setting live, without a remount', () => {
    const { container } = render(<ChatMessageList messages={[marker]} running={false} />)
    expect(container.querySelector('[data-testid="section-marker-row"]')).toBeNull()
    setShown(true)
    expect(container.querySelector('[data-testid="section-marker-row"]')).not.toBeNull()
  })

  it('follows the setting saved in another window', () => {
    const { container } = render(<ChatMessageList messages={[marker]} running={false} />)
    expect(container.querySelector('[data-testid="section-marker-row"]')).toBeNull()
    const stored = JSON.stringify({ ...loadChatConfig(), showSectionMarkers: true })
    act(() => {
      localStorage.setItem('mc-chat-config', stored)
      window.dispatchEvent(new StorageEvent('storage', {
        key: 'mc-chat-config',
        oldValue: null,
        newValue: stored,
        storageArea: localStorage,
      }))
    })
    expect(container.querySelector('[data-testid="section-marker-row"]')).not.toBeNull()
  })
})

describe('ChatPage', () => {
  function rowFor(m: ChatMessage, filteredSlots: unknown[] = []) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const fn = () => vi.fn()
    const p = {
      embedded: false, mode: '', popout: false, filteredSlots, connected: true, activeSlot: 'slot-a',
      voiceRecoverySlot: null, appToolCallIds: new Set(), mcpAppPanel: false, messages: [m], messagesRef: { current: [m] },
      slotRunning: false, toolDisclosure: {}, setToolDisclosureFor: fn(), slotState: 'idle', activityOpen: false,
      slotHasMore: false, slotOldestIndex: 0, cursorIsForActiveSlot: true, loadingOlder: false, chatConfig: loadChatConfig(),
      activeSlotRemoteBound: false, automationId: undefined, setAutomationOpen: fn(), handleArtifactOpen: vi.fn(async () => undefined),
      handleFileOpen: fn(), handleFolderOpen: fn(), handleOpenDiff: fn(), handleSubagentPanelOpen: fn(), sessionTitles: new Map(),
      handleFork: vi.fn(async () => false), highlightTs: null, selectSessionTab: fn(), linkPreviewsOn: false, socialShareOn: false,
      connectionsUiOn: false, planTaskId: '', showRefusedPress: fn(), decideRow: vi.fn(async () => undefined),
      revealAppInPanel: fn(), lastTextIdx: -1, regenerating: false, handleRegenerate: fn(), replacingMids: new Set<string>(), continuable: false, continuing: false,
      freshSession: { phase: 'idle' }, handleContinue: fn(), handleFreshSession: fn(), interrupted: false, openDefaultModelSetting: fn(),
      openKiroSignIn: fn(), openMemberCapabilities: fn(), openModelPickerFromError: fn(), openTurnLimitSetting: fn(), quoteWholeMessage: fn(),
      handleAsk: undefined, handleQuote: fn(), handleEditResend: fn(), editLast: null, farmPassRef: { current: false }, handleEditConsumed: fn(),
      renderUserContentCb: () => <span />, transcriptHot: false, toggleAct: fn(), handleSpeak: fn(), handleApplyPlan: vi.fn(async () => true),
      renderedDisplayItems: [], rowsShown: true, stableMsgKey: (x: ChatMessage) => String(x.ts), handleLoadEarlier: fn(), isPinned: () => false,
      handleJumpToQuote: fn(), handleTogglePinForMessage: fn(), handleSteerAction: fn(),
      steerActionPending: {}, steerActionRefusals: {}, steerActionRequestFailures: {},
    } as unknown as Parameters<typeof useTranscriptRendering>[0]
    const { result } = renderHook(() => useTranscriptRendering(p), { wrapper })
    const item: TurnItem = { kind: 'single', msg: m, idx: 0 }
    return render(<QueryClientProvider client={client}>{result.current.renderTurnItem(item, 0)}</QueryClientProvider>)
  }

  it('leaves the row empty, so its wrapper collapses, while the setting is off', () => {
    const { container } = rowFor(marker)
    const wrapper = container.querySelector('[data-content-column]')
    expect(wrapper).not.toBeNull()
    expect(wrapper!.className).toContain('empty:hidden')
    expect(wrapper!.childNodes.length).toBe(0)
  })

  it('never falls through to the assistant bubble while the setting is off', () => {
    const { container } = rowFor(marker)
    expect(container.textContent).toBe('')
    expect(container.querySelector('.msg-content')).toBeNull()
  })

  it('draws the divider once the setting is on', () => {
    setShown(true)
    const { container } = rowFor(marker)
    const row = container.querySelector('[data-testid="section-marker-row"]')
    expect(row).not.toBeNull()
    expect(row!.textContent).toContain('End of section: item-41')
  })

  it('hangs no fork marker under a marker row while the setting is off', () => {
    const fork = { key: 'child', title: 'Child', forked_from: 'dashboard:slot-a', fork_point_ts: marker.ts }
    expect(rowFor(marker, [fork]).container.querySelector('[data-testid="fork-point-marker"]')).toBeNull()
    cleanup()
    setShown(true)
    expect(rowFor(marker, [fork]).container.querySelector('[data-testid="fork-point-marker"]')).not.toBeNull()
  })
})

describe('the unread run', () => {
  const seen: ChatMessage = { role: 'assistant', content: 'closing reply', cls: '', ts: '2026-03-20T14:40:00Z' }
  const later: ChatMessage = { role: 'assistant', content: 'next reply', cls: '', ts: '2026-03-20T14:42:00Z' }
  const hidden = isSectionMarkerRow

  it('is empty when the only unseen row is a marker nobody draws', () => {
    expect(findUnreadRun([seen, marker], seen.ts!, hidden)).toBeNull()
    expect(findUnreadRun([seen, marker], seen.ts!)).toEqual({ startId: marker.ts, count: 1 })
  })

  it('starts on the first drawn row after an undrawn marker, and counts only drawn rows', () => {
    expect(findUnreadRun([seen, marker, later], seen.ts!, hidden)).toEqual({ startId: later.ts, count: 1 })
  })

  it('still finds a seen tail that is itself an undrawn marker', () => {
    expect(findUnreadRun([seen, marker, later], marker.ts!, hidden)).toEqual({ startId: later.ts, count: 1 })
  })

  it('draws no divider over a marker that heads the run while the setting is off, and both follow the setting', () => {
    const run = { startId: marker.ts!, count: 1 }
    const { container } = render(<ChatMessageList messages={[seen, marker]} running={false} unreadRun={run} />)
    const divider = () => container.querySelector(`[${UNREAD_DIVIDER_ATTR}]`)
    const row = () => container.querySelector('[data-testid="section-marker-row"]')
    expect(divider()).toBeNull()
    expect(row()).toBeNull()
    setShown(true)
    expect(divider()).not.toBeNull()
    expect(row()).not.toBeNull()
    setShown(false)
    expect(divider()).toBeNull()
    expect(row()).toBeNull()
  })
})
