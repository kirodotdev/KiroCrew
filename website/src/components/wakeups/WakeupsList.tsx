/**
 * The nudge popover's list view, for a chat with a schedule beside (or instead of) its goal
 * loop or pull request watch. One row per wake-up (`wakeupRows`), each with Run now, Pause
 * or Resume, and More (Edit, Stop and remove), acting on that row only. A chat with only a
 * goal loop or a watch keeps today's editor and never sees this list.
 */
import { useEffect, useId, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { AlarmClock, GitPullRequest, Goal, MoreHorizontal, Pause, Play, Radar, X, Zap } from 'lucide-react'
import { PopoverContent } from '../ui/popover'
import { Btn, IconButton } from '../ui'
import Clickable from '../Clickable'
import ErrorNotice from '../ErrorNotice'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from '../ui/dropdown-menu'
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '../ui/dialog'
import { i18nT } from '../../i18n/t'
import { usePaneOnline } from '../../lib/offlineReading'
import AddWakeupMenu, { type AddWakeupItem } from './AddWakeupMenu'
import type { WakeupKind, WakeupRow } from './wakeupRows'

/** What a kind of row can do. A kind leaves out a write its backend has no route for, and
 *  its rows then show no control for it (`WakeupRow.can`). */
export interface WakeupKindActions {
  runNow?: (id: string) => Promise<unknown>
  setActive?: (id: string, active: boolean) => Promise<unknown>
  remove: (id: string) => Promise<unknown>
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
  readFailed?: boolean
  onRetryRead?: () => void
  /** Writes are refused for this chat (a crew or member session). */
  writeDisabled?: boolean
}

function errorText(failure: unknown): string {
  return failure instanceof Error && failure.message ? failure.message : String(failure)
}

export default function WakeupsList({ rows, actions, onEdit, onClose, addItems, readFailed = false, onRetryRead, writeDisabled = false }: Props) {
  const paneOnline = usePaneOnline()
  const [stopping, setStopping] = useState<WakeupRow | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const errorIdBase = useId()
  // The goal loop's countdown ticks while the list is open.
  const [, setTick] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => setTick(tick => tick + 1), 1000)
    return () => clearInterval(timer)
  }, [])

  const press = useMutation({
    mutationFn: async ({ row, action }: Press) => {
      if (!paneOnline) {
        throw new Error(i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.set_goals') }))
      }
      const kind = actions[row.kind]
      if (action === 'run') return kind.runNow?.(row.id)
      if (action === 'pause') return kind.setActive?.(row.id, false)
      if (action === 'resume') return kind.setActive?.(row.id, true)
      return kind.remove(row.id)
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
  const writesOff = writeDisabled || !paneOnline

  return (
    <PopoverContent
      side="top"
      align="start"
      className="w-[min(calc(100vw-1rem),26.25rem)] max-h-[min(80vh,42rem)] overflow-y-auto p-4 text-[12px]"
      data-testid="wakeups-list"
    >
      <div className="flex items-center justify-between mb-3">
        <h2 className="m-0 flex items-center gap-2 text-[12px] font-medium text-text">
          <Radar size={14} className="text-accent shrink-0" aria-hidden />
          {i18nT('components.wakeupsList.title', { count: rows.length })}
        </h2>
        <IconButton aria-label={i18nT('components.autoNudgePopover.close')} title={i18nT('components.autoNudgePopover.close')} onClick={onClose}>
          <X size={14} aria-hidden />
        </IconButton>
      </div>
      {readFailed ? (
        <div className="mb-3 flex items-center justify-between gap-2">
          <ErrorNotice
            variant="inline"
            testId="wakeups-read-failed"
            message={i18nT('components.wakeupsList.read_failed')}
            askAgent
          />
          {onRetryRead ? (
            <Btn type="button" onClick={onRetryRead}>{i18nT('components.wakeupsList.retry')}</Btn>
          ) : null}
        </div>
      ) : null}
      <ul className="list-none m-0 p-0 divide-y divide-border">
        {rows.map(row => {
          const Icon = KIND_ICON[row.kind]
          const busy = pendingKey === row.key
          const kind = actions[row.kind]
          const canRun = row.can.runNow && !!kind.runNow
          const canPause = row.can.pause && !!kind.setActive
          const canResume = row.can.resume && !!kind.setActive
          const errorId = `${errorIdBase}-${row.key}`
          const label = (
            <span className="flex min-w-0 flex-1 items-start gap-2">
              <Icon size={14} className={`mt-0.5 shrink-0 ${row.state === 'running' ? 'text-accent' : 'text-muted'}`} aria-hidden />
              <span className="min-w-0">
                <span className="block truncate text-[12px] font-medium text-text" translate={row.kind === 'goal_loop' ? undefined : 'no'}>{row.name}</span>
                <span className="block truncate text-[11px] text-muted">{row.detail}</span>
              </span>
            </span>
          )
          return (
            <li key={row.key} className="py-2 first:pt-0 last:pb-0" data-testid="wakeup-row" data-kind={row.kind} data-state={row.state}>
              <div className="flex items-center gap-2">
                {row.can.edit ? (
                  <Clickable
                    onClick={() => onEdit(row)}
                    aria-label={i18nT('components.wakeupsList.open_row', { name: row.name })}
                    className="flex min-w-0 flex-1 cursor-pointer rounded focus-ring"
                  >
                    {label}
                  </Clickable>
                ) : label}
                <div className="flex shrink-0 items-center gap-0.5">
                  {canRun ? (
                    <IconButton
                      aria-label={i18nT('components.wakeupsList.run_now')}
                      title={i18nT('components.wakeupsList.run_now')}
                      className="p-1.5"
                      disabled={busy || writesOff}
                      onClick={() => press.mutate({ row, action: 'run' })}
                    >
                      <Zap size={14} aria-hidden />
                    </IconButton>
                  ) : null}
                  {canPause ? (
                    <IconButton
                      aria-label={i18nT('components.wakeupsList.pause')}
                      title={i18nT('components.wakeupsList.pause')}
                      className="p-1.5"
                      disabled={busy || writesOff}
                      onClick={() => press.mutate({ row, action: 'pause' })}
                    >
                      <Pause size={14} aria-hidden />
                    </IconButton>
                  ) : canResume ? (
                    <IconButton
                      aria-label={i18nT('components.wakeupsList.resume')}
                      title={i18nT('components.wakeupsList.resume')}
                      className="p-1.5"
                      disabled={busy || writesOff}
                      onClick={() => press.mutate({ row, action: 'resume' })}
                    >
                      <Play size={14} aria-hidden />
                    </IconButton>
                  ) : null}
                  <DropdownMenu modal={false}>
                    <DropdownMenuTrigger asChild>
                      <IconButton
                        aria-label={i18nT('components.wakeupsList.more', { name: row.name })}
                        title={i18nT('components.wakeupsList.more_short')}
                        className="p-1.5"
                        disabled={busy}
                      >
                        <MoreHorizontal size={14} aria-hidden />
                      </IconButton>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end">
                      {row.can.edit ? (
                        <>
                          <DropdownMenuItem onSelect={() => onEdit(row)}>{i18nT('components.wakeupsList.edit')}</DropdownMenuItem>
                          <DropdownMenuSeparator />
                        </>
                      ) : null}
                      <DropdownMenuItem
                        className="text-danger"
                        disabled={writesOff}
                        onSelect={() => setStopping(row)}
                      >
                        {i18nT('components.wakeupsList.stop_and_remove')}
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </div>
              </div>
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
            <p className="mt-1 mb-0 text-[12px] text-muted">{i18nT('components.wakeupsList.stop_body')}</p>
          </DialogBody>
          <DialogFooter>
            <Btn type="button" disabled={press.isPending} onClick={() => setStopping(null)}>
              {i18nT('components.wakeupsList.cancel')}
            </Btn>
            <Btn
              type="button"
              danger
              busy={press.isPending}
              disabled={writesOff}
              data-testid="wakeup-confirm-remove"
              onClick={() => { if (stopping) press.mutate({ row: stopping, action: 'remove' }) }}
            >
              {i18nT('components.wakeupsList.stop_and_remove')}
            </Btn>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PopoverContent>
  )
}
