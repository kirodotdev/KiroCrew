import { describe, it, expect, vi, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createRef } from 'react'
import { render, waitFor } from '@testing-library/react'
import { namedCeiling } from './namedCeiling'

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

describe.each(Object.entries(SURFACES))('Markdown hooks in the %s', (_name, draw) => {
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

  it('leaves plain inline code and quotes to the document', () => {
    const root = preview('Use `npm test`.\n\n> a quote')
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
