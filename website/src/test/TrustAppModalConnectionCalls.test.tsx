/**
 * `permissions.connectionCalls` before and after the owner says yes.
 *
 * The trust gate lists each declared `<connection>/<tool>` entry and says installing
 * approves none of them. On the app's page every entry is listed, a held-back one is
 * marked, and the held-back ones are offered for approval as a first approval.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { connectionCallEntries, trustGrants } from '../components/appstore/trustGrants'
import { connectionCallLabel } from '../components/appstore/connectionCallLabel'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import { ConnectionCallsBox } from '../pages/AppDetailGrantBoxes'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'
const READ = 'atlassian/getJiraIssue'
const WRITE = 'atlassian/createJiraIssue'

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
    render(<ConnectionCallsBox grant={{ approved: [READ], staged: [WRITE] }} />)
    const box = within(screen.getByTestId('connection-calls'))
    expect(box.getByTestId(`connection-call-${READ}`).textContent).toBe('Atlassian · getJiraIssue')
    expect(box.getByTestId(`connection-call-${WRITE}`).textContent).toContain('pages.appDetailPage.grant_not_approved')
    // On a narrow screen the entry may break at the separator, never mid-name, and the
    // status sits on its own line.
    expect(box.getByTestId(`connection-call-${READ}`).className).toContain('break-words')
    expect(box.getByTestId(`connection-call-${READ}`).className).not.toContain('break-all')
    expect(box.getByText('pages.appDetailPage.grant_not_approved').className).toContain('block')
    expect(box.getByText('connectionCalls')).toBeTruthy()
  })

  it('renders nothing when the app declares none', () => {
    const { container } = render(<ConnectionCallsBox grant={undefined} />)
    expect(container.innerHTML).toBe('')
  })
})

describe('Connection tools on the app page', () => {
  it('offers a fresh install as a first approval and an update as more', () => {
    const first = { name: 'jira-board', connectionCallsGrant: { approved: [], staged: [READ] } } as unknown as AppInfo
    const staged = stagedGrantsOf(first)
    expect(staged.stagedConnectionCalls).toEqual([READ])
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstApproval).toBe(true)
    const update = { name: 'jira-board', connectionCallsGrant: { approved: [READ], staged: [WRITE] } } as unknown as AppInfo
    expect(stagedGrantsOf(update).firstApproval).toBe(false)
  })

  it('holds nothing back once every tool is approved', () => {
    const app = { name: 'jira-board', connectionCallsGrant: { approved: [READ], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
  })
})
