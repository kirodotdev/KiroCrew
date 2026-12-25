/** The drafting line on each surface: shown while a pass runs, gone when that is no longer known. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import CapabilitiesPage from '../pages/CapabilitiesPage'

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
})
