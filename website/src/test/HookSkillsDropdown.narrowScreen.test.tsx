import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { createRef } from 'react'
import HookSkillsDropdown from '../components/HookSkillsDropdown'

// Zoom Level 200% on a 390px phone lays the page out 195 CSS px wide.
describe('HookSkillsDropdown on a narrow screen', () => {
  it.each([20, 150])('stays on screen when its trigger starts at %ipx', left => {
    const width = Object.getOwnPropertyDescriptor(window, 'innerWidth')
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 195 })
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
      expect(x + Math.min(288, 195 - 16)).toBeLessThanOrEqual(195 - 8)
    } finally {
      if (width) Object.defineProperty(window, 'innerWidth', width)
    }
  })
})
