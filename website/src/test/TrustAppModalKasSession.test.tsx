/**
 * `permissions.kasSession` at the trust gate and on the app's page: the prompt lists
 * every mode and settings key, and an update's added entry waits for the owner.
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
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'specboard',
  displayName: 'Spec Board',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/specboard',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('KAS session at the trust gate', () => {
  it('lists each mode and settings key it may start its chats with', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ kasSession: { modes: ['spec'], settings: ['_specWorkflowTasks'] } }) })
    const box = within(dialog.getByTestId('trust-kas-session'))
    expect(box.getByText(`${K}.kas_session_heading`)).toBeTruthy()
    expect(box.getByText('mode spec')).toBeTruthy()
    expect(box.getByText('setting _specWorkflowTasks')).toBeTruthy()
    expect(box.getByText(`${K}.kas_session_note`)).toBeTruthy()
  })

  it('shows no box for an app that declares none', () => {
    expect(renderModal({ ...BASE, ...trustGrants({}) }).queryByTestId('trust-kas-session')).toBeNull()
  })

  it('reads a malformed declaration as none', () => {
    expect(trustGrants({ kasSession: ['spec'] }).kasSession).toBeUndefined()
    expect(trustGrants({ kasSession: { modes: [1] } }).kasSession).toBeUndefined()
  })
})

describe('KAS session on the app page', () => {
  it('offers an added entry for approval', () => {
    const app = { name: 'specboard', kasSessionGrant: { approved: ['mode:spec'], staged: ['setting:_specWorkflowTasks'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedKasSession).toEqual(['setting:_specWorkflowTasks'])
    expect(staged.hasStagedGrants).toBe(true)
    expect(hasPermissionsWaiting(app)).toBe(true)
  })

  it('holds nothing back once every entry is approved', () => {
    const app = { name: 'specboard', kasSessionGrant: { approved: ['mode:spec'], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    expect(hasPermissionsWaiting(app)).toBe(false)
  })
})
