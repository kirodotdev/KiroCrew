/**
 * The resting row making place: a card that comes, or an order picked in the settings, moves the
 * cards from where they stood to where they stand now, and the new card fades in. The tray, wider by
 * a card, goes to its new place from its old left edge. With a card open or a motion running the row
 * has its own clock (`rowMotion`) and nothing here runs.
 */
import { EASE_GROW, SHIFT_MS } from './constants'
import { cssEase, type Pace } from './pace'
import type { TraySlide } from './traySlide'

/** The page's left edges of the tray and of each card's place in the row, by card id. */
export interface RowPlaces { tray: number; slots: ReadonlyMap<string, number> }

const slotsOf = (strip: HTMLElement) => [...strip.querySelectorAll<HTMLElement>('[data-testid=decision-card-slot]')]
const idOf = (s: HTMLElement) => s.dataset.cardId ?? ''

/** What sends the row's cards to new places: a card not in *was* came, or the ones that stayed are in another order. */
export function rowChange(was: ReadonlyMap<string, unknown>, slots: readonly HTMLElement[]): { came: boolean; turned: boolean } {
  const ids = slots.map(idOf), kept = ids.filter(id => was.has(id))
  return { came: kept.length < ids.length, turned: kept.join('\n') !== [...was.keys()].filter(id => kept.includes(id)).join('\n') }
}

export class RowShift {
  /** The row as it last stood at rest; null while it is not on the page. */
  last: RowPlaces | null = null
  /** Told on every frame the cards travel, from the one they set out on: each is drawn, and read, somewhere on its way. */
  onStep: (() => void) | null = null
  /** Told when the cards have reached their places. */
  onRest: (() => void) | null = null
  private ways = new Set<Animation>()
  private raf = 0

  note(tray: HTMLElement, strip: HTMLElement): void {
    this.last = { tray: tray.getBoundingClientRect().left, slots: new Map(slotsOf(strip).map(s => [idOf(s), s.getBoundingClientRect().left])) }
  }

  /** Every card stands in its place at once, so the row can be read. */
  stop(): void {
    const ways = [...this.ways]
    this.ways.clear()
    cancelAnimationFrame(this.raf)
    for (const a of ways) a.cancel()
  }

  /** The row is laid out anew: it moves there from *was*. *slide* moves the tray, on a page where it does not fill its area; there the row goes at the sidebar's *pace*. */
  run(was: RowPlaces | null, tray: HTMLElement, strip: HTMLElement, slide: TraySlide | null, reduced: boolean, pace?: Pace): void {
    if (reduced || !was || !was.slots.size || !strip.animate) return
    const slots = slotsOf(strip), { came, turned } = rowChange(was.slots, slots)
    if (!came && !turned) return
    // Drawn from the old left edge first, so the cards' own way is read from there.
    if (slide && came) slide.keep(tray, was.tray)
    const timing = pace ? { duration: pace.ms, easing: cssEase(pace) } : { duration: SHIFT_MS, easing: `cubic-bezier(${EASE_GROW.join(',')})` }
    const wide = strip.clientWidth || Infinity
    for (const s of slots) {
      const from = was.slots.get(idOf(s)), dx = from === undefined ? 0 : from - s.getBoundingClientRect().left
      // A card from further off than the row is wide was out of view (it waited at the far end): it fades in as a new one does.
      if (from === undefined || Math.abs(dx) > wide) { s.animate([{ opacity: 0 }, { opacity: 1 }], pace ? timing : { duration: SHIFT_MS, easing: 'ease-out' }); continue }
      if (Math.abs(dx) > 0.5) this.travel(s.animate([{ translate: `${dx.toFixed(2)}px 0` }, { translate: '0 0' }], timing))
    }
    cancelAnimationFrame(this.raf)
    this.step()
  }

  private step = (): void => {
    if (!this.ways.size) return
    this.onStep?.()
    this.raf = requestAnimationFrame(this.step)
  }

  private travel(a: Animation): void {
    this.ways.add(a)
    a.onfinish = () => { if (this.ways.delete(a) && !this.ways.size) this.onRest?.() }
  }
}
