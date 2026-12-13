/**
 * The shared screenshot stub answers `POST /api/chat/slots` as the gateway does.
 *
 * Closing a page's last chat makes the app create a new one. The gateway's
 * create answers with that chat's own keyed row (`api_chat_slot_create`). The
 * stub answered every `/api/chat/slots` request with the page's list, so the
 * created chat had no key and the sidebar threw in `normalizeRunSessionKey`.
 */
import { describe, it, expect } from 'vitest'
import { stubDashboardApi } from '../../scripts/lib/stub-dashboard-api.mjs'

type Handler = (route: unknown) => Promise<unknown>

const SLOT = { key: 'chat-scene', title: 'Scene', running: false, messages: 1, agent: 'kirocrew' }

async function install(): Promise<Handler> {
  const handlers: { pattern: string; fn: Handler }[] = []
  const page = {
    routeWebSocket: async () => {},
    route: async (pattern: string, fn: Handler) => { handlers.push({ pattern, fn }) },
    addInitScript: async () => {},
  }
  await stubDashboardApi(page as never, { slots: [SLOT] })
  return handlers.find(h => h.pattern === '**/api/**')!.fn
}

async function answer(api: Handler, method: string, path: string, body?: unknown): Promise<unknown> {
  let out: unknown = null
  await api({
    request: () => ({ url: () => `http://127.0.0.1${path}`, method: () => method, postDataJSON: () => body ?? null }),
    fulfill: async ({ body: text }: { body: string }) => { out = JSON.parse(text) },
    fallback: async () => {},
  })
  return out
}

describe('stub-dashboard-api slot create', () => {
  it('answers each create with its own keyed slot and leaves the list as given', async () => {
    const api = await install()

    const first = await answer(api, 'POST', '/api/chat/slots', { agent: 'kirocrew' }) as { key?: unknown; agent?: unknown }
    expect(typeof first.key).toBe('string')
    expect(first.key).not.toBe('')
    expect(first.agent).toBe('kirocrew')

    const second = await answer(api, 'POST', '/api/chat/slots', {}) as { key?: unknown }
    expect(second.key).not.toBe(first.key)

    const list = await answer(api, 'GET', '/api/chat/slots') as { key: string }[]
    expect(list.map(s => s.key)).toEqual(['chat-scene'])
  })
})
