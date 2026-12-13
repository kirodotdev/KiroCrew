/**
 * The trust gate names `permissions.pullRequests` before the owner says yes.
 *
 * An app that declares it reads a pull request, and its checks, under the owner's
 * code site sign-in, through the gateway's own provider cache (App Kit seam level
 * 96). The prompt says so in its own box. Every entry point builds the gate's target
 * through `trustGrants`, which reads only the manifest's literal `true`. An install
 * approves what the prompt showed; an update that adds it waits on the app's page
 * with the other held-back grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { PullRequestsStaged } from '../pages/AppDetailGrantBoxes'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'pr-app',
  displayName: 'PR App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/pr-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal pull requests disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ pullRequests: true }) })
    const box = dialog.getByTestId('trust-pull-requests')
    expect(within(box).getByText(`${K}.pull_requests_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.pull_requests_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { pullRequests: 'true' } as never, { pullRequests: 1 } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-pull-requests')).toBeNull()
      expect(dialog.queryByText(`${K}.pull_requests_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('a held-back permissions.pullRequests on the app page', () => {
  it('is offered for approval while an update holds it back', () => {
    const app = { name: 'pr-app', pullRequestsGrant: { approved: false, staged: true } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedPullRequests).toBe(true)
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    render(<PullRequestsStaged />)
    expect(screen.getByTestId('pull-requests-staged').textContent).toBe('pages.appDetailPage.grants_reconsent_pull_requests')
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const pullRequestsGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'pr-app', pullRequestsGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedPullRequests).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})
