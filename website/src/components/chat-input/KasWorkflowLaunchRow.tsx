import { useId, useRef, useState } from 'react'
import { Check, ChevronDown, ChevronRight, Loader2, Workflow } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../ErrorNotice'
import { RadioChipGroup, radioChip } from '../RadioChipGroup'
import { useKasWorkflowLaunch } from '../workflows/kas/useKasWorkflowLaunch'

/**
 * The copy for each value id of Kiro Agent's `workflowLaunch` option, keyed by the
 * agent's value id as kiro-team/kiro-extension keys its own (main at 5ebd2be669:
 * `packages/kiro-ui-agent-chat/src/session-view/components/SessionView/WorkflowLaunchControl/WorkflowLaunchControl.tsx`
 * line 31 for the title, which writes a colon a menu row drops, and
 * `useWorkflowLaunchControl.ts` lines 9 to 23 for the labels and subtitles). The
 * English of each is one line of `apps.workflows.kas` in `en.manual.json`. Getters,
 * so a language switch reads the new catalog.
 */
const LAUNCH_COPY: Record<string, { label: () => string; subtitle: () => string }> = {
  'when-asked': {
    label: () => i18nT('apps.workflows.kas.launch_when_asked'),
    subtitle: () => i18nT('apps.workflows.kas.launch_when_asked_desc'),
  },
  'large-tasks': {
    label: () => i18nT('apps.workflows.kas.launch_large_tasks'),
    subtitle: () => i18nT('apps.workflows.kas.launch_large_tasks_desc'),
  },
  'delegate-all': {
    label: () => i18nT('apps.workflows.kas.launch_delegate_all'),
    subtitle: () => i18nT('apps.workflows.kas.launch_delegate_all_desc'),
  },
}

/** A value's label: its copy, else the agent's own name for it, else its id. */
function launchLabel(value: string, name?: string): string {
  return Object.hasOwn(LAUNCH_COPY, value) ? LAUNCH_COPY[value].label() : (name || value)
}

/** A value's subtitle, or `null` for a value id with no copy. */
function launchSubtitle(value: string): string | null {
  return Object.hasOwn(LAUNCH_COPY, value) ? LAUNCH_COPY[value].subtitle() : null
}

/**
 * The composer "+" menu's "Use workflows" row for chat `slot` (`null` draws
 * nothing): the title with the chat's value under it, unfolding in place to the
 * values the chat offers, each with its subtitle and the current one checked.
 *
 * It draws only while the chat's `selection-capabilities` read carries the option
 * (`useKasWorkflowLaunch`), which the gateway gives a Kiro Agent session that offers
 * it, or a new chat with no session while Kiro Workflows is on; nothing stands in its
 * place otherwise. A pick of another value posts it for this chat alone; the row shows
 * the pick while it is on its way and the agent's answer after. A refused pick leaves
 * the chat's earlier value and says why under the row.
 */
export function KasWorkflowLaunchRow({ slot }: { slot: string | null }) {
  const launch = useKasWorkflowLaunch(slot)
  const [open, setOpen] = useState(false)
  const rowRef = useRef<HTMLButtonElement>(null)
  const baseId = useId()
  if (!launch.setting) return null
  const { options } = launch.setting
  const shown = launch.shownValue ?? launch.setting.value
  const shownName = options.find(o => o.value === shown)?.name
  const title = i18nT('apps.workflows.kas.use_workflows')
  const pick = (value: string) => {
    setOpen(false)
    rowRef.current?.focus()
    if (value !== shown) launch.choose(value)
  }
  return (
    <div className="mt-2 pt-2 border-t border-border flex flex-col gap-0.5" data-testid="kas-workflow-launch-row">
      <button
        ref={rowRef}
        type="button"
        aria-expanded={open}
        aria-controls={`${baseId}-values`}
        aria-busy={launch.pending || undefined}
        onClick={() => setOpen(o => !o)}
        className="w-full flex items-center gap-2.5 px-2 py-1.5 rounded-lg bg-transparent hover:bg-bg-hover transition-colors cursor-pointer text-left"
      >
        <Workflow size={14} className="w-4 shrink-0 text-muted lucide-inline" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="text-[12px] font-medium text-text">{title}</div>
          <div className="text-[11px] text-muted leading-snug">{launchLabel(shown, shownName)}</div>
        </div>
        {launch.pending
          ? <Loader2 size={13} className="shrink-0 text-muted animate-spin" aria-hidden="true" />
          : open
            ? <ChevronDown size={13} className="shrink-0 text-muted" aria-hidden="true" />
            : <ChevronRight size={13} className="shrink-0 text-muted" aria-hidden="true" />}
      </button>
      {open && (
        <div id={`${baseId}-values`}>
          <RadioChipGroup ariaLabel={title} className="flex flex-col gap-0.5">
            {options.map((option, index) => {
              const checked = option.value === shown
              const subtitle = launchSubtitle(option.value)
              const labelId = `${baseId}-label-${index}`
              const subtitleId = `${baseId}-subtitle-${index}`
              return (
                <button
                  key={option.value}
                  type="button"
                  {...radioChip(checked)}
                  aria-labelledby={labelId}
                  aria-describedby={subtitle ? subtitleId : undefined}
                  disabled={launch.pending}
                  onClick={() => pick(option.value)}
                  className="w-full flex items-start gap-2 pl-8 pr-2 py-1.5 rounded-lg bg-transparent hover:bg-bg-hover transition-colors cursor-pointer text-left disabled:opacity-40 disabled:cursor-default"
                >
                  <div className="min-w-0 flex-1">
                    <div id={labelId} className={`text-[12px] font-medium ${checked ? 'text-accent' : 'text-text'}`}>
                      {launchLabel(option.value, option.name)}
                    </div>
                    {subtitle && <div id={subtitleId} className="text-[11px] text-muted leading-snug">{subtitle}</div>}
                  </div>
                  {checked && <Check size={12} className="shrink-0 mt-0.5 text-accent" aria-hidden="true" />}
                </button>
              )
            })}
          </RadioChipGroup>
        </div>
      )}
      {/* No hand-off: the menu sits over the composer, which may hold an unsent draft. */}
      <ErrorNotice className="px-2" variant="inline" message={launch.errorMessage} />
    </div>
  )
}
