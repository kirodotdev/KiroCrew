/**
 * The note panel reads the session list for the note's own session and, when
 * that session is gone, for the chat whose title its text names. It reads only
 * each row's key, title, mode, surface and agent, so a row write that changes
 * none of them must neither re-render the panel nor match the note against
 * every title again. A retitle still reaches the match.
 */
import { Profiler } from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, screen } from '@testing-library/react'

import { renderWithProviders, createTestStore } from './helpers'
import type { RootState } from '../store'
import dashboardReducer, { sseSlotPatch } from '../store/dashboardSlice'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import { i18nT } from '../i18n/t'
import type { ChatSlot, Notification } from '../types'
import { ThemeBootProbe, themeBootSettled } from './themeBootSettled'

vi.mock('../api/client', () => ({
  api: { ackNotification: vi.fn().mockResolvedValue({}), unackNotification: vi.fn().mockResolvedValue({}) },
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))

const WRITES = 20
// A worker's note whose session has since closed: the panel falls back to matching its text.
const note: Notification = {
  kind: 'info', ts: '2026-12-04T07:00:00Z', slot: 'worker-closed', title: 'Worker finished', body: 'The Release notes draft is ready for review.',
}

async function renderPanel(sessions: number, n: Notification = note) {
  const slots = Array.from({ length: sessions }, (_, i) => ({ key: `slot-${i}`, title: `Session number ${i}`, messages: 2, running: false }) as ChatSlot)
  const dashboard = { ...dashboardReducer(undefined, { type: '@@init' }), slots } as unknown as RootState['dashboard']
  const store = createTestStore({ dashboard, notifications: { items: [n] } as RootState['notifications'] })
  let commits = 0
  renderWithProviders(<><Profiler id="note-panel" onRender={() => { commits++ }}><NotificationDetailPanel n={n} onClose={vi.fn()} /></Profiler><ThemeBootProbe /></>, { store })
  await themeBootSettled()
  return { store, commits: () => commits }
}

/** Counts `new RegExp(...)` calls while installed; regex literals do not pass through it. */
function countRegExps() {
  const Real = globalThis.RegExp
  const state = { built: 0 }
  globalThis.RegExp = new Proxy(Real, { construct(target, args) { state.built++; return new target(...(args as [string, string?])) } })
  return { state, restore: () => { globalThis.RegExp = Real } }
}

let restore: (() => void) | null = null
afterEach(() => { restore?.(); restore = null })

describe('the note panel and other sessions\' row writes', () => {
  it.each([20, 100, 300])('a row write that changes no title neither re-renders the panel nor re-matches the note (%i sessions)', async (sessions) => {
    const { store, commits } = await renderPanel(sessions)
    const c0 = commits()
    const counter = countRegExps()
    restore = counter.restore
    for (let f = 0; f < WRITES; f++) {
      act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'slot-3', running: f % 2 === 0, last_message: `m${f}` } as ChatSlot] })) })
    }
    expect({ commits: commits() - c0, regexps: counter.state.built }).toEqual({ commits: 0, regexps: 0 })
  })

  it('still finds the chat once a session takes the title the note names', async () => {
    const { store } = await renderPanel(20, { ...note, slot: undefined })
    const goToChat = () => screen.queryByRole('button', { name: new RegExp(i18nT('components.notifications.notificationDetailPanel.go_to_chat')) })
    expect(goToChat()).toBeNull()
    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'slot-3', title: 'Release notes' } as ChatSlot] })) })
    expect(goToChat()).not.toBeNull()
  })
})
