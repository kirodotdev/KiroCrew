/**
 * PR #45942: a composer file tile's name ellipsizes in the MIDDLE. The labels
 * `buildFileLabels` uses to tell two tiles apart differ at the end (a ` (2)`
 * counter on a repeated upload name, the extension), so an end ellipsis drew
 * them the same. The tail sits in a span that does not shrink; the test id
 * still carries the whole label as its text.
 */
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'

import { FileTile, MAX_TAIL, labelTailSplit } from '../components/chat-input/AttachmentTile'
import { FilePreviewStrip } from '../components/chat-input/FilePreviewStrip'

const UP = '/home/user/.kiro/crew/uploads'

function tile(label: string, name = label) {
  const { container } = render(<FileTile name={name} label={label} aria-label={label} title={label} />)
  const el = container.querySelector('[data-testid="attach-tile-label"]') as HTMLElement
  return { el, tail: el.querySelector('[data-attach-tile-label-tail]') as HTMLElement | null }
}

describe('FileTile keeps the end of its name visible', () => {
  it('a repeated upload name keeps its counter in a span that does not truncate', () => {
    const { el, tail } = tile('meeting-notes-final.txt (2)', 'meeting-notes-final.txt')
    expect(el.textContent).toBe('meeting-notes-final.txt (2)')
    expect(tail?.textContent).toBe(' (2)')
    expect(tail?.className).toContain('shrink-0')
    expect(tail?.className).not.toContain('truncate')
    const head = el.firstElementChild as HTMLElement
    expect(head.textContent).toBe('meeting-notes-final.txt')
    expect(head.className).toContain('truncate')
  })

  it.each(['季度路线报告.txt (2)', 'a.txt (2)'])('a short repeated label %s keeps its counter visible', label => {
    expect(labelTailSplit(label)).toEqual([label.slice(0, -4), ' (2)'])
    const { el, tail } = tile(label)
    expect(el.textContent).toBe(label)
    expect(tail?.textContent).toBe(' (2)')
    expect(tail?.className).toContain('shrink-0')
    expect(tail?.className).not.toContain('truncate')
  })

  it('a short wide-character label without a counter stays unsplit', () => {
    const label = '季度路线报告.txt'
    expect(labelTailSplit(label)).toBeNull()
    const { el, tail } = tile(label)
    expect(el.textContent).toBe(label)
    expect(tail).toBeNull()
    expect(el.children).toHaveLength(0)
  })

  it('a long file name keeps its extension and the characters before it', () => {
    const { el, tail } = tile('Q4-roadmap-review-final-v3.pdf')
    expect(el.textContent).toBe('Q4-roadmap-review-final-v3.pdf')
    expect(tail?.textContent).toBe('l-v3.pdf')
  })

  it('a widened same-basename label keeps the file name end visible', () => {
    const { el, tail } = tile('docs/quarterly-report.txt')
    expect(el.textContent).toBe('docs/quarterly-report.txt')
    expect(tail?.textContent).toBe('port.txt')
  })

  it('a folder label keeps its trailing slash visible', () => {
    const { el, tail } = tile('design-assets-archive/')
    expect(el.textContent).toBe('design-assets-archive/')
    expect(tail?.textContent).toBe('hive/')
  })

  it('a short label is one span, not split', () => {
    const { el, tail } = tile('server.py')
    expect(el.textContent).toBe('server.py')
    expect(tail).toBeNull()
    expect(el.children).toHaveLength(0)
    expect(el.className).toContain('truncate')
  })

  // The tail does not shrink, so a tail wider than the ~94px name column would
  // paint over the next tile. Whatever the label, it stays within MAX_TAIL.
  const CJK = '季度路线图评审会议纪要最终版本第三稿修订完成'.slice(0, 20)
  it.each([
    ['kiro-cli_1.2.3_linux_amd64', 'inux_amd64'],
    ['backup.2026-12-02-full', '12-02-full'],
    ['a-name-without-any-dot-at-all', '-all'],
    [`${CJK}.txt`, `${CJK.slice(-4)}.txt`],
    [CJK, CJK.slice(-4)],
    ['report-quarterly (123).txt', '123).txt'],
    ['quarterly-report-name (12)', ' (12)'],
    ['quarterly-report-name (123456789012)', '456789012)'],
    ['some-very-long-folder-name/', 'name/'],
    ['folder/some-very-long-last-segment/', 'ment/'],
    ['docs/kiro-cli_1.2.3_linux_amd64', 'inux_amd64'],
    ['file.averyveryverylongextension', 'gextension'],
    // The cut would land inside the last emoji's surrogate pair; it moves past it.
    ['long-file-name-🎉🎉a.txt', '🎉a.txt'],
  ])('%s keeps a tail of at most MAX_TAIL characters', (label, expected) => {
    const { el, tail } = tile(label)
    expect(el.textContent).toBe(label)
    expect(tail?.textContent).toBe(expected)
    expect(tail!.textContent!.length).toBeLessThanOrEqual(MAX_TAIL)
    expect(tail?.className).toContain('max-w-full')
    expect(labelTailSplit(label)?.join('')).toBe(label)
  })

  it('two staged uploads of one long name render different tails', () => {
    const a = `${UP}/${'a'.repeat(32)}_meeting-notes-final.txt`
    const b = `${UP}/${'b'.repeat(32)}_meeting-notes-final.txt`
    const { container } = render(<FilePreviewStrip files={[a, b]} />)
    const labels = [...container.querySelectorAll('[data-testid="attach-tile-label"]')]
    expect(labels.map(l => l.textContent)).toEqual(['meeting-notes-final.txt', 'meeting-notes-final.txt (2)'])
    const tails = labels.map(l => l.querySelector('[data-attach-tile-label-tail]')?.textContent)
    expect(tails).toEqual(['inal.txt', ' (2)'])
  })
})
