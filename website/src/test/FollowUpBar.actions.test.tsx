/**
 * Where the option-action group (today the note chip, `<!-- option-action:note=… -->`)
 * sits in the follow-up bar. Its click routes are in `FollowUpBar.notes.test.tsx`.
 *
 * The bar offers no close chip: the dashboard retired it, so no prop can draw one.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import FollowUpBar from '../components/FollowUpBar'

// jsdom polyfill: the scroll layout uses ResizeObserver for its edge fades.
if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const NOTE = 'Wait for the review'
const NOTES = [NOTE]
const resolved = () => Promise.resolve()

const noteChip = () => document.querySelector('[data-option-action="note"]') as HTMLElement

describe('FollowUpBar option-action group', () => {
  describe('rendering', () => {
    it('puts the multiline note on its own row, so two short options and the note never share one three-button row', () => {
      render(<FollowUpBar options={['Alpha', 'Beta']} picked={new Set()} onSelect={() => {}} notes={NOTES} onNote={resolved} />)
      const group = noteChip().parentElement!
      expect(group.className).toMatch(/\bbasis-full\b/)
      expect(group.className).not.toMatch(/\bborder-l\b/)
    })

    it('draws the scroll-layout divider only side by side, never when the note stacks under a narrow strip', () => {
      render(<FollowUpBar options={['Alpha', 'Beta']} picked={new Set()} onSelect={() => {}} notes={NOTES} onNote={resolved} layout="scroll" />)
      const group = noteChip().parentElement!
      expect(group.className).toMatch(/@\[32rem\]\/followup:border-l/)
      expect(group.className).not.toMatch(/(^|\s)border-l(\s|$)/)
      expect(group.className).not.toMatch(/\bbasis-full\b/)
    })

    it('pins the scroll-layout note outside the scrolling strip, so a long row can never scroll it out of view', () => {
      render(<FollowUpBar options={['Alpha', 'Beta']} picked={new Set()} onSelect={() => {}} notes={NOTES} onNote={resolved} layout="scroll" />)
      expect(screen.getByRole('button', { name: 'Alpha' }).closest('[data-tip-boundary]')).not.toBeNull()
      expect(noteChip().closest('[data-tip-boundary]')).toBeNull()
    })

    it('stacks the scroll-layout note under the strip below 32rem, so a long label cannot squeeze the options to zero width', () => {
      render(<FollowUpBar options={['Alpha', 'Beta']} picked={new Set()} onSelect={() => {}} notes={NOTES} onNote={resolved} layout="scroll" />)
      const row = document.querySelector('[data-followup-scroll-row]')!
      expect(row.className).toMatch(/(^|\s)flex-col(\s|$)/)
      expect(row.className).toMatch(/@\[32rem\]\/followup:flex-row/)
      expect(row.closest('.\\@container\\/followup')).not.toBeNull()
    })

    it('renders the note chip AFTER every content chip', () => {
      const { container } = render(<FollowUpBar options={['Alpha', 'Beta']} picked={new Set()} onSelect={() => {}} notes={NOTES} onNote={resolved} />)
      const labels = [...container.querySelectorAll('button')].map(b => b.textContent?.trim()).filter((t): t is string => !!t)
      expect(labels.findIndex(t => t.includes(NOTE))).toBeGreaterThan(labels.indexOf('Beta'))
    })

    it('renders a note-only row, with no content options at all', () => {
      render(<FollowUpBar options={[]} picked={new Set()} onSelect={() => {}} notes={NOTES} onNote={resolved} />)
      expect(noteChip()).toBeInTheDocument()
    })

    it('renders no option-action chip when no note is supplied, and never a close chip', () => {
      render(<FollowUpBar options={['Alpha']} picked={new Set()} onSelect={() => {}} />)
      expect(screen.getAllByRole('button')).toHaveLength(1)
      expect(document.querySelector('[data-option-action]')).toBeNull()
      expect(screen.queryByText(/Close session/)).toBeNull()
    })
  })
})
