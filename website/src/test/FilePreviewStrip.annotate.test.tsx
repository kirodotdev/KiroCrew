/**
 * Annotate on a staged image: a person who pasted a screenshot can mark the
 * spot they mean (circle, arrow, a word) before sending, without leaving the
 * chat. Every staged IMAGE tile carries an "Annotate" control next to its
 * remove ✕, announced inside that file's group like the ✕ is; a file that is
 * not an image has nothing to draw on and gets none.
 *
 * The control appears only where the host passes `onAnnotate`. A surface that
 * does not (an app's embedded chat) keeps today's tiles exactly.
 */
import React from 'react'
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, screen, cleanup, fireEvent, within } from '@testing-library/react'
import { FilePreviewStrip } from '../components/chat-input/FilePreviewStrip'

afterEach(cleanup)

const IMG = '/home/alice/shots/screen.png'
const PDF = '/home/alice/docs/spec.pdf'

describe('FilePreviewStrip annotate control', () => {
  it('gives each staged image tile an Annotate button inside its own group', () => {
    render(<FilePreviewStrip files={[IMG]} onRemove={() => {}} onAnnotate={() => {}} />)
    const group = screen.getByRole('group', { name: IMG })
    expect(within(group).getByRole('button', { name: 'Annotate' })).toBeInTheDocument()
  })

  it('gives a non-image attachment no Annotate button', () => {
    render(<FilePreviewStrip files={[PDF]} onRemove={() => {}} onAnnotate={() => {}} />)
    expect(screen.queryByRole('button', { name: 'Annotate' })).toBeNull()
  })

  it('draws no Annotate button on a surface that does not offer annotation', () => {
    render(<FilePreviewStrip files={[IMG]} onRemove={() => {}} />)
    expect(screen.queryByRole('button', { name: 'Annotate' })).toBeNull()
  })

  it('hands the clicked tile\'s own path to the host', () => {
    const onAnnotate = vi.fn()
    const other = '/home/alice/shots/other.png'
    render(<FilePreviewStrip files={[IMG, other]} onAnnotate={onAnnotate} />)
    fireEvent.click(within(screen.getByRole('group', { name: other })).getByRole('button', { name: 'Annotate' }))
    expect(onAnnotate).toHaveBeenCalledTimes(1)
    expect(onAnnotate).toHaveBeenCalledWith(other)
  })

  // L8: on a downscaled image the pencil (20px, 6px past the tile's right
  // edge) sits over the last 14px of the "Resized" bar and hid its last
  // letter. The bar keeps its word clear of that corner (16px of right
  // padding) wherever the pencil is drawn; jsdom has no layout, so the
  // padding class is the observable.
  const RESIZE = { [IMG]: { fromW: 3000, fromH: 1875, toW: 1568, toH: 980 } }
  const resizedBar = () => screen.getByRole('button', { name: /^Resized to fit model limits/ })

  it('keeps the "Resized" word clear of the pencil on a downscaled image', () => {
    render(<FilePreviewStrip files={[IMG]} resizedInfo={RESIZE} onAnnotate={() => {}} />)
    expect(resizedBar().className.split(/\s+/)).toContain('pr-4')
  })

  it('leaves the "Resized" bar as it was on a surface without the pencil', () => {
    render(<FilePreviewStrip files={[IMG]} resizedInfo={RESIZE} />)
    const cls = resizedBar().className.split(/\s+/)
    expect(cls).toContain('px-1')
    expect(cls).not.toContain('pr-4')
  })

  it('is visible at rest and carries the house focus ring, like the remove ✕', () => {
    render(<FilePreviewStrip files={[IMG]} onAnnotate={() => {}} />)
    const cls = screen.getByRole('button', { name: 'Annotate' }).className.split(/\s+/)
    expect(cls).not.toContain('opacity-0')
    expect(cls).toContain('focus-ring-accent')
  })
})
