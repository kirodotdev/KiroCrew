/**
 * ChatEmbed's requests, pinned in order.
 *
 * Every call the embed makes goes through its transport (`AppKitTransport`,
 * over the app's scoped client). These tests record each call the scoped
 * client sees -- method, path and body -- in one ordered log, and compare it
 * with the exact list the embed sent before the transport existed. A changed
 * path, query, body field or order fails here. Repeated identical reads (the
 * poll) are folded into one line, so the log does not depend on how many
 * polls a step took.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ChatMessage } from '../types'

const mockGet = vi.fn()
const mockPost = vi.fn()
const mockRaw = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost, raw: mockRaw }),
  useAppInfo: () => ({ name: 'host', version: '0', permissions: { api: ['/api/chat', '/api/upload/file'], events: [] } }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'
import { AppSdkContext, type AppSdkContextValue } from '../app-sdk/scopedApi'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'
import { setBusySendDefault } from '../components/BusySendButton'
import { FORCE_KILL_ARMING_MS } from '../utils/stopDebounce'

const SLOT = 's1'
const SLOT_PATH = `/api/chat/slots/${SLOT}`
const QUESTION_PATH = `${SLOT_PATH}/question`
const DIGEST = 'a'.repeat(32)
const QUESTIONS = [{ question: 'Which branch?', options: [{ label: 'main' }, { label: 'dev' }] }]

let log: string[]
let page: Record<string, unknown>
let pendingQuestions: unknown[]
let queryClient: QueryClient

/** One line per call. A send's `sendId` is minted per send, so it is named,
 *  not compared; it must still be there. */
function entry(method: string, path: string, body?: unknown): string {
  if (body === undefined) return `${method} ${path}`
  if (body instanceof FormData) return `${method} ${path} <form ${[...body.keys()].join(',')}>`
  const json = JSON.stringify(body, (key, value) => (key === 'sendId' && typeof value === 'string' && value ? '<sendId>' : value))
  return `${method} ${path} ${json}`
}

/** The log with each run of identical reads folded into one line. */
function calls(): string[] {
  return log.filter((line, i) => !(line.startsWith('GET ') && line === log[i - 1]))
}

function tree() {
  const ctx = {
    api: { get: mockGet, post: mockPost, raw: mockRaw },
    info: { name: 'host', version: '0', permissions: { api: ['/api/chat', '/api/upload/file'], events: [] } },
    subscribe: () => () => {},
    navigate: () => {},
    notify: () => {},
  } as unknown as AppSdkContextValue
  return (
    <QueryClientProvider client={queryClient}>
      <AppSdkContext.Provider value={ctx}>
        <ChatEmbed slotKey={SLOT} />
      </AppSdkContext.Provider>
    </QueryClientProvider>
  )
}

/** Advance the fake clock in small steps until `predicate` holds. */
async function settleUntil(predicate: () => boolean, maxTicks = 50) {
  for (let i = 0; i < maxTicks && !predicate(); i++) {
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
  }
}

async function mount() {
  await act(async () => { render(tree()); await vi.advanceTimersByTimeAsync(0) })
  await settleUntil(() => log.some(l => l.startsWith(`GET ${SLOT_PATH}?`)) && log.includes(`GET ${QUESTION_PATH}`))
}

const rows = (...list: ChatMessage[]) => list
const user = (content: string): ChatMessage => ({ role: 'user', content, cls: '', ts: '2026-01-01T00:00:01Z' })
const reply = (content: string): ChatMessage => ({ role: 'assistant', content, cls: '', ts: '2026-01-01T00:00:02Z' })

beforeEach(() => {
  setBusySendDefault('queue')
  vi.clearAllMocks()
  vi.useFakeTimers()
  resetEmbedRecoveryForTests()
  Element.prototype.scrollIntoView = vi.fn()
  log = []
  pendingQuestions = []
  page = { running: false, title: 'Embed', messages: rows(user('go'), reply('done')), cursor: { from: 0, since: 2, digest: DIGEST } }
  mockGet.mockImplementation(async (path: string) => {
    log.push(entry('GET', path))
    if (path === QUESTION_PATH) return { pending: pendingQuestions }
    return page
  })
  mockPost.mockImplementation(async (path: string, body?: unknown) => {
    log.push(entry('POST', path, body))
    if (path.endsWith('/question/answer')) pendingQuestions = []
    return { ok: true }
  })
  mockRaw.mockImplementation(async (path: string, init?: RequestInit) => {
    log.push(entry(`RAW ${init?.method ?? 'GET'}`, path, init?.body))
    return new Response(JSON.stringify({ paths: ['/up/spec.pdf'] }), { status: 200 })
  })
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ChatEmbed request sequence', () => {
  it('reads with a cursor, echoes it, sends, and reads again', async () => {
    await mount()
    // The idle poll: the held cursor is echoed back.
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'hello' } })
    await act(async () => { fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' }) })
    await settleUntil(() => log.some(l => l.startsWith('POST /api/chat?ws=1')) && log[log.length - 1].startsWith('GET '))
    expect(calls()).toEqual([
      `GET ${SLOT_PATH}?limit=200&cursor=1`,
      `GET ${QUESTION_PATH}`,
      `GET ${SLOT_PATH}?limit=200&from=0&since=2&digest=${DIGEST}`,
      'POST /api/chat?ws=1 {"message":"hello","slot":"s1","agent":"","embed_app":"host","meta":{"sendId":"<sendId>"}}',
      `GET ${SLOT_PATH}?limit=200&from=0&since=2&digest=${DIGEST}`,
    ])
  })

  it('soft-stops, then force-stops', async () => {
    page = { ...page, running: true, stop_state: 'idle', messages: rows(user('go')) }
    await mount()
    await settleUntil(() => screen.queryByTestId('stop-button-armed') !== null)
    await act(async () => { fireEvent.click(screen.getByTestId('stop-button-armed')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(FORCE_KILL_ARMING_MS + 50) })
    await act(async () => { fireEvent.click(screen.getByTestId('stop-button-pulsing')) })
    await settleUntil(() => log.some(l => l.includes('/stop?force=true')))
    expect(calls().filter(l => !l.startsWith('GET '))).toEqual([
      `POST ${SLOT_PATH}/stop {}`,
      `POST ${SLOT_PATH}/stop?force=true {}`,
    ])
    // Each press is followed by a read of the slot.
    const firstStop = log.indexOf(`POST ${SLOT_PATH}/stop {}`)
    expect(log.slice(firstStop + 1).some(l => l.startsWith(`GET ${SLOT_PATH}?`))).toBe(true)
  })

  it('answers a tool approval bound to its row', async () => {
    page = {
      ...page,
      messages: rows(user('go'), { role: 'permission', content: '', cls: '', ts: '1', meta: { approval_id: 'appr-1', mid: 'm-appr-1', tool_input: 'echo hi' } }),
    }
    await mount()
    await settleUntil(() => screen.queryByRole('button', { name: 'Approve' }) !== null)
    log = []
    await act(async () => { screen.getByRole('button', { name: 'Approve' }).click() })
    await settleUntil(() => log.some(l => l.startsWith('GET ')))
    expect(calls()).toEqual([
      `POST ${SLOT_PATH}/approve {"action":"approved","origin":"native","request_id":"appr-1","request_mid":"m-appr-1"}`,
      `GET ${SLOT_PATH}?limit=200&from=0&since=2&digest=${DIGEST}`,
    ])
  })

  it('answers a blocking question through the slot route', async () => {
    pendingQuestions = [{ ask_id: 'q'.repeat(32), slot: SLOT, questions: QUESTIONS, ts: 1 }]
    await mount()
    await settleUntil(() => screen.queryByText('Which branch?') !== null)
    log = []
    fireEvent.click(screen.getByText('dev'))
    await act(async () => { fireEvent.click(screen.getByText('Submit')) })
    await settleUntil(() => log.length > 1)
    // The answer, then the card's re-read.
    expect(calls()).toEqual([
      `POST ${QUESTION_PATH}/answer {"ask_id":"${'q'.repeat(32)}","answers":{"Which branch?":"dev"}}`,
      `GET ${QUESTION_PATH}`,
    ])
  })

  it('steers a native question answer through the slot route', async () => {
    pendingQuestions = [{ card_id: 'card-1', slot: SLOT, questions: QUESTIONS, native: true, ts: 1 }]
    page = { ...page, running: true }
    mockPost.mockImplementation(async (path: string, body?: unknown) => {
      log.push(entry('POST', path, body))
      return path.endsWith('/question/steer') ? { ok: true, steered: true } : { ok: true }
    })
    await mount()
    await settleUntil(() => screen.queryByText('Which branch?') !== null)
    log = []
    fireEvent.click(screen.getByText('dev'))
    await act(async () => { fireEvent.click(screen.getByText('Submit')) })
    await settleUntil(() => log.some(l => l.startsWith('POST ')))
    expect(calls().filter(l => !l.startsWith('GET '))).toEqual([
      `POST ${QUESTION_PATH}/steer {"card_id":"card-1","message":"dev"}`,
    ])
  })

  it('dismisses a native question through the slot route', async () => {
    pendingQuestions = [{ card_id: 'card-1', slot: SLOT, questions: QUESTIONS, native: true, ts: 1 }]
    page = { ...page, running: true }
    await mount()
    await settleUntil(() => screen.queryByText('Which branch?') !== null)
    log = []
    await act(async () => { fireEvent.click(screen.getByLabelText('Dismiss question without answering')) })
    await settleUntil(() => log.some(l => l.startsWith('POST ')))
    expect(calls().filter(l => !l.startsWith('GET '))).toEqual([
      `POST ${QUESTION_PATH}/dismiss {"card_id":"card-1"}`,
    ])
  })

  it('posts a note chip to the note route', async () => {
    page = { ...page, messages: rows(user('go'), reply('Waiting on CI.\n<!-- option-action:note=Wait for CI -->')) }
    await mount()
    await settleUntil(() => screen.queryByRole('button', { name: 'Add to chat as a note: Wait for CI' }) !== null)
    log = []
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Add to chat as a note: Wait for CI' })) })
    expect(calls()).toEqual([
      `POST ${SLOT_PATH}/note {"content":"Wait for CI","source":"follow-up chip","optionAction":"note"}`,
    ])
  })

  it('uploads a file, then sends it with the message', async () => {
    await mount()
    log = []
    const pdf = new File(['%PDF'], 'spec.pdf', { type: 'application/pdf' })
    await act(async () => { fireEvent.change(screen.getByTestId('chat-embed-file-input'), { target: { files: [pdf] } }) })
    await settleUntil(() => screen.queryByText('spec.pdf') !== null)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'see file' } })
    await act(async () => { fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' }) })
    await settleUntil(() => log.some(l => l.startsWith('POST /api/chat?ws=1')))
    expect(calls().filter(l => !l.startsWith('GET '))).toEqual([
      'RAW POST /api/upload/file <form file>',
      'POST /api/chat?ws=1 {"message":"see file\\n[attached_file 1] /up/spec.pdf","slot":"s1","agent":"","embed_app":"host","meta":{"files":["/up/spec.pdf"],"sendId":"<sendId>"}}',
    ])
  })
})
