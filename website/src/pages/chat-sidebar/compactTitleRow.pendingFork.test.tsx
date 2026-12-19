/**
 * A title-only card's title line while a fork from the row is pending: the
 * action strip stays on at rest, so the line keeps its reserve before it and
 * the strip never covers the end of the title.
 */
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { CompactTitleRow } from './compactTitleMarks'

const line = (props: { pending?: boolean; forced?: string; actions?: boolean }) => {
  const { getByTestId } = render(
    <CompactTitleRow on actions={props.actions ?? true} forced={props.forced} pending={props.pending} marks={null}>
      <span data-session-title>title</span>
    </CompactTitleRow>,
  )
  return getByTestId('session-compact-marks').parentElement!.classList
}

describe('CompactTitleRow with a pending fork', () => {
  it('reserves the strip at rest, and only More options under 192px', () => {
    const cls = line({ pending: true })
    expect(cls.contains('pr-20')).toBe(true)
    expect(cls.contains('[@media(hover:hover)]:@max-[192px]/sessionrow:pr-7')).toBe(true)
    expect(cls.contains('group-hover:pr-20')).toBe(false)
  })

  it('reserves only on hover or focus when no fork is pending', () => {
    const cls = line({ pending: false })
    expect(cls.contains('pr-20')).toBe(false)
    expect(cls.contains('group-hover:pr-20')).toBe(true)
  })

  it('keeps a guide step reserve as it was', () => {
    const cls = line({ pending: true, forced: 'sessions.row-close' })
    expect(cls.contains('pr-20')).toBe(true)
    expect(cls.contains('[@media(hover:hover)]:@max-[192px]/sessionrow:pr-14')).toBe(true)
    expect(cls.contains('[@media(hover:hover)]:@max-[192px]/sessionrow:pr-7')).toBe(false)
  })

  it('reserves nothing where the row draws no strip', () => {
    const cls = line({ pending: true, actions: false })
    expect(cls.contains('pr-20')).toBe(false)
  })
})
