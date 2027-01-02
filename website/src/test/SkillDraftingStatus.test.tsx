/** The drafting line on each surface: shown while a pass runs, gone when that is no longer known. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import CapabilitiesPage from '../pages/CapabilitiesPage'
import { fmtDateTime } from '../i18n/format'

const mockApi = vi.hoisted(() => ({
  skills: vi.fn(),
  skillsPending: vi.fn(),
  skillsAudit: vi.fn(),
  notifications: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
const viewport = vi.hoisted(() => ({ mobile: false }))
vi.mock('../hooks/useIsMobile', async orig => ({ ...await orig<object>(), useIsMobile: () => viewport.mobile }))

beforeEach(() => {
  viewport.mobile = false
  mockApi.skills.mockReset().mockResolvedValue([])
  mockApi.skillsAudit.mockReset().mockResolvedValue({ clusters: [] })
  mockApi.notifications.mockReset().mockResolvedValue({ notifications: [] })
  mockApi.skillsPending.mockReset().mockResolvedValue({ pending: [], drafting: true })
})

const surfaces = [
  ['the bell popover', { notices: 1, handoffs: 0 }, <NotificationFeed variant="mac" selectedTs={null} onSelect={() => {}} />],
  ['the notifications page', { notices: 1, handoffs: 1 }, <NotificationFeed variant="panel" selectedTs={null} onSelect={() => {}} />],
  ['the Skills tab', { notices: 1, handoffs: 0 }, <CapabilitiesPage />],
  ['the Skills tab with its catalog loading', { notices: 1, handoffs: 0 }, <CapabilitiesPage />],
  ['the Skills tab on a phone', { notices: 1, handoffs: 0 }, <CapabilitiesPage />],
] as const

describe('skill drafting status', () => {
  it.each(surfaces)('%s shows the line while a pass runs and drops it after', async (name, onFailure, ui) => {
    if (name.endsWith('catalog loading')) mockApi.skills.mockReturnValue(new Promise(() => {}))
    viewport.mobile = name.endsWith('on a phone')
    const { queryClient } = renderWithProviders(ui, { route: '/capabilities?tab=skills' })
    const reread = () => act(async () => { await queryClient.invalidateQueries({ queryKey: ['skills-pending'] }) })
    const line = () => screen.queryByText('Checking recent sessions for skills to draft…')
    await waitFor(() => expect(line()).toBeInTheDocument())
    const region = line()!.closest('[role="status"]')
    mockApi.skillsPending.mockRejectedValue(new Error('gateway gone'))
    await reread()
    await waitFor(() => expect(line()).toBeNull())
    expect({ notices: screen.queryAllByText('gateway gone').length, handoffs: screen.queryAllByText('Ask the agent').length }).toEqual(onFailure)
    expect(region).toBeEmptyDOMElement() // The notice is its own live region, never one inside this.

    mockApi.skillsPending.mockResolvedValue({ pending: [], drafting: true })
    await reread()
    await waitFor(() => expect(line()).toBeInTheDocument())
    mockApi.skillsPending.mockResolvedValue({ pending: [], drafting: false })
    await reread()
    await waitFor(() => expect(line()).toBeNull())
    // The live region outlives the line, so the next start is announced.
    expect(region).toBeInTheDocument()
    expect(region).toBeEmptyDOMElement()
  })

  const AT = 1798259640
  const LAST = `Last check for skills to draft: ${fmtDateTime(AT)}`
  const answer = (found: boolean, check_hours: number | null = 3, drafting = false) => ({ pending: [], drafting, last_check: { at: AT, found }, check_hours })
  const text = () => document.body.textContent?.replace(/\u00a0/g, ' ')

  it('names the hours and the last check on the Skills tab while checks can run', async () => {
    mockApi.skillsPending.mockResolvedValue(answer(false))
    const { queryClient } = renderWithProviders(<CapabilitiesPage />, { route: '/capabilities?tab=skills' })
    const reread = () => act(async () => { await queryClient.invalidateQueries({ queryKey: ['skills-pending'] }) })
    const none = await screen.findByText(`${LAST}, none found`)
    expect(none.closest('[role="status"]')).toBeInTheDocument()
    await waitFor(() => expect(text()).toContain('checks sessions for skills to draft when they time out, or once they have been idle for about 3 hours,'))
    expect(text()).not.toContain('off by default')

    mockApi.skillsPending.mockResolvedValue(answer(true, 6))
    await reread()
    expect(await screen.findByText(LAST)).toBeInTheDocument()
    await waitFor(() => expect(text()).toContain('idle for about 6 hours'))

    // A running pass takes the line's place.
    mockApi.skillsPending.mockResolvedValue(answer(true, 6, true))
    await reread()
    expect(await screen.findByText('Checking recent sessions for skills to draft…')).toBeInTheDocument()
    expect(screen.queryByText(LAST)).toBeNull()

    // A failed re-read: today's notice alone, and the hint keeps the hours it knew.
    mockApi.skillsPending.mockRejectedValue(new Error('gateway gone'))
    await reread()
    expect(await screen.findAllByText('gateway gone')).toHaveLength(1)
    expect(text()).toContain('idle for about 6 hours')
    expect(text()).not.toContain('Last check')
  })

  it('names neither while no check can run', async () => {
    mockApi.skillsPending.mockResolvedValue(answer(false, null))
    const { queryClient } = renderWithProviders(<CapabilitiesPage />, { route: '/capabilities?tab=skills' })
    await waitFor(() => expect(queryClient.getQueryData(['skills-pending'])).toBeDefined())
    await waitFor(() => expect(text()).toContain('off by default'))
    expect(text()).not.toContain('idle for about')
    expect(text()).not.toContain('Last check')
  })

  it('keeps the last check out of the bell', async () => {
    mockApi.skillsPending.mockResolvedValue(answer(false))
    const { queryClient } = renderWithProviders(<NotificationFeed variant="mac" selectedTs={null} onSelect={() => {}} />)
    await waitFor(() => expect(queryClient.getQueryData(['skills-pending'])).toBeDefined())
    expect(text()).not.toContain('Last check')
  })
})
