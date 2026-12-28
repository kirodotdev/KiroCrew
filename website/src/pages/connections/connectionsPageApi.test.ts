import { afterEach, describe, expect, it, vi } from 'vitest'
import '../../api/client'
import { saveAccessToken, usesBuiltInApp } from './connectionsPageApi'

const answer = (status: number, body: unknown) => {
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

afterEach(() => { vi.unstubAllGlobals() })

describe('saveAccessToken', () => {
  it('sends the token in the body of one POST and never in the address', async () => {
    const fetchMock = answer(200, { ok: true, agent_spec_rewritten: true })
    await expect(saveAccessToken('a b/c', 'made-up-token')).resolves.toEqual({ ok: true, agent_spec_rewritten: true })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(String(url)).toContain('/api/connections/a%20b%2Fc/access-token')
    expect(String(url)).not.toContain('made-up-token')
    expect(init?.method).toBe('POST')
    expect(JSON.parse(String(init?.body))).toEqual({ token: 'made-up-token' })
  })

  it('is refused when the gateway refuses the token', async () => {
    answer(400, { error: 'token_rejected' })
    await expect(saveAccessToken('github', 'made-up-token')).rejects.toThrow()
  })
})

describe('usesBuiltInApp', () => {
  it.each([
    [undefined, false],
    [{ source: 'registry' }, true],
    [{ client_id_source: 'registry' }, true],
    [{ client_id_source: 'store' }, false],
  ])('reads where the client comes from: %j', (client, expected) => {
    expect(usesBuiltInApp(client as Parameters<typeof usesBuiltInApp>[0])).toBe(expected)
  })
})
