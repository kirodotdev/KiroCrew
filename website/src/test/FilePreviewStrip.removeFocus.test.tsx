/**
 * The image tile's remove button is the same corner ✕ every attachment tile
 * carries, and it is visible at rest: a keyboard or touch user must never tab
 * or tap onto an invisible control -- the one the "Remove it and try again"
 * refusal copy points at.
 *
 * jsdom does not compute Tailwind's opacity, so this pins the class contract:
 * no hide-at-rest class, and the house `focus-ring-accent` cue.
 */
import React from 'react'
import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { FilePreviewStrip } from '../components/chat-input/FilePreviewStrip'

afterEach(cleanup)

const IMG = '/home/alice/shots/screen.png'

function removeButton(): HTMLElement {
  render(<FilePreviewStrip files={[IMG]} onRemove={() => {}} />)
  return screen.getByRole('button', { name: 'Remove' })
}

describe('FilePreviewStrip image tile remove button', () => {
  it('sits inside the group/preview chip the focus-within rule keys on', () => {
    const btn = removeButton()
    expect(btn.closest('.group\\/preview')).not.toBeNull()
  })

  it('is visible at rest, with no hover-only reveal', () => {
    const cls = removeButton().className.split(/\s+/)
    expect(cls).not.toContain('opacity-0')
    expect(cls.some(c => c.includes('hover/preview:opacity'))).toBe(false)
  })

  it('carries the house focus ring', () => {
    const cls = removeButton().className.split(/\s+/)
    expect(cls).toContain('focus-ring-accent')
  })
})
