import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

/* #5707: a server-refused upload (unsupported type, signature mismatch,
 * over-cap) resolves as `{ paths: [], error }` — api.uploadFiles does NOT
 * throw — so ChatPane's upload mutation used to land in onSuccess, find no
 * paths, and do nothing: the spinner stopped and the user saw no attachment
 * and no message. ChatPane now surfaces res.error the way ChatPage does, and
 * reports its client-side refusals too. No silent refusal path is left. */

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    dashboardConfig: vi.fn().mockResolvedValue({ upload_max_mb: 100 }),
    patchConfig: vi.fn().mockResolvedValue({}),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
    chatSlotAgent: vi.fn().mockResolvedValue(undefined),
  },
  SEARCH_MIN_CHARS: 2,
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }, { name: 'reviewer' }], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import { api } from '../api/client'
import { handOverComposerUploads } from '../utils/composerSendHolds'

function makeStore(slotKey: string) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: slotKey, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

function renderPane(slotKey: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = makeStore(slotKey)
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatPane slotKey={slotKey} />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  // Every test starts from the same served limit and upload answer: clearAllMocks
  // keeps implementations, so a test that left the config answering `{}` (no
  // limit) or a pending promise would otherwise decide what a later test sees.
  ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockReset().mockResolvedValue({ upload_max_mb: 100 })
  ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockReset().mockResolvedValue({ paths: [] })
})

describe('ChatPane upload — a refused upload is surfaced, not silent (#5707)', () => {
  it('renders the server error when uploadFiles resolves { paths: [], error }', async () => {
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      paths: [], error: 'Unsupported file type: application/x-msdownload',
    })
    const { container } = renderPane('pane-refused')
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['x'], 'evil.exe', { type: 'application/x-msdownload' })
    Object.defineProperty(fileInput, 'files', { value: [file] })
    fireEvent.change(fileInput)

    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
    // Before the fix this text never appeared — onSuccess ignored res.error.
    await waitFor(() =>
      expect(screen.getByText(/Unsupported file type: application\/x-msdownload/)).toBeInTheDocument(),
    )
  })

  it('renders the pane\'s connectivity copy when the upload fetch rejects (onError path)', async () => {
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const { container } = renderPane('pane-threw')
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['x'], 'clip.png', { type: 'image/png' })
    Object.defineProperty(fileInput, 'files', { value: [file] })
    fireEvent.change(fileInput)

    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
    // A transport reject must not leak "Failed to fetch" to the user, and must
    // not claim a size ceiling either.
    await waitFor(() => expect(screen.getByText(/Connection error/i)).toBeInTheDocument())
    expect(screen.queryByText(/Failed to fetch/)).not.toBeInTheDocument()
    expect(screen.queryByText(/\d+ MB/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /dismiss/i })).toBeInTheDocument()
  })

  it('passes a non-transport error\'s own message through (resize / session expiry)', async () => {
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('Session expired'))
    const { container } = renderPane('pane-threw-msg')
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['x'], 'clip.png', { type: 'image/png' })
    Object.defineProperty(fileInput, 'files', { value: [file] })
    fireEvent.change(fileInput)

    await waitFor(() => expect(screen.getByText(/Session expired/)).toBeInTheDocument())
  })

  it('reports a >20-file drop as a hint without calling the server', async () => {
    const { container } = renderPane('pane-toomany')
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const files = Array.from({ length: 21 }, (_, i) => new File(['x'], `f${i}.png`, { type: 'image/png' }))
    Object.defineProperty(fileInput, 'files', { value: files })
    fireEvent.change(fileInput)

    // This guard used to `return` silently: 21 files vanished with no message.
    await waitFor(() => expect(screen.getByText(/Too many files/i)).toBeInTheDocument())
    expect(api.uploadFiles).not.toHaveBeenCalled()
  })

  it('reports an oversized document', async () => {
    const bigDoc = new File(['x'], 'huge.png', { type: 'image/png' })
    Object.defineProperty(bigDoc, 'size', { value: 101 * 1024 * 1024 })
    const { container } = renderPane('pane-bigdoc')
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    Object.defineProperty(fileInput, 'files', { value: [bigDoc] })
    fireEvent.change(fileInput)

    // The gateway served 100 MB, the true ceiling for a document, so the
    // message can state it, and names the way to get the file in anyway.
    await waitFor(() => expect(screen.getByText('huge.png is larger than the 100 MB upload limit.')).toBeInTheDocument())
    expect(api.uploadFiles).not.toHaveBeenCalled()
  })

  it('leaves a video to the server when the gateway serves no video limit', async () => {
    // An older gateway serves only `upload_max_mb`: the document limit is not
    // a video's, so the recording goes up and the server's 413 names its cap.
    const bigVideo = new File(['x'], 'screencap.mp4', { type: 'video/mp4' })
    Object.defineProperty(bigVideo, 'size', { value: 600 * 1024 * 1024 })
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      paths: [], error: 'Video exceeds the 512 MB limit',
    })
    const { container } = renderPane('pane-bigvideo')
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    Object.defineProperty(fileInput, 'files', { value: [bigVideo] })
    fireEvent.change(fileInput)
    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByText(/Video exceeds the 512 MB limit/)).toBeInTheDocument())
    expect(screen.queryByText(/upload limit/)).not.toBeInTheDocument()
  })

  describe('with the video limit and the Upload anyway ceilings served', () => {
    const served = { upload_max_mb: 100, video_upload_max_mb: 512, upload_anyway_max_mb: 512, video_upload_anyway_max_mb: 4096 }
    beforeEach(() => {
      ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue(served)
    })
    afterEach(() => {
      ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue({ upload_max_mb: 100 })
    })

    async function pick(key: string, file: File) {
      const view = renderPane(key)
      await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
      await new Promise(r => setTimeout(r, 0))
      const fileInput = view.container.querySelector('input[type="file"]') as HTMLInputElement
      Object.defineProperty(fileInput, 'files', { value: [file] })
      fireEvent.change(fileInput)
      return view
    }
    function sized(name: string, type: string, mb: number) {
      const file = new File(['x'], name, { type })
      Object.defineProperty(file, 'size', { value: mb * 1024 * 1024 })
      return file
    }

    it('refuses a video over its own limit before sending any of it', async () => {
      // The reported case: a 512.02 MB recording used to upload in full, then
      // fail on the server's 413.
      const video = new File(['x'], 'GMT-recording.mp4', { type: 'video/mp4' })
      Object.defineProperty(video, 'size', { value: 536_892_409 })
      await pick('pane-video-over', video)
      await waitFor(() => expect(screen.getByTestId('chat-pane-upload-hint')).toHaveTextContent('GMT-recording.mp4 is larger than the 512 MB upload limit.'))
      expect(api.uploadFiles).not.toHaveBeenCalled()
    })

    it('holds a video to the video limit, not the document limit', async () => {
      await pick('pane-video-ok', sized('demo.mov', 'video/quicktime', 150))
      await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
      expect(screen.queryByText(/upload limit/)).not.toBeInTheDocument()
    })

    it('sends the same file once past the limit on Upload anyway, changing no setting', async () => {
      const video = sized('screencap.mp4', 'video/mp4', 513)
      await pick('pane-anyway', video)
      const anyway = await screen.findByRole('button', { name: 'Upload anyway' })
      expect(api.uploadFiles).not.toHaveBeenCalled()
      fireEvent.click(anyway)
      await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
      const [sent, , , opts] = (api.uploadFiles as ReturnType<typeof vi.fn>).mock.calls[0]
      expect(sent).toEqual([video])
      expect(opts).toEqual({ overLimit: true })
      expect(api.patchConfig).not.toHaveBeenCalled()
      // The hint and its button go once the file is on its way.
      expect(screen.queryByTestId('chat-pane-upload-hint')).not.toBeInTheDocument()
      expect(screen.queryByTestId('chat-pane-upload-anyway')).not.toBeInTheDocument()
    })

    it('sends an ordinary pick without the over-limit flag', async () => {
      await pick('pane-plain', sized('notes.txt', 'text/plain', 1))
      await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
      expect((api.uploadFiles as ReturnType<typeof vi.fn>).mock.calls[0][3]).toEqual({ overLimit: false })
    })

    it('offers no Upload anyway for a file past what it can accept', async () => {
      await pick('pane-past-ceiling', sized('disk.zip', 'application/zip', 600))
      await waitFor(() => expect(screen.getByTestId('chat-pane-upload-hint')).toHaveTextContent('disk.zip is larger than 512 MB, the most that can be uploaded here.'))
      expect(screen.queryByTestId('chat-pane-upload-anyway')).not.toBeInTheDocument()
      expect(api.uploadFiles).not.toHaveBeenCalled()
    })

    it('withdraws Upload anyway when the hint is dismissed', async () => {
      await pick('pane-anyway-dismiss', sized('screencap.mp4', 'video/mp4', 513))
      await screen.findByTestId('chat-pane-upload-anyway')
      fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
      expect(screen.queryByTestId('chat-pane-upload-anyway')).not.toBeInTheDocument()
    })
  })

  it('pre-checks against the gateway-served upload_max_mb and names it', async () => {
    ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue({ upload_max_mb: 200 })
    try {
      // 150 MB: over the old fixed 50 MB line and the 100 MB default, under the
      // configured 200 -- reaches the server.
      const okZip = new File(['x'], 'project.zip', { type: 'application/zip' })
      Object.defineProperty(okZip, 'size', { value: 150 * 1024 * 1024 })
      const first = renderPane('pane-cfg-ok')
      await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
      // Let the config query settle before the pick, as a real user would.
      await new Promise(r => setTimeout(r, 0))
      let fileInput = first.container.querySelector('input[type="file"]') as HTMLInputElement
      Object.defineProperty(fileInput, 'files', { value: [okZip] })
      ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockClear()
      fireEvent.change(fileInput)
      await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
      first.unmount()

      const bigZip = new File(['x'], 'game.zip', { type: 'application/zip' })
      Object.defineProperty(bigZip, 'size', { value: 250 * 1024 * 1024 })
      const second = renderPane('pane-cfg-big')
      await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
      await new Promise(r => setTimeout(r, 0))
      fileInput = second.container.querySelector('input[type="file"]') as HTMLInputElement
      Object.defineProperty(fileInput, 'files', { value: [bigZip] })
      ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockClear()
      fireEvent.change(fileInput)
      await waitFor(() => expect(screen.getByText('game.zip is larger than the 200 MB upload limit.')).toBeInTheDocument())
      // A pre-check refusal is a validation hint (nothing was sent), not a
      // failure: it renders as a status notice, never through the error banner.
      expect(screen.getByTestId('chat-pane-upload-hint')).toHaveAttribute('role', 'status')
      expect(screen.getByTestId('chat-pane-upload-hint')).toHaveTextContent(/200 MB upload limit/)
      expect(screen.queryByTestId('chat-pane-upload-error')).not.toBeInTheDocument()
      expect(api.uploadFiles).not.toHaveBeenCalled()
    } finally {
      ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue({ upload_max_mb: 100 })
    }
  })

  it('waits for the config before sending an early drop, then checks it', async () => {
    let release: (v: unknown) => void = () => {}
    ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockReturnValue(new Promise(r => { release = r }))
    try {
      const zip = new File(['x'], 'early.zip', { type: 'application/zip' })
      Object.defineProperty(zip, 'size', { value: 150 * 1024 * 1024 })
      const { container } = renderPane('pane-cfg-pending')
      const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
      Object.defineProperty(fileInput, 'files', { value: [zip] })
      ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockClear()
      fireEvent.change(fileInput)
      // No figure is known yet, so nothing is sent: an unchecked file could
      // upload in full only to be refused. The file shows as waiting meanwhile.
      await screen.findByTestId('composer-upload-chip')
      expect(api.uploadFiles).not.toHaveBeenCalled()
      await act(async () => { release({ upload_max_mb: 100 }) })
      await waitFor(() => expect(screen.getByTestId('chat-pane-upload-hint')).toHaveTextContent('early.zip is larger than the 100 MB upload limit.'))
      expect(api.uploadFiles).not.toHaveBeenCalled()
    } finally {
      release({ upload_max_mb: 100 })
      ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue({})
    }
  })

  it('leaves a file cancelled while the config loads out of the check and Upload anyway', async () => {
    let release: (v: unknown) => void = () => {}
    ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockReturnValue(new Promise(r => { release = r }))
    try {
      const kept = new File(['x'], 'kept.zip', { type: 'application/zip' })
      Object.defineProperty(kept, 'size', { value: 150 * 1024 * 1024 })
      const dropped = new File(['x'], 'dropped.zip', { type: 'application/zip' })
      Object.defineProperty(dropped, 'size', { value: 160 * 1024 * 1024 })
      const { container } = renderPane('pane-cfg-cancel')
      const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
      Object.defineProperty(fileInput, 'files', { value: [kept, dropped] })
      ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockClear()
      fireEvent.change(fileInput)
      fireEvent.click(await screen.findByRole('button', { name: 'Cancel uploading dropped.zip' }))
      await act(async () => { release({ upload_max_mb: 100, upload_anyway_max_mb: 512 }) })
      await waitFor(() => expect(screen.getByTestId('chat-pane-upload-hint')).toHaveTextContent('kept.zip is larger than the 100 MB upload limit.'))
      expect(screen.getByTestId('chat-pane-upload-hint')).not.toHaveTextContent('dropped.zip')
      fireEvent.click(screen.getByRole('button', { name: 'Upload anyway' }))
      await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
      expect((api.uploadFiles as ReturnType<typeof vi.fn>).mock.calls[0][0]).toEqual([kept])
    } finally {
      release({ upload_max_mb: 100 })
      ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue({})
    }
  })

  it('gives a late size refusal and its Upload anyway to the pane mounted for the chat a memory-mode switch made', async () => {
    let release: (v: unknown) => void = () => {}
    ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockReturnValue(new Promise(r => { release = r }))
    try {
      const zip = new File(['x'], 'switched.zip', { type: 'application/zip' })
      Object.defineProperty(zip, 'size', { value: 150 * 1024 * 1024 })
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const store = makeStore('pane-before')
      // SessionGridView keys a pane by its chat, so the replacement chat a
      // memory-mode switch makes gets a new pane in the old one's place.
      const tree = (slot: string) => (
        <Provider store={store}>
          <QueryClientProvider client={qc}>
            <ThemeProvider>
              <MemoryRouter>
                <ChatPane key={slot} slotKey={slot} />
              </MemoryRouter>
            </ThemeProvider>
          </QueryClientProvider>
        </Provider>
      )
      const { container, rerender } = render(tree('pane-before'))
      const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
      Object.defineProperty(fileInput, 'files', { value: [zip] })
      ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockClear()
      fireEvent.change(fileInput)
      await screen.findByTestId('composer-upload-chip')
      // The switch hands the waiting upload and its Send hold to the new chat.
      handOverComposerUploads('pane-before', 'pane-after')
      rerender(tree('pane-after'))
      await act(async () => { release({ upload_max_mb: 100, upload_anyway_max_mb: 512 }) })
      await waitFor(() => expect(screen.getByTestId('chat-pane-upload-hint')).toHaveTextContent('switched.zip is larger than the 100 MB upload limit.'))
      expect(screen.queryByTestId('composer-upload-chip')).not.toBeInTheDocument()
      expect(api.uploadFiles).not.toHaveBeenCalled()
      fireEvent.click(screen.getByRole('button', { name: 'Upload anyway' }))
      await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
      expect((api.uploadFiles as ReturnType<typeof vi.fn>).mock.calls[0][0]).toEqual([zip])
    } finally {
      release({ upload_max_mb: 100 })
      ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue({})
    }
  })

  it('leaves an unknown limit to the server, and names a failed read only beside an upload', async () => {
    // A failed settings read and an answer without a usable figure both mean
    // no limit is known here, so the file goes to the server, whose 413 names
    // its limit. Nothing is shown before an upload: a notice would sit in every
    // pane whether or not anyone uploads. A failed read is reported as an
    // error next to the attempt it affects; an answer without a figure is not
    // a failure and shows nothing.
    for (const [key, answer, failed] of [
      ['pane-cfg-failed', () => Promise.reject(new Error('HTTP 502')), true],
      ['pane-cfg-nofigure', () => Promise.resolve({}), false],
    ] as const) {
      ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockImplementation(answer)
      try {
        const zip = new File(['x'], 'big.zip', { type: 'application/zip' })
        Object.defineProperty(zip, 'size', { value: 150 * 1024 * 1024 })
        const { container, unmount } = renderPane(key)
        await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
        await new Promise(r => setTimeout(r, 0))
        expect(screen.queryByText(/size limit/i)).not.toBeInTheDocument()
        const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
        Object.defineProperty(fileInput, 'files', { value: [zip] })
        ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockClear()
        fireEvent.change(fileInput)
        await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
        expect(screen.queryByText(/upload limit/)).not.toBeInTheDocument()
        if (failed) {
          const banner = await screen.findByTestId('chat-pane-upload-error')
          expect(banner).toHaveTextContent("The upload size limit did not load. The server checks each file's size instead.")
          expect(banner).not.toHaveTextContent('HTTP 502')
          // Theme overlays and the guide panel keep clear of the composer's notices.
          expect(banner.closest('[data-guide-keep-clear]')).not.toBeNull()
        } else {
          expect(screen.queryByText(/size limit/i)).not.toBeInTheDocument()
        }
        unmount()
      } finally {
        ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockReset()
        ;(api.dashboardConfig as ReturnType<typeof vi.fn>).mockResolvedValue({ upload_max_mb: 100 })
      }
    }
  })

  it('clears a previous refusal on the next attempt, so it cannot misattribute', async () => {
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ paths: [], error: 'Unsupported file type' })
    const { container } = renderPane('pane-stale')
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const bad = new File(['x'], 'evil.exe', { type: 'application/x-msdownload' })
    Object.defineProperty(fileInput, 'files', { value: [bad], configurable: true })
    fireEvent.change(fileInput)
    await waitFor(() => expect(screen.getByText(/Unsupported file type/)).toBeInTheDocument())

    // A SUCCEEDING upload is the case nothing else clears: onSuccess appends
    // paths and sets no message, so without the clear at entry the previous
    // refusal keeps standing over a completed attach.
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ paths: ['/tmp/ok.png'] })
    const ok = new File(['x'], 'ok.png', { type: 'image/png' })
    Object.defineProperty(fileInput, 'files', { value: [ok], configurable: true })
    fireEvent.change(fileInput)

    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByText(/Unsupported file type/)).not.toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /dismiss/i })).not.toBeInTheDocument()
  })

  it('shows no error banner on a successful upload', async () => {
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ paths: ['/tmp/ok.png'] })
    const { container } = renderPane('pane-ok')
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['x'], 'ok.png', { type: 'image/png' })
    Object.defineProperty(fileInput, 'files', { value: [file] })
    fireEvent.change(fileInput)

    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: /dismiss/i })).not.toBeInTheDocument()
  })
})
