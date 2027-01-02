import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, fireEvent } from '@testing-library/react'
import MarkdownRenderer, { BasePathCtx } from '../components/MarkdownRenderer'

/**
 * Markdown has no video syntax, so a message references a recording as
 * `![demo](clip.mp4)`. That used to render an <img>, which cannot play a clip
 * (and /api/file-raw refuses a non-image body), so the reader saw the broken-
 * image chip (#14909). A video or audio extension now renders a player: a local
 * file streams from /api/file-stream, and a remote one goes through the same
 * click-to-load gate as a raw-HTML <video>/<audio>.
 */

const LOCAL_VIDEO = '/home/user/project/shots/demo.mp4'
const LOCAL_AUDIO = '/home/user/project/shots/voice.mp3'
const LOCAL_IMAGE = '/home/user/project/shots/settings.png'

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  fetchMock.mockResolvedValue({ status: 404 })
  vi.stubGlobal('fetch', fetchMock)
})

function streamUrl(path: string): string {
  return `/api/file-stream?path=${encodeURIComponent(path)}`
}

describe('markdown media references', () => {
  it('a local video reference renders a player that streams the file, not an <img>', () => {
    const { container } = render(<MarkdownRenderer content={`![Demo recording](${LOCAL_VIDEO})`} />)
    const video = container.querySelector('video')
    expect(video).not.toBeNull()
    expect(video!.getAttribute('src')).toBe(streamUrl(LOCAL_VIDEO))
    expect(video!.hasAttribute('controls')).toBe(true)
    expect(video!.getAttribute('aria-label')).toBe('Demo recording')
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('[data-testid="md-broken-image-chip"]')).toBeNull()
  })

  it('a local video holds a pending box, then the clip\'s own box on every later mount', () => {
    const clip = '/home/user/project/shots/reserve-me.mp4'
    const first = render(<MarkdownRenderer content={`![Demo recording](${clip})`} />)
    const video = first.container.querySelector('video')!
    // Before the metadata arrives a <video> is 300x150 whatever the clip, so
    // it gets the fixed box an unloaded image gets.
    expect(video.style.width).toBe('420px')
    expect(video.style.height).toBe('236px')
    expect(video.className).not.toContain('mc-img-reserve')
    // Only a pressed chat attachment starts itself; a markdown reference never does.
    expect(video.autoplay).toBe(false)
    // The pressed-attachment player's black, letterboxed look stays out of markdown.
    expect(video.className).toContain('bg-bg-elevated')
    expect(video.className).not.toContain('bg-black')

    Object.defineProperty(video, 'videoWidth', { configurable: true, value: 1280 })
    Object.defineProperty(video, 'videoHeight', { configurable: true, value: 720 })
    fireEvent.loadedMetadata(video)
    expect(video.className).toContain('mc-img-reserve')
    expect(video.style.getPropertyValue('--mc-img-w')).toBe('1280')
    expect(video.style.getPropertyValue('--mc-img-h')).toBe('720')
    expect(video.style.height).toBe('')
    first.unmount()

    // A virtualized row mounts its clip again each time it scrolls back in.
    const again = render(<MarkdownRenderer content={`![Demo recording](${clip})`} />).container.querySelector('video')!
    expect(again.className).toContain('mc-img-reserve')
    expect(again.style.getPropertyValue('--mc-img-w')).toBe('1280')
    expect(again.style.getPropertyValue('--mc-img-h')).toBe('720')
    expect(again.style.height).toBe('')
  })

  it('a local video whose metadata reports no picture size falls back to its natural size', () => {
    const clip = '/home/user/project/shots/sound-only.mp4'
    const { container } = render(<MarkdownRenderer content={`![Voice memo](${clip})`} />)
    const video = container.querySelector('video')!
    expect(video.style.height).toBe('236px')
    fireEvent.loadedMetadata(video)
    expect(video.className).not.toContain('mc-img-reserve')
    expect(video.style.width).toBe('')
    expect(video.style.height).toBe('')
  })

  it.each([
    ['a non-ASCII name', '/home/user/shots/演示-前后.mp4'],
    ['a name with brackets', '/home/user/shots/clip[1].mp4'],
    ['a bare percent sign', '/home/user/shots/100%.mp4'],
    ['a typed %XX beside a non-ASCII character', '/home/user/shots/演示%20copy.mp4'],
    ['a typed non-ASCII %XX', '/home/user/shots/%E6%BC%94.mp4'],
  ])('streams the file as named: %s', (_what, path) => {
    const { container } = render(<MarkdownRenderer content={`![Demo](${path})`} />)
    expect(container.querySelector('video')?.getAttribute('src')).toBe(streamUrl(path))
  })

  it('reads a non-ASCII name from a reference definition and from an image', () => {
    const { container } = render(
      <MarkdownRenderer content={'![Clip][c] ![Shot](/home/user/shots/演示.png)\n\n[c]: /home/user/shots/演示%20copy.mp4'} />,
    )
    expect(container.querySelector('video')?.getAttribute('src')).toBe(streamUrl('/home/user/shots/演示%20copy.mp4'))
    expect(container.querySelector('img')?.getAttribute('src'))
      .toBe(`/api/file-raw?path=${encodeURIComponent('/home/user/shots/演示.png')}`)
  })

  it.each([
    ['a reference image whose alt holds a link', '![Clip from [notes](notes.md)][c]\n\n[c]: /home/user/shots/demo%20copy.mp4'],
    ['an image inside a link', '[![Clip](/home/user/shots/demo%20copy.mp4)](notes.md)'],
    ['an image with a title', '![Clip](/home/user/shots/demo%20copy.mp4 "Demo")'],
  ])('keeps a typed %XX: %s', (_what, content) => {
    const { container } = render(<MarkdownRenderer content={content} />)
    expect(container.querySelector('video')?.getAttribute('src')).toBe(streamUrl('/home/user/shots/demo%20copy.mp4'))
  })

  it('decodes a non-ASCII character next to a typed %XX that is not UTF-8', () => {
    const { container } = render(<MarkdownRenderer content={'![Clip](/home/user/clips/café%80.mp4)'} />)
    expect(container.querySelector('video')?.getAttribute('src')).toBe(streamUrl('/home/user/clips/café%80.mp4'))
  })

  it('an encoded backslash is never decoded into a UNC path', () => {
    const { container } = render(<MarkdownRenderer content={'![Clip](/\\\\host/演示.mp4)'} />)
    expect(container.querySelector('video')?.getAttribute('src')).toBe(streamUrl('/%5Chost/演示.mp4'))
  })

  it('a local audio reference renders an audio player', () => {
    const { container } = render(<MarkdownRenderer content={`![voice note](${LOCAL_AUDIO})`} />)
    const audio = container.querySelector('audio')
    expect(audio).not.toBeNull()
    expect(audio!.getAttribute('src')).toBe(streamUrl(LOCAL_AUDIO))
    expect(container.querySelector('img')).toBeNull()
  })

  // A width of its own, capped by the box: a percentage width resolves to 0 in
  // a box that fits its content, such as a crewmate's reply bubble.
  it('a local audio player has a width of its own, capped by its box', () => {
    const { container } = render(<MarkdownRenderer content={`![voice note](${LOCAL_AUDIO})`} />)
    const audio = container.querySelector('audio')!
    expect(audio).toHaveClass('w-[28rem]', 'max-w-full')
    expect(audio).not.toHaveClass('w-full')
  })

  it('an image reference still renders an image', () => {
    const { container } = render(<MarkdownRenderer content={`![Settings page](${LOCAL_IMAGE})`} />)
    expect(container.querySelector('img')).not.toBeNull()
    expect(container.querySelector('video')).toBeNull()
  })

  it('a remote video waits behind the click-to-load gate and fetches nothing first', () => {
    const { container, getByText } = render(
      <MarkdownRenderer content={'![clip](https://media.example/clips/demo.mp4)'} />,
    )
    expect(container.querySelector('video')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    getByText('External video blocked — click to load')
    fireEvent.click(container.querySelector('button')!)
    const video = container.querySelector('video')
    expect(video).not.toBeNull()
    expect(video!.getAttribute('src')).toBe('https://media.example/clips/demo.mp4')
  })

  it('an approved remote clip that fails names a media failure and probes nothing', async () => {
    const { container, findByText, getByTestId } = render(
      <MarkdownRenderer content={'![clip](https://media.example/clips/gone.mp4)'} />,
    )
    fireEvent.click(container.querySelector('button')!)
    fireEvent.error(container.querySelector('video')!)
    await findByText('Media failed to load')
    expect(getByTestId('md-broken-image-chip')).toBeTruthy()
    expect(container.querySelector('video')).toBeNull()
    // A HEAD to the host would be a second fetch the reader never approved.
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('a media extension in a query string does not make an image a video', () => {
    const { container } = render(
      <MarkdownRenderer content={'![chart](https://media.example/chart.png?format=.mp4)'} />,
    )
    expect(container.querySelector('video')).toBeNull()
  })

  it('a local clip that fails to load names a media failure and probes the stream route', async () => {
    const { container, findByText } = render(
      <MarkdownRenderer content={`![Demo recording](${LOCAL_VIDEO})`} />,
    )
    fireEvent.error(container.querySelector('video')!)
    await findByText('Media file no longer exists')
    expect(fetchMock).toHaveBeenCalledWith(streamUrl(LOCAL_VIDEO), { method: 'HEAD' })
  })
})

describe('root-relative media in a previewed file', () => {
  it('walks the same candidates as an image before naming a failure', async () => {
    // `/assets/demo.mp4` in /repo/notes/readme.md: the absolute path first,
    // then the directories above the file, as an image does.
    const { container, findByText } = render(
      <BasePathCtx.Provider value="/repo/notes/readme.md">
        <MarkdownRenderer content={'![demo](/assets/demo.mp4)'} />
      </BasePathCtx.Provider>,
    )
    const tried: string[] = []
    for (const expected of ['/assets/demo.mp4', '/repo/notes/assets/demo.mp4', '/repo/assets/demo.mp4']) {
      const video = container.querySelector('video')
      expect(video).not.toBeNull()
      expect(video!.getAttribute('src')).toBe(streamUrl(expected))
      tried.push(expected)
      fireEvent.error(video!)
    }
    expect(tried).toHaveLength(3)
    await findByText('Media file no longer exists')
    expect(container.querySelector('video')).toBeNull()
  })

  it('plays a clip found at a later candidate', () => {
    const { container } = render(
      <BasePathCtx.Provider value="/repo/notes/readme.md">
        <MarkdownRenderer content={'![demo](/assets/demo.mp4)'} />
      </BasePathCtx.Provider>,
    )
    fireEvent.error(container.querySelector('video')!)
    const video = container.querySelector('video')
    expect(video!.getAttribute('src')).toBe(streamUrl('/repo/notes/assets/demo.mp4'))
    expect(container.querySelector('[data-testid="md-broken-image-chip"]')).toBeNull()
  })
})

describe('relative media in a previewed file resolves beside the file', () => {
  function rawUrl(path: string): string {
    return `/api/file-raw?path=${encodeURIComponent(path)}`
  }

  function srcIn(basePath: string, content: string): string {
    const { container } = render(
      <BasePathCtx.Provider value={basePath}>
        <MarkdownRenderer content={content} />
      </BasePathCtx.Provider>,
    )
    const img = container.querySelector('img')
    expect(img).not.toBeNull()
    return img!.getAttribute('src') || ''
  }

  it.each([
    ['img.png', 'C:\\work\\notes/img.png'],
    ['images/b.png', 'C:\\work\\notes/images/b.png'],
    ['../up.png', 'C:\\work\\notes/../up.png'],
  ])('a Windows file path drops its own name for %s', (ref, expected) => {
    // The file explorer hands over the native path, so the file name follows a `\`.
    expect(srcIn('C:\\work\\notes\\a.md', `![x](${ref})`)).toBe(rawUrl(expected))
  })

  it('a POSIX file path keeps a backslash as part of a folder name', () => {
    expect(srcIn('/repo/no\\tes/a.md', '![x](img.png)')).toBe(rawUrl('/repo/no\\tes/img.png'))
  })
})
