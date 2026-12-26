import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, act } from '@testing-library/react'

// Count parses: every react-markdown parse attaches the remark chain once, and
// `remarkLatexDelimiters` is in every chain the renderer builds.
const parses = vi.hoisted(() => ({ n: 0 }))
vi.mock('../utils/remarkLatexDelimiters', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../utils/remarkLatexDelimiters')>()
  return {
    ...mod,
    remarkLatexDelimiters(this: unknown, ...args: Parameters<typeof mod.remarkLatexDelimiters>) {
      parses.n++
      return mod.remarkLatexDelimiters.apply(this, args)
    },
  }
})

import MarkdownRenderer from '../components/MarkdownRenderer'
import { i18next, STRINGS_ADDED_EVENT } from '../i18n'
import { setConfigAutolinkRules, setConfigScanBudgetForTest } from '../utils/autolinkRules'

const TABLE = '| a | b |\n|---|---|\n| `x` | 1 |\n| `y` | 2 |'
const CRED = '[REDACTED: credential]'
const cred = () => ({
  ordinal: 0,
  rule: 'aws_secret_access_key',
  label: 'aws_secret_access_key = ',
  source: { type: 'file', path: '~/.aws/credentials', section: 'default' },
  view_command: 'aws configure get aws_secret_access_key --profile default',
  profile_command: null,
})
// React's generated ids differ per mount; everything else must match.
const html = (el: Element) => el.innerHTML.replace(/:r[0-9a-z]+:/g, ':id:')

beforeEach(() => { parses.n = 0 })

describe('parsed markdown is shared across mounts', () => {
  it('parses a block once when its row mounts again', () => {
    const first = render(<MarkdownRenderer content={TABLE} />)
    const before = html(first.container)
    expect(parses.n).toBe(1)
    first.unmount()
    const again = render(<MarkdownRenderer content={TABLE} />)
    expect(parses.n).toBe(1)
    expect(html(again.container)).toBe(before)
  })

  it('renders the same text in two rows at once from one parse', () => {
    const { container } = render(<><MarkdownRenderer content={TABLE} /><MarkdownRenderer content={TABLE} /></>)
    expect(parses.n).toBe(1)
    expect(container.querySelectorAll('table').length).toBe(2)
  })

  it('parses again when the text changes (an edited or growing message)', () => {
    const { rerender, container } = render(<MarkdownRenderer content="one" />)
    rerender(<MarkdownRenderer content="one two" />)
    expect(parses.n).toBe(2)
    expect(container.textContent).toContain('one two')
  })

  it('keeps plugin switches apart: soft breaks parse on their own', () => {
    const plain = render(<MarkdownRenderer content={'a\nb'} />)
    const breaks = render(<MarkdownRenderer content={'a\nb'} softBreaks />)
    expect(parses.n).toBe(2)
    expect(plain.container.querySelector('br')).toBeNull()
    expect(breaks.container.querySelector('br')).not.toBeNull()
  })

  it('never serves a block with redaction records from the cache, in either order', () => {
    const content = `key: ${CRED}`
    const plain = render(<MarkdownRenderer content={content} />)
    const tag = (el: Element) => el.querySelector('[data-testid="credential-tag"]')
    expect(tag(plain.container)).toBeNull()
    const tagged = render(<MarkdownRenderer content={content} redactions={[cred()]} slotKey="s1" />)
    expect(tag(tagged.container)).not.toBeNull()
    tagged.unmount()
    const taggedAgain = render(<MarkdownRenderer content={content} redactions={[cred()]} slotKey="s1" />)
    expect(tag(taggedAgain.container)).not.toBeNull()
    // Each block with records parsed on its own; only the plain one is shared.
    expect(parses.n).toBe(3)
    plain.unmount()
    const plainAgain = render(<MarkdownRenderer content={content} />)
    expect(tag(plainAgain.container)).toBeNull()
    expect(parses.n).toBe(3)
  })

  it('does not share the streaming tail', () => {
    render(<MarkdownRenderer content="still typing" streaming />).unmount()
    render(<MarkdownRenderer content="still typing" streaming />)
    expect(parses.n).toBe(2)
  })

  it('does not share a source-position document (the file panel)', () => {
    render(<MarkdownRenderer content={TABLE} sourcePos />).unmount()
    render(<MarkdownRenderer content={TABLE} sourcePos />)
    expect(parses.n).toBe(2)
  })

  it('links with the current operator link rules when a row mounts again', () => {
    const content = 'see PROJ-42'
    render(<MarkdownRenderer content={content} />).unmount()
    setConfigAutolinkRules([{ pattern: 'PROJ-\\d+', url: 'https://tracker.example/{match}' }])
    const again = render(<MarkdownRenderer content={content} />)
    expect(parses.n).toBe(2)
    expect(again.container.querySelector('a[href="https://tracker.example/PROJ-42"]')).not.toBeNull()
  })

  it('does not keep a parse that ran out of the link rules scan budget', () => {
    setConfigScanBudgetForTest(0)
    render(<MarkdownRenderer content={TABLE} />).unmount()
    render(<MarkdownRenderer content={TABLE} />)
    expect(parses.n).toBe(2)
  })

  it('does not keep math parsed before KaTeX loaded', () => {
    render(<MarkdownRenderer content={'$$x^2$$'} />).unmount()
    render(<MarkdownRenderer content={'$$x^2$$'} />)
    expect(parses.n).toBe(2)
  })

  it('parses again after the UI strings change', () => {
    render(<MarkdownRenderer content={TABLE} />).unmount()
    act(() => { i18next.emit(STRINGS_ADDED_EVENT) })
    render(<MarkdownRenderer content={TABLE} />)
    expect(parses.n).toBe(2)
  })

  it('holds at most 256 blocks, dropping the oldest first', () => {
    for (let i = 0; i < 300; i++) render(<MarkdownRenderer content={`block ${i}`} />).unmount()
    expect(parses.n).toBe(300)
    render(<MarkdownRenderer content="block 299" />).unmount()
    render(<MarkdownRenderer content="block 44" />).unmount()
    expect(parses.n).toBe(300)
    render(<MarkdownRenderer content="block 43" />)
    expect(parses.n).toBe(301)
  })
})
