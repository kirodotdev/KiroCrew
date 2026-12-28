import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, it, expect } from 'vitest'
import { fireEvent, render, waitFor } from '@testing-library/react'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { rememberImageDims } from '../utils/imageDims'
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

  const press = (container: HTMLElement) => fireEvent.click(container.querySelector('[data-sent-attach-press]')!)

  it('draws a sent video as a press-to-play card with no media element until pressed', () => {
    const path = '/home/user/uploads/x_Screen_Recording.mov'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-press="video"]')
    expect(card).not.toBeNull()
    // One card: the name and type are one line at the bottom, with no
    // second file-icon tile beside them.
    const line = card!.querySelector('[data-sent-attach-press-name]')!
    expect(line.textContent).toBe('x_Screen_Recording.movMOV')
    expect(line.className).toContain('whitespace-nowrap')
    // The only icon is the play glyph inside the one centred disc.
    expect(card!.querySelectorAll('svg')).toHaveLength(1)
    expect(card!.getAttribute('aria-label')).toBe(`Play ${path}`)
    expect(container.querySelector('video')).toBeNull()
    expect(container.querySelector('[data-sent-attach-card]')).toBeNull()
  })

  it('pressing the card mounts the player in place and starts it', () => {
    // Its own path: this test teaches the module-wide size cache a size.
    const path = '/home/user/uploads/press_Screen_Recording.mov'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    press(container)
    const video = container.querySelector('[data-sent-attach-media="video"] video') as HTMLVideoElement
    expect(video).not.toBeNull()
    expect(video.getAttribute('src')).toBe(`/api/file-stream?path=${encodeURIComponent(path)}`)
    expect(video.getAttribute('preload')).toBe('metadata')
    expect(video.autoplay).toBe(true)
    // The player takes the focus the pressed button had.
    expect(document.activeElement).toBe(video)
    // The player takes the card's box, black like a player, until the clip's
    // real size (here 2972x1516, not 16:9) arrives; then the box is the
    // clip's own, so the picture fills the frame edge to edge.
    expect(video.style.getPropertyValue('--mc-img-w')).toBe('240')
    expect(video.style.getPropertyValue('--mc-img-h')).toBe('135')
    // In place on iPhone Safari, not fullscreen.
    expect(video.hasAttribute('playsinline')).toBe(true)
    expect(video.getAttribute('webkit-playsinline')).toBe('true')
    expect(video.className).toContain('bg-black')
    expect(video.className).not.toContain('bg-bg-elevated')
    Object.defineProperty(video, 'videoWidth', { value: 2972 })
    Object.defineProperty(video, 'videoHeight', { value: 1516 })
    fireEvent.loadedMetadata(video)
    const after = container.querySelector('[data-sent-attach-media="video"] video') as HTMLVideoElement
    expect(after.style.height).toBe('')
    expect(after.style.getPropertyValue('--mc-img-w')).toBe('2972')
    expect(after.style.getPropertyValue('--mc-img-h')).toBe('1516')
    expect(after.className).toContain('mc-img-reserve')
    expect(container.querySelector('[data-sent-attach-press]')).toBeNull()
  })

  it('a sound-only clip keeps the card box after its 0x0 metadata', () => {
    const path = '/home/user/uploads/sound_only.mp4'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    press(container)
    const video = container.querySelector('[data-sent-attach-media="video"] video') as HTMLVideoElement
    Object.defineProperty(video, 'videoWidth', { value: 0 })
    Object.defineProperty(video, 'videoHeight', { value: 0 })
    fireEvent.loadedMetadata(video)
    const after = container.querySelector('[data-sent-attach-media="video"] video') as HTMLVideoElement
    expect(after.style.getPropertyValue('--mc-img-w')).toBe('240')
    expect(after.style.getPropertyValue('--mc-img-h')).toBe('135')
  })

  it('a card for a clip of known size takes the drawn size, and the player keeps it', () => {
    const path = '/home/user/uploads/small_clip.mp4'
    rememberImageDims(`/api/file-stream?path=${encodeURIComponent(path)}`, 160, 90)
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-press="video"]') as HTMLElement
    // 160x90 is drawn 90 px tall: too short for the name under the play
    // button, so the card is one row, 240 px wide and the drawn 90 px tall.
    expect(card.querySelector('[data-sent-attach-press-name]')).toBeNull()
    expect(card.className).toContain('w-[240px] max-w-full')
    expect(card.style.height).toBe('90px')
    press(container)
    const video = container.querySelector('[data-sent-attach-media="video"] video') as HTMLVideoElement
    expect(video.style.getPropertyValue('--mc-img-w')).toBe('160')
    expect(video.style.getPropertyValue('--mc-img-h')).toBe('90')
  })

  it('a tiny clip of known size still draws a one-row card wide enough for its name', () => {
    const path = '/home/user/uploads/tiny_clip.mp4'
    rememberImageDims(`/api/file-stream?path=${encodeURIComponent(path)}`, 64, 64)
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-press="video"]') as HTMLElement
    // Not the clip's 64x64 box: 240 px wide (capped at the pane) and the
    // clip's drawn 64 px tall (the floor is the audio card's 54 px).
    expect(card.style.getPropertyValue('--mc-img-w')).toBe('')
    expect(card.className).toContain('w-[240px] max-w-full')
    expect(card.style.height).toBe('64px')
    expect(card.textContent).toContain('tiny_clip.mp4')
  })

  it('a one-row card is never shorter than the audio card', () => {
    const path = '/home/user/uploads/flat_clip.mp4'
    rememberImageDims(`/api/file-stream?path=${encodeURIComponent(path)}`, 240, 40)
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-press="video"]') as HTMLElement
    expect(card.style.height).toBe('54px')
  })

  it('a portrait clip of known size keeps a visible play icon on its card', () => {
    const path = '/home/user/uploads/portrait_clip.mov'
    rememberImageDims(`/api/file-stream?path=${encodeURIComponent(path)}`, 1080, 1440)
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-press="video"]') as HTMLElement
    // 3:4 is drawn 135x180: the two-row card, and its icon only shrinks.
    expect(card.querySelector('[data-sent-attach-press-name]')).not.toBeNull()
    const icon = card.querySelector('svg')!.parentElement as HTMLElement
    expect(icon.className).not.toMatch(/(^|\s)\S*:hidden(\s|$)/)
    expect(icon.className).toContain('@max-[200px]:size-8')
  })

  it('a compact reserved box carries the 240 px limit in its width, so the bubble hugs the clip', () => {
    // jsdom runs no layout: pin the rule. A percentage max-width does not
    // count when the bubble sizes to its content, so the limit must be in
    // the width itself.
    const css = readFileSync(join(__dirname, '..', 'styles', 'content-fit.css'), 'utf8')
    const rule = css.match(/\.mc-img-reserve-compact\s*\{([^}]*)\}/)
    expect(rule).not.toBeNull()
    expect(rule![1]).toMatch(/width:\s*min\([^;]*240px\s*\)/)
  })

  it('draws a sent audio file as a press-to-play card, then an <audio> on press', () => {
    const path = '/home/user/uploads/x_voice.m4a'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    expect(container.querySelector('[data-sent-attach-press="audio"]')).not.toBeNull()
    expect(container.querySelector('audio')).toBeNull()
    press(container)
    expect((container.querySelector('[data-sent-attach-media="audio"] audio') as HTMLAudioElement).autoplay).toBe(true)
  })

  it('falls back to the file card when the browser cannot play the attachment', () => {
    const path = '/home/user/uploads/x_hevc.mov'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    press(container)
    fireEvent.error(container.querySelector('video')!)
    expect(container.querySelector('video')).toBeNull()
    expect(container.querySelector('[data-sent-attach-press]')).toBeNull()
    expect(container.querySelector(`[data-sent-attach-card][title="${path}"]`)).not.toBeNull()
  })

  it('a failed player that held the focus hands it to the file card that replaces it', () => {
    const path = '/home/user/uploads/focus_hevc.mov'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    press(container)
    const video = container.querySelector('video')!
    expect(document.activeElement).toBe(video)
    fireEvent.error(video)
    expect(document.activeElement).toBe(container.querySelector(`[data-sent-attach-card][title="${path}"]`))
  })

  it('a failed player that held the focus hands it to the inert card when the host opens no files', () => {
    const path = '/home/user/uploads/focus_inert.mov'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] } })}</>)
    press(container)
    const video = container.querySelector('video')!
    expect(document.activeElement).toBe(video)
    fireEvent.error(video)
    const card = container.querySelector('[data-sent-attach-card]') as HTMLElement
    expect(document.activeElement).toBe(card)
    expect(card.getAttribute('tabindex')).toBe('-1')
  })

  it('a peer\'s attachment in the crew window keeps the file card: its path is not on this machine', () => {
    const path = '/home/user/uploads/x_peer_clip.mov'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, remoteFiles: true })}</>)
    expect(container.querySelector('[data-sent-attach-press]')).toBeNull()
    expect(container.querySelector('video')).toBeNull()
    expect(container.querySelector('[data-sent-attach-card]')).not.toBeNull()
  })

  it('the press card fits a pane narrower than 240 px and keeps the clip\'s aspect', () => {
    const path = '/home/user/uploads/narrow_clip.mov'
    const { container } = render(<>{renderUserContent({ content: `[attached_file 1] ${path}`, meta: { files: [path] }, onFileOpen: noop })}</>)
    const card = container.querySelector('[data-sent-attach-press="video"]') as HTMLElement
    // The reserved box (aspect-ratio from --mc-img-w/h) under a 100% cap.
    expect(card.className).toContain('mc-img-reserve')
    expect(card.className).toContain('max-w-[min(240px,100%)]')
    expect(card.style.width).toBe('')
    expect(card.style.height).toBe('')
    press(container)
    expect((container.querySelector('video') as HTMLElement).className).toContain('max-w-[min(240px,100%)]')
  })

  it('a pressed or failed attachment does not carry its state to the next file drawn in its slot', () => {
    const bad = '/home/user/uploads/x_hevc.mov'
    const good = '/home/user/uploads/x_h264.mov'
    const view = (p: string) => <>{renderUserContent({ content: `[attached_file 1] ${p}`, meta: { files: [p] }, onFileOpen: noop })}</>
    const { container, rerender } = render(view(bad))
    press(container)
    fireEvent.error(container.querySelector('video')!)
    rerender(view(good))
    expect(container.querySelector('[data-sent-attach-press="video"]')).not.toBeNull()
    expect(container.querySelector('video')).toBeNull()
  })

  it('draws a press card for an attachment the caption never names in a message that also holds a paste', () => {
    const block: PasteBlock = { id: 'p1', seq: 1, lines: 3, content: 'zzq-a\nzzq-b\nzzq-c' }
    const path = '/home/user/uploads/x_clip.mp4'
    const { container } = render(<>{renderUserContent({ content: `look\n${formatToken(block)}\nthanks`, meta: { pastes: [block], files: [path] }, onFileOpen: noop })}</>)
    expect(container.querySelector('[data-sent-attach-press="video"]')).not.toBeNull()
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
