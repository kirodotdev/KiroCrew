import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Settings2 } from 'lucide-react'

import { api } from '../../api/client'
import type { WorkerGuidanceState, WorkItemGuidance } from '../../api/crewBoard'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { guidanceDirs } from '../../lib/workerGuidance'
import { PREVIEW_CONDUCTOR_WORKER_GUIDANCE } from '../../utils/previewFlags'
import SimpleSelect from '../SimpleSelect'
import ErrorNotice from '../ErrorNotice'
import InfoTip from '../InfoTip'
import { Popover, PopoverContent, PopoverTrigger } from '../ui/popover'

/** Where conductor.md lives (`worker_guidance.rules_files`): the layer roots, one level above `guidanceDirs`. */
const rulesDirs = { global: '~/.kiro/crew/', project: '.kiro/crew/' } as const

/** The query key of one conductor chat's worker guidance read. */
export function workerGuidanceQueryKey(conductor: string): readonly unknown[] {
  return ['worker-guidance', conductor]
}

/**
 * The conductor Board's Status worker guidance chip (rfc-conductor-worker-profiles.md
 * v0): which guidance files this chat's conductor may hand a worker, and the one
 * an item gets when the conductor names none. The list is read-only: the files
 * are edited by hand. Renders nothing while the `conductor_worker_guidance`
 * preview is off.
 */
export function WorkerGuidanceChip({ conductor }: { conductor: string }) {
  const on = usePreviewFlag(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
  if (!on || !conductor) return null
  return <WorkerGuidanceChipOn conductor={conductor} />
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

function WorkerGuidanceChipOn({ conductor }: { conductor: string }) {
  const [open, setOpen] = useState(false)
  const qc = useQueryClient()
  const titleId = useId()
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
          title={i18nT('components.workerGuidance.chip_hint')}
          className="h-7 px-2 rounded-lg text-muted flex items-center gap-1 max-w-full min-w-0 cursor-pointer transition-all bg-transparent border-none text-[12px] hover:text-text hover:bg-bg-hover outline-hidden focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-accent/50 focus-visible:-outline-offset-2"
        >
          <Settings2 size={13} aria-hidden="true" className="shrink-0" />
          {/* The Status column is narrow: a long translation truncates, the full label stays on hover and in aria-label. */}
          <span className="truncate" title={label}>{label}</span>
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
        className="w-[380px] max-w-[90vw] max-h-[var(--radix-popover-content-available-height)] overflow-y-auto"
      >
        <div className="text-[12px]">
        <div className="flex items-center gap-1.5">
          <p id={titleId} className="text-[12.5px] font-medium text-text-strong">{i18nT('components.workerGuidance.title')}</p>
          <InfoTip text={i18nT('components.workerGuidance.intro')} />
        </div>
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
                  <span className="pl-6 text-muted break-all" title={file.path}>{file.path}</span>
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
        {/* Only an allowed file can be the default, so with none there is nothing to choose. */}
        {data && allowed.length > 0 && (
          <div className="mt-3 flex items-center gap-2">
            <span className="text-muted" aria-hidden="true">{i18nT('components.workerGuidance.default_label')}</span>
            <SimpleSelect
              aria-label={i18nT('components.workerGuidance.default_label')}
              options={allowed}
              clearLabel={i18nT('components.workerGuidance.default_none')}
              value={fallback}
              disabled={write.isPending || read.isFetching}
              onChange={value => write.mutate({ allowed, fallback: value })}
            />
          </div>
        )}
        {data && (
          <div className="mt-3">
            <span className="block font-medium text-text">{i18nT('components.workerGuidance.rules_label')}</span>
            {data.rules.length === 0
              ? <span className="block text-muted">{i18nT('components.workerGuidance.rules_none', rulesDirs)}</span>
              : <ul className="list-none p-0 m-0">{data.rules.map(path => <li key={path} className="text-muted break-all">{path}</li>)}</ul>}
          </div>
        )}
        {write.isError && <ErrorNotice variant="inline" message={i18nT('components.workerGuidance.save_failed')} askAgent testId="worker-guidance-save-error" />}
        {data && data.omitted > 0 && (
          <p className="mt-2 text-muted" data-testid="worker-guidance-omitted">{i18nT('components.workerGuidance.omitted', { n: fmtNumber(data.omitted) })}</p>
        )}
        <p className="mt-2 text-muted leading-snug">{i18nT('components.workerGuidance.edit_by_hand')}</p>
        </div>
      </PopoverContent>
    </Popover>
  )
}
