/**
 * A rail badge whose count depends on the Smart notification setting (the
 * Notifications surface's) follows a flip at once, in both directions, while
 * the Redux state object stays the same: the badge subscribes to the setting.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { act, screen } from '@testing-library/react'
import '../surfaces/builtins'
import { NavBadge } from '../App'
import { addNotification } from '../store/notificationsSlice'
import { keepSmartNotification, SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { createTestStore, renderWithProviders } from './helpers'

afterEach(() => localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY))

describe('NavBadge and the Smart notification setting', () => {
  it('drops and restores the Notifications count when the setting flips', () => {
    const store = createTestStore()
    store.dispatch(addNotification({ kind: 'agent', title: 'Ordinary note', body: '', ts: '1700000000.1' }))
    renderWithProviders(<NavBadge navId="notifications" collapsed={false} appBadges={{}} />, { store })
    expect(screen.getByText('1')).toBeInTheDocument()
    const before = store.getState()
    act(() => { keepSmartNotification(true) })
    expect(store.getState()).toBe(before)
    // Nothing waits: an ordinary note holds no number up while it is on.
    expect(screen.queryByText('1')).toBeNull()
    act(() => { keepSmartNotification(false) })
    expect(store.getState()).toBe(before)
    expect(screen.getByText('1')).toBeInTheDocument()
  })
})
