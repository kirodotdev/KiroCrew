/** The machine owner's Start now on a chat turn that waits in fair admission.
 *  It names the turn the row shows, so a stale click cannot start its successor.
 *  A teammate never sees it: the gateway keeps `start_now.use` for the owner. */
import { useEffect, useId, useRef, useState, type SyntheticEvent } from 'react'
import { createPortal } from 'react-dom'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import InfoTip from '../../../components/InfoTip'
import { Btn } from '../../../components/ui'
import { Popover, PopoverAnchor, PopoverContent } from '../../../components/ui/popover'
import { useOwnerOnlyAction } from '../../../hooks/sharedCrew/useOwnerOnlyAction'
import { sharedCrewKeys } from '../../../hooks/sharedCrew/sharedCrewSocket'
import { i18nT } from '../../../i18n/t'
import { reportForError, type ErrorReport } from '../../../utils/errorReport'

const REFUSAL_LINE = {
  start_now_limit: 'sharedCrew.start_now_limit',
  memory_floor: 'sharedCrew.start_now_memory',
} as const

type Refusal = keyof typeof REFUSAL_LINE

/** Whether this viewer may use Start now: the machine owner, once the gateway said so. */
export function useStartNowAllowed(): boolean {
  return !useOwnerOnlyAction('start_now.use')
}

// The sidebar row is itself a button: a press here must not also open the chat.
const stop = (e: SyntheticEvent) => e.stopPropagation()

export function StartNowButton({
  slotKey,
  workId,
  feedbackOverlay = false,
  feedbackSlot,
  costShown = false,
  handOff = true,
  usedUp = false,
  countUnknown = false,
  onLimitRefused,
}: {
  slotKey: string
  workId: string | undefined
  /** Show a refusal in a popover anchored to the button (a fixed-height row cannot grow). */
  feedbackOverlay?: boolean
  /** Where a caller wants the inline refusal, so it does not move the button. */
  feedbackSlot?: HTMLElement | null
  /** The caller draws the short cost line as visible text, so the button drops its tooltip. */
  costShown?: boolean
  /** "Ask the agent" on a failure notice. Off where leaving the page loses a staged draft. */
  handOff?: boolean
  /** Every early start is in use: the button stays and describes why. */
  usedUp?: boolean
  /** The early-start count could not be read, so a press may still be refused. */
  countUnknown?: boolean
  /** Whether the shown notice is the early-start limit refusal, so a caller can drop a line that says the same. */
  onLimitRefused?: (shown: boolean) => void
}) {
  const allowed = useStartNowAllowed()
  const queryClient = useQueryClient()
  const buttonRef = useRef<HTMLButtonElement>(null)
  const costId = useId()
  const [busy, setBusy] = useState(false)
  const [refusal, setRefusalState] = useState<Refusal | null>(null)
  const onLimitRefusedRef = useRef(onLimitRefused)
  onLimitRefusedRef.current = onLimitRefused
  // Told in the same update as the refusal, so the parent never paints the limit line beside it for a frame.
  const setRefusal = (next: Refusal | null) => {
    setRefusalState(next)
    onLimitRefusedRef.current?.(next === 'start_now_limit')
  }
  // Kept untranslated, so the line follows a language change while it is shown.
  const [failed, setFailed] = useState<{ report?: ErrorReport } | null>(null)
  const feedback = refusal ? i18nT(REFUSAL_LINE[refusal]) : failed ? i18nT('sharedCrew.start_now_failed') : ''
  const overlayOpen = feedbackOverlay && !!feedback
  useEffect(() => {
    if (!overlayOpen) return
    // The popover follows the button, but once the list scrolls the row it names may be out of view.
    const close = () => {
      setRefusalState(null)
      onLimitRefusedRef.current?.(false)
      setFailed(null)
    }
    window.addEventListener('scroll', close, { capture: true, passive: true })
    return () => window.removeEventListener('scroll', close, { capture: true })
  }, [overlayOpen])
  if (!allowed || !workId) return null
  const clear = () => {
    setRefusal(null)
    setFailed(null)
  }
  const refocus = () => buttonRef.current?.focus({ preventScroll: true })
  const start = async () => {
    if (busy) return
    setBusy(true)
    clear()
    try {
      const result = await api.chatSlotStartNow(slotKey, workId)
      if (!result.ok && result.code !== 'not_queued') setRefusal(result.code)
      void queryClient.invalidateQueries({ queryKey: sharedCrewKeys.work(slotKey) })
      void queryClient.invalidateQueries({ queryKey: sharedCrewKeys.capacity })
    } catch (e) {
      setFailed({ report: reportForError(e) })
    } finally {
      setBusy(false)
    }
  }
  // The visible line is the short cost; the tooltip, where one remains, carries the detail.
  const cost = i18nT(usedUp ? 'sharedCrew.start_now_limit' : countUnknown ? 'sharedCrew.start_now_unknown' : costShown ? 'sharedCrew.start_now_cost' : 'sharedCrew.start_now_detail')
  const notice = feedback && (
    <ErrorNotice
      message={feedback}
      report={refusal ? undefined : failed?.report}
      variant="inline"
      askAgent={handOff}
      // Inline, the notice is only as wide as the button row; beside the sentence, Ask the agent squeezes it to a word a line.
      className={feedbackOverlay ? undefined : 'flex-wrap'}
      messageClassName={feedbackOverlay ? undefined : 'grow basis-[calc(100%-2rem)]'}
      onDismiss={feedbackOverlay ? () => { clear(); refocus() } : undefined}
      testId={refusal ? 'start-now-refusal' : 'start-now-error'}
    />
  )
  const button = (
    <Btn
      ref={buttonRef}
      // A selected sidebar row is tinted, and the default edge disappears on it in dark themes.
      className={`h-6 px-2 text-[12px]${feedbackOverlay ? ' border-border-strong bg-bg-elevated' : ''}${usedUp ? ' opacity-60' : ''}`}
      busy={busy}
      // Looks and reads unavailable, yet a press still reaches the server, whose refusal notice says why.
      aria-disabled={busy || usedUp || undefined}
      aria-describedby={costId}
      data-testid="start-now"
      onKeyDown={stop}
      onClick={() => { void start() }}
    >
      {i18nT('sharedCrew.start_now')}
    </Btn>
  )
  // What Start now costs, next to the button: a first-time owner cannot tell from the label alone.
  const tip = <>{!costShown && <InfoTip text={cost} />}<span id={costId} hidden>{cost}</span></>
  const inlineNotice = notice && <span role="presentation" className="min-w-0" data-testid="start-now-feedback">{notice}</span>
  return (
    <span
      role="presentation"
      className={`inline-flex items-end min-w-0 ${feedbackOverlay || feedbackSlot ? '' : 'flex-col gap-0.5'}`}
      onMouseDown={stop}
      onClick={stop}
    >
      {feedbackOverlay ? (
        <Popover open={overlayOpen} onOpenChange={open => { if (!open) clear() }} guideProbe={false}>
          <PopoverAnchor asChild>{button}</PopoverAnchor>
          {tip}
          <PopoverContent
            align="start"
            side="bottom"
            collisionPadding={8}
            className="w-80 max-w-[calc(100vw-2rem)]"
            data-testid="start-now-feedback"
            onOpenAutoFocus={e => e.preventDefault()}
            onCloseAutoFocus={e => e.preventDefault()}
            onEscapeKeyDown={refocus}
          >
            {notice}
          </PopoverContent>
        </Popover>
      ) : (
        <>
          <span role="presentation" className="inline-flex items-center gap-1 h-6">
            {button}
            {tip}
          </span>
          {feedbackSlot && inlineNotice ? createPortal(inlineNotice, feedbackSlot) : inlineNotice}
        </>
      )}
    </span>
  )
}
