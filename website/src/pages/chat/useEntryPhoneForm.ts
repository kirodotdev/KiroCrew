import { useState } from 'react'

/**
 * The phone form as it was when the reader entered this chat or last changed the
 * top-down setting, for the top-down gate alone. Crossing the 768px breakpoint
 * flips the layout, which reverses the turn blocks and moves the transcript, and
 * a moved inline app frame reloads with its unsent input lost. So a resize, a
 * rotation or a touch-layout change after that moment keeps the layout the chat
 * was entered in. Entering a chat or changing the setting replaces or flips the
 * transcript anyway, so the live form is read again then: a phone always enters
 * in the phone form.
 *
 * `phone` is the live form (`useIsMobile`), passed in so the ~31 suites that
 * partial-mock that module keep working. `entry` names the chat (its slot key).
 */
export function useEntryPhoneForm(phone: boolean, entry: string | null | undefined, setting: boolean): boolean {
  const [held, setHeld] = useState({ entry, setting, phone })
  if (held.entry !== entry || held.setting !== setting) {
    // React's derived-state pattern: the render that sees the new chat or
    // setting reads the live form, and the stored copy follows in the same pass.
    setHeld({ entry, setting, phone })
    return phone
  }
  return held.phone
}
