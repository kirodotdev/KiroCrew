import { describe, it, expect, vi, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createRef } from 'react'
import { render, waitFor } from '@testing-library/react'
import { namedCeiling } from './namedCeiling'
import { renderWithProviders } from './helpers'

// What mermaid draws for `classDef mc-markdown …` / `class A mc-markdown`: the
// classDef name lands as a class on the node's SVG group.
vi.mock('mermaid', () => ({
  default: {
    initialize: vi.fn(),
    render: vi.fn().mockResolvedValue({
      svg: '<svg id="m"><g class="node default mc-markdown mc-md-chrome" id="A"><rect class="basic label-container"></rect></g><g class="node default" id="B"></g></svg>',
    }),
  },
}))

import { unified } from 'unified'
import remarkParse from 'remark-parse'
import { VFile } from 'vfile'
import type { Blockquote, Paragraph, Root as MdRoot } from 'mdast'
import { remarkGfmAlerts } from '../components/markdown/remarkGfmAlerts'
import mermaid from 'mermaid'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { ContentRenderer } from '../components/ContentRenderer'
import { ArtifactBodyNative } from '../components/ArtifactBody'

beforeEach(() => { vi.clearAllMocks() })

const MERMAID_DRAWN = namedCeiling('MERMAID_DRAWN', 5000)

/** The Markdown file preview: MarkdownPanel renders ContentRenderer with `themeScope`. */
function preview(content: string) {
  return render(
    <ContentRenderer
      isRichType={false}
      fileType="markdown"
      filePath="/workspace/project/notes.md"
      content={content}
      editing={false}
      lang="markdown"
      lineNums={false}
      wordWrap
      onChange={() => {}}
      onSave={() => {}}
      previewRef={{ current: null }}
      displayContent={content}
      isMarkdown
      themeScope
    />,
  ).container
}

/** A chat reply's text, as AssistantMessage draws it. */
function chatReply(content: string) {
  return render(<MarkdownRenderer content={content} messageTs="1" slotKey="s" textPreviews linkPreviews />).container
}

/** A markdown artifact (ArtifactBody → ContentRenderer, no theme scope). */
function artifact(content: string) {
  return render(
    <ArtifactBodyNative kind="markdown" content={content} editing={false} onChange={vi.fn()} previewRef={createRef<HTMLDivElement>()} />,
  ).container
}

const SURFACES = { preview, 'chat reply': chatReply, artifact } as const

const KINDS = [
  ['NOTE', 'note', 'Note'],
  ['TIP', 'tip', 'Tip'],
  ['IMPORTANT', 'important', 'Important'],
  ['WARNING', 'warning', 'Warning'],
  ['CAUTION', 'caution', 'Caution'],
] as const

describe.each(Object.entries(SURFACES))('GFM alert callouts in the %s', (_name, draw) => {
  it.each(KINDS)('renders > [!%s] as a callout with its classes', (marker, kind, title) => {
    const root = draw(`> [!${marker}]\n> Body *text*`)
    const callout = root.querySelector(`div.mc-callout.mc-callout-${kind}`)
    expect(callout).not.toBeNull()
    expect(callout!.getAttribute('role')).toBe('note')
    const head = callout!.firstElementChild!
    expect(head.tagName).toBe('P')
    expect(head.className).toBe('mc-callout-title')
    expect(head.textContent).toBe(title)
    const icon = head.querySelector('span.mc-callout-icon')
    expect(icon?.getAttribute('aria-hidden')).toBe('true')
    expect(icon?.querySelector('svg')).not.toBeNull()
    const body = callout!.querySelector(':scope > div.mc-callout-body')
    expect(body?.textContent?.trim()).toBe('Body text')
    expect(body?.querySelector('em')?.textContent).toBe('text')
    expect(root.querySelector('blockquote')).toBeNull()
    expect(root.textContent).not.toContain('[!')
  })

  it('keeps [!FOO] a plain blockquote', () => {
    const root = draw('> [!FOO]\n> Body')
    expect(root.querySelector('.mc-callout')).toBeNull()
    expect(root.querySelector('blockquote')?.textContent).toContain('[!FOO]')
  })

  it('keeps a quote whose marker line carries more text a plain blockquote', () => {
    const root = draw('> [!NOTE] not alone\n> Body')
    expect(root.querySelector('.mc-callout')).toBeNull()
    expect(root.querySelector('blockquote')?.textContent).toContain('[!NOTE] not alone')
  })

  it('keeps an escaped \\[!NOTE] a plain blockquote', () => {
    const root = draw('> \\[!NOTE]\n> Body')
    expect(root.querySelector('.mc-callout')).toBeNull()
    expect(root.querySelector('blockquote')?.textContent).toContain('[!NOTE]')
  })

  it('keeps a [\\!NOTE] with an escaped bang a plain blockquote', () => {
    const root = draw('> [\\!NOTE]\n> Body')
    expect(root.querySelector('.mc-callout')).toBeNull()
    expect(root.querySelector('blockquote')?.textContent).toContain('[!NOTE]')
  })

  it('keeps a quote whose marker is on its second line a plain blockquote', () => {
    const root = draw('>\n> [!NOTE]\n> Body')
    expect(root.querySelector('.mc-callout')).toBeNull()
    expect(root.querySelector('blockquote')).not.toBeNull()
  })

  it('keeps a marker line ending in a backslash a plain blockquote, and takes trailing spaces', () => {
    const root = draw('> [!NOTE]\\\n> Body')
    expect(root.querySelector('.mc-callout')).toBeNull()
    expect(root.querySelector('blockquote')?.textContent).toContain('[!NOTE]')
    expect(draw('> [!NOTE]  \n> Body').querySelector('.mc-callout-body')?.textContent?.trim()).toBe('Body')
  })

  it('keeps an authored callout title\'s language and direction', () => {
    const root = draw('<div class="mc-callout mc-callout-note"><p class="mc-callout-title" lang="ar" dir="rtl">ملاحظة</p></div>')
    const title = root.querySelector('p.mc-callout-title')
    expect(title?.getAttribute('lang')).toBe('ar')
    expect(title?.getAttribute('dir')).toBe('rtl')
  })

  it('renders a CRLF callout', () => {
    const root = draw('> [!WARNING]\r\n> Body')
    expect(root.querySelector('div.mc-callout.mc-callout-warning')).not.toBeNull()
    expect(root.querySelector('.mc-callout-body')?.textContent?.trim()).toBe('Body')
  })

  it('keeps an authored callout icon and survives an unknown kind', () => {
    const root = draw(
      '<div class="mc-callout mc-callout-constructor"><p class="mc-callout-title"><span class="mc-callout-icon">⚠</span>A</p></div>\n\n' +
      '<div class="mc-callout mc-callout-warning"><p class="mc-callout-title"><span class="mc-callout-icon">★</span>B</p></div>',
    )
    const icons = [...root.querySelectorAll('span.mc-callout-icon')]
    expect(icons.map(i => i.textContent)).toEqual(['⚠', '★'])
    expect(icons.some(i => i.querySelector('svg'))).toBe(false)
  })

  it('removes authored mc-markdown and mc-md-chrome and keeps the other classes', () => {
    const root = draw('<div class="mc-markdown mc-md-chrome kept" data-testid="authored">x</div>\n\n<span class="mc-md-chrome">y</span>')
    const authored = root.querySelector('[data-testid="authored"]')
    expect(authored?.className).toBe('kept')
    // The preview root is the renderer's own; nothing authored opens a scope.
    for (const el of root.querySelectorAll('.mc-markdown')) expect(el.hasAttribute('data-message-body')).toBe(true)
    expect([...root.querySelectorAll('.mc-md-chrome')].some(el => el.textContent === 'y')).toBe(false)
  })

  it('marks the footnote list', () => {
    const root = draw('A claim.[^1]\n\n[^1]: The source.')
    const section = root.querySelector('section[data-footnotes]')
    expect(section?.classList.contains('mc-md-footnotes')).toBe(true)
  })
})

describe('remarkGfmAlerts source positions', () => {
  function run(md: string) {
    const proc = unified().use(remarkParse).use(remarkGfmAlerts)
    const file = new VFile(md)
    return proc.runSync(proc.parse(file), file) as MdRoot
  }

  it('starts the body paragraph and its text at the body line, past the quote prefix', () => {
    const tree = run('> [!NOTE]\n> Next steps')
    const body = (tree.children[0] as Blockquote).children[1] as Blockquote
    const para = body.children[0] as Paragraph
    const text = para.children[0]
    expect(text.type === 'text' && text.value).toBe('Next steps')
    expect(para.position?.start).toEqual({ line: 2, column: 3, offset: 12 })
    expect(text.position?.start).toEqual({ line: 2, column: 3, offset: 12 })
    expect(para.position?.end).toEqual({ line: 2, column: 13, offset: 22 })
  })

  it('drops the stale start when the source is not available', () => {
    const tree = unified().use(remarkParse).use(remarkGfmAlerts).runSync(unified().use(remarkParse).parse('> [!NOTE]\n> Next')) as MdRoot
    const para = ((tree.children[0] as Blockquote).children[1] as Blockquote).children[0] as Paragraph
    expect(para.children[0].position).toBeUndefined()
    expect(para.position).toBeUndefined()
  })
})

describe('the mc-markdown theme root', () => {
  it('is on the preview root only, inside the mc-md-frame', () => {
    const root = preview('# Title\n\ntext')
    const scoped = root.querySelectorAll('.mc-markdown')
    expect(scoped).toHaveLength(1)
    expect(scoped[0].hasAttribute('data-message-body')).toBe(true)
    expect(scoped[0].parentElement?.className).toBe('mc-md-frame')
    expect(root.querySelector('.mc-md-frame .mc-md-frame')).toBeNull()
  })

  it('is not on a chat reply or an artifact', () => {
    for (const root of [chatReply('# Title\n\ntext'), artifact('# Title\n\ntext')]) {
      expect(root.querySelector('.mc-markdown')).toBeNull()
      expect(root.querySelector('.mc-md-frame')).toBeNull()
    }
  })
})

describe('mc-md-chrome on in-document product chrome', () => {
  it('marks a code block and a table copy row, not the table itself', () => {
    const root = preview('```js\nlet a = 1\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |')
    expect(root.querySelector('.code-block')?.classList.contains('mc-md-chrome')).toBe(true)
    const table = root.querySelector('table')!
    expect(table.closest('.mc-md-chrome')).toBeNull()
    expect(root.querySelector('[data-testid="table-copy-markdown"]')?.closest('.mc-md-chrome')).not.toBeNull()
  })

  const CRED_RECORD = { ordinal: 0, rule: 'aws_secret_access_key', label: 'aws_secret_access_key = ', source: { type: 'file', path: '~/.aws/credentials', section: 'default' }, view_command: 'aws configure get aws_secret_access_key --profile default', profile_command: null }
  const BLOCKED_URL = 'https://reports.example.org/?data=' + 'a'.repeat(220)
  const BLOCKED_RECORD = { url: BLOCKED_URL, domain: 'reports.example.org', rule: 'exfil_query_length', query_chars: 225, withheld: null }
  const CHAT_CHROME = [
    ['credential tag', <MarkdownRenderer content={'key: [REDACTED: credential]'} redactions={[CRED_RECORD]} slotKey="s" />, '[data-testid="credential-tag"]'],
    ['blocked-link chip', <MarkdownRenderer content={`[Report](${BLOCKED_URL})`} blockedLinks={[BLOCKED_RECORD]} slotKey="s" />, '[data-testid="blocked-link-chip"]'],
    ['run-it-yourself card', <MarkdownRenderer content={'```run-yourself\nmake build\n```'} runYourselfCards slotKey="s" />, '[data-testid="run-yourself-card"]'],
    ['widget frame', <MarkdownRenderer content={'<mcwidget title="Status">\n<div>live</div>\n</mcwidget>'} messageTs="1" slotKey="s" />, '[data-fills-bubble]'],
  ] as const

  it.each(CHAT_CHROME)('marks the %s root as chrome', (_name, ui, selector) => {
    const root = renderWithProviders(ui).container.querySelector(selector)
    expect(root).not.toBeNull()
    expect(root!.classList.contains('mc-md-chrome')).toBe(true)
  })

  it('leaves the callout, plain inline code and quotes to the document', () => {
    const root = preview('> [!TIP]\n> Use `npm test`.\n\n> a quote')
    expect(root.querySelector('.mc-callout')?.closest('.mc-md-chrome')).toBeNull()
    expect(root.querySelector('code')?.closest('.mc-md-chrome')).toBeNull()
    expect(root.querySelector('blockquote')?.closest('.mc-md-chrome')).toBeNull()
  })

  it('has a zero-specificity base rule, so a chrome root that is already absolute stays absolute', () => {
    const css = readFileSync(join(__dirname, '..', 'styles', 'markdown-hooks.css'), 'utf8')
    const rule = /([^{}]*)\{[^{}]*position:\s*relative;[^{}]*\}/.exec(css)
    expect(rule?.[1].trim().split('\n').pop()).toBe(':where(.mc-markdown) :where(.mc-md-chrome)')
  })
})

describe('a chat reply Mermaid diagram', () => {
  it('renders no node with a reserved scope class from classDef', async () => {
    const root = chatReply('```mermaid\ngraph TD\n  A-->B\n  classDef mc-markdown fill:#f00\n  class A mc-markdown\n```')
    await waitFor(() => expect(root.querySelector('svg g#A')).not.toBeNull(), MERMAID_DRAWN)
    expect(mermaid.render).toHaveBeenCalled()
    expect(root.querySelector('svg .mc-markdown')).toBeNull()
    expect(root.querySelector('svg .mc-md-chrome')).toBeNull()
    expect(root.querySelector('svg g#A')?.getAttribute('class')).toBe('node default')
    expect(root.querySelector('.mc-markdown')).toBeNull()
  })
})
