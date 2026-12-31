/** A fork and a kept chat answer `default_mode_refused` as New chat does; the client
 *  takes it off the slot and says it once (lib/defaultModeNotice). */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from './client'
import { DEFAULT_MODE_REFUSED_EVENT, resetDefaultModeRefusedForTests } from '../lib/defaultModeNotice'

const answer = (body: unknown) =>
  vi.fn(async () => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))

describe('fork and keep: the start-mode refusal', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    resetDefaultModeRefusedForTests()
  })

  it.each([
    ['fork', () => api.forkChatSlot('chat-1')],
    ['keep', () => api.promoteChatSlot('chat-1')],
  ])('%s strips the refusal and announces it', async (_name, run) => {
    vi.stubGlobal('fetch', answer({ ok: true, key: 'chat-2', default_mode_refused: 'policy' }))
    const heard = vi.fn()
    window.addEventListener(DEFAULT_MODE_REFUSED_EVENT, heard)
    try {
      const slot = await run()
      expect(slot).toEqual({ ok: true, key: 'chat-2' })
      expect(heard).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener(DEFAULT_MODE_REFUSED_EVENT, heard)
    }
  })
})
