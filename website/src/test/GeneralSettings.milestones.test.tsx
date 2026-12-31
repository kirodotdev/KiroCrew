import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { PREVIEW_EXPLORE, setPreviewFlag } from '../utils/previewFlags'

/**
 * Settings → General → Controls: the Explore toggle (RFC "Milestones for
 * New-User Feature Discovery" 4.9). Shown only while the Explore Feature
 * Preview is on and the gateway's config carries the key, since an older
 * gateway refuses the write; default ON.
 */

const { patchConfigMock, kirocrewConfigMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn((_path: string, _value: unknown) => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({})),
}))

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  }
  return {
    api: {
      kirocrewConfig: kirocrewConfigMock,
      patchConfig: patchConfigMock,
    },
    ApiError,
  }
})

import { GeneralSettings } from '../pages/settings/GeneralSettings'

const ROUTE = '/settings/general'
const main = () => screen.queryByRole('switch', { name: 'Explore' })

/** The Command Bar row sits in the same card and enables once the config read
 *  succeeds, so it marks the point where the Explore row has had its chance. */
async function waitForConfigRead() {
  const commandBar = await screen.findByRole('switch', { name: 'Use Command Bar' })
  await waitFor(() => expect(commandBar).not.toHaveAttribute('aria-disabled'))
}

describe('GeneralSettings → Controls Explore toggle', () => {
  beforeEach(() => {
    setPreviewFlag(PREVIEW_EXPLORE, true)
    patchConfigMock.mockReset()
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
  })
  afterEach(() => { setPreviewFlag(PREVIEW_EXPLORE, false) })

  it('hides the toggle on a gateway whose config has no milestones key', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { show_unread_dot: true } }))
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(() => expect(kirocrewConfigMock).toHaveBeenCalled())
    await waitForConfigRead()
    expect(main()).toBeNull()
  })

  it('hides the toggle while the Explore preview is off', async () => {
    setPreviewFlag(PREVIEW_EXPLORE, false)
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { milestones_enabled: true } }))
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(() => expect(kirocrewConfigMock).toHaveBeenCalled())
    await waitForConfigRead()
    expect(main()).toBeNull()
  })

  it('shows it, reads it, and PATCHes the switch', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { milestones_enabled: true } }))
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(() => expect(main()).toHaveAttribute('aria-checked', 'true'))
    await waitFor(() => expect(main()).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(main()!)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('dashboard.milestones_enabled', false))
  })
})
