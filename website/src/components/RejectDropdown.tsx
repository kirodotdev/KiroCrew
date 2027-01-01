import { useId, useRef, useState } from 'react'
import { Ban, XCircle, ChevronDown } from 'lucide-react'
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem
} from './ui/dropdown-menu'

import { i18nT } from '../i18n/t'
import { usePaneOnline } from '../lib/offlineReading'
import { offlineMenuRow } from '../utils/offline'
import { rejectionLessonRule } from '../utils/rejectionLesson'

export type RejectDraft = { reason: string; remember: boolean }

interface RejectDropdownProps {
  disabled?: boolean
  className?: string
  /** Set when the backend hands a rejection's reason to the model: the menu
   *  then opens with a box for one, sent with either choice. */
  takesReason?: boolean
  /** With `takesReason`, the name of the call being rejected, on a surface that
   *  can keep the reason as a lesson: the menu then offers Remember this, and
   *  the lesson names this call. Absent offers nothing to remember. */
  lessonCall?: string
  /** False offers Reject once alone, on a surface whose rejection stops this one
   *  call and has no batch for Reject all to refuse. */
  batch?: boolean
  /** Seeds a fresh menu after its submitted rejection can be retried. */
  draft?: RejectDraft
  /** `reason` is the trimmed text typed in that box, absent when it is empty.
   *  `lesson` is the rule to save, present only when Remember this is ticked. */
  onAction: (action: string, reason?: string, lesson?: string) => void
  /** Passed to the menu: the approval card sets it so that, on touch, an
   *  outside tap only closes the menu (see `DropdownMenu`). */
  modal?: boolean
}

/** Matches the server's cap (`REJECTION_REASON_MAX_CHARS`). */
const REASON_MAX_CHARS = 1000

/**
 * The rejection half of the approval prompt: one trigger holding both tiers.
 *
 * WHY A DROPDOWN AND NOT TWO BUTTONS: `AUTOSDE.yaml`'s
 * `max-two-buttons-per-row` caps a horizontal action group at two controls, and
 * the approval row already sits at the count that rule exempts as pre-existing
 * (Allow once, Trust reads, Trust, reject) — a row at 3+ "must not grow". A
 * trigger counts as ONE however many items it holds, so collapsing the two
 * rejections here adds a choice without adding a control. It also mirrors the
 * approve side's shape: one plain button for the one-shot action, one dropdown
 * for the tiers.
 *
 * WHY "Reject" AND NOT A NEW VERB: the trigger reuses the SAME catalog key the
 * single button used, so this surface, the spawn-approval bar in the same footer
 * and `ApprovalCard` keep one verb for one operation. A new verb here would ship
 * the identical capability plus a divergence to reconcile later.
 *
 * The menu ranks the two explicitly, which is the thing peer buttons cannot do
 * — the rule's own rationale for the cap.
 */
export default function RejectDropdown({ disabled, className, takesReason = false, lessonCall, batch = true, draft, onAction, modal }: RejectDropdownProps) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState(draft?.reason ?? '')
  const [remember, setRemember] = useState(draft?.remember ?? false)
  const choiceRef = useRef(false)
  const reasonRef = useRef<HTMLInputElement>(null)
  const rememberRef = useRef<HTMLInputElement>(null)
  const firstItemRef = useRef<HTMLDivElement>(null)
  const tooLongId = useId()
  const offersLesson = takesReason && lessonCall !== undefined
  // Null when there is nothing to keep, or the reason leaves no room under the
  // lessons route's cap: the box then holds no tick, so none is sent.
  const lesson = offersLesson ? rejectionLessonRule(lessonCall, reason) : null
  const tooLong = offersLesson && lesson === null && reason.trim() !== ''
  // A reason typed and then left belongs to that opening only: closing the menu
  // without a choice drops it, so it never rides a later rejection, and so
  // does a tick. A choice keeps the submitted draft for a retryable send.
  const onOpenChange = (next: boolean) => {
    setOpen(next)
    if (!next) {
      const chose = choiceRef.current
      choiceRef.current = false
      if (!chose) {
        setReason('')
        setRemember(false)
      }
    }
  }
  // Offline, a choice is refused in the row: the menu stays open and the
  // typed reason is kept for when the pane is back.
  const online = usePaneOnline()
  const verb = i18nT('utils.offline.answer_approvals')
  const act = (action: string) => {
    const text = takesReason ? reason.trim() : ''
    const kept = remember && lesson ? lesson : ''
    choiceRef.current = true
    if (kept) onAction(action, text, kept)
    else onAction(action, text || undefined)
  }
  // The box, then the tick when there is one, then the first choice: the
  // arrows walk that line, as the menu's own items do.
  // A disabled tick takes no focus, so the arrows step over it.
  const tickable = offersLesson && lesson !== null
  const focusAbove = (from: 'remember' | 'first') => {
    if (from === 'first' && tickable) rememberRef.current?.focus()
    else reasonRef.current?.focus()
  }
  const focusBelow = (from: 'reason' | 'remember') => {
    if (from === 'reason' && tickable) rememberRef.current?.focus()
    else firstItemRef.current?.focus()
  }

  return (
    <DropdownMenu open={open} onOpenChange={onOpenChange} modal={modal}>
      <DropdownMenuTrigger asChild>
        <button
          disabled={disabled}
          className={className}
          aria-label={i18nT('components.chatInput.reject')}
        >
          <Ban size={12} className="shrink-0" />{i18nT('components.chatInput.reject')}
          <ChevronDown size={10} className="shrink-0 opacity-70" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="end" className="min-w-[min(240px,calc(100vw-16px))] max-w-[min(420px,calc(100vw-2rem))]">
        {takesReason && (
          <div className="px-2 pt-1.5 pb-1">
            {/* Typed keys stay in the box: the menu's type-to-select would
                otherwise take each letter as a jump to an item. Escape still
                closes the menu, and ArrowDown moves to the first choice (whose
                ArrowUp comes back here), so the box is reachable by keyboard. */}
            <input
              ref={reasonRef}
              type="text"
              value={reason}
              maxLength={REASON_MAX_CHARS}
              onChange={e => setReason(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Escape') return
                e.stopPropagation()
                if (e.key === 'ArrowDown') {
                  e.preventDefault()
                  focusBelow('reason')
                }
              }}
              placeholder={i18nT('components.rejectDropdown.reason_placeholder')}
              aria-label={i18nT('components.rejectDropdown.reason_placeholder')}
              className="w-full px-2 py-1 rounded-md bg-bg border border-border text-text text-[12px] font-body placeholder:text-muted focus:outline-none focus:border-border-strong"
            />
            {offersLesson && (
              // Saved through the lessons route once the rejection has landed,
              // by whoever ticked it; the caller posts it, this only builds it.
              <div className="mt-1.5 flex items-center gap-x-1.5 flex-wrap text-[12px] font-body">
                <label className="flex items-center gap-1.5 text-text cursor-pointer">
                  <input
                    ref={rememberRef}
                    type="checkbox"
                    checked={remember && tickable}
                    disabled={!tickable}
                    aria-label={i18nT('components.rejectDropdown.remember_this')}
                    aria-describedby={tooLong ? tooLongId : undefined}
                    onChange={e => setRemember(e.target.checked)}
                    onKeyDown={e => {
                      if (e.key === 'Escape') return
                      // Space ticks the box; the menu must not read it, or Enter,
                      // as picking an item.
                      e.stopPropagation()
                      if (e.key === 'ArrowDown') {
                        e.preventDefault()
                        focusBelow('remember')
                      } else if (e.key === 'ArrowUp') {
                        e.preventDefault()
                        focusAbove('remember')
                      }
                    }}
                  />
                  <span className={tickable ? '' : 'text-muted'}>{i18nT('components.rejectDropdown.remember_this')}</span>
                </label>
                {tooLong && <span id={tooLongId} className="text-muted">{i18nT('components.rejectDropdown.remember_too_long')}</span>}
              </div>
            )}
          </div>
        )}
        {/* Reject once is FIRST because it is the narrower of the two: the reader
            meets the option that stops one call before the one that stops the
            whole batch. */}
        <DropdownMenuItem
          ref={firstItemRef}
          className="gap-2 text-[12px]"
          {...offlineMenuRow(online, verb, i18nT('components.rejectDropdown.reject_once'), () => act('rejected_once'))}
          onKeyDown={e => {
            if (takesReason && e.key === 'ArrowUp') {
              e.preventDefault()
              focusAbove('first')
            }
          }}
        >
          <XCircle size={12} className="shrink-0 text-warn" />
          <span className="min-w-0">{i18nT('components.rejectDropdown.reject_once')}</span>
        </DropdownMenuItem>
        {batch && (
          <DropdownMenuItem
            className="gap-2 text-[12px]"
            {...offlineMenuRow(online, verb, i18nT('components.rejectDropdown.reject_all'), () => act('rejected'))}
          >
            <Ban size={12} className="shrink-0 text-danger" />
            <span className="min-w-0">{i18nT('components.rejectDropdown.reject_all')}</span>
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
