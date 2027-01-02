/**
 * A run's controls as one group: when they all fit the row they are all
 * buttons, else the first (the primary) is a button and the rest sit under one
 * "More actions" menu, so a row never holds more than two controls, the menu's
 * trigger counted (`website/AUTOSDE.yaml`, `max-two-buttons-per-row`). Which controls exist, and in which order, is `runControlIds` in
 * `kasModel.ts`; a row with a button of its own gives the group fewer places
 * (`buttons`; with 0 every control sits under the menu, whose trigger is then
 * the group's one place), can keep some controls in the menu only
 * (`menuOnly`), can put its own item there above them (`menuItem`), and can add
 * Open run (`onOpenRun`): after them, or first where the group has places and the run
 * waits on the person. Stop, Delete and Run again are confirmed
 * first, from a button or a menu item alike, and an open Stop confirm is
 * withdrawn once the run can no longer stop. A confirm a menu item opens takes
 * focus once the menu has closed and hands it back to the menu's trigger
 * (`useMenuOpensDialog`).
 *
 * The hook hands back the group and the last failed control's message
 * separately, so each surface places the failure where its layout has room.
 */
import { useState, type ReactNode, type RefObject } from 'react'
import { Loader2, MessageSquare, MoreHorizontal, PanelRightOpen, Pause, Play, PlugZap, RotateCcw, RotateCw, Square, Trash2, type LucideIcon } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import { Btn, IconButton } from '../../../components/ui'
import { useConfirm } from '../../../components/ConfirmDialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../../components/ui/dropdown-menu'
import { useMenuOpensDialog } from '../../../hooks/useMenuOpensDialog'
import { i18nT } from '../../../i18n/t'
import { ROW_BUTTONS, canStop, needsAttention, runControlIds, runStartClock, runTitle, type KasRunControlId } from './kasModel'
import { useWithdrawStaleStop } from './KasRunBits'
import { useKasParityActions, useKasRunActions } from './useKasWorkflows'

/** How a surface draws the group. */
export interface KasRunControlsOptions {
  /** `icon`: small icon buttons, for a list row or a card header, with Stop
   *  and Open run still in words; `labeled`: buttons with text. */
  look?: 'icon' | 'labeled'
  /** Opens the run's chat; given only where the surface is not that chat, and
   *  it turns on Respond in chat and Open chat. */
  onOpenChat?: (slotKey: string) => void
  /** Retry failed steps and Run again. On by default. */
  recovery?: boolean
  /** Delete, on a finished run. */
  withDelete?: boolean
  /** Stop only: the switch is off and the router still holds the run. */
  stopOnly?: boolean
  /** How many controls fit the row as buttons when none goes under the menu;
   *  `ROW_BUTTONS` by default. When one does, only the first is a button, and
   *  with 0 none is. */
  buttons?: number
  /** Controls that are never buttons, only menu items. */
  menuOnly?: readonly KasRunControlId[]
  /** What tells this run from another of the same title (`twinMarks`): said in the menu's name and the confirms. */
  mark?: string | null
  /** The row's own action with no place left for a button: the menu's first item. */
  menuItem?: KasRunMenuItem | null
  /** Opens the run in its chat's side panel; given by a surface with no other
   *  way there, and it adds Open run. */
  onOpenRun?: () => void
}

/** A row's own item in the "..." menu, above the run's controls. */
interface KasRunMenuItem {
  label: string
  Icon: LucideIcon
  run: () => void
  testId: string
}

/** The group, and the message of the last control that failed (null when none did). */
export interface KasRunControls {
  controls: ReactNode
  failure: string | null
}

interface ControlSpec {
  label: string
  Icon: LucideIcon
  run: () => void
  primary?: boolean
  danger?: boolean
  title?: string
}

function errorText(error: unknown): string | null {
  if (!error) return null
  return error instanceof Error ? error.message : String(error)
}

/** Stop on every surface: a plain button in the widget's text colour at rest,
 *  red only under the pointer, so a live run does not pull the eye to the
 *  control that ends it. Laid over `Btn`'s plain look. */
const QUIET_STOP = 'hover:text-danger-text hover:border-danger hover:bg-danger-subtle'

export function useKasRunControls(row: KasRunRow, options: KasRunControlsOptions = {}): KasRunControls {
  const { look = 'icon', onOpenChat, recovery = true, withDelete = false, stopOnly = false, buttons = ROW_BUTTONS, menuOnly = [], mark = null, menuItem = null, onOpenRun } = options
  const { control, reconnect } = useKasRunActions()
  const { retry, restart } = useKasParityActions()
  const { confirm, confirmDialog, cancel: withdraw } = useConfirm()
  const layer = useMenuOpensDialog()
  const stopAsk = useWithdrawStaleStop(canStop(row), withdraw)
  const title = runTitle(row)
  const workflowId = row.workflowId
  const busy =
    (control.isPending && control.variables?.workflowId === workflowId) ||
    (retry.isPending && retry.variables?.workflowId === workflowId) ||
    (restart.isPending && restart.variables?.workflowId === workflowId)
  // The last control sent speaks for the row: an earlier one's failure says
  // nothing about it, and goes once the next is sent.
  const [sent, setSent] = useState<'control' | 'reconnect' | 'retry' | 'restart'>('control')
  const failure = errorText({ control, reconnect, retry, restart }[sent].error)
  const act = (action: 'pause' | 'resume' | 'cancel' | 'delete') => {
    setSent('control')
    control.mutate({ workflowId, action })
  }

  // Two runs of one workflow read alike, so each confirm says when its run began.
  const began = mark ?? runStartClock(row)
  const named = (
    <div className="mb-2" data-testid="kas-confirm-run">
      <p className="m-0 font-semibold text-text-strong">{title}</p>
      {began ? <p className="m-0 text-[12px] text-muted">{i18nT('apps.workflows.kas.started_at', { when: began })}</p> : null}
    </div>
  )

  // Each confirm takes where focus goes when it closes: a menu item's passes the
  // menu's opener, a button's nothing (the confirm returns focus to it itself).
  const stop = async (returnFocusTo?: RefObject<HTMLElement | null>) => {
    stopAsk.current = true
    let ok = false
    try {
      ok = await confirm({
        title: i18nT('apps.workflows.kas.stop_title'),
        body: (
          <>
            {named}
            <p className="m-0">{i18nT('apps.workflows.kas.stop_body_warn')}</p>
          </>
        ),
        confirmLabel: i18nT('apps.workflows.kas.stop_run'),
        returnFocusTo,
      })
    } finally {
      stopAsk.current = false
    }
    // Gap 25: a run that ended while the dialog was open withdrew it (a "no"),
    // so a yes here was given to a run that could still be stopped.
    if (ok) act('cancel')
  }
  const remove = async (returnFocusTo?: RefObject<HTMLElement | null>) => {
    const ok = await confirm({
      title: i18nT('apps.workflows.kas.delete_title'),
      body: (
        <>
          {named}
          <p className="m-0">{i18nT('apps.workflows.kas.delete_body')}</p>
        </>
      ),
      confirmLabel: i18nT('apps.workflows.kas.delete_run'),
      returnFocusTo,
    })
    if (ok) act('delete')
  }
  const again = async (returnFocusTo?: RefObject<HTMLElement | null>) => {
    const ok = await confirm({
      title: i18nT('apps.workflows.kas.run_again_title'),
      body: (
        <>
          {named}
          <p className="m-0">{i18nT('apps.workflows.kas.run_again_body')}</p>
        </>
      ),
      confirmLabel: i18nT('apps.workflows.kas.run_again'),
      returnFocusTo,
    })
    if (!ok) return
    setSent('restart')
    restart.mutate({ workflowId })
  }
  // The controls whose menu item opens a confirm, given the menu's opener.
  const confirmFromMenu: Partial<Record<KasRunControlId, () => void>> = {
    stop: () => void stop(layer.openerRef),
    delete: () => void remove(layer.openerRef),
    restart: () => void again(layer.openerRef),
  }

  const own = runControlIds(row, { chatLinks: !!onOpenChat, recovery, remove: withDelete, stopOnly })
  // Where the row has button places, a run that waits on the person leads with the
  // way to what it asks.
  const ids: KasRunControlId[] = !onOpenRun ? own : buttons > 0 && needsAttention(row) ? ['open-run', ...own] : [...own, 'open-run']
  const slotKey = row.slotKey
  const specs: Partial<Record<KasRunControlId, ControlSpec>> = {
    pause: { label: i18nT('apps.workflows.kas.pause'), Icon: Pause, run: () => act('pause') },
    resume: { label: i18nT('apps.workflows.kas.resume'), Icon: Play, run: () => act('resume'), primary: true },
    respond: {
      label: i18nT('apps.workflows.kas.respond_in_chat'),
      Icon: MessageSquare,
      run: () => slotKey && onOpenChat?.(slotKey),
      primary: true,
    },
    reconnect: {
      label: i18nT('apps.workflows.kas.reconnect'),
      Icon: PlugZap,
      run: () => {
        if (!slotKey) return
        setSent('reconnect')
        reconnect.mutate(slotKey)
      },
      title: i18nT('apps.workflows.kas.reconnect_hint'),
    },
    // "Stop run" names what ends, and is the confirm's own button text too.
    stop: { label: i18nT('apps.workflows.kas.stop_run'), Icon: Square, run: () => void stop() },
    // Kiro Agent retries the failed and the stopped steps alike; a stopped run has only the latter.
    retry: { label: i18nT(row.status === 'aborted' ? 'apps.workflows.kas.retry_stopped' : 'apps.workflows.kas.retry_failed'), Icon: RotateCcw, run: () => { setSent('retry'); retry.mutate({ workflowId }) } },
    restart: { label: i18nT('apps.workflows.kas.run_again'), Icon: RotateCw, run: () => void again() },
    'open-chat': {
      label: i18nT('apps.workflows.kas.open_chat'),
      Icon: MessageSquare,
      run: () => slotKey && onOpenChat?.(slotKey),
    },
    delete: { label: i18nT('apps.workflows.kas.delete'), Icon: Trash2, run: () => void remove(), danger: true },
    'open-run': {
      label: i18nT('apps.workflows.kas.tool_open_run'),
      Icon: PanelRightOpen,
      run: () => onOpenRun?.(),
      title: i18nT('apps.workflows.kas.open_run_in_panel', { name: title }),
    },
  }
  // A control is off while one of this run's controls is in flight; Reconnect
  // follows its own request, Respond in chat and Open chat never wait, and Open
  // run is never off.
  const disabledFor = (id: KasRunControlId) =>
    id === 'open-run' ? false : id === 'reconnect' ? reconnect.isPending : id === 'respond' || id === 'open-chat' ? !slotKey : busy

  const button = (id: KasRunControlId) => {
    if (id === 'pausing') {
      // Inert, where the Pause just pressed sat, so it does not simply vanish.
      return look === 'icon' ? (
        <span key={id} role="img" className="p-[4px] text-muted inline-flex" aria-label={i18nT('apps.workflows.kas.pausing')} title={i18nT('apps.workflows.kas.pausing')}>
          <Pause size={13} aria-hidden="true" />
        </span>
      ) : (
        <Btn key={id} disabled aria-busy="true">
          <Loader2 className="lucide-inline animate-spin" /> {i18nT('apps.workflows.kas.pausing')}
        </Btn>
      )
    }
    const spec = specs[id]
    if (!spec) return null
    if (look === 'icon' && (id === 'stop' || id === 'open-run')) {
      // These two carry their word even among icons. A bare square read as "make
      // bigger" to a first-time reader, and it ends the run; Open run is the way
      // to the step that waits for the person.
      return (
        <Btn key={id} title={spec.title} onClick={spec.run} disabled={disabledFor(id)} className={`px-1.5 py-0.5 gap-1 text-[11.5px] ${id === 'stop' ? QUIET_STOP : ''}`} data-control={id}>
          <spec.Icon className="lucide-inline" aria-hidden="true" /> {spec.label}
        </Btn>
      )
    }
    if (look === 'icon') {
      return (
        <IconButton
          key={id}
          variant={spec.danger ? 'danger' : spec.primary ? 'accent' : 'default'}
          aria-label={spec.label}
          title={spec.title}
          onClick={spec.run}
          disabled={disabledFor(id)}
          data-control={id}
        >
          <spec.Icon size={13} aria-hidden="true" />
        </IconButton>
      )
    }
    return (
      <Btn key={id} primary={spec.primary} danger={spec.danger} title={spec.title} onClick={spec.run} disabled={disabledFor(id)} className={id === 'stop' ? QUIET_STOP : undefined} data-control={id}>
        <spec.Icon className="lucide-inline" aria-hidden="true" /> {spec.label}
      </Btn>
    )
  }

  // Over the places this surface gives the group: all are buttons when they fit
  // and none is menu-only, else the first that is not menu-only is the one
  // button beside the menu, or, with no place, none. The inert Pausing mark is no control, so it keeps its spot beside the menu.
  const buttonable = ids.filter(id => !menuOnly.includes(id))
  const lead = buttonable.filter((id, place) => id === 'pausing' || (place === 0 && buttons > 0))
  const shown = buttonable.length === ids.length && ids.length <= buttons ? ids : lead
  const more = ids.filter(id => !shown.includes(id) && id !== 'pausing')
  const moreLabel = i18nT('apps.workflows.kas.run_more_actions', { name: mark ? `${title} · ${mark}` : title })
  const menu =
    more.length > 0 || menuItem ? (
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          {look === 'icon' ? (
            <IconButton aria-label={moreLabel} data-testid="kas-run-more" onPointerDown={layer.rememberOpener} onKeyDown={layer.rememberOpener} onClick={layer.rememberOpener}>
              <MoreHorizontal size={13} aria-hidden="true" />
            </IconButton>
          ) : (
            <Btn className="!px-1.5" aria-label={moreLabel} title={moreLabel} data-testid="kas-run-more" onPointerDown={layer.rememberOpener} onKeyDown={layer.rememberOpener} onClick={layer.rememberOpener}>
              <MoreHorizontal size={14} aria-hidden="true" />
            </Btn>
          )}
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" onCloseAutoFocus={layer.onCloseAutoFocus}>
          {menuItem ? (
            <DropdownMenuItem onSelect={menuItem.run} data-testid={menuItem.testId}>
              <menuItem.Icon size={13} className="shrink-0 text-muted" aria-hidden="true" />
              <span>{menuItem.label}</span>
            </DropdownMenuItem>
          ) : null}
          {more.map(id => {
            const spec = specs[id]
            if (!spec) return null
            const opensConfirm = confirmFromMenu[id]
            return (
              <DropdownMenuItem key={id} onSelect={opensConfirm ? () => layer.openLayer(opensConfirm) : spec.run} disabled={disabledFor(id)} title={spec.title} data-control={id}>
                <spec.Icon size={13} className={`shrink-0 ${spec.danger ? 'text-danger' : 'text-muted'}`} aria-hidden="true" />
                <span>{spec.label}</span>
              </DropdownMenuItem>
            )
          })}
        </DropdownMenuContent>
      </DropdownMenu>
    ) : null

  const controls =
    ids.length > 0 || menuItem ? (
      <span className={`inline-flex items-center shrink-0 ${look === 'icon' ? 'gap-0.5' : 'gap-1.5'}`} data-testid="kas-run-controls">
        {shown.map(button)}
        {menu}
        {confirmDialog}
      </span>
    ) : (
      confirmDialog
    )
  return { controls, failure }
}
