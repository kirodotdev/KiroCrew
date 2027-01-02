import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { createRef } from 'react'
import HookSkillsDropdown from '../components/HookSkillsDropdown'

// Zoom Level 200% on a 390px phone lays the page out 195 CSS px wide. A larger
// browser font makes the 18rem box wider than 288px.
describe('HookSkillsDropdown on a narrow screen', () => {
  it.each([
    { screen: 195, font: 16, left: 20 },
    { screen: 195, font: 16, left: 150 },
    { screen: 390, font: 20, left: 200 },
  ])('stays on screen: $screen px wide, $font px font, trigger at $left px', ({ screen: screenWidth, font, left }) => {
    const width = Object.getOwnPropertyDescriptor(window, 'innerWidth')
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: screenWidth })
    document.documentElement.style.fontSize = `${font}px`
    try {
      const anchor = document.createElement('button')
      vi.spyOn(anchor, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ x: left, y: 100, width: 40, height: 24 }))
      const anchorRef = { current: anchor }
      const dropdownRef = createRef<HTMLDivElement>()
      render(
        <HookSkillsDropdown
          anchorRef={anchorRef}
          dropdownRef={dropdownRef}
          inputRef={createRef<HTMLInputElement>()}
          filter=""
          setFilter={vi.fn()}
          onClose={vi.fn()}
          catalogStatus="success"
          selected={[]}
          filtered={[]}
          byKey={new Map()}
          onAdd={vi.fn()}
          onRemove={vi.fn()}
        />,
      )
      expect(screen.getByRole('textbox')).toBeInTheDocument()
      const box = dropdownRef.current!
      // The box is at most 18rem and the screen less 16px wide, 8px from each edge.
      const x = parseFloat(box.style.left)
      expect(x).toBeGreaterThanOrEqual(8)
      expect(x + Math.min(18 * font, screenWidth - 16)).toBeLessThanOrEqual(screenWidth - 8)
    } finally {
      document.documentElement.style.fontSize = ''
      if (width) Object.defineProperty(window, 'innerWidth', width)
    }
  })

  it('opens above a trigger low on a 422px-tall screen, capped to the room there', () => {
    const height = Object.getOwnPropertyDescriptor(window, 'innerHeight')
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 422 })
    document.documentElement.style.fontSize = '20px'
    try {
      const anchor = document.createElement('button')
      vi.spyOn(anchor, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ x: 20, y: 300, width: 40, height: 24 }))
      const dropdownRef = createRef<HTMLDivElement>()
      render(
        <HookSkillsDropdown
          anchorRef={{ current: anchor }}
          dropdownRef={dropdownRef}
          inputRef={createRef<HTMLInputElement>()}
          filter=""
          setFilter={vi.fn()}
          onClose={vi.fn()}
          catalogStatus="success"
          selected={[]}
          filtered={[]}
          byKey={new Map()}
          onAdd={vi.fn()}
          onRemove={vi.fn()}
        />,
      )
      const box = dropdownRef.current!
      // Below has 86px and above 288px, under the box's own 15rem (300px).
      expect(box.style.top).toBe('')
      expect(box.style.bottom).toBe('126px')
      expect(box.style.maxHeight).toBe('288px')
    } finally {
      document.documentElement.style.fontSize = ''
      if (height) Object.defineProperty(window, 'innerHeight', height)
    }
  })
})
