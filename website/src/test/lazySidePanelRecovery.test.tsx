import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect } from 'react'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { sidePanelIn, findSidePanelFaults } from '../utils/sidePanelHealth'
import { i18nT } from '../i18n/t'

const chunk = vi.hoisted(() => ({ fail: true, mounts: 0 }))
function MockPanel() {
  useEffect(() => { chunk.mounts++ }, [])
  return <div data-testid="side-panel-root" />
}
const panelModule = () => {
  if (chunk.fail) throw new Error('panel chunk unavailable')
  return { default: MockPanel }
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
  chunk.mounts = 0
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

  it('sizes the loading frame at the resting width the loaded panel takes', () => {
    // A 1440 window, the 54 slim rail, two 4px gaps and a 260 sidebar plus its gap: C is 1114,
    // so the panel rests at 40% of C (446), never at a fixed 460 while its chunk loads.
    const width = window.innerWidth
    window.innerWidth = 1440
    try {
      render(<LazySidePanel {...props} fillWidth={undefined} extraReserveW={260} />)
      expect(screen.getByTestId('side-panel-loading').style.width).toBe('446px')
    } finally {
      window.innerWidth = width
    }
  })

  it('hands the frame to the loaded panel without an unsized skeleton or a remount', async () => {
    chunk.fail = false
    vi.doMock('../pages/chat/SidePanel', () => panelModule())
    // Every DOM change: a skeleton on screen sits inside the sized frame.
    const unsized: string[] = []
    const observer = new MutationObserver(() => {
      for (const skeleton of document.querySelectorAll('[data-slot="skeleton"]')) {
        if (!skeleton.closest('[data-testid="side-panel-loading"]')) unsized.push(document.body.innerHTML)
      }
    })
    observer.observe(document.body, { childList: true, subtree: true, attributes: true })
    render(<div data-testid="side-panel-inline"><LazySidePanel {...props} /></div>)
    expect(screen.getByTestId('side-panel-loading').style.width).toBe('512px')
    // Waits across LazySidePanel's lazyRetry import of SidePanel.
    await screen.findByTestId('side-panel-root', {}, { timeout: 5000 })
    observer.disconnect()
    expect(unsized).toEqual([])
    expect(screen.queryByTestId('side-panel-loading')).toBeNull()
    expect(chunk.mounts).toBe(1)
  })
})
