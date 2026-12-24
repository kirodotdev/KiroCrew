import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'

/**
 * Settings → General → Controls: the Start in Focus Mode toggle (#58072).
 *
 * Server-persisted (dashboard.focus_mode_default) and read once per page load by
 * the shell (useFocusModeDefault). Default OFF; only a literal `true` reads as on,
 * the same rule the shell applies.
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

const KEY = 'dashboard.focus_mode_default'
const ROUTE = '/settings/general'

function seed(value: unknown) {
  kirocrewConfigMock.mockImplementation(() =>
    Promise.resolve({ dashboard: value === undefined ? {} : { focus_mode_default: value } }),
  )
}

const toggle = () => screen.findByRole('switch', { name: 'Start in Focus Mode' })

describe('GeneralSettings → Controls Start in Focus Mode', () => {
  beforeEach(() => {
    patchConfigMock.mockReset()
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    seed(undefined)
  })

  it('reads as OFF when the key is absent (the default is unchanged)', async () => {
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'false'))
  })

  it('reads as ON only for a literal true', async () => {
    seed('true')
    const view = renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'false'))
    view.unmount()
    seed(true)
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'true'))
  })

  it('PATCHes true on click, flipping optimistically', async () => {
    patchConfigMock.mockImplementation(() => new Promise(() => {}))
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, true))
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })

  it('surfaces a catalog message and rolls back when the save fails', async () => {
    patchConfigMock.mockImplementation(() => Promise.reject(new Error('boom')))
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(screen.getByText(/Could not save the Start in Focus Mode setting/)).toBeInTheDocument())
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })
})
