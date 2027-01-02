/** What the bell sheet tells the read rule it covers (lib/sheetCover.ts): a phone sheet until its
 *  slide-out ends, and nothing once its error card replaces it. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { addNotification } from '../store/notificationsSlice'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { NotificationSheet, useNotificationSheet } from '../shell/notifications/notificationSheet'
import { sheetCoversTranscript, sheetHoldsRead, subscribeSheetCover } from '../lib/sheetCover'
import { useAppSelector } from '../store'
import { setActiveId } from '../store/instancesSlice'
import type { ReactNode } from 'react'
import type { Notification } from '../types'
import type { InboxItem } from '../components/notifications/notificationInboxModel'

const phone = vi.hoisted(() => ({ on: false }))
vi.mock('../hooks/useIsMobile', async orig => ({ ...(await orig<object>()), useIsMobile: () => phone.on }))
vi.mock('../components/notifications/NotificationDetailPanel', () => ({ default: () => { throw new Error('detail chunk failed') } }))

let storeOf: ReturnType<typeof createTestStore>
/** The local overlay root, hidden while a remote Crew is in front, as App mounts it. */
function Root({ children }: { children: ReactNode }) {
  const remote = useAppSelector(s => s.instances?.activeId != null)
  return <LocalOverlayRoot hidden={signIn.held || remote}>{children}</LocalOverlayRoot>
}
/** The first-run sign-in hold, which also hides the local overlay root (App). */
const signIn = { held: false }

/** The real hook and sheet, as the shell header mounts them; `sheet()` reads the latest hook value.
 *  With `inbox`, the hook alone in Smart notification's inbox mode with those rows. */
function setup(inbox?: InboxItem[]) {
  const store = createTestStore()
  store.dispatch(addNotification({ kind: 'agent', ts: '1700000000.000001', title: 'Note', body: 'b', acked: false } as Notification))
  storeOf = store
  let latest: ReturnType<typeof useNotificationSheet> | null = null
  function Harness() {
    const s = useNotificationSheet(!!inbox, inbox)
    latest = s
    return inbox ? null : <NotificationSheet sheet={s} />
  }
  render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter><Root><Harness /></Root></MemoryRouter></Provider></QueryClientProvider>)
  return () => latest!
}

describe('the bell sheet as a cover of the transcript', () => {
  afterEach(() => { phone.on = false; signIn.held = false; vi.restoreAllMocks() })

  it('a phone sheet covers the transcript until its slide-out ends', async () => {
    phone.on = true
    const sheet = setup()
    act(() => { sheet().toggle() })
    expect(sheetCoversTranscript()).toBe(true)
    act(() => { sheet().closePanel() })
    expect(sheet().phase).toBe('closing')
    expect(sheetCoversTranscript()).toBe(true)
    await waitFor(() => expect(sheet().phase).toBe('closed'), { timeout: 3000 })
    expect(sheetCoversTranscript()).toBe(false)
  })

  it('the error card that replaces a failed detail card covers no transcript', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const sheet = setup()
    act(() => { sheet().openPanelOn('1700000000.000001') })
    expect(sheet().selected).not.toBeNull()
    // The lazy detail module resolves, its render throws, and the error card's CoverRelease effect runs.
    await waitFor(() => expect(sheetCoversTranscript()).toBe(false), { timeout: 5000 })
  })

  it('a banner tap in the inbox covers the transcript until its card opens, and not once the sheet closes first', () => {
    const sheet = setup([{ id: 'note:1', kind: 'note', at: null, note: { ts: '1700000000.000001' } } as unknown as InboxItem])
    act(() => { sheet().openPanelOn('1700000000.000001') })
    expect(sheet().revealTs).toBe('1700000000.000001')
    expect(sheetCoversTranscript()).toBe(true)
    act(() => { sheet().closePanel() })
    expect(sheetCoversTranscript()).toBe(false)
  })

  it('a banner tap in the inbox on a note with no row covers nothing', () => {
    const sheet = setup([])
    act(() => { sheet().openPanelOn('1700000000.000001') })
    expect(sheetCoversTranscript()).toBe(false)
  })

  it('with Local in front, a banner tap holds no read; from under an SSH Crew its inbox card holds it until the sheet closes', () => {
    const rows = [{ id: 'note:1', kind: 'note', at: null, note: { ts: '1700000000.000001' } } as unknown as InboxItem]
    const local = setup(rows)
    act(() => { local().openPanelOn('1700000000.000001') })
    expect(sheetCoversTranscript()).toBe(true)
    expect(sheetHoldsRead()).toBe(false)
    act(() => { local().closePanel() })
    const sheet = setup(rows)
    act(() => { storeOf.dispatch(setActiveId('ssh-1')) })
    act(() => { sheet().openPanelOn('1700000000.000001') })
    expect(storeOf.getState().instances.activeId).toBeNull()
    expect(sheetHoldsRead()).toBe(true)
    act(() => { sheet().closePanel() })
    expect(sheetHoldsRead()).toBe(false)
  })

  it('a banner tap while the first-run sign-in hold hides the local view holds no read: no remote Crew is in front', () => {
    signIn.held = true
    const sheet = setup()
    let held = false
    const off = subscribeSheetCover(() => { held ||= sheetHoldsRead() })
    try {
      act(() => { sheet().openPanelOn('1700000000.000001') })
      expect(held).toBe(false)
    } finally { off() }
  })
})
