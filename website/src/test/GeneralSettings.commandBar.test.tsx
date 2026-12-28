import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'

/**
 * Settings → General → Controls: the Command Bar toggle.
 *
 * Server-persisted (dashboard.command_bar_enabled) and read by the shell to pick
 * what the quick-search shortcut opens. Default ON, as the Command Bar app was;
 * only a literal `false` reads as off, the same rule the shell applies. It replaced
 * the app's enable switch, so a user who had turned the app off finds it off here.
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

const KEY = 'dashboard.command_bar_enabled'
const ROUTE = '/settings/general'

function seed(value: unknown) {
  kirocrewConfigMock.mockImplementation(() =>
    Promise.resolve({ dashboard: value === undefined ? {} : { command_bar_enabled: value } }),
  )
}

const toggle = () => screen.findByRole('switch', { name: 'Use Command Bar' })

describe('GeneralSettings → Controls Command Bar', () => {
  beforeEach(() => {
    patchConfigMock.mockReset()
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    seed(undefined)
  })

  it('reads as ON when the key is absent (the default keeps the launcher)', async () => {
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'true'))
  })

  it('reads as OFF only for a literal false', async () => {
    seed(false)
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'false'))
  })

  it('PATCHes false on click, flipping optimistically', async () => {
    patchConfigMock.mockImplementation(() => new Promise(() => {}))
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, false))
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it('PATCHes true on click when it is off', async () => {
    seed(false)
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, true))
  })

  it('surfaces a catalog message and rolls back when the save fails', async () => {
    patchConfigMock.mockImplementation(() => Promise.reject(new Error('boom')))
    renderWithProviders(<GeneralSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(screen.getByText(/Could not save the Command Bar setting/)).toBeInTheDocument())
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })
})
