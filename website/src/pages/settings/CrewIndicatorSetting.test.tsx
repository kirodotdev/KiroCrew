/**
 * Settings > Display's Bot status mark: Moving dot is selected by default, and
 * picking Colored dot stores the per-browser choice every avatar reads.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import { CREW_STATUS_DOT_KEY } from '../../hooks/useCrewStatusDot'
import { CrewIndicatorSetting } from './CrewIndicatorSetting'

afterEach(() => localStorage.clear())

describe('CrewIndicatorSetting', () => {
  it('selects Moving dot by default', () => {
    render(<CrewIndicatorSetting />)
    expect(screen.getByRole('radio', { name: 'Moving dot' }).getAttribute('aria-checked')).toBe('true')
    expect(screen.getByRole('radio', { name: 'Colored dot' }).getAttribute('aria-checked')).toBe('false')
  })

  it('stores the colored dot when picked, and the orbit when picked back', () => {
    render(<CrewIndicatorSetting />)
    fireEvent.click(screen.getByRole('radio', { name: 'Colored dot' }))
    expect(localStorage.getItem(CREW_STATUS_DOT_KEY)).toBe('1')
    expect(screen.getByRole('radio', { name: 'Colored dot' }).getAttribute('aria-checked')).toBe('true')
    fireEvent.click(screen.getByRole('radio', { name: 'Moving dot' }))
    expect(localStorage.getItem(CREW_STATUS_DOT_KEY)).toBe('0')
  })
})
