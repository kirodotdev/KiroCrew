import { expect, it, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { usePanelTabs } from '../hooks/usePanelTabs'
import SidePanel from '../pages/chat/SidePanel'
import { renderWithProviders } from './helpers'

vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => true }))

const LEADING_IDS = ['test-leading-tab']

function PhonePanel() {
  const tabsCtl = usePanelTabs('rail-test', undefined, { leadingIds: LEADING_IDS })
  return (
    <SidePanel
      tabsCtl={tabsCtl}
      slot="rail-test"
      onFileSave={async () => {}}
      leadingTabs={[{
        id: LEADING_IDS[0],
        title: 'Search',
        icon: null,
        bare: true,
        render: () => <div data-testid="bare-tab-content" />,
      }]}
    />
  )
}

it('reserves the phone rail once at the body boundary, even for a bare tab', () => {
  renderWithProviders(<PhonePanel />)

  const body = screen.getByTestId('side-panel-body')
  expect(body).toContainElement(screen.getByTestId('bare-tab-content'))
  expect(body).toHaveClass(
    'ml-[var(--safe-area-rail-left,0px)]',
    'mr-[var(--safe-area-rail-right,0px)]',
    '*:[--safe-area-rail-left:0px]',
    '*:[--safe-area-rail-right:0px]',
  )
  expect(screen.getByTestId('side-panel-strip')).toHaveClass('!hidden')
})
