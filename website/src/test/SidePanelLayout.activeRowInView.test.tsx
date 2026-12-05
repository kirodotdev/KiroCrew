/**
 * The rail's open tab must be inside the scrolling tab list. Opening Settings at
 * /settings/security/docs on a laptop-height window left the highlighted
 * Security row clipped under the "More below" strip, because nothing scrolled
 * the list to it. jsdom does no layout, so row and list rectangles are stubbed.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'

vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

const TABS: SidePanelTab[] = [
  { key: 'overview', label: 'Overview', icon: null },
  { key: 'security', label: 'Security', icon: null },
]

const rect = (top: number, bottom: number) => ({ top, bottom, left: 0, right: 0, width: 0, height: bottom - top, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

/** The list spans 0-100 px; the Security row is placed by the caller. */
function renderAt(securityRow: [number, number]) {
  const proto = window.HTMLElement.prototype
  vi.spyOn(proto, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this.dataset.testid === 'side-panel-tab-list') return rect(0, 100)
    if (this.getAttribute('aria-current') === 'page') return rect(...securityRow)
    return rect(0, 0)
  })
  const scrollTop = vi.spyOn(proto, 'scrollTop', 'set').mockImplementation(() => {})
  render(
    <MemoryRouter initialEntries={['/settings']}>
      <SidePanelLayout title="Settings" tabs={TABS} rememberKey="test-active-row" defaultTab="security">
        {tab => <div>{tab}</div>}
      </SidePanelLayout>
    </MemoryRouter>,
  )
  return scrollTop
}

describe('side-panel rail: open tab stays in view', () => {
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('scrolls the list down when the open row is clipped at the bottom', () => {
    const set = renderAt([90, 130])
    expect(screen.getByRole('button', { name: 'Security' }).getAttribute('aria-current')).toBe('page')
    expect(set).toHaveBeenCalled()
  })

  it('leaves the list alone when the open row is already visible', () => {
    const set = renderAt([20, 60])
    expect(set).not.toHaveBeenCalled()
  })
})
