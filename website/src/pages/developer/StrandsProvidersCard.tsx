import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { MoreHorizontal, Pencil, Plug, Trash2 } from 'lucide-react'

import { api } from '../../api/client'
import type { StrandsProviderTestResult } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { SecretField } from '../../components/SecretField'
import { SettingsInput, SettingsSelect } from '../../components/settings'
import { Btn } from '../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import { i18nT } from '../../i18n/t'
import { referencedVaultName, SECRET_REF_PREFIX } from './agentEnvMap'
import {
  CUSTOM_PRESET_ID,
  findStrandsPreset,
  STRANDS_PRESETS,
  strandsPresetUnverified,
  type StrandsPreset,
} from './strandsPresets'
import {
  readStrandsProviderEntries,
  STRANDS_PROVIDERS_KEY,
  STRANDS_WIRES,
  strandsEntryIdProblem,
  strandsEntryVaultName,
  wireNeedsRegion,
  wireTakesBaseUrl,
  type StrandsProviderEntry,
  type StrandsWire,
} from './strandsProviders'
import { CONFIG_QUERY_KEY, failureNotice, SECRETS_QUERY_KEY } from './VaultEnvField'

/** The chat model picker's list (`providers/adapters/acp.ts`). */
const MODELS_QUERY_KEY = ['available-models']
/** Settings > Secrets' usage scan; under SECRETS_QUERY_KEY, so a vault write refreshes it. */
const USAGE_QUERY_KEY = ['secrets', 'usage']

/** Masked stand-in for a stored key; the vault never hands one back. */
const SECRET_PREVIEW = '••••••••'

type Serial = <T>(write: () => Promise<T>) => Promise<T>

/** The wire's display name. One literal key per wire, for the catalog extractor. */
export function strandsWireName(wire: StrandsWire): string {
  switch (wire) {
    case 'openai-responses': return i18nT('pages.developer.strandsProviders.wire_openai_responses')
    case 'openai-chat': return i18nT('pages.developer.strandsProviders.wire_openai_chat')
    case 'anthropic': return i18nT('pages.developer.strandsProviders.wire_anthropic')
    case 'bedrock': return i18nT('pages.developer.strandsProviders.wire_bedrock')
    case 'bedrock-mantle': return i18nT('pages.developer.strandsProviders.wire_bedrock_mantle')
    case 'google': return i18nT('pages.developer.strandsProviders.wire_google')
  }
}

function presetName(preset: StrandsPreset): string {
  return preset.id === CUSTOM_PRESET_ID ? i18nT('pages.developer.strandsProviders.preset_custom') : preset.name
}

/** The remedy for a failed Test connection, by the gateway's reason code. */
export function strandsTestRemedy(result: StrandsProviderTestResult, wire: StrandsWire): string {
  switch (result.code) {
    case 'unknown_entry': return i18nT('pages.developer.strandsProviders.code_unknown_entry')
    case 'no_key': return i18nT('pages.developer.strandsProviders.code_no_key')
    case 'url_refused': return i18nT('pages.developer.strandsProviders.code_url_refused')
    case 'redirect': return i18nT('pages.developer.strandsProviders.code_redirect')
    case 'auth': return i18nT('pages.developer.strandsProviders.code_auth')
    case 'model_not_found': return i18nT('pages.developer.strandsProviders.code_model_not_found')
    case 'field_rejected':
      // Switching to Chat Completions is no remedy for an entry already on it.
      return wire === 'openai-chat'
        ? i18nT('pages.developer.strandsProviders.code_field_rejected_chat', { field: result.field ?? '' })
        : i18nT('pages.developer.strandsProviders.code_field_rejected', { field: result.field ?? '' })
    case 'no_tool_call': return i18nT('pages.developer.strandsProviders.code_no_tool_call')
    case 'timeout': return i18nT('pages.developer.strandsProviders.code_timeout')
    case 'unreachable': return i18nT('pages.developer.strandsProviders.code_unreachable')
    default:
      return i18nT('pages.developer.strandsProviders.code_vendor_error', { status: String(result.status ?? '') })
  }
}

function idProblemText(problem: ReturnType<typeof strandsEntryIdProblem>, id: string): string {
  switch (problem) {
    case 'format': return i18nT('pages.developer.strandsProviders.id_format')
    case 'builtin': return i18nT('pages.developer.strandsProviders.id_builtin', { id })
    case 'taken': return i18nT('pages.developer.strandsProviders.id_taken')
    default: return ''
  }
}

/** The host a base URL sends to, for the row; the URL itself if it does not parse. */
function hostOf(url: string): string {
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

/** When the preset was last checked, or that it is stale. Nothing for Custom. */
function PresetCheck({ preset }: { preset: StrandsPreset }) {
  if (!preset.lastVerified) return null
  const stale = strandsPresetUnverified(preset)
  return (
    <p
      className={`m-0 text-[12px] leading-relaxed ${stale ? 'text-warn' : 'text-muted'}`}
      data-testid="strands-preset-check"
    >
      {stale
        ? i18nT('pages.developer.strandsProviders.unverified')
        : i18nT('pages.developer.strandsProviders.verified', {
            date: preset.lastVerified.date,
            version: preset.lastVerified.strandsVersion,
          })}
    </p>
  )
}

/**
 * Add or edit one entry. The key goes to the vault FIRST, under the entry's fixed
 * name, and the entry second, so the config never names a vault entry that does
 * not exist. A failed entry write leaves the key in the vault, where Settings >
 * Secrets lists it and the next Save overwrites it.
 */
function EntryEditor({
  entry,
  taken,
  vaultNames,
  serial,
  onDone,
}: {
  /** Null to add a new entry. */
  entry: StrandsProviderEntry | null
  /** The ids already in the list, this entry's own excluded. */
  taken: readonly string[]
  vaultNames: readonly string[]
  serial: Serial
  onDone: () => void
}) {
  const qc = useQueryClient()
  const [presetId, setPresetId] = useState(entry?.preset || CUSTOM_PRESET_ID)
  const [id, setId] = useState(entry?.id ?? '')
  const [wire, setWire] = useState<StrandsWire>(entry?.wire ?? 'openai-chat')
  const [baseUrl, setBaseUrl] = useState(entry?.base_url ?? '')
  const [region, setRegion] = useState(entry?.region ?? '')
  const [models, setModels] = useState((entry?.models ?? []).join('\n'))
  const [keyDraft, setKeyDraft] = useState('')
  const [keyEditing, setKeyEditing] = useState(false)
  // Remove on the key field unmaps the key from this entry; the vault entry stays.
  const [keyCleared, setKeyCleared] = useState(false)
  const preset = findStrandsPreset(presetId)
  const trimmedId = id.trim()
  const idProblem = entry ? null : trimmedId ? strandsEntryIdProblem(trimmedId, taken) : null
  const savedKeyName = referencedVaultName(entry?.key)
  const keySaved = savedKeyName !== null && vaultNames.includes(savedKeyName)

  const pickPreset = (next: string) => {
    const p = findStrandsPreset(next)
    setPresetId(p.id)
    if (p.id === CUSTOM_PRESET_ID) return
    setWire(p.wire)
    setBaseUrl(p.baseUrls[0] ?? '')
    setModels(p.models.join('\n'))
    // A fresh entry is named after its preset unless the user named it already.
    if (!entry && !trimmedId && !strandsEntryIdProblem(p.id, taken)) setId(p.id)
  }

  const saveMut = useMutation({
    mutationFn: () => serial(async () => {
      const typed = keyDraft.trim()
      // A name the vault does not hold, read at write time: the save never
      // overwrites a key this entry or another setting still reads.
      const name = typed
        ? strandsEntryVaultName(trimmedId, (await api.secretsList()).names ?? [])
        : ''
      if (typed) await api.secretsSave(name, typed)
      const key = typed ? `${SECRET_REF_PREFIX}${name}` : keyCleared ? '' : (entry?.key ?? '')
      const next: StrandsProviderEntry = {
        id: trimmedId,
        // The stored id, not the catalog's reading of it: a preset this build does
        // not list (its flags live in the gateway) survives an unrelated edit.
        preset: presetId,
        wire,
        base_url: wireTakesBaseUrl(wire) ? baseUrl.trim() : '',
        key,
        models: models.split('\n').map(m => m.trim()).filter(Boolean),
        region: wireNeedsRegion(wire) ? region.trim() : '',
      }
      // Keyed by id, as `agent.strands_env` is keyed by name: the gateway merges it
      // into the saved list under its config lock, so two saves cannot drop each other.
      await api.patchConfig(STRANDS_PROVIDERS_KEY, { [trimmedId]: next })
    }),
    onSuccess: onDone,
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: CONFIG_QUERY_KEY }),
      qc.invalidateQueries({ queryKey: SECRETS_QUERY_KEY }),
      // The chat model picker lists `<entry>/<model>`: a saved entry changes it.
      qc.resetQueries({ queryKey: MODELS_QUERY_KEY }),
    ]),
  })
  const busy = saveMut.isPending
  const canSave = !busy && !!trimmedId && !idProblem

  return (
    <div className="rounded border border-border p-2" data-testid="strands-provider-editor">
      <SettingsSelect
        label={i18nT('pages.developer.strandsProviders.preset_label')}
        value={preset.id}
        options={STRANDS_PRESETS.map(p => p.id)}
        optionLabels={STRANDS_PRESETS.map(presetName)}
        onChange={pickPreset}
        disabled={busy}
      />
      <PresetCheck preset={preset} />
      <SettingsInput
        label={i18nT('pages.developer.strandsProviders.id_label')}
        description={i18nT('pages.developer.strandsProviders.id_desc')}
        value={id}
        onChange={setId}
        disabled={busy || entry !== null}
        invalidMessageId={idProblem ? 'strands-provider-id-problem' : undefined}
        after={idProblem ? (
          <p id="strands-provider-id-problem" className="m-0 text-[12px] text-warn">
            {idProblemText(idProblem, trimmedId)}
          </p>
        ) : undefined}
      />
      <SettingsSelect
        label={i18nT('pages.developer.strandsProviders.wire_label')}
        hint={i18nT('pages.developer.strandsProviders.wire_hint')}
        value={wire}
        options={[...STRANDS_WIRES]}
        optionLabels={STRANDS_WIRES.map(strandsWireName)}
        onChange={v => setWire(v as StrandsWire)}
        disabled={busy}
      />
      {wireTakesBaseUrl(wire) && (
        <SettingsInput
          label={i18nT('pages.developer.strandsProviders.base_url_label')}
          description={i18nT('pages.developer.strandsProviders.base_url_desc')}
          value={baseUrl}
          onChange={setBaseUrl}
          disabled={busy}
          after={preset.baseUrls.length > 1 ? (
            <div className="flex flex-wrap gap-2">
              {preset.baseUrls.filter(u => u !== baseUrl.trim()).map(u => (
                <Btn key={u} disabled={busy} onClick={() => setBaseUrl(u)}>
                  {i18nT('pages.developer.strandsProviders.base_url_use', { url: u })}
                </Btn>
              ))}
            </div>
          ) : undefined}
        />
      )}
      {wireNeedsRegion(wire) && (
        <SettingsInput
          label={i18nT('pages.developer.strandsProviders.region_label')}
          placeholder={i18nT('pages.developer.strandsProviders.region_placeholder')}
          value={region}
          onChange={setRegion}
          disabled={busy}
        />
      )}
      <SecretField
        label={i18nT('pages.developer.strandsProviders.key_label')}
        hint={i18nT('pages.developer.strandsProviders.key_hint')}
        isSet={keySaved}
        preview={SECRET_PREVIEW}
        replaceLabel={i18nT('pages.developer.strandsSetup.replace')}
        value={keyDraft}
        onChange={setKeyDraft}
        editing={keyEditing}
        onEditingChange={setKeyEditing}
        cleared={keyCleared}
        onClearedChange={setKeyCleared}
        // Read-only while the save runs: it already took the key typed before it.
        readOnly={busy}
      />
      <SettingsInput
        label={i18nT('pages.developer.strandsProviders.models_label')}
        description={i18nT('pages.developer.strandsProviders.models_desc')}
        value={models}
        onChange={setModels}
        multiline
        disabled={busy}
      />
      <div className="flex items-center gap-2">
        {/* `aria-disabled` plus the guard while saving, so the pressed Save keeps focus. */}
        <Btn
          disabled={!trimmedId || !!idProblem}
          aria-disabled={busy || undefined}
          className="aria-disabled:opacity-30 aria-disabled:cursor-default"
          onClick={() => { if (canSave) saveMut.mutate() }}
        >
          {i18nT('pages.developer.strandsSetup.save')}
        </Btn>
        <Btn disabled={busy} onClick={onDone}>{i18nT('pages.developer.strandsSetup.cancel')}</Btn>
      </div>
      {/* No hand-off: the form holds an unsaved draft, maybe a typed key. */}
      {saveMut.isError && (
        <ErrorNotice
          {...failureNotice(saveMut.error, i18nT('pages.developer.strandsProviders.save_failed'))}
          variant="inline"
          onDismiss={() => saveMut.reset()}
        />
      )}
    </div>
  )
}

/** One saved entry: what it is, Test connection, Edit and Remove. */
function EntryRow({
  entry,
  serial,
  onEdit,
  onRemoved,
  locked,
}: {
  entry: StrandsProviderEntry
  serial: Serial
  onEdit: () => void
  /** Called with the entry's vault name once it is out of the list. */
  onRemoved: (vaultName: string | null) => void
  /** Another entry is being edited. */
  locked: boolean
}) {
  const qc = useQueryClient()
  const [confirm, setConfirm] = useState(false)
  const testMut = useMutation({ mutationFn: () => api.strandsProviderTest(entry.id) })
  const removeMut = useMutation({
    mutationFn: () => serial(() => api.patchConfig(STRANDS_PROVIDERS_KEY, { [entry.id]: null })),
    onSuccess: () => onRemoved(referencedVaultName(entry.key)),
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: CONFIG_QUERY_KEY }),
      qc.resetQueries({ queryKey: MODELS_QUERY_KEY }),
    ]),
  })
  const preset = findStrandsPreset(entry.preset)
  const where = wireTakesBaseUrl(entry.wire) ? hostOf(entry.base_url) : entry.region
  const result = testMut.data
  return (
    <li className="border-b border-border py-2" data-testid={`strands-provider-${entry.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-[13px] text-text-strong">{entry.id}</span>
        <span className="text-[12px] text-muted">
          {[presetName(preset), strandsWireName(entry.wire), where].filter(Boolean).join(' · ')}
        </span>
      </div>
      {entry.models.length > 0 && (
        <p className="m-0 font-mono text-[12px] text-muted">
          {entry.models.map(m => `${entry.id}/${m}`).join(', ')}
        </p>
      )}
      <PresetCheck preset={preset} />
      {confirm ? (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[13px] text-warn">
            {i18nT('pages.developer.strandsProviders.remove_confirm', { id: entry.id })}
          </span>
          <Btn
            danger
            aria-disabled={removeMut.isPending || undefined}
            className="aria-disabled:opacity-30 aria-disabled:cursor-default"
            onClick={() => { if (!removeMut.isPending) removeMut.mutate() }}
          >
            {i18nT('pages.developer.strandsSetup.remove_delete')}
          </Btn>
          <Btn disabled={removeMut.isPending} onClick={() => setConfirm(false)}>
            {i18nT('pages.developer.strandsSetup.cancel')}
          </Btn>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          {/* The test sends to a base URL; the Bedrock and Gemini wires have none. */}
          {wireTakesBaseUrl(entry.wire) && (
            <Btn
              aria-disabled={testMut.isPending || undefined}
              className="aria-disabled:opacity-30 aria-disabled:cursor-default"
              onClick={() => { if (!testMut.isPending) testMut.mutate() }}
            >
              {testMut.isPending
                ? i18nT('pages.developer.strandsProviders.testing')
                : i18nT('pages.developer.strandsProviders.test')}
            </Btn>
          )}
          {/* Edit and Remove are not per-glance actions: they live in the row's menu. */}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Btn
                className="!px-1.5"
                disabled={locked}
                aria-label={i18nT('pages.developer.strandsProviders.more_actions', { id: entry.id })}
                title={i18nT('pages.developer.strandsProviders.more_actions', { id: entry.id })}
              >
                <MoreHorizontal size={14} aria-hidden="true" />
              </Btn>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="min-w-[160px]">
              <DropdownMenuItem onSelect={onEdit}>
                <Pencil size={13} className="shrink-0 text-muted" />
                <span>{i18nT('pages.developer.strandsProviders.edit')}</span>
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => setConfirm(true)}>
                <Trash2 size={13} className="shrink-0 text-danger" />
                <span className="text-danger">{i18nT('pages.developer.strandsSetup.remove')}</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      {result?.ok && (
        <p className="m-0 text-[12px] text-ok" role="status" data-testid="strands-provider-test-ok">
          {i18nT('pages.developer.strandsProviders.test_ok')}
        </p>
      )}
      {/* No hand-off: this card sits inside the Strands setup card, whose model and key fields may hold unsaved drafts the chat would unmount. */}
      {result && !result.ok && (
        <ErrorNotice
          title={i18nT('pages.developer.strandsProviders.test_failed')}
          message={strandsTestRemedy(result, entry.wire)}
          variant="inline"
          onDismiss={() => testMut.reset()}
        />
      )}
      {/* No hand-off: this card sits inside the Strands setup card, whose model and key fields may hold unsaved drafts the chat would unmount. */}
      {testMut.isError && (
        <ErrorNotice
          {...failureNotice(testMut.error, i18nT('pages.developer.strandsProviders.test_failed'))}
          variant="inline"
          onDismiss={() => testMut.reset()}
        />
      )}
      {/* No hand-off: this card sits inside the Strands setup card, whose model and key fields may hold unsaved drafts the chat would unmount. */}
      {removeMut.isError && (
        <ErrorNotice
          {...failureNotice(removeMut.error, i18nT('pages.developer.strandsProviders.remove_failed'))}
          variant="inline"
          onDismiss={() => removeMut.reset()}
        />
      )}
    </li>
  )
}

/**
 * After an entry is removed, its key stays in the vault. Offer to delete it only
 * when the secrets-usage scan read every setting and found no other use.
 */
function OrphanKeyOffer({ name, entryId, onClose }: { name: string; entryId: string; onClose: () => void }) {
  const qc = useQueryClient()
  // Read fresh on each offer: a reader can be added on another page with no vault write.
  const usageQ = useQuery({
    queryKey: USAGE_QUERY_KEY,
    staleTime: 0,
    refetchOnMount: 'always',
    queryFn: () => api.secretsUsage(),
  })
  const deleteMut = useMutation({
    mutationFn: () => api.secretsDelete(name),
    onSuccess: onClose,
    onSettled: () => qc.invalidateQueries({ queryKey: SECRETS_QUERY_KEY }),
  })
  // Every place must have been read: an unread MCP config or job store may still
  // name the key, and deleting it there would break that reader.
  // Only a scan this offer itself fetched counts: a cached answer may predate a new reader.
  const unused = usageQ.isSuccess
    && usageQ.isFetchedAfterMount
    && !usageQ.isFetching
    && usageQ.data.incomplete.length === 0
    && (usageQ.data.usage[name] ?? []).length === 0
  if (usageQ.isError) {
    return (
      // The inline notice renders no `actions`, so Retry sits beside it.
      <div className="flex flex-wrap items-center gap-2">
        {/* No hand-off: this card sits inside the Strands setup card, whose model and key fields may hold unsaved drafts the chat would unmount. */}
        <ErrorNotice
          message={i18nT('pages.developer.strandsProviders.usage_failed', { name })}
          variant="inline"
          onDismiss={onClose}
        />
        <Btn onClick={() => void usageQ.refetch()}>{i18nT('pages.developer.strandsProviders.retry')}</Btn>
      </div>
    )
  }
  if (!unused) return null
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="strands-provider-orphan-key">
      <span className="text-[12px] text-muted">
        {i18nT('pages.developer.strandsProviders.key_orphan', { id: entryId })}
      </span>
      <Btn
        danger
        aria-disabled={deleteMut.isPending || undefined}
        className="aria-disabled:opacity-30 aria-disabled:cursor-default"
        onClick={() => { if (!deleteMut.isPending) deleteMut.mutate() }}
      >
        {i18nT('pages.developer.strandsProviders.key_orphan_delete')}
      </Btn>
      <Btn disabled={deleteMut.isPending} onClick={onClose}>
        {i18nT('pages.developer.strandsProviders.key_orphan_keep')}
      </Btn>
      {/* No hand-off: this card sits inside the Strands setup card, whose model and key fields may hold unsaved drafts the chat would unmount. */}
      {deleteMut.isError && (
        <ErrorNotice
          {...failureNotice(deleteMut.error, i18nT('pages.developer.strandsProviders.key_delete_failed'))}
          variant="inline"
          onDismiss={() => deleteMut.reset()}
        />
      )}
    </div>
  )
}

/**
 * Settings > Agent Harness > Strands > Your providers: the user's own list
 * (`agent.strands_providers`). Each entry is one vendor with its own key, base URL
 * and models; a chat picks `<entry>/<model>` in its model picker.
 *
 * The key is write-only, as in the built-in fields: it goes to the vault under
 * `STRANDS_P_<id>_KEY` and the entry holds only its `secret://` reference. Every
 * write runs through the host card's queue (*serial*), so an entry save never
 * interleaves with a built-in field's.
 */
export function StrandsProvidersCard({ serial }: { serial: Serial }) {
  const configQ = useQuery({ queryKey: CONFIG_QUERY_KEY, queryFn: () => api.kirocrewConfig() })
  const secretsQ = useQuery<{ names?: string[] }>({ queryKey: SECRETS_QUERY_KEY, queryFn: () => api.secretsList() })
  const entries = readStrandsProviderEntries(configQ.data)
  const vaultNames = secretsQ.data?.names ?? []
  // `null`: no editor; `''`: adding; an id: editing that entry.
  const [editing, setEditing] = useState<string | null>(null)
  // The removed entry's id and its key's vault name, for the delete-key offer.
  const [orphan, setOrphan] = useState<{ id: string; name: string } | null>(null)
  const title = i18nT('pages.developer.strandsProviders.title')
  const editingEntry = entries.find(e => e.id === editing) ?? null

  return (
    <section aria-label={title} className="border-t border-border pt-3" data-testid="strands-providers-card">
      <h3 className="mb-1 flex items-center gap-1.5 text-[13px] font-semibold text-text-strong">
        <Plug className="lucide-inline" aria-hidden="true" />
        {title}
      </h3>
      {/* No hand-off: an open editor may hold an unsaved draft. */}
      {(configQ.isError || secretsQ.isError) && (
        <ErrorNotice message={i18nT('pages.developer.strandsProviders.read_failed')} variant="inline" />
      )}
      {configQ.isSuccess && entries.length === 0 && editing === null && (
        <p className="m-0 text-[12px] text-muted">{i18nT('pages.developer.strandsProviders.empty')}</p>
      )}
      {/* Which setup a chat runs on: the default above, unless the chat picks one of these. */}
      {configQ.isSuccess && entries.length > 0 && (
        <p className="m-0 text-[12px] text-muted" data-testid="strands-providers-pick-hint">
          {i18nT('pages.developer.strandsProviders.pick_hint')}
        </p>
      )}
      <ul className="m-0 list-none p-0">
        {entries.map(entry => editing === entry.id ? (
          <li key={entry.id}>
            <EntryEditor
              entry={editingEntry}
              taken={entries.filter(e => e.id !== entry.id).map(e => e.id)}
              vaultNames={vaultNames}
              serial={serial}
              onDone={() => setEditing(null)}
            />
          </li>
        ) : (
          <EntryRow
            key={entry.id}
            entry={entry}
            serial={serial}
            locked={editing !== null}
            onEdit={() => setEditing(entry.id)}
            onRemoved={name => setOrphan(name && vaultNames.includes(name) ? { id: entry.id, name } : null)}
          />
        ))}
      </ul>
      {orphan && <OrphanKeyOffer key={orphan.name} name={orphan.name} entryId={orphan.id} onClose={() => setOrphan(null)} />}
      {editing === '' ? (
        <EntryEditor
          entry={null}
          taken={entries.map(e => e.id)}
          vaultNames={vaultNames}
          serial={serial}
          onDone={() => setEditing(null)}
        />
      ) : (
        <Btn disabled={!configQ.isSuccess || editing !== null} onClick={() => setEditing('')}>
          {i18nT('pages.developer.strandsProviders.add')}
        </Btn>
      )}
    </section>
  )
}
