/**
 * The feed's search matches a gateway-written note by the copy it shows, so a
 * language switch with a search typed in re-runs the match in the new language.
 * A note about a wake-up nobody could take shows whole; other notes are clipped.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { screen, fireEvent, act } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import { noteText } from '../components/notifications/notifMeta'
import { i18next } from '../i18n/all'
import zh from '../i18n/locales/zh-CN.json'
import type { RootState } from '../store'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
  },
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const note: Notification = {
  kind: 'agent',
  ts: '2026-11-06T10:00:00Z',
  title: 'Default model applied',
  body: 'The saved default model is now in effect.',
  acked: false,
  i18n: { id: 'default_model_applied' },
}

describe('searching the feed across a language switch', () => {
  afterEach(async () => { await act(async () => { await i18next.changeLanguage('en') }) })

  it('matches a gateway-written note in the language it now shows', async () => {
    await i18next.changeLanguage('en')
    const store = createTestStore({ notifications: { items: [note] } as RootState['notifications'] })
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} />, { store })
    const title = zh.components.notifications.systemNote.default_model_applied_title
    fireEvent.change(screen.getByRole('textbox'), { target: { value: title } })
    expect(screen.queryByText(title)).toBeNull()

    await act(async () => { await i18next.changeLanguage('zh-CN') })
    expect(screen.getByText(title)).toBeInTheDocument()
  })
})

describe.each(['panel', 'mac'] as const)('how much of a note the feed shows (%s)', variant => {
  const text = 'Check the deploy and tell me what changed '.repeat(3).trim()
  const show = (n: Notification) => {
    const store = createTestStore({ notifications: { items: [n] } as RootState['notifications'] })
    renderWithProviders(<NotificationFeed variant={variant} selectedTs={null} onSelect={() => {}} />, { store })
  }

  it('shows the whole title and body of a wake_chat_deleted note', () => {
    const wake: Notification = { ...note, i18n: { id: 'wake_chat_deleted', params: { due: 1_798_488_000, text } } }
    const { title, body } = noteText(wake)
    expect(body.length).toBeGreaterThan(140)
    show(wake)
    for (const shown of [title, body]) expect(screen.getByText(shown).className).not.toMatch(/truncate|line-clamp/)
  })

  it('keeps the clamp and the cut of an ordinary note', () => {
    const body = `${text} ${text}`
    show({ ...note, title: 'Plain note', body, i18n: undefined })
    expect(screen.getByText('Plain note')).toHaveClass('truncate')
    expect(screen.getByText(body.slice(0, variant === 'mac' ? 140 : 80).trim())).toHaveClass(variant === 'mac' ? 'line-clamp-2' : 'truncate')
  })
})
