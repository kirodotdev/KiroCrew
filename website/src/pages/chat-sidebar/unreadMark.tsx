/** The mark that leads a session row's last-message line: the unread dot, or
 *  the hollow ring "Unread, then newest" puts on the open chat it holds in the
 *  unread part. `SessionRow` places it. */
import type { ReactNode } from 'react'
import { i18nT } from '../../i18n/t'

// It is the ONE state whose marker is not accompanied by its own words: the
// secondary line it leads is `last_message`, which says what the agent said,
// not that you have not read it. So unlike the row's state glyphs, each of which
// sits directly in front of the label naming it and is therefore `aria-hidden`,
// this mark keeps a real accessible name and a tooltip.
//
// A DOT, so it keeps its own size: `ROW_ICON_PX` sizes the lucide glyphs,
// whose ink covers a fraction of their box, while a filled disc covers all
// of it. At 10px it reads as heavier than every state that outranks it.
// `--ok`, not `--accent`: this dot signals STATE (the agent finished and
// the result is unread), so it reads the semantic status token that the
// `recent` status chip (`SESSION_FILTERS`) and the connection-status dot (InstancesPanel's
// `bg-ok`) already use, not the brand/interactive color. A theme where
// the two hues differ can then keep the status cue distinct from
// ordinary accent chrome.
export function unreadMark(kind: 'unread' | 'held' | null): ReactNode {
  if (kind === 'unread') {
    return <span className="w-2 h-2 rounded-full shrink-0" style={{ background: 'var(--ok)' }}
      role="img" aria-label={i18nT('pages.chatSidebar.agent_finished_your_turn')}
      title={i18nT('pages.chatSidebar.agent_finished_your_turn')} />
  }
  // The held open chat is read: the same dot as a hollow ring, in the same
  // slot, so nothing shifts, and a name that says why the row has not moved.
  if (kind === 'held') {
    return <span className="w-2 h-2 rounded-full shrink-0 border" style={{ borderColor: 'var(--ok)' }}
      role="img" aria-label={i18nT('pages.chatSidebar.held_until_next_chat')}
      title={i18nT('pages.chatSidebar.held_until_next_chat')} data-held-unread />
  }
  return null
}
