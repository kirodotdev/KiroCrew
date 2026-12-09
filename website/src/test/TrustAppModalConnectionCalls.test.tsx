/**
 * `permissions.connectionCalls` before and after the owner says yes.
 *
 * The trust gate lists each declared Connection tool as the `<slug>/<tool>` entry an
 * approval names; installing approves none. On the app's page every entry waits for
 * the owner, is marked while it waits, and a fresh app reads as a first approval.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { connectionCallEntries } from '../components/appstore/connectionCalls'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import { ConnectionCallsBox } from '../pages/AppDetailGrantBoxes'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'jira-panel',
  displayName: 'Jira panel',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/jira-panel',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('Connection tools at the trust gate', () => {
  it('lists every declared tool under its Connection, with the note that the app never gets the sign-in', () => {
    const dialog = renderModal({
      ...BASE,
      ...trustGrants({ connectionCalls: { atlassian: ['getJiraIssue', 'searchJiraIssuesUsingJql'] } }),
    })
    const box = within(dialog.getByTestId('trust-connection-calls'))
    expect(box.getByText(`${K}.connection_calls_heading`)).toBeTruthy()
    expect(box.getByText('atlassian/getJiraIssue')).toBeTruthy()
    expect(box.getByText('atlassian/searchJiraIssuesUsingJql')).toBeTruthy()
    expect(box.getByText(`${K}.connection_calls_note`)).toBeTruthy()
  })

  it('shows no box for an app that declares none', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({}) })
    expect(dialog.queryByTestId('trust-connection-calls')).toBeNull()
  })
})

describe('reading a raw declaration', () => {
  it('keeps only tool names the gateway accepts, each once, in order', () => {
    expect(connectionCallEntries({ atlassian: ['getJiraIssue', 'a/b', 'getJiraIssue', 7], linear: ['list_issues'] }))
      .toEqual(['atlassian/getJiraIssue', 'linear/list_issues'])
    expect(connectionCallEntries(['atlassian'])).toEqual([])
    expect(connectionCallEntries({ atlassian: 'getJiraIssue' })).toEqual([])
    expect(connectionCallEntries(undefined)).toEqual([])
  })
})

describe('Connection tools in the permissions card', () => {
  it('lists every declared entry and marks the held-back one', () => {
    render(<ConnectionCallsBox grant={{ approved: ['atlassian/getJiraIssue'], staged: ['atlassian/createJiraIssue'] }} />)
    const box = within(screen.getByTestId('connection-calls'))
    expect(box.getByTestId('connection-call-atlassian/getJiraIssue').textContent).toBe('atlassian/getJiraIssue')
    expect(box.getByTestId('connection-call-atlassian/createJiraIssue').textContent)
      .toContain('pages.appDetailPage.grant_not_approved')
    expect(box.getByText('connectionCalls')).toBeTruthy()
  })

  it('renders nothing when the app declares none', () => {
    const { container } = render(<ConnectionCallsBox grant={undefined} />)
    expect(container.innerHTML).toBe('')
  })
})

describe('Connection tools on the app page', () => {
  it('offers the held-back entries for approval, and a fresh app reads as a first approval', () => {
    const first = { name: 'jira-panel', connectionCallsGrant: { approved: [], staged: ['atlassian/getJiraIssue'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(first)
    expect(staged.stagedConnectionCalls).toEqual(['atlassian/getJiraIssue'])
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstApproval).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    const update = { name: 'jira-panel', connectionCallsGrant: { approved: ['atlassian/getJiraIssue'], staged: ['atlassian/createJiraIssue'] } } as unknown as AppInfo
    expect(stagedGrantsOf(update).firstApproval).toBe(false)
    expect(stagedGrantsOf(update).stagedConnectionCalls).toEqual(['atlassian/createJiraIssue'])
  })

  it('holds nothing back once every entry is approved', () => {
    const app = { name: 'jira-panel', connectionCallsGrant: { approved: ['atlassian/getJiraIssue'], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
  })
})
