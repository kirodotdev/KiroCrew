/** An open face between two heights while its evidence unfolds or folds (`RowMotion.stretch`): it stands on the
 *  card's bottom edge as tall as the card, its evidence takes what the rest of it leaves, and nothing is scaled. */
const boxes = (face: HTMLElement) => {
  const evidence = face.querySelector<HTMLElement>('[data-card-evidence]')
  return evidence ? [evidence, evidence.firstElementChild as HTMLElement] : []
}
const tall = (el?: HTMLElement) => (el && parseFloat(getComputedStyle(el).height)) || 0
/** How tall *face* is beside its evidence. */
export const besideEvidence = (face: HTMLElement) => tall(face) - tall(boxes(face)[0])

/** *face* back at its own size. */
export function clearStretch(face: HTMLElement): void {
  const [evidence, clip] = boxes(face)
  face.style.minHeight = ''
  if (!evidence) return
  evidence.style.maxHeight = clip.style.minHeight = ''
  // On the next frame, when what still scrolls has been measured at this size; not while it is drawn again.
  requestAnimationFrame(() => { if (!evidence.style.maxHeight) delete evidence.dataset.growing })
}

/** *face* drawn *h* tall, its evidence marked `data-growing` until the frame after `clearStretch`, its evidence scrolled *scroll* down: unfolding, the evidence scrolls; folding, the folded box in it. */
export function drawStretch(face: HTMLElement, h: number, beside: number, scroll: number): void {
  const [evidence, clip] = boxes(face)
  if (!evidence) return
  face.style.minHeight = `${h.toFixed(2)}px`
  evidence.dataset.growing = ''
  evidence.style.maxHeight = clip.style.minHeight = `${Math.max(0, h - beside).toFixed(2)}px`
  for (const el of [evidence, clip]) if (Math.abs(el.scrollTop - scroll) > 0.5) el.scrollTop = scroll
}
