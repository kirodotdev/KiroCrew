//
// Contract under test: where Settings → About draws "Remind me about updates".
//
// The reminder (the top-bar update button) exists
// in a browser and in the desktop app alike, so the switch is drawn in both,
// once, as the last of the update switches. Its own behaviour (default, save,
// what it hides) is in updateReminders.test.tsx.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'

import { renderWithProviders, createTestStore } from './helpers'
import { sseStatus } from '../store/dashboardSlice'
import { AboutPanel } from '../pages/settings/AboutPanel'
import { i18nT } from '../i18n/t'
import type { StatusData } from '../types'

const REMINDERS = i18nT('pages.settings.aboutPanel.remind_me_about_updates')
const GATEWAY_AUTO_UPDATE = i18nT('pages.settings.aboutPanel.overnight_update')

function mountAbout(status: Partial<StatusData>) {
  const store = createTestStore()
  store.dispatch(sseStatus({ version: '0.1.0', ...status } as StatusData))
  return renderWithProviders(<AboutPanel />, { store, route: '/settings/about' })
}

/** The switches the panel draws, by name, in document order. */
const switchNames = () => screen.getAllByRole('switch').map(s => s.getAttribute('aria-label'))

describe('AboutPanel "Remind me about updates" placement', () => {
  beforeEach(() => {
    // Every read answers an empty document: the config has no key, so the switch reads on.
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true, status: 200,
      json: async () => ({}),
      text: async () => '',
      headers: new Headers({ 'content-type': 'application/json' }),
    }))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })

  it('a browser window draws it once, right after the gateway switch', async () => {
    mountAbout({ update_available: true, update_latest_version: '0.2.0', update_auto_effect: 'install' })
    const reminders = await screen.findByRole('switch', { name: REMINDERS })
    await waitFor(() => expect(reminders).not.toHaveAttribute('aria-disabled'))
    expect(reminders).toHaveAttribute('aria-checked', 'true')
    const names = switchNames()
    expect(names.filter(n => n === REMINDERS)).toHaveLength(1)
    expect(names.indexOf(REMINDERS)).toBe(names.indexOf(GATEWAY_AUTO_UPDATE) + 1)
  })

  it('a desktop window draws it once, after the one overnight switch, which the gateway effect does not hold', async () => {
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = {
      onState: () => () => {},
      check: vi.fn().mockResolvedValue({ ok: true }),
      download: vi.fn().mockResolvedValue({ ok: true }),
      install: vi.fn().mockResolvedValue({ ok: true }),
      getInfo: vi.fn().mockResolvedValue({
        version: '0.1.0', channel: 'stable', stampedChannel: 'stable', channelSwitchable: true,
        channelPreference: '', platform: 'darwin-arm64', packaged: true,
      }),
      setAutoDownload: vi.fn().mockResolvedValue({ ok: true }),
    }
    mountAbout({ update_available: false, update_bundled_by_app: true })
    const reminders = await screen.findByRole('switch', { name: REMINDERS })
    const overnight = await screen.findByRole('switch', { name: GATEWAY_AUTO_UPDATE })
    const names = switchNames()
    expect(names.filter(n => n === GATEWAY_AUTO_UPDATE)).toHaveLength(1)
    expect(names.filter(n => n === REMINDERS)).toHaveLength(1)
    expect(names.indexOf(REMINDERS)).toBeGreaterThan(names.indexOf(GATEWAY_AUTO_UPDATE))
    // The bundled gateway's own effect is notify; the app updates it, so the row stays live.
    await waitFor(() => expect(overnight).not.toHaveAttribute('aria-disabled'))
    await waitFor(() => expect(reminders).not.toHaveAttribute('aria-disabled'))
    expect(reminders).toHaveAttribute('aria-checked', 'true')
  })
})
