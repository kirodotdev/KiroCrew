/** Every bounded slot-detail read the dashboard makes asks for the prompt above
 *  its page and records the answer (handoff f2a4a78d). */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

import { api } from '../api/client'
import { promptAboveFor, resetPromptAboveForTests } from '../api/promptAbove'
import chatReducer, { refreshSlot } from '../store/chatSlice'

const ABOVE = { index: 9, message: { role: 'user', content: 'the real ask', cls: 'msg msg-u', ts: '2026-11-20T09:01:00+00:00' } }

function gateway() {
  const urls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    urls.push(url)
    const q = new URL(url, 'http://x').searchParams
    const asked = q.get('prompt_above') === '1'
    const start = q.has('before') ? Math.max(0, Number(q.get('before')) - Number(q.get('limit'))) : 120
    const body = {
      key: 's1', messages: [{ role: 'assistant', content: 'step', ts: '2026-11-20T09:05:00+00:00', meta: { mid: 'm-step' } }], running: false, queue: [],
      total: 170, has_more: start > 0, next_before: start,
      ...(asked ? { prompt_above: start > 0 ? ABOVE : null } : {}),
    }
    return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
  }))
  return urls
}

function makeStore(slot: string) {
  const base = chatReducer(undefined, { type: '@@INIT' })
  return configureStore({ reducer: { chat: chatReducer }, preloadedState: { chat: { ...base, activeSlot: slot } } })
}

const asked = (url: string) => new URL(url, 'http://x').searchParams.get('prompt_above')

afterEach(() => {
  vi.unstubAllGlobals()
  resetPromptAboveForTests()
})

describe('slot-detail prompt_above', () => {
  it('the store\'s newest-page read asks and records the answer for its page start', async () => {
    const urls = gateway()
    await makeStore('pa-refresh').dispatch(refreshSlot('pa-refresh') as never)
    expect(asked(urls[0])).toBe('1')
    expect(promptAboveFor('pa-refresh', 120)?.message.content).toBe('the real ask')
  })

  it('an older page read records its own page start', async () => {
    const urls = gateway()
    await api.chatSlotDetail('pa-older', 100, 120)
    expect(asked(urls[0])).toBe('1')
    expect(promptAboveFor('pa-older', 20)?.message.content).toBe('the real ask')
  })

  it('the whole-history read has nothing above it and does not ask', async () => {
    const urls = gateway()
    await api.chatSlotDetail('pa-whole')
    expect(asked(urls[0])).toBeNull()
    expect(promptAboveFor('pa-whole', 120)).toBeNull()
  })
})
