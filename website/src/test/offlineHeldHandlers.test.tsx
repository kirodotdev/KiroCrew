/**
 * The handlers behind gateway actions refuse while an embedded pane is offline,
 * even when the press reaches them (a menu or field left open, a shortcut, a
 * capture finishing): a steer take-back stores no pending record, a folder
 * move does not move the row, Read aloud asks for nothing, the Close Session
 * chord closes nothing, a typed tag name is kept, a finished screen crop
 * stays open instead of being dropped (and uploads when the link is back), and
 * Web Preview's crop asks for no screen share.
 */
import { createElement, type ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const apiMocks = vi.hoisted(() => ({
  retractSteer: vi.fn(),
  setSlotFolder: vi.fn(),
  voiceSynthesize: vi.fn(),
  createChatTag: vi.fn(),
  chatTags: vi.fn(),
  dashboardConfig: vi.fn(),
  uploadFiles: vi.fn(),
}))
vi.mock('../api/client', () => ({ SEARCH_MIN_CHARS: 2, api: new Proxy(apiMocks as Record<string, unknown>, {
  get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue({})),
}) }))
const closeSessionForUndo = vi.hoisted(() => vi.fn())
vi.mock('../lib/closedSessionUndo', async orig => ({ ...await orig<typeof import('../lib/closedSessionUndo')>(), closeSessionForUndo }))

import { store } from '../store'
import { createTestStore, renderHookWithProviders } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { useSteerRetract } from '../hooks/useSteerRetract'
import { useMoveSlotToFolder } from '../hooks/useMoveSlotToFolder'
import { speakReply } from '../pages/chat/speakReply'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import TagManagerList from '../components/TagManagerList'
import { useChatPageResourcesController } from '../pages/chat/useChatPageResourcesController'
import { offlineUploadHint } from '../lib/offlineReading'
import { PREVIEW_SNIP_EVENT } from '../components/WebPreviewPanel'
import { ThemeProvider } from '../hooks/useTheme'
import type { ChatMessage } from '../types'
import type { RootState } from '../store'

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  apiMocks.retractSteer.mockResolvedValue({})
  apiMocks.setSlotFolder.mockResolvedValue({})
  apiMocks.voiceSynthesize.mockResolvedValue({})
  apiMocks.createChatTag.mockResolvedValue({ ok: true })
  apiMocks.chatTags.mockResolvedValue([])
  apiMocks.dashboardConfig.mockResolvedValue({})
  apiMocks.uploadFiles.mockResolvedValue({ paths: ['/tmp/crop.png'] })
  act(() => { store.dispatch(sseConnected()) })
})

/** Lets a started mutation reach its request. */
const settle = () => act(async () => { await new Promise(r => setTimeout(r, 0)) })

/** The app store reads offline: handlers that read it when they run. */
const dropAppStore = () => act(() => { store.dispatch(sseDisconnected()) })

describe('gateway handlers refuse offline', () => {
  it('stores no steer take-back while offline', () => {
    const steer = { role: 'user', content: 'go left', cls: 'msg msg-u', ts: '2026-12-26T06:00:00Z', meta: { steer: true, mid: 'm-1', steerRetract: true } } as unknown as ChatMessage
    const wrapper = ({ children }: { children: ReactNode }) => createElement(Provider, { store, children })
    const { result } = renderHook(() => useSteerRetract({ slot: 'chat-1', messages: [steer], slotRunning: true, restoreDraft: vi.fn() }), { wrapper })
    dropAppStore()
    act(() => { result.current.onSteerAction('m-1', 'queue') })
    expect(apiMocks.retractSteer).not.toHaveBeenCalled()
    expect(result.current.pending).toEqual({})
  })

  it('moves no session to a folder while offline', async () => {
    const { result } = renderHookWithProviders(() => useMoveSlotToFolder(), { store })
    dropAppStore()
    act(() => { result.current('chat-1', 'work') })
    await settle()
    expect(apiMocks.setSlotFolder).not.toHaveBeenCalled()
  })

  it('starts no reading aloud while offline', () => {
    dropAppStore()
    speakReply(store.dispatch, 'chat-1', 'hello')
    expect(apiMocks.voiceSynthesize).not.toHaveBeenCalled()
  })

  it('closes no session from the chord while offline, and closes it once back', () => {
    const local = createTestStore({
      dashboard: { slots: [{ key: 'a', title: 'A', messages: 1, running: false }, { key: 'b', title: 'B', messages: 1, running: false }] } as unknown as RootState['dashboard'],
      chat: { activeSlot: 'a', slotHistory: [] } as unknown as RootState['chat'],
    })
    renderHookWithProviders(() => useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() }), { store: local })
    const press = () => act(() => { document.dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyW', altKey: true, shiftKey: true, cancelable: true, bubbles: true })) })
    act(() => { local.dispatch(sseConnected()); local.dispatch(sseDisconnected()) })
    press()
    expect(closeSessionForUndo).not.toHaveBeenCalled()
    act(() => { local.dispatch(sseConnected()) })
    press()
    expect(closeSessionForUndo).toHaveBeenCalledTimes(1)
  })

  it('keeps a typed tag name and creates nothing on Enter while offline', async () => {
    const local = createTestStore({})
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(<QueryClientProvider client={qc}><Provider store={local}><TagManagerList mode="manage" /></Provider></QueryClientProvider>)
    act(() => { local.dispatch(sseConnected()); local.dispatch(sseDisconnected()) })
    const input = screen.getByTestId('tag-create') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'Gamma' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await settle()
    expect(apiMocks.createChatTag).not.toHaveBeenCalled()
    expect(input.value).toBe('Gamma')
  })

  it('keeps a finished screen crop open when its upload is refused offline', () => {
    const { result, setSnipFrame, setUploadHint } = renderResources()
    act(() => { store.dispatch(sseConnected()) })
    // The overlay holds the callback it was given when the crop was released;
    // the link drops while the PNG encodes, so that callback is the online one.
    const boundAtRelease = result.current.handleSnipComplete
    dropAppStore()
    setSnipFrame.mockClear()
    act(() => { boundAtRelease(new File(['png'], 'crop.png', { type: 'image/png' })) })
    expect(setSnipFrame).not.toHaveBeenCalled()
    expect(setUploadHint).toHaveBeenLastCalledWith(offlineUploadHint())
  })

  it('uploads a crop released offline when the link is back before it encodes', async () => {
    const { result, setSnipFrame } = renderResources()
    dropAppStore()
    const boundAtRelease = result.current.handleSnipComplete
    act(() => { store.dispatch(sseConnected()) })
    act(() => { boundAtRelease(new File(['png'], 'crop.png', { type: 'image/png' })) })
    await settle()
    expect(apiMocks.uploadFiles).toHaveBeenCalledTimes(1)
    expect(setSnipFrame).toHaveBeenLastCalledWith(null)
  })

  it('asks for no screen share from Web Preview crop while offline', () => {
    const { setUploadHint } = renderResources()
    dropAppStore()
    act(() => { window.dispatchEvent(new Event(PREVIEW_SNIP_EVENT)) })
    expect(setUploadHint).toHaveBeenLastCalledWith(offlineUploadHint())
  })
})

/** The resources controller on the app store, as the page it serves uses it. */
function renderResources() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, createElement(Provider, { store }, createElement(ThemeProvider, null, children)))
  const ref = <T,>(current: T) => ({ current })
  const setSnipFrame = vi.fn(); const setUploadHint = vi.fn(); const noop = vi.fn()
  const props = {
    activeSlot: 'chat-1', activeSlotRef: ref<string | null>('chat-1'), messages: [], slotLoading: false,
    dispatch: noop as never, queryClient, showActionError: noop,
    composer: {
      inputRef: ref(''), setInput: noop, drafts: ref({}), currentProjectRef: ref(undefined),
      voiceCaretRef: ref(null), voicePendingCaretRef: ref(null), saveDrafts: noop, composerLockedRef: ref(false),
    },
    capture: { setUploading: noop, setUploadError: noop, setUploadHint, setResizedInfo: noop, snipSlotRef: ref('chat-1'), setSnipFrame },
  } as unknown as Parameters<typeof useChatPageResourcesController>[0]
  const { result } = renderHook(() => useChatPageResourcesController(props), { wrapper })
  return { result, setSnipFrame, setUploadHint }
}
