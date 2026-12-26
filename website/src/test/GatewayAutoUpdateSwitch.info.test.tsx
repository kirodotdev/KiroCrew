// "Update the gateway automatically" keeps its label and switch on the row; the
// sentence that explains it is in the info button beside the label, reachable
// from the keyboard, and not in the row's body copy. Why the switch is held is
// a lock, so it stays on the page, in one line under the row.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { i18nT } from '../i18n/t'
import { GatewayAutoUpdateSwitch } from '../pages/settings/AboutPanelUpdateSwitches'
import { sseStatus } from '../store/dashboardSlice'

const BLANK_STATUS = { uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 } as const

afterEach(() => vi.restoreAllMocks())

describe('GatewayAutoUpdateSwitch', () => {
  it('shows the label and switch, with the description in the info button', async () => {
    renderWithProviders(<GatewayAutoUpdateSwitch />, { store: createTestStore() })
    const description = i18nT('pages.settings.aboutPanel.overnight_update_description')
    expect(screen.getByText(i18nT('pages.settings.aboutPanel.overnight_update'))).toBeInTheDocument()
    expect(screen.getByRole('switch')).toBeInTheDocument()
    expect(screen.queryByText(description)).not.toBeInTheDocument()
    const info = screen.getByRole('button', { name: i18nT('components.infoTip.more_information') })
    fireEvent.focus(info)
    expect(screen.getByRole('tooltip')).toHaveTextContent(description)
    expect(info).toHaveAccessibleDescription(description)
  })

  it('shows why a held switch is held as a line on the page, not in the tip', () => {
    const store = createTestStore()
    store.dispatch(sseStatus({ ...BLANK_STATUS, update_auto_effect: 'notify', update_can_apply: false } as never))
    renderWithProviders(<GatewayAutoUpdateSwitch />, { store })
    const reason = i18nT('pages.settings.aboutPanel.auto_update_notify_only_on_this_install')
    const sw = screen.getByRole('switch')
    expect(sw).toHaveAttribute('aria-disabled', 'true')
    const line = screen.getByTestId('auto-update-held-line')
    expect(line).toHaveTextContent(reason)
    expect(line.closest('.sr-only')).toBeNull()
    expect(line.closest('[data-settings-hint]')).toBeNull()
    expect(sw.closest('[aria-describedby]')?.getAttribute('aria-describedby') ?? '')
      .toContain(screen.getByTestId('auto-update-note').id)
    // The tip keeps only what the row does.
    const info = screen.getByRole('button', { name: i18nT('components.infoTip.more_information') })
    expect(info).toHaveAccessibleDescription(i18nT('pages.settings.aboutPanel.overnight_update_description'))
  })

  it('tells the desktop app at once when a save turns the overnight update off', async () => {
    const setAutoDownload = vi.fn().mockResolvedValue({ ok: true })
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = { setAutoDownload }
    const answer = (body: unknown) => ({
      ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
      headers: new Headers({ 'content-type': 'application/json' }),
    })
    vi.stubGlobal('fetch', vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input)
      if (url.includes('/api/config/kirocrew')) return answer({ overnight_update: true })
      if (url.includes('/api/update/auto') && (init?.method ?? 'GET').toUpperCase() !== 'GET') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { enabled?: boolean }
        return answer({ ok: true, overnight_update: body.enabled })
      }
      return answer({ overlay_override: false })
    }))
    try {
      const store = createTestStore()
      store.dispatch(sseStatus({ ...BLANK_STATUS, update_auto_effect: 'install' } as never))
      renderWithProviders(<GatewayAutoUpdateSwitch desktopOwned />, { store })
      const sw = screen.getByRole('switch')
      await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled', 'true'))
      fireEvent.click(sw)
      await waitFor(() => expect(setAutoDownload).toHaveBeenCalledWith(false))
    } finally {
      delete (window as unknown as { updateAPI?: unknown }).updateAPI
      vi.unstubAllGlobals()
    }
  })

  it('reads a config with no overnight_update key as off, the default', async () => {
    const answer = (body: unknown) => ({
      ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
      headers: new Headers({ 'content-type': 'application/json' }),
    })
    vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.includes('/api/config/kirocrew')) return answer({})
      return answer({ overlay_override: false, overnight_update_applies: true })
    }))
    try {
      const store = createTestStore()
      store.dispatch(sseStatus({ ...BLANK_STATUS, update_auto_effect: 'install' } as never))
      renderWithProviders(<GatewayAutoUpdateSwitch />, { store })
      const sw = screen.getByRole('switch')
      await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled', 'true'))
      expect(sw).toHaveAttribute('aria-checked', 'false')
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('keeps the switch usable and on where the overnight update applies despite a notify effect', async () => {
    // A policy provider (an edition's own updater) makes the staging effect
    // notify, but its restart path brings the update in overnight.
    const answer = (body: unknown) => ({
      ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
      headers: new Headers({ 'content-type': 'application/json' }),
    })
    vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.includes('/api/config/kirocrew')) return answer({ overnight_update: true })
      return answer({ overlay_override: false, overnight_update: true, overnight_update_applies: true })
    }))
    try {
      const store = createTestStore()
      store.dispatch(sseStatus({ ...BLANK_STATUS, update_auto_effect: 'notify', update_can_apply: false } as never))
      renderWithProviders(<GatewayAutoUpdateSwitch />, { store })
      const sw = screen.getByRole('switch')
      await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled', 'true'))
      expect(sw).toHaveAttribute('aria-checked', 'true')
      expect(screen.queryByTestId('auto-update-note')).toBeNull()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('draws no held line where the gateway installs and nothing pins the switch', () => {
    const store = createTestStore()
    store.dispatch(sseStatus({ ...BLANK_STATUS, update_auto_effect: 'install' } as never))
    renderWithProviders(<GatewayAutoUpdateSwitch />, { store })
    // (Held only until the saved value is read; that is not a lock, so no line.)
    expect(screen.queryByTestId('auto-update-held-line')).toBeNull()
    expect(screen.queryByTestId('auto-update-note')).toBeNull()
    expect(screen.queryByTestId('auto-update-pin-note')).toBeNull()
  })
})
