/** An open face between two heights, as a keyboard comes or goes under it (`RowMotion.stretch`): it stands on the
 *  card's bottom edge as tall as the card, its evidence takes what the rest of it leaves, and nothing is scaled.
 *  What the owner scrolled to stays where it is. */
const boxes = (face: HTMLElement) => {
  const evidence = face.querySelector<HTMLElement>('[data-card-evidence]')
  return evidence ? [evidence, evidence.firstElementChild as HTMLElement] : []
}
const tall = (el?: HTMLElement) => (el && parseFloat(getComputedStyle(el).height)) || 0
/** How tall *face* is beside its evidence. */
export const besideEvidence = (face: HTMLElement) => tall(face) - tall(boxes(face)[0])

/** The room of the card's reply box (`CardReply`) on its way open or shut with the card: how tall it is drawn, and how tall it will be. */
export interface Fold { el: HTMLElement; from: number; to: number }
/** Told by a fold that begins to open or shut. */
export const FOLD_TURNS = 'foldturns'
/** Told to a fold that is let go. */
export const FOLD_LET_GO = 'foldletgo'
export const foldLed = (el: HTMLElement) => el.style.minHeight !== ''
/** *face*'s fold where it is not yet as tall as it will be. */
export function foldOf(face: HTMLElement): Fold | null {
  const el = face.querySelector<HTMLElement>('[data-card-fold]')
  if (!el) return null
  const from = el.offsetHeight, to = el.dataset.cardFold === 'shut' ? 0 : (el.firstElementChild as HTMLElement).offsetHeight
  return Math.abs(from - to) < 0.5 && !foldLed(el) ? null : { el, from, to }
}
/** Drawn *h* tall, whatever its own motion says. */
export const drawFold = ({ el }: Fold, h: number) => { el.style.minHeight = el.style.maxHeight = `${h.toFixed(2)}px` }
/** Its card laid out as it will be with *fold* at its end, to be measured. */
export const layFold = (fold: Fold) => drawFold(fold, fold.to)
/** Its own height again. */
export function leaveFold({ el }: Fold): void {
  el.style.minHeight = el.style.maxHeight = ''
  el.dispatchEvent(new Event(FOLD_LET_GO))
}

/** *face* back at its own size. */
export function clearStretch(face: HTMLElement): void {
  const [evidence, inner] = boxes(face)
  face.style.minHeight = ''
  if (evidence) evidence.style.maxHeight = inner.style.minHeight = ''
}

/** *face* drawn *h* tall. */
export function drawStretch(face: HTMLElement, h: number, beside: number): void {
  const [evidence, inner] = boxes(face)
  if (!evidence) return
  face.style.minHeight = `${h.toFixed(2)}px`
  evidence.style.maxHeight = inner.style.minHeight = `${Math.max(0, h - beside).toFixed(2)}px`
}
