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

  it('is visible at rest and carries the house focus ring, like the remove ✕', () => {
    render(<FilePreviewStrip files={[IMG]} onAnnotate={() => {}} />)
    const cls = screen.getByRole('button', { name: 'Annotate' }).className.split(/\s+/)
    expect(cls).not.toContain('opacity-0')
    expect(cls).toContain('focus-ring-accent')
  })
})
