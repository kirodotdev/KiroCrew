/* MembersPage: a worker's browser on a Bot's page (a Sessions row's Live
 * shows that worker's browser in the side panel's Preview tab, named in its
 * header; the Bot's own card keeps its full-screen sheet; and while the
 * thread re-confirms Live is withheld and the Bot card falls back to the
 * sheet). The api mock, module stubs and per-case reset come from
 * src/test/MembersPageSidePanelSetup.tsx, shared with
 * MembersPage.sidePanel.test.tsx. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { resetSidePanelCase } from '../../test/MembersPageSidePanelSetup'
import { screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react'
import { sseConnected, sseDisconnected, sseSlots } from '../../store/dashboardSlice'
import { api } from '../../api/client'
import { browserLiveStore } from '../../hooks/useBrowserLive'
import { browserStageStore } from '../../hooks/useBrowserLive.stage'
import { realCreateClock, renderPage, row, rosterRow } from '../../test/MembersPageTestUtils'

beforeEach(() => {
  resetSidePanelCase()
  // The re-confirm case holds the thread POST; renderPage answers it again in each case.
  vi.mocked(api.memberThread).mockReset()
})
afterEach(realCreateClock)

// The big view is React.lazy in the Preview tab: a find crosses a chunk load.
const LAZY_STAGE_TIMEOUT_MS = 5000

describe('MembersPage side panel (Dashboard / Work log / Notes / Schedules) and edit jump', () => {
  // The big view's own writes (stream visibility, acks) go nowhere here: the api
  // mock above carries no browser routes, and a mounted stage reports on mount.
  const quietBrowserWrites = () => browserLiveStore.__setWritesForTests({
    ack: async () => ({}), visibility: async () => ({}), claim: async () => ({}), release: async () => ({}),
    input: async () => ({}), open: async () => ({}), reopen: async () => ({}), close: async () => ({}), answer: async () => ({}),
  })
  // Unmount before the module stores reset: their notify() would otherwise
  // re-render the still-mounted page outside act(), ahead of RTL's own cleanup.
  const resetBrowserStores = (writes: ReturnType<typeof quietBrowserWrites>) => {
    cleanup()
    browserLiveStore.__setWritesForTests(writes)
    browserLiveStore.__resetForTests()
    browserStageStore.__resetForTests()
  }

  it("a Sessions row's Live shows that worker's browser big in the panel's Preview tab, named in its header", async () => {
    const writes = quietBrowserWrites()
    try {
      const { store } = await renderPage([row({ bound: true, slot_key: 'member-oncall' })])
      fireEvent.click(await rosterRow('oncall'))
      await screen.findByTestId('member-dashboard')
      act(() => {
        store.dispatch(sseSlots([
          { key: 'member-oncall', mode: 'member', running: false, messages: 0 },
          { key: 'chat-w1', title: 'Read the docs', mate_root: 'member-oncall', running: true, messages: 2 },
        ] as never))
        browserLiveStore.applyEvent({ session_key: 'chat-w1', turn_id: 't1', state: 'live', url: 'https://example.com/docs' })
      })
      fireEvent.click(screen.getByRole('tab', { name: 'Sessions' }))
      fireEvent.click(await screen.findByTestId('mate-session-watch'))
      // The page hosts the big view, so the stage is the panel's, not a sheet.
      expect(browserStageStore.get('chat-w1')).toMatchObject({ turnId: null, mode: 'live', surface: 'panel' })
      expect(await screen.findByTestId('preview-tab-body')).toHaveAttribute('data-mode', 'agent')
      expect(screen.getByRole('tab', { name: 'Preview' })).toHaveAttribute('aria-selected', 'true')
      // The big view says whose browser it shows: the worker's session title.
      expect(await screen.findByTestId('browser-live-stage-session', undefined, { timeout: LAZY_STAGE_TIMEOUT_MS })).toHaveTextContent('Read the docs')
    } finally {
      resetBrowserStores(writes)
    }
  })

  it("Expand on the Bot's own browser card keeps the full-screen sheet while the page hosts the big view", async () => {
    const writes = quietBrowserWrites()
    try {
      await renderPage([row({ bound: true, slot_key: 'member-oncall' })])
      fireEvent.click(await rosterRow('oncall'))
      await screen.findByTestId('member-dashboard')
      await waitFor(() => expect(browserStageStore.hasHost()).toBe(true))
      act(() => {
        browserLiveStore.applyEvent({ session_key: 'member-oncall', turn_id: 't1', state: 'live', url: 'https://example.com/docs' })
        browserStageStore.open('member-oncall', { turnId: null, mode: 'live' })
      })
      expect(browserStageStore.get('member-oncall')?.surface).toBe('sheet')
      // The panel stays on the Dashboard: the Bot's card is not moved to the Preview tab.
      expect(screen.getByTestId('member-dashboard')).toBeInTheDocument()
      expect(screen.queryByTestId('preview-tab-body')).toBeNull()
    } finally {
      resetBrowserStores(writes)
    }
  })

  it('while the thread re-confirms, Live is withheld, a shown stage is dropped and the Bot card falls back to the sheet', async () => {
    const writes = quietBrowserWrites()
    try {
      const { store } = await renderPage([row({ bound: true, slot_key: 'member-oncall' })])
      act(() => { store.dispatch(sseConnected()) })
      fireEvent.click(await rosterRow('oncall'))
      await screen.findByTestId('member-dashboard')
      act(() => {
        store.dispatch(sseSlots([
          { key: 'member-oncall', mode: 'member', running: false, messages: 0 },
          { key: 'chat-w1', title: 'Read the docs', mate_root: 'member-oncall', running: true, messages: 2 },
        ] as never))
        browserLiveStore.applyEvent({ session_key: 'chat-w1', turn_id: 't1', state: 'live', url: 'https://example.com/docs' })
      })
      fireEvent.click(screen.getByRole('tab', { name: 'Sessions' }))
      fireEvent.click(await screen.findByTestId('mate-session-watch'))
      expect(browserStageStore.get('chat-w1')?.surface).toBe('panel')
      // A reconnect re-POSTs the thread; its answer is held, so the slot is unconfirmed.
      ;(api.memberThread as ReturnType<typeof vi.fn>).mockImplementation(() => new Promise(() => {}))
      act(() => { store.dispatch(sseDisconnected()) })
      act(() => { store.dispatch(sseConnected()) })
      // The Preview tab is withheld now: its stage goes, and Live is not offered.
      await waitFor(() => expect(browserStageStore.get('chat-w1')).toBeNull())
      fireEvent.click(screen.getByRole('tab', { name: 'Sessions' }))
      expect(screen.queryByTestId('mate-session-watch')).toBeNull()
      // Expand on the Bot's own card in that window opens the full-screen sheet it hosts.
      act(() => { browserStageStore.open('member-oncall', { turnId: null, mode: 'live' }) })
      expect(browserStageStore.get('member-oncall')?.surface).toBe('sheet')
    } finally {
      resetBrowserStores(writes)
    }
  })
})
