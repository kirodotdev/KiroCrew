import { fireEvent } from '@testing-library/react'

/** A change of a field as a browser reports it, with what made it as its `inputType`: typing by
 *  default. `fireEvent.change` has none, so it stands for a script's (`isOwnInput`). */
export function editField(el: Element, value: string, inputType = 'insertText'): void {
  fireEvent.input(el, { target: { value }, inputType })
}
