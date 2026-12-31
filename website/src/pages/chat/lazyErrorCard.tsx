import { lazyRetry } from '../../components/lazyRetry'
import { i18nT } from '../../i18n/t'
import type { ErrorCardProps } from './ErrorCard'

/**
 * The transcript's error card (`ErrorCard`), loaded with the first error row a
 * chat draws instead of with the dashboard. Which row is which kind is read
 * without the card (`errorCardKinds`).
 *
 * While the chunk loads, the row shows the error's text in the card's frame,
 * without its buttons. A failed load shows its notice in the row, with Try Again.
 * No hand-off: the chat's composer below the row can hold an unsent draft.
 */
const LoadedErrorCard = lazyRetry<ErrorCardProps>(() => import('./ErrorCard').then(m => ({ default: m.ErrorCard })), {
  layout: 'block',
  title: () => i18nT('pages.chat.errorCard.load_failed'),
  scope: 'error-card',
  askAgent: false,
})

export function ErrorCard(props: ErrorCardProps) {
  const loading = (
    <div
      className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 text-sm text-text break-words"
      aria-busy="true"
      data-testid="error-card-loading"
    >
      {props.content}
    </div>
  )
  return <LoadedErrorCard {...props} loading={loading} />
}
