import { lazyRetry } from '../../components/lazyRetry'
import { loadErrorCard } from '../../components/unpromptedChunkLoads'
import { i18nT } from '../../i18n/t'
import { retryProse, startNoticeKey } from './errorCardKinds'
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
const LoadedErrorCard = lazyRetry<ErrorCardProps>(() => loadErrorCard().then(m => ({ default: m.ErrorCard })), {
  layout: 'block',
  title: () => i18nT('pages.chat.errorCard.load_failed'),
  scope: 'error-card',
  read: true,
  askAgent: false,
})

export function ErrorCard(props: ErrorCardProps) {
  const startNotice = startNoticeKey(props.meta)
  const text = startNotice ? i18nT(startNotice) : (props.onContinue && (props.resumeContent ?? retryProse(props.content))) || props.content
  const diagnosis = (busy: boolean) => (
    <div
      className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 text-sm text-text break-words"
      aria-busy={busy || undefined}
      data-testid={busy ? 'error-card-loading' : undefined}
    >
      {text}
    </div>
  )
  return <LoadedErrorCard {...props} loading={diagnosis(true)} keepOnFailure={diagnosis(false)} />
}
