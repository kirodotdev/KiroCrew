import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { sidePanelIn, findSidePanelFaults } from '../utils/sidePanelHealth'
import { i18nT } from '../i18n/t'

const chunk = vi.hoisted(() => ({ fail: true }))
const panelModule = () => {
  if (chunk.fail) throw new Error('panel chunk unavailable')
  return { default: () => <div data-testid="side-panel-root" /> }
}
vi.mock('../pages/chat/SidePanel', () => panelModule())
import '../pages/chat/LazySidePanel'

type PanelModule = typeof import('../pages/chat/LazySidePanel')
let LazySidePanel: PanelModule['default']
const props = { slot: 'chat-1', tabsCtl: {}, onFileSave: async () => {}, canDockBottom: false, fillWidth: 512 } as Parameters<PanelModule['default']>[0]

beforeEach(async () => {
  vi.resetModules()
  vi.doMock('../pages/chat/SidePanel', () => panelModule())
  chunk.fail = true
  ;({ default: LazySidePanel } = await import('../pages/chat/LazySidePanel'))
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('side panel chunk recovery', () => {
  it('keeps failure recovery inside the sized healthy frame, then retries', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const { container } = render(<div data-testid="side-panel-inline"><LazySidePanel {...props} /></div>)
    const frame = screen.getByTestId('side-panel-loading')
    expect(frame.style.width).toBe('512px')
    expect(frame.querySelector('[data-slot="skeleton"]')).not.toBeNull()
    expect(frame.querySelector('[aria-busy="true"]')).not.toBeNull()
    // Waits across LazySidePanel's lazyRetry import of SidePanel (failing).
    await within(frame).findByRole('button', { name: i18nT('components.errorBoundary.try_again') }, { timeout: 5000 })
    expect(frame.querySelector('[data-slot="skeleton"]')).toBeNull()
    expect(frame.querySelector('[aria-busy="true"]')).toBeNull()
    expect(frame.style.width).toBe('512px')
    const column = screen.getByTestId('side-panel-inline')
    expect(sidePanelIn(column)).toBe(frame)
    for (const element of [column, frame]) {
      vi.spyOn(element, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 512, 850))
    }
    expect(findSidePanelFaults({ slot: null, chatPane: container, deskSlide: false, nativeSuspect: false })).toEqual([])
    chunk.fail = false
    vi.doMock('../pages/chat/SidePanel', () => panelModule())
    fireEvent.click(within(frame).getByRole('button', { name: i18nT('components.errorBoundary.try_again') }))
    // Waits across the Try Again retry of LazySidePanel's import of SidePanel.
    await screen.findByTestId('side-panel-root', {}, { timeout: 5000 })
    expect(screen.queryByTestId('side-panel-loading')).toBeNull()
  })
})
