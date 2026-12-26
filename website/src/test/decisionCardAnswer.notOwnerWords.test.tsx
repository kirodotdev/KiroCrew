/**
 * A delivered decision card's answer row is the gateway's words for the card, not
 * the owner's own typed message (`utils/decisionCardAnswer`). None of the doors that
 * hand a sent row back for a second send offers it: ↑ recall, a pin's "Put in
 * composer", ⌘↑ edit-last and the row's Edit. The server refuses its edit-resend too.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import type { ReactNode } from 'react'

vi.mock('../hooks/useChatPins', () => ({
  useChatPins: () => ({
    pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false,
    pinMessage: vi.fn(async () => undefined), unpinMessage: vi.fn(async () => undefined), unpinById: vi.fn(async () => undefined), refresh: vi.fn(),
  }),
}))
vi.mock('../hooks/usePanelTabs', async (orig) => ({ ...(await orig<typeof import('../hooks/usePanelTabs')>()), openPanelView: vi.fn() }))

import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import { useTranscriptPins } from '../pages/chat/page/transcriptPins'
import { promptHistoryFromMessages } from '../components/composerPromptHistory'

type Props = Parameters<typeof useTranscriptPins>[0]

const owner = (ts: string, content: string) =>
  ({ role: 'user', content, ts, cls: '', meta: { mid: `m-${ts}` } }) as unknown as ChatMessage
const cardAnswer = (ts: string, content: string) =>
  ({ role: 'user', content, ts, cls: '', meta: { mid: `m-${ts}`, decisionCardId: 'card-1' } }) as unknown as ChatMessage
const rows = (messages: ChatMessage[]): DisplayItem[] => messages.map((m, idx) => ({ kind: 'single', msg: m, idx }))

function withQueryClient() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

function props(messages: ChatMessage[]): Props {
  return {
    embedded: false, dispatch: vi.fn() as never, isMobile: false, activeSlot: 'slot-a', messages,
    messagesRef: { current: messages }, slotRunning: false, splitMode: false, crewWindow: null, slotHasMore: false, slotOldestIndex: 0,
    cursorIsForActiveSlot: true, loadingOlder: false, activeViewIsBoundedPage: false, isWelcomeState: false, activeSlotRemoteBound: false,
    scrollerRef: { current: null }, search: { isOpen: false } as never, navToDisplayIndex: vi.fn(), navToMessage: vi.fn(() => true), pinnedJumpChrome: () => 0,
    scrollToPinnedPrompt: vi.fn(), markStep: vi.fn(), markJump: vi.fn(), splitFeatureEnabled: false, regenerating: false, setEditLast: vi.fn(),
    editSeqRef: { current: 0 }, renderedDisplayItems: rows(messages), renderedTranscript: { messages, displayItems: rows(messages) },
    rowsTrailList: false, insertIntoComposer: vi.fn(),
    rowOfMessage: vi.fn((m: ChatMessage) => messages.indexOf(m)),
  } as Props
}

const messages = [owner('t1', 'my own words'), cardAnswer('t2', '[Ship it?] Yes')]

beforeEach(() => { vi.clearAllMocks() })

describe("a delivered decision card's answer is never the owner's to send again", () => {
  it('↑ recall skips it and offers the owner\'s own prompt', () => {
    expect(promptHistoryFromMessages(messages).map(p => p.text)).toEqual(['my own words'])
  })

  it("a pin's Put in composer jumps to it but leaves the composer alone", () => {
    const p = props(messages)
    const { result } = renderHook(() => useTranscriptPins(p), { wrapper: withQueryClient() })
    act(() => { result.current.handlePutPinInComposer('t2', 'm-t2') })
    expect(p.insertIntoComposer).not.toHaveBeenCalled()
    act(() => { result.current.handlePutPinInComposer('t1', 'm-t1') })
    expect(p.insertIntoComposer).toHaveBeenCalledWith('my own words')
  })

  it('⌘↑ edit-last passes over it to the owner\'s newest own row', () => {
    const p = props(messages)
    const { result } = renderHook(() => useTranscriptPins(p), { wrapper: withQueryClient() })
    act(() => { result.current.handleEditLastRequest() })
    expect(p.setEditLast).toHaveBeenCalledWith(expect.objectContaining({ ts: 't1', index: 0 }))
  })

  it("the row's Edit is withheld on it", () => {
    // The transcript's virtualizer mounts no rows under jsdom (see ChatPage.remoteBoundGates).
    const here = dirname(fileURLToPath(import.meta.url))
    const src = readFileSync(resolve(here, '../pages/chat/page/transcriptRendering.tsx'), 'utf8')
    expect(src).toMatch(/canEdit=\{[^}]*mayEdit\(editViewer, [^}]*\) && !answersDecisionCard\(m\.meta\)\}/)
  })
})
