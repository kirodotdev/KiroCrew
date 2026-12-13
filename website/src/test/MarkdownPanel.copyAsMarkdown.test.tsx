/**
 * Copy as Markdown on a selection in the file viewer's Markdown preview: the
 * clipboard gets the source lines the selection covers, syntax included, while
 * the toolbar's Copy keeps copying the rendered text.
 *
 * happy-dom's `Selection.toString()` returns the range's own text, so the panel
 * test stubs the string a browser returns for the same selection. `Highlight`
 * and `CSS.highlights` are stubbed BEFORE the panel is imported, because it
 * captures both into module-level constants at load time.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { forwardRef, useImperativeHandle } from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { PierreEditorHandle } from '../pierre'
import { installHighlightApiStub } from './highlightApiStub'

installHighlightApiStub()

const copied = vi.hoisted(() => ({ texts: [] as string[] }))

vi.mock('../utils/clipboard', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  copyToClipboard: async (text: string) => { copied.texts.push(text); return true },
}))

vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreEditor: forwardRef<PierreEditorHandle, { file: { contents: string } }>(
    function PierreEditorStub({ file }, ref) {
      useImperativeHandle(ref, () => ({ jumpToLine: () => {}, focus: () => {} }), [])
      return <div data-testid="pierre-editor" data-value={file.contents} />
    },
  ),
  PierreCode: ({ file }: { file: { contents: string } }) => <div data-testid="pierre-code" data-value={file.contents} />,
  PierreFilePair: () => <div data-testid="pierre-diff" />,
}))

vi.mock('../api/client', () => ({
  api: {
    artifacts: vi.fn(),
    artifact: vi.fn(),
    createArtifact: vi.fn(),
    updateArtifact: vi.fn(),
    setArtifactPinned: vi.fn(),
    revealPath: vi.fn(),
    fileDiff: vi.fn(),
  },
}))

const { api } = await import('../api/client')
const { default: MarkdownPanel } = await import('../components/MarkdownPanel')
const { selectedMarkdownSource, selectionIn } = await import('../components/markdownPanelSourcePos')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const wrapper = ({ children }: { children: React.ReactNode }) => (
  <MemoryRouter>
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  </MemoryRouter>
)

beforeEach(() => {
  vi.clearAllMocks()
  copied.texts.length = 0
  qc.clear()
  localStorage.clear()
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    status: 200,
    headers: { get: () => null },
    json: async () => ({ enabled: false, supported_formats: [] }),
    text: async () => '',
  })))
  vi.mocked(api.artifacts).mockResolvedValue({ artifacts: [] } as never)
  vi.mocked(api.artifact).mockResolvedValue({ live_dirty: false, pinned: false } as never)
  vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'clean' } as never)
})

afterEach(() => {
  window.getSelection()?.removeAllRanges()
  vi.restoreAllMocks()
})

const DOC = [
  '# Notes',
  '',
  '## Setup steps',
  '',
  '- install the tool',
  '- run **it** once',
  '',
  'See [the guide](https://example.com/guide) for more.',
  '',
  '```sh',
  'make build',
  '```',
  '',
  'Last paragraph.',
  '',
  '~~~py',
  'x = 1',
  '~~~',
  '',
  'Before the empty fence.',
  '',
  '```js',
  '',
  '```',
  '',
].join('\n')
const LINES = DOC.split('\n')

/** The text node under `el` that holds exactly `text`. */
function textNode(el: HTMLElement, text: string): Text {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT)
  for (let node = walker.nextNode(); node; node = walker.nextNode()) if (node.textContent === text) return node as Text
  throw new Error(`no text node holds "${text}"`)
}

/** Mount the panel with a comment box, select `start[startOffset]`..`end[endOffset]` and let the toolbar open. */
async function selectInPanel(pick: () => [Text, number, Text, number], browserText: string) {
  render(
    <MarkdownPanel embedded filePath="/tmp/notes.md" content={DOC} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
      onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    { wrapper },
  )
  // The outline rail lists the headings too, so the heading is found by its role.
  await screen.findByRole('heading', { name: 'Setup steps' })
  const [start, startOffset, end, endOffset] = pick()
  const range = document.createRange()
  range.setStart(start, startOffset)
  range.setEnd(end, endOffset)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  vi.spyOn(sel, 'toString').mockReturnValue(browserText)
  fireEvent.mouseUp(document)
  return screen.findByTestId('selection-composer')
}

describe('MarkdownPanel — Copy as Markdown', () => {
  it('copies the selected heading, list and link as their source lines; Copy still copies the rendered text', async () => {
    const rendered = 'Setup steps\ninstall the tool\nrun it once\nSee the guide'
    const box = await selectInPanel(() => {
      const link = textNode(screen.getByText('the guide'), 'the guide')
      return [textNode(screen.getByRole('heading', { name: 'Setup steps' }), 'Setup steps'), 0, link, link.length]
    }, rendered)
    // Copy keeps its place beside the close button; the new action has a row of its own.
    const group = within(box).getByRole('group', { name: 'More actions for the selection' })
    expect(within(group).getAllByRole('button').map(b => b.getAttribute('aria-label'))).toEqual(['Copy', 'Close'])

    fireEvent.click(within(box).getByRole('button', { name: 'Copy as Markdown' }))
    await waitFor(() => expect(copied.texts).toHaveLength(1))
    expect(copied.texts[0]).toBe(LINES.slice(2, 8).join('\n'))

    fireEvent.click(within(group).getByRole('button', { name: 'Copy' }))
    await waitFor(() => expect(copied.texts).toHaveLength(2))
    expect(copied.texts[1]).toBe(rendered)
  })

  it('copies a code block the selection runs into with its fences', async () => {
    const box = await selectInPanel(() => {
      const see = textNode(screen.getByText('the guide').closest('p')!, 'See ')
      const label = textNode(screen.getByText('sh'), 'sh')
      return [see, 0, label, 1]
    }, 'See the guide for more.\ns')
    fireEvent.click(within(box).getByRole('button', { name: 'Copy as Markdown' }))
    await waitFor(() => expect(copied.texts).toHaveLength(1))
    expect(copied.texts[0]).toBe(LINES.slice(7, 12).join('\n'))
  })

  it('copies a tilde fence the selection runs into with its fences', async () => {
    const box = await selectInPanel(() => {
      const last = textNode(screen.getByText('Last paragraph.'), 'Last paragraph.')
      const label = textNode(screen.getByText('py'), 'py')
      return [last, 0, label, 1]
    }, 'Last paragraph.\np')
    fireEvent.click(within(box).getByRole('button', { name: 'Copy as Markdown' }))
    await waitFor(() => expect(copied.texts).toHaveLength(1))
    expect(copied.texts[0]).toBe(LINES.slice(13, 18).join('\n'))
  })

  it('copies a fence holding one empty line with its closing fence', async () => {
    const box = await selectInPanel(() => {
      const before = textNode(screen.getByText('Before the empty fence.'), 'Before the empty fence.')
      const label = textNode(screen.getByText('js'), 'js')
      return [before, 0, label, 1]
    }, 'Before the empty fence.\nj')
    fireEvent.click(within(box).getByRole('button', { name: 'Copy as Markdown' }))
    await waitFor(() => expect(copied.texts).toHaveLength(1))
    expect(copied.texts[0]).toBe(LINES.slice(19, 24).join('\n'))
  })
})

describe('selectedMarkdownSource', () => {
  /** `[tag, attrs, ...children]`, a child being text or another spec; `sp` is `data-sourcepos`. */
  type Spec = [string, Record<string, string>, ...(string | Spec)[]]
  function mk([tag, attrs, ...children]: Spec): HTMLElement {
    const el = document.createElement(tag)
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k === 'sp' ? 'data-sourcepos' : k, v)
    for (const child of children) el.appendChild(typeof child === 'string' ? document.createTextNode(child) : mk(child))
    return el
  }

  it('takes in only the code block the selection reaches, never the one beside it', () => {
    const content = 'Intro.\n\n```py\nx = 1\n```\n\n```json\n{}\n```\n\nOutro.'
    const root = mk(['div', {},
      ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-1:7' }, 'Intro.']],
      ['div', { class: 'code-block', 'data-source-lines': '3-5' }, ['pre', {}, 'x = 1']],
      ['div', { class: 'code-block', 'data-source-lines': '7-9' }, ['pre', {}, '{}']],
      ['div', { 'data-block-start': '11' }, ['p', { sp: '1:1-1:7' }, 'Outro.']],
    ])
    document.body.appendChild(root)
    try {
      const [first, second] = [...root.querySelectorAll('pre')]
      const range = document.createRange()
      range.setStart(root.querySelector('p')!.firstChild!, 2)
      range.setEnd(first.firstChild!, 3)
      expect(selectedMarkdownSource(root, content, range)).toBe('Intro.\n\n```py\nx = 1\n```')
      // An end that only touches the next block (where a triple-click stops) leaves that block out.
      range.setEnd(second.parentElement!, 0)
      expect(selectedMarkdownSource(root, content, range)).toBe('Intro.\n\n```py\nx = 1\n```')
    } finally {
      root.remove()
    }
  })

  it('places every end by the line breaks to its nearest known line, never dropping a selected line', () => {
    const select = (start: Node, from: number, end: Node, to: number) => {
      const range = document.createRange()
      range.setStart(start, from)
      range.setEnd(end, to)
      return range
    }
    // `&mdash;` renders as a character its source does not hold, so nothing selected after it aligns with the source.
    const paragraph = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-2:13' }, 'First — line.\nSecond line.']]])
    // Matched char by char, an end would land on a later line holding its character: the second `—`, a later `<`.
    const dashes = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-2:15' }, 'First — line.\nSecond — line.']]])
    const angles = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-3:4' }, 'x < y\na < b y\na z']]])
    const oneLine = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-1:12' }, 'A © B.']]])
    // An untagged tilde fence carries its own `data-sourcepos` and labels its header `Code`, which its source does not hold either.
    const fenced = mk(['div', {},
      ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-1:7' }, 'Intro.']],
      ['div', { class: 'code-block', sp: '3:1-5:4' }, ['span', {}, 'Code'], ['pre', {}, 'x = 1']],
    ])
    // A code span wrapped across lines renders its line ending as a space, so nothing after it aligns
    // either; `rehypeSourcepos` stamps the span itself, and `unstamped` is a renderer that does not.
    const wrapped = (code: Record<string, string>) => mk(['div', {}, ['div', { 'data-block-start': '1' },
      ['p', { sp: '1:1-3:11' }, 'Then ', ['code', code, 'POST /api/x'], ' runs.\nLast line.']]])
    const stamped = wrapped({ sp: '1:6-2:8' })
    const unstamped = wrapped({})
    // A nested list in a tight item renders line breaks inside and after it that its source does not hold.
    const item = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['ul', { sp: '1:1-3:8' }, '\n',
      ['li', { sp: '1:1-3:8' }, 'One — two\nthree', '\n', ['ul', { sp: '3:3-3:8' }, '\n', ['li', { sp: '3:3-3:8' }, 'sub'], '\n'], '\n'], '\n']]])
    document.body.append(paragraph, dashes, angles, oneLine, fenced, stamped, unstamped, item)
    try {
      const text = paragraph.querySelector('p')!.firstChild as Text
      const content = 'First &mdash; line.\nSecond line.'
      expect(selectedMarkdownSource(paragraph, content, select(text, 0, text, 'First — line.'.length))).toBe('First &mdash; line.')
      expect(selectedMarkdownSource(paragraph, content, select(text, 'First — line.\n'.length, text, text.length))).toBe('Second line.')
      expect(selectedMarkdownSource(paragraph, content, select(text, 0, text, text.length))).toBe(content)
      const dash = dashes.querySelector('p')!.firstChild as Text
      expect(selectedMarkdownSource(dashes, 'First &mdash; line.\nSecond — line.', select(dash, 0, dash, 'First — line.'.length))).toBe('First &mdash; line.')
      const angle = angles.querySelector('p')!.firstChild as Text
      expect(selectedMarkdownSource(angles, 'x &lt; y\na < b y\na z', select(angle, 'x < y\n'.length, angle, angle.length))).toBe('a < b y\na z')
      const short = oneLine.querySelector('p')!.firstChild as Text
      expect(selectedMarkdownSource(oneLine, 'A &copy; B.', select(short, 0, short, short.length))).toBe('A &copy; B.')
      // An end in a code block's header is placed by the block's own lines, fences included.
      const intro = fenced.querySelector('p')!.firstChild!
      const label = fenced.querySelector('span')!.firstChild!
      expect(selectedMarkdownSource(fenced, 'Intro.\n\n~~~\nx = 1\n~~~', select(intro, 0, label, 1))).toBe('Intro.\n\n~~~\nx = 1\n~~~')
      // The last end is counted back from the paragraph's end; `Last line.`'s first end from the code span's own last line.
      const source = 'Then `POST\n/api/x` runs.\nLast line.'
      const head = stamped.querySelector('p')!.firstChild as Text
      const tail = stamped.querySelector('p')!.lastChild as Text
      expect(selectedMarkdownSource(stamped, source, select(head, 0, tail, tail.length))).toBe(source)
      expect(selectedMarkdownSource(stamped, source, select(tail, ' runs.\n'.length, tail, tail.length))).toBe('Last line.')
      // Counted from the paragraph's start, the first end misses the span's line ending and lands a line early.
      const bare = unstamped.querySelector('p')!.lastChild as Text
      expect(selectedMarkdownSource(unstamped, source, select(bare, ' runs.\n'.length, bare, bare.length))).toBe('/api/x` runs.\nLast line.')
      // The last end is counted back from the nested list's first line, not from the item's last.
      const lead = item.querySelector('li')!.firstChild as Text
      expect(selectedMarkdownSource(item, '- One &mdash; two\n  three\n  - sub', select(lead, 0, lead, lead.length))).toBe('- One &mdash; two\n  three')
    } finally {
      paragraph.remove()
      dashes.remove()
      angles.remove()
      oneLine.remove()
      fenced.remove()
      stamped.remove()
      unstamped.remove()
      item.remove()
    }
  })

  it('takes every selected line in source order, a footnote rendered after the text below its definition included', () => {
    // GFM renders a footnote's definition (line 3) in a list after the paragraph that follows it (line 5).
    const root = mk(['div', {}, ['div', { 'data-block-start': '1' },
      ['p', { sp: '1:1-1:17' }, 'Line 1 text', ['sup', { sp: '1:12-1:16' }, '1'], '.'],
      ['p', { sp: '5:1-5:16' }, 'More body text.'],
      ['section', {}, ['ol', {}, ['li', { sp: '3:1-3:17' }, ['p', { sp: '3:7-3:17' }, 'note here.']]]]]])
    document.body.appendChild(root)
    try {
      const [first, , note] = [...root.querySelectorAll('p')].map(p => p.firstChild as Text)
      const range = document.createRange()
      range.setStart(first, 0)
      range.setEnd(note, note.length)
      const content = 'Line 1 text[^1].\n\n[^1]: note here.\n\nMore body text.'
      expect(selectedMarkdownSource(root, content, range)).toBe(content)
    } finally {
      root.remove()
    }
  })

  it('copies the passage an open comment box was opened over, not a newer selection elsewhere', () => {
    const root = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-1:6' }, 'First'], ['p', { sp: '3:1-3:7' }, 'Second']]])
    document.body.appendChild(root)
    const sel = window.getSelection()!
    try {
      const [first, second] = [...root.querySelectorAll('p')].map(p => p.firstChild as Text)
      const saved = document.createRange()
      saved.selectNodeContents(first)
      const live = document.createRange()
      live.selectNodeContents(second)
      sel.removeAllRanges()
      sel.addRange(live)
      expect(selectedMarkdownSource(root, 'First\n\nSecond', saved)).toBe('First')
      // With no box open, the document's selection is the one copied.
      expect(selectedMarkdownSource(root, 'First\n\nSecond', null)).toBe('Second')
    } finally {
      sel.removeAllRanges()
      root.remove()
    }
  })

  it('takes a triple-click on the last block, whose end lands just past the preview', () => {
    const root = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['p', { sp: '1:1-1:10' }, 'Last one.']]])
    const host = document.createElement('div')
    host.appendChild(root)
    document.body.appendChild(host)
    try {
      const range = document.createRange()
      range.setStart(root.querySelector('p')!.firstChild!, 0)
      // Where a browser ends a triple-click on a container's last block: after the container, in its parent.
      range.setEnd(host, 1)
      const sel = window.getSelection()!
      sel.removeAllRanges()
      sel.addRange(range)
      expect(selectedMarkdownSource(root, 'Last one.', null)).toBe('Last one.')
      // The range a comment box keeps for when it takes focus and the document drops the selection.
      const saved = selectionIn(root)
      expect(saved && root.contains(saved.commonAncestorContainer) && saved.toString()).toBe('Last one.')
      sel.removeAllRanges()
      expect(selectedMarkdownSource(root, 'Last one.', saved)).toBe('Last one.')
    } finally {
      host.remove()
    }
  })

  it('counts a lone \\r and \\r\\n as line ends, as the preview does, and keeps the file\'s own line breaks', () => {
    // `parseBlocks` numbers lines with every CommonMark line ending, so `Two` sits on line 3 in both files.
    const root = mk(['div', {}, ['div', { 'data-block-start': '1' }, ['h2', { sp: '1:1-1:6' }, 'One'], ['h2', { sp: '3:1-3:6' }, 'Two']]])
    document.body.appendChild(root)
    try {
      const [one, two] = [...root.querySelectorAll('h2')].map(h => h.firstChild as Text)
      const range = document.createRange()
      for (const eol of ['\r', '\r\n']) {
        const content = `## One${eol}${eol}## Two`
        range.setStart(one, 0)
        range.setEnd(one, one.length)
        expect(selectedMarkdownSource(root, content, range), JSON.stringify(eol)).toBe('## One')
        range.setEnd(two, two.length)
        expect(selectedMarkdownSource(root, content, range), JSON.stringify(eol)).toBe(content)
      }
    } finally {
      root.remove()
    }
  })
})
