import { useState, useId, createContext, useContext } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { acpBackendName } from '../../api/acpBackend'
import { useAvailableModelsQuery } from '../../hooks/useAvailableModels'
import { EFFORT_LEVELS, effortLabel, modelSupportsEffort } from '../../lib/effort'
import SimpleSelect from '../../components/SimpleSelect'
import { SchemaRestartBadge } from '../../components/settingRef/RestartRequiredBadge'
import { fetchConfigSchema } from '../../components/settingRef/useConfigSchema'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'
import { SearchRankingSection } from './SearchRankingSection'

// ── Constants matching backend _EDITABLE_CONFIG bounds ──
const EMBED_RATE_MIN = 0
const EMBED_RATE_MAX = 10000
const EMBED_RATE_DEFAULT = 120

// Mirrors EXTRACTION_POOL_SIZE_MIN/MAX + the default on the backend
// (config/section_builders.py clamp and handlers/core.py
// _EDITABLE_CONFIG bounds).
const POOL_SIZE_MIN = 1
const POOL_SIZE_MAX = 10
const POOL_SIZE_DEFAULT = 3

/**
 * Knowledge Library settings tab — ingestion cost & performance controls.
 *
 * Fields: embedding rate limit, extraction harness, extraction model,
 * extraction effort, extraction pool size. The harness select lists what
 * `GET /api/config/schema` offers for `knowledge.extraction_backend`: '' is
 * Default, then only the harnesses the pool can run a pick on now. With a
 * harness picked, the model list is that harness's and 'auto' is its own
 * default, never the chat model; a failed or degraded read of that list says
 * so under the select. The effort select is disabled — with the same
 * `effort_needs_reasoning_model` hint the Chat role rows use — when the model
 * the pool will serve (the extraction model, falling back to the agent
 * default when no harness is picked) is KNOWN and cannot take effort, because
 * the backend then ignores the pick. When the effective model cannot be
 * determined yet (the model on 'auto' with a harness picked or the agent
 * default on 'auto') the select stays enabled and the row hint explains
 * that the runtime-resolved model decides. '' on the effort select is the
 * Default option: the pool then runs High effort —
 * resolved server-side by llm_pool._get_workload_effort.
 * Reads/writes via the same PATCH /api/config/kirocrew endpoint as the
 * Settings page.
 */
export function SettingsTab() {
  const qc = useQueryClient()
  const [saveError, setSaveError] = useState('')

  // ── Server config ──
  const cfgQ = useQuery<{
    agent?: { model?: string }
    knowledge?: {
      auto_add_documents?: boolean
      auto_ingest_artifacts?: boolean
      embed_rate_limit?: number
      extraction_backend?: string
      extraction_model?: string
      extraction_effort?: string
      extraction_pool_size?: number
      keyword_weight?: number
      graph_weight?: number
      semantic_weight?: number
    }
  }>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const cfg = cfgQ.data?.knowledge

  // ── Mutation ──
  const patchMut = useMutation({
    mutationFn: ({ path, value }: { path: string; value: number | string | boolean }) =>
      api.patchConfig(path, value),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }),
    onError: () => {
      setSaveError(i18nT('pages.knowledge.settings.save_failed'))
      // Revert all local inputs to last-known server values
      setLocalEmbedRate(String(cfg?.embed_rate_limit ?? EMBED_RATE_DEFAULT))
      setLocalPoolSize(String(cfg?.extraction_pool_size ?? POOL_SIZE_DEFAULT))
    },
  })
  const disabled = !cfgQ.isSuccess || patchMut.isPending

  // ── Local state for number inputs (commit on blur) ──
  const [localEmbedRate, setLocalEmbedRate] = useState('')
  const [localPoolSize, setLocalPoolSize] = useState('')

  // The served config seeds both rows ONCE, in the render that first has it.
  // Setting state during render is React's shape for state derived from a value
  // that just arrived: the component re-renders before anything commits, so the
  // commit that enables the inputs is the one that shows the stored numbers.
  // Seeding from an effect instead commits one frame where the inputs are
  // enabled and empty, which a user can see and a test can land on.
  const [seeded, setSeeded] = useState(false)
  if (cfgQ.data && !seeded) {
    setSeeded(true)
    setLocalEmbedRate(String(cfg?.embed_rate_limit ?? EMBED_RATE_DEFAULT))
    setLocalPoolSize(String(cfg?.extraction_pool_size ?? POOL_SIZE_DEFAULT))
  }

  // ── Commit helpers ──
  function commitNumber(
    raw: string,
    path: string,
    min: number,
    max: number,
    fallback: number,
    setLocal: (v: string) => void,
  ) {
    const trimmed = raw.trim()
    if (trimmed === '') {
      setLocal(String(fallback))
      return
    }
    const n = Number(trimmed)
    if (!Number.isInteger(n) || n < min || n > max) {
      setLocal(String(fallback))
      return
    }
    patchMut.mutate({ path, value: n })
  }

  // ── Harness dropdown ──
  // The schema names the harnesses the pool can run a pick on now, '' (Default)
  // first. "Now" moves with the chats' harness (KAS is offered only while chats run
  // on it), so this observer refetches on every mount instead of keeping the shared
  // page-load copy. A stored pick it no longer offers stays listed, as a retired
  // model does. A failed read leaves the list at Default plus that pick (or at the
  // last copy that loaded), so the row says the list may be incomplete. Default
  // is always the bare label; the description names the harness "Default" runs
  // whenever the schema says, whatever is picked, and quotes the option so it
  // never reads as the pick.
  const { data: schema, isError: backendListFailed } = useQuery({
    queryKey: ['config-schema'],
    queryFn: fetchConfigSchema,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  const currentBackend = cfg?.extraction_backend ?? ''
  const backendEntry = schema?.get('knowledge.extraction_backend')
  const backendOptions = [...(backendEntry?.enum ?? [''])]
  if (!backendOptions.includes(currentBackend)) backendOptions.push(currentBackend)
  const defaultHarness = backendEntry?.defaultChoice
  const backendDesc = defaultHarness
    ? i18nT('pages.knowledge.settings.backend_desc_named', { harness: acpBackendName({ id: defaultHarness }) })
    : i18nT('pages.knowledge.settings.backend_desc')
  const backendLabels = backendOptions.map(b =>
    b === '' ? i18nT('pages.knowledge.settings.backend_default') : acpBackendName({ id: b }))

  // ── Model dropdown ──
  // A picked harness lists its own models, and its 'auto' is its own default.
  // A failed read of that harness's list comes back DEGRADED with the auto-only
  // fallback rather than as an error, so the notice watches both.
  const modelsQ = useAvailableModelsQuery({ backend: currentBackend || undefined })
  const modelListFailed = modelsQ.isError || modelsQ.isDegraded
  const modelOptions = modelsQ.data.map(m => m.name)
  const currentModel = cfg?.extraction_model || 'auto'
  if (!modelOptions.includes(currentModel)) modelOptions.unshift(currentModel)

  // The pool serves `extraction_model`, or the agent default when it is
  // 'auto' and no harness is picked — same resolution the backend's per-worker
  // gate applies. With a harness picked, 'auto' is that harness's default, which
  // this page cannot name, so the model counts as undetermined. When the
  // effective model is still undetermined (both selectors on 'auto') the
  // select stays enabled: disabling it would suggest effort never applies,
  // when in fact the runtime-resolved model decides. When the model IS known
  // and cannot take effort the backend ignores the pick, so the select
  // disables and the row hint says why instead of silently doing nothing.
  const resolvedModel = currentModel !== 'auto'
    ? currentModel
    : currentBackend ? undefined : cfgQ.data?.agent?.model
  const modelKnown = !!resolvedModel && resolvedModel !== 'auto'
  const effortSupported = modelSupportsEffort(resolvedModel)
  const effortRowHint = !modelKnown
    ? i18nT('pages.knowledge.settings.effort_model_unknown_hint')
    : effortSupported
      ? i18nT('pages.knowledge.settings.effort_hint')
      : i18nT('pages.settings.chatPanel.effort_needs_reasoning_model')
  const effortDisabled = disabled || (modelKnown && !effortSupported)

  // ── Effort dropdowns ──
  // Same workload-effort vocabulary as the Settings ▸ Chat role-effort rows;
  // '' is the Default option (the pool runs High effort), labelled
  // 'Default' (effortLabel). Index-paired labels: SimpleSelect matches by position.
  // Strings, not the EFFORT_LEVELS literal union: cfg values come from a JSON
  // payload and may hold anything.
  const effortOptions: string[] = [...EFFORT_LEVELS]
  const effortChoiceLabels = (): string[] => effortOptions.map(effortLabel)

  return (
    <div className="max-w-xl space-y-1 animate-rise">
      <ErrorNotice message={saveError} onDismiss={() => setSaveError('')} className="mb-4" />
      {cfgQ.isError && (
        <div className="mb-4 text-[13px] text-danger flex items-center gap-2">
          {i18nT('pages.knowledge.settings.load_failed')}
          <button className="underline cursor-pointer bg-transparent border-none text-danger" onClick={() => cfgQ.refetch()}>
            {i18nT('pages.knowledge.settings.retry')}
          </button>
        </div>
      )}

      <h3 className="text-[15px] font-semibold text-text mb-3">
        {i18nT('pages.knowledge.settings.title')}
      </h3>
      <p className="text-[12px] text-muted mb-4">
        {i18nT('pages.knowledge.settings.description')}
      </p>

      {/* Auto-ingest toggles */}
      <SettingRow
        label={i18nT('pages.knowledge.settings.auto_add_label')}
        description={i18nT('pages.knowledge.settings.auto_add_desc')}
      >
        <Toggle checked={cfg?.auto_add_documents ?? false} onChange={v => patchMut.mutate({ path: 'knowledge.auto_add_documents', value: v })} disabled={disabled} />
      </SettingRow>

      <SettingRow
        label={i18nT('pages.knowledge.settings.auto_artifacts_label')}
        description={i18nT('pages.knowledge.settings.auto_artifacts_desc')}
      >
        <Toggle checked={cfg?.auto_ingest_artifacts ?? false} onChange={v => patchMut.mutate({ path: 'knowledge.auto_ingest_artifacts', value: v })} disabled={disabled} />
      </SettingRow>

      {/* Embedding rate limit */}
      <SettingRow
        label={i18nT('pages.knowledge.settings.embed_rate_label')}
        description={i18nT('pages.knowledge.settings.embed_rate_desc')}
      >
        <div className="flex items-center gap-1.5">
          <NumberInput
            value={localEmbedRate}
            onChange={setLocalEmbedRate}
            onBlur={() => commitNumber(
              localEmbedRate, 'knowledge.embed_rate_limit',
              EMBED_RATE_MIN, EMBED_RATE_MAX,
              cfg?.embed_rate_limit ?? EMBED_RATE_DEFAULT,
              setLocalEmbedRate,
            )}
            min={EMBED_RATE_MIN}
            max={EMBED_RATE_MAX}
            step={10}
            disabled={disabled}
          />
          <span className="text-[11px] text-muted">/min</span>
        </div>
      </SettingRow>

      {/* Extraction harness */}
      <SettingRow
        label={i18nT('pages.knowledge.settings.backend_label')}
        description={backendDesc}
      >
        <div className="flex flex-col items-end gap-1">
          <SimpleSelect
            options={backendOptions}
            optionLabels={backendLabels}
            value={currentBackend}
            onChange={v => patchMut.mutate({ path: 'knowledge.extraction_backend', value: v })}
            aria-label={i18nT('pages.knowledge.settings.backend_label')}
            triggerFallback={backendLabels[backendOptions.indexOf(currentBackend)]}
            disabled={disabled}
            contentClassName="min-w-max"
          />
          {/* No hand-off: this panel holds the unsaved embedding-rate and
              pool-size drafts (`localEmbedRate`, `localPoolSize`), which the
              hand-off's navigation would destroy. */}
          {backendListFailed && (
            <ErrorNotice
              variant="inline"
              impact="partial"
              message={i18nT('pages.knowledge.settings.backend_list_failed')}
              testId="knowledge-backend-list-error"
              className="max-w-[16rem]"
            />
          )}
        </div>
      </SettingRow>

      {/* Extraction model */}
      <SettingRow
        label={i18nT('pages.knowledge.settings.model_label')}
        description={currentBackend
          ? i18nT('pages.knowledge.settings.model_desc_picked', { harness: acpBackendName({ id: currentBackend }) })
          : i18nT('pages.knowledge.settings.model_desc')}
      >
        <div className="flex flex-col items-end gap-1">
          <SimpleSelect
            options={modelOptions}
            optionLabels={modelOptions.map(m => m !== 'auto'
              ? m
              : currentBackend
                ? i18nT('pages.knowledge.settings.model_auto_picked', { harness: acpBackendName({ id: currentBackend }) })
                : i18nT('pages.knowledge.settings.model_auto'))}
            value={currentModel}
            onChange={v => patchMut.mutate({
              path: 'knowledge.extraction_model',
              value: v === 'auto' ? '' : v,
            })}
            aria-label={i18nT('pages.knowledge.settings.model_label')}
            disabled={disabled}
            contentClassName="min-w-max"
          />
          {/* No hand-off: the unsaved `localEmbedRate`/`localPoolSize` drafts
              would be lost to the hand-off's navigation. */}
          {modelListFailed && (
            <ErrorNotice
              variant="inline"
              impact="partial"
              message={i18nT('pages.chatSidebar.model_list_failed')}
              testId="knowledge-model-list-error"
              className="max-w-[16rem]"
            />
          )}
        </div>
      </SettingRow>

      {/* Extraction effort */}
      <SettingRow
        label={i18nT('pages.knowledge.settings.extraction_effort_label')}
        description={effortRowHint}
      >
        {/* Same restart badge as the pool-size row: the pools read the config
            once at startup, so a new effort value applies to workers spawned
            after a restart, not to the live ones. The pill sits under the
            control so its label does not squeeze the row's text column on a
            narrow window. */}
        <div className="flex flex-col items-end gap-1">
          <SimpleSelect
            options={effortOptions}
            optionLabels={effortChoiceLabels()}
            value={cfg?.extraction_effort ?? ''}
            onChange={v => patchMut.mutate({ path: 'knowledge.extraction_effort', value: v })}
            aria-label={i18nT('pages.knowledge.settings.extraction_effort_label')}
            triggerFallback={effortChoiceLabels()[effortOptions.indexOf(cfg?.extraction_effort ?? '')]}
            disabled={effortDisabled}
          />
          <SchemaRestartBadge configKey="knowledge.extraction_effort" />
        </div>
      </SettingRow>

      {/* Extraction pool size */}
      <SettingRow
        label={i18nT('pages.knowledge.settings.pool_size_label')}
        description={i18nT('pages.knowledge.settings.pool_size_desc')}
      >
        <div className="flex flex-col items-end gap-1">
          <NumberInput
            value={localPoolSize}
            onChange={setLocalPoolSize}
            onBlur={() => commitNumber(
              localPoolSize, 'knowledge.extraction_pool_size',
              POOL_SIZE_MIN, POOL_SIZE_MAX,
              cfg?.extraction_pool_size ?? POOL_SIZE_DEFAULT,
              setLocalPoolSize,
            )}
            min={POOL_SIZE_MIN}
            max={POOL_SIZE_MAX}
            step={1}
            disabled={disabled}
          />
          <SchemaRestartBadge configKey="knowledge.extraction_pool_size" />
        </div>
      </SettingRow>

      <SearchRankingSection
        savedKeyword={cfg?.keyword_weight}
        savedSemantic={cfg?.semantic_weight}
        savedGraph={cfg?.graph_weight}
        configReady={cfgQ.isSuccess}
      />
    </div>
  )
}

// ── Sub-components ──

/**
 * Id of the enclosing row's visible label text, so the control on the other
 * side of the row can name itself with `aria-labelledby` instead of repeating
 * the label as an `aria-label` — one string, and it cannot drift from what the
 * user reads.
 *
 * Carried by context rather than by prop because several rows wrap their
 * control in a layout `<div>` (the unit suffix, the restart badge), so the row
 * cannot hand the id to the control directly.
 */
const RowLabelIdContext = createContext<string | undefined>(undefined)

function SettingRow({ label, description, children }: {
  label: string
  description: string
  children: React.ReactNode
}) {
  const labelId = useId()
  return (
    <div className="flex items-start justify-between py-3 border-b border-border last:border-b-0 gap-4">
      <div className="flex-1 min-w-0">
        <div id={labelId} className="text-[13px] font-medium text-text">{label}</div>
        <div className="text-[11px] text-muted mt-0.5 leading-relaxed">{description}</div>
      </div>
      <div className="shrink-0">
        <RowLabelIdContext.Provider value={labelId}>{children}</RowLabelIdContext.Provider>
      </div>
    </div>
  )
}

function NumberInput({ value, onChange, onBlur, min, max, step, disabled }: {
  value: string
  onChange: (v: string) => void
  onBlur: () => void
  min: number
  max: number
  step: number
  disabled: boolean
}) {
  const labelId = useContext(RowLabelIdContext)
  return (
    <input
      type="number"
      aria-labelledby={labelId}
      className="w-[80px] px-2 py-1 text-[12px] text-right border border-border rounded-md bg-bg text-text"
      value={value}
      onChange={e => onChange(e.target.value)}
      onBlur={onBlur}
      min={min}
      max={max}
      step={step}
      disabled={disabled}
    />
  )
}

function Toggle({ checked, onChange, disabled }: {
  checked: boolean
  onChange: (v: boolean) => void
  disabled: boolean
}) {
  const labelId = useContext(RowLabelIdContext)
  return (
    <button
      role="switch"
      aria-checked={checked}
      aria-labelledby={labelId}
      onClick={() => !disabled && onChange(!checked)}
      disabled={disabled}
      className={`relative w-[36px] h-[20px] rounded-full transition-colors cursor-pointer border-none ${checked ? 'bg-accent' : 'bg-border'} ${disabled ? 'opacity-50 cursor-not-allowed' : ''}`}
    >
      <span className={`absolute top-[2px] w-[16px] h-[16px] rounded-full bg-card transition-transform ${checked ? 'left-[18px]' : 'left-[2px]'}`} />
    </button>
  )
}
