/**
 * `permissions.connectionCalls` before and after the owner says yes.
 *
 * The trust gate lists each declared `<connection>/<tool>` entry and says installing
 * approves none of them. On the app's page every entry is listed, a held-back one is
 * marked, and the held-back ones are offered for approval as a first approval, but
 * only for a Connection whose sign-in Crew holds: the others link to Connect it, and
 * the approval sends back the grant id the page showed.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { connectionCallEntries, trustGrants } from '../components/appstore/trustGrants'
import { connectionCallGrantsShown, connectionCallLabel } from '../components/appstore/connectionCallLabel'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import { ConnectionCallsBox } from '../pages/AppDetailGrantBoxes'
import type { AppInfo } from '../pages/appDetailPageTypes'
import { acpBackendName } from '../api/acpBackend'

const K = 'components.appstore.trustAppModal'
const READ = 'atlassian/getJiraIssue'
const WRITE = 'atlassian/createJiraIssue'
const NOTION = 'notion/search'
const HELD = { atlassian: 'a'.repeat(32) }

const BASE: TrustAppTarget = {
  name: 'jira-board',
  displayName: 'Jira board',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/jira-board',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('connectionCallLabel', () => {
  it('shows the Connection display name, and the slug only when there is none', () => {
    expect(connectionCallLabel(READ)).toBe('Atlassian · getJiraIssue')
    expect(connectionCallLabel('no-such-connection/tool')).toBe('no-such-connection · tool')
    expect(connectionCallLabel('plain')).toBe('plain')
  })
})

describe('connectionCallEntries', () => {
  it('reads the manifest object and the catalog list as the same entries', () => {
    expect(connectionCallEntries({ atlassian: ['getJiraIssue', 'createJiraIssue', 3] })).toEqual([READ, WRITE])
    expect(connectionCallEntries([READ, 7])).toEqual([READ])
    expect(connectionCallEntries({ atlassian: 'getJiraIssue' })).toEqual([])
    expect(connectionCallEntries(undefined)).toEqual([])
  })
})

describe('Connection tools at the trust gate', () => {
  it('lists every declared tool with the note that installing approves none', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ connectionCalls: { atlassian: ['getJiraIssue', 'createJiraIssue'] } }) })
    const box = within(dialog.getByTestId('trust-connection-calls'))
    expect(box.getByText(`${K}.connection_calls_heading`)).toBeTruthy()
    expect(box.getByText('Atlassian · getJiraIssue').className).toContain('break-words')
    expect(box.getByText('Atlassian · createJiraIssue')).toBeTruthy()
    // The standing-approval sentence comes first, in the normal text colour.
    const standing = box.getByText(`${K}.connection_calls_note_standing`)
    const note = box.getByText(`${K}.connection_calls_note`)
    expect(standing.className).toContain('text-text')
    expect(note.className).toContain('text-muted')
    expect(standing.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows no box for an app that declares none', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({}) })
    expect(dialog.queryByTestId('trust-connection-calls')).toBeNull()
  })
})

describe('Connection tools in the permissions card', () => {
  it('lists every declared tool and marks the held-back one', () => {
    render(<ConnectionCallsBox grant={{ approved: [READ], staged: [WRITE], grants: HELD }} />)
    const box = within(screen.getByTestId('connection-calls'))
    expect(box.getByTestId(`connection-call-${READ}`).textContent).toBe('Atlassian · getJiraIssuepages.appDetailPage.grant_approved')
    expect(box.getByTestId(`connection-call-${WRITE}`).textContent).toContain('pages.appDetailPage.grant_not_approved')
    // The approved one carries the check mark and says the word.
    expect(within(box.getByTestId(`connection-call-${READ}`)).getByText('pages.appDetailPage.grant_approved')).toBeTruthy()
    expect(within(box.getByTestId(`connection-call-${WRITE}`)).queryByText('pages.appDetailPage.grant_approved')).toBeNull()
    // On a narrow screen the entry may break at the separator, never mid-name, and the
    // status sits on its own line.
    expect(box.getByTestId(`connection-call-${READ}`).className).toContain('break-words')
    expect(box.getByTestId(`connection-call-${READ}`).className).not.toContain('break-all')
    expect(box.getByText('pages.appDetailPage.grant_not_approved').className).toContain('block')
    // The card names what the app may do, never its manifest key.
    expect(box.queryByText('connectionCalls')).toBeNull()
  })

  it('links a Connection that is not connected to Connect, and says when a sign-in could not be read', () => {
    render(
      <MemoryRouter>
        <ConnectionCallsBox grant={{ approved: [], staged: [READ, NOTION], grants: { atlassian: null }, unreadable: ['notion'] }} />
      </MemoryRouter>,
    )
    const box = within(screen.getByTestId('connection-calls'))
    const line = box.getByTestId('connection-calls-not-connected-atlassian')
    // One sentence that says what to do, with the link on "Connect Atlassian"; the approve button is on this page.
    expect(line.textContent).toBe('Connect Atlassian, then approve these tools here.')
    const link = within(line).getByRole('link')
    expect(link.textContent).toBe('Connect Atlassian')
    expect(link.getAttribute('href')).toBe('/settings/connections/connections?provider=atlassian')
    expect(box.getByTestId('connection-calls-unreadable-notion').textContent).toContain('pages.appDetailPage.connection_calls_unreadable')
    // A failed read is an error: ErrorNotice, with the hand-off to the agent.
    expect(within(box.getByTestId('connection-calls-unreadable-notion')).getAllByRole('button').length).toBeGreaterThan(0)
  })

  it('says Reconnect for a sign-in the provider refused', () => {
    render(
      <MemoryRouter>
        <ConnectionCallsBox grant={{ approved: [], staged: [READ, NOTION], grants: { atlassian: null, notion: null }, refused: ['atlassian'] }} />
      </MemoryRouter>,
    )
    const box = within(screen.getByTestId('connection-calls'))
    const line = box.getByTestId('connection-calls-refused-atlassian')
    expect(line.textContent).toBe('Atlassian no longer accepts the sign-in. Reconnect Atlassian, then approve these tools here.')
    expect(within(line).getByRole('link').getAttribute('href')).toBe('/settings/connections/connections?provider=atlassian')
    expect(box.queryByTestId('connection-calls-not-connected-atlassian')).toBeNull()
    expect(box.getByTestId('connection-calls-not-connected-notion').textContent).toBe('Connect Notion, then approve these tools here.')
  })

  it('offers the sign-in switch, not a dead Connect, while Kiro Crew holds no sign-in', () => {
    render(
      <MemoryRouter>
        <ConnectionCallsBox grant={{ approved: [], staged: [READ, NOTION], grants: { atlassian: null, notion: null }, crewSignInOff: true }} />
      </MemoryRouter>,
    )
    const box = within(screen.getByTestId('connection-calls'))
    expect(box.queryByTestId('connection-calls-not-connected-atlassian')).toBeNull()
    const line = box.getByTestId('connection-calls-sign-in-off')
    expect(line.textContent).toBe('“MCP sign-in by Kiro Crew” is off. Turn it on, then connect Atlassian and Notion and approve these tools here.')
    const link = within(box.getByTestId('connection-calls-sign-in-off-link')).getByRole('link')
    expect(link.getAttribute('href')).toContain('/settings/developer/feature-previews')
    expect(link.getAttribute('href')).toContain('developer.mcp-sign-in-by-kiro-crew')
    expect(box.queryAllByRole('link').map(a => a.getAttribute('href'))).toEqual([link.getAttribute('href')])
  })

  it('sends a server that keeps its own sign-in to MCP Servers, not to a dead Connect', () => {
    render(
      <MemoryRouter>
        <ConnectionCallsBox grant={{ approved: [], staged: [READ, NOTION], grants: { atlassian: null, notion: null }, connectBlocked: { atlassian: 'not_owned' } }} />
      </MemoryRouter>,
    )
    const box = within(screen.getByTestId('connection-calls'))
    expect(box.queryByTestId('connection-calls-not-connected-atlassian')).toBeNull()
    const line = box.getByTestId('connection-calls-not-owned-atlassian')
    expect(line.textContent).toBe('Remove your Atlassian server in MCP Servers, then connect.')
    expect(within(line).getByRole('link').getAttribute('href')).toBe('/capabilities?tab=mcp-servers')
    expect(box.getByTestId('connection-calls-not-connected-notion').textContent).toBe('Connect Notion, then approve these tools here.')
  })

  it('names the harness and links nowhere while the harness keeps its own sign-ins', () => {
    render(
      <MemoryRouter>
        <ConnectionCallsBox grant={{ approved: [], staged: [READ, NOTION], grants: { atlassian: null, notion: null }, connectBlocked: { atlassian: 'harness_sign_in', notion: 'harness_sign_in' }, chatHarness: 'opencode' }} />
      </MemoryRouter>,
    )
    const box = within(screen.getByTestId('connection-calls'))
    expect(box.queryByTestId('connection-calls-not-connected-atlassian')).toBeNull()
    expect(box.queryByTestId('connection-calls-not-connected-notion')).toBeNull()
    const line = box.getByTestId('connection-calls-harness-sign-in')
    expect(line.textContent).toBe(`Apps can't use Atlassian and Notion with ${acpBackendName({ id: 'opencode' })} yet.`)
    expect(box.queryAllByRole('link')).toEqual([])
  })

  it('renders nothing when the app declares none', () => {
    const { container } = render(<ConnectionCallsBox grant={undefined} />)
    expect(container.innerHTML).toBe('')
  })
})

describe('Connection tools on the app page', () => {
  it('asks for waiting tools in first-time words, also after some were approved', () => {
    const first = { name: 'jira-board', connectionCallsGrant: { approved: [], staged: [READ], grants: HELD } } as unknown as AppInfo
    const staged = stagedGrantsOf(first)
    expect(staged.stagedConnectionCalls).toEqual([READ])
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstApproval).toBe(true)
    const update = { name: 'jira-board', connectionCallsGrant: { approved: [READ], staged: [WRITE], grants: HELD } } as unknown as AppInfo
    // The owner may have left this one unticked, so it is not announced as new.
    expect(stagedGrantsOf(update).firstApproval).toBe(true)
    expect(stagedGrantsOf(update).onlyConnectionCalls).toBe(true)
    const mixed = { ...update, crewApiGrant: { approved: [], staged: ['sessions'] } } as unknown as AppInfo
    expect(stagedGrantsOf(mixed).firstApproval).toBe(false)
    expect(stagedGrantsOf(mixed).onlyConnectionCalls).toBe(false)
  })

  it('offers only tools whose Connection is connected, and sends back the grant id shown', () => {
    const grant = { approved: [], staged: [READ, NOTION], grants: { ...HELD, notion: null } }
    const app = { name: 'jira-board', connectionCallsGrant: grant } as unknown as AppInfo
    expect(stagedGrantsOf(app).stagedConnectionCalls).toEqual([READ])
    expect(connectionCallGrantsShown(grant, [READ])).toEqual(HELD)
    // Nothing to approve while no Connection is connected: no Approve control.
    const none = { name: 'jira-board', connectionCallsGrant: { approved: [], staged: [READ], grants: { atlassian: null } } } as unknown as AppInfo
    expect(stagedGrantsOf(none).hasStagedGrants).toBe(false)
  })

  it('holds nothing back once every tool is approved', () => {
    const app = { name: 'jira-board', connectionCallsGrant: { approved: [READ], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
  })
})
