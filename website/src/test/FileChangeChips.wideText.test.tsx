import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import FileChangeChips, { type FileChangeEntry } from '../components/FileChangeChips'
import enManual from '../i18n/locales/en.manual.json'

/* The file's UTF-16 or UTF-32 text holds something the gateway masks, and its
 * diff could not be stored without it, so the gateway keeps the path with no
 * diff and `omitted_reason: 'wide_text'` (`file_change_wide.py`). The card must
 * say that: not the turn-budget sentence (the turn was not too large), not a
 * failed write, and not "no changes". */

const WIDE_TEMPLATE = enManual.components.fileChangeChips.diff_unavailable_wide_text
const wideSentence = (files: string) => WIDE_TEMPLATE.replace('{{files}}', files)
const WIDE_SENTENCE = wideSentence('a.txt')
const TURN_BUDGET_SENTENCE = "This turn's changes were too large to keep every file's diff (over 400,000 characters total)."

const wide = (path: string): FileChangeEntry => ({
  path, before: '', after: '', truncated: true, content_omitted: true, omitted_reason: 'wide_text',
})
const budgetDemoted = (path: string): FileChangeEntry => ({
  path, before: '', after: '', truncated: true, content_omitted: true, turn_budget_chars: 400_000,
})

describe('FileChangeChips: wide text whose diff could not be masked', () => {
  it('says why the diff is hidden, and nothing else', () => {
    const { container } = render(<FileChangeChips fileChanges={[wide('/repo/a.txt')]} />)
    expect(container.querySelector('[data-fcc-turn-notice]')).toHaveTextContent(WIDE_SENTENCE)
    expect(screen.getByText('File only')).toHaveAttribute('title', WIDE_SENTENCE)
    expect(screen.queryByText(/too large/)).not.toBeInTheDocument()
    expect(screen.queryByText('No changes')).not.toBeInTheDocument()
  })

  it('is a plain notice, not an error: nothing failed and nothing can be retried', () => {
    const { container } = render(<FileChangeChips fileChanges={[wide('/repo/a.txt')]} />)
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(container.querySelector('[data-fcc-unverified-write]')).toBeNull()
  })

  it('states the wide text and the turn budget as two reasons, each once, and names the wide files, in both styles', () => {
    const changes = [wide('/repo/a.txt'), wide('/repo/b.txt'), budgetDemoted('/repo/c.py')]
    for (const style of ['expanded', 'minimal'] as const) {
      const { container, unmount } = render(<FileChangeChips fileChanges={changes} style={style} />)
      const notices = [...container.querySelectorAll('[data-fcc-turn-notice]')]
      expect(notices).toHaveLength(2)
      // One sentence names every file it is about; each row's tag names its own.
      expect(notices[0]).toHaveTextContent(wideSentence('a.txt, b.txt'))
      expect(notices[1]).toHaveTextContent(TURN_BUDGET_SENTENCE)
      if (style === 'expanded') {
        const tags = [...container.querySelectorAll('[title^="Diff hidden for"]')].map(el => el.getAttribute('title'))
        expect(tags).toEqual([wideSentence('a.txt'), wideSentence('b.txt')])
      }
      unmount()
    }
  })

  it('keeps its own sentence beside an older turn\'s', () => {
    // transcript_merge rewrites only entries that still hold a copy, so an aged
    // turn can carry both reasons.
    const aged: FileChangeEntry = { path: '/repo/b.py', before: '', after: '', truncated: true, content_omitted: true, omitted_reason: 'older_turn' }
    const { container } = render(<FileChangeChips fileChanges={[wide('/repo/a.txt'), aged]} />)
    const notices = [...container.querySelectorAll('[data-fcc-turn-notice]')]
    expect(notices).toHaveLength(2)
    expect(notices[0]).toHaveTextContent(WIDE_SENTENCE)
    expect(notices[1]).toHaveTextContent(enManual.components.fileChangeChips.diff_unavailable_older_turn)
  })

  it('offers the file itself when it can be opened', () => {
    const { container } = render(
      <FileChangeChips fileChanges={[wide('/repo/a.txt')]} onFileOpen={() => {}} />,
    )
    expect(container.querySelector('[data-fcc-turn-notice]')).toHaveTextContent('Click a file name to open it.')
  })

  it('says the diff is hidden and why, in plain words, and claims no more', () => {
    expect(WIDE_SENTENCE).toMatch(/^Diff hidden for a\.txt: /)
    expect(WIDE_SENTENCE).toMatch(/something that must be masked, such as a key or token/)
    expect(WIDE_SENTENCE).not.toMatch(/UTF-|unchanged|no change/i)
  })
})
