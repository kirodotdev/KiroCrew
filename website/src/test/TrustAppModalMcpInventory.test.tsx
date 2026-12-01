/**
 * `permissions.mcpInventory` is shown at the trust gate before the owner says yes.
 *
 * An app that declares it sees the names of the person's MCP servers and their tools,
 * never their commands or settings, and may start a server the person turned on to list
 * its tools, so the gate says so in its own box. The Library builds the gate's target
 * from the manifest's literal `true` only, from a registry row and from an installed
 * app alike. An app that does not declare it shows no box.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, renderHook, screen, within } from '@testing-library/react'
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

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'crew-mcp-picker',
  displayName: 'Crew MCP Picker',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/crew-mcp-picker',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('TrustAppModal MCP inventory disclosure', () => {
  it('names the declaration in its own box when the app declares it', () => {
    const dialog = renderModal({ ...BASE, ...trustGrants({ mcpInventory: true }) })
    expect(dialog.getByTestId('trust-mcp-inventory')).toBeTruthy()
    expect(dialog.getByText(`${K}.mcp_inventory_heading`)).toBeTruthy()
    expect(dialog.getByText(`${K}.mcp_inventory_desc`)).toBeTruthy()
  })

  it('shows no such box for an app that does not declare it, or not as a literal true', () => {
    for (const permissions of [{}, { mcpInventory: 'true' } as never, { mcpInventory: false }]) {
      const dialog = renderModal({ ...BASE, ...trustGrants(permissions) })
      expect(dialog.queryByTestId('trust-mcp-inventory')).toBeNull()
      expect(dialog.queryByText(`${K}.mcp_inventory_heading`)).toBeNull()
      document.body.innerHTML = ''
    }
  })
})

describe('useAppActions trust target MCP inventory', () => {
  function wrapper({ children }: { children: ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }

  it('carries the declaration from a registry row and an installed app, only a literal true', () => {
    const manifest = (value: unknown) => ({ permissions: { mcpInventory: value } })
    for (const [value, expected] of [[true, true], ['true', false], [undefined, false]] as const) {
      const row = {
        name: 'crew-mcp-picker', displayName: 'Crew MCP Picker', description: '', version: '1.0.0', author: '',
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
        expect(result.current.trustTarget('crew-mcp-picker').mcpInventory).toBe(expected)
        unmount()
      }
    }
  })
})
