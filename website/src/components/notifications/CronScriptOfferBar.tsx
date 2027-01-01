import { useEffect, useRef, useState } from 'react'
import { FileCode } from 'lucide-react'
import { useMayLeaveForNavigation, type useGuardedLeave } from '../NavigationLeaveGuard'
import { useAppDispatch } from '../../store'
import { deleteNotification } from '../../store/notificationsSlice'
import { resumeFromHistory, stageToMainComposer } from '../../store/chatSlice'
import ErrorNotice from '../ErrorNotice'
import { Btn } from '../ui'
import type { Notification } from '../../types'
import type { ScriptOffer } from './cronScriptOffer'
import { buildScriptOfferPrompt } from './cronScriptOffer.prompt'

import { i18nT } from '../../i18n/t'

/** Why a press did not land: the chat did not open, or the note was not deleted. */
type Failure = 'open' | 'delete'

/**
 * The script job offer's two answers, on a note `scriptOfferOf` reads.
 *
 * Convert opens the chat that owns the job and puts a prompt in its composer for
 * that chat's agent to draft the script job; nothing is sent and the job is not
 * changed, so the person approves the change there. A Bot's thread opens on its
 * Members page (`memberPage`), whose pane takes the hand-off for its slot; every
 * other chat opens through its transcript, whether it is already live or closed.
 * A repeat press inside the store's resume lease is dropped there, and a bar that
 * unmounts before the resume answers stages nothing. Not for this job deletes the
 * note: the gateway recorded the offer
 * when it made it, so it does not come again for this job.
 */
export default function CronScriptOfferBar({ n, offer, memberPage, leave, navigate, onClose }: {
  n: Notification
  offer: ScriptOffer
  /** The Members page that shows the owning Bot thread, or null for any other chat. */
  memberPage: string | null
  leave: ReturnType<typeof useGuardedLeave>
  navigate: (to: string) => void
  onClose: () => void
}) {
  const dispatch = useAppDispatch()
  const mayLeave = useMayLeaveForNavigation()
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const [failure, setFailure] = useState<Failure | null>(null)
  const convertLabel = i18nT('components.notifications.cronScriptOfferBar.convert')

  const convert = () => leave(async () => {
    setFailure(null)
    const text = buildScriptOfferPrompt(offer, n.job_id!)
    if (memberPage) {
      dispatch(stageToMainComposer({ slot: offer.slot, text }))
      navigate(memberPage)
      onClose()
      return
    }
    let slot: string
    try {
      const resumed = await dispatch(resumeFromHistory({ key: offer.history_key, slot: offer.slot, title: '', leaveSplit: true })).unwrap()
      if (!mounted.current) return
      if (!resumed.ok) { setFailure('open'); return }
      slot = resumed.key
    } catch (e) {
      // The store drops a repeat of a resume still inside its lease (ConditionError).
      // That resume is on its way, so the press is no failure; the notice below
      // names any other failure and the button to retry.
      if (mounted.current && (e as { name?: unknown } | null)?.name !== 'ConditionError') setFailure('open')
      return
    }
    if (!mayLeave()) return
    dispatch(stageToMainComposer({ slot, text }))
    navigate('/chat')
    onClose()
  })

  const decline = async () => {
    setFailure(null)
    // Close only once the note is gone: a failed DELETE leaves it in place.
    try {
      await dispatch(deleteNotification(n.ts)).unwrap()
    } catch {
      setFailure('delete')
      return
    }
    if (mounted.current) onClose()
  }

  // Each sentence names the button to press again.
  const notice = failure === 'open'
    ? i18nT('components.notifications.notificationDetailPanel.could_not_open_the_chat_click_button_to_retry', { button: convertLabel })
    : failure === 'delete' ? i18nT('pages.chat.cronAckBar.delete_failed') : null

  return (
    <div className="mt-4 pt-3 border-t border-border flex flex-col items-start gap-2" data-testid="cron-script-offer-bar">
      <div className="flex items-center gap-3">
        <Btn primary onClick={convert} data-testid="cron-script-offer-convert"><FileCode className="lucide-inline" aria-hidden="true" /> {convertLabel}</Btn>
        <Btn onClick={decline} data-testid="cron-script-offer-decline">{i18nT('components.notifications.cronScriptOfferBar.not_for_this_job')}</Btn>
      </div>
      {/* The hand-off runs through the panel's leave guard, and closes the note
          as the panel's own Fix with Crew does. */}
      <ErrorNotice variant="inline" message={notice} askAgent gate={leave} onHandoff={onClose} testId="cron-script-offer-error" />
    </div>
  )
}
