import type { ReactNode } from 'react'
import { useFirstScreenOver } from '../lib/firstScreen'

/** Mounts *children* once the session list and the open chat are on screen (`lib/firstScreen`).
 *  For a layer nobody can use before that: its code and its reads then load after them. */
export default function AfterFirstScreen({ children }: { children: ReactNode }) {
  return useFirstScreenOver() ? <>{children}</> : null
}
