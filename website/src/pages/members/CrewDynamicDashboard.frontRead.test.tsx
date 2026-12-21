import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, waitFor } from '@testing-library/react'
import { createConnectedTestStore, renderWithProviders } from '../../test/helpers'

/**
 * THE FIRST READ IS THE ONE A PERSON WAITS ON. The tab shows its skeleton until a read
 * lands, and the Bot page queues about thirty reads on open, so that read goes to the
 * front of the read line. Every later read in the same mount waits in the ordinary
 * line: a page is already on screen.
 */

const memberDashboard = vi.fn()
const asFrontRead = vi.fn(<T,>(read: () => T): T => read())
let locale = 'en'

const sessionDashboard = vi.fn()

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return {
    ...actual,
    api: {
      memberDashboard: (...a: unknown[]) => memberDashboard(...a),
      sessionDashboard: (...a: unknown[]) => sessionDashboard(...a),
    },
  }
})

vi.mock('../../api/readGate', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/readGate')>()
  return { ...actual, asFrontRead: <T,>(read: () => T): T => asFrontRead(read) }
})

vi.mock('../../i18n/LanguageProvider', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../i18n/LanguageProvider')>()
  return { ...actual, useLanguage: () => ({ ...actual.useLanguage(), resolved: locale }) }
})

vi.mock('../../hooks/websocket/dashboardFields', () => ({
  subscribeDashboardFields: () => () => {},
}))

vi.mock('../../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null) => ({
    url: srcdoc ? 'https://localhost/sandbox/doc' : null,
    failed: false,
    pending: false,
    stalled: false,
    retry: () => {},
  }),
}))

import CrewDynamicDashboard from './CrewDynamicDashboard'
import { MEMBER_DASHBOARD_QUERY_PREFIX } from '../../hooks/useWebSocket'

const answer = {
  slug: 'atlas',
  member: 'Atlas',
  dashboard: 'page-one',
  state: 'ok',
  html: '<p>stored</p>',
  rendered_html: '<p>page</p>',
  manifest: { fields: {} },
  instance_version: 1,
  template: { id: 'project-report', version: 1 },
  read: { fields: {}, version: 1, generation: 'gen-a' },
}

const TARGET = { kind: 'member' as const, slug: 'atlas', member: 'Atlas' }

function mount() {
  const ui = <CrewDynamicDashboard target={TARGET} displayName="Atlas" />
  return { ui, view: renderWithProviders(ui, { store: createConnectedTestStore() }) }
}

describe('the Dashboard tab read', () => {
  beforeEach(() => {
    memberDashboard.mockReset()
    sessionDashboard.mockReset()
    asFrontRead.mockClear()
    memberDashboard.mockResolvedValue(answer)
    locale = 'en'
  })

  it('sends the read that brings the first page to the front of the read line', async () => {
    mount()
    await waitFor(() => expect(memberDashboard).toHaveBeenCalledTimes(1))
    expect(asFrontRead).toHaveBeenCalledTimes(1)
  })

  it('keeps a refetch and a language switch under a drawn page in the ordinary line', async () => {
    const { ui, view } = mount()
    await waitFor(() => {
      if (!view.container.querySelector('iframe')) throw new Error('the frame never mounted')
    })
    await act(async () => { await view.queryClient.refetchQueries({ queryKey: [MEMBER_DASHBOARD_QUERY_PREFIX] }) })
    expect(memberDashboard).toHaveBeenCalledTimes(2)
    locale = 'fr'
    view.rerender(ui)
    await waitFor(() => expect(memberDashboard).toHaveBeenLastCalledWith('atlas', 'Atlas', 'fr'))
    expect(asFrontRead).toHaveBeenCalledTimes(1)
  })

  it('sends the first read of a new mount to the front again', async () => {
    const first = mount()
    await waitFor(() => expect(memberDashboard).toHaveBeenCalledTimes(1))
    first.view.unmount()
    mount()
    await waitFor(() => expect(memberDashboard).toHaveBeenCalledTimes(2))
    expect(asFrontRead).toHaveBeenCalledTimes(2)
  })

  it('keeps the first read of a root session page in the ordinary line, beside its chat', async () => {
    sessionDashboard.mockResolvedValue(answer)
    renderWithProviders(
      <CrewDynamicDashboard target={{ kind: 'session', slot: 'chat-1' }} displayName="Overview" />,
      { store: createConnectedTestStore() },
    )
    await waitFor(() => expect(sessionDashboard).toHaveBeenCalledTimes(1))
    expect(asFrontRead).not.toHaveBeenCalled()
  })
})
