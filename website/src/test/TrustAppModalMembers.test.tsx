/**
 * The trust gate names `permissions.members` before the owner says yes.
 *
 * An app that declares it adds Bots of its own to the crew, runs them and retires them
 * (App Kit seam level 36), so the prompt says so in its own box outside the three-row
 * ceiling. Every entry point builds the gate's target through `trustGrants`, which reads
 * only the manifest's literal `true`. An install approves what the prompt showed; an
 * update that adds it waits on the app's page with the other held-back grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { MembersStaged } from '../pages/AppDetailGrantBoxes'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'crew-app',
  displayName: 'Crew App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/crew-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal members disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ members: true }) })
    const box = dialog.getByTestId('trust-members')
    expect(within(box).getByText(`${K}.members_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.members_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { members: 'true' } as never, { members: 1 } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-members')).toBeNull()
      expect(dialog.queryByText(`${K}.members_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('TrustAppModal Crew API note', () => {
  const tools = ['turns.unattended:fs_read']
  it.each([
    ['only tools for its own Bots and chats', tools, 'crew_api_note_own'],
    ['only other scopes', ['bots:chat'], 'crew_api_note'],
    ['both, with none to tick', ['artifacts:read', ...tools], 'crew_api_note_own'],
    ['both, with Bots to tick', ['bots:read', ...tools], 'crew_api_note'],
  ])('names the Bots to tick only when a scope reaches them: %s', (_case, crewApi, note) => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ members: true, crewApi }) })
    const box = dialog.getByTestId('trust-crew-api')
    expect(within(box).getByText(new RegExp(`\\.${note}$`))).toBeTruthy()
  })
})

describe('a held-back permissions.members on the app page', () => {
  it('is offered for approval while an update holds it back', () => {
    const app = { name: 'crew-app', membersGrant: { approved: false, staged: true } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedMembers).toBe(true)
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    render(<MembersStaged />)
    expect(screen.getByTestId('members-staged').textContent).toBe('pages.appDetailPage.grants_reconsent_members')
  })

  it('holds nothing back once approved, or when the manifest does not declare it', () => {
    for (const membersGrant of [{ approved: true, staged: false }, undefined]) {
      const app = { name: 'crew-app', membersGrant } as unknown as AppInfo
      expect(stagedGrantsOf(app).stagedMembers).toBe(false)
      expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    }
  })
})
