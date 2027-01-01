/** What a Bot drew stands in a frame that runs, loads and opens nothing. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { api } from '../api/client'
import type { CardLook } from '../api/decisionCards'
import { MINT_PENDING_CEILING_MS } from '../hooks/useSandboxDoc'
import { FRAME_ALIVE_MESSAGE_TYPE } from '../lib/widgetSrcdoc'
import { renderWithProviders } from '../test/helpers'
import { CardArt, CardFrame, pageWords } from './CardFrame'
import { cappedSvg } from './cardPaint'

const LOOK: CardLook = { surface: '#121417', ink: '#f4efe2', muted: '#b3ac9b', accent: '#f6c343' }
// What the gateway refuses at open, as if it had not.
const HOSTILE = '<p>Up a third.</p><script>parent.postMessage("x","*")</script><img src="x" onerror="alert(1)"><a href="https://example.com">out</a><form action="https://example.com"><button>go</button></form>'

describe('CardFrame', () => {
  let mint: ReturnType<typeof vi.spyOn<typeof api, 'sandboxDocUrl'>>
  beforeEach(() => { mint = vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/one' }) })
  afterEach(() => { vi.restoreAllMocks() })
  const doc = () => new DOMParser().parseFromString(mint.mock.calls[0][0] as string, 'text/html')
  const show = (html: string, look: CardLook | null = LOOK) => renderWithProviders(<CardFrame html={html} look={look} title="Ship it?" />)

  it('is a frame of its own origin that takes no press and no focus, named by the question', async () => {
    show('<p>Up a third.</p>')
    const frame = await screen.findByTitle('Ship it?')
    expect(frame.getAttribute('sandbox')!.split(' ')).toEqual(['allow-scripts'])
    expect(frame).toHaveAttribute('tabindex', '-1')
    expect(frame.className).toContain('pointer-events-none')
  })

  it('lets no script of the page run and nothing load: its policy names no address', async () => {
    show(HOSTILE)
    await waitFor(() => expect(mint).toHaveBeenCalled())
    const policy = doc().querySelector('meta[http-equiv="Content-Security-Policy"]')!.getAttribute('content')!
    const rules = Object.fromEntries(policy.split(';').map(r => r.trim().split(/\s+/)).filter(r => r[0]).map(([name, ...to]) => [name, to]))
    expect(rules['default-src']).toEqual(["'none'"])
    expect(rules['script-src'].every(s => s.startsWith("'nonce-"))).toBe(true)
    expect(policy).not.toMatch(/https?:|unsafe-eval|\*/)
    const nonce = rules['script-src'][0].slice("'nonce-".length, -1)
    // The page's own script carries no nonce, so the policy stops it, as it stops an inline handler.
    const own = [...doc().querySelectorAll('script')].filter(s => s.textContent!.includes('postMessage("x"'))
    expect(own.every(s => s.getAttribute('nonce') !== nonce)).toBe(true)
  })

  it('leaves out what could name a host to look up: another frame, a plugin, a link', async () => {
    show('<p>Up.</p><iframe srcdoc="<link rel=dns-prefetch href=//x.example>"></iframe><object data="//x.example"></object><embed src="//x.example"><a href="//x.example">out</a>')
    await waitFor(() => expect(mint).toHaveBeenCalled())
    expect(doc().querySelectorAll('iframe, object, embed, a, link')).toHaveLength(0)
    expect(doc().body.textContent).toContain('Up.')
  })

  it('gives the page its card\u2019s four colours and holds it still', async () => {
    show('<p>x</p>')
    await waitFor(() => expect(mint).toHaveBeenCalled())
    const css = [...doc().querySelectorAll('style')].map(s => s.textContent).join('')
    for (const c of Object.entries(LOOK)) expect(css).toContain(`--${c[0]}:${c[1]}`)
    expect(css).toContain('animation:none!important')
  })

  const tell = (source: unknown, data: object) => act(() => {
    const e = new MessageEvent('message', { data })
    Object.defineProperty(e, 'source', { value: source })
    window.dispatchEvent(e)
  })
  const say = (source: unknown, height: number) => tell(source, { type: 'mc-widget-height', height })

  it('is measured and shown by its answer to the ping, which also comes off the screen, before a switch brings it in', async () => {
    show('<p>x</p>')
    const frame = await screen.findByTitle<HTMLIFrameElement>('Ship it?')
    const holder = screen.getByTestId('decision-card-drawing')
    tell(window, { type: FRAME_ALIVE_MESSAGE_TYPE, height: 75 })
    expect(frame.style.opacity).toBe('0')
    tell(frame.contentWindow, { type: FRAME_ALIVE_MESSAGE_TYPE, height: 75 })
    expect(frame.style.opacity).toBe('1')
    expect(holder.style.height).toBe('75px')
    expect(holder).toHaveAttribute('data-art-ready')
  })

  // The recording of 12-27: "404: Not Found" stood where the picture of a card belongs.
  it('shows its page only: a load alone shows nothing, and its address loaded again hides it and asks for a new one at once', async () => {
    show('<p>x</p>')
    const frame = await screen.findByTitle<HTMLIFrameElement>('Ship it?')
    fireEvent.load(frame)
    expect(frame.style.opacity).toBe('0')
    say(frame.contentWindow, 200)
    expect(frame.style.opacity).toBe('1')
    expect(mint).toHaveBeenCalledOnce()
    vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/two' })
    // The card changed its place in the row: the browser loads the spent address.
    fireEvent.load(frame)
    expect(frame.style.opacity).toBe('0')
    await waitFor(() => expect(mint).toHaveBeenCalledTimes(2))
    await act(async () => {})
    fireEvent.load(frame)
    expect(frame.style.opacity).toBe('0')
    say(frame.contentWindow, 200)
    expect(frame.style.opacity).toBe('1')
    expect(mint).toHaveBeenCalledTimes(2)
  })

  it('takes the height its page says, from that page only, and then says it is drawn', async () => {
    show('<p>x</p>')
    const frame = await screen.findByTitle<HTMLIFrameElement>('Ship it?')
    const holder = screen.getByTestId('decision-card-drawing')
    say(window, 900)
    expect(holder).not.toHaveAttribute('data-art-ready')
    say(frame.contentWindow, 212.4)
    expect(holder.style.height).toBe('213px')
    expect(holder).toHaveAttribute('data-art-ready')
    say(frame.contentWindow, 9e9)
    expect(holder.style.height).toBe('2000px')
  })

  // A layout read while it had no height cut a chat at its end shorter, and left it above its end.
  it.each([[true, '2000px'], [false, '']])('has the greatest height from its first render on in a chat only (%s)', (inPage, first) => {
    const heights: string[] = []
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid === 'decision-card-drawing') heights.push(this.style.height)
      return 317
    })
    renderWithProviders(<CardFrame html="<p>new</p>" look={LOOK} title="Ship it?" inPage={inPage} />)
    expect(heights[0]).toBe(first)
    expect(screen.getByTestId('decision-card-drawing').style.height).toBe('160px')
  })

  it('stays the same frame when its card renders again', async () => {
    const { rerender } = show('<p>x</p>')
    const frame = await screen.findByTitle('Ship it?')
    rerender(<CardFrame html="<p>x</p>" look={LOOK} title="Ship it?" />)
    expect(screen.getByTitle('Ship it?')).toBe(frame)
    expect(mint).toHaveBeenCalledOnce()
  })

  it('says what it shows in words when it cannot be drawn', async () => {
    vi.spyOn(api, 'sandboxDocUrl').mockRejectedValue(new TypeError('Failed to fetch'))
    show('<svg aria-label="Two bars, one taller"><title>t</title></svg><p>Up a third.</p>')
    expect(await screen.findByTestId('decision-card-drawing-words')).toHaveTextContent('Two bars, one taller. Up a third.')
  })

  it('says it in words while its first address does not come, and draws it when it does', async () => {
    vi.useFakeTimers()
    try {
      let come = (_: { url: string }) => {}
      vi.spyOn(api, 'sandboxDocUrl').mockReturnValue(new Promise(ok => { come = ok }))
      show('<p>Up a third.</p>')
      expect(screen.queryByTestId('decision-card-drawing-words')).toBeNull()
      await act(async () => { await vi.advanceTimersByTimeAsync(MINT_PENDING_CEILING_MS) })
      // The words alone: nothing has failed yet.
      expect(screen.getByTestId('decision-card-drawing-words')).toHaveTextContent(/^Up a third\.$/)
      await act(async () => { come({ url: '/sandbox-doc/late' }); await vi.advanceTimersByTimeAsync(0) })
      expect(screen.queryByTestId('decision-card-drawing-words')).toBeNull()
      expect(screen.getByTitle('Ship it?')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('pageWords', () => {
  it('keeps the words shown and the words that name a picture, and no style', () => {
    expect(pageWords('<style>p{color:red}</style><img alt="A map" src="data:,"><p>One</p> <p>two</p>')).toBe('A map. One two')
  })
})

/** The source of the picture *img* shows. */
const sourceOf = (img: HTMLImageElement) => decodeURIComponent(img.src.slice(img.src.indexOf(',') + 1))

describe('CardArt', () => {
  it('is an image, so nothing in it runs, and nothing without one', () => {
    const { container, rerender } = renderWithProviders(<CardArt art={'<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>'} />)
    expect(container.querySelector('script')).toBeNull()
    expect(screen.getByTestId('decision-card-art').tagName).toBe('IMG')
    rerender(<CardArt />)
    expect(screen.queryByTestId('decision-card-art')).toBeNull()
  })

  it('is never strong behind the words, and in full only on a rim where none stand', () => {
    const { container } = renderWithProviders(<CardArt art={'<svg xmlns="http://www.w3.org/2000/svg"/>'} />)
    const [behind, rim, ...more] = [...container.querySelectorAll('img')]
    expect(more).toHaveLength(0)
    // The filter is in the picture: one in the page could be taken for a chat message's own id,
    // or be left behind by a copy of the card, and the picture would show at full strength.
    expect(container.querySelector('filter, [id]')).toBeNull()
    expect(sourceOf(behind)).toBe(cappedSvg(rim.src, 500))
    const inside = new DOMParser().parseFromString(cappedSvg('data:,art', 500), 'image/svg+xml').documentElement
    // Alpha as drawn up to 0.2, then 0.2.
    expect(inside.querySelector('filter#cap feFuncA')?.getAttribute('tableValues')).toBe('0 0.2 0.2 0.2 0.2 0.2')
    expect(inside.querySelectorAll('image')).toHaveLength(1)
    expect(inside.querySelector('image')?.getAttribute('filter')).toBe('url(#cap)')
    expect(inside.querySelector('image')?.getAttribute('href')).toBe('data:,art')
    for (const e of [inside, inside.querySelector('image')!]) expect([e.getAttribute('width'), e.getAttribute('height')]).toEqual(['1000', '500'])
    // The two never lie over each other, or a faint mark would count twice.
    expect(behind.style.clipPath).toBe('inset(6px)')
    expect(rim.style.clipPath).toContain('6px 6px')
  })

  it.each([
    ['viewBox="0 0 400 100"', 250],
    ['viewBox="0,0 4 2" width="100%"', 500],
    ['viewBox="0 0 4 2" width="100" height="300"', 3000],
    ['viewBox="0 0 0 0"', 500],
    ['', 500],
  ])('is as tall behind the words as a browser makes it on the rim: %s', (size, tall) => {
    const { container } = renderWithProviders(<CardArt art={`<svg xmlns="http://www.w3.org/2000/svg" ${size}/>`} />)
    const [behind, rim] = [...container.querySelectorAll('img')]
    expect(sourceOf(behind)).toBe(cappedSvg(rim.src, tall))
  })
})
