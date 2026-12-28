import { i18nT } from '../../i18n/t'
import { lazyRetry } from '../lazyRetry'
import { useConversationsWithWaitingDrafts, waitingOnYouConversationKey } from './drafts'
import { useConversationsWithWaitingNotices } from './useWaitingOnYouActions'
import type { WaitingOnYouStackProps } from './WaitingOnYouStack'

// A failed load shows its notice above the message box instead of throwing to the
// chat route's error boundary. No hand-off: the composer below may hold a draft.
const WaitingOnYouStack = lazyRetry(() => import('./WaitingOnYouStack'), {
  layout: 'block',
  title: () => i18nT('components.errorBoundary.something_went_wrong'),
  scope: 'waiting-on-you-stack',
  askAgent: false,
})

/** The stack mounts only while it has something to show: a pinned ask, or a gone
 *  ask's unsent note or refusal. A session with none loads no chunk and runs none
 *  of the stack's store reads on each composer render. */
export default function LazyWaitingOnYouStack(props: WaitingOnYouStackProps) {
  const draftConversations = useConversationsWithWaitingDrafts()
  const noticeConversations = useConversationsWithWaitingNotices()
  const { slotKey, incarnation, asks } = props
  const conversation = slotKey ? waitingOnYouConversationKey(slotKey, incarnation) : ''
  if (!asks.length && !(conversation && (draftConversations.has(conversation) || noticeConversations.has(conversation)))) return null
  return <WaitingOnYouStack {...props} />
}
