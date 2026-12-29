/**
 * An upload in flight is drawn in the shape the file takes once it lands, so
 * finishing swaps the tile's content and not its size: an image (IMG_EXT or a
 * HEIC/HEIF upload converted to JPEG) is a 64×64 square, anything else the 168px card.
 * A stalled upload shows a still warning glyph, never a spinner.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, within } from '@testing-library/react'
import { UploadingStrip } from '../components/chat-input/UploadingStrip'
import {
  __resetComposerSendHoldsForTests,
  registerComposerUpload,
  reportComposerUploadProgress,
  UPLOAD_STALL_MS,
} from '../utils/composerSendHolds'

const SLOT = 'slot-shape'

function start(name: string) {
  const controller = new AbortController()
  act(() => {
    registerComposerUpload(SLOT, controller, name)
    reportComposerUploadProgress(controller, 10, 100)
  })
  return controller
}

function chip(name: string) {
  return screen.getAllByTestId('composer-upload-chip').find(el => el.getAttribute('aria-label') === name)!
}

describe('UploadingStrip tile shape', () => {
  beforeEach(() => { __resetComposerSendHoldsForTests(); vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers(); __resetComposerSendHoldsForTests() })

  it('draws an image upload as the 64×64 square and a file upload as the 168px card', () => {
    render(<UploadingStrip slot={SLOT} focusAfterLast={() => {}} />)
    start('shot.PNG')
    start('report.pdf')
    const img = chip('shot.PNG')
    expect(img.className).toMatch(/\bw-16\b/)
    expect(img.className).toMatch(/\bh-16\b/)
    expect(img.className).not.toMatch(/w-\[168px\]/)
    expect(img.getAttribute('role')).toBe('group')
    expect(img.getAttribute('title')).toBe('shot.PNG')
    expect(within(img).getByTestId('composer-upload-progress').textContent).toMatch(/10/)
    expect(within(img).getByRole('button', { name: /shot\.PNG/ })).toBeTruthy()
    // No text in the square is smaller than the 10px floor.
    const sizes = [...img.outerHTML.matchAll(/text-\[(\d+(?:\.\d+)?)px\]/g)].map(m => Number(m[1]))
    expect(sizes.length).toBeGreaterThan(0)
    expect(sizes.every(px => px >= 10)).toBe(true)
    const file = chip('report.pdf')
    expect(file.className).toMatch(/w-\[168px\]/)
    expect(file.className).not.toMatch(/\bw-16\b/)
  })

  it.each(['IMG_2041.png', 'screenshot-final.png'])('shows %s inside its image upload square', name => {
    render(<UploadingStrip slot={SLOT} focusAfterLast={() => {}} />)
    start(name)
    const img = chip(name)
    expect(img.textContent).toContain(name)
    expect(img.className).toMatch(/\bw-16\b/)
    expect(img.className).toMatch(/\bh-16\b/)
    const label = within(img).getByTestId('attach-tile-label')
    expect(label.textContent).toBe(name)
    expect(label.className).toMatch(/truncate|flex/)
    if (name === 'screenshot-final.png') {
      expect(label.querySelector('[data-attach-tile-label-tail]')?.textContent).toBe('inal.png')
    }
    expect(label.contains(within(img).getByTestId('composer-upload-progress'))).toBe(false)
    act(() => { vi.advanceTimersByTime(UPLOAD_STALL_MS) })
    expect(label.textContent).toBe(name)
    expect(within(img).getByRole('status').textContent).not.toBe('')
    const sizes = [...img.outerHTML.matchAll(/text-\[(\d+(?:\.\d+)?)px\]/g)].map(m => Number(m[1]))
    expect(sizes.length).toBeGreaterThan(0)
    expect(sizes.every(px => px >= 10)).toBe(true)
  })

  it.each(['photo.heic', 'IMG_1.HEIF'])('draws %s as the 64×64 image it becomes after conversion', name => {
    render(<UploadingStrip slot={SLOT} focusAfterLast={() => {}} />)
    start(name)
    const img = chip(name)
    expect(img.className).toMatch(/\bw-16\b/)
    expect(img.className).toMatch(/\bh-16\b/)
    expect(img.className).not.toMatch(/w-\[168px\]/)
    expect(img.querySelector('svg')?.getAttribute('width')).toBe('14')
  })

  it('shows no spinner on a stalled upload, in either shape', () => {
    render(<UploadingStrip slot={SLOT} focusAfterLast={() => {}} />)
    start('shot.png')
    start('report.pdf')
    expect(chip('shot.png').querySelector('.animate-spin')).not.toBeNull()
    expect(chip('report.pdf').querySelector('.animate-spin')).not.toBeNull()
    act(() => { vi.advanceTimersByTime(UPLOAD_STALL_MS) })
    for (const name of ['shot.png', 'report.pdf']) {
      const el = chip(name)
      expect(el.querySelector('.animate-spin')).toBeNull()
      expect(el.querySelector('svg.text-warn-text')).not.toBeNull()
      expect(within(el).getByRole('status').textContent).not.toBe('')
    }
  })
})
