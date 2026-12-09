/**
 * The trust gate names `permissions.unattended` before the owner says yes.
 *
 * An app that declares it runs tasks of its own agents with nobody watching (App Kit
 * seam level 44): a call is approved without a prompt only inside the task's
 * allowlist and the app's own folder, and every other one is refused. The prompt says
 * so in its own box. Every entry point builds the gate's target through `trustGrants`,
 * which reads only the manifest's literal `true`. An install approves what the prompt
 * showed; an update that adds it waits on the app's page with the other held-back
 * grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { UnattendedStaged } from '../pages/AppDetailGrantBoxes'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'review-app',
  displayName: 'Review App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/review-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal unattended disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ unattended: true }) })
    const box = dialog.getByTestId('trust-unattended')
    expect(within(box).getByText(`${K}.unattended_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.unattended_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { unattended: 'true' } as never, { unattended: 1 } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-unattended')).toBeNull()
      expect(dialog.queryByText(`${K}.unattended_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('a held-back permissions.unattended on the app page', () => {
  it('is offered for approval while an update holds it back', () => {
    const app = { name: 'review-app', unattendedGrant: { approved: false, staged: true } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedUnattended).toBe(true)
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    render(<UnattendedStaged />)
    expect(screen.getByTestId('unattended-staged').textContent).toBe('pages.appDetailPage.grants_reconsent_unattended')
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const unattendedGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'review-app', unattendedGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedUnattended).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})
