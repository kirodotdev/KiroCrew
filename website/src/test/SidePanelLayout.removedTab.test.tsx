/**
 * A remembered tab that leaves the list while the page stays open (its Feature
 * Preview turned off in another browser tab) must not stay shown: the pane falls
 * back to the first tab still listed, as a stale `?tab=` already does.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'

vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

const WITH: SidePanelTab[] = [
  { key: 'overview', label: 'Overview', icon: null },
  { key: 'automations', label: 'Automations', icon: null },
]
const WITHOUT = WITH.slice(0, 1)

function Page({ tabs }: { tabs: SidePanelTab[] }) {
  return (
    <SidePanelLayout title="Customize" tabs={tabs} rememberKey="removed-tab">
      {tab => <div data-testid="pane">{tab}</div>}
    </SidePanelLayout>
  )
}

describe('SidePanelLayout with a remembered tab that leaves the list', () => {
  beforeEach(() => {
    sessionStorage.clear()
    sessionStorage.setItem('kirocrew:sidepanel-tab:removed-tab', 'automations')
  })
  afterEach(() => cleanup())

  it('shows the first listed tab once the remembered one is gone', () => {
    const view = render(<MemoryRouter initialEntries={['/capabilities']}><Page tabs={WITH} /></MemoryRouter>)
    expect(screen.getByTestId('pane')).toHaveTextContent('automations')
    view.rerender(<MemoryRouter initialEntries={['/capabilities']}><Page tabs={WITHOUT} /></MemoryRouter>)
    expect(screen.getByTestId('pane')).toHaveTextContent('overview')
  })
})
