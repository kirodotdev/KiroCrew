/**
 * The page a change card in a messaging channel links to for a secret's value.
 *
 * A `secret.save` card raised from the owner's Slack message is shown in that
 * thread with no Apply: the value would pass through the vendor there. Its link
 * opens this page, which draws the one card with its one field, so the value is
 * typed here and sent only to the card's own step (`/api/secrets`). The page is
 * behind the dashboard's sign-in like every other page, and it holds no state of
 * its own: the card is the gateway's, read and folded as the chat reads it.
 */
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { cardsApi, CHANGE_CARDS_QUERY_PREFIX } from '../api/cards'
import ChangeCard from '../cards/ChangeCard'
import { useCardAuthor } from '../cards/cardAuthor'
import { useChangeCards } from '../cards/useChangeCards'
import ErrorNotice from '../components/ErrorNotice'
import { PageHeader } from '../components/ui'
import { errMessage } from '../utils/thunkError'

/** The one kind this page draws. */
export const SECRET_CARD_KIND = 'secret.save'

/** Every chat's cards, read once to find which chat this card is in. */
export const cardLocateQueryKey = (cardId: string) => [...CHANGE_CARDS_QUERY_PREFIX, 'locate', cardId] as const

export default function CardSecretPage() {
  const { cardId = '' } = useParams<{ cardId: string }>()
  const { t } = useTranslation()
  const author = useCardAuthor()
  const located = useQuery({
    queryKey: cardLocateQueryKey(cardId),
    queryFn: () => cardsApi.pending(''),
    enabled: !!cardId,
    retry: false,
  })
  const slot = located.data?.find(c => c.id === cardId && c.kind === SECRET_CARD_KIND)?.slot_key ?? null
  const { cards, error, isSuccess, store, refresh, remove } = useChangeCards(slot)
  const card = slot ? cards.find(c => c.id === cardId && c.kind === SECRET_CARD_KIND) : undefined
  const readError = located.error ?? error
  const answered = located.isSuccess && (slot === null || isSuccess)

  let body: ReactNode = null
  if (card) {
    body = <ChangeCard card={card} store={store} refresh={() => void refresh()} remove={remove} />
  } else if (readError) {
    body = <ErrorNotice message={errMessage(readError) || String(readError)} askAgent />
  } else if (answered || !cardId) {
    body = <p className="m-0 text-[13px] text-muted" data-testid="card-secret-not-found">{t('pages.cardSecret.not_found', { name: author })}</p>
  }

  return (
    <>
      <PageHeader title={t('pages.cardSecret.title')} />
      <div className="px-4 md:px-6 pb-8 overflow-y-auto flex-1 min-h-0">
        <div className="max-w-[720px]" data-testid="card-secret-page">{body}</div>
      </div>
    </>
  )
}
