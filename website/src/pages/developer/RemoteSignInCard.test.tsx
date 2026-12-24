/**
 * Settings > Agent Harness: a harness's account sign-in for Kiro Crew Servers.
 *
 * The claims: the card shows only for a harness the gateway lists and only while
 * Kiro Crew Server answers; Sign in starts the sign-in and shows its page's
 * address and a code field inline; a pasted code is sent; the poll's `done`
 * turns the card to signed in; Remove forgets the kept token.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import { renderWithProviders } from '../../test/helpers'
import { RemoteSignInCard } from './RemoteSignInCard'

const URL = 'https://claude.ai/oauth/authorize?abc'
let signedIn: boolean
let state: string
let codes: unknown[]
let forgot: boolean

beforeEach(() => {
  signedIn = false
  state = 'waiting'
  codes = []
  forgot = false
  server.use(
    http.get('*/api/connected-servers', () => HttpResponse.json({ servers: [] })),
    http.get('*/api/harness-remote-login', () => HttpResponse.json({
      harnesses: { claude: { env: 'CLAUDE_CODE_OAUTH_TOKEN', signedIn } },
    })),
    http.post('*/api/harness-remote-login/claude', () => HttpResponse.json({
      login: { id: 'L1', harness: 'claude', state: 'waiting', url: URL },
    })),
    http.get('*/api/harness-remote-login/claude/L1', () => {
      if (state === 'done') signedIn = true
      return HttpResponse.json({ login: { id: 'L1', harness: 'claude', state, url: URL } })
    }),
    http.post('*/api/harness-remote-login/claude/L1/code', async ({ request }) => {
      codes.push(await request.json())
      return HttpResponse.json({ login: { id: 'L1', harness: 'claude', state: 'waiting', url: URL } })
    }),
    http.delete('*/api/harness-remote-login/claude', () => { forgot = true; signedIn = false; return HttpResponse.json({ removed: true }) }),
  )
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('RemoteSignInCard', () => {
  it('signs in inline: the page, a pasted code, then signed in', async () => {
    renderWithProviders(<RemoteSignInCard harness="claude" />)
    expect(await screen.findByTestId('remote-sign-in-missing')).toHaveTextContent('Not signed in')
    fireEvent.click(screen.getByTestId('remote-sign-in-start'))
    expect(await screen.findByTestId('remote-sign-in-url')).toHaveAttribute('href', URL)
    fireEvent.change(screen.getByTestId('remote-sign-in-code'), { target: { value: ' the-code ' } })
    fireEvent.click(screen.getByTestId('remote-sign-in-send'))
    await waitFor(() => expect(codes).toEqual([{ code: 'the-code' }]))
    state = 'done'
    expect(await screen.findByTestId('remote-sign-in-kept', {}, { timeout: 5000 })).toHaveTextContent('Signed in')
    expect(screen.queryByTestId('remote-sign-in-open')).toBeNull()
  })

  it('removes a kept sign-in', async () => {
    signedIn = true
    renderWithProviders(<RemoteSignInCard harness="claude" />)
    fireEvent.click(await screen.findByTestId('remote-sign-in-remove'))
    await waitFor(() => expect(forgot).toBe(true))
    expect(await screen.findByTestId('remote-sign-in-missing')).toBeInTheDocument()
  })

  it('shows nothing for a harness without such a sign-in, or with Kiro Crew Server off', async () => {
    const { unmount } = renderWithProviders(<RemoteSignInCard harness="kiro" />)
    await waitFor(() => expect(screen.queryByTestId('remote-sign-in-card')).toBeNull())
    unmount()
    let asked = 0
    let listed = 0
    server.use(
      http.get('*/api/connected-servers', () => { asked += 1; return HttpResponse.json({ code: 'CONNECTED_SERVERS_OFF' }, { status: 404 }) }),
      http.get('*/api/harness-remote-login', () => { listed += 1; return HttpResponse.json({ harnesses: {} }) }),
    )
    renderWithProviders(<RemoteSignInCard harness="claude" />)
    await waitFor(() => expect(asked).toBe(1))
    expect(screen.queryByTestId('remote-sign-in-card')).toBeNull()
    expect(listed).toBe(0)
  })
})
