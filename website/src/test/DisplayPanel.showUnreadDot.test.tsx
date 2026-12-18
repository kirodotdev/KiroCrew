import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'

/**
 * Settings → Chat → Sessions → Session cards: the "Show unread dot on session
 * cards" toggle (SessionColorsSettings; it lived under Display → Sidebar before
 * the session settings moved beside the sessions list).
 *
 * Server-persisted (dashboard.show_unread_dot) and read by ChatSidebar. Default
 * ON, so today's dot stays; only a literal `false` reads as off, the same rule
 * the sidebar applies.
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

vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: {
      activePct: [60, 60, 60],
      idlePct: [30, 30, 30],
    },
  }),
}))

import { SessionColorsSettings } from '../pages/settings/SessionColorsSettings'

const KEY = 'dashboard.show_unread_dot'
const ROUTE = '/settings?tab=chat&sub=sessions'

function seed(value: unknown) {
  kirocrewConfigMock.mockImplementation(() =>
    Promise.resolve({ dashboard: value === undefined ? {} : { show_unread_dot: value } }),
  )
}

const toggle = () => screen.findByRole('switch', { name: 'Show unread dot on session cards' })

describe('Chat → Sessions show-unread-dot', () => {
  beforeEach(() => {
    patchConfigMock.mockReset()
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    seed(undefined)
  })

  it('reads as ON when the key is absent (the default keeps the dot)', async () => {
    renderWithProviders(<SessionColorsSettings />, { route: ROUTE })
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'true'))
  })

  it('reads as OFF only for a literal false', async () => {
    seed(false)
    renderWithProviders(<SessionColorsSettings />, { route: ROUTE })
    await waitFor(async () => expect(await toggle()).toHaveAttribute('aria-checked', 'false'))
  })

  it('PATCHes false on click, flipping optimistically', async () => {
    patchConfigMock.mockImplementation(() => new Promise(() => {}))
    renderWithProviders(<SessionColorsSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, false))
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it('PATCHes true on click when it is off', async () => {
    seed(false)
    renderWithProviders(<SessionColorsSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, true))
  })

  it('surfaces a catalog message and rolls back when the save fails', async () => {
    patchConfigMock.mockImplementation(() => Promise.reject(new Error('boom')))
    renderWithProviders(<SessionColorsSettings />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(screen.getByText(/Could not save the unread dot setting/)).toBeInTheDocument())
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })
})
