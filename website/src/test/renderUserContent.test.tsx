import { describe, it, expect } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { restoreUnreferencedImages, splitLeadingImageBlock } from '../utils/fileTokens'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'

const noop = () => {}

describe('renderUserContent — markdown rendering', () => {
  it('renders bold text via markdown', () => {
    const { container } = render(<>{renderUserContent({ content: 'hello **bold** world', meta: undefined, onFileOpen: noop })}</>)
    expect(container.querySelector('strong')).toHaveTextContent('bold')
  })

  it('renders italic text via markdown', () => {
    const { container } = render(<>{renderUserContent({ content: 'hello *italic* world', meta: undefined, onFileOpen: noop })}</>)
    expect(container.querySelector('em')).toHaveTextContent('italic')
  })

  it('renders inline code via markdown', () => {
    const { container } = render(<>{renderUserContent({ content: 'use `npm install`', meta: undefined, onFileOpen: noop })}</>)
    expect(container.querySelector('code')).toHaveTextContent('npm install')
  })

  it('renders links via markdown', () => {
    const { container } = render(<>{renderUserContent({ content: 'see [docs](https://example.com)', meta: undefined, onFileOpen: noop })}</>)
    const link = container.querySelector('a')
    expect(link).toHaveTextContent('docs')
    expect(link).toHaveAttribute('href', 'https://example.com')
  })

  it('renders unordered lists via markdown', () => {
    const { container } = render(<>{renderUserContent({ content: '- item one\n- item two', meta: undefined, onFileOpen: noop })}</>)
    const items = container.querySelectorAll('li')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent('item one')
  })

  it('renders code blocks via markdown', async () => {
    const { container } = render(<>{renderUserContent({ content: '```js\nconst x = 1\n```', meta: undefined, onFileOpen: noop })}</>)
    const pre = container.querySelector('pre')
    expect(pre).toBeInTheDocument()
    // Pierre owns the block's internals and fills them after mount, so assert the
    // rendered TEXT rather than a `<code>` element its markup does not emit.
    await waitFor(() => expect(pre).toHaveTextContent('const x = 1'))
  })

  it('renders plain text without extra wrapping issues', () => {
    const { container } = render(<>{renderUserContent({ content: 'just plain text', meta: undefined, onFileOpen: noop })}</>)
    expect(container).toHaveTextContent('just plain text')
  })

  it('renders image markdown', () => {
    const { container } = render(<>{renderUserContent({ content: '![alt](/path/to/img.png)', meta: undefined, onFileOpen: noop })}</>)
    const img = container.querySelector('img')
    expect(img).toBeInTheDocument()
    // MarkdownRenderer rewrites local paths to /api/file-raw?path=<encoded>
    expect(decodeURIComponent(img?.getAttribute('src') || '')).toContain('/path/to/img.png')
  })

  it('renders file chips for attached files with markdown in surrounding text', () => {
    const content = '[attached_file 1] /home/user/file.ts\ncheck this **bold** text'
    const { container } = render(<>{renderUserContent({ content: content, meta: undefined, onFileOpen: noop })}</>)
    // File chip rendered
    expect(container.querySelector('[title="/home/user/file.ts"]')).toBeInTheDocument()
    // Markdown in remaining text
    expect(container.querySelector('strong')).toHaveTextContent('bold')
  })

  it('renders a file card for a standalone upload and never leaks raw [attached_file token text', () => {
    // Empty-caption upload persists as a standalone token line + meta.files.
    const content = '[attached_file 1] /home/user/uploads/x_CHANGE_PCT.docx'
    const meta = { files: ['/home/user/uploads/x_CHANGE_PCT.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-card][title="/home/user/uploads/x_CHANGE_PCT.docx"]')
    expect(card).toBeInTheDocument()
    expect(card).toHaveTextContent('x_CHANGE_PCT.docx')
    expect(container.textContent).not.toContain('[attached_file')
  })

  it('renders one card per attachment for a multi-file standalone upload', () => {
    const content = [
      '[attached_file 1] /home/user/uploads/a_CHANGE_PCT.docx',
      '[attached_file 2] /home/user/uploads/b_CHANGE_AMT.docx',
      '[attached_file 3] /home/user/uploads/c_MONTHLY_RT.docx',
    ].join('\n')
    const meta = { files: [
      '/home/user/uploads/a_CHANGE_PCT.docx',
      '/home/user/uploads/b_CHANGE_AMT.docx',
      '/home/user/uploads/c_MONTHLY_RT.docx',
    ] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    expect(container.querySelector('[title$="a_CHANGE_PCT.docx"]')).toBeInTheDocument()
    expect(container.querySelector('[title$="b_CHANGE_AMT.docx"]')).toBeInTheDocument()
    expect(container.querySelector('[title$="c_MONTHLY_RT.docx"]')).toBeInTheDocument()
    expect(container.textContent).not.toContain('[attached_file')
  })

  it('calls onFileOpen with the full path when a file card is clicked', () => {
    let opened = ''
    const onOpen = (p: string) => { opened = p }
    const content = '[attached_file 1] /home/user/report.docx'
    const meta = { files: ['/home/user/report.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: onOpen })}</>)
    const card = container.querySelector('[data-sent-attach-card][title="/home/user/report.docx"]') as HTMLElement
    expect(card).toBeInTheDocument()
    card.click()
    expect(opened).toBe('/home/user/report.docx')
  })

  it('lines the file card row up at the end edge, where a sent image sits', () => {
    const content = '![image](/home/user/uploads/shot.png)\n\n[attached_file 1] /home/user/report.docx'
    const meta = { files: ['/home/user/report.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-card][title="/home/user/report.docx"]') as HTMLElement
    expect(card.parentElement).toHaveClass('justify-end')
  })

  it('keeps an inline @-mentioned file as an inline chip, not a block card', () => {
    // Fresh message: caption @-mentions the file inline; meta.files carries the path.
    const content = 'check @report.docx please'
    const meta = { files: ['/home/user/report.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const chip = container.querySelector('.inline-flex[title="/home/user/report.docx"]')
    expect(chip).toBeInTheDocument()
    expect(chip).toHaveTextContent('@report.docx')
    // Not a block card (block card uses flex-col container, not inline-flex).
    expect(container.querySelector('[data-sent-attach-card][title="/home/user/report.docx"]')).not.toBeInTheDocument()
  })

  it('a PUNCTUATED mention still draws its chip -- renderer parity with the widened send boundary (fork Opus review)', () => {
    // The send path accepts `@report.docx,` as a mention (shared
    // leadingMentionBoundary/mentionBoundary contract) and embeds the marker
    // inline, but the renderer's split kept the old whitespace-only pattern:
    // the mention failed the lookahead, rendered as plain text, and because
    // findUnreferencedAttachments (already widened) said "referenced", no
    // card drew either -- the attachment was invisible, where base drew a card.
    const content = 'check @report.docx, please'
    const meta = { files: ['/home/user/report.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const chip = container.querySelector('.inline-flex[title="/home/user/report.docx"]')
    expect(chip).toBeInTheDocument()
    expect(chip).toHaveTextContent('@report.docx')
    expect(container.textContent).toContain(', please')
  })

  it('a WRAPPED file:line mention draws ONE pill carrying its line suffix, the wrapper as text (fork UX review)', () => {
    const content = 'see (@report.docx:42) here'
    const meta = { files: ['/home/user/report.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const chip = container.querySelector('.inline-flex[title="/home/user/report.docx"]')
    expect(chip).toBeInTheDocument()
    // The pill reads as the user typed the reference; only the wrapper is text.
    expect(chip).toHaveTextContent(/^@report\.docx:42$/)
    expect(container.textContent).toBe('see (@report.docx:42) here')
  })

  it('a :line suffix after a sent marker rides inside the pill too', () => {
    const { container } = render(<>{renderUserContent({ content: 'see [attached_file 1] /home/user/report.docx\u200a:42, then', meta: { files: ['/home/user/report.docx'] }, onFileOpen: noop })}</>)
    const chip = container.querySelector('.inline-flex[title="/home/user/report.docx"]')
    expect(chip).toHaveTextContent(/^@report\.docx:42$/)
    expect(container.textContent).toBe('see @report.docx:42, then')
  })

  it('keeps a mentioned file inline when the persisted shape carries BOTH token content and meta.files', () => {
    // This is the real completed-bubble shape the server persists: content is
    // the LLM-facing [attached_file N] token form AND meta.files is present.
    // Regression guard: the file must render as an inline chip, not a card.
    const content = 'this is [attached_file 1] /home/user/triage/hcm-ozone.csv file'
    const meta = { files: ['/home/user/triage/hcm-ozone.csv'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const chip = container.querySelector('.inline-flex[title="/home/user/triage/hcm-ozone.csv"]')
    expect(chip).toBeInTheDocument()
    expect(container.querySelector('[data-sent-attach-card][title="/home/user/triage/hcm-ozone.csv"]')).not.toBeInTheDocument()
    // Surrounding caption text is preserved.
    expect(container.textContent).toContain('this is')
    expect(container.textContent).toContain('file')
    expect(container.textContent).not.toContain('[attached_file')
    // Caption text and chip share ONE inline flow — no block <p> wrapping the
    // text runs (which would break the line around the chip).
    expect(container.querySelector('p')).not.toBeInTheDocument()
  })

  it('resolves a spaced filename losslessly via the token index (not truncated at the space)', () => {
    // meta.files carries the real path with a space; the [attached_file N] token
    // number is the 1-based index into it. The chip target must be the FULL path.
    const content = 'see [attached_file 1] /home/user/Q2 Report.docx here'
    const meta = { files: ['/home/user/Q2 Report.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const chip = container.querySelector('[title="/home/user/Q2 Report.docx"]')
    expect(chip).toBeInTheDocument()
    // The truncated path must NOT appear as a click target.
    expect(container.querySelector('[title="/home/user/Q2"]')).not.toBeInTheDocument()
    expect(container.textContent).not.toContain('[attached_file')
  })

  it('renders exactly one card for a standalone upload (no duplication)', () => {
    const content = 'here is the file\n[attached_file 1] /home/user/data.csv'
    const meta = { files: ['/home/user/data.csv'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    const refs = container.querySelectorAll('[title="/home/user/data.csv"]')
    expect(refs.length).toBe(1)
    expect(container.textContent).not.toContain('[attached_file')
  })

  it('resolves a spaced filename correctly even when an image precedes it (original-list index)', () => {
    // token N=2 must index the ORIGINAL list (image at 0, doc at 1), and the
    // spaced path must resolve in full — not truncate at the space.
    const content = '![image](/home/user/pic.png)\n\nsee [attached_file 2] /home/user/Q2 Report.docx here'
    const meta = { files: ['/home/user/pic.png', '/home/user/Q2 Report.docx'] }
    const { container } = render(<>{renderUserContent({ content: content, meta: meta, onFileOpen: noop })}</>)
    expect(container.querySelector('[title="/home/user/Q2 Report.docx"]')).toBeInTheDocument()
    expect(container.querySelector('[title="/home/user/Q2"]')).not.toBeInTheDocument()
    expect(container.textContent).not.toContain('[attached_file')
  })
})

describe('renderUserContent — multiple images in one message (issue #22401)', () => {
  it('renders every image as an <img>, never the raw ![image] markdown source', () => {
    // The send path joins each staged image into its own producer-form
    // `![image](dest)` line (prepareSendPayload). A sent/replayed message with
    // several of them must draw one <img> per image and leak no raw markdown.
    const content = [
      '![image](/home/user/uploads/a_pasted-image-1.png)',
      '![image](/home/user/uploads/b_pasted-image-2.png)',
      '![image](/home/user/uploads/c_pasted-image-3.png)',
    ].join('\n')
    const { container } = render(<>{renderUserContent({ content: content, meta: undefined, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(3)
    expect(container.textContent).not.toContain('![image]')
  })

  it('renders images AND keeps a trailing caption, with no raw markdown', () => {
    // txt = [imgMd, body].join('\n\n'): images lead, caption follows a blank line.
    const content = [
      '![image](/home/user/uploads/a_pasted-image-1.png)',
      '![image](/home/user/uploads/b_pasted-image-2.png)',
      '',
      'here are the two shots',
    ].join('\n')
    const { container } = render(<>{renderUserContent({ content: content, meta: undefined, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(2)
    expect(container.textContent).not.toContain('![image]')
    expect(container).toHaveTextContent('here are the two shots')
  })

  it('heals a split-pane/member-DM row that carried images only on meta.files', () => {
    // restoreUnreferencedImages re-emits each image meta.files knows about but
    // the text never names, so a row written before the pane serialized
    // attachments as markdown still draws its pictures — never raw text.
    const files = [
      '/home/user/uploads/a_pasted-image-1.png',
      '/home/user/uploads/b_pasted-image-2.png',
      '/home/user/uploads/c_pasted-image-3.png',
    ]
    const { container } = render(<>{renderUserContent({ content: '', meta: { files: files }, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(3)
    expect(container.textContent).not.toContain('![image]')
  })

  it('a broken raw spaced-path image line renders as literal source BEFORE the heal, and as a working <img> AFTER it', () => {
    // Pins the render-boundary contract the HOLD on #22406 asked for: the
    // repair is a real behavior change at the render boundary, not just a
    // string transform asserted in isolation at the helper. A space is not a
    // valid CommonMark destination character unwrapped, so the raw line is
    // genuinely unrenderable before restoreUnreferencedImages runs.
    const p = '/srv/shared data/uploads/ab.png'
    const rawContent = `![image](${p})`

    const before = render(<>{renderUserContent({ content: rawContent, meta: undefined, onFileOpen: noop })}</>)
    expect(before.container.querySelector('img')).not.toBeInTheDocument()
    expect(before.container.textContent).toContain('![image]')
    before.unmount()

    const healedContent = restoreUnreferencedImages(rawContent, { files: [p] })
    const after = render(<>{renderUserContent({ content: healedContent, meta: { files: [p] }, onFileOpen: noop })}</>)
    const img = after.container.querySelector('img')
    expect(img).toBeInTheDocument()
    expect(after.container.textContent).not.toContain('![image]')
    // The healed <img> resolves to the SAME on-disk path, byte-identical.
    const src = img!.getAttribute('src') || ''
    const pathParam = decodeURIComponent(src.replace(/^.*[?&]path=([^&]*).*$/, '$1'))
    expect(pathParam).toBe(p)
  })
})

describe('renderUserContent — image plus a collapsed paste (issue #22401)', () => {
  // A 3+ line paste collapses to a `[ Paste #N ]` chip, which routes the
  // bubble through the inline paste path. The producer's leading image block
  // (`[imgMd, body].join('\n\n')`) must still draw as <img>, not raw markdown.
  const block: PasteBlock = { id: 'p1', seq: 1, lines: 3, content: 'zzq-a\nzzq-b\nzzq-c' }

  it('draws the image and the chip, never the raw ![image] source', () => {
    const content = `![image](/home/user/uploads/a_pasted-image-1.png)\n\nlook\n${formatToken(block)}\nthanks`
    const { container } = render(<>{renderUserContent({ content, meta: { pastes: [block] }, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(1)
    expect(container.textContent).not.toContain('![image]')
    expect(container.querySelector('[data-paste-seq="1"]')).toBeInTheDocument()
    expect(container).toHaveTextContent('look')
    expect(container).toHaveTextContent('thanks')
  })

  it('draws every image when several lead a body that is only the chip', () => {
    const content = [
      '![image](/home/user/uploads/a_pasted-image-1.png)',
      '![image](/home/user/uploads/b_pasted-image-2.png)',
      '',
      formatToken(block),
    ].join('\n')
    const { container } = render(<>{renderUserContent({ content, meta: { pastes: [block] }, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(2)
    expect(container.textContent).not.toContain('![image]')
    expect(container.querySelector('[data-paste-seq="1"]')).toBeInTheDocument()
  })

  it('re-collapses an expanded history row and still draws its image', () => {
    // History replays the EXPANDED text; recollapsePastes restores the chip.
    const content = `![image](/home/user/uploads/a_pasted-image-1.png)\n\nlook\n${block.content}\nthanks`
    const { container } = render(<>{renderUserContent({ content, meta: { pastes: [block] }, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(1)
    expect(container.textContent).not.toContain('![image]')
  })

  it('keeps a replayed paste that itself opens with an image line as one chip', () => {
    // Pasted text (no upload) whose first line is `![image](...)`, replayed
    // expanded: the re-collapse must match the whole paste before any image
    // block is split off, or the chip is lost and the paste renders as markdown.
    const pasted: PasteBlock = { id: 'p2', seq: 1, lines: 4, content: '![image](/home/user/diagram.png)\n\nREADME paragraph\nmore readme' }
    const { container } = render(<>{renderUserContent({ content: pasted.content, meta: { pastes: [pasted] }, onFileOpen: noop })}</>)
    expect(container.querySelector('[data-paste-seq="1"]')).toBeInTheDocument()
    expect(container.querySelector('img')).not.toBeInTheDocument()
  })

  it('leaves an image woven into a sentence beside a chip as text (not producer output)', () => {
    const content = `see ![image](/home/user/x.png) here\n${formatToken(block)}`
    const { container } = render(<>{renderUserContent({ content, meta: { pastes: [block] }, onFileOpen: noop })}</>)
    expect(container.querySelector('img')).not.toBeInTheDocument()
  })
})

describe('renderUserContent — image plus an inline mention (issue #22401 sibling)', () => {
  // An inline @file or @folder/ mention routes the caption through the same
  // plain-span flow as a paste chip, so the leading image block needs the same
  // treatment there.
  it('draws the image beside an inline file mention', () => {
    const content = '![image](/home/user/uploads/a.png)\n\nsee @src/foo.ts please'
    const { container } = render(<>{renderUserContent({ content, meta: { files: ['/home/user/uploads/a.png', '/home/user/proj/src/foo.ts'] }, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(1)
    expect(container.textContent).not.toContain('![image]')
    expect(container).toHaveTextContent('please')
  })

  it('draws the image beside an inline folder mention', () => {
    const content = '![image](/home/user/uploads/a.png)\n\nlook in @src/pages/ please'
    const { container } = render(<>{renderUserContent({ content, meta: { files: ['/home/user/uploads/a.png'], dirs: ['/repo/src/pages'] }, onFileOpen: noop })}</>)
    expect(container.querySelectorAll('img')).toHaveLength(1)
    expect(container.textContent).not.toContain('![image]')
    expect(container).toHaveTextContent('@src/pages/')
  })
})

describe('splitLeadingImageBlock', () => {
  it('peels the producer image block and keeps the body byte-exact', () => {
    expect(splitLeadingImageBlock('![image](/a.png)\n![image](/b.png)\n\n\nbody')).toEqual({ images: '![image](/a.png)\n![image](/b.png)', body: '\nbody' })
  })
  it('returns an empty image part when the content does not lead with one', () => {
    expect(splitLeadingImageBlock('hi ![image](/a.png)')).toEqual({ images: '', body: 'hi ![image](/a.png)' })
  })
  it('handles an images-only message', () => {
    expect(splitLeadingImageBlock('![image](/a.png)')).toEqual({ images: '![image](/a.png)', body: '' })
  })
})
