/**
 * The nudge popover's list view, for a chat with a schedule beside (or instead of) its goal
 * loop or pull request watch. One row per wake-up (`wakeupRows`), each with one worded action
 * (Run now, or Resume while it waits) and More (Pause, Edit, Stop and remove), acting on that
 * row only. A chat with only a goal loop or a watch keeps today's editor and never sees this list.
 */
import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode, type Ref } from 'react'
import { useMutation } from '@tanstack/react-query'
import { AlarmClock, ChevronDown, ChevronRight, GitPullRequest, Goal, MoreHorizontal, Radar, X } from 'lucide-react'
import { Btn, IconButton } from '../ui'
import Clickable from '../Clickable'
import ErrorNotice from '../ErrorNotice'
import {
  DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from '../ui/dropdown-menu'
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '../ui/dialog'
import { i18nT } from '../../i18n/t'
import { usePaneOnline } from '../../lib/offlineReading'
import AddWakeupMenu, { type AddWakeupItem } from './AddWakeupMenu'
import ReadNotice from './ReadNotice'
import WakeupsSurface, { SheetHeader, WakeupsMenu } from './WakeupsSurface'
import type { WakeupKind, WakeupRow } from './wakeupRows'

/** What a kind of row can do. A kind leaves out a write its backend has no route for, and
 *  its rows then show no control for it (`WakeupRow.can`). */
export interface WakeupKindActions {
  runNow?: (id: string) => Promise<unknown>
  setActive?: (id: string, active: boolean) => Promise<unknown>
  remove: (row: WakeupRow) => Promise<unknown>
}

type Press = { row: WakeupRow; action: 'run' | 'pause' | 'resume' | 'remove' }

const KIND_ICON: Record<WakeupKind, typeof Goal> = {
  goal_loop: Goal,
  pull_request_watch: GitPullRequest,
  schedule: AlarmClock,
}


interface Props {
  rows: WakeupRow[]
  actions: Record<WakeupKind, WakeupKindActions>
  /** Opens a row in today's editor. */
  onEdit: (row: WakeupRow) => void
  onClose: () => void
  /** The kinds the chat can still add; empty hides the line. */
  addItems: AddWakeupItem[]
  /** The schedules could not be read: the list may miss some. */
  schedulesReadFailed?: boolean
  onRetrySchedules?: () => void
  /** The goal loop or watch could not be read: the list may miss it. */
  loopReadFailed?: boolean
  onRetryLoop?: () => void
  /** Goal loop and watch writes are refused in this chat (a crew or member session).
   *  A schedule's are not: the agent set it there, and the person can still stop it. */
  loopWritesDisabled?: boolean
}

/** A row's name (at most two lines unless `full`) and its status line, which always wraps
 *  so the next time stays readable. */
function RowText({ row, full, nameRef }: { row: WakeupRow; full: boolean; nameRef?: Ref<HTMLSpanElement> }) {
  return (
    <span className="min-w-0 flex-1">
      <span
        ref={nameRef}
        /* Not `block` with the clamp: its display would undo the clamp's. */
      className={`break-words text-[12px] font-medium text-text ${full ? 'block' : 'line-clamp-2'}`}
        translate={row.kind === 'goal_loop' ? undefined : 'no'}
        data-testid="wakeup-row-name"
      >
        {row.name}
      </span>
      <span className="block break-words text-[11px] text-muted" data-testid="wakeup-row-detail">{row.detail}</span>
    </span>
  )
}

/** A row with no editor (a schedule): when two lines cut its name, pressing the text shows
 *  all of it in place and pressing again folds it. A name that fits has nothing to press. */
function FoldingText({ row, icon }: { row: WakeupRow; icon: ReactNode }) {
  const [open, setOpen] = useState(false)
  const [cut, setCut] = useState(false)
  const nameRef = useRef<HTMLSpanElement>(null)
  useLayoutEffect(() => {
    const el = nameRef.current
    if (!el || open) return
    const measure = () => setCut(el.scrollHeight > el.clientHeight + 1)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [open, row.name])
  const foldable = cut || open
  const toggle = () => setOpen(value => !value)
  /* One element either way: swapping it for a button would remount the name the observer
     watches, and the measure would then read a detached node. */
  return (
    <span
      className={`flex min-w-0 flex-1 items-start gap-2 rounded ${foldable ? 'cursor-pointer focus-ring' : ''}`}
      {...(foldable ? {
        role: 'button',
        tabIndex: 0,
        'aria-expanded': open,
        'data-testid': 'wakeup-row-fold',
        onClick: toggle,
        onKeyDown: (event: KeyboardEvent) => {
          if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault()
            toggle()
          }
        },
      } : {})}
    >
      {icon}
      <RowText nameRef={nameRef} row={row} full={open} />
      {foldable ? (
        <ChevronDown size={14} className={`mt-0.5 shrink-0 text-muted transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      ) : null}
    </span>
  )
}

function errorText(failure: unknown): string {
  return failure instanceof Error && failure.message ? failure.message : String(failure)
}

export default function WakeupsList({
  rows, actions, onEdit, onClose, addItems,
  schedulesReadFailed = false, onRetrySchedules, loopReadFailed = false, onRetryLoop,
  loopWritesDisabled = false,
}: Props) {
  const paneOnline = usePaneOnline()
  const [stopping, setStopping] = useState<WakeupRow | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const errorIdBase = useId()

  const press = useMutation({
    mutationFn: async ({ row, action }: Press) => {
      if (!paneOnline) {
        throw new Error(i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.set_goals') }))
      }
      const kind = actions[row.kind]
      if (action === 'run') return kind.runNow?.(row.id)
      if (action === 'pause') return kind.setActive?.(row.id, false)
      if (action === 'resume') return kind.setActive?.(row.id, true)
      return kind.remove(row)
    },
    onMutate: ({ row }) => {
      setErrors(current => {
        if (!current[row.key]) return current
        const next = { ...current }
        delete next[row.key]
        return next
      })
    },
    onSuccess: (_result, { action }) => {
      if (action === 'remove') setStopping(null)
    },
    onError: (failure, { row, action }) => {
      if (action === 'remove') setStopping(null)
      setErrors(current => ({ ...current, [row.key]: errorText(failure) }))
    },
  })
  const pendingKey = press.isPending ? press.variables?.row.key : undefined
  const writesOff = (row: WakeupRow) => !paneOnline || (loopWritesDisabled && row.kind !== 'schedule')

  return (
    <WakeupsSurface
      side="top"
      align="start"
      className="w-[min(calc(100vw-1rem),26.25rem)] max-h-[min(80vh,42rem)] overflow-y-auto"
      data-testid="wakeups-list"
      sheetLabel={i18nT('components.wakeupsList.title', { count: rows.length })}
    >
      <div className="text-[12px]">
      <SheetHeader className="flex items-center justify-between mb-3">
        <h2 className="m-0 flex items-center gap-2 text-[12px] font-medium text-text">
          <Radar size={14} className="text-accent shrink-0" aria-hidden />
          {i18nT('components.wakeupsList.title', { count: rows.length })}
        </h2>
        <IconButton aria-label={i18nT('components.autoNudgePopover.close')} title={i18nT('components.autoNudgePopover.close')} onClick={onClose}>
          <X size={14} aria-hidden />
        </IconButton>
      </SheetHeader>
      {schedulesReadFailed ? (
        <ReadNotice message={i18nT('components.wakeupsList.read_failed_wakeups')} onRetry={onRetrySchedules} testId="wakeups-read-failed" />
      ) : null}
      {loopReadFailed ? (
        <ReadNotice message={i18nT('components.sessionAutomationPopover.goal_read_failed')} onRetry={onRetryLoop} testId="wakeups-loop-read-failed" />
      ) : null}
      <ul className="list-none m-0 p-0 divide-y divide-border">
        {rows.map(row => {
          const Icon = KIND_ICON[row.kind]
          const busy = pendingKey === row.key
          const off = busy || writesOff(row)
          const kind = actions[row.kind]
          const canRun = row.can.runNow && !!kind.runNow
          const canPause = row.can.pause && !!kind.setActive
          const canResume = row.can.resume && !!kind.setActive
          const errorId = `${errorIdBase}-${row.key}`
          const resume = () => (row.can.resumeInEditor ? onEdit(row) : press.mutate({ row, action: 'resume' }))
          const icon = <Icon size={14} className={`mt-0.5 shrink-0 ${row.state === 'running' ? 'text-accent' : 'text-muted'}`} aria-hidden />
          return (
            <li key={row.key} className="py-2 first:pt-0 last:pb-0" data-testid="wakeup-row" data-kind={row.kind} data-state={row.state}>
              <div className="flex items-center gap-2">
                {row.can.edit ? (
                  /* Its editor shows the whole text, so the row's two lines may cut it. */
                  <Clickable
                    onClick={() => onEdit(row)}
                    aria-label={i18nT('components.wakeupsList.open_row', { name: row.name })}
                    className="flex min-w-0 flex-1 cursor-pointer rounded focus-ring"
                  >
                    <span className="flex min-w-0 flex-1 items-start gap-2">
                      {icon}
                      <RowText row={row} full={false} />
                      {/* Says the name opens something, as the failed-row line asks the person to press it. */}
                      <ChevronRight size={14} className="mt-0.5 shrink-0 text-muted" aria-hidden />
                    </span>
                  </Clickable>
                ) : (
                  <FoldingText row={row} icon={icon} />
                )}
                {/* One worded action and More: Run now while it can run, else Resume. */}
                <div className="flex shrink-0 items-center gap-1">
                  {canRun ? (
                    <Btn type="button" small className="shrink-0" disabled={off} onClick={() => press.mutate({ row, action: 'run' })}>
                      {i18nT('components.wakeupsList.run_now')}
                    </Btn>
                  ) : canResume ? (
                    <Btn type="button" small className="shrink-0" disabled={off} onClick={resume}>
                      {i18nT('components.wakeupsList.resume')}
                    </Btn>
                  ) : null}
                  <WakeupsMenu modal={false}>
                    <DropdownMenuTrigger asChild>
                      <IconButton
                        aria-label={i18nT('components.wakeupsList.more', { name: row.name })}
                        title={i18nT('components.wakeupsList.more_short')}
                        disabled={busy}
                      >
                        <MoreHorizontal size={14} aria-hidden />
                      </IconButton>
                    </DropdownMenuTrigger>
                    {/* Beside its button, so it covers no other row's action. */}
                    <DropdownMenuContent side="left" align="start">
                      {canPause ? (
                        <DropdownMenuItem disabled={off} onSelect={() => press.mutate({ row, action: 'pause' })}>
                          {i18nT('components.wakeupsList.pause')}
                        </DropdownMenuItem>
                      ) : null}
                      {row.can.edit ? (
                        <DropdownMenuItem onSelect={() => onEdit(row)}>{i18nT('components.wakeupsList.edit')}</DropdownMenuItem>
                      ) : null}
                      {canPause || row.can.edit ? <DropdownMenuSeparator /> : null}
                      <DropdownMenuItem
                        danger
                        disabled={writesOff(row)}
                        onSelect={() => setStopping(row)}
                      >
                        {i18nT('components.wakeupsList.stop_and_remove')}
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </WakeupsMenu>
                </div>
              </div>
              {row.note ? (
                <p className="mt-1 mb-0 pl-6 text-[11px] leading-relaxed text-warn-text" data-testid="wakeup-row-note">{row.note}</p>
              ) : null}
              {row.state === 'failed' && row.failure ? (
                <ErrorNotice className="mt-2" message={row.failure} askAgent testId="wakeup-row-failed" />
              ) : null}
              {errors[row.key] ? (
                <ErrorNotice id={errorId} className="mt-2" message={errors[row.key]} askAgent testId="wakeup-row-error" />
              ) : null}
            </li>
          )
        })}
      </ul>
      {addItems.length > 0 ? (
        <div className="mt-3 border-t border-border pt-2">
          <AddWakeupMenu items={addItems} tone="accent" />
        </div>
      ) : null}
      <Dialog open={!!stopping} onOpenChange={open => { if (!open && !press.isPending) setStopping(null) }}>
        <DialogContent maxWidth={420} className="z-[10001]" overlayClassName="z-[10000]">
          <DialogHeader>
            <DialogTitle>{i18nT('components.wakeupsList.stop_title')}</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <p className="m-0 text-sm text-text" translate={stopping?.kind === 'goal_loop' ? undefined : 'no'}>{stopping?.name}</p>
            <p className="mt-1 mb-0 text-[12px] text-muted">
              {i18nT('components.wakeupsList.stop_body')}
            </p>
            {stopping?.onItsWay ? (
              /* A one-time or cron schedule's wake-up already sent still comes once
                 (ChatWakes.cancel); a quiet-time one is dropped. */
              <p className="mt-1 mb-0 text-[12px] text-muted" data-testid="wakeup-on-its-way">
                {i18nT('components.wakeupsList.stop_on_its_way')}
              </p>
            ) : null}
          </DialogBody>
          <DialogFooter>
            <Btn type="button" disabled={press.isPending} onClick={() => setStopping(null)}>
              {i18nT('components.wakeupsList.cancel')}
            </Btn>
            <Btn
              type="button"
              danger
              busy={press.isPending}
              disabled={!stopping || writesOff(stopping)}
              data-testid="wakeup-confirm-remove"
              onClick={() => { if (stopping) press.mutate({ row: stopping, action: 'remove' }) }}
            >
              {i18nT('components.wakeupsList.stop_and_remove')}
            </Btn>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      </div>
    </WakeupsSurface>
  )
}
