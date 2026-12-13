import { useEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { IconButton } from '../../components/ui'
import { cn } from '../../lib/utils'
import { useLatchedRunning } from '../../hooks/useLatchedRunning'
import { i18nT } from '../../i18n/t'
import { timeAgo } from '../../utils/timeAgo'

/** How long an accepted refresh waits for the bot's thread to report the turn it
 *  started. The send's receipt can land before the thread's running flag does, and a
 *  flag that never arrives (the socket is down) must not leave the button spinning. */
export const REFRESH_START_WAIT_MS = 10_000

/** When the bot last wrote a value on its page, in ms, 0 when it never has: the
 *  newest of the read's `written_at` stamps, one per agentic cell. */
export function lastWrittenAt(read: Record<string, unknown> | null): number {
  const stamps = read?.written_at
  if (!stamps || typeof stamps !== 'object') return 0
  let newest = 0
  for (const stamp of Object.values(stamps)) {
    const at = typeof stamp === 'string' ? Date.parse(stamp) : NaN
    if (at > newest) newest = at
  }
  return newest
}

/** When the bot last wrote a value on its page, as a line of its own above the page:
 *  in flow, so it covers none of the page, and left-aligned, so the corner controls
 *  floated over its right end cover none of it. Nothing when the bot never has. */
export function CrewDashboardUpdated({ id, writtenAt }: { id: string; writtenAt: number }) {
  if (writtenAt <= 0) return null
  return (
    <p id={id} className="shrink-0 m-0 h-9 flex items-center px-3 text-[12px] text-muted" data-testid="crew-dashboard-updated">
      {i18nT('pages.membersPage.notes_updated', { when: timeAgo(writtenAt / 1000) })}
    </p>
  )
}

/**
 * The Dashboard tab's Refresh button.
 *
 * The page's values are the bot's own writes, so only the bot can bring them up to
 * date. Refresh sends a fixed request into the bot's own thread the way a page's reply
 * button does: at once when one-click send is on (`onSend`), into the chat box when it
 * is off (`onAct`). A refused send goes into the chat box too, and a send whose
 * delivery is unknown is only reported, because sending it again could run the turn
 * twice. Progress shows from the click until the turn it started ends.
 */
export default function CrewDashboardRefresh({ scope, name, running, describedBy, onSend, onAct, onRefused, onUnsure, className }: {
  /** Whose thread `running` describes; a different bot starts with no progress shown. */
  scope: string
  /** The bot's display name, for the button's label. */
  name: string
  /** The bot's own thread is running a turn. */
  running: boolean
  /** The id of the line saying when the bot last wrote the page, when it shows. */
  describedBy?: string
  onSend?: (text: string) => Promise<'sent' | 'off' | 'refused' | 'failed' | 'unknown'>
  onAct?: (text: string) => void
  /** The send was refused and the request is in the chat box; `failed` is false when
   *  one-click send is off, which is the person's choice and not a fault. */
  onRefused: (failed: boolean) => void
  /** The send may or may not have reached the thread. */
  onUnsure: (text: string) => void
  /** Classes for the button, so the host can float and hide it. */
  className?: string
}) {
  // Latched: between two tool calls of one turn the thread reads idle for a beat.
  const busy = useLatchedRunning(scope, running)
  const [phase, setPhase] = useState<'idle' | 'sending' | 'sent'>('idle')
  const sawTurn = useRef(false)
  useEffect(() => {
    if (phase !== 'sent') return
    if (busy) { sawTurn.current = true; return }
    if (sawTurn.current) { setPhase('idle'); return }
    const timer = setTimeout(() => setPhase('idle'), REFRESH_START_WAIT_MS)
    return () => clearTimeout(timer)
  }, [phase, busy])
  if (!onSend && !onAct) return null
  const refreshing = phase !== 'idle'
  // Shown while it runs, so the progress does not hide when the pointer leaves.
  const shownClass = cn(className, refreshing && 'opacity-100')

  const onClick = () => {
    if (refreshing) return
    const text = i18nT('pages.membersPage.dashboard_refresh_request')
    if (!onSend) { onAct?.(text); return }
    const refused = (failed: boolean) => { setPhase('idle'); onAct?.(text); onRefused(failed) }
    sawTurn.current = false
    setPhase('sending')
    onSend(text).then((outcome) => {
      if (outcome === 'sent') setPhase('sent')
      else if (outcome === 'unknown') { setPhase('idle'); onUnsure(text) }
      else refused(outcome !== 'off')
    }, () => refused(true))
  }

  return (
    // Held with `aria-disabled` and the guard above, never native `disabled`:
    // disabling the button just pressed would move focus to the page body.
    <IconButton
      onClick={onClick}
      aria-disabled={refreshing || undefined}
      aria-busy={refreshing || undefined}
      aria-describedby={describedBy}
      className={shownClass}
      // The label says what a click does: sends at once, or only fills the chat box.
      aria-label={i18nT(refreshing ? 'pages.membersPage.dashboard_refreshing'
        : onSend ? 'pages.membersPage.dashboard_refresh' : 'pages.membersPage.dashboard_refresh_draft', { name })}
      data-testid="crew-dashboard-refresh"
    >
      <RefreshCw size={14} aria-hidden="true" className={refreshing ? 'animate-spin' : undefined} />
    </IconButton>
  )
}
