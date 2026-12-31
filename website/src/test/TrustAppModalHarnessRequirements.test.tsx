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
import { hasPermissionsWaiting } from '../components/appstore/stagedGrants'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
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

  it('leaves out a name this host does not know, since it grants nothing', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ harnessRequirements: ['tools_allowlist', 'from_a_newer_host'] }) })
    const box = within(dialog.getByTestId('trust-harness-requirements'))
    expect(box.getByText('tools_allowlist')).toBeTruthy()
    expect(box.queryByText('from_a_newer_host')).toBeNull()
  })

  it('shows no box when every declared name is unknown', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ harnessRequirements: ['from_a_newer_host'] }) })
    // The prompt itself rendered; only the box is absent.
    expect(dialog.getByText(`${K}.title Seats`)).toBeTruthy()
    expect(dialog.queryByTestId('trust-harness-requirements')).toBeNull()
  })
})

describe('harness requirements in the permissions card', () => {
  it('lists every declared name and marks the held-back one', () => {
    render(<HarnessRequirementsBox grant={{ approved: [], staged: ['tools_allowlist'] }} />)
    const box = within(screen.getByTestId('harness-requirements'))
    expect(box.getByText('pages.appDetailPage.harness_requirements_card_heading')).toBeTruthy()
    expect(box.getByTestId('harness-requirement-tools_allowlist').textContent).toContain('pages.appDetailPage.grant_not_approved')
  })

  it('shows the held-back mark as the shared warning badge', () => {
    render(<HarnessRequirementsBox grant={{ approved: [], staged: ['tools_allowlist'] }} />)
    const item = within(screen.getByTestId('harness-requirement-tools_allowlist'))
    const mark = item.getByText('pages.appDetailPage.grant_not_approved')
    // Badge's warn variant: a rounded pill on the warning background.
    expect(mark.className).toContain('rounded-full')
    expect(mark.className).toContain('bg-warn-subtle')
    expect(mark.className).toContain('text-warn-text')
  })

  // jsdom does no layout, so this pins the classes that decide it: the name is
  // one unbreakable chip, and the badge moves to its own line when the card is narrow.
  it('keeps the name whole and lets the badge wrap below it', () => {
    render(<HarnessRequirementsBox grant={{ approved: [], staged: ['tools_allowlist'] }} />)
    const item = screen.getByTestId('harness-requirement-tools_allowlist')
    const chip = within(item).getByText('tools_allowlist')
    expect(chip.tagName).toBe('CODE')
    expect(chip.className.split(/\s+/)).toContain('whitespace-nowrap')
    expect(chip.className).not.toMatch(/break-(all|words)|wrap-anywhere/)
    expect(item.className.split(/\s+/)).toContain('flex-wrap')
    expect(within(item).getByText('pages.appDetailPage.grant_not_approved')).toBeTruthy()
  })

  it('shows no mark on an approved name', () => {
    render(<HarnessRequirementsBox grant={{ approved: ['tools_allowlist'], staged: [] }} />)
    const item = screen.getByTestId('harness-requirement-tools_allowlist')
    expect(item.textContent).toContain('tools_allowlist')
    expect(item.textContent).not.toContain('pages.appDetailPage.grant_not_approved')
  })

  it('names no manifest key, only the heading, the names and their status', () => {
    render(<HarnessRequirementsBox grant={{ approved: [], staged: ['tools_allowlist'] }} />)
    const box = screen.getByTestId('harness-requirements')
    expect(box.textContent).toContain('pages.appDetailPage.harness_requirements_card_heading')
    expect(box.textContent).not.toContain('pages.appDetailPage.session_approval_manifest_key')
    expect(box.textContent).not.toContain('harnessRequirements')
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
