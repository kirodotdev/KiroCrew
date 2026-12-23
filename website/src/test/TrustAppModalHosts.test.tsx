/**
 * The trust gate names `permissions.hosts` before the owner says yes.
 *
 * An app that declares it launches and removes its own remote hosts through core's
 * cloud launcher, in the owner's AWS account and inside the owner's `app_hosts` limits
 * (App Kit seam level 105). The prompt says so in its own box. Every entry point builds
 * the gate's target through `trustGrants`, which reads only the manifest's literal
 * `true`. An install approves what the prompt showed; an update that adds it waits on
 * the app's page with the other held-back grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { HostsStaged } from '../pages/AppDetailGrantBoxes'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'host-app',
  displayName: 'Host App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/host-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal hosts disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ hosts: true }) })
    const box = dialog.getByTestId('trust-hosts')
    expect(within(box).getByText(`${K}.hosts_heading`)).toBeTruthy()
    // The key, then the two values it is given: the price of the default sizes.
    expect(within(box).getByText(`${K}.hosts_desc $0.13 $0.17`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { hosts: 'true' } as never, { hosts: 1 } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-hosts')).toBeNull()
      expect(dialog.queryByText(`${K}.hosts_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('a held-back permissions.hosts on the app page', () => {
  it('is offered for approval while an update holds it back', () => {
    const app = { name: 'host-app', hostsGrant: { approved: false, staged: true } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedHosts).toBe(true)
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    render(<HostsStaged />)
    expect(screen.getByTestId('hosts-staged').textContent).toBe('pages.appDetailPage.grants_reconsent_hosts $0.13 $0.17')
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const hostsGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'host-app', hostsGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedHosts).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})
