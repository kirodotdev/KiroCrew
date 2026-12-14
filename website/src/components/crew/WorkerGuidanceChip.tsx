import { useId, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Info, Settings2 } from 'lucide-react'

import { api } from '../../api/client'
import type { WorkerGuidanceRulesLayer, WorkerGuidanceState, WorkItemGuidance } from '../../api/crewBoard'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { guidanceDirs } from '../../lib/workerGuidance'
import { PREVIEW_CONDUCTOR_WORKER_GUIDANCE } from '../../utils/previewFlags'
import SimpleSelect from '../SimpleSelect'
import ErrorNotice from '../ErrorNotice'
import { Popover, PopoverContent, PopoverTrigger } from '../ui/popover'

/** The query key of one conductor chat's worker guidance read. */
export function workerGuidanceQueryKey(conductor: string): readonly unknown[] {
  return ['worker-guidance', conductor]
}

/**
 * The conductor Board's Status worker guidance chip (rfc-conductor-worker-profiles.md
 * v0): which guidance files this chat's conductor may hand a worker, and the one
 * an item gets when the conductor names none. The list is read-only: the files
 * are edited by hand. Renders nothing while the `conductor_worker_guidance`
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
  const qc = useQueryClient()
  const titleId = useId()
  const contentRef = useRef<HTMLDivElement>(null)
  const key = workerGuidanceQueryKey(conductor)
  const read = useQuery({ queryKey: key, queryFn: () => api.workerGuidance(conductor) })
  const write = useMutation({
    mutationFn: (next: { allowed: string[]; fallback: string }) => api.setWorkerGuidance(conductor, next.allowed, next.fallback),
    onMutate: async () => { await qc.cancelQueries({ queryKey: key }) },
    onSuccess: (data: WorkerGuidanceState) => qc.setQueryData(key, data),
  })
  const data = read.data
  const allowed = data?.allowed ?? []
  const fallback = data?.default ?? ''
  const missing = allowed.filter(name => !data?.files.some(file => file.name === name))
  const toggle = (name: string, checked: boolean) => {
    const next = checked ? [...allowed, name] : allowed.filter(n => n !== name)
    write.mutate({ allowed: next, fallback: next.includes(fallback) ? fallback : '' })
  }
  const label = i18nT('components.workerGuidance.chip', { n: fmtNumber(allowed.length) })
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
        // Focus the panel itself, not its first control: while the opening read
        // runs every box is off, so focus would jump to a link at the bottom.
        // Tab then walks the controls in order.
        onOpenAutoFocus={e => { e.preventDefault(); contentRef.current?.focus({ preventScroll: true }) }}
        className="w-[380px] max-w-[90vw] max-h-[var(--radix-popover-content-available-height)] overflow-y-auto"
      >
        <div className="text-[12px]">
        {/* Plain text, not an info tip: a tip opens over the rows below it,
            right where the options are. */}
        <p id={titleId} className="text-[12.5px] font-medium text-text-strong">{i18nT('components.workerGuidance.title')}</p>
        <p className="mt-1 text-muted leading-snug">{i18nT('components.workerGuidance.intro_access')}</p>
        {/* Nothing to lose on hand-off: every tick is saved as it is made. */}
        {read.isError && <ErrorNotice variant="inline" message={i18nT('components.workerGuidance.load_failed')} askAgent testId="worker-guidance-load-error" />}
        {data && data.files.length === 0 && (
          <p className="mt-2 text-muted" data-testid="worker-guidance-empty">{i18nT('components.workerGuidance.no_files', guidanceDirs)}</p>
        )}
        {data && (data.files.length > 0 || missing.length > 0) && (
          <ul className="mt-2 flex flex-col gap-1.5 list-none p-0 m-0">
            {data.files.map(file => {
              const usable = !file.error
              return (
                <li key={file.name} className="flex flex-col">
                  <label className={`flex items-center gap-2 ${usable ? 'cursor-pointer' : 'opacity-60'}`}>
                    <input
                      type="checkbox"
                      className="rounded"
                      aria-label={file.name}
                      checked={allowed.includes(file.name)}
                      disabled={(!usable && !allowed.includes(file.name)) || write.isPending || read.isFetching}
                      onChange={e => toggle(file.name, e.target.checked)}
                    />
                    <span className="font-medium text-text">{file.name}</span>
                    <span className="text-muted">
                      {file.layer === 'project' ? i18nT('components.workerGuidance.layer_project') : i18nT('components.workerGuidance.layer_global')}
                    </span>
                  </label>
                  <span className="pl-6 text-muted break-all">{file.path}</span>
                  {file.description && <span className="pl-6 text-text">{file.description}</span>}
                  {file.error === 'unreadable'
                    ? <ErrorNotice variant="inline" message={unusableText(file.error, file.name)} askAgent testId={`worker-guidance-file-error-${file.name}`} />
                    : file.error && <span className="pl-6 text-danger-text">{unusableText(file.error, file.name)}</span>}
                  {file.ignored_keys.length > 0 && (
                    <span className="pl-6 text-muted">{i18nT('components.workerGuidance.ignored', { keys: file.ignored_keys.join(', ') })}</span>
                  )}
                </li>
              )
            })}
            {missing.map(name => (
              <li key={name} className="flex flex-col">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    className="rounded"
                    aria-label={name}
                    checked
                    disabled={write.isPending || read.isFetching}
                    onChange={e => toggle(name, e.target.checked)}
                  />
                  <span className="font-medium text-text">{name}</span>
                </label>
                <span className="pl-6 text-muted">{i18nT('components.workerGuidance.missing')}</span>
              </li>
            ))}
          </ul>
        )}
        {/* Always shown, so ticking a file never moves the rows under the
            pointer; only an allowed file can be chosen, so with none it is off. */}
        {data && (
          <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="text-muted" aria-hidden="true">{i18nT('components.workerGuidance.default_when_none')}</span>
            <SimpleSelect
              aria-label={i18nT('components.workerGuidance.default_when_none')}
              options={allowed}
              clearLabel={i18nT('components.workerGuidance.default_none')}
              value={fallback}
              disabled={allowed.length === 0 || write.isPending || read.isFetching}
              onChange={value => write.mutate({ allowed, fallback: value })}
            />
          </div>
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
        {write.isError && <ErrorNotice variant="inline" message={i18nT('components.workerGuidance.save_failed')} askAgent testId="worker-guidance-save-error" />}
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
