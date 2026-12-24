import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../integration/mocks/server'
import { PortalApiError, KiroCrewServerApi } from './api'

const MEMBER = { id: 'm1', email: 'ada@example.com', name: 'Ada', role: 'admin', status: 'active', provider: 'local', groups: [] }

describe('KiroCrewServerApi', () => {
  let api: KiroCrewServerApi
  beforeEach(() => { api = new KiroCrewServerApi() })

  it('fetches the CSRF value before its first write and sends it', async () => {
    const seen: (string | null)[] = []
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: MEMBER, csrf: 'csrf-1' })),
      http.post('*/api/v1/me/tokens', ({ request }) => {
        seen.push(request.headers.get('X-PCS-CSRF'))
        return HttpResponse.json({ token: { id: 't1', name: 'laptop', created_at: 1, expires_at: null, last_used_at: null }, secret: 's' })
      }),
    )
    await api.createToken('laptop')
    await api.createToken('laptop')
    expect(seen).toEqual(['csrf-1', 'csrf-1'])
  })

  it('sends no CSRF value on an anonymous write', async () => {
    let header: string | null = 'unset'
    server.use(http.post('*/auth/password', ({ request }) => {
      header = request.headers.get('X-PCS-CSRF')
      return HttpResponse.json({ member: MEMBER, csrf: 'csrf-2' })
    }))
    const me = await api.passwordLogin('ada', 'correct horse battery')
    expect(header).toBeNull()
    expect(me.member.name).toBe('Ada')
  })

  it('surfaces the server error code and message', async () => {
    server.use(http.get('*/api/v1/me/tokens', () => HttpResponse.json(
      { error: { code: 'token_limit', message: 'You have too many tokens.' } }, { status: 409 },
    )))
    const err = await api.listTokens().catch((e: unknown) => e)
    expect(err).toBeInstanceOf(PortalApiError)
    expect(err).toMatchObject({ status: 409, code: 'token_limit', message: 'You have too many tokens.' })
  })

  it('names an error with no body by its status', async () => {
    server.use(http.get('*/api/v1/admin/runners', () => new HttpResponse(null, { status: 503 })))
    await expect(api.listRunners()).rejects.toMatchObject({ status: 503, code: 'http_503' })
  })

  it('tells its listeners when the session ends, and forgets the CSRF value', async () => {
    const ended = vi.fn()
    api.onUnauthorized(ended)
    api.rememberCsrf('old')
    let meCalls = 0
    server.use(
      http.get('*/api/v1/me/tokens', () => HttpResponse.json({ error: { code: 'unauthorized', message: '' } }, { status: 401 })),
      http.get('*/api/v1/me', () => { meCalls += 1; return HttpResponse.json({ member: MEMBER, csrf: 'fresh' }) }),
      http.delete('*/api/v1/me/tokens/t1', ({ request }) => {
        expect(request.headers.get('X-PCS-CSRF')).toBe('fresh')
        return new HttpResponse(null, { status: 204 })
      }),
    )
    await expect(api.listTokens()).rejects.toMatchObject({ status: 401 })
    expect(ended).toHaveBeenCalledTimes(1)
    await api.revokeToken('t1')
    expect(meCalls).toBe(1)
  })

  it('builds provider sign-in addresses for a full-page navigation', () => {
    expect(api.loginUrl('okta', '/machines')).toBe('/auth/login?provider=okta&next=%2Fmachines')
    expect(api.loginUrl('okta')).toBe('/auth/login?provider=okta')
  })
})
