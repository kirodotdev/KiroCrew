/**
 * The `dashboard.session_favorites` editor Settings ▸ Chat ▸ Favorite sessions mounts:
 * the saved ways to start a chat that "New chat with favorite" lists in the
 * Sessions create menu. The list shows what is saved; one favorite at a time
 * is drafted in the form below it and saved whole, so a half-filled favorite
 * never reaches the menu. "Save as favorite" on a session opens this form
 * prefilled (`?favorite_from=<session key>`).
 *
 * The agent roster and the model list are read only while something needs
 * them (a saved favorite to label, or an open form), so the Sessions page
 * costs nothing extra for someone with no favorites.
 */
import { useEffect, useId, useMemo, useState } from 'react'
import { useInRouterContext, useSearchParams } from 'react-router-dom'
import { ArrowDown, ArrowUp, MoreHorizontal, Pencil, Plus, Star, Trash2 } from 'lucide-react'
import { SettingsField } from '../../components/settings'
import { Btn, Input } from '../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import SearchableSelect, { type SearchableSelectOption } from '../../components/SearchableSelect'
import SimpleSelect from '../../components/SimpleSelect'
import ErrorNotice from '../../components/ErrorNotice'
import type { KiroCrewAgent } from '../../components/AgentSelector'
import { useAgents } from '../../hooks/useAgents'
import { useAvailableModels } from '../../hooks/useAvailableModels'
import { EFFORT_LEVELS, effortLabel } from '../../lib/effort'
import {
  EMPTY_FAVORITE, FAVORITE_FROM_PARAM, SESSION_FAVORITE_LABEL_MAX_LEN, SESSION_FAVORITES_MAX, favoriteFromSession, favoriteHarnessFor,
  favoriteHarnessMismatch, favoriteRowLabel, favoriteSetsSomething, favoriteSummary, useSessionFavorites,
  type FavoriteAgentKind, type FavoriteMemoryMode, type SessionFavorite,
} from '../../lib/sessionFavorites'
import { useAppSelector } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { MEMORY_MODE_OPTIONS, memoryModeLabels } from './chatPanelOptions'
import { FieldHint } from './ChatPanelLinkPatternsEditor'
import { errMessage } from '../../utils/thunkError'
import { i18nT } from '../../i18n/t'

/** An agent choice as one select value: `<kind>:<name>`, '' = the default agent. */
function agentValue(kind: FavoriteAgentKind, name: string): string {
  return name ? `${kind}:${name}` : ''
}

function parseAgentValue(value: string): { agent: string; agent_kind: FavoriteAgentKind } {
  if (!value) return { agent: '', agent_kind: '' }
  const at = value.indexOf(':')
  const kind = value.slice(0, at)
  return { agent: value.slice(at + 1), agent_kind: kind === 'member' || kind === 'template' ? kind : '' }
}

const kindOf = (row: KiroCrewAgent) => row.selection_kind ?? 'member'

/** Roster name → the label the agent picker shows for it. */
function useAgentLabel(choices: readonly KiroCrewAgent[]): (name: string) => string {
  return useMemo(() => {
    const byName = new Map(choices.map(c => [c.name, c.display_name || c.name]))
    return (name: string) => byName.get(name) ?? name
  }, [choices])
}

/** Where the form draft is: closed, a new favorite, or the one at `index`. */
type Draft = { index: number | null; favorite: SessionFavorite }

/** Opens the form from `?favorite_from=<key>`, then drops the param. Mounted only in a router. */
function FavoriteFromParam({ activeHarness, onOpen }: { activeHarness: string | undefined; onOpen: (favorite: SessionFavorite) => void }) {
  const [params, setParams] = useSearchParams()
  const fromKey = params.get(FAVORITE_FROM_PARAM)
  const fromSlot = useAppSelector(s => slotRowByKey(s.dashboard.slots, fromKey))
  useEffect(() => {
    if (!fromKey) return
    if (fromSlot) onOpen(favoriteFromSession(fromSlot, activeHarness))
    setParams(prev => { const next = new URLSearchParams(prev); next.delete(FAVORITE_FROM_PARAM); return next }, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps -- consume the param once; onOpen is a fresh closure per render
  }, [fromKey, fromSlot, activeHarness, setParams])
  return null
}

function FavoriteRows({ favorites, activeHarness, busy, onMove, onEdit, onRemove }: {
  favorites: readonly SessionFavorite[]
  activeHarness: string | undefined
  busy: boolean
  onMove: (i: number, by: -1 | 1) => void
  onEdit: (i: number) => void
  onRemove: (i: number) => void
}) {
  const { choices, error: rosterError } = useAgents(0)
  const agentLabel = useAgentLabel(choices)
  // Unknown only once the roster has answered: an unread roster flags nothing.
  const agentMissing = (favorite: SessionFavorite) =>
    !!favorite.agent && !rosterError && choices.length > 0
    && !choices.some(c => c.name === favorite.agent && (!favorite.agent_kind || kindOf(c) === favorite.agent_kind))
  return (
    <>
      {favorites.map((favorite, i) => (
        <div key={i} className="flex items-start gap-1.5" data-testid={`session-favorite-${i}`}>
          <Star size={14} className="text-muted mt-1.5 shrink-0" />
          <div className="flex-1 min-w-0 pt-1">
            <div className="text-[13px] truncate">{favoriteRowLabel(favorite, agentLabel)}</div>
            {favorite.label && <div className="text-[12px] text-muted truncate">{favoriteSummary(favorite, agentLabel)}</div>}
            <FieldHint message={agentMissing(favorite) ? i18nT('pages.settings.chatPanel.session_favorites_agent_missing', { agent: favorite.agent }) : ''} />
            <FieldHint message={favoriteHarnessMismatch(favorite, activeHarness) ? i18nT('pages.chatSidebar.favorite_other_harness', { harness: favorite.backend }) : ''} />
          </div>
          {/* Edit inline; reorder and remove behind one overflow button, so a
              row carries two controls. */}
          <Btn onClick={() => onEdit(i)} disabled={busy} aria-label={i18nT('pages.settings.chatPanel.session_favorites_edit')}><Pencil className="lucide-inline" /></Btn>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Btn className="!px-1.5" disabled={busy} aria-label={i18nT('pages.settings.chatPanel.session_favorites_more', { favorite: favoriteRowLabel(favorite, agentLabel) })}>
                <MoreHorizontal size={14} />
              </Btn>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-[170px]">
              <DropdownMenuItem disabled={i === 0} onSelect={() => onMove(i, -1)}>
                <ArrowUp size={14} className="text-muted" /> {i18nT('pages.settings.chatPanel.session_favorites_move_up')}
              </DropdownMenuItem>
              <DropdownMenuItem disabled={i === favorites.length - 1} onSelect={() => onMove(i, 1)}>
                <ArrowDown size={14} className="text-muted" /> {i18nT('pages.settings.chatPanel.session_favorites_move_down')}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => onRemove(i)}>
                <Trash2 size={14} className="text-muted" /> {i18nT('pages.settings.chatPanel.session_favorites_remove')}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      ))}
    </>
  )
}

function FavoriteForm({ favorite, busy, saving, onChange, onSave, onCancel }: {
  favorite: SessionFavorite
  busy: boolean
  saving: boolean
  onChange: (next: SessionFavorite) => void
  onSave: () => void
  onCancel: () => void
}) {
  const { choices, error: rosterError, reload: reloadRoster, reloading: rosterReloading } = useAgents(0)
  const models = useAvailableModels()
  const agentLabel = useAgentLabel(choices)
  const agentOptions: SearchableSelectOption[] = useMemo(() => [
    { value: '', label: i18nT('pages.settings.chatPanel.session_favorites_default_agent') },
    ...choices.map(c => ({
      value: agentValue(kindOf(c), c.name),
      label: c.display_name || c.name,
      sublabel: kindOf(c) === 'member'
        ? i18nT('pages.settings.chatPanel.session_favorites_kind_bot')
        : i18nT('pages.settings.chatPanel.session_favorites_kind_template'),
      keywords: c.name,
    })),
  ], [choices])
  const modelOptions: SearchableSelectOption[] = useMemo(() => [
    { value: '', label: i18nT('pages.settings.chatPanel.session_favorites_default_model') },
    ...models.filter(m => m.name && m.name !== 'auto').map(m => ({ value: m.name, label: m.displayName || m.name, keywords: m.name })),
  ], [models])
  const set = <K extends keyof SessionFavorite>(key: K, value: SessionFavorite[K]) => onChange({ ...favorite, [key]: value })
  const empty = !favoriteSetsSomething(favorite)
  return (
    <div className="flex flex-col gap-2 rounded-md border border-border p-2" data-testid="session-favorite-form">
      <label className="flex flex-col gap-0.5 text-[12px] text-muted">
        {i18nT('pages.settings.chatPanel.session_favorites_label')}
        <Input
          value={favorite.label}
          maxLength={SESSION_FAVORITE_LABEL_MAX_LEN}
          onChange={e => set('label', e.target.value)}
          placeholder={favoriteSummary(favorite, agentLabel) || i18nT('pages.settings.chatPanel.session_favorites_label_ph')}
          disabled={busy}
          className="w-full"
        />
      </label>
      <div className="flex flex-col gap-0.5 text-[12px] text-muted">
        {i18nT('pages.settings.chatPanel.session_favorites_agent')}
        <SearchableSelect
          options={agentOptions}
          value={agentValue(favorite.agent_kind, favorite.agent)}
          onChange={v => onChange({ ...favorite, ...parseAgentValue(v) })}
          triggerFallback={favorite.agent}
          disabled={busy}
          aria-label={i18nT('pages.settings.chatPanel.session_favorites_agent')}
        />
        {rosterError && (
          <div className="flex items-center justify-between gap-2">
            {/* No hand-off: the form holds an unsaved favorite, and leaving the
                page to ask the agent would discard it. */}
            <ErrorNotice variant="inline" message={i18nT('components.agentSelector.roster_load_failed')} />
            <Btn onClick={reloadRoster} disabled={rosterReloading} aria-busy={rosterReloading} className="text-[12px] px-2 py-1 shrink-0">
              {rosterReloading ? i18nT('components.agentSelector.retrying') : i18nT('components.agentSelector.retry')}
            </Btn>
          </div>
        )}
      </div>
      <div className="flex flex-col gap-0.5 text-[12px] text-muted">
        {i18nT('pages.settings.chatPanel.session_favorites_model')}
        <SearchableSelect
          options={modelOptions}
          value={favorite.model}
          onChange={v => set('model', v)}
          triggerFallback={favorite.model}
          customValueOption={typed => ({ label: typed })}
          disabled={busy}
          aria-label={i18nT('pages.settings.chatPanel.session_favorites_model')}
        />
      </div>
      <div className="flex flex-col sm:flex-row gap-2">
        <div className="flex flex-1 flex-col gap-0.5 text-[12px] text-muted">
          {i18nT('pages.settings.chatPanel.session_favorites_effort')}
          <SimpleSelect
            options={[...EFFORT_LEVELS]}
            optionLabels={EFFORT_LEVELS.map(effortLabel)}
            value={favorite.reasoning_effort}
            onChange={v => set('reasoning_effort', v)}
            disabled={busy}
            aria-label={i18nT('pages.settings.chatPanel.session_favorites_effort')}
          />
        </div>
        <div className="flex flex-1 flex-col gap-0.5 text-[12px] text-muted">
          {i18nT('pages.settings.chatPanel.session_favorites_memory_mode')}
          <SimpleSelect
            options={MEMORY_MODE_OPTIONS}
            optionLabels={memoryModeLabels()}
            value={favorite.memory_mode}
            onChange={v => set('memory_mode', v as FavoriteMemoryMode)}
            disabled={busy}
            aria-label={i18nT('pages.settings.chatPanel.session_favorites_memory_mode')}
          />
        </div>
      </div>
      <FieldHint message={empty ? i18nT('pages.settings.chatPanel.session_favorites_sets_nothing') : ''} />
      <div className="flex gap-1.5">
        <Btn primary onClick={onSave} disabled={busy || empty} busy={saving} data-testid="session-favorite-save">
          {i18nT('pages.settings.chatPanel.session_favorites_save')}
        </Btn>
        <Btn onClick={onCancel} disabled={saving}>
          {i18nT('pages.settings.chatPanel.session_favorites_cancel')}
        </Btn>
      </div>
    </div>
  )
}

export function SessionFavoritesEditor({ label, hint, favorites, onSave, disabled, startAdding = false, framed = true }: {
  label: string
  hint?: string
  favorites: readonly SessionFavorite[]
  /** Persist the whole list; the returned promise rejects with the server's refusal. */
  onSave: (next: SessionFavorite[]) => Promise<unknown>
  disabled?: boolean
  /** Open with a new favorite's form already showing ("Add a favorite…" in the create menu). */
  startAdding?: boolean
  /** false = no field caption, the hint as a plain line: a window whose own title already names the list. */
  framed?: boolean
}) {
  const { activeHarness } = useSessionFavorites()
  const inRouter = useInRouterContext()
  const [draft, setDraft] = useState<Draft | null>(() => (startAdding ? { index: null, favorite: { ...EMPTY_FAVORITE } } : null))
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const saveErrorId = useId()

  const save = async (next: SessionFavorite[]) => {
    setSaving(true)
    setSaveError('')
    try {
      await onSave(next)
      return true
    } catch (err) {
      setSaveError(errMessage(err) || i18nT('pages.settings.chatPanel.session_favorites_save_failed'))
      return false
    } finally {
      setSaving(false)
    }
  }
  const move = (i: number, by: -1 | 1) => {
    const next = [...favorites]
    const [row] = next.splice(i, 1)
    next.splice(i + by, 0, row)
    void save(next)
  }
  const commitDraft = async () => {
    if (!draft) return
    // The backend says where the model was picked: an edit that keeps the model
    // keeps it, and only a model picked now records the active one.
    const saved = draft.index === null ? undefined : favorites[draft.index]
    const backend = saved && saved.model === draft.favorite.model ? saved.backend : favoriteHarnessFor(draft.favorite.model, activeHarness)
    const favorite = { ...draft.favorite, label: draft.favorite.label.trim(), backend }
    const next = draft.index === null ? [...favorites, favorite] : favorites.map((f, j) => (j === draft.index ? favorite : f))
    if (await save(next)) setDraft(null)
  }

  const busy = !!disabled || saving
  const full = favorites.length >= SESSION_FAVORITES_MAX
  const body = (
    <div className="flex flex-col gap-1.5" data-testid="session-favorites-editor">
      {inRouter && <FavoriteFromParam activeHarness={activeHarness} onOpen={favorite => setDraft({ index: null, favorite })} />}
      {favorites.length === 0 && !draft && (
        <div className="text-[12px] text-muted">{i18nT('pages.settings.chatPanel.session_favorites_empty')}</div>
      )}
      {favorites.length > 0 && (
        <FavoriteRows
          favorites={favorites}
          activeHarness={activeHarness}
          // The draft points at a row by position, so the list holds still while
          // it is open: a move or removal would make the save land on another row.
          busy={busy || draft !== null}
          onMove={move}
          onEdit={i => setDraft({ index: i, favorite: { ...favorites[i] } })}
          onRemove={i => { void save(favorites.filter((_, j) => j !== i)) }}
        />
      )}
      {draft ? (
        <FavoriteForm
          favorite={draft.favorite}
          busy={busy}
          saving={saving}
          onChange={favorite => setDraft(d => (d ? { ...d, favorite } : d))}
          onSave={() => { void commitDraft() }}
          onCancel={() => { setDraft(null); setSaveError('') }}
        />
      ) : (
        <div>
          <Btn onClick={() => setDraft({ index: null, favorite: { ...EMPTY_FAVORITE } })} disabled={busy || full} data-testid="session-favorite-add">
            <Plus className="lucide-inline" /> {i18nT('pages.settings.chatPanel.session_favorites_add')}
          </Btn>
          <FieldHint message={full ? i18nT('pages.settings.chatPanel.session_favorites_full', { max: SESSION_FAVORITES_MAX }) : ''} />
        </div>
      )}
      {/* No hand-off: the form holds an unsaved favorite, and leaving the page
          to ask the agent would discard it. */}
      <ErrorNotice id={saveErrorId} variant="inline" message={saveError} />
    </div>
  )
  if (!framed) {
    return (
      <div className="flex flex-col gap-2">
        {hint && <div className="text-[12px] text-muted">{hint}</div>}
        {body}
      </div>
    )
  }
  return <SettingsField label={label} hint={hint} configKey="dashboard.session_favorites">{body}</SettingsField>
}
