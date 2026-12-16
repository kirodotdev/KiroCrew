import React from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, act } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { PREVIEW_STRIP_H, setStripHeight, stubStripHeights } from './stripHeights'

// The composer's own drag floor.
const INPUT_DRAG_MIN_H = 93

// Pins the resize-notice contract: a downscaled image tile carries a word
// bar overlaid along its bottom edge, with a styled tooltip showing the
// dimensions — not a banner above the transcript, and not an in-flow pill
// that would make this tile taller than its neighbours. A long word
// ellipsizes; the full name lives in aria-label and the tooltip.

const defaultProps = {
  value: '',
  onChange: vi.fn(),
  onSend: vi.fn(),
}

const IMG = '/tmp/uploads/big-test-image.png'
const OTHER = '/tmp/uploads/untouched.png'
const badgeOf = () => screen.getByRole('button', { name: /^Resized to fit model limits/ })
const queryBadges = () => screen.queryAllByRole('button', { name: /^Resized to fit model limits/ })
const RESIZE = { name: 'big-test-image.png', fromW: 2400, fromH: 3200, toW: 1176, toH: 1568, fromBytes: 900000, toBytes: 300000 }

beforeEach(() => {
  vi.restoreAllMocks()
  // After restoreAllMocks: it would otherwise undo the layout stub.
  stubStripHeights()
  localStorage.clear()
})

describe('ChatInput attachment resize badge', () => {
  it('shows a resize badge on a downscaled image tile', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={[IMG]} resizedInfo={{ [IMG]: RESIZE }} />,
    )
    expect(badgeOf()).toHaveAttribute('aria-label', 'Resized to fit model limits: 2400×3200 to 1176×1568')
  })

  it('shows a word bar overlaid along the bottom of the 64px tile, truncating instead of growing it', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={[IMG]} resizedInfo={{ [IMG]: RESIZE }} />,
    )
    const badge = badgeOf()
    // A word a reader can understand, not a bare icon.
    expect(badge).toHaveTextContent(/^RESIZED$/)
    expect(badge).toHaveAttribute('type', 'button')
    // Overlaid on the tile's bottom edge, not an in-flow pill under it.
    expect(badge.className).toMatch(/\babsolute\b/)
    expect(badge.className).toMatch(/\binset-x-0\b/)
    expect(badge.className).toMatch(/\bbottom-0\b/)
    // Clear of the number badge (top-left) and the corner ✕ (top-right).
    expect(badge.className).not.toMatch(/\btop-/)
    // A long locale ellipsizes inside the 64px; aria-label and tooltip carry the full text.
    expect(badge.className).toMatch(/\btruncate\b/)
    expect(badge.className).toMatch(/\bcursor-default\b/)
    const tile = badge.parentElement as HTMLElement
    expect(tile.className).toMatch(/\brelative\b/)
    expect(tile.className).toMatch(/\bw-16\b/)
    expect(tile.className).toMatch(/\bh-16\b/)
    expect(tile).toContainElement(screen.getByAltText(IMG))
  })

  it('opens a tooltip with the dimensions on hover and closes on leave', () => {
    // Pointer open sits behind InstantTip's ~100ms hover-intent (a transit
    // paints nothing); keyboard focus stays synchronous — see the next test.
    vi.useFakeTimers()
    try {
      renderWithProviders(
        <ChatInput {...defaultProps} pendingFiles={[IMG]} resizedInfo={{ [IMG]: RESIZE }} />,
      )
      const badge = badgeOf()
      fireEvent.mouseEnter(badge)
      act(() => { vi.advanceTimersByTime(100) })
      const tip = screen.getByRole('tooltip')
      expect(tip).toHaveTextContent('Resized to fit model limits')
      expect(tip).toHaveTextContent('2400×3200 → 1176×1568')
      fireEvent.mouseLeave(badge)
      expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('opens the tooltip on keyboard focus too', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={[IMG]} resizedInfo={{ [IMG]: RESIZE }} />,
    )
    fireEvent.focus(badgeOf())
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
  })

  it('a touch tap opens the tooltip: the badge has no click action, so the bubble is how a phone reads it', () => {
    vi.useFakeTimers()
    try {
      renderWithProviders(
        <ChatInput {...defaultProps} pendingFiles={[IMG]} resizedInfo={{ [IMG]: RESIZE }} />,
      )
      const badge = badgeOf()
      fireEvent.pointerEnter(badge, { pointerType: 'touch' })
      fireEvent.pointerDown(badge, { pointerType: 'touch' })
      fireEvent.pointerUp(badge, { pointerType: 'touch' })
      fireEvent.mouseEnter(badge)
      act(() => { vi.advanceTimersByTime(100) })
      expect(screen.getByRole('tooltip')).toHaveTextContent('2400×3200 → 1176×1568')
    } finally {
      vi.useRealTimers()
    }
  })

  it('renders no badge for images that were not resized', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={[OTHER]} resizedInfo={{ [IMG]: RESIZE }} />,
    )
    expect(queryBadges()).toHaveLength(0)
  })

  it('badges only the resized chip when mixed with untouched files', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={[IMG, OTHER]} resizedInfo={{ [IMG]: RESIZE }} />,
    )
    expect(queryBadges()).toHaveLength(1)
  })

  it('renders no badge when resizedInfo is absent entirely', () => {
    renderWithProviders(<ChatInput {...defaultProps} pendingFiles={[IMG]} />)
    expect(queryBadges()).toHaveLength(0)
  })

  // Every image tile is a fixed 64×64 square, the same height as a file
  // card: object-cover crops instead of letterboxing — the full image is one
  // lightbox click away. bg-bg-hover backs transparent PNGs.
  it('renders the thumbnail as a fixed square tile with a crop fit', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={[IMG]} resizedInfo={{ [IMG]: RESIZE }} />,
    )
    const thumb = screen.getByAltText(IMG)
    expect(thumb.className).toMatch(/\bsize-full\b/)
    expect(thumb.className).toMatch(/\bobject-cover\b/)
    expect(thumb.className).toMatch(/\bbg-bg-hover\b/)
    const tile = thumb.closest('.h-16') as HTMLElement
    expect(tile.className).toMatch(/\bw-16\b/)
  })

  // A strip that grows (a widened caption under an image) must be followed by
  // the wrapper's height compensation: without this the extra row eats into the textarea.
  //
  // This used to assert two literal sums (174px, 194px) against two predicted
  // constants, which meant it agreed with the source by construction and could
  // not see the two drifting apart. The composer now MEASURES the strip, so the
  // assertion is that the floor tracks the measurement — including when the
  // strip changes height under a rerender.
  it('reserves whatever the strip measures, and follows it when it grows', () => {
    // A persisted manual height is what activates the minHeight compensation.
    localStorage.setItem('mc-input-height', '300')
    const outerOf = () => screen.getByLabelText('Message input').closest('.input-area') as HTMLElement
    const { rerender } = renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={[IMG]} />,
    )
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H}px`)

    // The strip renders taller. Re-stub the measurement to say
    // so, and the reserved floor must move with it rather than with a constant.
    act(() => {
      setStripHeight('preview-strip', PREVIEW_STRIP_H + 20)
    })
    rerender(<ChatInput {...defaultProps} pendingFiles={[IMG]} resizedInfo={{ [IMG]: RESIZE }} />)
    expect(outerOf().style.minHeight).toBe(`${INPUT_DRAG_MIN_H + PREVIEW_STRIP_H + 20}px`)
  })
})
