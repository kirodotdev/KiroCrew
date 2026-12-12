/**
 * `permissions.hostData` is shown at the trust gate before the owner says yes.
 *
 * An app that declares it has the gateway read or edit some of the person's own records
 * for it (the registered AWS profiles, the artifact library), so the gate says so in its
 * own box with one plain line per declared entry, and an entry the dashboard does not
 * know shows nothing. The Library builds the gate's target from the manifest's list,
 * from a registry row and from an installed app alike. On the app's page, an entry an
 * update added is held back and offered for approval with the other staged grants.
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
import { knownHostData } from '../components/appstore/hostData'
import { useAppActions } from '../pages/apps/useAppActions'
import { stagedGrantsOf } from '../pages/appDetailPageStagedGrants'
import { HostDataStaged, hostDataLabels } from '../pages/AppDetailGrantBoxes'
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

describe('TrustAppModal host data disclosure', () => {
  it('lists each declared entry in its own box', () => {
    const dialog = renderModal({
      ...BASE, ...trustGrants({ hostData: ['artifacts.read', 'awsProfiles.read', 'awsProfiles.edit'] }),
    })
    const box = within(dialog.getByTestId('trust-host-data'))
    expect(box.getByText(`${K}.host_data_heading`)).toBeTruthy()
    expect(box.getByText(`${K}.host_data_desc`)).toBeTruthy()
    const lines = box.getAllByRole('listitem').map(li => li.textContent)
    expect(lines).toEqual([
      `${K}.host_data_aws_profiles_read`,
      `${K}.host_data_aws_profiles_edit`,
      `${K}.host_data_artifacts_read`,
    ])
  })

  it('shows no box for an app that declares no known entry', () => {
    for (const permissions of [{}, { hostData: true } as never, { hostData: [] }, { hostData: ['artifacts.write'] }]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-host-data')).toBeNull()
      expect(dialog.queryByText(`${K}.host_data_heading`)).toBeNull()
      cleanup()
    }
  })

  it('lists the backup copies in their own box, apart from the records', () => {
    const dialog = renderModal({
      ...BASE, ...trustGrants({ hostData: ['export.sessions', 'artifacts.read', 'export.snapshot', 'export.conversations'] }),
    })
    const records = within(dialog.getByTestId('trust-host-data'))
    expect(records.getAllByRole('listitem').map(li => li.textContent)).toEqual([`${K}.host_data_artifacts_read`])
    const copies = within(dialog.getByTestId('trust-host-exports'))
    expect(copies.getByText(`${K}.host_data_exports_heading`)).toBeTruthy()
    expect(copies.getByText(`${K}.host_data_exports_desc`)).toBeTruthy()
    expect(copies.getAllByRole('listitem').map(li => li.textContent)).toEqual([
      `${K}.host_data_export_snapshot`,
      `${K}.host_data_export_sessions`,
      `${K}.host_data_export_conversations`,
    ])
    cleanup()
    const onlyCopies = renderModal({ ...BASE, ...trustGrants({ hostData: ['export.snapshot'] }) })
    expect(onlyCopies.queryByTestId('trust-host-data')).toBeNull()
    expect(onlyCopies.getByTestId('trust-host-exports')).toBeTruthy()
  })

  it('gives the chat pictures their own line, after the sessions copy', () => {
    const dialog = renderModal({
      ...BASE, ...trustGrants({ hostData: ['export.sessions.attachments', 'export.sessions'] }),
    })
    expect(dialog.queryByTestId('trust-host-data')).toBeNull()
    const copies = within(dialog.getByTestId('trust-host-exports'))
    expect(copies.getAllByRole('listitem').map(li => li.textContent)).toEqual([
      `${K}.host_data_export_sessions`,
      `${K}.host_data_export_sessions_attachments`,
    ])
    // The pictures' image bytes are not cleaned, so the box does not lead by saying every copy is.
    expect(copies.getByText(`${K}.host_data_exports_desc_with_pictures`)).toBeTruthy()
    expect(copies.queryByText(`${K}.host_data_exports_desc`)).toBeNull()
  })

  it('keeps the known entries in one fixed order', () => {
    expect(knownHostData(['artifacts.read', 'x', 'awsProfiles.read'])).toEqual(['awsProfiles.read', 'artifacts.read'])
    expect(knownHostData('artifacts.read')).toEqual([])
  })
})

describe('useAppActions trust target host data', () => {
  function wrapper({ children }: { children: ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }

  it('carries the declaration from a registry row and an installed app', () => {
    const manifest = (value: unknown) => ({ permissions: { hostData: value } })
    const entries = ['artifacts.read']
    for (const [value, expected] of [[entries, entries], [undefined, undefined]] as const) {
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
        expect(result.current.trustTarget('crew-cloud-drive').hostData).toEqual(expected)
        unmount()
      }
    }
  })
})

describe('host data entries on the app page', () => {
  it('offers a held-back entry for approval, in the trust prompt words', () => {
    const app = { name: 'drive', hostDataGrant: { approved: ['awsProfiles.read'], staged: ['artifacts.read'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedHostData).toEqual(['artifacts.read'])
    expect(staged.hasStagedGrants).toBe(true)
    expect(staged.firstKiroApproval).toBe(false)
    expect(hostDataLabels(staged.stagedHostData)).toEqual([`${K}.host_data_artifacts_read`])
    render(<HostDataStaged staged={staged.stagedHostData} />)
    expect(within(screen.getByTestId('staged-host-data')).getByText(`${K}.host_data_artifacts_read`)).toBeTruthy()
  })

  it('offers a held-back copy in its own group', () => {
    const app = { name: 'drive', hostDataGrant: { approved: ['artifacts.read'], staged: ['export.snapshot', 'awsProfiles.read'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedHostData).toEqual(['export.snapshot', 'awsProfiles.read'])
    render(<HostDataStaged staged={staged.stagedHostData} />)
    expect(within(screen.getByTestId('staged-host-data')).getByText(`${K}.host_data_aws_profiles_read`)).toBeTruthy()
    expect(within(screen.getByTestId('staged-host-exports')).getByText(`${K}.host_data_export_snapshot`)).toBeTruthy()
    expect(screen.getByText('pages.appDetailPage.grants_reconsent_host_exports')).toBeTruthy()
  })

  it('holds the chat pictures back on their own line when an update adds them', () => {
    const app = { name: 'drive', hostDataGrant: { approved: ['export.sessions'], staged: ['export.sessions.attachments'] } } as unknown as AppInfo
    const staged = stagedGrantsOf(app)
    expect(staged.stagedHostData).toEqual(['export.sessions.attachments'])
    expect(staged.hasStagedGrants).toBe(true)
    render(<HostDataStaged staged={staged.stagedHostData} />)
    expect(within(screen.getByTestId('staged-host-exports')).getByText(`${K}.host_data_export_sessions_attachments`)).toBeTruthy()
    expect(screen.queryByTestId('staged-host-data')).toBeNull()
    // The pictures' image bytes are not cleaned, so the label does not say every copy is.
    expect(screen.getByText('pages.appDetailPage.grants_reconsent_host_exports_with_pictures')).toBeTruthy()
    expect(screen.queryByText('pages.appDetailPage.grants_reconsent_host_exports')).toBeNull()
  })

  it('holds nothing back once every entry is approved', () => {
    const app = { name: 'drive', hostDataGrant: { approved: ['artifacts.read'], staged: [] } } as unknown as AppInfo
    expect(stagedGrantsOf(app).stagedHostData).toEqual([])
    expect(stagedGrantsOf(app).hasStagedGrants).toBe(false)
    const { container } = render(<HostDataStaged staged={[]} />)
    expect(container.innerHTML).toBe('')
  })
})
