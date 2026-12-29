import { afterEach, describe, expect, it } from 'vitest'
import { act, cleanup, screen } from '@testing-library/react'

import { sseStatus } from '../store/dashboardSlice'
import type { StatusData } from '../types'
import { createTestStore, renderWithProviders } from '../test/helpers'
import DataHomeNotSavingNotice from './DataHomeNotSavingNotice'

const status = (cause: StatusData['data_home_not_saving']) => ({
  uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
  data_home_not_saving: cause,
}) as StatusData

describe('DataHomeNotSavingNotice', () => {
  afterEach(() => { cleanup() })

  it('says new messages are not being saved while the disk is full, and goes away once saving works', () => {
    const store = createTestStore()
    store.dispatch(sseStatus(status('disk_full')))
    renderWithProviders(<DataHomeNotSavingNotice />, { store, route: '/chat' })
    const notice = screen.getByTestId('data-home-not-saving')
    expect(notice).toHaveTextContent('Disk full: new messages are not being saved')
    expect(notice).toHaveTextContent('Free space on the disk that holds the Kiro Crew data folder.')
    act(() => { store.dispatch(sseStatus(status(null))) })
    expect(screen.queryByTestId('data-home-not-saving')).toBeNull()
  })

  it('names a quota and a read-only folder apart from a full disk', () => {
    const store = createTestStore()
    store.dispatch(sseStatus(status('quota')))
    renderWithProviders(<DataHomeNotSavingNotice />, { store, route: '/chat' })
    expect(screen.getByTestId('data-home-not-saving')).toHaveTextContent('Disk quota reached: new messages are not being saved')
    act(() => { store.dispatch(sseStatus(status('read_only'))) })
    const notice = screen.getByTestId('data-home-not-saving')
    expect(notice).toHaveTextContent('Data folder is read-only: new messages are not being saved')
    expect(notice).toHaveTextContent('Make the disk that holds the Kiro Crew data folder writable again.')
  })

  it('shows nothing while saving works or on an older gateway that sends no cause', () => {
    const store = createTestStore()
    store.dispatch(sseStatus({ ...status(null), data_home_not_saving: undefined }))
    renderWithProviders(<DataHomeNotSavingNotice />, { store, route: '/chat' })
    expect(screen.queryByTestId('data-home-not-saving')).toBeNull()
  })
})
