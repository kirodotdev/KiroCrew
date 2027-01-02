/**
 * `commandFaceQuery` -- the one read behind a command card's colours and picture. The contract is
 * the request it sends, what it keeps of the answer, and that a failed or slow read is an error
 * the card can stand without.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// `client.ts` installs the transport at module load; the query resolves it when it reads.
import './client'
import { ApiError, apiErrorCode } from './apiError'
import { commandFaceQuery } from './commandCards'

const PICTURE = 'data:image/svg+xml;base64,PHN2Zy8+'
const LOOK = { ground: '#1d1c22', ink: '#f4f4f6' }

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

describe('commandFaceQuery', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>
  let deadline: AbortController
  let timeoutSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    fetchSpy = vi.spyOn(globalThis, 'fetch')
    deadline = new AbortController()
    timeoutSpy = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(deadline.signal)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('GETs the face of one chat, with the slot and the picture encoded and no body', async () => {
    fetchSpy.mockResolvedValueOnce(json({ look: LOOK, picture: PICTURE }))
    await expect(commandFaceQuery('c1', 'member-ada/x', 'p&1').queryFn()).resolves.toEqual({ look: LOOK, picture: PICTURE })
    expect(fetchSpy).toHaveBeenCalledTimes(1)
    const [url, init] = fetchSpy.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/command-cards/member-ada%2Fx/face?picture=p%261')
    expect(init.method ?? 'GET').toBe('GET')
    expect(init.body).toBeUndefined()
  })

  it('asks with an empty picture id when the row names none', async () => {
    fetchSpy.mockResolvedValueOnce(json({ look: LOOK }))
    await expect(commandFaceQuery('c1', 'member-ada').queryFn()).resolves.toEqual({ look: LOOK, picture: undefined })
    expect((fetchSpy.mock.calls[0] as [string])[0]).toBe('/api/command-cards/member-ada/face?picture=')
  })

  it.each([
    ['an address on the network', 'https://example.com/a.svg'],
    ['another kind of data', 'data:text/html;base64,PHN2Zy8+'],
    ['text after the picture', `${PICTURE}" onload="x`],
    ['a value that is not text', 7],
  ])('drops a picture that is %s and keeps the look', async (_name, picture) => {
    fetchSpy.mockResolvedValueOnce(json({ look: LOOK, picture }))
    await expect(commandFaceQuery('c1', 's', 'p1').queryFn()).resolves.toEqual({ look: LOOK, picture: undefined })
  })

  it('reads an empty answer as a card with no face', async () => {
    fetchSpy.mockResolvedValueOnce(json(null))
    await expect(commandFaceQuery('c1', 's').queryFn()).resolves.toEqual({ look: undefined, picture: undefined })
  })

  it('fails with the code the gateway gave', async () => {
    fetchSpy.mockResolvedValueOnce(json({ error: 'no such chat', code: 'not_found' }, 404))
    const failure = await commandFaceQuery('c1', 'gone').queryFn().catch((e: unknown) => e)
    expect(failure).toBeInstanceOf(ApiError)
    expect((failure as ApiError).status).toBe(404)
    expect(apiErrorCode(failure)).toBe('not_found')
  })

  it('gives up at its deadline', async () => {
    fetchSpy.mockImplementationOnce((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(init.signal?.reason))
    }))
    const read = commandFaceQuery('c1', 's').queryFn()
    expect(timeoutSpy).toHaveBeenCalledWith(2500)
    deadline.abort(new DOMException('too slow', 'TimeoutError'))
    await expect(read).rejects.toThrow()
  })

  it('keeps one read for each card and picture, and never repeats it', () => {
    const query = commandFaceQuery('c1', 's', 'p1')
    expect(query.queryKey).toEqual(['command-card-face', 'c1', 'p1'])
    expect(commandFaceQuery('c1', 's').queryKey).toEqual(['command-card-face', 'c1', ''])
    expect(query).toMatchObject({ retry: false, networkMode: 'always', staleTime: Infinity })
  })
})
