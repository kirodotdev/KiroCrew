/**
 * The trust gate names `permissions.webhookConnections` before the owner says yes.
 *
 * An app that declares it makes webhook tokens for its own Bots and chats (App Kit seam
 * level 112). The prompt says so in its own box, the app's page names it, and an update
 * that adds it waits there with the other held-back grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { WebhookConnectionsBox, WebhookConnectionsStaged } from '../pages/AppDetailGrantBoxes'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'wired-app',
  displayName: 'Wired App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/wired-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal webhook connections disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ webhookConnections: true }) })
    const box = dialog.getByTestId('trust-webhook-connections')
    expect(within(box).getByText(`${K}.webhook_connections_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.webhook_connections_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { webhookConnections: 'true' } as never, { webhookConnections: 1 } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-webhook-connections')).toBeNull()
      expect(dialog.queryByText(`${K}.webhook_connections_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('a held-back permissions.webhookConnections on the app page', () => {
  it('is offered for approval while an update holds it back', () => {
    const app = { name: 'wired-app', webhookConnectionsGrant: { approved: false, staged: true } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedWebhookConnections).toBe(true)
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    render(<WebhookConnectionsStaged />)
    expect(screen.getByTestId('webhook-connections-staged').textContent).toBe('pages.appDetailPage.grants_reconsent_webhook_connections')
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const webhookConnectionsGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'wired-app', webhookConnectionsGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedWebhookConnections).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})

describe('WebhookConnectionsBox', () => {
  it('says what the app may do and names the manifest key', () => {
    render(<WebhookConnectionsBox />)
    const box = screen.getByTestId('webhook-connections')
    expect(within(box).getByText('pages.appDetailPage.webhook_connections_desc')).toBeTruthy()
    expect(within(box).getByText('webhookConnections')).toBeTruthy()
  })
})
