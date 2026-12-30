import { useState, type RefObject } from 'react'
import { useMenuOpensDialog } from '../hooks/useMenuOpensDialog'
import { MoreHorizontal, Check, Clock, Pause, Play, MessageSquare, Folder, FolderPlus, Trash2 } from 'lucide-react'
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator,
  DropdownMenuSub, DropdownMenuSubTrigger, DropdownMenuSubContent,
} from './ui/dropdown-menu'
import { Btn } from './ui'
import type { CronJob } from '../types'
import type { CronFolder } from '../utils/cronFolders'
import { i18nT } from '../i18n/t'
import { isPausedOneShot } from '../utils/cronOneShot'

/**
 * Overflow menu for a job row's secondary actions.
 *
 * Only the action the user takes per glance stays in the row (Run, or Cancel
 * while a run is in flight); the rest live here. Delete is the last item, set
 * apart in the danger colour: a red Delete on every row would draw a red
 * stripe down the page. The menu closes on select, so the caller confirms the delete in a
 * dialog (`onDelete`), never with an armed second click. Folder moves are a
 * SUBMENU rather than a reuse of `CronJobMoveMenu`, which is a standalone
 * dropdown and cannot nest.
 */
export default function CronRowActions({
  job, startHeld = false, folders, running, cancelling, onRun, onCancelRun, onOpenInChat, onToggleEnabled,
  onToggleStrict, onMove, onNewFolder, deleting, onDelete,
}: {
  job: CronJob
  /** Only the Crew's owner starts or resumes this job. */
  startHeld?: boolean
  folders: CronFolder[]
  running: boolean
  cancelling: boolean
  onRun: () => void
  onCancelRun: () => void
  onOpenInChat: () => void
  onToggleEnabled: () => void
  onToggleStrict: () => void
  onMove: (folderId: string) => void
  onNewFolder: (moveTo?: boolean) => Promise<string | undefined> | void
  /** True while this job's delete is in flight. */
  deleting: boolean
  /** Asks the user to confirm, then deletes the job. `returnFocusTo` is the
   *  menu's trigger, where the confirm hands focus back when it closes. */
  onDelete: (returnFocusTo: RefObject<HTMLElement | null>) => void
}) {
  const [open, setOpen] = useState(false)
  // Delete opens a confirm dialog from a closing menu: defer the open past the
  // menu's close and keep the menu from pulling focus back to its trigger.
  const layer = useMenuOpensDialog()
  const sortedFolders = [...folders].sort((a, b) => a.order - b.order)
  const hasResult = !!job.has_result || !!job.has_slot

  // Skip the API round-trip when the job is already in the chosen folder:
  // selecting the currently-checked row would otherwise fire updateCron with
  // no real change (and a follow-up reload). Normalize a missing folder_id to
  // '' so "Ungrouped" while already ungrouped is also a no-op.
  const move = (folderId: string) => {
    if (folderId !== (job.folder_id ?? '')) onMove(folderId)
    setOpen(false)
  }

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Btn
          className="!px-1.5"
          aria-label={i18nT('pages.schedulePage.actions')}
          title={i18nT('pages.schedulePage.actions')}
          onPointerDown={layer.rememberOpener}
          onKeyDown={layer.rememberOpener}
          onClick={layer.rememberOpener}
        >
          <MoreHorizontal size={14} />
        </Btn>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-[190px]" onCloseAutoFocus={layer.onCloseAutoFocus}>
        {/* Run / Cancel is also in the row; repeated here so the menu is a
            complete account of what can be done to the job. */}
        {job.is_running ? (
          <DropdownMenuItem disabled={cancelling} onSelect={onCancelRun}>
            <Pause size={13} className="shrink-0 text-danger" />
            <span>{i18nT('pages.schedulePage.cancel_running_execution')}</span>
          </DropdownMenuItem>
        ) : (
          <DropdownMenuItem disabled={startHeld || (!job.enabled && !isPausedOneShot(job)) || running} onSelect={onRun}>
            <Play size={13} className="shrink-0 text-accent" />
            <span>{i18nT('pages.schedulePage.run_now')}</span>
          </DropdownMenuItem>
        )}
        <DropdownMenuItem disabled={startHeld && !job.enabled} onSelect={onToggleEnabled}>
          {job.enabled
            ? <><Pause size={13} className="shrink-0 text-muted" /><span>{i18nT('pages.schedulePage.pause')}</span></>
            : <><Play size={13} className="shrink-0 text-muted" /><span>{i18nT('pages.schedulePage.resume')}</span></>}
        </DropdownMenuItem>
        <DropdownMenuItem
          disabled={!hasResult}
          title={hasResult ? undefined : i18nT('pages.schedulePage.no_result')}
          onSelect={onOpenInChat}
        >
          <MessageSquare size={13} className="shrink-0 text-muted" />
          <span>{job.has_slot ? i18nT('pages.schedulePage.go_to_chat') : i18nT('pages.schedulePage.view_last_result')}</span>
        </DropdownMenuItem>

        <DropdownMenuSeparator />

        {/* Names what a click does, with the batch Actions menu's words. */}
        <DropdownMenuItem onSelect={onToggleStrict}>
          <Clock size={13} className="shrink-0 text-muted" />
          <span>{job.strict_schedule
            ? i18nT('pages.schedulePage.disable_strict_schedule_allow_jitter')
            : i18nT('pages.schedulePage.enable_strict_schedule_no_jitter')}</span>
        </DropdownMenuItem>

        <DropdownMenuSub>
          <DropdownMenuSubTrigger>
            <Folder size={13} className="shrink-0 text-muted" />
            <span>{i18nT('pages.schedulePage.cronFolders.move_to_folder')}</span>
          </DropdownMenuSubTrigger>
          {/* Intentional tighter cap composed via min() with the primitive's
              available-height var: 240px keeps the folder submenu compact while
              preserving the viewport never-clip floor (a bare max-h-[240px]
              would override the primitive, since cn()'s tailwind-merge dedupes
              max-h-*). overflow is left to the primitive. */}
          <DropdownMenuSubContent className="min-w-[160px] max-h-[min(240px,var(--radix-dropdown-menu-content-available-height))]">
            <DropdownMenuItem onSelect={() => move('')}>
              <Folder size={13} className="shrink-0 text-muted" />
              <span>{i18nT('pages.schedulePage.cronFolders.ungrouped')}</span>
              {!job.folder_id && <Check size={13} className="ml-auto shrink-0 text-accent" />}
            </DropdownMenuItem>
            {sortedFolders.length > 0 && <DropdownMenuSeparator />}
            {sortedFolders.map(f => (
              <DropdownMenuItem key={f.id} onSelect={() => move(f.id)}>
                <Folder size={13} className="shrink-0 text-accent" />
                <span className="truncate">{f.name}</span>
                {job.folder_id === f.id && <Check size={13} className="ml-auto shrink-0 text-accent" />}
              </DropdownMenuItem>
            ))}
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={async () => {
              setOpen(false)
              const newId = await onNewFolder(true)
              if (newId) onMove(newId)
            }}>
              <FolderPlus size={13} className="shrink-0 text-accent" />
              <span className="font-medium">{i18nT('pages.schedulePage.cronFolders.new_folder')}</span>
            </DropdownMenuItem>
          </DropdownMenuSubContent>
        </DropdownMenuSub>

        <DropdownMenuSeparator />

        <DropdownMenuItem disabled={deleting} onSelect={() => layer.openLayer(() => onDelete(layer.openerRef))}>
          <Trash2 size={13} className="shrink-0 text-danger" />
          <span className="text-danger">{i18nT('pages.schedulePage.delete')}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
