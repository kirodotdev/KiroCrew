/**
 * Settings > Security > Rules: a rule a governance profile alone pins.
 *
 * Contract under test: a profile pin holds only for sessions bound to that
 * profile, so the row shows the owner's own choice.
 * - off: a live switch the owner can turn on, which calls the toggle API
 * - on: a locked switch (a disable is refused) with the profile tooltip, not the
 *   organization-policy one
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { store } from '../store'
import { api, type DeniedCommandRule, type DeniedCommandsData } from '../api/client'
import { SecurityPanel } from '../pages/settings/SecurityPanel'
import { i18nT } from '../i18n/t'

const PINNED_TOOLTIP = "Enforced by your organization's security policy"

function profileRow(id: string, description: string, enabled: boolean): DeniedCommandRule {
  return { id, pattern: id, category: 'credential-exfil', description, enabled, pinned: true, lock_reason: 'profile' }
}

const snapshot: DeniedCommandsData = {
  builtins: [
    profileRow('credential-exfil-s3-cp', 'Copy credentials to S3', false),
    profileRow('credential-exfil-scp', 'Copy credentials over scp', true),
  ],
  user_added: [],
  disable_all: false,
  effective_count: 1,
  governance_locked: true,
}

function renderRulesSection() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/settings?tab=security&section=rules']}>
          <SecurityPanel />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

describe('SecurityPanel profile-only pinned rule', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true, status: 200,
      json: async () => ({}),
      text: async () => '',
      headers: new Headers({ 'content-type': 'application/json' }),
    }))
    vi.spyOn(api, 'deniedCommands').mockResolvedValue(snapshot)
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({} as never)
    vi.spyOn(api, 'tailnetStatus').mockResolvedValue({ state: 'disabled' } as never)
  })
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  async function expandCredentialExfil() {
    fireEvent.click(await screen.findByRole('button', { name: 'Expand Credential Exfil rules' }))
  }

  it('renders an off profile pin as a live switch the owner can turn on', async () => {
    const toggleSpy = vi.spyOn(api, 'toggleBuiltinDeniedCommand').mockResolvedValue(snapshot)
    renderRulesSection()
    await expandCredentialExfil()
    const sw = await screen.findByRole('switch', { name: 'Copy credentials to S3' })
    expect(sw).toHaveAttribute('aria-checked', 'false')
    expect(sw).not.toHaveAttribute('aria-disabled')
    fireEvent.click(sw)
    await waitFor(() => expect(toggleSpy).toHaveBeenCalledWith('credential-exfil-s3-cp', true))
  })

  it('locks a profile pin the owner turned on, with the profile tooltip', async () => {
    renderRulesSection()
    await expandCredentialExfil()
    const sw = await screen.findByRole('switch', { name: 'Copy credentials over scp' })
    expect(sw).toHaveAttribute('aria-checked', 'true')
    expect(sw).toHaveAttribute('aria-disabled', 'true')
    const row = sw.parentElement as HTMLElement
    expect(within(row).getByTitle(i18nT('pages.settings.securityPanel.pinned_by_profile'))).toBeInTheDocument()
    expect(within(row).queryByTitle(PINNED_TOOLTIP)).not.toBeInTheDocument()
  })
})
