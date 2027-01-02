import { lazyRetry } from '../components/lazyRetry'
import { loadChangeCard } from '../components/unpromptedChunkLoads'
import { i18nT } from '../i18n/t'
import type { ChangeCardProps } from './ChangeCard'
import { useCardCorners } from './cardCorners'

/**
 * The change card (`ChangeCard`, with its kind bodies and registry), loaded with
 * the first live card a chat draws instead of with the dashboard: most chats
 * never draw one.
 *
 * While the chunk loads, the row shows the card's title in the card's frame,
 * without its buttons. A failed load shows its notice in the row, with Try Again.
 * No hand-off: the card may hold a typed secret, and the composer beside it an unsent draft.
 */
// Every load after the first is a Try Again (lazyRetry builds a new lazy() for
// each, and a loaded chunk is shared by every row), so it resolves no sooner than
// this after it starts. The press on Try Again is reader input inside the
// transcript, which holds the chat's follow for SCROLL_SETTLE_MS (150 ms,
// hooks/virtualizer); a card that mounted inside that hold grew under the
// composer, its buttons hidden.
// shortcut: a fixed wait past the hold; drop it if a click stops holding follow.
const RETRY_SETTLE_MS = 200
let loads = 0

const load = async () => {
  const settled = loads++ > 0 ? new Promise(resolve => setTimeout(resolve, RETRY_SETTLE_MS)) : null
  const m = await loadChangeCard()
  await settled
  return m
}

const LoadedChangeCard = lazyRetry<ChangeCardProps>(load, {
  layout: 'block',
  title: () => i18nT('components.changeCards.card_load_failed'),
  scope: 'change-card',
  read: true,
  askAgent: false,
})

export default function ChangeCard(props: ChangeCardProps) {
  const corners = useCardCorners()
  const frame = (
    <div
      className={`${corners} border border-border bg-card text-card-fg px-4 py-1.5`}
      aria-busy="true"
      data-testid="change-card-loading"
    >
      <div className="flex min-h-11 items-center text-[13px] text-text break-words">{props.card.title || props.card.kind}</div>
    </div>
  )
  return <LoadedChangeCard {...props} loading={frame} />
}
