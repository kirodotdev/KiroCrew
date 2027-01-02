/**
 * The pieces a KAS launch is built from: the project directory field and the
 * per-recipe input form with its Launch button.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, FolderOpen, Loader2, Play } from 'lucide-react'

import { KAS_EFFORT_LEVELS, type KasRecipe } from '../../../api/client'
import { Btn, Input } from '../../../components/ui'
import SimpleSelect from '../../../components/SimpleSelect'
import { useAvailableModels } from '../../../hooks/useAvailableModels'
import ErrorNotice from '../../../components/ErrorNotice'
import ProjectPicker from '../../../components/ProjectPicker'
import { i18nT } from '../../../i18n/t'
import { cleanInputs, useKasLaunch } from './launchKasWorkflow'
import { effortLabel, humanizeInputName } from './kasModel'
import { useOpenChat } from '../../../hooks/useOpenChat'
import { useImeGuard } from '../../../hooks/useImeGuard'
import { useAppStore } from '../../../store'
import { captureForkOrigin, forkMayOpen, type ForkOrigin } from '../../../store/chatSlice'
import { useDiscardGuard } from './useDiscardGuard'
import { KAS_QUERY_PREFIX } from './useKasWorkflows'
import type { LaunchFormHold } from './useRecipePick'

/**
 * The project directory a recipe list and a launch are scoped to. The same
 * free-text field the Task Runner uses for its workspace, plus Browse, which
 * opens the dashboard's shared project picker.
 *
 * Typing edits a draft; the directory is COMMITTED (and the recipe list
 * re-read) on blur, Enter, or a pick, so a half-typed path never reaches the
 * backend as a project.
 */
export function KasProjectDirInput({
  id,
  value,
  onChange,
  onCommit,
  placeholder,
}: {
  id: string
  value: string
  onChange: (value: string) => void
  onCommit: (value: string) => void
  placeholder?: string
}) {
  const browseRef = useRef<HTMLButtonElement>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const ime = useImeGuard()
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label htmlFor={id} className="text-[13px] text-muted font-medium">
        {i18nT('apps.workflows.kas.project')}
      </label>
      <Input
        id={id}
        type="text"
        value={value}
        onChange={e => onChange(e.target.value)}
        {...ime.bindComposition({ onBlur: () => onCommit(value.trim()) })}
        onKeyDown={e => {
          if (e.key === 'Enter' && ime.claimEnter(e)) onCommit(value.trim())
        }}
        placeholder={placeholder || i18nT('apps.workflows.kas.project_placeholder')}
        className="min-w-[200px] flex-1 px-2.5 py-1.5 text-[13px] font-mono"
      />
      <Btn ref={browseRef} onClick={() => setPickerOpen(true)}>
        <FolderOpen className="lucide-inline" /> {i18nT('apps.workflows.kas.browse')}
      </Btn>
      {pickerOpen ? (
        <ProjectPicker
          open
          onOpenChange={open => { if (!open) setPickerOpen(false) }}
          anchorRef={browseRef}
          startPath={value}
          onSelect={path => {
            onChange(path)
            onCommit(path)
            setPickerOpen(false)
          }}
        />
      ) : null}
    </div>
  )
}

/** What the launch form holds. */
interface LaunchDraft {
  inputs: Record<string, string>
  options: LaunchOptions
}

const EMPTY_DRAFT: LaunchDraft = { inputs: {}, options: { name: '', model: '', effort: '' } }

/** The text typed for one input. The recipe names its inputs, so one may be called
 *  `constructor`: only the form's own keys count, never what an object inherits. */
const typedInput = (inputs: Record<string, string>, name: string) => (Object.hasOwn(inputs, name) ? inputs[name] : '')

/** Whether two drafts would launch the same thing. */
const sameDraft = (a: LaunchDraft, b: LaunchDraft) => {
  // By name: the recipe's file may list its inputs in another order now.
  const said = (d: LaunchDraft) => JSON.stringify([Object.entries(cleanInputs(d.inputs) ?? {}).sort(), d.options])
  return said(a) === said(b)
}

/**
 * Collect a recipe's inputs and launch it: the form creates a chat in the
 * "Workflows" folder, starts the run there and opens that chat, where the run's
 * card and its Started row show. The chat opens only while the person is still
 * where they launched, by the rule a create or a fork follows (`forkMayOpen`);
 * one who left the form, opened another chat or typed on in the form meanwhile
 * stays there, and the new chat is listed in its folder. A refused launch keeps
 * the form and its inputs. Whatever takes the form off the screen is asked about
 * first while it holds text no run has taken.
 */
export function KasLaunchForm({
  recipe,
  project,
  idPrefix,
  gone = false,
  hold,
}: {
  recipe: KasRecipe
  project: string
  idPrefix: string
  /** The recipe is no longer in the list: its text stays here and Run is off. */
  gone?: boolean
  /** Given by a surface that can put another recipe in this one's place. */
  hold?: LaunchFormHold
}) {
  const launch = useKasLaunch()
  const openChat = useOpenChat()
  const store = useAppStore()
  const [typedDraft, setDraft] = useState(EMPTY_DRAFT)
  // Only what the form shows is launched or asked about: an input the recipe
  // dropped since it was typed has no field left to clear it in.
  const draft = useMemo<LaunchDraft>(
    () => ({
      ...typedDraft,
      inputs: Object.fromEntries(recipe.inputs.map(i => [i.name, typedInput(typedDraft.inputs, i.name)])),
    }),
    [typedDraft, recipe.inputs],
  )
  const { inputs, options } = draft
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (sent: LaunchDraft) => launch({ recipe, project, inputs: sent.inputs, ...sent.options }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: KAS_QUERY_PREFIX })
    },
  })
  const pending = mutation.isPending
  const error = mutation.error ? (mutation.error instanceof Error ? mutation.error.message : String(mutation.error)) : null
  // Every declared input is required: a run must not start missing one,
  // and a blank would otherwise be dropped and the run fail after its chat was
  // already created. Launch stays blocked until each declared input is filled.
  const missingInputs = recipe.inputs.filter(input => !typedInput(inputs, input.name).trim())
  const launchable = recipe.launchable && !gone
  const blocked = !!recipe.validationError || !project.trim() || missingInputs.length > 0 || !launchable
  // Where the person was at the last launch, until that launch has settled.
  const launchedFrom = useRef<ForkOrigin | null>(null)
  const submit = () => {
    launchedFrom.current = captureForkOrigin(store.getState())
    hold?.onLaunch()
    mutation.mutate(draft)
  }

  // A launch that is out can still be refused, so its text counts until a run has it.
  const unsaved = !sameDraft(draft, EMPTY_DRAFT) && !(mutation.isSuccess && sameDraft(draft, mutation.variables))
  const { ask, confirmDialog } = useDiscardGuard(unsaved, () => setDraft(EMPTY_DRAFT))
  const { ask: heldAsk, onUnsaved } = hold ?? {}
  useEffect(() => {
    if (!heldAsk) return
    heldAsk.current = ask
    return () => { heldAsk.current = null }
  })
  useEffect(() => { onUnsaved?.(unsaved) }, [unsaved, onUnsaved])
  // After the guards above: they then know the launched text is a run's.
  const startedIn = mutation.data?.slot
  useEffect(() => {
    const origin = launchedFrom.current
    if (!startedIn || !origin) return
    launchedFrom.current = null
    if (!unsaved && forkMayOpen(store.getState(), origin)) openChat(startedIn)
  }, [startedIn, unsaved, store, openChat])

  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={e => {
        e.preventDefault()
        if (!blocked && !pending) submit()
      }}
      data-testid="kas-launch-form"
    >
      {recipe.inputs.map(input => {
        const fieldId = `${idPrefix}-input-${input.name}`
        const typed = typedInput(inputs, input.name)
        const missing = !typed.trim()
        return (
          <label key={input.name} htmlFor={fieldId} className="block text-[12px] text-muted">
            <span className="block mb-1">
              <span className="text-text">{humanizeInputName(input.name)}</span>{' '}
              <span className="ml-1 font-mono text-[11px] text-muted" data-testid={`kas-input-hint-${input.name}`}>
                {input.name} · {input.type}
              </span>
              {missing ? (
                <span className="ml-1.5 text-[11px] text-warn" data-testid={`kas-input-required-${input.name}`}>
                  {i18nT('apps.workflows.kas.input_required')}
                </span>
              ) : null}
            </span>
            <Input
              id={fieldId}
              className="w-full"
              required
              aria-required="true"
              aria-invalid={missing || undefined}
              value={typed}
              onChange={e => setDraft(cur => ({ ...cur, inputs: { ...cur.inputs, [input.name]: e.target.value } }))}
            />
          </label>
        )
      })}
      <KasLaunchOptions idPrefix={idPrefix} recipeName={recipe.name} value={options} onChange={next => setDraft(cur => ({ ...cur, options: next }))} disabled={pending} />
      <div className="flex flex-wrap items-center gap-2">
        <Btn primary type="submit" disabled={blocked || pending}>
          {pending ? <Loader2 className="lucide-inline animate-spin" /> : <Play className="lucide-inline" />}
          {i18nT('apps.workflows.kas.launch')}
        </Btn>
        {!project.trim() ? (
          <span className="text-[12px] text-muted">{i18nT('apps.workflows.kas.project_required')}</span>
        ) : !launchable ? (
          <span className="text-[12px] text-muted" data-testid="kas-not-launchable">
            {i18nT('apps.workflows.kas.not_launchable')}
          </span>
        ) : missingInputs.length > 0 ? (
          <span className="text-[12px] text-muted" data-testid="kas-inputs-required-hint">
            {i18nT('apps.workflows.kas.inputs_required')}
          </span>
        ) : null}
      </div>
      {/* No hand-off: the input fields above are an unsaved draft. */}
      <ErrorNotice title={i18nT('apps.workflows.workflowsPage.couldn_t_start_the_run')} message={error} variant="inline" />
      {confirmDialog}
    </form>
  )
}

interface LaunchOptions {
  name: string
  model: string
  effort: string
}

/**
 * The launch options, folded under "Options": the run's display name, and the
 * model and effort its steps run on. Blank sends nothing, so each step keeps
 * its own. The model list is only read once the options are opened.
 */
function KasLaunchOptions({
  idPrefix,
  recipeName,
  value,
  onChange,
  disabled,
}: {
  idPrefix: string
  recipeName: string
  value: LaunchOptions
  onChange: (value: LaunchOptions) => void
  disabled: boolean
}) {
  const [open, setOpen] = useState(false)
  const models = useAvailableModels({ enabled: open }).map(m => m.name)
  const modelOptions = ['', ...models.filter(m => m && m !== 'auto')]
  const effortOptions: string[] = ['', ...KAS_EFFORT_LEVELS]
  const stepDefault = i18nT('apps.workflows.kas.launch_step_default')
  const effortName = (e: string) => (e ? effortLabel(e) : stepDefault)
  const nameId = `${idPrefix}-opt-name`
  const modelId = `${idPrefix}-opt-model`
  const effortId = `${idPrefix}-opt-effort`
  return (
    <div className="flex flex-col gap-2" data-testid="kas-launch-options">
      <Btn
        type="button"
        className="self-start gap-1 p-0 border-0 rounded bg-transparent hover:bg-transparent text-[12px] text-muted hover:text-text-strong transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
        data-testid="kas-launch-options-toggle"
      >
        {open ? <ChevronDown size={12} aria-hidden="true" /> : <ChevronRight size={12} aria-hidden="true" />}
        {i18nT('apps.workflows.kas.launch_options')}
      </Btn>
      {open ? (
        <div className="grid gap-2 sm:grid-cols-3">
          <label htmlFor={nameId} className="block text-[12px] text-muted">
            <span className="block mb-1">{i18nT('apps.workflows.kas.launch_name')}</span>
            <Input
              id={nameId}
              className="w-full"
              value={value.name}
              placeholder={recipeName}
              disabled={disabled}
              onChange={e => onChange({ ...value, name: e.target.value })}
            />
          </label>
          <div className="text-[12px] text-muted">
            <label htmlFor={modelId} className="block mb-1">
              {i18nT('apps.workflows.kas.launch_model')}
            </label>
            <SimpleSelect
              id={modelId}
              options={modelOptions}
              optionLabels={modelOptions.map(m => m || stepDefault)}
              value={value.model}
              onChange={v => onChange({ ...value, model: v })}
              disabled={disabled}
              aria-label={i18nT('apps.workflows.kas.launch_model')}
              triggerFallback={value.model || stepDefault}
            />
          </div>
          <div className="text-[12px] text-muted">
            <label htmlFor={effortId} className="block mb-1">
              {i18nT('apps.workflows.kas.launch_effort')}
            </label>
            <SimpleSelect
              id={effortId}
              options={effortOptions}
              optionLabels={effortOptions.map(effortName)}
              value={value.effort}
              onChange={v => onChange({ ...value, effort: v })}
              disabled={disabled}
              aria-label={i18nT('apps.workflows.kas.launch_effort')}
              triggerFallback={effortName(value.effort)}
            />
          </div>
        </div>
      ) : null}
    </div>
  )
}
