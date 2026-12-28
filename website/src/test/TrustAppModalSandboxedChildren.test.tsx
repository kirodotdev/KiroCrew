/**
 * The trust gate names `permissions.sandboxedChildren` before the owner says yes.
 *
 * An app that declares it keeps programs of its own running in the sandbox (App Kit
 * seam level 29), so the prompt says so in its own box outside the three-row
 * ceiling. Every entry point builds the gate's target through `trustGrants`, which
 * reads only the manifest's literal `true`.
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
  name: 'build-app',
  displayName: 'Build App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/build-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal sandboxed children disclosure', () => {
  it('names the declaration in its own box when the manifest declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ sandboxedChildren: true }) })
    const box = dialog.getByTestId('trust-sandboxed-children')
    expect(within(box).getByText(`${K}.sandboxed_children_heading`)).toBeTruthy()
    expect(within(box).getByText(`${K}.sandboxed_children_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or declares it loosely', () => {
    for (const permissions of [{}, { sandboxedChildren: 'true' } as never, undefined]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-sandboxed-children')).toBeNull()
      expect(dialog.queryByText(`${K}.sandboxed_children_heading`)).toBeNull()
      cleanup()
    }
  })
})
