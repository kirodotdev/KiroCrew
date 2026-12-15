import { useId, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Info, Settings2 } from 'lucide-react'

import { api } from '../../api/client'
import type { WorkerGuidanceRulesLayer, WorkItemGuidance } from '../../api/crewBoard'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { guidanceDirs } from '../../lib/workerGuidance'
import { PREVIEW_CONDUCTOR_WORKER_GUIDANCE } from '../../utils/previewFlags'
import ErrorNotice from '../ErrorNotice'
import { Popover, PopoverContent, PopoverTrigger } from '../ui/popover'

/** The query key of one conductor chat's worker guidance read. */
export function workerGuidanceQueryKey(conductor: string): readonly unknown[] {
  return ['worker-guidance', conductor]
}

/**
 * The conductor Board's Status worker guidance chip (rfc-conductor-worker-profiles.md
 * v0): every guidance file this chat's conductor may hand a worker, with the
 * name and description its turn note shows (`worker_guidance.conductor_note`),
 * and how it picks. The list is read-only: the files are edited by hand. Renders nothing while the `conductor_worker_guidance`
 * preview is off. *onOpenSteering*, when given, opens this chat's own
 * "Steering in this chat" list (the side panel's Context breakdown tab).
 */
export function WorkerGuidanceChip({ conductor, onOpenSteering }: { conductor: string; onOpenSteering?: () => void }) {
  const on = usePreviewFlag(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
  if (!on || !conductor) return null
  return <WorkerGuidanceChipOn conductor={conductor} onOpenSteering={onOpenSteering} />
}

/**
 * A Board item's guidance chip: the guidance file the item was dispatched with,
 * its path on hover. Nothing for an item that ran with none, or while the
 * preview is off.
 */
export function ItemGuidanceChip({ guidance }: { guidance?: WorkItemGuidance | null }) {
  const on = usePreviewFlag(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
  if (!on || !guidance?.name) return null
  return (
    <span
      data-testid="item-guidance-chip"
      title={i18nT('components.workerGuidance.item_chip_hint', { path: guidance.path })}
      className="inline-flex items-center rounded-md border border-border px-1.5 text-[11px] leading-[18px] text-muted"
    >
      {guidance.name}
    </span>
  )
}

/** One conductor.md place: its layer, who it reaches (`worker_guidance.conductor_rules_section`
 *  adds the global file to every built-in conductor, `CONDUCTOR_TEMPLATES`, and the project
 *  file to those of that workspace), its path and whether it is there. Literal keys for the i18n check. */
function RulesLayerRow({ row }: { row: WorkerGuidanceRulesLayer }) {
  const global = row.layer === 'global'
  const state = (() => {
    switch (row.state) {
      case 'found': return i18nT('components.workerGuidance.rules_found')
      case 'unusable': return i18nT('components.workerGuidance.rules_unusable')
      case 'no_workspace': return i18nT('components.workerGuidance.rules_no_workspace')
      default: return i18nT('components.workerGuidance.rules_missing')
    }
  })()
  return (
    <li className="flex flex-col" data-testid={`worker-guidance-rules-${row.layer}`} data-state={row.state}>
      <span className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium text-text">
          {global ? i18nT('components.workerGuidance.rules_global') : i18nT('components.workerGuidance.rules_project')}
        </span>
        {row.state !== 'unusable' && <span className={row.state === 'found' ? 'text-ok-text' : 'text-muted'}>{state}</span>}
      </span>
      {/* A file that is there but not read is an error to fix, with the agent hand-off. */}
      {row.state === 'unusable' && <ErrorNotice variant="inline" message={state} askAgent testId={`worker-guidance-rules-error-${row.layer}`} />}
      <span className="text-muted">
        {global ? i18nT('components.workerGuidance.rules_global_scope') : i18nT('components.workerGuidance.rules_project_scope')}
      </span>
      {row.path && <span className="text-muted break-all">{row.path}</span>}
    </li>
  )
}

/** How to fix a file the gateway cannot use, per its code (`worker_guidance.GuidanceFile`).
 *  *stem* is the file name without `.md`, the value `name:` must carry.
 *  Literal keys, so the i18n key check sees each one. */
function unusableText(code: string, stem: string): string {
  switch (code) {
    case 'no_name': return i18nT('components.workerGuidance.error_no_name', { stem })
    case 'name_mismatch': return i18nT('components.workerGuidance.error_name_mismatch', { stem })
    case 'bad_name': return i18nT('components.workerGuidance.error_bad_name')
    case 'no_description': return i18nT('components.workerGuidance.error_no_description')
    default: return i18nT('components.workerGuidance.error_unreadable')
  }
}

function WorkerGuidanceChipOn({ conductor, onOpenSteering }: { conductor: string; onOpenSteering?: () => void }) {
  const [open, setOpen] = useState(false)
  const titleId = useId()
  const contentRef = useRef<HTMLDivElement>(null)
  const read = useQuery({ queryKey: workerGuidanceQueryKey(conductor), queryFn: () => api.workerGuidance(conductor) })
  const data = read.data
  // The count the conductor is offered: every usable file (`worker_guidance.offered`).
  const usable = data?.files.filter(file => !file.error).length ?? 0
  const label = i18nT('components.workerGuidance.chip', { n: fmtNumber(usable) })
  return (
    // Files are edited by hand while the dashboard is open, so every opening reads them again.
    <Popover open={open} onOpenChange={next => { setOpen(next); if (next) void read.refetch() }}>
      <PopoverTrigger asChild>
        <button
          type="button"
          data-testid="worker-guidance-chip"
          aria-label={label}
          /* No `title` here or on the label: a browser tooltip opens under the
             pointer that just clicked, right over the popover's first rows. */
          className="mb-2 h-7 px-2 rounded-lg border border-border bg-bg-hover/40 text-text flex items-center gap-1.5 w-fit max-w-full min-w-0 cursor-pointer transition-colors text-[12px] font-medium hover:bg-bg-hover data-[state=open]:bg-bg-hover outline-hidden focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-accent/50 focus-visible:-outline-offset-2"
        >
          <Settings2 size={13} aria-hidden="true" className="shrink-0 text-muted" />
          {/* The Status column is narrow: a long translation truncates; the full label stays in aria-label. */}
          <span className="truncate">{label}</span>
        </button>
      </PopoverTrigger>
      <PopoverContent
        side="bottom"
        align="start"
        sideOffset={8}
        collisionPadding={8}
        role="dialog"
        aria-labelledby={titleId}
        data-testid="worker-guidance-popover"
        ref={contentRef}
        tabIndex={-1}
        // Focus the panel itself, not its first control: the only controls are
        // links near the bottom, and focus there would scroll the list away.
        onOpenAutoFocus={e => { e.preventDefault(); contentRef.current?.focus({ preventScroll: true }) }}
        className="w-[380px] max-w-[90vw] max-h-[var(--radix-popover-content-available-height)] overflow-y-auto"
      >
        <div className="text-[12px]">
        {/* Plain text, not an info tip: a tip opens over the rows below it,
            right where the options are. */}
        <p id={titleId} className="text-[12.5px] font-medium text-text-strong">{i18nT('components.workerGuidance.title')}</p>
        <p className="mt-1 text-muted leading-snug">{i18nT('components.workerGuidance.intro_access')}</p>
        {read.isError && <ErrorNotice variant="inline" message={i18nT('components.workerGuidance.load_failed')} askAgent testId="worker-guidance-load-error" />}
        {data && data.files.length === 0 && (
          <p className="mt-2 text-muted" data-testid="worker-guidance-empty">{i18nT('components.workerGuidance.no_files', guidanceDirs)}</p>
        )}
        {data && data.files.length > 0 && (
          <>
            {/* How the conductor uses the list below; the board label is where its pick shows. */}
            <p className="mt-2 mb-0 text-text leading-snug" data-testid="worker-guidance-how">{i18nT('components.workerGuidance.how_picks')}</p>
            <p className="mt-1 mb-0 text-muted leading-snug">{i18nT('components.workerGuidance.board_label')}</p>
            <ul className="mt-2 flex flex-col gap-2 list-none p-0 m-0">
              {data.files.map(file => (
                <li key={file.name} className="flex flex-col" data-testid={`worker-guidance-file-${file.name}`} data-layer={file.layer}>
                  <span className={`flex flex-wrap items-baseline gap-x-2 ${file.error ? 'opacity-60' : ''}`}>
                    <span className="font-medium text-text">{file.name}</span>
                    <span className="text-muted">
                      {file.layer === 'project' ? i18nT('components.workerGuidance.layer_workspace') : i18nT('components.workerGuidance.layer_global')}
                    </span>
                  </span>
                  {/* The description exactly as the conductor's turn note carries it. */}
                  {file.description && <span className="text-text">{file.description}</span>}
                  <span className="text-muted break-all">{file.path}</span>
                  {file.hides && (
                    <span className="text-muted" data-testid={`worker-guidance-hides-${file.name}`}>{i18nT('components.workerGuidance.hides_global')}</span>
                  )}
                  {file.error === 'unreadable'
                    ? <ErrorNotice variant="inline" message={unusableText(file.error, file.name)} askAgent testId={`worker-guidance-file-error-${file.name}`} />
                    : file.error && <span className="text-danger-text">{unusableText(file.error, file.name)}</span>}
                  {file.ignored_keys.length > 0 && (
                    <span className="text-muted">{i18nT('components.workerGuidance.ignored', { keys: file.ignored_keys.join(', ') })}</span>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
        {data && (
          <div className="mt-3">
            <span className="block font-medium text-text">{i18nT('components.workerGuidance.rules_label')}</span>
            {/* Both places always, found or not: the path itself is how a person learns where the file goes. */}
            <ul className="mt-1 flex flex-col gap-1.5 list-none p-0 m-0">{data.rule_layers.map(row => <RulesLayerRow key={row.layer} row={row} />)}</ul>
          </div>
        )}
        {/* Steering reaches every chat; its own per-chat list lives in the
            Context breakdown tab, so this points there rather than copying it. */}
        {data && (
          <div className="mt-3" data-testid="worker-guidance-steering">
            <span className="block font-medium text-text">{i18nT('components.workerGuidance.steering_label')}</span>
            <p className="m-0 text-muted leading-snug">
              {i18nT('components.workerGuidance.steering_note')}
              {onOpenSteering && (
                <>
                  {' '}
                  <button
                    type="button"
                    data-testid="worker-guidance-open-steering"
                    className="inline p-0 bg-transparent border-none text-accent hover:underline cursor-pointer outline-hidden focus-visible:underline"
                    onClick={() => { setOpen(false); onOpenSteering() }}
                  >
                    {i18nT('components.workerGuidance.steering_open')}
                  </button>
                </>
              )}
            </p>
          </div>
        )}
        {data && data.omitted > 0 && (
          <p className="mt-2 text-muted" data-testid="worker-guidance-omitted">{i18nT('components.workerGuidance.omitted', { n: fmtNumber(data.omitted) })}</p>
        )}
        {/* A note about every section above, so it sits apart below them. */}
        <p className="mt-3 mb-0 flex items-start gap-1.5 rounded-md bg-bg-hover/60 px-2 py-1.5 text-text leading-snug" data-testid="worker-guidance-edit-note">
          <Info size={13} aria-hidden="true" className="mt-px shrink-0 text-muted" />
          <span>{i18nT('components.workerGuidance.edit_by_hand')}</span>
        </p>
        </div>
      </PopoverContent>
    </Popover>
  )
}
