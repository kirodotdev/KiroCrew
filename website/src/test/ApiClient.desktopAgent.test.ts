/**
 * The desktop agent's client calls. `ask` answers a 409 refusal as a value the
 * panel shows, never as a thrown error, and posts the `new` flag the route reads.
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

describe('api.askDesktopAgent', () => {
  it('posts the new flag and answers the slot', async () => {
    fetchMock.mockResolvedValue(res(200, { slot: 'desktop-1', session_key: 'session-1' }))
    await expect(api.askDesktopAgent(true)).resolves.toEqual({ ok: true, slot: 'desktop-1', session_key: 'session-1' })
    expect(lastCall()).toMatchObject({ method: 'POST', body: { new: true } })
    expect(lastCall().url).toContain('/api/computer-use/desktop-agent/ask')
  })

  it('answers a 409 with its error code', async () => {
    fetchMock.mockResolvedValue(res(409, { error: 'desktop_agent_busy' }))
    await expect(api.askDesktopAgent(false)).resolves.toEqual({ ok: false, error: 'desktop_agent_busy' })
    expect(lastCall().body).toEqual({ new: false })
  })

  it('answers a 409 without a readable code as a bare refusal', async () => {
    fetchMock.mockResolvedValue(res(409, ['nope']))
    await expect(api.askDesktopAgent(false)).resolves.toEqual({ ok: false, error: '' })
  })

  it('answers a reply without a slot as a refusal', async () => {
    fetchMock.mockResolvedValue(res(200, {}))
    await expect(api.askDesktopAgent(false)).resolves.toEqual({ ok: false, error: '' })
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
})
