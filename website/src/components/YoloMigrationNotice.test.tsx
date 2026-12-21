import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', () => ({
  api: {
    viewerOwnerOk: vi.fn(),
    dismissYoloMigrationNotice: vi.fn(),
    status: vi.fn(),
  },
}))

import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { useLocation } from 'react-router-dom'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { sseStatus } from '../store/dashboardSlice'
import type { StatusData } from '../types'
import { createTestStore, renderWithProviders } from '../test/helpers'
import YoloMigrationNotice from './YoloMigrationNotice'

const MESSAGE = 'Your old YOLO is now Trust on all chats, with no 6-hour timer. Trust still asks for held rules, cloud deletes, sub-agent cards and deny rules you turned on. The new YOLO, in Settings > Security, approves everything.'

const status = (notice: boolean) => ({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0, yolo_migration_notice: notice }) as StatusData

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>
}

function mount(notice: boolean) {
  const store = createTestStore()
  store.dispatch(sseStatus(status(notice)))
  renderWithProviders(<><YoloMigrationNotice /><Where /></>, { store, route: '/chat' })
  return store
}

describe('YoloMigrationNotice', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.mocked(api.viewerOwnerOk).mockReset().mockResolvedValue(true)
    vi.mocked(api.dismissYoloMigrationNotice).mockReset().mockResolvedValue({ ok: true })
    vi.mocked(api.status).mockReset().mockResolvedValue(status(false))
  })
  afterEach(() => { cleanup(); queryClient.clear() })

  it('shows the owner the one-time notice with both facts, and links to Settings > Security > YOLO', async () => {
    mount(true)
    expect(await screen.findByTestId('yolo-migration-notice')).toHaveTextContent(MESSAGE)
    expect(MESSAGE).not.toMatch(/nothing changed/i)
    fireEvent.click(screen.getByRole('button', { name: 'Open Settings' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/settings/security/approval')
  })

  it('says the chats stayed on Normal when the policy denies Trust', async () => {
    const store = createTestStore()
    store.dispatch(sseStatus({ ...status(true), yolo_migration_kept_normal: true } as StatusData))
    renderWithProviders(<YoloMigrationNotice />, { store, route: '/chat' })
    const notice = await screen.findByTestId('yolo-migration-notice')
    expect(notice).toHaveTextContent("Your organization's policy does not allow Trust, and your chats stay on Normal")
    expect(notice).not.toHaveTextContent(MESSAGE)
  })

  it('dismiss records it on the gateway and hides the notice', async () => {
    const store = mount(true)
    fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('yolo-migration-notice')).toBeNull()
    expect(api.dismissYoloMigrationNotice).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(store.getState().dashboard.status?.yolo_migration_notice).toBe(false))
  })

  it('a failed dismiss says so', async () => {
    vi.mocked(api.dismissYoloMigrationNotice).mockRejectedValue(new Error('down'))
    mount(true)
    fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }))
    expect(await screen.findByText('Could not save that you closed this notice. It may show again.')).toBeInTheDocument()
  })

  it('shows nothing once dismissed, or to anyone but the owner', async () => {
    mount(false)
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    expect(screen.queryByTestId('yolo-migration-notice')).toBeNull()
    cleanup()
    queryClient.clear()
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    mount(true)
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('yolo-migration-notice')).toBeNull()
  })
})
