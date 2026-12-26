/**
 * The detail panel's link button names where it goes for a note whose copy the
 * gateway named: the paused-share note's button reads "Review shared servers",
 * and the permissions-waiting note's "Review permissions", in the dashboard's
 * language, and no bare "Open" is drawn beside it. A note without such a label
 * keeps "Open". The permissions-waiting note draws no button that approves:
 * approving stays on the app's page.
 */

import { describe, it, expect, vi, afterEach } from 'vitest'
import { cleanup, screen } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import { i18nT } from '../i18n/t'
import { i18next } from '../i18n/all'
import zh from '../i18n/locales/zh-CN.json'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({
  api: { taskRunToChat: vi.fn(), cronToChat: vi.fn(), crons: vi.fn(), resolveApproval: vi.fn(), ackNotification: vi.fn().mockResolvedValue({}) },
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const OPEN = i18nT('components.notifications.notificationDetailPanel.open')
const pausedNote: Notification = {
  kind: 'agent', ts: '2026-11-13T07:00:00Z', title: 'A shared MCP server is paused',
  body: 'stored English', url: '/mcp?view=sharing&review=1',
  i18n: { id: 'mcp_share_paused', params: { names: 'alpha-mcp' } },
} as unknown as Notification
const waitingNote: Notification = {
  kind: 'apps', ts: '2026-12-05T07:00:00Z', title: 'stored title',
  body: 'stored body', url: '/apps/detail/perm-demo', channel: 'system.apps',
  i18n: { id: 'app_permissions_waiting', params: { name: 'perm-demo' } },
} as unknown as Notification

describe('NotificationDetailPanel -- link button label', () => {
  // Unmount first: a language switch re-renders a mounted panel outside act().
  afterEach(async () => { cleanup(); await i18next.changeLanguage('en') })

  it.each([
    ['bots_missing', { count: 2, before: 14 }, 'Review missing Bots'],
    ['sandbox_off', undefined, 'Open the sandbox setting'],
  ])('names the %s note\'s one button after what it opens', (id, params, name) => {
    const note = { ...pausedNote, url: '/settings/security', i18n: { id, params } } as unknown as Notification
    renderWithProviders(<NotificationDetailPanel n={note} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name })).toBeTruthy()
    expect(screen.queryByText(pausedNote.title)).toBeNull()
  })

  it('names the paused-share note\'s button after the review it opens', () => {
    renderWithProviders(<NotificationDetailPanel n={pausedNote} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Review shared servers' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: OPEN })).toBeNull()
  })

  it('keeps "Open" for a note that names no label', () => {
    const plain = { kind: 'agent', ts: '2026-11-13T07:01:00Z', title: 't', body: 'b', url: '/schedule' } as unknown as Notification
    renderWithProviders(<NotificationDetailPanel n={plain} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name: OPEN })).toBeTruthy()
  })

  it('renders the permissions-waiting note\'s copy and a "Review permissions" link, with no approve button', () => {
    renderWithProviders(<NotificationDetailPanel n={waitingNote} onClose={vi.fn()} />)
    expect(screen.getAllByText('perm-demo has new permissions waiting').length).toBeGreaterThan(0)
    expect(screen.getAllByText(/stay off until you review and approve them on the app's page/).length).toBeGreaterThan(0)
    expect(screen.queryByText('stored title')).toBeNull()
    expect(screen.getByRole('button', { name: 'Review permissions' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: OPEN })).toBeNull()
    expect(screen.queryByRole('button', { name: /approve/i })).toBeNull()
  })

  it('renders the permissions-waiting copy and link label in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    renderWithProviders(<NotificationDetailPanel n={waitingNote} onClose={vi.fn()} />)
    const copy = zh.components.notifications.systemNote
    expect(screen.getAllByText(copy.app_permissions_waiting_title.replace('{{name}}', 'perm-demo')).length).toBeGreaterThan(0)
    expect(screen.getAllByText(copy.app_permissions_waiting_body).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: copy.app_permissions_waiting_link })).toBeTruthy()
  })
})
