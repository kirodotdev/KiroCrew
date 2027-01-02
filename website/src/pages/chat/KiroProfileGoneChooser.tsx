import { useEffect, useState } from 'react'

import { useKasLoginStatus } from '../../hooks/useKasLogin'
import { KiroProfileChange } from '../developer/KiroProfileChange'

const PAGE_OPENED_AT = Date.now()
/** The refused turns whose chooser already opened on this page. */
const opened = new Set<string>()

/**
 * The profile chooser of Settings > Kiro account, opened by itself over the chat row of a
 * turn just refused because its Kiro profile was deleted. Once per row, and never for one
 * from before this page was opened: its text names the place in Settings. Nothing opens
 * for a person who may not change the profile.
 *
 * shortcut: "just refused" compares the gateway's clock with the browser's, so with clocks
 * apart it may stay closed, or open once for an older row; carry the age if that matters.
 */
export default function KiroProfileGoneChooser({ id, ts }: { id: string | undefined; ts: string | undefined }) {
  const { data: status } = useKasLoginStatus()
  const [open, setOpen] = useState(false)
  const canChange = status?.can_change_profile === true
  useEffect(() => {
    if (!canChange || !id || !ts || opened.has(id) || !(Date.parse(ts) >= PAGE_OPENED_AT)) return
    opened.add(id)
    setOpen(true)
  }, [canChange, id, ts])
  return open ? <KiroProfileChange auto /> : null
}
