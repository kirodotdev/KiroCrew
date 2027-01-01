import { useRef, type MouseEvent } from 'react'

/** Answering an item puts the next item's card in the same place, so the second half
 *  of a double press would answer that one too. For the element that holds the cards:
 *  a repeat of a press (`detail` counts the presses made in quick succession at one
 *  place) counts only on the card the first press landed on. */
export function useRepeatPressGuard(cardId: string | null): (e: MouseEvent) => void {
  const pressed = useRef<string | null>(null)
  return e => {
    if (e.detail > 1 && pressed.current !== cardId) { e.preventDefault(); e.stopPropagation() }
    else pressed.current = cardId
  }
}
