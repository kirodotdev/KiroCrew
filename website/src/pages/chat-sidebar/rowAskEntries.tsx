/** The sidebar row's status entries for an ask the agent put to the person:
 *  a pinned waiting-on-you ask. It ranks with the
 *  owed decisions in `SessionRow`'s status chain, above every "working" signal. */
import { ActionForYouRowLine } from '../../components/waitingOnYou/LazyActionForYouStatus'
import { actionForYou } from '../../lib/waitingOnYou'
import type { ChatSlot } from '../../types'

/** A pinned ask, shown below a live question card and above a loop's
 *  `[OPTIONS:]` wait: the agent declared it, so it is the more specific ask. */
export function actionForYouRowEntry(s: Pick<ChatSlot, 'waiting_on_you' | 'pending_approval' | 'needs_input'>, lineCls: string, iconPx: number) {
  return {
    key: 'waiting_on_you',
    when: !!actionForYou(s),
    build: () => <ActionForYouRowLine slot={s} lineCls={lineCls} iconPx={iconPx} />,
  }
}
