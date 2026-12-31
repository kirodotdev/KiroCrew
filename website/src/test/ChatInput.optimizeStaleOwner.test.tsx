import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { clickOptimize } from './optimizeRow'
import { STALE_OWNER_SESSION_CODE, __resetAuthRecoveryStateForTests } from '../api/client'

/**
 * "Optimize prompt" is an owner-gated direct request: `/api/optimizer/optimize`
 * refuses a session made before `KIROCREW_OWNER_ID` was set with
 * `401 stale_session_reauth`. Like the other direct-request owner-gated
 * surfaces, the composer must raise the installed sign-in-again prompt on that
 * signal, and only on that signal, while it still fails as before: its own
 * notice shows and the draft is restored.
 */

const ORIGINAL = 'my prompt'
const OPTIMIZED = 'a much better prompt'
const FAILED = "Couldn't optimize the prompt. Your original text was restored."

const jsonResponse = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

const bannerEl = (): HTMLElement | null => document.getElementById('mc-session-expired')

/** Answers the optimize request with `answer`; any other app fetch gets a benign shape. */
const stubOptimizer = (answer: () => unknown) =>
  vi.fn((url: string) => typeof url === 'string' && url.includes('/api/optimizer/optimize')
    ? Promise.resolve(answer())
    : Promise.resolve({ ok: true, json: async () => [] }))

/** Press Optimize on a draft with trailing spaces: a failed request writes the trimmed draft back. */
async function optimizeAndFail(answer: () => unknown) {
  const onChange = vi.fn()
  vi.stubGlobal('fetch', stubOptimizer(answer))
  renderWithProviders(<ChatInput value={`${ORIGINAL}   `} onChange={onChange} onSend={vi.fn()} connected={true} />)
  clickOptimize()
  expect((await screen.findByTestId('optimize-error')).textContent).toBe(FAILED)
  await waitFor(() => expect(onChange).toHaveBeenCalledWith(ORIGINAL))
  return onChange
}

describe('ChatInput optimize: stale pre-owner session', () => {
  let warn: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    __resetAuthRecoveryStateForTests()
    bannerEl()?.remove()
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      cb(0)
      return 0
    })
    warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
  })

  afterEach(() => {
    warn.mockRestore()
    vi.unstubAllGlobals()
    bannerEl()?.remove()
    __resetAuthRecoveryStateForTests()
  })

  it('raises the sign-in-again prompt on 401 stale_session_reauth and still restores the draft', async () => {
    const onChange = await optimizeAndFail(() => jsonResponse(401, {
      error: 'this session predates the configured owner; sign in again',
      code: STALE_OWNER_SESSION_CODE,
    }))

    await waitFor(() => expect(bannerEl()?.querySelector('b')?.textContent)
      .toBe('This session predates the configured owner. Sign in again.'))
    expect(onChange).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['a generic 401', () => jsonResponse(401, { error: 'unauthorized', code: 'auth_required' })],
    ['a 401 with no body', () => new Response('', { status: 401 })],
    ['a 401 whose body cannot be read', () => ({ ok: false, status: 401, text: () => Promise.reject(new Error('body stream aborted')) })],
  ])('leaves %s to the composer notice alone', async (_name, make) => {
    const answer = make()
    const text = vi.spyOn(answer, 'text')
    const onChange = await optimizeAndFail(() => answer)

    // The body is read on the side. The note was chained to this same read
    // before the request failed, so it has run once the read has settled.
    expect(text).toHaveBeenCalledTimes(1)
    await (text.mock.results[0].value as Promise<string>).catch(() => {})
    expect(bannerEl()).toBeNull()
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(warn).toHaveBeenCalledWith('optimizer failed', expect.objectContaining({ message: 'optimizer failed' }))
  })

  it('leaves a 401 from a response with no body reader to the composer notice alone', async () => {
    const onChange = await optimizeAndFail(() => ({ ok: false, status: 401 }))

    expect(bannerEl()).toBeNull()
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(warn).toHaveBeenCalledWith('optimizer failed', expect.objectContaining({ message: 'optimizer failed' }))
  })

  it.each([
    ['a 403 owner_only denial', 403, { error: 'owner authorization required', code: 'owner_only' }],
    ['a 403 that carries the stale code', 403, { error: 'x', code: STALE_OWNER_SESSION_CODE }],
    ['a 500 that carries the stale code', 500, { error: 'x', code: STALE_OWNER_SESSION_CODE }],
  ])('does not read the body of %s', async (_name, status, body) => {
    const answer = jsonResponse(status, body)
    const text = vi.spyOn(answer, 'text')
    const onChange = await optimizeAndFail(() => answer)

    // Only a 401 can be the stale-owner signal: nothing else starts a body read.
    expect(text).not.toHaveBeenCalled()
    expect(bannerEl()).toBeNull()
    expect(onChange).toHaveBeenCalledTimes(1)
  })

  it('a successful optimize lands the rewrite without prompting', async () => {
    const onChange = vi.fn()
    vi.stubGlobal('fetch', stubOptimizer(() => jsonResponse(200, { changed: true, optimized: OPTIMIZED })))
    renderWithProviders(<ChatInput value={ORIGINAL} onChange={onChange} onSend={vi.fn()} connected={true} />)
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(OPTIMIZED))
    expect(screen.queryByTestId('optimize-error')).toBeNull()
    expect(bannerEl()).toBeNull()
  })
})
