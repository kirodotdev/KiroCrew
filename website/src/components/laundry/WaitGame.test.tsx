import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { WaitGame, WAIT_GAME_DELAY_MS } from './WaitGame'
import laundryCss from './laundry.css?raw'
import { initI18n } from '../../i18n'
import de from '../../i18n/locales/de.json'

const engine = vi.hoisted(() => ({ start: vi.fn(), stop: vi.fn(), retext: vi.fn() }))
vi.mock('./engine', () => ({ startLaundry: engine.start }))

beforeEach(() => {
  initI18n('en')
  engine.start.mockReset().mockReturnValue({ restart: vi.fn(), stop: engine.stop, retext: engine.retext })
  engine.stop.mockClear()
  engine.retext.mockReset()
  vi.useFakeTimers()
})
afterEach(() => { vi.useRealTimers() })

const space = () => act(() => { window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true })) })

describe('WaitGame', () => {
  it('renders nothing and starts no game until the wait has lasted 30 s', () => {
    render(<WaitGame />)
    act(() => { vi.advanceTimersByTime(WAIT_GAME_DELAY_MS - 1) })
    expect(screen.queryByTestId('wait-game')).toBeNull()
    expect(engine.start).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(1) })
    expect(screen.getByTestId('wait-game')).toBeTruthy()
    expect(engine.start).toHaveBeenCalledTimes(1)
  })

  it('starts at once on Space when no control has focus', () => {
    render(<WaitGame />)
    space()
    expect(screen.getByTestId('wait-game')).toBeTruthy()
    expect(engine.start).toHaveBeenCalledTimes(1)
  })

  it('leaves Space to a focused control', () => {
    render(<><button type="button">Retry</button><WaitGame /></>)
    screen.getByRole('button', { name: 'Retry' }).focus()
    space()
    expect(screen.queryByTestId('wait-game')).toBeNull()
  })

  it('leaves Space to a control inside a shadow root, which the document reports only as its host', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const inner = host.attachShadow({ mode: 'open' })
    const button = document.createElement('button')
    inner.appendChild(button)
    render(<WaitGame />)
    act(() => { button.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true, composed: true, cancelable: true })) })
    expect(screen.queryByTestId('wait-game')).toBeNull()
    host.remove()
  })

  it('stops the game when the wait surface goes away', () => {
    const { unmount } = render(<WaitGame />)
    space()
    unmount()
    expect(engine.stop).toHaveBeenCalledTimes(1)
  })

  it('renders nothing when the engine cannot start', () => {
    engine.start.mockReturnValue(null)
    const { container } = render(<WaitGame />)
    space()
    expect(engine.start).toHaveBeenCalledTimes(1)
    expect(container).toBeEmptyDOMElement()
  })

  it('labels the game and its controls from the catalog', () => {
    render(<WaitGame />)
    space()
    expect(screen.getByRole('group', { name: 'Laundry folding game' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Reset game' }).textContent).toContain('Reset game')
  })

  // The UX lane read a tagline that vanished after the first stack and in small windows as a fault: the game has none,
  // and the caption holds only the how-to line.
  it('has no tagline that comes and goes, only the how-to line under the scene', () => {
    render(<WaitGame />)
    space()
    expect(screen.queryByText('Fold something while you wait.')).toBeNull()
    expect(screen.getByTestId('wait-game').querySelector('.laundry-caption')!.textContent).toBe('Drag clothes to the table, tap to fold, drag to the pile.')
  })

  it('has the engine rewrite its own labels when the language changes', async () => {
    render(<WaitGame />)
    space()
    const opts = engine.start.mock.calls[0][1] as { text: () => { folded: (n: number) => string } }
    const seen: string[] = []
    engine.retext.mockImplementation(() => { seen.push(opts.text().folded(1)) })
    const { default: i18n } = await import('i18next')
    i18n.addResourceBundle('de', 'translation', de, true, true) // the German catalog, so the switch has strings to switch to
    await act(async () => { await i18n.changeLanguage('de') })
    // the engine re-reads its strings after the switch, and gets the new language's, not the old one's
    expect(seen.at(-1)).toBe(i18n.getFixedT('de')('app.laundry_stacked', { value: '1' }))
    expect(seen.at(-1)).not.toBe('Stacked: 1')
    engine.retext.mockReset()
    await act(async () => { await i18n.changeLanguage('en') })
  })

  // The engine raises the count when an item lands on the pile, so the counter names that, not folding.
  it('labels the counter for what it counts: items stacked on the pile', () => {
    render(<WaitGame />)
    space()
    const opts = engine.start.mock.calls[0][1] as { text: () => { folded: (n: number) => string } }
    expect(opts.text().folded(2)).toBe('Stacked: 2')
  })

  // Each host sizes the game with its own utility class; the stylesheet sets no base height.
  it('leaves the game\'s height to the host that mounts it', () => {
    const base = laundryCss.match(/\.laundry-game\{([^}]*)\}/)![1]
    expect(base).not.toMatch(/(^|;)\s*height\s*:/)
  })

  it('shows exactly one hint line: the how-to, or the keyboard hint in its place, and nothing else hides the how-to', () => {
    const rules = laundryCss.replace(/\/\*[\s\S]*?\*\//g, '').split('}').map(r => r.trim()).filter(Boolean)
    // every rule that hides the how-to line (or the caption holding it)
    const hiding = rules.filter(r => /laundry-caption(-hint)?\s*\{[^]*display\s*:\s*none/.test(r) && !/^@media/.test(r))
    expect(hiding).toEqual(['.laundry-game:has(.laundry-hint.laundry-on) .laundry-caption{display:none'])
    // and the keyboard hint is hidden unless it is on
    expect(laundryCss).toMatch(/\.laundry-hint\{[^}]*display:none/)
    expect(laundryCss).toMatch(/\.laundry-hint\.laundry-on\{display:block\}/)
  })

  it('shows pointer users how to play from the start', () => {
    render(<WaitGame />)
    space()
    expect(screen.getByText('Drag clothes to the table, tap to fold, drag to the pile.')).toBeTruthy()
  })

  it('offers the game only in a window taller than 480 px', () => {
    const query = (matches: boolean) => vi.stubGlobal('matchMedia', (q: string) => ({ matches: matches && q.includes('max-height'), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
    query(true)
    const { unmount } = render(<WaitGame />)
    space()
    expect(screen.queryByTestId('wait-game')).toBeNull()
    unmount()
    query(false) // a taller window offers it
    render(<WaitGame />)
    space()
    expect(screen.getByTestId('wait-game')).toBeTruthy()
    vi.unstubAllGlobals()
  })
})

describe('WaitGame Space handling', () => {
  const press = (target: Element) => {
    const ev = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true })
    act(() => { target.dispatchEvent(ev) })
    return ev
  }
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

  it('leaves Space to a focused option with tabIndex -1', () => {
    render(<><div role="option" aria-selected="false" tabIndex={-1}>Retry</div><WaitGame /></>)
    const option = screen.getByRole('option')
    option.focus()
    expect(option).toHaveFocus()
    expect.soft(press(option).defaultPrevented).toBe(false)
    expect(press(document.body).defaultPrevented).toBe(false)
    expect(engine.start).not.toHaveBeenCalled()
  })

  it.each([document.body, document.documentElement])('starts on Space sent to the page root %s', root => {
    render(<WaitGame />)
    expect(press(root).defaultPrevented).toBe(true)
    expect(engine.start).toHaveBeenCalledTimes(1)
  })

  it('keeps the same game mounted when the window shrinks after Space', () => {
    const media = Object.assign(new EventTarget(), { matches: false })
    vi.stubGlobal('matchMedia', () => media)
    render(<WaitGame />)
    space()
    const game = screen.getByTestId('wait-game')
    for (const short of [true, false]) {
      media.matches = short
      act(() => { media.dispatchEvent(new Event('change')) })
      expect(screen.queryByTestId('wait-game')).toBe(game)
    }
    expect(engine.start).toHaveBeenCalledTimes(1)
    expect(engine.stop).not.toHaveBeenCalled()
  })

  it('leaves Space alone, unprevented, in a short window', () => {
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('max-height'), media: q, addEventListener: () => {}, removeEventListener: () => {} }))
    render(<WaitGame />)
    expect(press(document.body).defaultPrevented).toBe(false)
    expect(screen.queryByTestId('wait-game')).toBeNull()
  })

  it.each([0, 120])('leaves Space to a focused container with %i px to scroll', hidden => {
    render(<><div role="region" tabIndex={-1} style={{ overflowY: 'auto' }} /><WaitGame /></>)
    const region = screen.getByRole('region')
    vi.spyOn(region, 'clientHeight', 'get').mockReturnValue(200)
    vi.spyOn(region, 'scrollHeight', 'get').mockReturnValue(200 + hidden)
    region.focus()
    expect(press(region).defaultPrevented).toBe(false)
    expect(screen.queryByTestId('wait-game')).toBeNull()
  })
})

describe('laundry chrome', () => {
  it('lets the counter and button wrap, with the button growing with its label rather than a fixed height', () => {
    render(<WaitGame />)
    space()
    const btn = screen.getByRole('button', { name: 'Reset game' })
    expect(btn.className).toContain('min-h-9')
    expect(btn.className).not.toMatch(/(^|\s)h-9(\s|$)/)
    expect(laundryCss).toMatch(/\.laundry-hud\{[^}]*flex-wrap:wrap/)
  })

  it('puts the keyboard hint after the counter row in the same column, never beside it', () => {
    render(<WaitGame />)
    space()
    const hud = screen.getByTestId('wait-game').querySelector('.laundry-hud')!
    const hint = screen.getByTestId('wait-game').querySelector('.laundry-hint')!
    expect(hud.parentElement).toBe(hint.parentElement)
    expect(hud.compareDocumentPosition(hint) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('reserves no width in the game chrome from a fixed pixel count', () => {
    expect(laundryCss).not.toMatch(/calc\(\s*100%\s*-\s*\d+px\s*\)/)
  })
})

describe('laundry catalog', () => {
  const catalogs = import.meta.glob('../../i18n/locales/*.json', { eager: true, import: 'default' }) as Record<string, { app?: Record<string, string> }>
  it('names the game on the reset control, and shows how to play, in every locale', () => {
    const files = Object.keys(catalogs)
    expect(files.length).toBeGreaterThanOrEqual(13)
    for (const f of files) {
      const app = catalogs[f].app ?? {}
      if (f.endsWith('/en.json')) continue
      expect(app.laundry_reset_game, f).toBeTruthy()
      expect(app.laundry_pointer_hint, f).toBeTruthy()
      expect(app.laundry_pile, f).toBeTruthy()
      expect(app.laundry_start_over, f).toBeUndefined()
      // The help text names the reset control once: a leftover of the old wording beside the new one reads as a garbled phrase.
      // (en-XA is a generated pseudo-locale: its help text is transliterated, so the label is not found verbatim there.)
      if (!f.endsWith('/en-XA.json')) expect(app.laundry_help.split(app.laundry_reset_game).length - 1, f).toBe(1)
    }
  })
})
