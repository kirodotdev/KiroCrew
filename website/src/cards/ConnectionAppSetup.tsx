/**
 * A Connect card's OAuth app, taken on the card itself.
 *
 * A provider that refuses runtime client registration (GitHub, Google, ...)
 * signs nobody in until its OAuth app is entered. A card proposed for such a
 * provider before that shows the same form Settings → Connections does, so the
 * person enters the app where the agent offered the connection and presses
 * Connect on the same card. The form writes through the owner's own
 * `PUT /api/connections/oauth-clients`; the card's plan stays the sign-in alone
 * and the agent never sees either half of the app.
 *
 * Whether the app is what the provider waits on is the status feed's call
 * (`needsClientConfig`), the one the Settings card follows: it stays unset for a
 * provider whose sign-in the gateway refuses for another reason (Slack while
 * Kiro Crew's own sign-in does not serve it), where an app would change nothing.
 */
import { createContext, lazy, Suspense, useCallback, useContext, useEffect, useState } from 'react'

import type { Card } from '../api/cards'
import ErrorNotice from '../components/ErrorNotice'
import { i18nT } from '../i18n/t'
import { useAppDispatch } from '../store'
import { stageToMainComposer } from '../store/chatSlice'
import { reportForError } from '../utils/errorReport'
import { useCrewSignInRead } from './ConnectionNoSignInNotice'
import type { KindBodyProps } from './kindBodies'

// The form brings the provider registry with it, so it is its own chunk: a chat
// page loads it only for a card that needs an app.
const ConnectionAppSetupForm = lazy(() => import('./ConnectionAppSetupForm'))

/** Set by the card around its body: told while a form holds unsaved input, so
 *  the card holds Connect. A finished card shows no body, so a Connect pressed
 *  beside a draft would drop it. A form held only for its notice holds nothing. */
export const ConnectionDraftHoldContext = createContext<(held: boolean) => void>(() => {})

/** The hold reason a form reports for its saved-but-not-applied notice. */
export const NOT_APPLIED_SUFFIX = ':not-applied'

/** The provider slug of a Connect card, else `null`. */
function connectSlug(card: Card): string | null {
  if (card.kind !== 'connection.connect') return null
  return typeof card.params.slug === 'string' ? card.params.slug : null
}

/** The slug while the card can still be pressed: only then is the provider read. */
function pressableConnectSlug(card: Card): string | null {
  return card.status === 'pending' || card.status === 'failed' ? connectSlug(card) : null
}

export interface ConnectionAppNeed {
  /** The provider waits on its OAuth app: the card shows the form. */
  needsApp: boolean
  /** The read is still out on a card not pressed yet: the first press waits for it. */
  checking: boolean
  /** The read failed: the card says so, and the press gets the gateway's own answer. */
  error: unknown
}

/** Whether *card* waits on its provider's OAuth app. */
export function useConnectionAppNeed(card: Card): ConnectionAppNeed {
  const slug = pressableConnectSlug(card)
  const read = useCrewSignInRead(slug)
  if (slug === null) return { needsApp: false, checking: false, error: null }
  return {
    needsApp: read.state === 'ok' && read.row?.needsClientConfig === true,
    // A failed card keeps Try again through the read, as it does for every other failure.
    checking: read.state === 'loading' && card.status === 'pending',
    error: read.state === 'failed' ? read.error : null,
  }
}

/**
 * A Connect card's body: the OAuth app form while the provider waits on its
 * app. A form that holds unsaved input, a shared Save that did not reach every
 * Google product, or a save the agent spec did not follow, stays shown after the
 * provider's own app is in, so its notice and its retry are not dropped. A card
 * that takes no press (expired) opens no form: an app entered there would lead
 * to no Connect. A failed read says so, beside the form when one is open.
 * While a form holds unsaved input or an unfinished shared Save, the card holds
 * Connect too (`ConnectionDraftHoldContext`): a connected card shows no body.
 */
export function ConnectionConnectBody({ card, disabled }: KindBodyProps) {
  const need = useConnectionAppNeed(card)
  const slug = connectSlug(card)
  // One flag per reason to keep the form: each form in the panel has its own (a
  // Google product with its own client is a second form), for its unsaved input
  // and for its saved-but-not-applied notice.
  const [holds, setHolds] = useState<Record<string, boolean>>({})
  const reportHold = useCallback((reason: string, held: boolean) => {
    setHolds(prev => (prev[reason] === held ? prev : { ...prev, [reason]: held }))
  }, [])
  const dispatch = useAppDispatch()
  const stageAsk = useCallback((text: string) => {
    dispatch(stageToMainComposer({ slot: card.slot_key, text }))
  }, [dispatch, card.slot_key])
  const drafted = Object.entries(holds).some(([reason, on]) => on && !reason.endsWith(NOT_APPLIED_SUFFIX))
  const reportDrafted = useContext(ConnectionDraftHoldContext)
  useEffect(() => {
    reportDrafted(drafted)
    return () => reportDrafted(false)
  }, [reportDrafted, drafted])
  if (slug === null) return null
  const held = Object.values(holds).some(Boolean)
  const showForm = held || (need.needsApp && !disabled)
  // The no-sign-in notice of such a card already reports this same read.
  const showError = need.error !== null && card.error?.code !== 'mint_no_sign_in_request'
  if (!showForm && !showError) return null
  return (
    <>
      {showError && (
        // Hand-off is safe beside an open form too: onStage drafts in this chat's
        // own composer and leaves the page, and anything typed here, in place.
        <ErrorNotice
          className="my-2"
          variant="inline"
          testId="change-card-app-read-error"
          message={i18nT('pages.connectionsPage.could_not_load_status')}
          report={reportForError(need.error)}
          askAgent
          onStage={stageAsk}
          actionPlacement="below-on-phone"
        />
      )}
      {showForm && (
        <Suspense fallback={null}>
          <ConnectionAppSetupForm slug={slug} readOnly={disabled} onHold={reportHold} />
        </Suspense>
      )}
    </>
  )
}
