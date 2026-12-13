/**
 * The trust gate names `permissions.pods` before the owner says yes.
 *
 * An app that declares it reads a running pod's API and hands the owner a pod's
 * sign-in link, each only for a pod running the checkout it names (App Kit seam
 * level 79). The prompt says so in its own box. Every entry point builds the gate's
 * target through `trustGrants`, which reads only the manifest's literal `true`. An
 * install approves what the prompt showed; an update that adds it waits on the app's
 * page with the other held-back grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { PodsStaged } from '../pages/AppDetailGrantBoxes'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'pod-app',
  displayName: 'Pod App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/pod-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal pods disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ pods: true }) })
    const box = dialog.getByTestId('trust-pods')
    expect(within(box).getByText(`${K}.pods_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.pods_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { pods: 'true' } as never, { pods: 1 } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-pods')).toBeNull()
      expect(dialog.queryByText(`${K}.pods_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('a held-back permissions.pods on the app page', () => {
  it('is offered for approval while an update holds it back', () => {
    const app = { name: 'pod-app', podsGrant: { approved: false, staged: true } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedPods).toBe(true)
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    render(<PodsStaged />)
    expect(screen.getByTestId('pods-staged').textContent).toBe('pages.appDetailPage.grants_reconsent_pods')
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const podsGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'pod-app', podsGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedPods).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})
