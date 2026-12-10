/**
 * `permissions.skills: "own"` is shown at the trust gate before the owner says yes.
 *
 * An app that declares it writes skills of its own for the person, each new or changed
 * one held for the owner's approval, so the gate says so in its own box. The target
 * carries it only for the literal `"own"`; any other value shows nothing.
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
  name: 'quartizo',
  displayName: 'Quartizo',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/quartizo',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal own-skills disclosure', () => {
  it('names the declaration in its own box when the app declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ skills: 'own' }) })
    expect(dialog.getByTestId('trust-skills-own')).toBeTruthy()
    expect(dialog.getByText(`${K}.skills_own_heading`)).toBeTruthy()
    expect(dialog.getByText(`${K}.skills_own_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or not as "own"', () => {
    for (const permissions of [{}, { skills: true }, { skills: 'all' }, { skills: '' }]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions as never) })
      expect(dialog.queryByTestId('trust-skills-own')).toBeNull()
      cleanup()
    }
  })
})
