import { CREDENTIAL_TAG_RE } from '../components/RedactionCards'

/** The credential records that fit what `read` leaves of a stored reply.
 *
 *  The gateway numbers the credential tags of the stored text, and the renderer those of the
 *  text it is given. So the record of a tag that `read` takes out leaves with it, and the
 *  later ones move up. Else a card would name, and reveal, the value of another tag.
 *
 *  Two tags look the same, so `read` gets each with its number in place of its last word.
 *  The length stays: what `read` takes out can depend on it (a card's text has a limit). */
export function shownRedactions(stored: string, redactions: unknown, read: (text: string) => string): unknown {
  if (!Array.isArray(redactions) || !redactions.length) return redactions
  const numbered: string[] = []
  const shown = read(stored.replace(CREDENTIAL_TAG_RE, tag => {
    const own = tag.replace('credential', String(numbered.length).padStart('credential'.length, '0'))
    numbered.push(own)
    return own
  }))
  // The reply spells such a number itself, so it cannot tell which tag stayed: no card reveals.
  if (numbered.some(own => stored.includes(own))) return []
  const stayed = numbered.flatMap((own, ordinal) => (shown.includes(own) ? [ordinal] : []))
  // Nothing was taken out: the same list, so a memoized renderer keeps its props.
  if (stayed.length === numbered.length) return redactions
  return redactions.flatMap(r => {
    const to = stayed.indexOf(r?.ordinal)
    return to < 0 ? [] : [{ ...r, ordinal: to }]
  })
}
