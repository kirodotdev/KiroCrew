/**
 * The desktop agent's client calls. `ask` answers a 409 refusal as a value the
 * panel shows, never as a thrown error, and posts the `new` flag the route reads.
 * The addressee check reads as none once its deadline passes, the request or its
 * body still out.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, __resetAuthRecoveryStateForTests } from '../api/client'
import { __resetErrorJournalForTests } from '../utils/errorReport'

function res(status: number, body: unknown): Response {
  const text = JSON.stringify(body)
  return {
    ok: status >= 200 && status < 300,
    status,
    url: 'http://localhost:6776/api/computer-use/desktop-agent/ask',
    headers: { get: () => null },
    json: async () => JSON.parse(text),
    text: async () => text,
    clone: () => res(status, body),
  } as unknown as Response
}

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  __resetAuthRecoveryStateForTests()
  __resetErrorJournalForTests()
})

afterEach(() => {
  vi.unstubAllGlobals()
  __resetAuthRecoveryStateForTests()
})

const lastCall = () => {
  const [url, init] = fetchMock.mock.calls.at(-1) as [string, RequestInit]
  return { url, method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : undefined }
}

describe('api.forgetDesktopAgentContext', () => {
  it('names the context alone, on the summon route', async () => {
    fetchMock.mockResolvedValue(res(200, { front_app: null }))
    await api.forgetDesktopAgentContext(7)
    expect(lastCall()).toMatchObject({ method: 'POST', body: { forget: 7 } })
    expect(lastCall().url).toContain('/api/computer-use/desktop-agent/summon')
  })
})

describe('api.askDesktopAgent', () => {
  it('names what the panel showed of the front app, and never its name', async () => {
    fetchMock.mockResolvedValue(res(200, { slot: 'desktop-1', session_key: 'session-1' }))
    await api.askDesktopAgent(false, 'send-1', undefined, { id: 'c1', selection: false, document: 'budget.xlsx', read: 1 })
    expect(lastCall().body).toEqual({ new: false, send_id: 'send-1', clicked: false, context: { id: 'c1', selection: false, document: true } })
  })

  it('posts the new flag and answers the slot', async () => {
    fetchMock.mockResolvedValue(res(200, { slot: 'desktop-1', session_key: 'session-1' }))
    await expect(api.askDesktopAgent(true, 'send-1')).resolves.toEqual({ ok: true, slot: 'desktop-1', session_key: 'session-1', stops: 0 })
    expect(lastCall()).toMatchObject({ method: 'POST', body: { new: true, send_id: 'send-1', clicked: false } })
    expect(lastCall().url).toContain('/api/computer-use/desktop-agent/ask')
  })

  it('answers a 409 with its error code', async () => {
    fetchMock.mockResolvedValue(res(409, { error: 'desktop_agent_busy' }))
    await expect(api.askDesktopAgent(false, 'send-1')).resolves.toEqual({ ok: false, error: 'desktop_agent_busy' })
    expect(lastCall().body).toEqual({ new: false, send_id: 'send-1', clicked: false })
  })

  it('answers a 409 without a readable code as a bare refusal', async () => {
    fetchMock.mockResolvedValue(res(409, ['nope']))
    await expect(api.askDesktopAgent(false, 'send-1')).resolves.toEqual({ ok: false, error: '' })
  })

  it('says so of words the person clicked', async () => {
    fetchMock.mockResolvedValue(res(200, { slot: 'desktop-1', session_key: 'session-1' }))
    await api.askDesktopAgent(false, 'send-1', true)
    expect(lastCall().body).toEqual({ new: false, send_id: 'send-1', clicked: true })
  })

  it('answers a reply without a slot as a refusal', async () => {
    fetchMock.mockResolvedValue(res(200, {}))
    await expect(api.askDesktopAgent(false, 'send-1')).resolves.toEqual({ ok: false, error: '' })
  })
})

describe('api desktop agent run controls', () => {
  it.each([
    ['stopDesktopAgent', '/stop'],
    ['pauseDesktopAgent', '/pause'],
    ['resumeDesktopAgent', '/resume'],
    ['summonDesktopAgent', '/summon'],
    ['noteDesktopAgentPanelInput', '/panel-input'],
  ] as const)('%s posts to %s', async (method, suffix) => {
    fetchMock.mockResolvedValue(res(200, {}))
    await api[method]()
    expect(lastCall()).toMatchObject({ method: 'POST', body: {} })
    expect(lastCall().url).toContain(`/api/computer-use/desktop-agent${suffix}`)
  })

  it.each([[undefined, false], [true, true]])('summonDesktopAgent(%s) says whether New is chosen', async (fresh, sent) => {
    fetchMock.mockResolvedValue(res(200, { front_app: null }))
    await api.summonDesktopAgent(fresh)
    expect(lastCall().body).toEqual({ new: sent })
  })

  it('desktopAgentOpened posts the open id and whether the app showed it', async () => {
    fetchMock.mockResolvedValue(res(200, { ok: true }))
    await api.desktopAgentOpened('open-1', false)
    expect(lastCall()).toMatchObject({ method: 'POST', body: { id: 'open-1', opened: false } })
    expect(lastCall().url).toContain('/api/computer-use/desktop-agent/opened')
  })
})

describe('desktopAgentAddressed', () => {
  it('sends the utterance and the last line clipped to the size the route accepts', async () => {
    const { ADDRESSED_TEXT_MAX_CHARS } = await import('../api/client/browserAndComputerUse')
    fetchMock.mockResolvedValueOnce(res(200, { answer: 'act' }))
    const long = 'x'.repeat(ADDRESSED_TEXT_MAX_CHARS + 50)
    expect(await api.desktopAgentAddressed(long, `${long}?`, true)).toBe('act')
    const { url, body } = lastCall()
    expect(url).toContain('/api/computer-use/desktop-agent/addressed')
    expect(body).toEqual({ text: 'x'.repeat(ADDRESSED_TEXT_MAX_CHARS), last_line: 'x'.repeat(ADDRESSED_TEXT_MAX_CHARS), spoke_recently: true })
  })

  it('never cuts a character in half at the clip', async () => {
    const { ADDRESSED_TEXT_MAX_CHARS } = await import('../api/client/browserAndComputerUse')
    fetchMock.mockResolvedValueOnce(res(200, { answer: 'none' }))
    // A two-unit character straddles the clip.
    const text = `${'x'.repeat(ADDRESSED_TEXT_MAX_CHARS - 1)}\u{1F600}tail`
    await api.desktopAgentAddressed(text, '', false)
    expect(lastCall().body.text).toBe('x'.repeat(ADDRESSED_TEXT_MAX_CHARS - 1))
  })

  it('sends a short utterance as it is', async () => {
    fetchMock.mockResolvedValueOnce(res(200, { answer: 'reply' }))
    expect(await api.desktopAgentAddressed('what time is it', 'Done.', false)).toBe('reply')
    expect(lastCall().body).toEqual({ text: 'what time is it', last_line: 'Done.', spoke_recently: false })
  })
})

describe('desktopAgentAddressed with no decision model', () => {
  it('tells that nobody judged the words apart from every failure, which is a none', async () => {
    fetchMock.mockResolvedValueOnce(res(200, { answer: 'unjudged' }))
    expect(await api.desktopAgentAddressed('open Notes', '', false)).toBe('unjudged')
    for (const failed of [res(500, { answer: 'unjudged' }), res(200, { answer: 'later' }), res(200, null)]) {
      fetchMock.mockResolvedValueOnce(failed)
      expect(await api.desktopAgentAddressed('open Notes', '', false)).toBe('none')
    }
    const { ADDRESSED_TEXT_MAX_CHARS } = await import('../api/client/browserAndComputerUse')
    fetchMock.mockResolvedValueOnce(res(200, { answer: 'unjudged' }))
    expect(await api.desktopAgentAddressed('x'.repeat(ADDRESSED_TEXT_MAX_CHARS + 1), '', false)).toBe('none')
  })
})

describe('desktopAgentAddressed under its deadline', () => {
  afterEach(() => { vi.useRealTimers() })

  /** A promise that settles only by rejecting when *signal* aborts, as a stalled
   *  fetch and a stalled body read do. */
  const abortOnly = <T>(signal?: AbortSignal | null) => new Promise<T>((_resolve, reject) => {
    signal?.addEventListener('abort', () => reject(signal.reason))
  })

  it('a request nothing answers is a none at the deadline, and is aborted', async () => {
    const { ADDRESSED_DEADLINE_MS } = await import('../api/client/browserAndComputerUse')
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => abortOnly<Response>(init?.signal))
    let answer: string | null = null
    void api.desktopAgentAddressed('open Notes', '', false).then(a => { answer = a })
    await vi.advanceTimersByTimeAsync(ADDRESSED_DEADLINE_MS - 1)
    expect(answer).toBeNull()
    await vi.advanceTimersByTimeAsync(1)
    expect(answer).toBe('none')
    expect((fetchMock.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true)
  })

  it('an answer whose body never arrives is a none at the deadline', async () => {
    const { ADDRESSED_DEADLINE_MS } = await import('../api/client/browserAndComputerUse')
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fetchMock.mockImplementation((_url: string, init?: RequestInit) =>
      Promise.resolve({ ...res(200, {}), json: () => abortOnly(init?.signal) } as unknown as Response))
    let answer: string | null = null
    void api.desktopAgentAddressed('open Notes', '', false).then(a => { answer = a })
    await vi.advanceTimersByTimeAsync(ADDRESSED_DEADLINE_MS - 1)
    expect(answer).toBeNull()
    await vi.advanceTimersByTimeAsync(1)
    expect(answer).toBe('none')
  })

  it('an answer in time is taken at once, and leaves no timer behind', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fetchMock.mockResolvedValueOnce(res(200, { answer: 'act' }))
    await expect(api.desktopAgentAddressed('open Notes', '', false)).resolves.toBe('act')
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('api.chatSlotDetail for a named conversation', () => {
  it('names it on the newest page and on an older one, and on no other read', async () => {
    fetchMock.mockResolvedValue(res(200, { messages: [], total: 0 }))
    const asked = () => new URL(lastCall().url, 'http://localhost').searchParams.get('identity')
    await api.chatSlotDetail('chat-1', 50, undefined, undefined, '9f')
    expect(asked()).toBe('9f')
    await api.chatSlotDetail('chat-1', 50, 10, undefined, '9f')
    expect(asked()).toBe('9f')
    await api.chatSlotDetail('chat-1', 50, 10)
    expect(asked()).toBeNull()
  })
})
