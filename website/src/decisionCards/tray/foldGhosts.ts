/**
 * The face a fold leaves behind (`foldMotion`): the row the tray folds out of, or the pill it
 * unfolds from. React renders only the face the tray shows now, so the one it showed is kept as a
 * still copy, taken from the page as the fold starts, and drawn going inside the plate (the row
 * shrinking with it, the pill at its own size) while it fades out over the first part of the fold.
 * A copy takes no press, no focus and no place in the accessibility tree, and names no test id.
 *
 * A fold taken over mid-way copies the face as it is drawn then (its opacity) and keeps the copies
 * still going, each fading from where it stands, so no face goes in one frame.
 *
 * A row folding away with a card at its open size (open, still closing, or answered and not yet
 * gone) is copied twice: the whole face ('ink') over a copy of only that card's own background
 * ('surface', `tray.css`). That card stands over the composer or the page, so the whole face goes
 * first while the background still covers what is under the card, and the background goes after
 * (`foldCoverOpacity`): no frame shows the card's words over the page's own.
 */
import { drawFace, faceIn, foldCoverOpacity, foldOutOpacity, type Plate, type Size } from './foldMotion'

/** *part*: the whole face; or, for a row that folds with a card at its open size, the whole face going first ('ink') or that card's background alone ('surface'). */
interface Ghost { el: HTMLElement; size: Size; big: boolean; o0: number; part: '' | 'ink' | 'surface' }

/** What a copy must not carry: it names nothing the live face names. */
const DROP = ['id', 'data-testid', 'data-tray-face', 'data-tray-toggle', 'tabindex', 'aria-label', 'aria-labelledby', 'aria-describedby', 'aria-controls']

const opacityOf = (el: HTMLElement): number => {
  const o = parseFloat(el.style.opacity)
  return Number.isFinite(o) ? o : 1
}

export class FoldGhosts {
  private list: Ghost[] = []

  /** How many copies are going now. */
  get size(): number { return this.list.length }

  /**
   * Copy *face* into *host* as a fold starts from it: *size* is its box, *big* whether it is the
   * row (drawn at the plate's size) or the pill (at its own).
   */
  take(host: HTMLElement, face: HTMLElement, size: Size, big: boolean): void {
    for (const g of this.list) g.o0 = opacityOf(g.el)
    const split = big && !!face.querySelector('[data-card-large]')
    for (const part of split ? (['surface', 'ink'] as const) : ([''] as const)) this.copy(host, face, size, big, part)
  }

  private copy(host: HTMLElement, face: HTMLElement, size: Size, big: boolean, part: Ghost['part']): void {
    const el = face.cloneNode(true) as HTMLElement
    const all = [el, ...el.querySelectorAll<HTMLElement>('*')]
    for (const e of all) for (const a of DROP) e.removeAttribute(a)
    el.setAttribute('aria-hidden', 'true')
    el.setAttribute('inert', '')
    el.setAttribute('data-tray-face-out', part)
    const o0 = opacityOf(face)
    Object.assign(el.style, {
      position: 'absolute', left: '0px', top: '0px', margin: '0px', width: `${size.w}px`, height: `${size.h}px`,
      pointerEvents: 'none', transform: '', transformOrigin: '0 0', opacity: o0.toFixed(3),
    })
    host.appendChild(el)
    // The row stands where it was scrolled to (a copy starts at its start).
    const src = face.querySelectorAll<HTMLElement>('*'), dst = el.querySelectorAll<HTMLElement>('*')
    src.forEach((s, i) => { if (s.scrollLeft && dst[i]) dst[i].scrollLeft = s.scrollLeft })
    this.list.push({ el, size, big, o0, part })
  }

  /** Draw every copy in *plate* at time share *u* of the fold that runs now. */
  draw(plate: Plate, u: number): void {
    for (const g of this.list) drawFace(g.el, { ...faceIn(plate, g.size, g.big), opacity: g.o0 * (g.part === 'surface' ? foldCoverOpacity(u) : foldOutOpacity(u)) })
  }

  /** The fold has ended (or never ran): the copies go. */
  clear(): void {
    for (const g of this.list) g.el.remove()
    this.list = []
  }
}
