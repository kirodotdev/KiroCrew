import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { FileCard } from '../components/FileCard'
import { i18nT } from '../i18n/t'

describe('FileCard', () => {
  it('renders audio player for audio/mpeg', () => {
    render(<FileCard file={{ filename: 'standup.mp3', content_type: 'audio/mpeg', description: 'Daily standup' }} />)
    expect(screen.getByText('standup.mp3')).toBeInTheDocument()
    expect(screen.getByText(/Daily standup/)).toBeInTheDocument()
    const audio = document.querySelector('audio')
    expect(audio).toBeInTheDocument()
    expect(audio?.src).toContain('/api/outbox/standup.mp3')
  })

  it('renders video player for video/mp4', () => {
    render(<FileCard file={{ filename: 'clip.mp4', content_type: 'video/mp4' }} />)
    expect(screen.getByText('clip.mp4')).toBeInTheDocument()
    const video = document.querySelector('video')
    expect(video).toBeInTheDocument()
    expect(video?.src).toContain('/api/outbox/clip.mp4')
  })

  it('holds a 16:9 box for a video it has not seen, then the clip\'s own ratio on every later mount', () => {
    const file = { filename: 'reserve-me.mp4', content_type: 'video/mp4' }
    const first = render(<FileCard file={file} />)
    const video = first.container.querySelector('video')!
    // Before the metadata arrives a <video> is 150px tall whatever the clip.
    expect(video.className).toContain('aspect-video')
    expect(video.style.aspectRatio).toBe('')

    Object.defineProperty(video, 'videoWidth', { configurable: true, value: 720 })
    Object.defineProperty(video, 'videoHeight', { configurable: true, value: 1280 })
    fireEvent.loadedMetadata(video)
    expect(video.className).not.toContain('aspect-video')
    expect(Number.parseFloat(video.style.aspectRatio)).toBeCloseTo(720 / 1280)
    first.unmount()

    // A virtualized row mounts its card again each time it scrolls back in.
    const again = render(<FileCard file={file} />).container.querySelector('video')!
    expect(again.className).not.toContain('aspect-video')
    expect(Number.parseFloat(again.style.aspectRatio)).toBeCloseTo(720 / 1280)
  })

  it('takes the player\'s natural size when the metadata reports no picture size', () => {
    const { container } = render(<FileCard file={{ filename: 'audio-only.mp4', content_type: 'video/mp4' }} />)
    const video = container.querySelector('video')!
    expect(video.className).toContain('aspect-video')
    // A `video/*` file with no picture: an empty 16:9 box would be taller than
    // the player the card shows for it without one.
    fireEvent.loadedMetadata(video)
    expect(video.className).not.toContain('aspect-video')
    expect(video.style.aspectRatio).toBe('')
  })

  it('keeps long descriptions on their own wrapping line', () => {
    const description = 'A long description that should remain readable instead of disappearing behind the metadata row'
    render(<FileCard file={{ filename: 'report.pdf', content_type: 'application/pdf', size: 2048, description }} />)
    const line = screen.getByText(description)
    expect(line).toHaveClass('break-words')
    expect(line).not.toHaveClass('truncate')
  })

  it('keeps the whole PDF card as a Save link that asks for an attachment', () => {
    render(<FileCard file={{ filename: 'report.pdf', content_type: 'application/pdf', size: 2048 }} />)
    expect(screen.getByText('report.pdf')).toBeInTheDocument()
    // `fmtBytes` is SI (1000-based) and locale-formatted, so 2048 B is 2 kB and not
    // the old hand-rolled "2.0 KB" — which divided by 1024 while labelling the result
    // KB, i.e. printed kibibytes under a kilobyte label. Matched with a
    // whitespace-insensitive matcher rather than a literal: `fmtUnit` asks CLDR for
    // the `narrow` form and promotes any plain space to U+00A0, and the separator
    // CLDR chooses differs per locale and can change across ICU versions.
    // The meta line joins type · size, so match the size as a segment of that
    // line rather than as the whole element text.
    expect(screen.getByText((content) => /^PDF\s*·\s*2\s*kB$/.test(content.replace(/\u00a0/g, ' ')))).toBeInTheDocument()
    expect(screen.getByTestId('file-card-glyph').dataset.family).toBe('document')
    const save = document.querySelector('a[download]')
    expect(save).toBeInTheDocument()
    // The server only answers `attachment` for an inline type when asked, and a
    // browser that drops the `download` attribute follows that header.
    expect(save?.getAttribute('href')).toBe('/api/outbox/report.pdf?download=1')
    expect(save?.getAttribute('download')).toBe('report.pdf')
    expect(save).toHaveAccessibleName(/Save/)
    expect(document.querySelectorAll('a[download]')).toHaveLength(1)
    expect(screen.getByText('report.pdf').closest('a[download]')).toBe(save)
  })

  it('keeps the whole card of any other non-media file as the download link', () => {
    render(<FileCard file={{ filename: 'notes.zip', content_type: 'application/zip' }} />)
    const link = document.querySelector('a[download]')
    expect(link?.getAttribute('href')).toBe('/api/outbox/notes.zip?download=1')
    expect(screen.getByText('notes.zip').closest('a[download]')).toBe(link)
    expect(link).toHaveAccessibleName(/Save/)
  })

  it('opens any non-media file in the side panel when the host wires onFileOpen, with Save kept separate', () => {
    for (const [filename, content_type] of [['report.pdf', 'application/pdf'], ['notes.zip', 'application/zip'], ['logo.svg', 'image/svg+xml']]) {
      const onFileOpen = vi.fn()
      const path = `/home/u/.kiro/crew/workspace/outbox/${filename}`
      const { unmount } = render(<FileCard file={{ filename, content_type, path }} onFileOpen={onFileOpen} />)
      const open = screen.getByTestId('file-card-open')
      expect(open.tagName).toBe('BUTTON')
      // Save is a sibling control, never nested in the Open button.
      const save = document.querySelector('a[download]')!
      expect(open.contains(save)).toBe(false)
      expect(save).toHaveAccessibleName(`${i18nT('components.fileCard.save')} ${filename}`)
      expect(save.textContent?.trim()).toBe(i18nT('components.fileCard.save'))
      expect(save.getAttribute('href')).toBe(`/api/outbox/${filename}?download=1`)
      fireEvent.click(open)
      expect(onFileOpen).toHaveBeenCalledWith(path)
      fireEvent.click(save)
      expect(onFileOpen).toHaveBeenCalledTimes(1)
      unmount()
    }
  })

  it('names each Save link independently when several cards are rendered', () => {
    const filenames = ['first.pdf', 'second.pdf']
    render(<>{filenames.map(filename => (
      <FileCard key={filename} file={{ filename, path: `/outbox/${filename}` }} onFileOpen={vi.fn()} />
    ))}</>)
    for (const filename of filenames) {
      expect(screen.getByRole('link', { name: `${i18nT('components.fileCard.save')} ${filename}` }))
        .toHaveAttribute('download', filename)
    }
  })

  it('stays a download card when the record carries no path or the host has no side panel', () => {
    const a = render(<FileCard file={{ filename: 'old.pdf', content_type: 'application/pdf' }} onFileOpen={vi.fn()} />)
    expect(screen.queryByTestId('file-card-open')).not.toBeInTheDocument()
    expect(screen.getByText('old.pdf').closest('a[download]')).not.toBeNull()
    a.unmount()
    render(<FileCard file={{ filename: 'new.pdf', content_type: 'application/pdf', path: '/o/new.pdf' }} />)
    expect(screen.queryByTestId('file-card-open')).not.toBeInTheDocument()
    expect(screen.getByText('new.pdf').closest('a[download]')).not.toBeNull()
  })

  it('draws the type glyph in the same 40px box as an attachment tile', () => {
    render(<FileCard file={{ filename: 'sheet.xlsx' }} />)
    const glyph = screen.getByTestId('file-card-glyph')
    expect(glyph).toHaveClass('size-10', 'bg-bg-hover', 'text-ok')
    expect(glyph.dataset.family).toBe('spreadsheet')
  })

  it('points the Save of a media card at the attachment URL and the player at the inline one', () => {
    render(<FileCard file={{ filename: 'clip.mp4', content_type: 'video/mp4' }} />)
    expect(document.querySelector('a[download]')?.getAttribute('href')).toBe('/api/outbox/clip.mp4?download=1')
    expect(document.querySelector('video')?.getAttribute('src')).toBe('/api/outbox/clip.mp4')
  })

  it('renders download link when no content_type', () => {
    render(<FileCard file={{ filename: 'data.bin' }} />)
    expect(screen.getByText('data.bin')).toBeInTheDocument()
    expect(screen.getByTestId('file-card-glyph').dataset.family).toBe('unknown')
    expect(document.querySelector('a[download]')).toBeInTheDocument()
    expect(document.querySelector('audio')).not.toBeInTheDocument()
    expect(document.querySelector('video')).not.toBeInTheDocument()
  })

  it('picks the family from the extension when the MIME is opaque', () => {
    render(<FileCard file={{ filename: 'deploy-key.pem', content_type: 'application/octet-stream' }} />)
    expect(screen.getByTestId('file-card-glyph').dataset.family).toBe('key')
    expect(document.querySelector('a[download]')).toBeInTheDocument()
  })

  it('renders audio player for audio/ogg', () => {
    render(<FileCard file={{ filename: 'track.ogg', content_type: 'audio/ogg' }} />)
    expect(document.querySelector('audio')).toBeInTheDocument()
  })

  it('renders video player for video/webm', () => {
    render(<FileCard file={{ filename: 'demo.webm', content_type: 'video/webm' }} />)
    expect(document.querySelector('video')).toBeInTheDocument()
  })

  it('encodes filename in URL', () => {
    render(<FileCard file={{ filename: 'my file (1).mp3', content_type: 'audio/mpeg' }} />)
    const audio = document.querySelector('audio')
    expect(audio?.src).toContain('my%20file%20(1).mp3')
  })

  it('renders inline image for image/png', () => {
    render(<FileCard file={{ filename: 'screenshot.png', content_type: 'image/png', description: 'A screenshot' }} />)
    expect(screen.getByText('screenshot.png')).toBeInTheDocument()
    expect(screen.getByText(/A screenshot/)).toBeInTheDocument()
    const img = document.querySelector('img')
    expect(img).toBeInTheDocument()
    expect(img?.src).toContain('/api/outbox/screenshot.png')
    expect(img?.alt).toBe('A screenshot')
  })
})
