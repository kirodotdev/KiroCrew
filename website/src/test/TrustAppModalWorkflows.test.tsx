/**
 * The trust gate lists every `permissions.workflows` id before the owner says yes.
 *
 * An app that declares it runs the Dynamic Workflows it ships as itself (App Kit seam
 * level 35), so the prompt shows each workflow id, as written, in its own box. Every entry
 * point builds the gate's target through `trustGrants`.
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
  name: 'research-app',
  displayName: 'Research App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/research-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal workflow disclosure', () => {
  it('lists each declared workflow in its own box', () => {
    const workflows = ['research', 'summarize']
    const dialog = renderModal({ ...BASE, ...trustGrants({ workflows }) })
    const box = dialog.getByTestId('trust-workflows')
    expect(within(box).getByText(`${K}.workflows_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.workflows_note`)).toBeTruthy()
    for (const id of workflows) expect(within(box).getByText(id)).toBeTruthy()
  })

  it('shows no such box when nothing is declared, or the value is not a list', () => {
    for (const permissions of [{}, { workflows: [] }, { workflows: 'research' } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-workflows')).toBeNull()
      cleanup()
    }
  })
})
