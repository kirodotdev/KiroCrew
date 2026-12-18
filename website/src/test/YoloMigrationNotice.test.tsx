import { describe, it, expect, vi, afterEach } from 'vitest'

vi.mock('../api/client', () => ({
  api: {
    dismissYoloMigrationNotice: vi.fn(),
    status: vi.fn().mockResolvedValue({}),
    viewerOwnerOk: vi.fn().mockResolvedValue(true),
  },
}))

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import YoloMigrationNotice from '../components/YoloMigrationNotice'
import { createTestStore } from './helpers'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'

afterEach(() => {
  cleanup()
  queryClient.clear()
})

describe('YoloMigrationNotice', () => {
  it('reports a failed Dismiss as a blocking alert', async () => {
    vi.mocked(api.dismissYoloMigrationNotice).mockRejectedValue(new Error('down'))
    const store = createTestStore({ dashboard: { status: { yolo_migration_notice: true } } as never })
    render(
      <Provider store={store}>
        <MemoryRouter>
          <YoloMigrationNotice />
        </MemoryRouter>
      </Provider>,
    )
    await waitFor(() => expect(queryClient.getQueryState([...sharedCrewKeys.viewer, 'owner-ok'])?.status).toBe('success'))
    const notice = await screen.findByTestId('yolo-migration-notice')
    fireEvent.click(notice.querySelector('button[aria-label]') as HTMLElement)
    expect(await screen.findByRole('alert')).toBeInTheDocument()
  })

  it('brings the banner back once the error of a failed Dismiss is closed', async () => {
    vi.mocked(api.dismissYoloMigrationNotice).mockRejectedValue(new Error('dismiss_not_saved'))
    const store = createTestStore({ dashboard: { status: { yolo_migration_notice: true } } as never })
    render(
      <Provider store={store}>
        <MemoryRouter>
          <YoloMigrationNotice />
        </MemoryRouter>
      </Provider>,
    )
    await waitFor(() => expect(queryClient.getQueryState([...sharedCrewKeys.viewer, 'owner-ok'])?.status).toBe('success'))
    const notice = await screen.findByTestId('yolo-migration-notice')
    fireEvent.click(notice.querySelector('button[aria-label]') as HTMLElement)
    const alert = await screen.findByRole('alert')
    fireEvent.click(alert.querySelector('button[aria-label]') as HTMLElement)
    // The gateway still owes it: the banner and its Dismiss are there to retry.
    expect(await screen.findByTestId('yolo-migration-notice')).toBeInTheDocument()
  })
})
