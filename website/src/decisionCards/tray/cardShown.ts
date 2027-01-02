/** How much of a card the row shows (`rowMotion`): all of it, the part an end of the row leaves, or none; and how far it is dimmed. */
import { BESIDE_VAR } from './trayMotion'

/** A card the row hides is out of the tab order and takes no taps (`inert`); one it shows is back in both. */
export const shown = (card: HTMLElement, on: boolean) => { card.style.opacity = on ? '' : '0'; card.style.pointerEvents = ''; card.inert = !on }
/**
 * A small card the phone's resting row cuts at an end, drawn at *o*: less than half in view it takes no
 * taps, but it stays focusable (focusing it scrolls the row to it).
 */
export const cutTo = (card: HTMLElement, o: number, half: boolean) => {
  if (o >= 1) { if (card.dataset.cut) { delete card.dataset.cut; shown(card, true) } return }
  card.dataset.cut = '1'; card.inert = false
  const op = o <= 0 ? '0' : o.toFixed(3), taps = half ? '' : 'none'
  if (card.style.opacity !== op) card.style.opacity = op
  if (card.style.pointerEvents !== taps) card.style.pointerEvents = taps
}
/** A card the motion draws is no longer cut: it takes taps again (focusing a cut card may open it). */
export const uncut = (card: HTMLElement) => { if (!card.dataset.cut) return; delete card.dataset.cut; card.style.pointerEvents = '' }
/** How far *card* is dimmed as one beside a phone's open card, 0 to 1: its veil and its Bot read it (`tray.css`). */
export const dimmed = (card: HTMLElement, far: number) => {
  const v = far < 0.0005 ? '' : far.toFixed(3)
  if (card.style.getPropertyValue(BESIDE_VAR) !== v) card.style.setProperty(BESIDE_VAR, v)
}
