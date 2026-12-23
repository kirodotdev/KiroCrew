import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { server } from '../../integration/mocks/server'
import { renderWithProviders } from '../test/helpers'
import ConnectedServerHarnessSignIns from './ConnectedServerHarnessSignIns'
import type { ConnectedServerHarnessSignInList } from '../api/client'

const SID = 'ps-aaaaaaaaaaaa'
const BASE = `*/api/connected-servers/${SID}/harness-sign-ins`

function signIns(over: Partial<ConnectedServerHarnessSignInList> = {}): ConnectedServerHarnessSignInList {
  return {
    harnesses: [],
    suggested: { claude: ['ANTHROPIC_API_KEY'], kiro: ['KIRO_API_KEY'] },
    onThisComputer: { claude: ['ANTHROPIC_API_KEY'], kiro: [] },
    ...over,
  }
}

describe('ConnectedServerHarnessSignIns', () => {
  it('shares every harness set up on this computer with one switch, then shows them by name and hint', async () => {
    let kept = false
    const bodies: [string, unknown][] = []
    server.use(
      http.get(BASE, () => HttpResponse.json(signIns({
        onThisComputer: { claude: ['CLAUDE_CODE_OAUTH_TOKEN'], kiro: ['KIRO_API_KEY'], codex: [] },
        ...(kept ? {
          harnesses: [
            { harness: 'claude', variables: [{ name: 'CLAUDE_CODE_OAUTH_TOKEN', hint: '1234' }], updated_at: 1 },
            { harness: 'kiro', variables: [{ name: 'KIRO_API_KEY', hint: '5678' }], updated_at: 1 },
          ],
        } : {}),
      }))),
      http.put(`${BASE}/:harness`, async ({ request, params }) => {
        bodies.push([String(params.harness), await request.json()])
        kept = true
        return HttpResponse.json({ harness: { harness: params.harness, variables: [], updated_at: 1 } })
      }),
    )
    renderWithProviders(<ConnectedServerHarnessSignIns serverId={SID} serverName="Example Crews" />)
    // Only harnesses set up on this computer (or kept on the server) are listed.
    const rows = await screen.findAllByTestId('harness-sign-in-row')
    expect(rows.map(r => r.getAttribute('data-harness'))).toEqual(['claude', 'kiro'])
    expect(screen.getAllByTestId('harness-sign-in-missing')).toHaveLength(2)
    const toggle = screen.getByRole('switch', { name: 'Share my agent sign-ins' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    await waitFor(() => expect(bodies).toEqual([
      ['claude', { fromThisComputer: true }],
      ['kiro', { fromThisComputer: true }],
    ]))
    await waitFor(() => expect(screen.getAllByTestId('harness-sign-in-kept')).toHaveLength(2))
    expect(screen.getAllByTestId('harness-sign-in-kept')[0]).toHaveTextContent('CLAUDE_CODE_OAUTH_TOKEN …1234')
    expect(screen.getByRole('switch', { name: 'Share my agent sign-ins' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('harness-share-sync')).toBeVisible()
  })

  it('takes back every sign-in the server keeps when sharing is turned off', async () => {
    const removed: string[] = []
    server.use(
      http.get(BASE, () => HttpResponse.json(signIns({
        onThisComputer: { claude: [], kiro: [] },
        harnesses: removed.length ? [] : [{ harness: 'kiro', variables: [{ name: 'KIRO_API_KEY', hint: '9876' }], updated_at: 1 }],
      }))),
      http.delete(`${BASE}/:harness`, ({ params }) => { removed.push(String(params.harness)); return HttpResponse.json({ removed: true }) }),
    )
    renderWithProviders(<ConnectedServerHarnessSignIns serverId={SID} serverName="Example Crews" />)
    const row = await screen.findByTestId('harness-sign-in-row')
    expect(row).toHaveAttribute('data-harness', 'kiro')
    // Nothing on this computer to send again.
    expect(screen.queryByTestId('harness-share-sync')).toBeNull()
    fireEvent.click(screen.getByRole('switch', { name: 'Share my agent sign-ins' }))
    await waitFor(() => expect(removed).toEqual(['kiro']))
  })

  it('points to Agent Harness when nothing is set up', async () => {
    server.use(http.get(BASE, () => HttpResponse.json(signIns({ onThisComputer: { claude: [], kiro: [] } }))))
    renderWithProviders(<ConnectedServerHarnessSignIns serverId={SID} serverName="Example Crews" />)
    const none = await screen.findByTestId('harness-sign-ins-none')
    expect(within(none).getByRole('link', { name: 'Set up in Agent Harness' })).toHaveAttribute('href', '/settings/agent')
  })
})
