import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setBusySendDefault } from '../components/BusySendButton'
import { render, screen, act, fireEvent, waitFor } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockGet = vi.fn()
const mockPost = vi.fn()
const mockRaw = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost, raw: mockRaw }),
  useAppInfo: () => ({ name: 'host', version: '0', permissions: { api: [], events: [] } }),
}))

vi.mock('../app-sdk/ChatMessageList', () => ({
  default: () => <div data-testid="chat-message-list" />,
}))

import ChatEmbed from '../app-sdk/ChatEmbed'
import { AppSdkContext, type AppSdkContextValue } from '../app-sdk/scopedApi'
import { EMBED_UPLOAD_PATH } from '../app-sdk/useEmbedAttachments'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'

let queryClient: QueryClient

function mount(slotKey = 's1') {
  const ctx = {
    api: { get: mockGet, post: mockPost, raw: mockRaw },
    info: { name: 'host', version: '0', permissions: { api: ['/api/chat', '/api/chat/slots', EMBED_UPLOAD_PATH], events: [] } },
    subscribe: () => () => {},
    navigate: () => {},
    notify: () => {},
  } as unknown as AppSdkContextValue
  return render(
    <QueryClientProvider client={queryClient}>
      <AppSdkContext.Provider value={ctx}>
        <ChatEmbed slotKey={slotKey} />
      </AppSdkContext.Provider>
    </QueryClientProvider>,
  )
}

const pdf = (name = 'spec.pdf') => new File(['x'], name, { type: 'application/pdf' })

/** An upload that never answers until the test settles it; an abort rejects it like fetch does. */
function hungUpload() {
  const call: { signal?: AbortSignal; answer: (r: Response) => void } = { answer: () => {} }
  mockRaw.mockImplementationOnce((_path: string, init: RequestInit) => new Promise<Response>((resolve, reject) => {
    call.signal = init.signal as AbortSignal
    call.answer = resolve
    init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
  }))
  return call
}

const cancelButton = () => screen.queryByRole('button', { name: /^Cancel uploading/ })

beforeEach(() => {
  setBusySendDefault('queue')
  vi.resetAllMocks()
  resetEmbedRecoveryForTests()
  Element.prototype.scrollIntoView = vi.fn()
  mockGet.mockResolvedValue({ messages: [], running: false, title: '' })
  mockPost.mockResolvedValue({})
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

describe('ChatEmbed: an upload that stalls can be cancelled, as in the chat page and the panes', () => {
  it('offers Cancel on a running upload, and Cancel aborts the request and frees Send and Attach', async () => {
    const up = hungUpload()
    await act(async () => { mount() })
    fireEvent.change(screen.getByTestId('chat-embed-file-input'), { target: { files: [pdf()] } })
    expect(await screen.findByTestId('chat-embed-uploading')).toHaveTextContent('spec.pdf')
    fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'never mind the file' } })
    expect(screen.getByLabelText('Send message')).toBeDisabled()

    const cancel = cancelButton()
    expect(cancel).not.toBeNull()
    await act(async () => { fireEvent.click(cancel!) })

    expect(up.signal?.aborted).toBe(true)
    await waitFor(() => expect(screen.queryByTestId('chat-embed-uploading')).toBeNull())
    expect(screen.queryByTestId('chat-embed-attach-notice')).toBeNull()
    expect(screen.getByLabelText('Attach files')).not.toBeDisabled()
    expect(screen.getByLabelText('Send message')).not.toBeDisabled()
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    const chat = mockPost.mock.calls.find(c => c[0] === '/api/chat?ws=1')!
    expect(chat[1].message).toBe('never mind the file')
    expect(chat[1].meta).toEqual({ sendId: expect.any(String) })
  })

  it('cancels every upload still running when two picks overlap', async () => {
    const first = hungUpload()
    const second = hungUpload()
    await act(async () => { mount() })
    const input = screen.getByTestId('chat-embed-file-input')
    fireEvent.change(input, { target: { files: [pdf('a.pdf')] } })
    await waitFor(() => expect(mockRaw).toHaveBeenCalledTimes(1))
    fireEvent.change(input, { target: { files: [pdf('b.pdf')] } })
    await waitFor(() => expect(mockRaw).toHaveBeenCalledTimes(2))
    expect(screen.getAllByRole('button', { name: /^Cancel uploading/ })).toHaveLength(1)
    await act(async () => { fireEvent.click(cancelButton()!) })
    expect(first.signal?.aborted).toBe(true)
    expect(second.signal?.aborted).toBe(true)
    await waitFor(() => expect(screen.queryByTestId('chat-embed-uploading')).toBeNull())
  })

  it('moves keyboard focus to the draft when the focused Cancel goes away', async () => {
    hungUpload()
    await act(async () => { mount() })
    fireEvent.change(screen.getByTestId('chat-embed-file-input'), { target: { files: [pdf()] } })
    await screen.findByTestId('chat-embed-uploading')
    const cancel = cancelButton()!
    cancel.focus()
    expect(cancel).toHaveFocus()
    await act(async () => { fireEvent.click(cancel) })
    await waitFor(() => expect(screen.queryByTestId('chat-embed-uploading')).toBeNull())
    expect(screen.getByLabelText('Chat message')).toHaveFocus()
  })

  it('stages nothing for the cancelled file, and a new pick uploads normally', async () => {
    hungUpload()
    await act(async () => { mount() })
    fireEvent.change(screen.getByTestId('chat-embed-file-input'), { target: { files: [pdf()] } })
    await screen.findByTestId('chat-embed-uploading')
    const cancel = cancelButton()
    expect(cancel).not.toBeNull()
    await act(async () => { fireEvent.click(cancel!) })
    await waitFor(() => expect(screen.queryByTestId('chat-embed-uploading')).toBeNull())
    expect(screen.queryByRole('group', { name: 'spec.pdf' })).toBeNull()
    expect(screen.queryByTestId('chat-embed-attach-notice')).toBeNull()

    mockRaw.mockResolvedValueOnce(new Response(JSON.stringify({ paths: ['/up/next.pdf'] }), { status: 200 }))
    fireEvent.change(screen.getByTestId('chat-embed-file-input'), { target: { files: [pdf('next.pdf')] } })
    expect(await screen.findByRole('group', { name: '/up/next.pdf' })).toBeInTheDocument()
  })
})
