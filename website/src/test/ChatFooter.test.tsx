import { describe, it, expect, afterEach, onTestFinished, vi } from 'vitest'
import type { ReactElement } from 'react'
import { cleanup, render, screen, act, fireEvent } from '@testing-library/react'
import ChatFooter, { pickDistinct, resolveLoader, resolveLoaderIcons, SwapCarousel, STREAM_IDLE_MS, STALL_MS, allToolCallsReturned, transcriptActivityKey, turnSentHere } from '../pages/chat/ChatFooter'
import { TOOL_LOG_CAP } from '../pages/chat/types'
import { GHOST_POSE_ICONS, GHOST_POSE_URLS } from '../components/GhostPoses'
import { registerThemeBranding } from '../themeBranding'
import { THEME_LOADER_ICONS } from '../themeLoaderIcons'

// The per-turn loader draw is random; pin it so the carousel assertions below are
// deterministic, and let the ghost-game tests choose what the next draw returns.
const draw = vi.hoisted(() => ({ next: 'carousel' as string, calls: 0, motion: 'carousel' as string }))
vi.mock('../components/GhostGames', async importOriginal => {
  const actual = await importOriginal<typeof import('../components/GhostGames')>()
  return { ...actual, pickLoaderChoice: () => { draw.calls++; return draw.next } }
})
// Whether the person holds the session's browser; the takeover test flips it.
const browserLive = vi.hoisted(() => ({ inControl: false }))
vi.mock('../hooks/useBrowserLive', async importOriginal => {
  const actual = await importOriginal<typeof import('../hooks/useBrowserLive')>()
  return { ...actual, useBrowserLiveInControl: () => browserLive.inControl }
})
vi.mock('../components/IconLoaderMotions', async importOriginal => {
  const actual = await importOriginal<typeof import('../components/IconLoaderMotions')>()
  return { ...actual, pickIconMotion: () => draw.motion }
})

const base = { running: false, stopping: false, state: '', lastRole: '', avatar: '/logo.png', botName: 'KiroCrew' }

// Unmount first: a mounted footer observes data-theme, and its observer would
// deliver the reset after the test, outside act().
afterEach(() => {
  cleanup()
  document.documentElement.removeAttribute('data-theme')
  draw.next = 'carousel'
  draw.calls = 0
  draw.motion = 'carousel'
  browserLive.inControl = false
})

describe('ChatFooter theme icon motions', () => {
  const themed = (slug: string) => {
    const { cloud, flower, heart } = THEME_LOADER_ICONS
    registerThemeBranding({ [slug]: { loaderIcons: [cloud, flower, heart, cloud] } })
    document.documentElement.setAttribute('data-theme', `${slug}-light`)
  }

  it('plays the drawn motion with the theme\'s own icons instead of the carousel', () => {
    draw.motion = 'spotlight'
    themed('ilm-test-a')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    const motion = screen.getByTestId('loader-motion')
    expect(motion).toHaveAttribute('data-motion', 'spotlight')
    expect(motion.querySelectorAll('.ilm-slot')).toHaveLength(4)
    expect(motion.querySelectorAll('.ilm-slot .lucide').length).toBe(4)
    expect(container.querySelector('.csb4')).toBeNull()
    expect(screen.getByText('Thinking…')).toBeInTheDocument()
  })

  it('keeps the carousel for a theme pool too short for a four-slot motion', () => {
    draw.motion = 'spotlight'
    const { cloud, flower, heart } = THEME_LOADER_ICONS
    registerThemeBranding({ 'ilm-test-short': { loaderIcons: [cloud, flower, heart] } })
    document.documentElement.setAttribute('data-theme', 'ilm-test-short-light')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(screen.queryByTestId('loader-motion')).toBeNull()
    expect(container.querySelector('.csb4')).toBeInTheDocument()
  })

  it('never applies a motion to the default ghost poses', () => {
    draw.motion = 'shuffle'
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(screen.queryByTestId('loader-motion')).toBeNull()
    expect(container.querySelector('.csb4')).toBeInTheDocument()
  })

  it('keeps the carousel under reduced motion', () => {
    draw.motion = 'drop'
    themed('ilm-test-b')
    const spy = vi.spyOn(window, 'matchMedia').mockImplementation(q => ({
      matches: q.includes('prefers-reduced-motion'), media: q, onchange: null,
      addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
    }))
    try {
      const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
      expect(screen.queryByTestId('loader-motion')).toBeNull()
      expect(container.querySelector('.csb4')).toBeInTheDocument()
    } finally {
      spy.mockRestore()
    }
  })

  it('holds the motion for the turn and draws again on the next one', () => {
    draw.motion = 'drop'
    themed('ilm-test-c')
    const { rerender } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    draw.motion = 'shuffle'
    rerender(<ChatFooter {...base} running={true} lastRole="tool" />)
    expect(screen.getByTestId('loader-motion')).toHaveAttribute('data-motion', 'drop')
    rerender(<ChatFooter {...base} running={false} lastRole="assistant" />)
    rerender(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(screen.getByTestId('loader-motion')).toHaveAttribute('data-motion', 'shuffle')
  })
})

describe('ChatFooter ghost games', () => {
  it('shows the drawn game in place of the carousel, beside the full label', () => {
    draw.next = 'phase'
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(screen.getByTestId('loader-game')).toHaveAttribute('data-game', 'phase')
    expect(container.querySelector('.csb4')).toBeNull()
    expect(screen.getByText('Thinking…')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveAccessibleName('Thinking…')
  })

  it('renders the ellipsis game AFTER the label stem, so it eats the label\'s own dots', () => {
    draw.next = 'ellipsis'
    render(<ChatFooter {...base} running={true} lastRole="user" />)
    const stem = screen.getByText('Thinking')
    const game = screen.getByTestId('loader-game')
    expect(game).toHaveAttribute('data-game', 'ellipsis')
    expect(stem.compareDocumentPosition(game) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.queryByText('Thinking…')).toBeNull()
    // The spoken name keeps the full label.
    expect(screen.getByRole('status')).toHaveAccessibleName('Thinking…')
  })

  it('keeps the carousel for an ellipsis draw while the person holds the browser', () => {
    // The hand-back label stands in for "Thinking…" and carries its own "…".
    draw.next = 'ellipsis'
    browserLive.inControl = true
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(screen.queryByTestId('loader-game')).toBeNull()
    expect(container.querySelector('.csb4')).toBeInTheDocument()
  })

  it('keeps the carousel for an ellipsis draw while a starting environment names its stage', () => {
    // The stage label stands in for "Thinking…", so there is no "…" to eat.
    draw.next = 'ellipsis'
    const { container } = render(
      <ChatFooter
        {...base}
        running={true}
        lastRole="user"
        statusLabel={{
          label: 'Setting up Coder MicroVM',
          stage: 'Starting workspace',
          elapsed: '3s',
          steps: [{ key: 'provisioning', label: 'Starting workspace', state: 'current' }],
        }}
      />,
    )
    expect(screen.getByText('Setting up Coder MicroVM')).toBeInTheDocument()
    expect(screen.queryByTestId('loader-game')).toBeNull()
    expect(container.querySelector('.csb4')).toBeInTheDocument()
    expect(screen.queryByText('Thinking')).toBeNull()
  })

  it('plays a drawn game beside a starting environment\'s stage label', () => {
    draw.next = 'volley'
    render(
      <ChatFooter
        {...base}
        running={true}
        lastRole="user"
        statusLabel={{
          label: 'Setting up Coder MicroVM',
          stage: 'Starting workspace',
          elapsed: '3s',
          steps: [{ key: 'provisioning', label: 'Starting workspace', state: 'current' }],
        }}
      />,
    )
    expect(screen.getByTestId('loader-game')).toHaveAttribute('data-game', 'volley')
    expect(screen.getByText('Setting up Coder MicroVM')).not.toHaveClass('thinking-shimmer')
    expect(screen.getByRole('status', { name: 'Starting workspace' })).toBeInTheDocument()
  })

  it('falls back to the carousel and the full label when the ellipsis art fails to load', () => {
    draw.next = 'ellipsis'
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    fireEvent.error(container.querySelector('.gg img')!)
    expect(screen.getByText('Thinking…')).toBeInTheDocument()
    expect(screen.queryByTestId('loader-game')).toBeNull()
    expect(container.querySelector('.csb4')).toBeInTheDocument()
  })

  it('a failed game asset costs only that turn its game, never the carousel or later games', () => {
    draw.next = 'phase'
    const { container, rerender } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    fireEvent.error(container.querySelector('.gg img')!)
    expect(container.querySelector('.csb4')).toBeInTheDocument()
    rerender(<ChatFooter {...base} running={false} lastRole="assistant" />)
    rerender(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(screen.getByTestId('loader-game')).toHaveAttribute('data-game', 'phase')
  })

  it('lets a theme\'s own loader artwork win over a drawn game', () => {
    draw.next = 'volley'
    const { cloud, flower, heart } = THEME_LOADER_ICONS
    registerThemeBranding({ 'gg-test-theme': { loaderIcons: [cloud, flower, heart, cloud] } })
    document.documentElement.setAttribute('data-theme', 'gg-test-theme-dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(container.querySelector('.csb4')).toBeInTheDocument()
    expect(screen.queryByTestId('loader-game')).toBeNull()
  })

  it('keeps the carousel under reduced motion', () => {
    draw.next = 'inhale'
    const spy = vi.spyOn(window, 'matchMedia').mockImplementation(q => ({
      matches: q.includes('prefers-reduced-motion'), media: q, onchange: null,
      addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
    }))
    try {
      const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
      expect(container.querySelector('.csb4')).toBeInTheDocument()
      expect(screen.queryByTestId('loader-game')).toBeNull()
    } finally {
      spy.mockRestore()
    }
  })

  it('holds one draw for the whole turn and draws again when the next turn starts', () => {
    draw.next = 'hop'
    const { rerender } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    const callsAtStart = draw.calls
    draw.next = 'phase'
    // Mid-turn the footer hides while text streams and comes back: same scene.
    rerender(<ChatFooter {...base} running={true} state="streaming" lastRole="streaming" streamTick={1} />)
    rerender(<ChatFooter {...base} running={true} lastRole="tool" />)
    expect(screen.getByTestId('loader-game')).toHaveAttribute('data-game', 'hop')
    expect(draw.calls).toBe(callsAtStart)
    // Turn ends, a new one starts: a fresh draw.
    rerender(<ChatFooter {...base} running={false} lastRole="assistant" />)
    rerender(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(screen.getByTestId('loader-game')).toHaveAttribute('data-game', 'phase')
  })
})

describe('ChatFooter', () => {
  it('returns null when not running', () => {
    const { container } = render(<ChatFooter {...base} />)
    expect(container.innerHTML).toBe('')
  })

  // The indicator must survive the WHOLE turn, including the gap after a tool
  // completes — it must not blink out mid-turn.
  it('shows nothing while the turn still waits in fair admission', () => {
    const { container } = render(<ChatFooter {...base} running={true} admissionQueued lastRole="user" />)
    expect(container.innerHTML).toBe('')
  })

  it('stays visible while a tool is running', () => {
    const { container } = render(<ChatFooter {...base} running={true} state="tool_running" lastRole="user" />)
    expect(container.querySelector('.csb4')).toBeInTheDocument()
  })

  it('names a starting remote environment instead of "Thinking…"', () => {
    render(
      <ChatFooter
        {...base}
        running={true}
        lastRole="user"
        statusLabel={{
          label: 'Setting up Coder MicroVM',
          stage: 'Starting workspace',
          elapsed: '22s',
          steps: [
            { key: 'checking', label: 'Checking environment', state: 'done' },
            { key: 'provisioning', label: 'Starting workspace', state: 'current' },
            { key: 'connecting', label: 'Connecting', state: 'pending' },
            { key: 'starting_agent', label: 'Starting agent', state: 'pending' },
          ],
        }}
      />,
    )
    expect(screen.getByText('Setting up Coder MicroVM')).toBeInTheDocument()
    // One timer, on the running step; the heading carries none.
    expect(screen.getAllByText('22s')).toHaveLength(1)
    expect(screen.queryByText('Thinking…')).toBeNull()
    // The live region carries the stage only, not the ticking timer.
    expect(screen.getByRole('status', { name: 'Starting workspace' })).toBeInTheDocument()
    // Every stage is listed, with the running one marked current.
    const steps = screen.getByTestId('environment-start-steps').querySelectorAll('li')
    expect(steps).toHaveLength(4)
    expect(steps[0]).toHaveTextContent('Checking environment')
    expect(steps[0]).toHaveTextContent('done')
    expect(steps[1]).toHaveAttribute('aria-current', 'step')
    expect(steps[1]).toHaveTextContent('22s')
    expect(steps[3]).toHaveTextContent('not started yet')
  })

  it('stays visible in the post-tool gap (lastRole is tool)', () => {
    const { container } = render(<ChatFooter {...base} running={true} lastRole="tool" />)
    expect(container.querySelector('.csb4')).toBeInTheDocument()
  })

  // ...but yields while text streams, so it never doubles up with the real inline
  // .streaming-caret that MarkdownRenderer injects.
  it('is hidden while streaming', () => {
    const { container } = render(<ChatFooter {...base} running={true} state="streaming" lastRole="streaming" streamTick={1} />)
    expect(container.innerHTML).toBe('')
  })

  // The gap the user actually sees: the text block finished, the model is
  // generating a tool call, and NOTHING streams back. `lastRole` is still
  // 'streaming' (chat_segment is withheld until the tool ordering is settled),
  // so the loader must take over instead of staying hidden for the quiet window.
  it('takes over once the text stream goes quiet mid-turn', () => {
    vi.useFakeTimers()
    try {
      const { container } = render(<ChatFooter {...base} running={true} state="streaming" lastRole="streaming" streamTick={7} />)
      expect(container.innerHTML).toBe('')
      act(() => { vi.advanceTimersByTime(STREAM_IDLE_MS + 50) })
      expect(container.querySelector('.csb4')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('yields again as soon as chunks resume', () => {
    vi.useFakeTimers()
    try {
      const { container, rerender } = render(<ChatFooter {...base} running={true} state="streaming" lastRole="streaming" streamTick={7} />)
      act(() => { vi.advanceTimersByTime(STREAM_IDLE_MS + 50) })
      expect(container.querySelector('.csb4')).toBeInTheDocument()
      // A new chunk advances the tick — back to the inline caret owning the state.
      rerender(<ChatFooter {...base} running={true} state="streaming" lastRole="streaming" streamTick={8} />)
      expect(container.innerHTML).toBe('')
    } finally {
      vi.useRealTimers()
    }
  })

  // A tool group leaves the trailing 'streaming' message unfinalized for its whole
  // duration, so the role alone would hide the loader until post-tool text arrived.
  // The slot state moving off 'streaming' shows it immediately — no idle wait.
  it('shows during a tool group even though lastRole is still streaming', () => {
    const { container } = render(<ChatFooter {...base} running={true} state="tool_running" lastRole="streaming" streamTick={7} />)
    expect(container.querySelector('.csb4')).toBeInTheDocument()
  })

  it('shows stopping indicator', () => {
    render(<ChatFooter {...base} running={true} stopping={true} lastRole="user" />)
    expect(screen.getByText('Stopping…')).toBeInTheDocument()
  })

  it('shows compacting indicator', () => {
    render(<ChatFooter {...base} running={true} state="compacting" lastRole="user" />)
    expect(screen.getByText(/Compacting…/)).toBeInTheDocument()
  })

  // #13779 / #19377: the plain running state must be readable — to assistive
  // tech AND to a sighted first-time user. The ghosts animate; a visible
  // "Thinking…" label sits beside them so the row is never bare glyphs with no
  // text.
  it('shows a visible localized "Thinking…" label beside the ghosts', () => {
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(container.querySelector('.csb4')).toBeInTheDocument()
    const label = screen.getByText('Thinking…')
    expect(label).toBeInTheDocument()
    expect(label).not.toHaveClass('sr-only')
    // The visible label shimmers; its fallback colour is the muted text tone.
    expect(label).toHaveClass('thinking-shimmer')
  })

  it('exposes the running indicator as an accessible status with a single spoken name', () => {
    render(<ChatFooter {...base} running={true} lastRole="user" />)
    // role=status takes its accessible name from its aria-label; the visible
    // "Thinking…" text duplicates that label for sighted users and is
    // aria-hidden so a screen reader announces it once, not twice. The pose art
    // is aria-hidden too.
    expect(screen.getByRole('status')).toHaveAccessibleName('Thinking…')
  })

  it('keeps the visible label when a pose image fails to load', () => {
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    const img = container.querySelector('.csb4 img')!
    act(() => { fireEvent.error(img) })
    expect(container.querySelector('.csb4')).toBeNull()
    expect(screen.getByText('Thinking…')).not.toHaveClass('sr-only')
    expect(screen.getByRole('status')).toHaveAccessibleName('Thinking…')
  })

  // A throwing theme loader renders nothing; the label alone then carries the
  // indicator, and it is always visible.
  it('keeps the visible label when the theme artwork fails closed', () => {
    const Boom = () => { throw new Error('theme loader exploded') }
    registerThemeBranding({ 'seam-13779-boom': { loader: Boom } })
    document.documentElement.setAttribute('data-theme', 'seam-13779-boom-dark')
    render(<ChatFooter {...base} running={true} lastRole="user" />)
    const label = screen.getByText('Thinking…')
    expect(label).not.toHaveClass('sr-only')
    expect(screen.getByRole('status')).toHaveAccessibleName('Thinking…')
  })

  it('renders 4 slots, each with both cross-fade layers', () => {
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    const slots = Array.from(container.querySelectorAll('.csb4 .slot'))
    expect(slots).toHaveLength(4)
    slots.forEach(s => {
      // The animation rides the .lyr wrapper, so the icon inside can be swapped
      // without restarting it.
      expect(s.querySelector('.lyr[data-layer="a"]')).toBeInTheDocument()
      expect(s.querySelector('.lyr[data-layer="b"]')).toBeInTheDocument()
    })
  })

  it('gives each layer 4 distinct icons, and the two layers differ', () => {
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    const layer = (l: string) => Array.from(container.querySelectorAll(`.lyr[data-layer="${l}"]`))
      .map(s => s.getAttribute('data-item'))
    const a = layer('a'), b = layer('b')
    expect(new Set(a).size).toBe(4)          // no duplicates within a layer
    expect(new Set(b).size).toBe(4)
    expect(a).not.toEqual(b)                 // the two visible groups differ
  })

  it('uses the ghost poses on a Kiro theme', () => {
    document.documentElement.setAttribute('data-theme', 'kiro-dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    // Brand art is an ASSET rendered as <img> (use-lucide-icons brand-mark rule),
    // never inline SVG paths.
    const img = container.querySelector('.csb4 img.kp')
    expect(img).toBeInTheDocument()
    expect(GHOST_POSE_URLS).toContain(img!.getAttribute('src'))
    expect(container.querySelector('.lucide')).toBeNull()
  })

  it('renders no inline <svg> for the pose artwork', () => {
    document.documentElement.setAttribute('data-theme', 'kiro-dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(container.querySelectorAll('.csb4 svg').length).toBe(0)
  })

  // The mascot is a product brand asset, not Kiro-theme decoration: a theme that
  // registers no artwork of its own gets the poses too. A bare mode as data-theme
  // is the base theme ('emerald'), which registers none.
  it('uses the ghost poses on a theme with no registered artwork', () => {
    document.documentElement.setAttribute('data-theme', 'dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    const img = container.querySelector('.csb4 img.kp')
    expect(img).toBeInTheDocument()
    expect(GHOST_POSE_URLS).toContain(img!.getAttribute('src'))
    expect(container.querySelector('.csb4 svg')).toBeNull()
  })
})

// A theme owns its loading indicator. It can replace the WHOLE loader, or just
// the artwork the default carousel cycles through.
describe('loader — theme seam', () => {
  // Stand-in icon. Deliberately NOT an inline <svg>: the use-lucide-icons rule
  // blocks added inline SVG across src/**/*.tsx, tests included.
  const Mark = () => <i className="seam-mark" />
  const CustomLoader = () => <div className="seam-custom-loader">custom</div>

  it('falls back to the default icons for an unregistered theme', () => {
    const got = resolveLoader('no-such-theme')
    expect(got.kind).toBe('icons')
    expect(got.kind === 'icons' && got.icons.length).toBeGreaterThanOrEqual(4)
  })

  it('serves the mascot poses as the default pool', () => {
    const got = resolveLoader('kiro')
    expect(got.kind === 'icons' && got.icons).toBe(GHOST_POSE_ICONS)
    // Not Kiro-specific: an unregistered theme resolves to the same pool.
    expect(resolveLoaderIcons('emerald')).toBe(GHOST_POSE_ICONS)
  })

  it('lets a newly registered theme supply its own icons', () => {
    const icons = [Mark, Mark, Mark, Mark, Mark]
    registerThemeBranding({ 'seam-loader-theme': { loaderIcons: icons } })
    expect(resolveLoaderIcons('seam-loader-theme')).toBe(icons)
  })

  it('resolves stock symbols selected by an installed theme manifest', () => {
    const names = ['star', 'sparkles', 'moon', 'cloud'] as const
    expect(resolveLoaderIcons('custom-pearce-crt', { loaderIcons: names })).toEqual(
      names.map(name => THEME_LOADER_ICONS[name]),
    )
  })

  it.each([
    ['unknown symbol', ['star', 'sparkles', 'moon', 'unknown']],
    ['too few symbols', ['star', 'sparkles', 'moon']],
    ['duplicate symbols', ['star', 'sparkles', 'moon', 'star']],
  ])('falls back safely for manifest pools with %s', (_case, names) => {
    expect(resolveLoaderIcons('custom-broken', { loaderIcons: names })).toBe(GHOST_POSE_ICONS)
  })

  it('keeps a trusted compiled custom loader ahead of manifest symbols', () => {
    registerThemeBranding({ 'seam-manifest-precedence': { loader: CustomLoader } })
    const got = resolveLoader('seam-manifest-precedence', { loaderIcons: ['star', 'sparkles', 'moon', 'cloud'] })
    expect(got.kind).toBe('custom')
  })

  // Installed packs (this PR): custom loader images (one on its own, or cycled).
  it('resolves an installed pack’s own raster loader images', () => {
    const got = resolveLoaderIcons(
      'custom-reef',
      { loaderImages: ['loader/a.png', 'loader/b.webp', 'loader/c.png', 'loader/d.png'] },
    )
    expect(got.length).toBe(4)
    const { container } = render(<>{got.map((Ic, i) => <Ic key={i} />)}</>)
    const imgs = container.querySelectorAll('img')
    expect(imgs.length).toBe(4)
    expect(imgs[0].getAttribute('src')).toBe('/api/theme/reef/assets/loader/a.png')
  })

  it('renders an installed pack’s single loader image on its own (self-animating)', () => {
    const got = resolveLoader('custom-reef', { loaderImages: ['loader/spin.webp'] })
    expect(got.kind).toBe('image')
    expect(got.kind === 'image' && got.src).toBe('/api/theme/reef/assets/loader/spin.webp')
  })

  it('cycles an installed pack’s multiple loader images through the carousel', () => {
    const got = resolveLoader('custom-reef', {
      loaderImages: ['loader/a.svg', 'loader/b.gif', 'loader/c.png', 'loader/d.webp'],
    })
    expect(got.kind).toBe('icons')
  })

  it('renders a registered theme’s icons in the footer', () => {
    registerThemeBranding({ 'seam-render-theme': { loaderIcons: [Mark, Mark, Mark, Mark] } })
    document.documentElement.setAttribute('data-theme', 'seam-render-theme-dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(container.querySelectorAll('.seam-mark').length).toBe(8)  // 4 slots x 2 layers
    expect(container.querySelector('.lucide')).toBeNull()
  })

  // The broader seam: a theme is not limited to swapping icons.
  it('lets a theme replace the ENTIRE loader with its own component', () => {
    registerThemeBranding({ 'seam-whole': { loader: CustomLoader } })
    const got = resolveLoader('seam-whole')
    expect(got.kind).toBe('custom')
    expect(got.kind === 'custom' && got.Component).toBe(CustomLoader)
  })

  it('renders a theme’s custom loader instead of the carousel', () => {
    registerThemeBranding({ 'seam-whole-render': { loader: CustomLoader } })
    document.documentElement.setAttribute('data-theme', 'seam-whole-render-dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(container.querySelector('.seam-custom-loader')).toBeInTheDocument()
    expect(container.querySelector('.csb4')).toBeNull()   // stock carousel stood down
  })

  it('gives `loader` precedence over `loaderIcons`', () => {
    registerThemeBranding({ 'seam-both': { loader: CustomLoader, loaderIcons: [Mark, Mark, Mark, Mark] } })
    const got = resolveLoader('seam-both')
    expect(got.kind).toBe('custom')
  })

  it('still honours the turn-visibility rules for a custom loader', () => {
    registerThemeBranding({ 'seam-whole-hidden': { loader: CustomLoader } })
    document.documentElement.setAttribute('data-theme', 'seam-whole-hidden-dark')
    // streaming -> hidden (the real caret owns that state)
    const streaming = render(<ChatFooter {...base} running={true} state="streaming" lastRole="streaming" streamTick={1} />)
    expect(streaming.container.innerHTML).toBe('')
    // idle -> hidden
    const idle = render(<ChatFooter {...base} />)
    expect(idle.container.innerHTML).toBe('')
  })

  it('a custom loader does not take over the stopping / compacting states', () => {
    registerThemeBranding({ 'seam-whole-states': { loader: CustomLoader } })
    document.documentElement.setAttribute('data-theme', 'seam-whole-states-dark')
    render(<ChatFooter {...base} running={true} state="compacting" lastRole="user" />)
    expect(screen.getByText(/Compacting…/)).toBeInTheDocument()
  })

  it('a registered theme can override bundled artwork', () => {
    const icons = [Mark, Mark, Mark, Mark]
    registerThemeBranding({ 'seam-override': { loaderIcons: icons } })
    expect(resolveLoaderIcons('seam-override')).toBe(icons)
  })

  // The loader is decorative and theme-supplied. Unguarded, a component that
  // throws escapes to the ROUTE-level ErrorBoundary and replaces the whole chat
  // UI with the error card — a third-party theme bug taking out the app. Both
  // branches render inside ErrorBoundary fallback={null}, so it collapses to
  // nothing instead.
  it('contains a throwing custom loader instead of losing the chat', () => {
    const Boom = () => { throw new Error('theme loader exploded') }
    registerThemeBranding({ 'seam-throwing-loader': { loader: Boom } })
    document.documentElement.setAttribute('data-theme', 'seam-throwing-loader-dark')
    expect(() =>
      render(<ChatFooter {...base} running={true} lastRole="user" />)
    ).not.toThrow()
  })

  it('contains a throwing loader ICON the same way', () => {
    const Boom = () => { throw new Error('theme icon exploded') }
    registerThemeBranding({ 'seam-throwing-icon': { loaderIcons: [Boom, Boom, Boom, Boom] } })
    document.documentElement.setAttribute('data-theme', 'seam-throwing-icon-dark')
    expect(() =>
      render(<ChatFooter {...base} running={true} lastRole="user" />)
    ).not.toThrow()
  })

  it('ignores an empty registered pool and keeps the defaults', () => {
    registerThemeBranding({ 'seam-empty': { loaderIcons: [] } })
    expect(resolveLoaderIcons('seam-empty').length).toBeGreaterThanOrEqual(4)
  })

  it('a theme registering only a logo still gets the default icons', () => {
    registerThemeBranding({ 'seam-logo-only': { logo: '/x.png' } })
    expect(resolveLoaderIcons('seam-logo-only').length).toBeGreaterThanOrEqual(4)
  })

  // Regression: switching to a theme with a SMALLER pool changes `icons` during
  // render while `sets` still holds the old pool's indices (the re-seed effect
  // runs afterwards). Rendering `icons[7]` of a 4-icon pool yields undefined, and
  // `<undefined />` throws "Element type is invalid", taking the footer down.
  // Driven through SwapCarousel directly: a data-theme change updates via
  // MutationObserver, which does not flush synchronously, so a theme-level test
  // cannot actually fail here. Repeated because which indices were sampled is
  // random — over this many shrinks an out-of-range index is a near-certainty.
  it('survives the pool shrinking under it (stale indices)', () => {
    const big = Array.from({ length: 8 }, () => Mark)
    const small = Array.from({ length: 2 }, () => Mark)
    for (let i = 0; i < 25; i++) {
      const { rerender, container, unmount } = render(<SwapCarousel icons={big} />)
      expect(() => rerender(<SwapCarousel icons={small} />)).not.toThrow()
      // Every layer still renders a real icon — no blank slot.
      container.querySelectorAll('.lyr').forEach(l => expect(l.firstChild).not.toBeNull())
      unmount()
    }
  })

  it('renders nothing rather than crashing on an empty pool', () => {
    const { container } = render(<SwapCarousel icons={[]} />)
    expect(container.innerHTML).toBe('')
  })

  // The mirror of the shrink case, and the one that actually bit: a pool that
  // GROWS. Sets seeded from a 3-icon pool hold only 3 indices, but 4 slots now
  // render, so sets.a[3] is undefined -> `undefined % 8` is NaN -> icons[NaN] is
  // undefined -> `<undefined />` throws. Slot count must follow the sets too.
  it('survives the pool growing under it (sets shorter than the slot count)', () => {
    const small = Array.from({ length: 3 }, () => Mark)
    const big = Array.from({ length: 8 }, () => Mark)
    for (let i = 0; i < 10; i++) {
      const { rerender, container, unmount } = render(<SwapCarousel icons={small} />)
      expect(() => rerender(<SwapCarousel icons={big} />)).not.toThrow()
      container.querySelectorAll('.lyr').forEach(l => expect(l.firstChild).not.toBeNull())
      unmount()
    }
  })

  it('reports item indices inside the current pool after a pool change', () => {
    const big = Array.from({ length: 8 }, () => Mark)
    const small = Array.from({ length: 2 }, () => Mark)
    const { rerender, container } = render(<SwapCarousel icons={big} />)
    rerender(<SwapCarousel icons={small} />)
    Array.from(container.querySelectorAll('.lyr')).forEach(l => {
      const idx = Number(l.getAttribute('data-item'))
      expect(idx).toBeGreaterThanOrEqual(0)
      expect(idx).toBeLessThan(2)
    })
  })
})

// The slug is recovered from <html data-theme>, which applyTheme composes as
// `<slug>-<mode>` (bare `<mode>` for the base theme).
describe('theme slug recovery', () => {
  // Stand-in icon. Deliberately NOT an inline <svg>: the use-lucide-icons rule
  // blocks added inline SVG across src/**/*.tsx, tests included.
  const Mark = () => <i className="seam-mark" />

  it('resolves a suffixed slug to the theme, not the mode', () => {
    registerThemeBranding({ 'seam-slug': { loaderIcons: [Mark, Mark, Mark, Mark] } })
    document.documentElement.setAttribute('data-theme', 'seam-slug-light')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(container.querySelectorAll('.seam-mark').length).toBe(8)
  })

  // Regression: a loose /-?(dark|light)$/ also ate the tail of a slug that merely
  // ENDS in those letters — 'highlight' became 'high' and lost its registration.
  it('does not mangle a slug ending in the letters of a mode', () => {
    registerThemeBranding({ highlight: { loaderIcons: [Mark, Mark, Mark, Mark] } })
    document.documentElement.setAttribute('data-theme', 'highlight-dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    expect(container.querySelectorAll('.seam-mark').length).toBe(8)
  })

  it('treats a bare mode as the base theme', () => {
    document.documentElement.setAttribute('data-theme', 'dark')
    const { container } = render(<ChatFooter {...base} running={true} lastRole="user" />)
    // Base theme registers no artwork -> default pool, not a crash or blank.
    expect(container.querySelector('.csb4 img.kp')).toBeInTheDocument()
  })
})

describe('pickDistinct', () => {
  const total = GHOST_POSE_ICONS.length

  it('exposes 8 ghost poses from the design system', () => {
    expect(total).toBe(8)
  })

  it('always returns 4 distinct indices', () => {
    for (let i = 0; i < 200; i++) {
      const got = pickDistinct(total)
      expect(got).toHaveLength(4)
      expect(new Set(got).size).toBe(4)
      got.forEach(p => expect(p).toBeGreaterThanOrEqual(0))
      got.forEach(p => expect(p).toBeLessThan(total))
    }
  })

  it('never repeats a set it is told to avoid, so every swap visibly changes', () => {
    let prev = pickDistinct(total)
    for (let i = 0; i < 200; i++) {
      const next = pickDistinct(total, prev)
      expect(next).not.toEqual(prev)
      prev = next
    }
  })

  it('can avoid multiple sets at once (its own previous AND the other layer)', () => {
    for (let i = 0; i < 200; i++) {
      const a = pickDistinct(total)
      const b = pickDistinct(total, a)
      const next = pickDistinct(total, a, b)
      expect(next).not.toEqual(a)
      expect(next).not.toEqual(b)
    }
  })

  it('actually varies its selection across loops', () => {
    const seen = new Set<string>()
    let prev: number[] | undefined
    for (let i = 0; i < 60; i++) {
      prev = pickDistinct(total, prev)
      seen.add(prev.join(','))
    }
    expect(seen.size).toBeGreaterThan(5)
  })

  it('degrades safely when a theme ships fewer icons than slots', () => {
    const got = pickDistinct(3)
    expect(got).toHaveLength(3)
    expect(new Set(got).size).toBe(3)
  })
})

// #10114: a turn whose stream died and one still working looked the same. Once
// the turn shows nothing new for STALL_MS, the footer says how long it has been.
describe('ChatFooter stall notice', () => {
  // The issue's case: the final answer landed in full, the slot still reads running.
  const quiet = { ...base, running: true, state: 'streaming', lastRole: 'assistant' }
  const fakeClock = () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-06T12:00:00Z'))
    onTestFinished(() => { vi.useRealTimers() })
  }
  // The view sees the turn start: an authoritative idle page (a key while not
  // running), then running.
  const renderLive = (ui: (running: boolean) => ReactElement) => {
    const view = render(ui(false))
    view.rerender(ui(true))
    return view
  }

  it('appears after STALL_MS without activity, ticks, and clears when the turn moves', () => {
    fakeClock()
    const { rerender } = renderLive(r => <ChatFooter {...quiet} running={r} activityKey={'3:assistant:10'} />)
    act(() => { vi.advanceTimersByTime(STALL_MS - 1000) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    act(() => { vi.advanceTimersByTime(1000) })
    // The sentence is the live region; the ticking time is outside it.
    expect(screen.getByText(/No new output for a while/)).toHaveAttribute('role', 'status')
    expect(screen.getByTestId('chat-footer-stall-elapsed')).toHaveTextContent('Quiet for 45s')
    act(() => { vi.advanceTimersByTime(25_000) })
    expect(screen.getByTestId('chat-footer-stall-elapsed')).toHaveTextContent('Quiet for 1m 10s')
    rerender(<ChatFooter {...quiet} activityKey="4:streaming:10" />)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('stays off after a switch into a running session until its transcript moves once', () => {
    fakeClock()
    const turn = (answer: string) => [{ role: 'user', content: 'q' }, { role: 'tool', content: 'read' }, { role: 'assistant', content: answer }]
    const activityKey = transcriptActivityKey(turn('done'))
    const { rerender } = renderLive(r => <ChatFooter {...quiet} running={r} browserSessionKey="chat-a" activityKey={activityKey} />)
    const footer = screen.getByTestId('chat-footer')
    act(() => { vi.advanceTimersByTime(STALL_MS + 10_000) })
    expect(screen.getByTestId('chat-footer-stall-elapsed')).toHaveTextContent('Quiet for 55s')

    // A saved page cannot tell a quiet tool call from a stall, so the switched-to
    // session is not watched while it holds still.
    rerender(<ChatFooter {...quiet} browserSessionKey="chat-b" activityKey={activityKey} />)
    expect(screen.getByTestId('chat-footer')).toBe(footer)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    // Once it moves in this view it is watched again.
    rerender(<ChatFooter {...quiet} browserSessionKey="chat-b" activityKey={transcriptActivityKey(turn('done and more'))} />)
    act(() => { vi.advanceTimersByTime(STALL_MS - 1000) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    act(() => { vi.advanceTimersByTime(1000) })
    expect(screen.getByTestId('chat-footer-stall-elapsed')).toHaveTextContent('Quiet for 45s')
  })

  it('stays off for a turn already running when the view opens (reload, split pane) until it moves once', () => {
    fakeClock()
    // A host passes no key until its page lands, so the page landing is not movement.
    const loaded = [{ role: 'user', content: 'q' }, { role: 'assistant', content: 'on it' }, { role: 'tool', content: 'build' }]
    const { rerender } = render(<ChatFooter {...quiet} />)
    rerender(<ChatFooter {...quiet} activityKey={transcriptActivityKey(loaded)} />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    rerender(<ChatFooter {...quiet} activityKey={transcriptActivityKey([...loaded, { role: 'assistant', content: 'built' }])} />)
    act(() => { vi.advanceTimersByTime(STALL_MS) })
    expect(screen.getByTestId('chat-footer-stall')).toBeTruthy()
  })

  it('never baselines an empty transcript, so a page restored after a failed switch is not movement', () => {
    fakeClock()
    const page = [{ role: 'user', content: 'q' }, { role: 'streaming', content: 'Hel' }]
    const { rerender } = render(<ChatFooter {...quiet} activityKey={transcriptActivityKey([])} />)
    rerender(<ChatFooter {...quiet} activityKey={transcriptActivityKey(page)} />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('watches a short restored turn once it moves (a first reply with no tool rows)', () => {
    fakeClock()
    // A reload during a first, tool-free reply: only the opener and the
    // streaming row, and later chunks grow that same row.
    const turn = (text: string) => [{ role: 'user', content: 'q' }, { role: 'streaming', content: text }]
    const { rerender } = render(<ChatFooter {...quiet} activityKey={transcriptActivityKey(turn('Hel'))} />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 2) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    rerender(<ChatFooter {...quiet} activityKey={transcriptActivityKey(turn('Hello, here is'))} />)
    act(() => { vi.advanceTimersByTime(STALL_MS) })
    expect(screen.getByTestId('chat-footer-stall')).toBeTruthy()
  })

  it('turns off live announcements for the ticking counter inside a polite transcript', () => {
    fakeClock()
    renderLive(r => <div aria-live="polite"><ChatFooter {...quiet} running={r} activityKey={'3:assistant:10'} /></div>)
    act(() => { vi.advanceTimersByTime(STALL_MS) })
    const sentence = screen.getByText(/No new output for a while/)
    const elapsed = screen.getByTestId('chat-footer-stall-elapsed')
    expect(sentence).toHaveAttribute('role', 'status')
    expect(elapsed).toHaveAttribute('aria-live', 'off')
    expect(elapsed).toHaveTextContent('Quiet for 45s')
    act(() => { vi.advanceTimersByTime(1000) })
    expect(elapsed).toHaveTextContent('Quiet for 46s')
    expect(elapsed).toHaveAttribute('aria-live', 'off')
    expect(screen.getByText(/No new output for a while/)).toBe(sentence)
  })

  it('stays off while a tool runs, and for a host that passes no activityKey', () => {
    fakeClock()
    const { rerender } = renderLive(r => <ChatFooter {...quiet} running={r} state="tool_running" lastRole="tool" activityKey={'3:tool:10'} />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    rerender(<ChatFooter {...quiet} />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  // The slot reads tool_running from a tool row until the next text chunk, so
  // only the tool log can say the call returned and the quiet is the model's.
  it('watches a turn still reading tool_running once every tool call returned', () => {
    const call = { type: 'tool', text: 'read', ts: 1 }
    expect(allToolCallsReturned([])).toBe(false)
    expect(allToolCallsReturned([{ ...call, output: 'ok' }, call])).toBe(false)
    expect(allToolCallsReturned([{ ...call, output: 'stdout so far', output_partial: true }])).toBe(false)
    expect(allToolCallsReturned([{ ...call, output: 'ok' }, { ...call, output_partial: false }, { ...call, rejected: true }, { type: 'approval', text: 'run', ts: 2 }])).toBe(true)
    fakeClock()
    renderLive(r => <ChatFooter {...quiet} running={r} state="tool_running" lastRole="tool" activityKey={'3:tool:10'} toolsReturned />)
    act(() => { vi.advanceTimersByTime(STALL_MS) })
    expect(screen.getByTestId('chat-footer-stall')).toBeTruthy()
  })

  // An auto-approved call is logged twice under one id and only the newest of
  // the two takes the result, so the older one stays open for good.
  it('judges each tool call by its newest log entry', () => {
    const call = { type: 'tool', text: 'read', ts: 1, tool_call_id: 'c1' }
    expect(allToolCallsReturned([call, { ...call, output: 'ok' }])).toBe(true)
    expect(allToolCallsReturned([{ ...call, output: 'ok' }, call])).toBe(false)
    expect(allToolCallsReturned([call, { ...call, output: 'ok' }, { type: 'tool', text: 'read', ts: 2 }])).toBe(false)
  })

  // The log drops its oldest entries past the cap, so a call still running may
  // be gone from a full log while every entry left reads returned.
  it('does not trust a tool log full enough to have dropped a running call', () => {
    const returned = { type: 'tool', text: 'read', ts: 1, output: 'ok' }
    expect(allToolCallsReturned(Array(TOOL_LOG_CAP).fill(returned))).toBe(false)
    expect(allToolCallsReturned(Array(TOOL_LOG_CAP - 1).fill(returned))).toBe(true)
  })

  // A turn parked on the person's approval or question is healthy: no frames
  // arrive until they decide, and the notice must not tell them to stop it.
  it('stays off while the turn waits on the person', () => {
    fakeClock()
    renderLive(r => <ChatFooter {...quiet} running={r} activityKey={'3:assistant:10'} waitingOnUser />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('stays off when a switch reads the run as idle before the page lands running', () => {
    fakeClock()
    const { rerender } = renderLive(r => <ChatFooter {...quiet} running={r} browserSessionKey="chat-a" activityKey="3:assistant:10" />)
    // The switch's provisional mirror says idle while the page is in flight
    // (no key), then the fetched page says running.
    rerender(<ChatFooter {...quiet} running={false} browserSessionKey="chat-b" />)
    rerender(<ChatFooter {...quiet} browserSessionKey="chat-b" activityKey="3:tool:10" />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('stays off for a restored turn when an older page loads above it', () => {
    fakeClock()
    // A page that has older history above it is full, so it holds at least three rows.
    const rows = [{ role: 'user', content: 'q' }, { role: 'assistant', content: 'on it' }, { role: 'tool', content: 'build' }]
    const older = [{ role: 'user', content: 'earlier' }, { role: 'assistant', content: 'old answer' }]
    const { rerender } = render(<ChatFooter {...quiet} activityKey={transcriptActivityKey(rows)} />)
    rerender(<ChatFooter {...quiet} activityKey={transcriptActivityKey([...older, ...rows])} />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('watches a turn this view sent, even when the footer mounts already running', () => {
    fakeClock()
    // Sending from the empty welcome view (or a split pane) mounts the footer
    // with the turn running and the tab's own optimistic user row as opener.
    const sent = [{ role: 'user', content: 'q', meta: { optimistic: true } }]
    expect(turnSentHere(sent)).toBe(true)
    expect(turnSentHere([{ role: 'user', content: 'q' }])).toBe(false)
    render(<ChatFooter {...quiet} activityKey={transcriptActivityKey(sent)} sentHere={turnSentHere(sent)} />)
    act(() => { vi.advanceTimersByTime(STALL_MS) })
    expect(screen.getByTestId('chat-footer-stall')).toBeTruthy()
  })

  it('stays off for a restored turn whose opener is above the loaded window when older rows load', () => {
    fakeClock()
    const window = [{ role: 'tool', content: 'step 48', ts: 't48' }, { role: 'tool', content: 'step 49', ts: 't49' }, { role: 'tool', content: 'step 50', ts: 't50' }]
    const older = [{ role: 'user', content: 'q', ts: 't0' }, { role: 'tool', content: 'step 1', ts: 't1' }]
    expect(transcriptActivityKey([...older, ...window])).toBe(transcriptActivityKey(window))
    const { rerender } = render(<ChatFooter {...quiet} activityKey={transcriptActivityKey(window)} />)
    // The older page, opener included, lands above the window.
    rerender(<ChatFooter {...quiet} activityKey={transcriptActivityKey([...older, ...window])} />)
    act(() => { vi.advanceTimersByTime(STALL_MS * 4) })
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('keys on a reasoning burst growing above the trailing streaming row', () => {
    const rows = (thinking: string) => [{ role: 'user', content: 'q' }, { role: 'thinking', content: thinking }, { role: 'streaming', content: '' }]
    expect(transcriptActivityKey(rows('abcd'))).not.toBe(transcriptActivityKey(rows('ab')))
    // An older page above the current turn leaves the key alone.
    expect(transcriptActivityKey([{ role: 'user', content: 'old' }, ...rows('ab')])).toBe(transcriptActivityKey(rows('ab')))
  })
})
