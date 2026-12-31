/**
 * The trust gate names `permissions.slack` before the owner says yes.
 *
 * An app that declares it posts and edits its own messages in the Slack channels the
 * owner set up for Kiro Crew, and replies under a thread it started (App Kit seam
 * level 50). The prompt says so in its own box. Every entry point builds the
 * gate's target through `trustGrants`, which reads only the manifest's literal `true`.
 * An install approves what the prompt showed; an update that adds it waits on the
 * app's page with the other held-back grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { SlackStaged } from '../pages/AppDetailGrantBoxes'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'board-app',
  displayName: 'Board App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/board-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal Slack disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ slack: true }) })
    const box = dialog.getByTestId('trust-slack')
    expect(within(box).getByText(`${K}.slack_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.slack_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { slack: 'true' } as never, { slack: 1 } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-slack')).toBeNull()
      expect(dialog.queryByText(`${K}.slack_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('a held-back permissions.slack on the app page', () => {
  it('is offered for approval while an update holds it back', () => {
    const app = { name: 'board-app', slackGrant: { approved: false, staged: true } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedSlack).toBe(true)
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    render(<SlackStaged />)
    expect(screen.getByTestId('slack-staged').textContent).toBe('pages.appDetailPage.grants_reconsent_slack')
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const slackGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'board-app', slackGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedSlack).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})
