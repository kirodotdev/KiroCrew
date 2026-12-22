/**
 * `permissions.kiroOperations` before and after the owner says yes.
 *
 * The trust gate lists each declared Kiro operation, because the install consent
 * approves the names it shows. On the app's page, a name an update added is held
 * back and offered for approval with the other staged grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import { KiroOperationsBox, StagedCodeList } from '../pages/AppDetailGrantBoxes'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'widgets',
  displayName: 'Widgets',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/widgets',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('Kiro operations at the trust gate', () => {
  it('lists every declared operation with the note that the app never gets the sign-in', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ kiroOperations: ['GetWidget', 'ListWidgets'] }) })
    const box = within(dialog.getByTestId('trust-kiro-operations'))
    expect(box.getByText(`${K}.kiro_operations_heading`)).toBeTruthy()
    expect(box.getByText('GetWidget')).toBeTruthy()
    expect(box.getByText('ListWidgets')).toBeTruthy()
    expect(box.getByText(`${K}.kiro_operations_note`)).toBeTruthy()
  })

  it('lets a long name break in the trust prompt', () => {
    const long = 'G' + 'x'.repeat(63)
    const dialog = renderModal({ ...BASE, ...trustGrants({ kiroOperations: [long] }) })
    expect(within(dialog.getByTestId('trust-kiro-operations')).getByText(long).className).toContain('break-all')
  })

  it('shows no box for an app that declares none', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({}) })
    expect(dialog.queryByTestId('trust-kiro-operations')).toBeNull()
  })
})

describe('Kiro operations in the permissions card', () => {
  it('lists every declared name and marks the held-back one', () => {
    render(<KiroOperationsBox grant={{ approved: ['GetWidget'], staged: ['ListWidgets'] }} />)
    const box = within(screen.getByTestId('kiro-operations'))
    expect(box.getByTestId('kiro-operation-GetWidget').textContent).toBe('GetWidget')
    expect(box.getByTestId('kiro-operation-ListWidgets').textContent).toContain('pages.appDetailPage.grant_not_approved')
  })

  it('lets a 64-character name break instead of being clipped on a narrow screen', () => {
    const long = 'G' + 'x'.repeat(63)
    render(<KiroOperationsBox grant={{ approved: [long], staged: [] }} />)
    expect(screen.getByTestId(`kiro-operation-${long}`).className).toContain('break-all')
    render(<StagedCodeList label="held" entries={[long]} testId="staged-long" />)
    expect(within(screen.getByTestId('staged-long')).getByText(long).className).toContain('break-words')
  })

  it('renders nothing when the app declares none', () => {
    const { container } = render(<KiroOperationsBox grant={undefined} />)
    expect(container.innerHTML).toBe('')
  })
})

describe('Kiro operations on the app page', () => {
  it('offers the held-back names for approval', () => {
    const app = { name: 'widgets', kiroOperationsGrant: { approved: ['GetWidget'], staged: ['ListWidgets'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedKiroOperations).toEqual(['ListWidgets'])
    expect(staged.hasStagedGrants).toBe(true)
  })

  it('reads a first install, where no name was ever approved, as a first approval', () => {
    const first = { name: 'widgets', kiroOperationsGrant: { approved: [], staged: ['GetWidget'] } } as unknown as AppInfo
    expect(stagedGrantsOf(first).firstKiroApproval).toBe(true)
    const update = { name: 'widgets', kiroOperationsGrant: { approved: ['GetWidget'], staged: ['ListWidgets'] } } as unknown as AppInfo
    expect(stagedGrantsOf(update).firstKiroApproval).toBe(false)
    const mixed = { ...first, browserSitesGrant: { approved: [], staged: ['https://a.example/x'] } } as unknown as AppInfo
    expect(stagedGrantsOf(mixed).firstKiroApproval).toBe(false)
  })

  it('reads only never-approved install-held families as a first approval', () => {
    const first = {
      name: 'widgets',
      approvedGrants: { api: ['/api/browser/media'], events: [] },
      manifest: { permissions: { api: ['/api/browser/media'], bots: ['read'] } },
      browserGrant: { approved: [], staged: ['view'], preview: false },
      browserSitesGrant: { approved: [], staged: ['https://a.example/x'] },
    } as unknown as AppInfo
    expect(stagedGrantsOf(first).firstApproval).toBe(true)
    const approvedBefore = { ...first, browserSitesGrant: { approved: ['https://a.example/y'], staged: ['https://a.example/x'] } } as unknown as AppInfo
    expect(stagedGrantsOf(approvedBefore).firstApproval).toBe(false)
    const botApproved = { ...first, approvedGrants: { api: ['/api/browser/media'], events: [], bots: ['read'] }, manifest: { permissions: { bots: ['read', 'write'] } } } as unknown as AppInfo
    expect(stagedGrantsOf(botApproved).firstApproval).toBe(false)
    const widened = { ...first, approvedGrants: { api: [], events: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(widened).firstApproval).toBe(false)
    const flag = { ...first, slackGrant: { approved: false, staged: true } } as unknown as AppInfo
    expect(stagedGrantsOf(flag).firstApproval).toBe(false)
    const tool = (name: string) => ({ name, description: name, entry: `${name}@d1` })
    const toolTurnedOff = { ...first, agentToolsGrant: { approved: [], staged: [tool('b')], revoked: [tool('a')] } } as unknown as AppInfo
    expect(stagedGrantsOf(toolTurnedOff).firstApproval).toBe(false)
    expect(stagedGrantsOf({ ...toolTurnedOff, agentToolsGrant: { approved: [], staged: [tool('b')] } } as unknown as AppInfo).firstApproval).toBe(true)
    // An install approves the tools its card listed: they are no earlier approval of the rest.
    expect(stagedGrantsOf({ ...first, agentToolsGrant: { approved: [tool('a')], staged: [] } } as unknown as AppInfo).firstApproval).toBe(true)
    expect(stagedGrantsOf({ ...first, agentToolsGrant: { approved: [tool('a')], staged: [tool('b')] } } as unknown as AppInfo).firstApproval).toBe(false)
    expect(stagedGrantsOf({ name: 'widgets' } as unknown as AppInfo).firstApproval).toBe(false)
  })

  it('holds nothing back once every name is approved', () => {
    const app = { name: 'widgets', kiroOperationsGrant: { approved: ['GetWidget'], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
  })
})
