/**
 * WorkerKitPane — the crewmate editor's "Add abilities" flow.
 *
 * A crewmate's abilities are the sum of its worker's source base plus whatever
 * has been added to its own config. This pane adds more: pick another agent and
 * its connections, skills, resources and auto-approvals are copied in — purely
 * additively. Anything the crewmate already has is left alone and skipped.
 * The agent's behavior directions, minus the worker base's opening text,
 * replace the file's single prompt slot; an agent without directions leaves
 * it alone. The add is previewed first and written only on confirm.
 */
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronRight, Loader2, MinusCircle, Plus, RefreshCw, type LucideIcon } from 'lucide-react'
import { Btn, PanelSectionHeader } from '../ui'
import SimpleSelect from '../SimpleSelect'
import ErrorNotice from '../ErrorNotice'
import { i18nT } from '../../i18n/t'
import { templateDisplayName } from './builtFromName'
import { changeLabel } from './workerKitLabels'
import { refusedWriteFallback, workerKitErrorText } from './workerKitErrors'
import { groupWorkerKitChanges } from './workerKitGroups'
import { PartRestartNote, partRestartFromRows } from '../settingRef/RestartRequiredBadge'
import { apiErrorCode } from '../../api/apiError'
import {
  crewCapabilitiesKey,
  crewWorkerKitApi,
  crewWorkerKitKey,
  type WorkerKitChange,
  type WorkerKitPreview,
} from '../../api/crewCapabilities'

// Each change's word as a badge tinted by its hue, with a hue-coloured glyph.
// The word is painted in `text-text`, not the hue: a plain status hue on its
// own tint falls under 4.5:1 in some dark palettes, while the glyph only needs
// the 3:1 non-text floor. The word stays, so the colour is never the only cue.
const CHANGE_BADGES: Record<WorkerKitChange['change'], { label: () => string; tint: string; Icon: LucideIcon; ink: string }> = {
  added: { label: () => i18nT('crewWorkerKit.change_added'), tint: 'bg-ok-subtle', Icon: Plus, ink: 'text-ok-text' },
  replaced: { label: () => i18nT('crewWorkerKit.change_replaced'), tint: 'bg-warn-subtle', Icon: RefreshCw, ink: 'text-warn-text' },
  skipped: { label: () => i18nT('crewWorkerKit.change_skipped'), tint: 'bg-bg', Icon: MinusCircle, ink: 'text-muted' },
}

function ChangeBadge({ change }: { change: WorkerKitChange['change'] }) {
  const { label, tint, Icon, ink } = CHANGE_BADGES[change]
  return (
    <span
      className={`inline-flex min-w-[5rem] shrink-0 items-center gap-1 rounded-full px-2 py-[2px] text-[11px] font-medium text-text ${tint}`}
      data-testid="worker-kit-change-badge"
      data-change={change}
    >
      <Icon size={12} className={`lucide-inline shrink-0 ${ink}`} aria-hidden="true" />
      {label()}
    </span>
  )
}

/** The directions row whose incoming text overwrites the slot's current directions. */
const isReplacement = (c: WorkerKitChange) => c.section === 'prompt' && c.change === 'replaced'

/** What the gate refuses (shell commands only), then, behind a closed "Which commands?" fold, the
 *  blocked commands it is about, each as written. *detail* explains the list before it. *also* lists
 *  the entries the gate checks only in simple form inside the same fold, with their explanation, so
 *  the "every" and "some" sentences never show together. */
function UnenforcedDenies({
  lead,
  text,
  label,
  entries,
  testId,
  detail,
  also = [],
}: {
  lead: string
  text: string
  label: string
  entries: string[]
  testId: string
  detail?: string
  also?: string[]
}) {
  const group = (heading: string, items: string[], explain?: string) => (
    <>
      {explain && <p className="m-0 mt-1 text-muted">{explain}</p>}
      <span className="font-medium">{heading}</span>
      <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
        {items.map(entry => (
          <li key={entry}>
            <code className="break-all font-mono text-[11px]">{entry}</code>
          </li>
        ))}
      </ul>
    </>
  )
  return (
    <div role="note" className="flex flex-col gap-1 rounded-md bg-warn-subtle px-3 py-2 text-[12px] text-text" data-testid={testId}>
      <span>
        <strong className="font-semibold">{lead}</strong> {text}
      </span>
      <details className="group flex flex-col gap-1" data-testid={`${testId}-which`}>
        <summary className="inline-flex cursor-pointer list-none items-center gap-0.5 font-medium hover:underline">
          <ChevronRight size={12} aria-hidden="true" className="transition-transform group-open:rotate-90" />
          {i18nT('crewWorkerKit.conditional_which')}
        </summary>
        {group(label, entries, detail)}
        {also.length > 0 && (
          <div className="flex flex-col gap-1" data-testid={`${testId}-also`}>
            {group(i18nT('crewWorkerKit.conditional_label'), also, i18nT('crewWorkerKit.conditional_shapes'))}
          </div>
        )}
      </details>
    </div>
  )
}

/** Whether the preview leaves out a setting at the owner's request, so its apply asks for the same. */
function leftOut(preview: WorkerKitPreview): boolean {
  return (preview.left_out?.length ?? 0) > 0
}

export default function WorkerKitPane({
  member,
  name,
  templates,
  onOpenApprovals,
  initialTemplate,
  onApplied,
  onBusyChange,
}: {
  /** The crewmate's key, for the API only — never rendered. */
  member: string
  /** The crewmate's display name. */
  name: string
  /** Installed agent templates whose abilities can be added. */
  templates: string[]
  /** Opens the editor's Approvals section, offered after an add that granted approvals. */
  onOpenApprovals?: () => void
  /** An agent to preview as soon as the pane is ready, for a door that already
   *  knows which agent the user means. The add is still written only on confirm. */
  initialTemplate?: string
  /** Called once an add has been written. */
  onApplied?: () => void
  /** Told when a preview or an add is in flight, so a host that can close the
   *  pane keeps it open until the write has reported how it ended. */
  onBusyChange?: (busy: boolean) => void
}) {
  const queryClient = useQueryClient()
  // The view only confirms the binding owns a file (and surfaces a load error);
  // there is no recorded template or "additions since" to read anymore.
  const kitQuery = useQuery({
    queryKey: crewWorkerKitKey(member),
    queryFn: () => crewWorkerKitApi.get(member),
    retry: false,
  })
  const kit = kitQuery.data
  const [template, setTemplate] = useState('')
  const [preview, setPreview] = useState<WorkerKitPreview | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<unknown>(null)
  // What the last successful add wrote, shown until the next pick: how many
  // items it added, whether it replaced the directions, whether any of them is
  // an approval (those have no row here), and whether a new gateway-routed
  // server waits for a gateway restart.
  const [done, setDone] = useState<{ count: number; replaced: boolean; approvals: boolean; restart: boolean } | null>(null)

  const clear = () => { setTemplate(''); setPreview(null); setErr(null) }

  // Auto-preview the moment an agent is picked: a preview writes nothing, so
  // there is nothing to gate behind an explicit button. `pick` is passed in because the
  // `template` state has not flushed yet when onChange fires. `notice` stays on
  // screen above a successful preview (why it was re-made); a failed preview
  // replaces it with its own error.
  const runPreview = async (pick: string = template, notice: unknown = null, withoutFallback = false) => {
    if (!pick) return
    setBusy(true)
    setErr(notice)
    setPreview(null)
    try {
      setPreview(await crewWorkerKitApi.preview(member, {
        template: pick,
        ...(withoutFallback ? { without_write_fallback: true } : {}),
      }))
    } catch (e) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  const onPick = (v: string) => {
    setTemplate(v)
    setErr(null)
    setDone(null)
    if (v) void runPreview(v)
    else setPreview(null)
  }

  const apply = async () => {
    if (!preview) return
    setBusy(true)
    setErr(null)
    try {
      const applied = await crewWorkerKitApi.apply(member, {
        template: preview.template,
        revision: preview.revision,
        ...(leftOut(preview) ? { without_write_fallback: true } : {}),
      })
      const wrote = preview.changes.filter(c => c.change === 'added')
      setDone({
        count: wrote.length,
        replaced: preview.changes.some(isReplacement),
        approvals: preview.runs_unasked || wrote.some(c => c.section === 'allowedTools'),
        restart: applied.gateway_restart_required === true,
      })
      setPreview(null)
      setTemplate('')
      onApplied?.()
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: crewWorkerKitKey(member) }),
        queryClient.invalidateQueries({ queryKey: crewCapabilitiesKey(member) }),
      ])
    } catch (e) {
      // The preview no longer matches the file or the template, so it cannot
      // be applied. Re-picking the same agent fires no change, so the pane
      // makes the fresh preview itself and keeps the reason on screen.
      const code = apiErrorCode(e)
      if (code === 'stale_revision' || code === 'revision_required') {
        await runPreview(preview.template, e, leftOut(preview))
        return
      }
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    onBusyChange?.(busy)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reports `busy`; the callback's identity is the host's
  }, [busy])

  // The door's own pick, previewed once when the pane can take one. A preview
  // writes nothing, so this is the same step a click on the picker makes.
  const initialPicked = useRef(false)
  const ready = !!kit
  useEffect(() => {
    if (!ready || !initialTemplate || initialPicked.current) return
    initialPicked.current = true
    onPick(initialTemplate)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per mount, when the pane is ready
  }, [ready, initialTemplate])

  if (kitQuery.isLoading) {
    return (
      <div className="flex items-center gap-2 text-[12px] text-muted">
        <Loader2 size={14} className="lucide-inline animate-spin" />
        {i18nT('crewWorkerKit.loading')}
      </div>
    )
  }

  // What the add writes: new items (directions into an empty slot among them),
  // and, counted apart, directions that overwrite the current ones.
  const adds = preview ? preview.changes.filter(c => c.change === 'added') : []
  const replaces = preview ? preview.changes.some(isReplacement) : false
  const templateName = preview ? templateDisplayName(preview.template) : ''
  const restart = partRestartFromRows(preview?.restarts)
  // A refusal the owner can answer by adding the agent without that one setting.
  const fallbackField = refusedWriteFallback(err)
  const heading = replaces
    ? adds.length === 0
      ? i18nT('crewWorkerKit.preview_replaces', { template: templateName })
      : i18nT('crewWorkerKit.preview_replaces_adds', { count: adds.length, template: templateName })
    : adds.length === 0
      ? i18nT('crewWorkerKit.preview_nothing_new', { template: templateName })
      : i18nT('crewWorkerKit.preview_adds', { count: adds.length, template: templateName })
  const applyLabel = replaces
    ? adds.length === 0
      ? i18nT('crewWorkerKit.apply_replace')
      : i18nT('crewWorkerKit.apply_replace_n', { count: adds.length })
    : adds.length === 0
      ? i18nT('crewWorkerKit.apply')
      : i18nT('crewWorkerKit.apply_n', { count: adds.length })

  return (
    <div className="flex flex-col gap-4" style={{ maxWidth: 560 }} data-testid="next-pane-advanced">
      <div className="flex flex-col gap-1">
        <span className="text-[12.5px] font-medium text-text">{i18nT('crewWorkerKit.title')}</span>
        <p className="m-0 text-[12px] leading-relaxed text-muted">{i18nT('crewWorkerKit.body', { name })}</p>
      </div>

      {/* No hand-off: the pane holds an unconfirmed preview; the hand-off would
          navigate away from the open editor and lose it. */}
      <ErrorNotice
        message={workerKitErrorText(kitQuery.error) ?? workerKitErrorText(err)}
        variant="inline"
        askAgent={false}
        testId="worker-kit-error"
      />

      {kit && (
        <>
          <div className="flex flex-col gap-1.5">
            <span className="text-[12px] text-text">{i18nT('crewWorkerKit.template_label')}</span>
            <SimpleSelect
              options={templates}
              optionLabels={templates.map(templateDisplayName)}
              value={template}
              onChange={onPick}
              disabled={busy}
              triggerFallback={i18nT('crewWorkerKit.pick_template')}
              aria-label={i18nT('crewWorkerKit.template_label')}
            />
          </div>

          {done && !preview && !busy && (
            <div
              role="status"
              className="flex flex-wrap items-center gap-2 rounded-md bg-ok-subtle px-3 py-2 text-[12px] text-ok-text"
              data-testid="worker-kit-done"
            >
              <Check size={14} className="lucide-inline shrink-0" />
              <span className="min-w-0 flex-1">
                {done.count > 0 && i18nT('crewWorkerKit.done_added', { count: done.count, name })}
                {done.replaced && `${done.count > 0 ? ' ' : ''}${i18nT('crewWorkerKit.done_replaced')}`}
                {done.approvals && ` ${i18nT('crewWorkerKit.done_approvals')}`}
                {done.restart && ` ${i18nT('crewWorkerKit.done_restart_required')}`}
              </span>
              {done.approvals && onOpenApprovals && (
                // The stock Btn is transparent with a `--border` edge, which
                // vanishes on the translucent ok tint; an opaque fill reads at rest.
                <Btn
                  onClick={onOpenApprovals}
                  className="border-border-strong bg-bg-elevated"
                  data-testid="worker-kit-open-approvals"
                >
                  {i18nT('crewWorkerKit.open_approvals')}
                </Btn>
              )}
            </div>
          )}

          {!preview && ((kit.unenforced_denies?.length ?? 0) > 0 || (kit.conditional_denies?.length ?? 0) > 0) && (
            <div className="flex flex-col gap-2" data-testid="worker-kit-current-state">
              <span className="text-[12px] font-medium text-text">{i18nT('crewWorkerKit.current_state_label')}</span>
              {kit.unenforced_denies && kit.unenforced_denies.length > 0 && (
                <UnenforcedDenies
                  lead={i18nT('crewWorkerKit.unenforced_lead')}
                  text={i18nT('crewWorkerKit.unenforced_current')}
                  label={i18nT('crewWorkerKit.unenforced_label')}
                  entries={kit.unenforced_denies}
                  testId="worker-kit-unenforced-current"
                  also={kit.conditional_denies}
                />
              )}
              {!kit.unenforced_denies?.length && kit.conditional_denies && kit.conditional_denies.length > 0 && (
                <UnenforcedDenies
                  lead={i18nT('crewWorkerKit.conditional_lead')}
                  text={i18nT('crewWorkerKit.conditional_current')}
                  label={i18nT('crewWorkerKit.conditional_label')}
                  entries={kit.conditional_denies}
                  testId="worker-kit-conditional-current"
                  detail={i18nT('crewWorkerKit.conditional_shapes')}
                />
              )}
            </div>
          )}

          {busy && !preview && (
            <div className="flex items-center gap-2 text-[12px] text-muted">
              <Loader2 size={14} className="lucide-inline animate-spin" />
              {i18nT('crewWorkerKit.loading')}
            </div>
          )}

          {/* A failed preview leaves the picker on the same agent, where
              re-picking it fires no change: Try again and Cancel are the way on. */}
          {template && !preview && !busy && err != null && (
            <div className="flex flex-col gap-1.5">
              {fallbackField && (
                <div className="flex flex-col gap-1" data-testid="worker-kit-without-fallback">
                  <div>
                    <Btn primary onClick={() => void runPreview(template, null, true)} data-testid="worker-kit-add-without-fallback">
                      {i18nT('crewWorkerKit.add_without_write_fallback')}
                    </Btn>
                  </div>
                  <p className="m-0 text-[12px] text-text">{i18nT('crewWorkerKit.without_write_fallback_effect')}</p>
                  <p className="m-0 text-[12px] text-text">{i18nT('crewWorkerKit.write_fallback_edit_file', { field: fallbackField })}</p>
                </div>
              )}
              <div className="flex items-center gap-2">
                <Btn onClick={clear} data-testid="worker-kit-retry-cancel">
                  {i18nT('crewWorkerKit.cancel')}
                </Btn>
                <Btn primary={!fallbackField} onClick={() => void runPreview()} data-testid="worker-kit-retry">
                  {fallbackField ? i18nT('crewWorkerKit.retry_after_editing') : i18nT('crewWorkerKit.retry')}
                </Btn>
              </div>
            </div>
          )}

          {preview && (
            <div className="flex flex-col gap-3 rounded-md border border-border bg-bg-elevated p-3" data-testid="worker-kit-changes">
              <span className="text-[12.5px] font-medium text-text">{heading}</span>
              {preview.changes.length === 0 ? (
                <span className="text-[12px] text-muted">{i18nT('crewWorkerKit.no_changes')}</span>
              ) : (
                groupWorkerKitChanges(preview.changes).map(group => (
                  <section key={group.key} className="flex flex-col gap-1.5" data-testid={`worker-kit-group-${group.key}`}>
                    <PanelSectionHeader label={group.heading} count={group.changes.length} />
                    <ul className="m-0 flex list-none flex-col gap-1 p-0">
                      {group.changes.map(c => (
                        <li key={`${c.section}:${c.id}`} className="flex items-center gap-2 text-[12px]">
                          <ChangeBadge change={c.change} />
                          {c.section === 'prompt' && (
                            <span className="flex min-w-0 flex-col gap-0.5">
                              <span
                                className={`line-clamp-2 whitespace-pre-wrap ${c.change === 'skipped' ? 'text-muted' : 'text-text'}`}
                                title={preview.directions}
                                data-testid="worker-kit-directions"
                              >
                                {preview.directions}
                              </span>
                              {isReplacement(c) && preview.current_directions && (
                                <span
                                  className="line-clamp-2 whitespace-pre-wrap text-[11px] text-muted"
                                  title={preview.current_directions}
                                  data-testid="worker-kit-current-directions"
                                >
                                  {i18nT('crewWorkerKit.current_directions', { directions: preview.current_directions })}
                                </span>
                              )}
                            </span>
                          )}
                          {changeLabel(c) !== null && (
                            <span className="flex min-w-0 flex-col gap-0.5">
                              <span
                                className={`min-w-0 truncate ${c.change === 'skipped' ? 'text-muted' : 'text-text'}`}
                                title={c.id}
                                data-testid="worker-kit-change-name"
                              >
                                {/* A tool whose write fallbackAction the add leaves out says so, not just its name. */}
                                {c.section === 'toolsSettings' && preview.left_out?.includes(`toolsSettings.${c.id}.fallbackAction`)
                                  ? i18nT('crewWorkerKit.change_without_auto_run', { name: changeLabel(c) })
                                  : changeLabel(c)}
                              </span>
                              {/* A tool the agent set under two spellings is written once, under this row's key. */}
                              {c.section === 'toolsSettings' && c.merged_from && c.merged_from.length > 0 && (
                                <span className="min-w-0 truncate text-[11px] text-muted" data-testid="worker-kit-merged-from">
                                  {i18nT('crewWorkerKit.change_merged_from', { spellings: c.merged_from.join(' + ') })}
                                </span>
                              )}
                            </span>
                          )}
                        </li>
                      ))}
                    </ul>
                  </section>
                ))
              )}
              {preview.unenforced_denies && preview.unenforced_denies.length > 0 && (
                <UnenforcedDenies
                  lead={i18nT('crewWorkerKit.unenforced_lead')}
                  text={i18nT('crewWorkerKit.unenforced_preview')}
                  label={i18nT('crewWorkerKit.unenforced_label')}
                  entries={preview.unenforced_denies}
                  testId="worker-kit-unenforced-preview"
                  also={preview.conditional_denies}
                />
              )}
              {!preview.unenforced_denies?.length && preview.conditional_denies && preview.conditional_denies.length > 0 && (
                <UnenforcedDenies
                  lead={i18nT('crewWorkerKit.conditional_lead')}
                  text={i18nT('crewWorkerKit.conditional_preview')}
                  label={i18nT('crewWorkerKit.conditional_label')}
                  entries={preview.conditional_denies}
                  testId="worker-kit-conditional-preview"
                  detail={i18nT('crewWorkerKit.conditional_shapes')}
                />
              )}
              {restart && <PartRestartNote words={restart.words} wide={restart.wide} testId="worker-kit-restart" />}
              {leftOut(preview) && (
                <p className="m-0 text-[12px] text-text" data-testid="worker-kit-left-out">
                  {i18nT('crewWorkerKit.without_write_fallback_effect')}
                </p>
              )}
              <div className="flex items-center gap-2">
                <Btn onClick={clear} disabled={busy} data-testid="worker-kit-cancel">
                  {i18nT('crewWorkerKit.dont_add')}
                </Btn>
                <Btn primary onClick={apply} disabled={busy || (adds.length === 0 && !replaces)} data-testid="worker-kit-apply">
                  {applyLabel}
                </Btn>
              </div>
              <p className="m-0 text-[11px] text-muted" data-testid="worker-kit-approvals-hint">
                {preview.runs_unasked || adds.some(c => c.section === 'allowedTools')
                  ? i18nT('crewWorkerKit.approvals_hint_granted')
                  : i18nT('crewWorkerKit.approvals_hint')}
              </p>
            </div>
          )}
        </>
      )}
    </div>
  )
}
