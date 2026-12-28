import { useId, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, ExternalLink, Info, Settings2 } from 'lucide-react'

import { api } from '../../api/client'
import type { WorkerGuidanceFile, WorkerGuidanceRulesLayer, WorkItemGuidance } from '../../api/crewBoard'
import { useCrewMode } from '../../hooks/usePreviewFlag'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { guidanceDirs, rulesDirs, WORKER_GUIDANCE_DOC } from '../../lib/workerGuidance'
import ErrorNotice from '../ErrorNotice'
import { Btn } from '../ui'
import { Popover, PopoverContent, PopoverTrigger } from '../ui/popover'

/** The query key of one conductor chat's worker guidance read. */
export function workerGuidanceQueryKey(conductor: string): readonly unknown[] {
  return ['worker-guidance', conductor]
}

/**
 * The conductor Board's Status worker guidance chip (rfc-conductor-worker-profiles.md
 * v0): every guidance file this chat's conductor may hand a worker, with the
 * name and description its turn note shows (`worker_guidance.conductor_note`),
 * and how it picks. The list is read-only: the files are edited by hand. Renders nothing in a
 * build without conductor mode (LTS). *onOpenSteering*, when given, opens this chat's own
 * "Steering in this chat" list (the side panel's Context breakdown tab).
 */
export function WorkerGuidanceChip({ conductor, onOpenSteering }: { conductor: string; onOpenSteering?: () => void }) {
  const on = useCrewMode()
  if (!on || !conductor) return null
  return <WorkerGuidanceChipOn conductor={conductor} onOpenSteering={onOpenSteering} />
}

/**
 * A Board item's guidance chip: the guidance file the item was dispatched with,
 * its path on hover. Nothing for an item that ran with none, or in a build
 * without conductor mode (LTS).
 */
export function ItemGuidanceChip({ guidance }: { guidance?: WorkItemGuidance | null }) {
  const on = useCrewMode()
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

/** A chevron that turns as its fold opens; still under reduced motion. */
function FoldChevron() {
  return (
    <ChevronRight
      size={12}
      aria-hidden="true"
      className="mr-1 shrink-0 text-muted transition-transform duration-150 motion-reduce:transition-none group-data-[state=open]:rotate-90"
    />
  )
}

/** One fold's open state and the props that tie its toggle to its content:
 *  a native button with aria-expanded and aria-controls, and `data-state` for
 *  the chevron. Plain state, not Radix Collapsible: that primitive would put
 *  its whole package on the dashboard's first load for two toggles. */
function useFold() {
  const [open, setOpen] = useState(false)
  const contentId = useId()
  const state = open ? 'open' : 'closed'
  return {
    open,
    contentId,
    trigger: {
      'aria-expanded': open,
      'aria-controls': contentId,
      'data-state': state,
      onClick: () => setOpen(o => !o),
    },
  }
}

/** Btn's own surface switched off: a fold toggle reads as its text. */
const FOLD_TOGGLE = 'p-0 gap-0 rounded-none border-0 bg-transparent hover:bg-transparent text-inherit text-[length:inherit] transition-none active:scale-100'

/** Long text folded behind a small toggle.
 *  Colour and type sit on plain wrappers; the toggle carries layout only. */
function Fold({ label, testId, className, children }: { label: string; testId: string; className?: string; children: ReactNode }) {
  const fold = useFold()
  return (
    <div className={`text-muted ${className ?? ''}`}>
      <Btn type="button" {...fold.trigger} data-testid={testId} className={`${FOLD_TOGGLE} group inline-flex items-center cursor-pointer`}>
        <FoldChevron />
        <span className="group-hover:text-text group-focus-visible:underline">{label}</span>
      </Btn>
      {fold.open && (
        <div id={fold.contentId}>
          <div className="mt-1 ml-[5px] pl-[11px] border-l border-border">{children}</div>
        </div>
      )}
    </div>
  )
}

/** One guidance file: its name row opens the description and path, nested under it.
 *  What needs action or explains a surprise (a hidden global file, a file the
 *  gateway cannot use) stays visible while folded. */
function FileRow({ file }: { file: WorkerGuidanceFile }) {
  const hint = file.error && unusableText(file.error, file.name)
  const fold = useFold()
  return (
    <li data-testid={`worker-guidance-file-${file.name}`} data-layer={file.layer}>
      <Btn type="button" {...fold.trigger} data-testid={`worker-guidance-file-toggle-${file.name}`} className={`${FOLD_TOGGLE} group flex items-center max-w-full cursor-pointer`}>
        <span className={`flex items-center ${file.error ? 'opacity-60' : ''}`}>
          <FoldChevron />
          <span className="break-all text-left font-medium text-text group-focus-visible:underline">{file.name}</span>
        </span>
      </Btn>
      <div className="ml-[17px]">
        {file.hides && (
          <span className="block text-muted" data-testid={`worker-guidance-hides-${file.name}`}>{i18nT('components.workerGuidance.hides_global')}</span>
        )}
        {file.error === 'unreadable'
          ? <ErrorNotice variant="inline" message={hint} askAgent testId={`worker-guidance-file-error-${file.name}`} />
          : hint && <span className="block text-danger-text">{hint}</span>}
      </div>
      {fold.open && <div id={fold.contentId} data-testid={`worker-guidance-file-details-${file.name}`}>
        <div className="mt-0.5 ml-[5px] pl-[11px] border-l border-border flex flex-col text-[11.5px] leading-snug text-muted">
          {/* The description exactly as the conductor's turn note carries it. */}
          {file.description && <span className="text-text">{file.description}</span>}
          <span className="break-all">{file.path}</span>
          {file.ignored_keys.length > 0 && (
            <span>{i18nT('components.workerGuidance.ignored', { keys: file.ignored_keys.join(', ') })}</span>
          )}
        </div>
      </div>}
    </li>
  )
}

/** One guidance layer, laid out like a conductor.md row: its heading, who it
 *  reaches (`worker_guidance.offered` lists the global folder to every
 *  conductor chat and the workspace folder to that workspace's), then its files
 *  or, with none, where to add one. Literal keys for the i18n check. */
function FilesLayer({ layer, files, hasWorkspace }: { layer: 'global' | 'project'; files: WorkerGuidanceFile[]; hasWorkspace: boolean }) {
  const global = layer === 'global'
  const mine = files.filter(file => file.layer === layer)
  return (
    <section className="flex flex-col" data-testid={`worker-guidance-layer-${layer}`}>
      <span className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium text-text">
          {global ? i18nT('components.workerGuidance.rules_global') : i18nT('components.workerGuidance.rules_project')}
        </span>
        {mine.length === 0 && (
          <span className="text-muted">
            {hasWorkspace ? i18nT('components.workerGuidance.rules_missing') : i18nT('components.workerGuidance.rules_no_workspace')}
          </span>
        )}
      </span>
      <span className="text-muted">
        {global ? i18nT('components.workerGuidance.files_global_scope') : i18nT('components.workerGuidance.files_project_scope')}
      </span>
      {/* With no file, the folder is how a person learns where one goes. */}
      {mine.length === 0 && hasWorkspace && <span className="text-muted break-all">{global ? guidanceDirs.global : guidanceDirs.project}</span>}
      {mine.length > 0 && (
        <ul className="mt-1 flex flex-col gap-1 list-none p-0 m-0">{mine.map(file => <FileRow key={file.name} file={file} />)}</ul>
      )}
    </section>
  )
}

function WorkerGuidanceChipOn({ conductor, onOpenSteering }: { conductor: string; onOpenSteering?: () => void }) {
  const [open, setOpen] = useState(false)
  const titleId = useId()
  const contentRef = useRef<HTMLDivElement>(null)
  const read = useQuery({ queryKey: workerGuidanceQueryKey(conductor), queryFn: ({ signal }) => api.workerGuidance(conductor, signal) })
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
        // Focus the panel itself, not its first control (the doc link): a focus
        // ring there reads as the thing to do before the list is read.
        onOpenAutoFocus={e => { e.preventDefault(); contentRef.current?.focus({ preventScroll: true }) }}
        className="w-[380px] max-w-[90vw] max-h-[var(--radix-popover-content-available-height)] overflow-y-auto"
      >
        <div className="text-[12px]">
        {/* Plain text, not an info tip: a tip opens over the rows below it,
            right where the options are. */}
        <p id={titleId} className="text-[12.5px] font-medium text-text-strong">{i18nT('components.workerGuidance.title')}</p>
        {/* What conductor.md and the workers/ folder do, and the doc on both. The
            copy keeps its Feature previews key, which the 2026-12-17 data-folder
            copy decision pins; it moved here when the preview row was removed. */}
        <p className="mt-1 mb-0 text-muted leading-snug">{i18nT('pages.developer.featurePreviewsTab.conductor_worker_guidance_desc', { ...guidanceDirs, ...rulesDirs })}</p>
        <a href={WORKER_GUIDANCE_DOC} target="_blank" rel="noopener noreferrer" data-testid="worker-guidance-doc" className="mt-1 inline-flex items-center gap-1 text-accent hover:underline">
          {i18nT('pages.developer.featurePreviewsTab.conductor_worker_guidance_doc')} <ExternalLink size={12} aria-hidden="true" />
        </a>
        {read.isError && <ErrorNotice variant="inline" message={i18nT('components.workerGuidance.load_failed')} askAgent testId="worker-guidance-load-error" />}
        {data && data.files.length > 0 && (
          // How the conductor uses the list below; the board label is where its pick shows.
          <Fold label={i18nT('components.workerGuidance.how_picks_toggle')} testId="worker-guidance-how-toggle" className="mt-2">
            <p className="m-0 text-text leading-snug" data-testid="worker-guidance-how">{i18nT('components.workerGuidance.how_picks')}</p>
            <p className="mt-1 mb-0 text-muted leading-snug">{i18nT('components.workerGuidance.board_label')}</p>
          </Fold>
        )}
        {data && (
          <div className="mt-2 flex flex-col gap-1.5">
            <FilesLayer layer="global" files={data.files} hasWorkspace />
            <FilesLayer layer="project" files={data.files} hasWorkspace={!!data.workspace} />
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
