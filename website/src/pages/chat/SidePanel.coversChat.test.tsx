/** Whether the side panel tells its views that it covers the chat's composer. */
import { afterEach, expect, it, vi } from 'vitest'
import { screen } from '@testing-library/react'

vi.mock('./ActivityViewer', () => ({
  default: ({ view, coversChat }: { view: string; coversChat?: boolean }) => <div data-testid={`view-${view}`} data-covers-chat={String(coversChat)} />,
}))

import { usePanelTabs } from '../../hooks/usePanelTabs'
import { setSidePanelDock } from '../../hooks/useSidePanelDock'
import { renderWithProviders } from '../../test/helpers'
import SidePanel from './SidePanel'

const SLOT = 'chat-covers'

function Panel(props: { fillWidth?: number; overlay?: boolean }) {
  const tabsCtl = usePanelTabs(SLOT)
  return (
    <>
      <button onClick={() => tabsCtl.openView('workflows')}>open</button>
      <SidePanel tabsCtl={tabsCtl} slot={SLOT} onFileSave={async () => {}} onClose={() => {}} {...props} />
    </>
  )
}

afterEach(() => {
  setSidePanelDock('right')
})

it.each([
  ['beside the chat', {}, 'right', 'false'],
  ['across the whole chat column of a narrow window', { fillWidth: 640 }, 'right', 'true'],
  ['docked under the chat in that window', { fillWidth: 640 }, 'bottom', 'false'],
  ['over the chat, as the Bots page draws it', { overlay: true }, 'right', 'true'],
] as const)('a panel %s', async (_case, props, dock, covers) => {
  // Given: the panel at that place, with its Workflows tab open
  setSidePanelDock(dock)
  renderWithProviders(<Panel {...props} />)
  screen.getByRole('button', { name: 'open' }).click()
  // Then: the tab knows whether the composer is in sight
  expect(await screen.findByTestId('view-workflows')).toHaveAttribute('data-covers-chat', covers)
})
