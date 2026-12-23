/**
 * A chat on a server's runner stopped because its harness is signed out there.
 *
 * The claims: only a `sign_in_required` row that names its harness and server gets the
 * card; finishing the account sign-in inline shares it with that server at once, and
 * Share sends what this computer has; a harness with no such sign-in points at Agent
 * Harness, and a refusal says what is missing.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import { renderWithProviders } from '../../test/helpers'
import HarnessSignInAgain, { harnessSignInOf } from './HarnessSignInAgain'

let state: string
let shares: unknown[]

beforeEach(() => {
  state = 'waiting'
  shares = []
  server.use(
    http.get('*/api/connected-servers', () => HttpResponse.json({ servers: [] })),
    http.get('*/api/harness-remote-login', () => HttpResponse.json({
      harnesses: { claude: { env: 'CLAUDE_CODE_OAUTH_TOKEN', signedIn: true } },
    })),
    http.post('*/api/harness-remote-login/claude', () => HttpResponse.json({
      login: { id: 'L1', harness: 'claude', state: 'waiting', url: 'https://claude.ai/oauth/authorize?x' },
    })),
    http.get('*/api/harness-remote-login/claude/L1', () => HttpResponse.json({
      login: { id: 'L1', harness: 'claude', state, url: 'https://claude.ai/oauth/authorize?x' },
    })),
    http.put('*/api/connected-servers/:id/harness-sign-ins/:harness', async ({ params, request }) => {
      shares.push({ id: params.id, harness: params.harness, body: await request.json() })
      if (params.harness === 'codex') return HttpResponse.json({ error: 'codex is not set up on this computer.', code: 'NOTHING_LOCAL' }, { status: 409 })
      return HttpResponse.json({ harness: { harness: params.harness, variables: [] } })
    }),
  )
})

afterEach(() => cleanup())

const onServer = { kind: 'sign_in_required', harness: 'claude', server: 'ps-0123456789ab', serverName: 'Team box' }

describe('harnessSignInOf', () => {
  it('reads a sign_in_required row that names its harness, and nothing else', () => {
    expect(harnessSignInOf(onServer)).toEqual({ harness: 'claude', server: 'ps-0123456789ab', serverName: 'Team box' })
    // A chat on this machine keeps its plain row.
    expect(harnessSignInOf({ kind: 'sign_in_required', harness: 'codex' })).toBeNull()
    expect(harnessSignInOf({ kind: 'sign_in_required' })).toBeNull()
    expect(harnessSignInOf({ kind: 'auth_required', harness: 'kas' })).toBeNull()
    expect(harnessSignInOf(undefined)).toBeNull()
  })
})

describe('HarnessSignInAgain', () => {
  it('signs in again inline on a server runner and shares the new sign-in with that server', async () => {
    renderWithProviders(<HarnessSignInAgain signIn={harnessSignInOf(onServer)!} />)
    expect(await screen.findByText('Claude Code is signed out on Team box')).toBeInTheDocument()
    fireEvent.click(await screen.findByTestId('remote-sign-in-start'))
    await screen.findByTestId('remote-sign-in-open')
    state = 'done'
    await waitFor(() => expect(shares).toEqual([{ id: 'ps-0123456789ab', harness: 'claude', body: { fromThisComputer: true } }]), { timeout: 5000 })
    expect(await screen.findByTestId('harness-sign-in-shared')).toHaveTextContent('Shared with Team box.')
  })

  it('shares on a harness with no account sign-in, and says when this computer has nothing', async () => {
    renderWithProviders(<HarnessSignInAgain signIn={{ harness: 'codex', server: 'ps-0123456789ab', serverName: 'Team box' }} />)
    expect(await screen.findByText('Update it in Agent Harness')).toBeInTheDocument()
    expect(screen.queryByTestId('harness-sign-in-account')).toBeNull()
    fireEvent.click(screen.getByTestId('harness-sign-in-share'))
    expect(await screen.findByTestId('harness-sign-in-share-failed')).toHaveTextContent("isn't set up on this computer")
  })

  it('does not claim a sign-in expired when this person never signed in', async () => {
    server.use(http.get('*/api/harness-remote-login', () => HttpResponse.json({
      harnesses: { claude: { env: 'CLAUDE_CODE_OAUTH_TOKEN', signedIn: false } },
    })))
    renderWithProviders(<HarnessSignInAgain signIn={harnessSignInOf(onServer)!} />)
    expect(await screen.findByTestId('remote-sign-in-start')).toHaveTextContent('Sign in with your Claude Code account')
    expect(screen.getByTestId('error-card')).toHaveTextContent('Team box has no working Claude Code sign-in from you.')
    expect(screen.getByTestId('error-card')).not.toHaveTextContent(/expired|revoked|again/)
  })
})
