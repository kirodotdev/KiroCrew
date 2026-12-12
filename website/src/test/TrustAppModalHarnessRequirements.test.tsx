/**
 * `permissions.harnessRequirements` at the trust gate and on the app's page.
 *
 * Like `kiroOperations`, an install approves none of it: the trust prompt says what
 * the app may ask for, and the app's page holds every declared name until the owner
 * approves it there. The gateway's waiting signal (the bell note, `permissionsWaiting`,
 * the CLI column) counts the same held names, so the page must offer them.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { hasPermissionsWaiting, stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import { HarnessRequirementsBox } from '../pages/AppDetailGrantBoxes'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'seats',
  displayName: 'Seats',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/seats',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('harness requirements at the trust gate', () => {
  it('says the app may ask for a held run, and that installing approves none of it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ harnessRequirements: ['tools_allowlist'] }) })
    const box = within(dialog.getByTestId('trust-harness-requirements'))
    expect(box.getByText(`${K}.harness_requirements_heading`)).toBeTruthy()
    expect(box.getByText('tools_allowlist')).toBeTruthy()
    expect(box.getByText(`${K}.harness_requirements_note`)).toBeTruthy()
  })

  it('shows no box for an app that declares none', () => {
    expect(renderModal({ ...BASE, ...trustGrants({}) }).queryByTestId('trust-harness-requirements')).toBeNull()
  })
})

describe('harness requirements in the permissions card', () => {
  it('lists every declared name and marks the held-back one', () => {
    render(<HarnessRequirementsBox grant={{ approved: [], staged: ['tools_allowlist'] }} />)
    const box = within(screen.getByTestId('harness-requirements'))
    expect(box.getByText('pages.appDetailPage.harness_requirements_card_heading')).toBeTruthy()
    expect(box.getByTestId('harness-requirement-tools_allowlist').textContent).toContain('pages.appDetailPage.grant_not_approved')
  })

  it('renders nothing when the app declares none', () => {
    const { container } = render(<HarnessRequirementsBox grant={undefined} />)
    expect(container.innerHTML).toBe('')
  })
})

describe('harness requirements on the app page', () => {
  it('offers the held names for approval, so the page agrees with the waiting signal', () => {
    const app = { name: 'seats', harnessRequirementsGrant: { approved: [], staged: ['tools_allowlist'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedHarnessRequirements).toEqual(['tools_allowlist'])
    expect(staged.hasStagedGrants).toBe(true)
    expect(hasPermissionsWaiting(app)).toBe(true)
    // An install approves none of it: a fresh install asks for it as a first approval.
    expect(staged.firstApproval).toBe(true)
  })

  it('reads an update that adds a name next to an approved one as a re-approval', () => {
    const app = { name: 'seats', harnessRequirementsGrant: { approved: ['tools_allowlist'], staged: ['later'] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).firstApproval).toBe(false)
  })

  it('holds nothing back once every name is approved', () => {
    const app = { name: 'seats', harnessRequirementsGrant: { approved: ['tools_allowlist'], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    expect(hasPermissionsWaiting(app)).toBe(false)
  })
})
