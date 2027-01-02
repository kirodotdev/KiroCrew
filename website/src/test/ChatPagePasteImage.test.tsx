/**
 * Clipboard image paste at the PAGE level (issue #2489).
 *
 * ChatInput's paste handler funnels clipboard images into the SAME
 * onUploadFiles callback the file picker and drag-and-drop use — so every
 * constraint ChatPage.uploadFiles enforces (50 MB size cap, 20-file cap,
 * error banner) applies to a pasted image exactly as it does to a picked
 * one. These tests pin that funnel end-to-end through a mounted ChatPage:
 *  - a pasted image reaches api.uploadFiles (attach works)
 *  - an OVERSIZE pasted image is rejected with the same user-visible error
 *    a picked oversize file gets, and never reaches the server
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { setActiveSlot } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { clearSlotUploadFailures } from '../utils/slotUploadFailures'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: false, has_more: false, total: 1 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: ['/uploads/x.png'] }),
    // The composer pre-checks a paste against the served limit once this answers.
    dashboardConfig: vi.fn().mockResolvedValue({ upload_max_mb: 100 }),
    patchConfig: vi.fn().mockResolvedValue({}),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    createChatSlot: vi.fn().mockResolvedValue({ key: 'new-slot', title: 'new-slot', messages: 0, running: false }),
    setSlotColor: vi.fn().mockResolvedValue({ ok: true }),
    setSlotFolder: vi.fn().mockResolvedValue({ ok: true }),
    chatSlotProject: vi.fn().mockResolvedValue({ ok: true }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'

function makeStore(activeSlot: string, slots: { key: string; mode?: string }[]) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true, slots: slots.map(s => ({ key: s.key, messages: 1, running: false, mode: s.mode || '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot, messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false,
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

async function renderAndWaitForInput(store: ReturnType<typeof makeStore>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter><ChatPage /></MemoryRouter>
        </ThemeProvider>
      </Provider>
      </QueryClientProvider>,
    )
  })
  await waitFor(() => expect(screen.getByLabelText('Message input')).toBeTruthy())
}

/** Fire an image-only clipboard paste (the OS-screenshot clipboard shape). */
const pasteImage = (input: HTMLElement, file: File) =>
  fireEvent.paste(input, {
    clipboardData: {
      types: ['Files'],
      items: [{ kind: 'file', type: file.type, getAsFile: () => file }],
      getData: () => '',
    },
  })

/** A File whose reported size exceeds the served 100 MB cap without allocating it. */
function oversizeImage(): File {
  const f = new File(['px'], 'huge.png', { type: 'image/png' })
  Object.defineProperty(f, 'size', { value: 101 * 1024 * 1024 })
  return f
}

beforeEach(async () => {
  sessionStorage.clear()
  localStorage.clear()
  // Every test starts from the same served limit and upload answer, whatever
  // order the tests run in: a test that changed either must not decide another's.
  const { api } = await import('../api/client')
  vi.mocked(api.uploadFiles).mockReset().mockResolvedValue({ paths: ['/uploads/x.png'] } as never)
  vi.mocked(api.dashboardConfig).mockReset().mockResolvedValue({ upload_max_mb: 100 } as never)
})

afterEach(() => {
  vi.useRealTimers()
  clearSlotUploadFailures()
})

describe('ChatPage clipboard image paste', () => {
  it('funnels a pasted image into the same upload path as the picker', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.uploadFiles).mockClear()

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)

    const file = new File(['px'], 'screenshot.png', { type: 'image/png' })
    await act(async () => { pasteImage(screen.getByLabelText('Message input'), file) })

    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
    const sent = vi.mocked(api.uploadFiles).mock.calls[0][0]
    expect(sent).toHaveLength(1)
    expect(sent[0].name).toBe('screenshot.png')
  })

  it('rejects an OVERSIZE pasted image with the picker path error and never uploads it', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.uploadFiles).mockClear()

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))

    const big = oversizeImage()
    await act(async () => { pasteImage(screen.getByLabelText('Message input'), big) })

    // Exactly the file_over_upload_limit hint a picked oversize file produces —
    // resolved through the same i18n path the component uses, so the
    // surfaces cannot drift.
    const { i18nT } = await import('../i18n/t')
    const expected = i18nT('pages.chatPage.file_over_upload_limit', { name: 'huge.png', max: 100 })
    expect(expected).toContain('huge.png') // guard: key resolved, not echoed
    expect(expected).toContain('100 MB')
    await waitFor(() => expect(screen.getByText(expected)).toBeTruthy())
    expect(api.uploadFiles).not.toHaveBeenCalled()
  })

  it('offers Upload anyway for an oversize paste and sends it once, into the same chat', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.uploadFiles).mockClear()
    vi.mocked(api.patchConfig).mockClear()
    vi.mocked(api.dashboardConfig).mockResolvedValue({ upload_max_mb: 100, upload_anyway_max_mb: 512 } as never)
    try {
      const store = makeStore('slot-a', [{ key: 'slot-a' }])
      await renderAndWaitForInput(store)
      await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
      await new Promise(r => setTimeout(r, 0))

      const big = oversizeImage()
      await act(async () => { pasteImage(screen.getByLabelText('Message input'), big) })
      const anyway = await screen.findByRole('button', { name: 'Upload anyway' })
      expect(api.uploadFiles).not.toHaveBeenCalled()

      await act(async () => { fireEvent.click(anyway) })
      await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
      const [sent, , , opts] = vi.mocked(api.uploadFiles).mock.calls[0]
      expect(sent).toEqual([big])
      expect(opts).toEqual({ overLimit: true })
      // A one-off: the limit itself is not changed.
      expect(api.patchConfig).not.toHaveBeenCalled()
      expect(screen.queryByTestId('upload-anyway')).toBeNull()
    } finally {
      vi.mocked(api.dashboardConfig).mockResolvedValue({ upload_max_mb: 100 } as never)
    }
  })

  it('keeps a late oversize offer with the chat where the file was picked', async () => {
    const { api } = await import('../api/client')
    let resolveConfig!: (value: { upload_max_mb: number; upload_anyway_max_mb: number }) => void
    const config = new Promise<{ upload_max_mb: number; upload_anyway_max_mb: number }>(resolve => { resolveConfig = resolve })
    vi.mocked(api.dashboardConfig).mockReturnValue(config as never)

    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalledTimes(1))

    const big = oversizeImage()
    await act(async () => { pasteImage(screen.getByLabelText('Message input'), big) })
    expect(screen.getByRole('button', { name: 'Cancel uploading huge.png' })).toBeTruthy()
    expect(api.uploadFiles).not.toHaveBeenCalled()

    act(() => { store.dispatch(setActiveSlot('slot-b')) })
    await act(async () => {
      resolveConfig({ upload_max_mb: 100, upload_anyway_max_mb: 512 })
      await config
      await Promise.resolve()
    })
    expect(screen.queryByRole('button', { name: 'Upload anyway' })).toBeNull()

    act(() => { store.dispatch(setActiveSlot('slot-a')) })
    const anyway = await screen.findByRole('button', { name: 'Upload anyway' })
    const { i18nT } = await import('../i18n/t')
    expect(screen.getByText(i18nT('pages.chatPage.file_over_upload_limit', { name: 'huge.png', max: 100 }))).toBeTruthy()

    await act(async () => { fireEvent.click(anyway) })
    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
    const [sent, , , opts] = vi.mocked(api.uploadFiles).mock.calls[0]
    expect(sent).toEqual([big])
    expect(opts).toEqual({ overLimit: true })
  })

  it('keeps an unavailable limit notice out of the chat switched to during the wait', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.dashboardConfig).mockReturnValue(new Promise(() => {}) as never)

    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalledTimes(1))
    vi.useFakeTimers()

    const file = new File(['px'], 'screenshot.png', { type: 'image/png' })
    await act(async () => { pasteImage(screen.getByLabelText('Message input'), file) })
    expect(api.uploadFiles).not.toHaveBeenCalled()
    act(() => { store.dispatch(setActiveSlot('slot-b')) })

    await act(async () => { await vi.advanceTimersByTimeAsync(5_000) })
    expect(api.uploadFiles).toHaveBeenCalledTimes(1)
    const { i18nT } = await import('../i18n/t')
    expect(screen.queryByText(i18nT('pages.chatPage.upload_limit_unavailable'))).toBeNull()
  })

  it('says nothing about unread limits when every file was cancelled during the wait', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.dashboardConfig).mockReturnValue(new Promise(() => {}) as never)

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalledTimes(1))
    vi.useFakeTimers()

    const file = new File(['px'], 'screenshot.png', { type: 'image/png' })
    await act(async () => { pasteImage(screen.getByLabelText('Message input'), file) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Cancel uploading screenshot.png' })) })

    await act(async () => { await vi.advanceTimersByTimeAsync(5_000) })
    expect(api.uploadFiles).not.toHaveBeenCalled()
    const { i18nT } = await import('../i18n/t')
    expect(screen.queryByText(i18nT('pages.chatPage.upload_limit_unavailable'))).toBeNull()
  })

  it('refuses the reported 512.02 MB recording before sending it, naming 512 MB', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.uploadFiles).mockClear()
    vi.mocked(api.dashboardConfig).mockResolvedValue({ upload_max_mb: 100, video_upload_max_mb: 512, video_upload_anyway_max_mb: 4096 } as never)
    try {
      const store = makeStore('slot-a', [{ key: 'slot-a' }])
      await renderAndWaitForInput(store)
      await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
      await new Promise(r => setTimeout(r, 0))

      const video = new File(['x'], 'GMT-recording.mp4', { type: 'video/mp4' })
      Object.defineProperty(video, 'size', { value: 536_892_409 })
      await act(async () => { pasteImage(screen.getByLabelText('Message input'), video) })
      const { i18nT } = await import('../i18n/t')
      await waitFor(() => expect(screen.getByText(i18nT('pages.chatPage.file_over_upload_limit', { name: 'GMT-recording.mp4', max: 512 }))).toBeTruthy())
      expect(screen.getByRole('button', { name: 'Upload anyway' })).toBeTruthy()
      expect(api.uploadFiles).not.toHaveBeenCalled()
    } finally {
      vi.mocked(api.dashboardConfig).mockResolvedValue({ upload_max_mb: 100 } as never)
    }
  })
})
