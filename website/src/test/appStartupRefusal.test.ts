import { describe, it, expect } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import { appStartupRefusal } from '../components/appStartupRefusal'

const PATH = '/apps/test-app/ui/dist/x.mjs'
const answer = (resolver: () => Response) => server.use(http.get(`*${PATH}`, resolver))

describe('appStartupRefusal', () => {
  it("returns the gateway's reason and remedy for a startup-approval refusal", async () => {
    answer(() =>
      HttpResponse.json(
        { code: 'app_startup_approval_required', reason: 'Changed.', remedy: 'Run kirocrew app startup test-app.' },
        { status: 409 },
      ),
    )
    expect(await appStartupRefusal(PATH)).toBe('Changed. Run kirocrew app startup test-app.')
  })

  it('returns an empty string for a refusal body that carries no text', async () => {
    answer(() => HttpResponse.json({ code: 'app_startup_approval_required' }, { status: 409 }))
    expect(await appStartupRefusal(PATH)).toBe('')
  })

  it('returns null when the answer stalls, so the import error still shows', async () => {
    answer(() => new Promise<Response>(() => {}) as unknown as Response)
    expect(await appStartupRefusal(PATH, 20)).toBeNull()
  })

  it('returns null for another status, another code, or a body that is not JSON', async () => {
    answer(() => new HttpResponse('nope', { status: 404 }))
    expect(await appStartupRefusal(PATH)).toBeNull()
    answer(() => HttpResponse.json({ code: 'other', remedy: 'x' }, { status: 409 }))
    expect(await appStartupRefusal(PATH)).toBeNull()
    answer(() => new HttpResponse('<html>', { status: 409 }))
    expect(await appStartupRefusal(PATH)).toBeNull()
  })
})
