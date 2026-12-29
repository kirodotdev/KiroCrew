/**
 * The trust gate names `permissions.pods` before the owner says yes.
 *
 * An app that declares it reads a running pod's API and hands the owner a pod's
 * sign-in link (App Kit seam level 79) and, on a Linux host without systemd, starts,
 * restarts and deletes pods (level 107), each only for a pod running the checkout it
 * names. The prompt says so in its own box. Every entry point builds the gate's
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
import enManual from '../i18n/locales/en.manual.json'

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
    expect(screen.getByTestId('pods-staged').textContent).toBe(`pages.appDetailPage.grants_reconsent_pods pages.appDetailPage.grants_reconsent_pods_lifecycle ${K}.pods_lifecycle_files`)
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const podsGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'pod-app', podsGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedPods).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})

describe('the pods permission texts name what it allows', () => {
  it('names start, restart and delete on the trust prompt, the held-back line and its label', () => {
    const m = enManual as unknown as {
      components: { appstore: { trustAppModal: Record<string, string> } }
      pages: { appDetailPage: Record<string, string> }
    }
    const desc = m.components.appstore.trustAppModal.pods_lifecycle_desc
    expect(desc).toContain('On a Linux host without systemd')
    expect(desc).toContain('start, restart and delete a pod for a checkout it names')
    expect(desc).toContain('list pods, and read their status and logs')
    const line = m.pages.appDetailPage.grants_reconsent_pods_lifecycle
    expect(line).toContain('starting, restarting and deleting a pod for a checkout it names')
    expect(line).toContain('listing pods, and reading their status and logs')
    expect(m.components.appstore.trustAppModal.pods_lifecycle_files)
      .toBe('The pod runs the code in that checkout outside the sandbox, so that code can read and change your files.')
    expect(m.pages.appDetailPage.grant_label_pods).toBe('Pod reads, starts, restarts and deletes')
  })

  it('shows the lifecycle sentence and what the code can reach in the trust box and on the held-back line', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ pods: true }) })
    expect(within(dialog.getByTestId('trust-pods')).getByText(`${K}.pods_lifecycle_desc`)).toBeTruthy()
    expect(within(dialog.getByTestId('trust-pods')).getByText(`${K}.pods_lifecycle_files`)).toBeTruthy()
    cleanup()
    render(<PodsStaged />)
    expect(screen.getByTestId('pods-staged').textContent).toContain('pages.appDetailPage.grants_reconsent_pods_lifecycle')
    expect(screen.getByTestId('pods-staged').textContent).toContain(`${K}.pods_lifecycle_files`)
  })
})
