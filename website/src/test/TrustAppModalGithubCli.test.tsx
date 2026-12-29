/**
 * The trust gate lists every `permissions.githubCli` command before the owner says yes.
 *
 * An app that declares it has the gateway run those `gh` commands with the person's gh
 * login (App Kit seam level 32), so the prompt shows each command, as written, in its
 * own box. Every entry point builds the gate's target through `trustGrants`.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'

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

describe('TrustAppModal gh command disclosure', () => {
  it('lists each declared command in its own box', () => {
    const commands = ['GET repos/{owner}/{repo}/pulls/{number}', 'POST repos/{owner}/{repo}/issues/{number}/comments']
    const dialog = renderModal({ ...BASE, ...trustGrants({ githubCli: commands }) })
    const box = dialog.getByTestId('trust-github-cli')
    expect(within(box).getByText(`${K}.github_cli_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.github_cli_note`)).toBeTruthy()
    for (const command of commands) expect(within(box).getByText(command)).toBeTruthy()
  })

  it('shows no such box when nothing is declared, or the value is not a list', () => {
    for (const permissions of [{}, { githubCli: [] }, { githubCli: 'GET user' } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-github-cli')).toBeNull()
      cleanup()
    }
  })
})
