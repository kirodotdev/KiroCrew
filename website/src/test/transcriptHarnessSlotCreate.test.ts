/**
 * The transcript harness answers `POST /api/chat/slots` as the gateway does.
 *
 * Closing a scene's last chat makes the app create a new one. The gateway's
 * create answers with that chat's own keyed row (`api_chat_slot_create`). The
 * harness answered every `/api/chat/slots` request with the scene's list, so
 * the created chat had no key and the sidebar threw in `normalizeRunSessionKey`.
 */
import { describe, it, expect, vi } from 'vitest'

type Handler = (route: unknown) => Promise<unknown>
const handlers: { pattern: string; fn: Handler }[] = []

vi.mock('playwright', () => {
  const page = {
    routeWebSocket: async () => {},
    route: async (pattern: string, fn: Handler) => { handlers.push({ pattern, fn }) },
    on: () => {},
  }
  const context = { newPage: async () => page, close: async () => {} }
  return { chromium: { launch: async () => ({ newContext: async () => context, close: async () => {} }) } }
})
vi.mock('../../scripts/lib/serve-dist.mjs', () => ({
  serveDist: async () => ({ srv: { close: () => {} }, base: 'http://127.0.0.1:1' }),
}))

const { openTranscriptHarness } = await import('../../scripts/lib/transcript-harness.mjs')

const PROJECT = '/home/user/workspace/KiroCrew'
const SCENE_SLOT = { key: 'chat-scene', title: 'Scene', running: false, messages: 1, agent: 'kirocrew', project: PROJECT }

async function answer(method: string, path: string, body?: unknown): Promise<unknown> {
  const api = handlers.find(h => h.pattern === '**/api/**')!
  let out: unknown = null
  await api.fn({
    request: () => ({ url: () => `http://127.0.0.1${path}`, method: () => method, postDataJSON: () => body ?? null }),
    fulfill: async ({ body: text }: { body: string }) => { out = JSON.parse(text) },
    fallback: async () => {},
  })
  return out
}

describe('transcript harness slot create', () => {
  it('answers a create with a keyed slot that the list and its detail then carry', async () => {
    handlers.length = 0
    await openTranscriptHarness({ slot: 'chat-scene', project: PROJECT, slots: [SCENE_SLOT], detail: { messages: [{ role: 'user' }] } })

    const created = await answer('POST', '/api/chat/slots', { agent: 'kirocrew' }) as { key?: unknown; project?: unknown }
    expect(typeof created.key).toBe('string')
    expect(created.key).not.toBe('')
    expect(created.project).toBe(PROJECT)

    const list = await answer('GET', '/api/chat/slots') as { key: string }[]
    expect(list.map(s => s.key)).toEqual([created.key, 'chat-scene'])

    const detail = await answer('GET', `/api/chat/slots/${created.key}`) as { messages: unknown[] }
    expect(detail.messages).toEqual([])
    const scene = await answer('GET', '/api/chat/slots/chat-scene') as { messages: unknown[] }
    expect(scene.messages).toHaveLength(1)
  })
})
