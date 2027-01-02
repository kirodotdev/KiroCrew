import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import BusySendButton from '../components/BusySendButton'

function renderButton() {
  render(
    <BusySendButton
      mode="steer"
      onModeChange={vi.fn()}
      onFire={vi.fn()}
    />,
  )
}

async function openMenu() {
  renderButton()
  const trigger = screen.getByTestId('busy-send-caret')
  fireEvent.click(trigger)
  const menu = await screen.findByRole('menu')
  const rows = screen.getAllByRole('menuitemradio')
  await waitFor(() => expect(rows[0]).toHaveFocus())
  return { menu, rows, trigger }
}

describe('BusySendButton menu keyboard contract', () => {
  it('wraps ArrowUp from the first row to the last row', async () => {
    const { rows } = await openMenu()

    rows[0].focus()
    fireEvent.keyDown(rows[0], { key: 'ArrowUp' })

    expect(rows[1]).toHaveFocus()
  })

  it('contains Tab inside the open menu', async () => {
    const { menu, rows } = await openMenu()

    rows[1].focus()
    fireEvent.keyDown(rows[1], { key: 'Tab' })

    expect(screen.getByRole('menu')).toBe(menu)
    expect(rows[0]).toHaveFocus()

    fireEvent.keyDown(rows[0], { key: 'Tab', shiftKey: true })

    expect(screen.getByRole('menu')).toBe(menu)
    expect(rows[1]).toHaveFocus()
  })

  it('remeasures the open menu when the visual viewport changes', async () => {
    const originalViewport = Object.getOwnPropertyDescriptor(window, 'visualViewport')
    const viewport = new EventTarget()
    Object.defineProperty(window, 'visualViewport', {
      configurable: true,
      value: viewport as unknown as VisualViewport,
    })

    try {
      renderButton()
      const trigger = screen.getByTestId('busy-send-caret')
      const split = trigger.parentElement?.parentElement
      expect(split).toBeInstanceOf(HTMLElement)

      let anchor = DOMRect.fromRect({ x: 100, y: 600, width: 56, height: 32 })
      vi.spyOn(split as HTMLElement, 'getBoundingClientRect').mockImplementation(() => anchor)

      fireEvent.click(trigger)
      const menu = await screen.findByRole('menu')
      expect(menu.style.bottom).toBe(`${window.innerHeight - anchor.top + 8}px`)

      anchor = DOMRect.fromRect({ x: 100, y: 760, width: 56, height: 32 })
      fireEvent(viewport, new Event('resize'))

      await waitFor(() => {
        expect(menu.style.bottom).toBe(`${window.innerHeight - anchor.top + 8}px`)
      })
    } finally {
      if (originalViewport) Object.defineProperty(window, 'visualViewport', originalViewport)
      else delete (window as { visualViewport?: VisualViewport }).visualViewport
    }
  })

  // 195px is Zoom Level 200% on a 390px phone; the trigger sits at the right edge.
  it.each([195, 400])('keeps the open menu on a %ipx screen', async screenWidth => {
    const width = Object.getOwnPropertyDescriptor(window, 'innerWidth')
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: screenWidth })
    try {
      renderButton()
      const trigger = screen.getByTestId('busy-send-caret')
      const split = trigger.parentElement?.parentElement as HTMLElement
      vi.spyOn(split, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ x: screenWidth - 56, y: 600, width: 56, height: 32 }))
      fireEvent.click(trigger)
      const menu = await screen.findByRole('menu')
      // The menu is at most 250px and the screen less 16px wide, 8px from each edge.
      const left = parseFloat(menu.style.left)
      expect(left).toBeGreaterThanOrEqual(8)
      expect(left + Math.min(250, screenWidth - 16)).toBeLessThanOrEqual(screenWidth - 8)
    } finally {
      if (width) Object.defineProperty(window, 'innerWidth', width)
    }
  })

  it('closes on Escape and restores focus to the trigger', async () => {
    const { rows, trigger } = await openMenu()

    fireEvent.keyDown(rows[0], { key: 'Escape' })

    expect(screen.queryByRole('menu')).toBeNull()
    expect(trigger).toHaveFocus()
  })
})
