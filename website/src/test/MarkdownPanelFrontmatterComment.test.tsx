/**
 * A comment on text inside the frontmatter strip anchors like any other comment.
 *
 * The strip sits inside the preview root, so `anchorFromRange` gives a selection
 * there a `startOffset` and the highlighter paints the strip's own text, not a
 * passage in the body that happens to repeat it. Collapsing the strip hides its
 * rows without unmounting them, so a comment on a body heading that repeats a
 * frontmatter value stays on the heading.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { forwardRef, useImperativeHandle } from 'react'
import { render, screen, fireEvent, waitFor, within, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { PierreEditorHandle } from '../pierre'
import { installHighlightApiStub, registeredRanges } from './highlightApiStub'

installHighlightApiStub()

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
    artifacts: vi.fn(), artifact: vi.fn(), createArtifact: vi.fn(), updateArtifact: vi.fn(),
    setArtifactPinned: vi.fn(), revealPath: vi.fn(), fileDiff: vi.fn(),
  },
}))

const { api } = await import('../api/client')
const { default: MarkdownPanel } = await import('../components/MarkdownPanel')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const wrapper = ({ children }: { children: React.ReactNode }) => (
  <MemoryRouter><QueryClientProvider client={qc}>{children}</QueryClientProvider></MemoryRouter>
)

beforeEach(() => {
  vi.clearAllMocks()
  qc.clear()
  localStorage.clear()
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true, status: 200, headers: { get: () => null },
    json: async () => ({ enabled: false, supported_formats: [] }), text: async () => '',
  })))
  vi.mocked(api.artifacts).mockResolvedValue({ artifacts: [] } as never)
  vi.mocked(api.artifact).mockResolvedValue({ live_dirty: false, pinned: false } as never)
  vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'clean' } as never)
})

afterEach(() => { vi.restoreAllMocks() })

function mountPanel(content: string) {
  render(
    <MarkdownPanel embedded filePath="/tmp/notes.md" content={content} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
      onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    { wrapper },
  )
}

function savedComments(): Record<string, unknown>[] {
  return JSON.parse(localStorage.getItem('mc-comment-drafts') || '{}')['/tmp/notes.md'] ?? []
}

/** Seed one saved draft for the panel's file. */
function seedComment(comment: Record<string, unknown>) {
  localStorage.setItem('mc-comment-drafts', JSON.stringify({ '/tmp/notes.md': [comment] }))
}

function textNodeWith(root: HTMLElement, needle: string): Text {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  for (let n = walker.nextNode(); n; n = walker.nextNode()) if ((n as Text).data.includes(needle)) return n as Text
  throw new Error(`no text node holds ${needle}`)
}

function select(node: Text, needle: string) {
  const start = node.data.indexOf(needle)
  const range = document.createRange()
  range.setStart(node, start)
  range.setEnd(node, start + needle.length)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  vi.spyOn(sel, 'toString').mockReturnValue(needle)
  fireEvent.mouseUp(document)
}

async function addComment(text: string) {
  fireEvent.change(await screen.findByLabelText('Comment on the selected text'), { target: { value: text } })
  fireEvent.click(screen.getByLabelText('Add comment'))
  await screen.findByText(text)
}

/** The element each painted comment range starts in, as a tag name, so a test can say WHERE it painted. */
async function paintedIn(): Promise<string[]> {
  await waitFor(() => expect(registeredRanges('mc-comment').length).toBeGreaterThan(0))
  return registeredRanges('mc-comment').map(r => r.startContainer.parentElement?.closest('h1,p,dd')?.tagName ?? 'other')
}

const UNIQUE = '---\nname: demo\ndescription: unique frontmatter words\n---\n\n# Title\n\nbody text\n'
const REPEATED = '---\nname: demo\nowner: shared phrase here\n---\n\n# Title\n\nbody mentions shared phrase here too\n'
const HEADING = '---\ntitle: Alpha topic\n---\n\n# Alpha topic\n\nsome text\n'

describe('MarkdownPanel: a comment inside the frontmatter strip', () => {
  it('saves an offset and underlines text that appears only in the strip', async () => {
    mountPanel(UNIQUE)
    const strip = await screen.findByTestId('md-frontmatter')
    select(textNodeWith(strip, 'unique frontmatter words'), 'unique frontmatter words')
    await addComment('strip only')
    expect(savedComments()[0]).toMatchObject({ anchor: 'unique frontmatter words', line: 3 })
    expect(typeof savedComments()[0].startOffset).toBe('number')
    expect(await paintedIn()).toEqual(['DD'])
  })

  it('underlines the strip occurrence, not the body passage that repeats it', async () => {
    mountPanel(REPEATED)
    const strip = await screen.findByTestId('md-frontmatter')
    select(textNodeWith(strip, 'shared phrase here'), 'shared phrase here')
    await addComment('strip copy')
    expect(await paintedIn()).toEqual(['DD'])
  })

  it('keeps a body comment on a heading that repeats a strip value after the strip collapses', async () => {
    mountPanel(HEADING)
    const strip = await screen.findByTestId('md-frontmatter')
    const h1 = document.querySelector('.msg-content h1') as HTMLElement
    select(textNodeWith(h1, 'Alpha topic'), 'Alpha topic')
    await addComment('on the heading')
    expect(await paintedIn()).toEqual(['H1'])
    fireEvent.click(within(strip).getByRole('button'))
    await waitFor(() => expect(strip.querySelector('dl')?.hasAttribute('hidden')).toBe(true))
    expect(await paintedIn()).toEqual(['H1'])
  })

  it('saves the source line of the field the comment was made on when two fields share a value', async () => {
    mountPanel('---\nname: demo\ntitle: demo\n---\n\n# T\n\nx\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const rows = strip.querySelectorAll('dd')
    select(rows[1].firstChild as Text, 'demo')
    await addComment('on the second field')
    expect(savedComments()[0]).toMatchObject({ anchor: 'demo', line: 3, column: 8 })
    expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([rows[1]])
  })
})

describe('MarkdownPanel: the frontmatter strip in fullscreen', () => {
  it('renders the strip, not the raw block, once the file goes fullscreen, and collapses there', async () => {
    mountPanel(UNIQUE)
    await screen.findByTestId('md-frontmatter')
    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    fireEvent.click(screen.getByText('Full screen'))
    await screen.findByTestId('markdown-panel-fullscreen-header')
    // The side panel body unmounts while fullscreen, so the one strip left is the overlay's.
    await waitFor(() => expect(screen.getAllByTestId('md-frontmatter')).toHaveLength(1))
    const strips = screen.getAllByTestId('md-frontmatter')
    const strip = within(strips[0])
    expect(strip.getByRole('button', { name: 'Frontmatter · 2 fields' })).toBeInTheDocument()
    expect(strip.getByText('unique frontmatter words')).toBeInTheDocument()
    // No raw `key: value` line anywhere (the strip shows keys and values in separate cells).
    expect(document.body.textContent).not.toMatch(/description:\s*unique/)
    expect(document.body.textContent).not.toMatch(/name:\s*demo/)
    fireEvent.click(strip.getByRole('button', { expanded: true }))
    expect(strip.getByRole('button', { expanded: false })).toBeInTheDocument()
    expect(strips[0].querySelector('dl')).toHaveAttribute('hidden')
  })
})

describe('MarkdownPanel: a comment stays on the line it was made on', () => {
  it('keeps a plain-text comment visible after frontmatter-looking separators are removed', async () => {
    const before = '---\nStatus: ready\n---\nnotes\n'
    const after = 'Status: ready\nnotes\n'
    const props = {
      embedded: true,
      filePath: '/tmp/status.txt',
      onContentChange: vi.fn(),
      onSave: vi.fn(async () => {}),
      onClose: vi.fn(),
      onSubmitComments: vi.fn(),
      initialDiffMode: false,
    }
    const { rerender } = render(<MarkdownPanel {...props} content={before} />, { wrapper })
    const plain = await screen.findByTestId('plain-text-preview')
    select(textNodeWith(plain, 'Status: ready'), 'Status: ready')
    await addComment('on status')
    const saved = JSON.parse(localStorage.getItem('mc-comment-drafts') || '{}')['/tmp/status.txt'][0]
    expect(saved).not.toHaveProperty('inFrontmatter')

    rerender(<MarkdownPanel {...props} content={after} />)
    await waitFor(() => {
      const painted = registeredRanges('mc-comment')
      expect(painted).toHaveLength(1)
      expect(painted[0].startContainer.textContent).toContain('Status: ready')
    })
  })

  it('restores a saved heading comment on the heading, not on a strip value with the same words', async () => {
    // Saved before the strip existed: offset 0 is nearer the strip's `Hello`,
    // but its line (5) is a body line, so it stays on the heading.
    const content = '---\ntitle: Hello\n---\n\n# Hello\n\nbody\n'
    seedComment({ id: 'old', anchor: 'Hello', text: 'on the heading', line: 5, column: 3, startOffset: 0 })
    mountPanel(content)
    await screen.findByTestId('md-frontmatter')
    expect(await paintedIn()).toEqual(['H1'])
  })

  it('keeps a comment on the first line of a block scalar, whose position starts on the `|` line', async () => {
    mountPanel('---\ndescription: |\n  foo\n  foo\nname: x\n---\n\n# T\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const dd = strip.querySelector('dd') as HTMLElement
    const node = textNodeWith(dd, 'foo')
    const range = document.createRange()
    range.setStart(node, 0)
    range.setEnd(node, 3)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue('foo')
    fireEvent.mouseUp(document)
    await addComment('first foo')
    expect(savedComments()[0]).toMatchObject({ anchor: 'foo', line: 3 })
    const painted = registeredRanges('mc-comment')
    expect(painted).toHaveLength(1)
    expect(painted[0].startContainer).toBe(node)
    expect(painted[0].startOffset).toBe(0)
  })

  it('keeps a comment on its copy when the file is edited above it and the old line now holds the other copy', async () => {
    // Blank lines added at the top move every line but no rendered offset, so the
    // saved offset stays right and the saved line now names the first heading.
    const before = '---\ntitle: x\n---\n\n# foo\n\n\n\n# foo\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByTestId('md-frontmatter')
    const second = document.querySelectorAll('.msg-content h1')[1] as HTMLElement
    select(textNodeWith(second, 'foo'), 'foo')
    await addComment('second heading')
    expect(savedComments()[0]).toMatchObject({ anchor: 'foo', line: 9 })
    const after = '---\ntitle: x\n---\n\n\n\n\n\n# foo\n\n\n\n# foo\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[1]])
    })
  })

  it('keeps a strip comment in the strip after earlier fields are removed and its line moves up', async () => {
    const before = '---\na: 1\nb: 2\nc: 3\nd: 4\nowner: unique value\n---\n\n# Title\n\nunique value in the body\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(textNodeWith(strip, 'unique value'), 'unique value')
    await addComment('on owner')
    expect(savedComments()[0]).toMatchObject({ anchor: 'unique value', line: 6, inFrontmatter: true })
    // `owner` is now on line 2, and line 6 is a body line.
    const after = '---\nowner: unique value\n---\n\n# Title\n\nunique value in the body\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement?.tagName)).toEqual(['DD']))
  })

  it.each([
    // Offsets measured on main, which rendered the frontmatter as plain text.
    ['a short block', '---\ntitle: x\n---\n# foo\n\n# foo\n', 6, 14],
    ['a longer block', '---\ntitle: Quarterly incident retrospective\nstatus: draft for review\nowner: reliability-guild\ntags: [a, b]\n---\n\n# foo\n\nsome text here\n\n# foo\n', 12, 123],
  ])('restores a comment saved before the strip on its own body copy (%s)', async (_name, content, line, startOffset) => {
    seedComment({ id: 'old', anchor: 'foo', text: 'second heading', line, column: 3, startOffset })
    mountPanel(content as string)
    await screen.findByTestId('md-frontmatter')
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[1]])
    })
  })

  it('keeps a body comment on its copy after a frontmatter value gets much longer', async () => {
    const before = '---\ntitle: x\n---\n\n# foo\n\n# foo\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByTestId('md-frontmatter')
    const second = document.querySelectorAll('.msg-content h1')[1] as HTMLElement
    select(textNodeWith(second, 'foo'), 'foo')
    await addComment('second heading')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: false, bodyStart: 'titlex'.length })
    // Same lines, same body; only the strip's text grows by 200 characters.
    const after = `---\ntitle: ${'x'.repeat(201)}\n---\n\n# foo\n\n# foo\n`
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[1]])
    })
  })

  it('keeps a body comment on its heading after an edit leaves the block unsplit and the strip goes away', async () => {
    const before = '---\ntitle: Hello\nstatus: x\n---\n\n# Hello\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByTestId('md-frontmatter')
    const h1 = document.querySelector('.msg-content h1') as HTMLElement
    select(textNodeWith(h1, 'Hello'), 'Hello')
    await addComment('on the heading')
    // A list of maps cannot be shown, so the block renders as text again.
    const after = '---\ntitle: Hello\nstatus: x\nauthors:\n  - name: Alice\n---\n\n# Hello\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
    await waitFor(() => {
      const painted = registeredRanges('mc-comment')
      expect(painted).toHaveLength(1)
      expect(painted[0].startContainer.parentElement?.closest('h1')).not.toBeNull()
    })
  })

  it('keeps a body comment on the body after frontmatter is added to a file that had none', async () => {
    const before = '# Hello\n\nbody\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const h1 = await waitFor(() => document.querySelector('.msg-content h1') as HTMLElement)
    select(textNodeWith(h1, 'Hello'), 'Hello')
    await addComment('on the heading')
    expect(savedComments()[0]).toMatchObject({ line: 1, bodyStart: 0 })
    const after = '---\ntitle: Hello\n---\n# Hello\n\nbody\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await screen.findByTestId('md-frontmatter')
    await waitFor(() => expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement?.tagName)).toEqual(['H1']))
  })

  it('saves the content line of a block scalar, not its header line, for a character the header also has', async () => {
    mountPanel('---\nname: x\ndescription: |\n  | foo\n---\n\n# T\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const dd = strip.querySelectorAll('dd')[1] as HTMLElement
    const node = textNodeWith(dd, '| foo')
    const range = document.createRange()
    range.setStart(node, 0)
    range.setEnd(node, 1)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue('|')
    fireEvent.mouseUp(document)
    await addComment('on the bar')
    expect(savedComments()[0]).toMatchObject({ anchor: '|', line: 4 })
  })

  it('keeps a strip comment on its field after an earlier value gets longer', async () => {
    const before = '---\na: foo\nb: foo\n---\n\n# T\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(strip.querySelectorAll('dd')[1].firstChild as Text, 'foo')
    await addComment('on b')
    expect(savedComments()[0]).toMatchObject({ line: 3, inFrontmatter: true })
    const after = `---\na: foo ${'y'.repeat(100)}\nb: foo\n---\n\n# T\n`
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => {
      const dds = screen.getByTestId('md-frontmatter').querySelectorAll('dd')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([dds[1]])
    })
  })

  it('leaves a strip comment unpainted, not on body text, once its field is gone and the strip with it', async () => {
    const before = '---\nowner: unique phrase\n---\n\nbody has unique phrase too\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(textNodeWith(strip, 'unique phrase'), 'unique phrase')
    await addComment('on owner')
    expect(await paintedIn()).toEqual(['DD'])
    // `owner` removed; a list of maps leaves the block unsplit.
    const after = '---\nauthors:\n  - name: A\n---\n\nbody has unique phrase too\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
    // The highlight pass runs inside the layout effect the new content triggers,
    // so by now it has run: nothing may be painted in the body.
    expect(registeredRanges('mc-comment').filter(r => r.startContainer.parentElement?.closest('p'))).toEqual([])
  })

  it('keeps a body comment on its copy when the strip goes away and the frontmatter has inline markup', async () => {
    const before = '---\ntitle: prefix x\nstatus: y\n---\n# foo\n\n# foo\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByTestId('md-frontmatter')
    const first = document.querySelector('.msg-content h1') as HTMLElement
    select(textNodeWith(first, 'foo'), 'foo')
    await addComment('first heading')
    const after = `---\ntitle: prefix ${'**x** '.repeat(20).trim()}\nstatus: y\nauthors:\n  - name: A\n---\n# foo\n\n# foo\n`
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[0]])
    })
  })

  it('keeps a comment made in the block shown as text in the strip once the block can be split', async () => {
    const authors = Array.from({ length: 12 }, (_, i) => `  - name: Author${i}`).join('\n')
    const before = `---\nauthors:\n${authors}\nowner: platform\n---\n\nplatform\n`
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByText(/Author11/)
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    const nodes: Text[] = []
    const walker = document.createTreeWalker(document.querySelector('.msg-content')!, NodeFilter.SHOW_TEXT)
    for (let n = walker.nextNode(); n; n = walker.nextNode()) if ((n as Text).data.includes('platform')) nodes.push(n as Text)
    // The first copy is the `owner` value, still inside the plain-text block.
    select(nodes[0], 'platform')
    await addComment('on owner')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: true })
    // The authors removed: the block splits and the strip shows `owner`.
    const after = '---\nowner: platform\n---\n\nplatform\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await screen.findByTestId('md-frontmatter')
    await waitFor(() => expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement?.closest('dd,p')?.tagName)).toEqual(['DD']))
  })

  it('keeps a body comment made below the block shown as text on its copy once the block can be split', async () => {
    const before = `---\nauthors:\n  - name: A\ntitle: prefix ${'**x** '.repeat(20).trim()}\n---\n# foo\n\n# foo\n`
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await waitFor(() => expect(document.querySelectorAll('.msg-content h1')).toHaveLength(2))
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    const second = document.querySelectorAll('.msg-content h1')[1] as HTMLElement
    select(textNodeWith(second, 'foo'), 'foo')
    await addComment('second heading')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: false })
    expect(savedComments()[0].bodyStart).toEqual(expect.any(Number))
    const after = `---\ntitle: prefix ${'**x** '.repeat(20).trim()}\n---\n# foo\n\n# foo\n`
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await screen.findByTestId('md-frontmatter')
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[1]])
    })
  })

  it('keeps a strip comment on its field when a blank line is added above the fields', async () => {
    const before = '---\na: foo\nb: foo\n---\n\n# T\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(strip.querySelectorAll('dd')[1].firstChild as Text, 'foo')
    await addComment('on b')
    expect(savedComments()[0]).toMatchObject({ line: 3, inFrontmatter: true })
    // Line 3 now holds `a`; the strip's text, and so `b`'s offset, are unchanged.
    const after = '---\n\na: foo\nb: foo\n---\n\n# T\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => {
      const dds = screen.getByTestId('md-frontmatter').querySelectorAll('dd')
      expect(dds[0].textContent).toBe('foo')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([dds[1]])
    })
  })

  it('leaves a strip comment unpainted, not on body text, once the whole block is deleted', async () => {
    const before = '---\nowner: unique phrase\n---\n\nbody has unique phrase too\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(textNodeWith(strip, 'unique phrase'), 'unique phrase')
    await addComment('on owner')
    expect(await paintedIn()).toEqual(['DD'])
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'body has unique phrase too\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
    expect(registeredRanges('mc-comment').filter(r => r.startContainer.parentElement?.closest('p'))).toEqual([])
  })

  it('restores a comment saved on main on its repeated heading when the frontmatter has inline markup', async () => {
    const content = `---\ntitle: prefix ${'**x** '.repeat(8).trim()}\n---\n# foo\n\n# foo\n`
    // The offset main saved: main rendered the whole file, frontmatter included.
    const { default: MarkdownRenderer } = await import('../components/MarkdownRenderer')
    const old = render(<MarkdownRenderer content={content} sourcePos />, { wrapper })
    const heads = old.container.querySelectorAll('h1')
    expect(heads).toHaveLength(2)
    const pre = document.createRange()
    pre.setStart(old.container, 0)
    pre.setEnd(heads[1].firstChild as Text, 0)
    const startOffset = pre.toString().length
    old.unmount()
    seedComment({ id: 'old', anchor: 'foo', text: 'second heading', line: 6, column: 3, startOffset })
    mountPanel(content)
    await screen.findByTestId('md-frontmatter')
    await waitFor(() => {
      const now = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([now[1]])
    })
  })

  it('measures the end of a block shown as text before a fenced code block at the body start', async () => {
    const { plainFrontmatterEnd } = await import('../components/markdownPanelSourcePos')
    mountPanel('---\nauthors:\n  - name: A\n---\n\n```\ncode here\n```\n\npara\n')
    await screen.findByText('para')
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    const root = document.querySelector('.msg-content') as HTMLElement
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
    let before = 0
    let sawCode = false
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (n.parentElement?.closest('.code-block')) { sawCode = true; break }
      before += (n as Text).data.length
    }
    expect(sawCode).toBe(true)
    expect(plainFrontmatterEnd(root, 4)).toBe(before)
  })

  it('restores a comment saved on main in place when the block still shows as text', async () => {
    const content = `---\nauthors:\n  - name: A\ntitle: prefix ${'**x** '.repeat(20).trim()}\n---\n# foo\n\n# foo\n`
    // This page renders the unsplit block as main did, so a comment saved here
    // has main's offset; stripped of the new fields, it is a comment from main.
    mountPanel(content)
    await waitFor(() => expect(document.querySelectorAll('.msg-content h1')).toHaveLength(2))
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    select(textNodeWith(document.querySelectorAll('.msg-content h1')[1] as HTMLElement, 'foo'), 'foo')
    await addComment('second heading')
    const { startOffset, line } = savedComments()[0]
    expect(line).toBe(8)
    cleanup()
    seedComment({ id: 'old', anchor: 'foo', text: 'second heading', line, column: 3, startOffset })
    mountPanel(content)
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[1]])
    })
  })

  it('keeps a strip comment on its field when an earlier value grows onto its old offset', async () => {
    const before = '---\na: xxxxfoo\nb: foo\n---\n\n# T\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(strip.querySelectorAll('dd')[1].firstChild as Text, 'foo')
    await addComment('on b')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: true, frontmatterKey: 'b', frontmatterIndex: 0 })
    // `a`'s `foo` now sits exactly at the offset saved for `b`'s.
    const after = '---\na: xxxxxxxxfoo\nb: foo\n---\n\n# T\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => {
      const dds = screen.getByTestId('md-frontmatter').querySelectorAll('dd')
      expect(dds[0].textContent).toBe('xxxxxxxxfoo')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([dds[1]])
    })
  })

  it('keeps a comment on the second of two equal items in one field, by its index in that field', async () => {
    const before = '---\ntags: [foo, foo, bar]\n---\n\n# T\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    const items = strip.querySelectorAll('dd span[data-sourcepos]')
    select(items[1].firstChild as Text, 'foo')
    await addComment('second foo')
    expect(savedComments()[0]).toMatchObject({ frontmatterKey: 'tags', frontmatterIndex: 1 })
    // A field above with the same text, and a blank line, move offsets and lines.
    const after = '---\n\nowner: foo foo\ntags: [foo, foo, bar]\n---\n\n# T\n'
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={after} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => {
      const now = screen.getByTestId('md-frontmatter').querySelectorAll('dd')[1].querySelectorAll('span[data-sourcepos]')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([now[1]])
    })
  })

  describe('a keyed comment with no place left in the strip', () => {
    const panel = (content: string) => (
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={content} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />
    )
    const commentOnSecondFoo = async () => {
      const view = render(panel('---\ntags: [foo, foo, bar]\n---\n\n# foo\n'), { wrapper })
      const strip = await screen.findByTestId('md-frontmatter')
      select(strip.querySelectorAll('dd span[data-sourcepos]')[1].firstChild as Text, 'foo')
      await addComment('second foo')
      expect(savedComments()[0]).toMatchObject({ frontmatterKey: 'tags', frontmatterIndex: 1 })
      return view
    }

    it('paints nothing when the strip is gone, not the same words in the body', async () => {
      const { rerender } = await commentOnSecondFoo()
      rerender(panel('# foo\n'))
      await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
      expect(registeredRanges('mc-comment')).toEqual([])
    })

    it('paints nothing when its field is gone', async () => {
      const { rerender } = await commentOnSecondFoo()
      rerender(panel('---\nowner: foo\n---\n\n# foo\n'))
      await waitFor(() => expect(screen.getByTestId('md-frontmatter').textContent).toContain('owner'))
      expect(registeredRanges('mc-comment')).toEqual([])
    })

    it('paints nothing when valid YAML is shown without a strip, not the same words in another field', async () => {
      const { rerender } = await commentOnSecondFoo()
      // A list of maps leaves the block unsplit, yet it is still valid YAML holding `foo` elsewhere.
      rerender(panel('---\nstatus: foo\njobs: [{name: build}]\n---\n\n# T\n'))
      await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
      expect(registeredRanges('mc-comment')).toEqual([])
    })

    it('paints nothing when its copy was deleted, not an earlier copy', async () => {
      const { rerender } = await commentOnSecondFoo()
      rerender(panel('---\ntags: [foo, bar]\n---\n\n# foo\n'))
      await waitFor(() => expect(screen.getByTestId('md-frontmatter').querySelector('dd')!.textContent).toBe('foo, bar'))
      expect(registeredRanges('mc-comment')).toEqual([])
    })
  })

  it('tells a comment on a key from one on its value when both read the same', async () => {
    const before = '---\nfoo: foo\n---\n\n# T\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(strip.querySelector('dd')!.firstChild as Text, 'foo')
    await addComment('on the value')
    expect(savedComments()[0]).toMatchObject({ frontmatterKey: 'foo', frontmatterIndex: 1 })
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\nfoo2: x\nfoo: foo\n---\n\n# T\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => {
      const dds = screen.getByTestId('md-frontmatter').querySelectorAll('dd')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([dds[1]])
    })
  })

  it('leaves a key-anchored comment unpainted once its key is gone, not on another field', async () => {
    const before = '---\na: foo\nb: foo\n---\n\n# T\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(strip.querySelectorAll('dd')[1].firstChild as Text, 'foo')
    await addComment('on b')
    expect(await paintedIn()).toEqual(['DD'])
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\na: foo\nc: x\n---\n\n# T\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.getByTestId('md-frontmatter').querySelectorAll('dt')[1].textContent).toBe('c'))
    expect(registeredRanges('mc-comment')).toEqual([])
  })

  it.each([
    ['a middle field, whose range ends at the next key', '---\na: foo\nb: foo\nc: x\n---\n\n# T\n', () => screen.getByTestId('md-frontmatter').querySelectorAll('dt')[2].firstChild as Text],
    ['the last field, whose range ends in the body', '---\na: foo\nb: foo\n---\n\nbody\n', () => textNodeWith(document.querySelector('.msg-content p') as HTMLElement, 'body')],
  ])('anchors a triple-clicked value to its key on %s', async (_name, content, endNode) => {
    mountPanel(content as string)
    const strip = await screen.findByTestId('md-frontmatter')
    // A triple-click selects the value and ends the range at offset 0 of the next block.
    const range = document.createRange()
    range.setStart(strip.querySelectorAll('dd')[1].firstChild as Text, 0)
    range.setEnd((endNode as () => Text)(), 0)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue('foo\n')
    fireEvent.mouseUp(document)
    await addComment('triple-clicked')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: true, frontmatterKey: 'b', frontmatterIndex: 0 })
  })

  it('restores a comment saved on main on a frontmatter line in the strip, not on the body heading', async () => {
    const content = '---\na: x\nb: x\nc: x\ntitle: Hello\n---\n# Hello\n'
    // The offset main saved: main rendered the whole file, frontmatter included.
    const { default: MarkdownRenderer } = await import('../components/MarkdownRenderer')
    const old = render(<MarkdownRenderer content={content} sourcePos />, { wrapper })
    const pre = document.createRange()
    pre.setStart(old.container, 0)
    const h2 = old.container.querySelector('h2') as HTMLElement
    const node = textNodeWith(h2, 'Hello')
    pre.setEnd(node, node.data.indexOf('Hello'))
    const startOffset = pre.toString().length
    old.unmount()
    seedComment({ id: 'old', anchor: 'Hello', text: 'on the title', line: 5, column: 8, startOffset })
    mountPanel(content)
    await screen.findByTestId('md-frontmatter')
    expect(await paintedIn()).toEqual(['DD'])
  })

  it('restores a comment saved on main in the strip even when a body copy sits at its old offset', async () => {
    const doc = (pad: string) => `---\na: x\nb: x\nc: x\ntitle: Hello\n---\n${pad}Hello\n`
    // The offset main saved: main rendered the whole file, frontmatter included.
    const { default: MarkdownRenderer } = await import('../components/MarkdownRenderer')
    const old = render(<MarkdownRenderer content={doc('')} sourcePos />, { wrapper })
    const pre = document.createRange()
    pre.setStart(old.container, 0)
    const node = textNodeWith(old.container.querySelector('h2') as HTMLElement, 'Hello')
    pre.setEnd(node, node.data.indexOf('Hello'))
    const startOffset = pre.toString().length
    old.unmount()
    // Pad the body line so its `Hello` sits exactly at main's offset in this
    // page's text, where the body's text starts right after the strip's.
    mountPanel(doc(''))
    const strip = await screen.findByTestId('md-frontmatter')
    const pad = startOffset - (strip.textContent ?? '').length
    expect(pad).toBeGreaterThan(0)
    cleanup()
    seedComment({ id: 'old', anchor: 'Hello', text: 'on the title', line: 5, column: 8, startOffset })
    mountPanel(doc('x'.repeat(pad)))
    await screen.findByTestId('md-frontmatter')
    expect(await paintedIn()).toEqual(['DD'])
  })

  it('leaves a comment saved on main on a frontmatter line unpainted when only the body holds its quote', async () => {
    const content = '---\nowner: platform\nstatus: x\n---\n\nsee `owner: platform`\n'
    // The offset main saved: main rendered the whole file, frontmatter included.
    const { default: MarkdownRenderer } = await import('../components/MarkdownRenderer')
    const old = render(<MarkdownRenderer content={content} sourcePos />, { wrapper })
    const pre = document.createRange()
    pre.setStart(old.container, 0)
    const node = textNodeWith(old.container.querySelector('h2') as HTMLElement, 'owner: platform')
    pre.setEnd(node, node.data.indexOf('owner: platform'))
    const startOffset = pre.toString().length
    old.unmount()
    seedComment({ id: 'old', anchor: 'owner: platform', text: 'on the owner line', line: 2, column: 1, startOffset })
    mountPanel(content)
    // The strip shows `ownerplatform`: no copy of the quote is in the frontmatter.
    await screen.findByTestId('md-frontmatter')
    await screen.findByText('owner: platform')
    expect(registeredRanges('mc-comment')).toEqual([])
  })

  it.each([
    ['the text between the rules', 0, 'Some foo text.'],
    ['the text after them', 1, 'More foo.'],
  ])('keeps a comment on %s in a file whose two horizontal rules are not frontmatter', async (_name, which, paragraph) => {
    const before = '---\n\nSome foo text.\n\n---\n\nMore foo.\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByText('More foo.')
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    const p = document.querySelectorAll('.msg-content p')[which as number] as HTMLElement
    select(textNodeWith(p, 'foo'), 'foo')
    await addComment('on foo')
    // Prose between two rules is body text, as on main: no frontmatter part is recorded.
    expect(savedComments()[0].inFrontmatter).not.toBe(true)
    // The second rule deleted: the same prose, one rule fewer.
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\n\nSome foo text.\n\nMore foo.\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(document.querySelectorAll('.msg-content hr')).toHaveLength(1))
    await waitFor(() => {
      const painted = registeredRanges('mc-comment')
      expect(painted).toHaveLength(1)
      expect(painted[0].startContainer.parentElement?.closest('p')?.textContent).toBe(paragraph)
    })
  })

  it('keeps a body comment on its copy when the frontmatter stops reading as YAML', async () => {
    const before = '---\ntitle: x\n---\n# foo\n\n# foo\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByTestId('md-frontmatter')
    select(textNodeWith(document.querySelectorAll('.msg-content h1')[1] as HTMLElement, 'foo'), 'foo')
    await addComment('second heading')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: false })
    // `[x` is not YAML: the block now renders as markdown before both headings.
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\ntitle: [x\n---\n# foo\n\n# foo\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[1]])
    })
  })

  it('keeps a comment made in a block YAML cannot read in the strip once the YAML is fixed', async () => {
    // A duplicate key: YAML rejects the block, so it renders as markdown.
    const before = '---\ntitle: Draft\ntitle: Final\n---\n\nFinal answer\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByText('Final answer')
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    const h2 = document.querySelector('.msg-content h2') as HTMLElement
    select(textNodeWith(h2, 'Final'), 'Final')
    await addComment('on the title')
    // Not recorded as a body comment: the block was frontmatter, just not YAML yet.
    expect(savedComments()[0].bodyStart).toBeUndefined()
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\ntitle: Final\n---\n\nFinal answer\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await screen.findByTestId('md-frontmatter')
    expect(await paintedIn()).toEqual(['DD'])
  })

  it('keeps a strip comment painted on its text while the frontmatter stops reading as YAML', async () => {
    const before = '---\nowner: unique phrase\n---\n\nbody text\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    const strip = await screen.findByTestId('md-frontmatter')
    select(textNodeWith(strip, 'unique phrase'), 'unique phrase')
    await addComment('on owner')
    expect(await paintedIn()).toEqual(['DD'])
    // A duplicate key: the block now renders as markdown, its text still on the page.
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\nowner: unique phrase\nowner: x\n---\n\nbody text\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
    await waitFor(() => {
      const painted = registeredRanges('mc-comment')
      expect(painted).toHaveLength(1)
      expect(painted[0].startContainer.parentElement?.closest('h2')).not.toBeNull()
    })
  })

  it('keeps a body comment saved without frontmatter on its copy when a block YAML cannot read is added above', async () => {
    const before = '# foo\n\n# foo\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await waitFor(() => expect(document.querySelectorAll('.msg-content h1')).toHaveLength(2))
    select(textNodeWith(document.querySelectorAll('.msg-content h1')[1] as HTMLElement, 'foo'), 'foo')
    await addComment('second heading')
    expect(savedComments()[0]).toMatchObject({ bodyStart: 0 })
    // `[x...` is not YAML: the block renders as markdown before both headings.
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={`---\ntitle: [${'x'.repeat(200)}\n---\n${before}`} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(document.querySelector('.msg-content hr')).not.toBeNull())
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[1]])
    })
  })

  it('keeps a body comment on its copy when the frontmatter is deleted and the body opens with two rules', async () => {
    const before = '---\ntitle: x\n---\n---\n\n# foo\n\n---\n\n# foo\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await screen.findByTestId('md-frontmatter')
    await waitFor(() => expect(document.querySelectorAll('.msg-content h1')).toHaveLength(2))
    select(textNodeWith(document.querySelectorAll('.msg-content h1')[0] as HTMLElement, 'foo'), 'foo')
    await addComment('first heading')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: false })
    // The frontmatter deleted: the body's two rules around a heading are not frontmatter.
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\n\n# foo\n\n---\n\n# foo\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(screen.queryByTestId('md-frontmatter')).toBeNull())
    await waitFor(() => {
      const heads = document.querySelectorAll('.msg-content h1')
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([heads[0]])
    })
  })

  it('keeps a body comment on its copy when a block YAML rejects, opening with a YAML comment, is added above', async () => {
    const before = '# foo\n\n# foo\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await waitFor(() => expect(document.querySelectorAll('.msg-content h1')).toHaveLength(2))
    select(textNodeWith(document.querySelectorAll('.msg-content h1')[1] as HTMLElement, 'foo'), 'foo')
    await addComment('second heading')
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={`---\n# metadata\ntitle: [${'x'.repeat(40)}\n---\n${before}`} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await waitFor(() => expect(document.querySelector('.msg-content hr')).not.toBeNull())
    // `# metadata` renders as a heading too: pick the body's two by their text.
    await waitFor(() => {
      const foos = [...document.querySelectorAll('.msg-content h1')].filter(h => h.textContent === 'foo')
      expect(foos).toHaveLength(2)
      expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([foos[1]])
    })
  })

  it('keeps a comment made in a block YAML rejects in the strip after the block is repaired and shortened', async () => {
    const before = '---\ntitle: Draft\ntitle: Review\ntitle: Final\nowner: unique phrase\n---\n\nunique phrase\n'
    const { rerender } = render(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={before} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
      { wrapper },
    )
    await waitFor(() => expect(document.querySelector('.msg-content h2')).not.toBeNull())
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    select(textNodeWith(document.querySelector('.msg-content h2') as HTMLElement, 'unique phrase'), 'unique phrase')
    await addComment('on owner')
    expect(savedComments()[0]).toMatchObject({ inFrontmatter: true, line: 5 })
    // Two duplicates removed: the block closes on line 4, so the saved line is past it.
    rerender(
      <MarkdownPanel embedded filePath="/tmp/notes.md" content={'---\ntitle: Final\nowner: unique phrase\n---\n\nunique phrase\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onSubmitComments={vi.fn()} initialDiffMode={false} />,
    )
    await screen.findByTestId('md-frontmatter')
    expect(await paintedIn()).toEqual(['DD'])
  })

  it('saves the line of an escaped strip value, not of an earlier field showing the same word', async () => {
    mountPanel('---\nowner: bar\ndescription: "foo\\nbar"\n---\n\n# T\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const dd = strip.querySelectorAll('dd')[1] as HTMLElement
    const node = textNodeWith(dd, 'bar')
    const at = node.data.indexOf('bar')
    const range = document.createRange()
    range.setStart(node, at)
    range.setEnd(node, at + 3)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue('bar')
    fireEvent.mouseUp(document)
    await addComment('on the description')
    expect(savedComments()[0]).toMatchObject({ anchor: 'bar', line: 3 })
  })

  it('restores a comment whose selection runs from the strip into the body', async () => {
    mountPanel('---\nowner: tail words\n---\n\nhead words here\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const from = textNodeWith(strip, 'tail words')
    const p = document.querySelector('.msg-content p') as HTMLElement
    const to = textNodeWith(p, 'head words')
    const range = document.createRange()
    range.setStart(from, 0)
    range.setEnd(to, 'head words'.length)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue(range.toString())
    fireEvent.mouseUp(document)
    await addComment('across the fence')
    // Neither part holds the whole quote, so no part is recorded.
    expect(savedComments()[0].inFrontmatter).toBeUndefined()
    await waitFor(() => expect(registeredRanges('mc-comment').length).toBeGreaterThan(0))
    expect(registeredRanges('mc-comment')[0].startContainer).toBe(from)
  })

  it('restores a comment whose selection starts on the preview root, as select-all does', async () => {
    mountPanel('---\nowner: tail words\n---\n\nhead words here\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const root = strip.parentElement as HTMLElement
    const p = document.querySelector('.msg-content p') as HTMLElement
    const to = textNodeWith(p, 'head words')
    const range = document.createRange()
    range.setStart(root, 0)
    range.setEnd(to, 'head words'.length)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue(range.toString())
    fireEvent.mouseUp(document)
    await addComment('from the top')
    expect(savedComments()[0].inFrontmatter).toBeUndefined()
    await waitFor(() => expect(registeredRanges('mc-comment').length).toBeGreaterThan(0))
  })

  it('keeps a body comment on the body when its quote is found only by the whitespace-blind match', async () => {
    // Saved before the strip existed, quoting the browser's selection across two
    // paragraphs, so only the loose match finds it; the strip's `foo bar` must not win.
    const content = '---\ntitle: foo bar\n---\n\nfoo\n\nbar\n'
    seedComment({ id: 'old', anchor: 'foo\n\nbar', text: 'across paragraphs', line: 5, column: 1, startOffset: 0 })
    mountPanel(content)
    await screen.findByTestId('md-frontmatter')
    expect(await paintedIn()).toEqual(['P'])
  })

  it('keeps a comment whose selection starts on a line break on the copy after it', async () => {
    mountPanel('---\ntitle: x\n---\n\nfoo\nfoo\n')
    await screen.findByTestId('md-frontmatter')
    const p = document.querySelector('.msg-content p') as HTMLElement
    const node = textNodeWith(p, 'foo\nfoo')
    // From just after the first `foo`, across the break, through the second.
    const range = document.createRange()
    range.setStart(node, 3)
    range.setEnd(node, 7)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue('\nfoo')
    fireEvent.mouseUp(document)
    await addComment('second foo')
    const painted = registeredRanges('mc-comment')
    expect(painted).toHaveLength(1)
    expect(painted[0].startContainer).toBe(node)
    expect(painted[0].startOffset).toBe(4)
  })

  it('keeps a comment on plain text, not on a bold copy of the same words on the same line', async () => {
    mountPanel('---\ntitle: x\n---\n\nIntro about foo\nand more foo with **foo** here.\n')
    await screen.findByTestId('md-frontmatter')
    const p = document.querySelector('.msg-content p') as HTMLElement
    const node = textNodeWith(p, 'and more foo')
    const start = node.data.indexOf('foo', node.data.indexOf('and more'))
    const range = document.createRange()
    range.setStart(node, start)
    range.setEnd(node, start + 3)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    vi.spyOn(sel, 'toString').mockReturnValue('foo')
    fireEvent.mouseUp(document)
    await addComment('plain foo')
    expect(savedComments()[0]).toMatchObject({ anchor: 'foo', line: 6 })
    const painted = registeredRanges('mc-comment')
    expect(painted).toHaveLength(1)
    expect(painted[0].startContainer).toBe(node)
    expect(painted[0].startOffset).toBe(start)
  })

  it('restores a saved heading comment on its line when a code block above splits the body into blocks', async () => {
    // A fenced block makes later lines' `data-sourcepos` relative to their own
    // block; the saved line is absolute, so the lookup must add the block's start.
    const content = '---\ntitle: Hello\n---\n\n```\ncode\n```\n\n# Hello\n\nbody\n'
    seedComment({ id: 'old', anchor: 'Hello', text: 'on the heading', line: 9, column: 3, startOffset: 0 })
    mountPanel(content)
    await screen.findByTestId('md-frontmatter')
    expect(await paintedIn()).toEqual(['H1'])
  })

  it('saves the line of the nested-map row selected, not an earlier row with the same key', async () => {
    mountPanel('---\nname: demo\ntypography:\n  h1:\n    fontSize: 3rem\n  h2:\n    fontSize: 2rem\n---\n\n# T\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const rows = within(strip).getAllByTestId('md-frontmatter-row')
    const second = rows.find(r => r.textContent === 'fontSize: 2rem')!
    select(second.firstChild as Text, 'fontSize')
    await addComment('on h2 size')
    expect(savedComments()[0]).toMatchObject({ anchor: 'fontSize', line: 7 })
    expect(registeredRanges('mc-comment').map(r => r.startContainer.parentElement)).toEqual([second])
  })

  it('saves the line of a list item after a null item, not an earlier field with the same text', async () => {
    mountPanel('---\nowner: beta\ntags:\n  - alpha\n  - null\n  - beta\n---\n\n# T\n')
    const strip = await screen.findByTestId('md-frontmatter')
    const item = [...strip.querySelectorAll('dd span[data-sourcepos]')].find(s => s.textContent === 'beta') as HTMLElement
    expect(item).toBeTruthy()
    select(item.firstChild as Text, 'beta')
    await addComment('on the tag')
    expect(savedComments()[0]).toMatchObject({ anchor: 'beta', line: 6 })
  })
})
