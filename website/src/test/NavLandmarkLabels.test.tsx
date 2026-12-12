/** The Settings and Customize rails are named navigation landmarks.
 *
 *  A page can hold three `<nav>` elements: the app's main navigation, the
 *  side-panel rail and the sub-rail inside a pane. The main one was named; the
 *  other two had no name, so a screen reader listed several "navigation"
 *  landmarks it could not tell apart (axe `landmark-unique`). Each rail now
 *  carries the name it already shows as its title.
 */

import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SettingsSubNav } from '../components/SettingsSubNav'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'

let mobile = false
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mobile }))
vi.mock('../hooks/useContainerWidth', () => ({
  useContainerWidth: () => [{ current: null }, 900],
}))

const TABS: SidePanelTab[] = [
  { key: 'general', label: 'General', icon: null },
  { key: 'chat', label: 'Chat', icon: null },
]

afterEach(() => { mobile = false })

describe('rail landmarks', () => {
  it('names the side-panel rail after its title', () => {
    render(
      <MemoryRouter initialEntries={['/settings?tab=general']}>
        <SidePanelLayout title="Account & Settings" tabs={TABS} rememberKey="nav-label-test">
          {tab => <div>{tab}</div>}
        </SidePanelLayout>
      </MemoryRouter>,
    )
    expect(screen.getByRole('navigation', { name: 'Account & Settings' })).toBeInTheDocument()
  })

  it('names the sub-rail after its list label', () => {
    render(
      <MemoryRouter initialEntries={['/settings/chat?sub=slack']}>
        <SettingsSubNav items={[{ key: 'slack', label: 'Slack' }, { key: 'discord', label: 'Discord' }]} listLabel="Chat channels">
          {active => <div>{active}</div>}
        </SettingsSubNav>
      </MemoryRouter>,
    )
    expect(screen.getByRole('navigation', { name: 'Chat channels' })).toBeInTheDocument()
  })
})
