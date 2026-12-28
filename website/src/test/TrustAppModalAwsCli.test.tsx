/**
 * `permissions.awsCli` is shown at the trust gate before the owner says yes.
 *
 * An app that declares it runs the AWS commands it lists with the person's AWS profiles
 * through the Gateway, and a paid call only after the person confirms that service for
 * the account, so the gate says so in its own box and names each command. The Library
 * builds the gate's target from the manifest's list, from a registry row and from an
 * installed app alike. An app that declares none shows no box. On the app's page, an
 * operation an update added is held back and offered for approval with the other staged
 * grants.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, render, renderHook, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { useAppActions } from '../pages/apps/useAppActions'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import type { AppInfo } from '../pages/appDetailPageTypes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'crew-cloud-drive',
  displayName: 'Crew Cloud Drive',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/crew-cloud-drive',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal AWS CLI disclosure', () => {
  it('names the declaration in its own box when the app declares it', () => {
    const dialog = renderModal({
      ...BASE, ...trustGrants({ awsCli: ['s3api list-objects-v2', 'sts get-caller-identity'] }),
    })
    expect(dialog.getByTestId('trust-aws-cli')).toBeTruthy()
    expect(dialog.getByText(`${K}.aws_cli_heading`)).toBeTruthy()
    expect(dialog.getByText(`${K}.aws_cli_desc`)).toBeTruthy()
    expect(dialog.getByText('aws s3api list-objects-v2')).toBeTruthy()
    expect(dialog.getByText('aws sts get-caller-identity')).toBeTruthy()
  })

  it('shows no such box for an app that declares no operation', () => {
    for (const permissions of [{}, { awsCli: true } as never, { awsCli: [] }, { awsCli: [3] } as never]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-aws-cli')).toBeNull()
      expect(dialog.queryByText(`${K}.aws_cli_heading`)).toBeNull()
      cleanup()
    }
  })
})

describe('useAppActions trust target AWS CLI', () => {
  function wrapper({ children }: { children: ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }

  it('carries the declaration from a registry row and an installed app, only a literal true', () => {
    const manifest = (value: unknown) => ({ permissions: { awsCli: value } })
    const ops = ['s3api list-objects-v2']
    for (const [value, expected] of [[ops, ops], [undefined, undefined]] as const) {
      const row = {
        name: 'crew-cloud-drive', displayName: 'Crew Cloud Drive', description: '', version: '1.0.0', author: '',
        repo: '', origin: 'registry', manifest: manifest(value),
      }
      for (const lists of [{ apps: [], browseApps: [row] }, { apps: [row], browseApps: [] }]) {
        const { result, unmount } = renderHook(
          () => useAppActions({
            ...lists, appsError: null, registryError: null,
            announceAppsChanged: () => {}, sources: [], registriesUnknown: false,
          } as never),
          { wrapper },
        )
        expect(result.current.trustTarget('crew-cloud-drive').awsCli).toEqual(expected)
        unmount()
      }
    }
  })
})

describe('AWS CLI operations on the app page', () => {
  it('offers the held-back operations for approval', () => {
    const app = { name: 'drive', awsCliGrant: { approved: ['sts get-caller-identity'], staged: ['s3api put-object'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedAwsCli).toEqual(['s3api put-object'])
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
  })

  it('holds nothing back once every operation is approved', () => {
    const app = { name: 'drive', awsCliGrant: { approved: ['s3api put-object'], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).stagedAwsCli).toEqual([])
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
  })
})
