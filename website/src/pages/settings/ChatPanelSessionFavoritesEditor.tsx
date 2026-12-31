/**
 * The `dashboard.session_favorites` editor Settings ▸ Chat ▸ Favorite sessions mounts:
 * the saved ways to start a chat that "New chat with favorite" lists in the
 * Sessions create menu. The list shows what is saved; one favorite at a time
 * is drafted in the form below it and saved whole, so a half-filled favorite
 * never reaches the menu. "Save as favorite" on a session opens this form
 * prefilled (`?favorite_from=<session key>`), unless the list is full.
 *
 * Saved rows use the create menu's labels. Only the open form, and a
 * "Save as favorite" link while it prefills, need the agent roster; only the
 * form needs the model list.
 */
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useInRouterContext, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { defaultAgentQuery } from '../../api/defaultAgentQuery'
import { ArrowDown, ArrowUp, MoreHorizontal, Pencil, Plus, Star, Trash2 } from 'lucide-react'
import { SettingsField } from '../../components/settings'
import { Btn, Input } from '../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import SearchableSelect, { type SearchableSelectOption } from '../../components/SearchableSelect'
import SimpleSelect from '../../components/SimpleSelect'
import ErrorNotice from '../../components/ErrorNotice'
import type { KiroCrewAgent } from '../../components/AgentSelector'
import { useAgents } from '../../hooks/useAgents'
import { useAvailableModelsQuery } from '../../hooks/useAvailableModels'
import { useRenderedLocationIsCurrent } from '../../hooks/useRenderedLocationIsCurrent'
import { EFFORT_LEVELS, effortLabel, modelSupportsEffort } from '../../lib/effort'
import {
  EMPTY_FAVORITE, FAVORITE_FROM_PARAM, SESSION_FAVORITE_LABEL_MAX_LEN, SESSION_FAVORITES_MAX, favoriteClashes, favoriteFromSession,
  favoriteRowLabel, favoriteRowLines, favoriteSetsSomething, favoriteSummary,
  type FavoriteAgentKind, type FavoriteMemoryMode, type SessionFavorite,
} from '../../lib/sessionFavorites'
import { useAppSelector } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { FieldHint } from './ChatPanelLinkPatternsEditor'
import { errMessage } from '../../utils/thunkError'
import { queryReadFailed } from '../../utils/queryReadFailed'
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

/** A favorite's memory choices: '' follows the Default Memory Mode, as a plain New
 *  does. No Persistent: only Incognito or Temporary overrides that default. */
/** Whether the favorite's model can take an effort level. Unknown until the chat
 *  starts for no model or `auto`, so those count as able. */
const takesEffort = (model: string) => !model || model.toLowerCase() === 'auto' || modelSupportsEffort(model)

const FAVORITE_MEMORY_MODES: FavoriteMemoryMode[] = ['', 'incognito', 'temporary']
const favoriteMemoryModeLabels = () => [
  i18nT('settings.chat.defaultMemoryMode.label'),
  i18nT('components.welcomeView.incognito'),
  i18nT('components.welcomeView.temporary'),
]

/** Roster name → the label the agent picker shows for it. */
function useAgentLabel(choices: readonly KiroCrewAgent[]): (name: string) => string {
  return useMemo(() => {
    const byName = new Map(choices.map(c => [c.name, c.display_name || c.name]))
    return (name: string) => byName.get(name) ?? name
  }, [choices])
}

/** Where the form draft is: closed, a new favorite (`index` null, appended), or
 *  an edit of `original`, which sat at `index` when the form opened. */
type Draft = { index: number | null; original?: SessionFavorite; favorite: SessionFavorite }

const FAVORITE_FIELDS = Object.keys(EMPTY_FAVORITE) as (keyof SessionFavorite)[]
const sameFavorite = (a: SessionFavorite | undefined, b: SessionFavorite | undefined) =>
  !!a && !!b && FAVORITE_FIELDS.every(k => a[k] === b[k])

/** *list* with each favorite once, at its first place. The server refuses a
 *  repeat, so an add or an edit that matches a saved favorite leaves that one
 *  in place instead of writing a second copy. */
function withoutRepeats(list: readonly SessionFavorite[]): SessionFavorite[] {
  return list.filter((f, i) => list.findIndex(g => sameFavorite(g, f)) === i)
}

/** Where the row shown at *index* as *original* is in *saved*, the list as saved
 *  now: the same position, found again by value when another window moved it,
 *  or null when it is gone. Exact, as the list holds each favorite once. */
function findRow(saved: readonly SessionFavorite[], index: number, original: SessionFavorite): number | null {
  if (sameFavorite(saved[index], original)) return index
  const moved = saved.findIndex(f => sameFavorite(f, original))
  return moved === -1 ? null : moved
}

/** Where an edit lands in *saved*: the row it opened from, or null (append) for a
 *  new favorite or one whose row is gone. */
function editTarget(draft: Draft, saved: readonly SessionFavorite[]): number | null {
  if (draft.index === null || !draft.original) return null
  return findRow(saved, draft.index, draft.original)
}

/** Opens the form once from the page's params, then drops them: `?favorite_from=<key>`
 *  prefills it from that session's row in the store (no row, no form). A full
 *  list opens none, so the page's limit hint answers instead of a refused save.
 *  An open draft consumes the link. Otherwise the list must load before its
 *  size is known. Mounted only in a router. */
function FavoriteFormParams({ unavailable, waiting, onOpen }: { unavailable: boolean; waiting: boolean; onOpen: (draft: Draft) => void }) {
  const [params] = useSearchParams()
  const fromKey = params.get(FAVORITE_FROM_PARAM)
  if (!fromKey || waiting) return null
  if (unavailable) return <ConsumeFavoriteLink />
  // Mounted only for a link, so the page reads no roster without one. Keyed by
  // the source, so a link to another session starts a prefill of its own: one
  // instance's catalog is never read for another session's row.
  return <FavoritePrefill key={fromKey} fromKey={fromKey} onOpen={onOpen} />
}

function ConsumeFavoriteLink() {
  const [params, setParams] = useSearchParams()
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()
  useEffect(() => {
    if (!renderedLocationIsCurrent()) return
    const next = new URLSearchParams(params)
    next.delete(FAVORITE_FROM_PARAM)
    setParams(next, { replace: true })
  }, [params, setParams, renderedLocationIsCurrent])
  return null
}

function FavoritePrefill({ fromKey, onOpen }: { fromKey: string; onOpen: (draft: Draft) => void }) {
  const fromSlot = useAppSelector(s => slotRowByKey(s.dashboard.slots, fromKey))
  // A page opened straight on the link reads it before the first slot list
  // arrives: an absent row means "missing" only once that list is in.
  const slotsLoaded = useAppSelector(s => s.dashboard.slotsLoaded)
  // Which agent the session was merely stamped with, and which templates it
  // resolves from its project (`favoriteFromSession`): the session's own catalog,
  // read by its key from the first render. The agent, its kind and the project
  // saved are the ones that same answer was listed for (`sessionSource`), never
  // the slot row's, which may be older or newer than the catalog when the chat
  // just moved, so a template's scope, its name and its directory always come
  // from one answer. The catalog is never empty once read. A successful read
  // that names no binding saves no project.
  const { agents, templateScopes, sessionSource, error: rosterError, reload: reloadRoster, reloading: rosterReloading } = useAgents(0, fromKey)
  // The stamp, not the configured name: they differ when the default is a file stem.
  const defaultTemplate = useQuery({ ...defaultAgentQuery, select: d => d.default_template_stamp })
  const scopeRead = agents.length > 0 && !rosterError && !rosterReloading && defaultTemplate.isSuccess && defaultTemplate.fetchStatus === 'idle'
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()
  useEffect(() => {
    if (!fromSlot || !scopeRead || !renderedLocationIsCurrent()) return
    const projectTemplates = new Set([...templateScopes].filter(([, scope]) => scope === 'project').map(([name]) => name))
    const listedFor = sessionSource ? { ...fromSlot, ...sessionSource } : { ...fromSlot, project: '' }
    onOpen({ index: null, favorite: favoriteFromSession(listedFor, { defaultTemplate: defaultTemplate.data ?? '', projectTemplates }) })
  }, [fromSlot, scopeRead, templateScopes, sessionSource, defaultTemplate.data, onOpen, renderedLocationIsCurrent])

  const defaultFailed = queryReadFailed(defaultTemplate)
  if (!fromSlot) return slotsLoaded ? <ConsumeFavoriteLink /> : null
  if (!rosterError && !defaultFailed) return null
  const message = [
    rosterError && i18nT('components.agentSelector.roster_load_failed'),
    defaultFailed && i18nT('pages.overview.agentTemplatesTab.default_template_read_failed'),
  ].filter(Boolean).join(' ')
  const retry = () => {
    if (rosterError) reloadRoster()
    if (defaultFailed) void defaultTemplate.refetch()
  }
  return (
    <ErrorNotice
      message={message}
      askAgent
      actions={
        <Btn onClick={retry} busy={rosterReloading || (defaultFailed && defaultTemplate.isFetching)}>
          {i18nT('components.agentSelector.retry')}
        </Btn>
      }
    />
  )
}

function FavoriteRows({ favorites, busy, onMove, onEdit, onRemove }: {
  favorites: readonly SessionFavorite[]
  busy: boolean
  onMove: (i: number, by: -1 | 1) => void
  onEdit: (i: number) => void
  onRemove: (i: number) => void
}) {
  const clashes = favoriteClashes(favorites)
  return (
    <>
      {favorites.map((favorite, i) => {
        const { title, detail } = favoriteRowLines(favorite, undefined, clashes)
        return (
        <div key={i} className="flex items-start gap-1.5" data-testid={`session-favorite-${i}`}>
          <Star size={14} className="text-muted mt-1.5 shrink-0" />
          {/* Wrapped, not truncated, like the create menu's rows. */}
          <div className="flex-1 min-w-0 pt-1 break-words">
            <div className="text-[13px]">{title}</div>
            {detail && <div className="text-[12px] text-muted">{detail}</div>}
          </div>
          {/* Edit inline; reorder and remove behind one overflow button, so a
              row carries two controls. */}
          <Btn onClick={() => onEdit(i)} disabled={busy} aria-label={i18nT('pages.settings.chatPanel.session_favorites_edit')}><Pencil className="lucide-inline" /></Btn>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Btn className="!px-1.5" disabled={busy} aria-label={i18nT('pages.settings.chatPanel.session_favorites_more', { favorite: favoriteRowLabel(favorite, clashes) })}>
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
        )
      })}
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
  const modelsQ = useAvailableModelsQuery()
  const models = modelsQ.data
  const modelsFailed = modelsQ.isError || modelsQ.isDegraded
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
    ...models.filter(m => m.name).map(m => ({ value: m.name, label: m.displayName || m.name, keywords: m.name })),
  ], [models])
  const set = <K extends keyof SessionFavorite>(key: K, value: SessionFavorite[K]) => onChange({ ...favorite, [key]: value })
  // A named model that takes no effort (older Haiku, the third-party families)
  // would drop a saved level at the first turn, so only Default is offered and
  // picking such a model clears the level. With no model, or `auto`, the
  // model is picked when the chat starts, and whether it takes effort there
  // depends on the harness, so every level stays offered: the chat's own
  // effort control says when the running model leaves the level unapplied. A
  // level already saved stays visible so it can be cleared, and blocks the save.
  const effortApplies = takesEffort(favorite.model)
  const effortOptions: string[] = effortApplies ? [...EFFORT_LEVELS] : ['', ...(favorite.reasoning_effort ? [favorite.reasoning_effort] : [])]
  const effortIgnored = !effortApplies && !!favorite.reasoning_effort
  const setModel = (model: string) => onChange({
    ...favorite,
    model,
    ...(takesEffort(model) ? {} : { reasoning_effort: '' }),
  })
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
          onChange={v => {
            const next = parseAgentValue(v)
            // The project belongs to the agent it was saved with.
            const same = next.agent === favorite.agent && next.agent_kind === favorite.agent_kind
            onChange({ ...favorite, ...next, project: same ? favorite.project : '' })
          }}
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
          onChange={setModel}
          triggerFallback={favorite.model}
          customValueOption={typed => ({ label: typed })}
          disabled={busy}
          aria-label={i18nT('pages.settings.chatPanel.session_favorites_model')}
        />
        {modelsFailed && (
          <div className="flex items-center justify-between gap-2">
            {/* No hand-off: the form holds an unsaved favorite, and leaving the
                page to ask the agent would discard it. */}
            <ErrorNotice variant="inline" testId="session-favorite-models-error" message={i18nT('pages.chatSidebar.model_list_failed')} />
            <Btn onClick={() => { void modelsQ.refetch() }} disabled={modelsQ.isFetching} aria-busy={modelsQ.isFetching} className="text-[12px] px-2 py-1 shrink-0">
              {modelsQ.isFetching ? i18nT('components.agentSelector.retrying') : i18nT('components.agentSelector.retry')}
            </Btn>
          </div>
        )}
      </div>
      <div className="flex flex-col sm:flex-row gap-2">
        <div className="flex flex-1 flex-col gap-0.5 text-[12px] text-muted">
          {i18nT('pages.settings.chatPanel.session_favorites_effort')}
          <SimpleSelect
            options={effortOptions}
            optionLabels={effortOptions.map(effortLabel)}
            value={favorite.reasoning_effort}
            onChange={v => set('reasoning_effort', v)}
            disabled={busy || (!effortApplies && !favorite.reasoning_effort)}
            aria-label={i18nT('pages.settings.chatPanel.session_favorites_effort')}
          />
          <FieldHint message={effortApplies ? '' : i18nT('pages.membersPage.profile_worker_no_effort_hint')} />
        </div>
        <div className="flex flex-1 flex-col gap-0.5 text-[12px] text-muted">
          {i18nT('pages.settings.chatPanel.session_favorites_memory_mode')}
          <SimpleSelect
            options={FAVORITE_MEMORY_MODES}
            optionLabels={favoriteMemoryModeLabels()}
            value={favorite.memory_mode}
            onChange={v => set('memory_mode', v as FavoriteMemoryMode)}
            disabled={busy}
            aria-label={i18nT('pages.settings.chatPanel.session_favorites_memory_mode')}
          />
        </div>
      </div>
      <FieldHint message={empty ? i18nT('pages.settings.chatPanel.session_favorites_sets_nothing') : ''} />
      <div className="flex gap-1.5">
        <Btn primary onClick={onSave} disabled={busy || empty || effortIgnored} busy={saving} data-testid="session-favorite-save">
          {i18nT('pages.settings.chatPanel.session_favorites_save')}
        </Btn>
        <Btn onClick={onCancel} disabled={saving}>
          {i18nT('pages.settings.chatPanel.session_favorites_cancel')}
        </Btn>
      </div>
    </div>
  )
}

export function SessionFavoritesEditor({ label, hint, favorites, onSave, loaded }: {
  label: string
  hint?: string
  favorites: readonly SessionFavorite[]
  /** Persist a change: the page reads the list as saved now, applies *change* to it
   *  and writes the result. Rejects with a failed read or the server's refusal.
   *  *shown* says whether this editor is still on screen to report a failure
   *  itself, so the page reports it only once this editor is gone. */
  onSave: (change: (saved: SessionFavorite[]) => SessionFavorite[], shown: () => boolean) => Promise<unknown>
  loaded: boolean
}) {
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const inRouter = useInRouterContext()
  const [draft, setDraft] = useState<Draft | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const saveErrorId = useId()

  // Every change is applied to the list as saved when it is written, never to
  // the list this page shows: another tab may have added, moved or removed a
  // favorite since, and a whole-list write built from the shown copy would undo
  // that. A row is found there again by value (`findRow`), which is exact
  // because the list holds each favorite once (`withoutRepeats`).
  const save = async (change: (saved: SessionFavorite[]) => SessionFavorite[]) => {
    setSaving(true)
    setSaveError('')
    try {
      await onSave(saved => withoutRepeats(change(saved)), () => mounted.current)
      return true
    } catch (err) {
      setSaveError(errMessage(err) || i18nT('pages.settings.chatPanel.session_favorites_save_failed'))
      return false
    } finally {
      setSaving(false)
    }
  }
  // A move puts the row past the neighbour this page shows, wherever that
  // neighbour is now, so a row another tab put between them stays out of the
  // way. With that neighbour gone, the row moves one place.
  const move = (i: number, by: -1 | 1) => {
    const original = favorites[i]
    const neighbour = favorites[i + by]
    void save(saved => {
      const at = findRow(saved, i, original)
      if (at === null) return saved
      const nb = neighbour ? findRow(saved, i + by, neighbour) : null
      const next = [...saved]
      const [row] = next.splice(at, 1)
      if (nb === null) {
        if (at + by < 0 || at + by > next.length) return saved
        next.splice(at + by, 0, row)
        return next
      }
      const nbAfter = nb > at ? nb - 1 : nb
      next.splice(by < 0 ? nbAfter : nbAfter + 1, 0, row)
      return next
    })
  }
  const remove = (i: number) => {
    const original = favorites[i]
    void save(saved => {
      const at = findRow(saved, i, original)
      return at === null ? saved : saved.filter((_, j) => j !== at)
    })
  }
  const commitDraft = async () => {
    if (!draft) return
    const favorite = { ...draft.favorite, label: draft.favorite.label.trim() }
    // The list can change under an open form (another tab), so the edit is
    // written where its row is now, never by the position it had when the
    // form opened.
    const ok = await save(saved => {
      const at = editTarget(draft, saved)
      return at === null ? [...saved, favorite] : saved.map((f, j) => (j === at ? favorite : f))
    })
    if (ok) setDraft(null)
  }

  const busy = !loaded || saving
  const full = favorites.length >= SESSION_FAVORITES_MAX
  const body = (
    <div className="flex flex-col gap-1.5" data-testid="session-favorites-editor">
      {loaded && favorites.length === 0 && !draft && (
        <div className="text-[12px] text-muted">{i18nT('pages.settings.chatPanel.session_favorites_empty')}</div>
      )}
      {favorites.length > 0 && (
        <FavoriteRows
          favorites={favorites}
          // One change at a time: the list holds still while a form is open.
          busy={busy || draft !== null}
          onMove={move}
          onEdit={i => setDraft({ index: i, original: favorites[i], favorite: { ...favorites[i] } })}
          onRemove={remove}
        />
      )}
      {inRouter && <FavoriteFormParams unavailable={full || draft !== null} waiting={!loaded && draft === null} onOpen={setDraft} />}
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
      {/* No hand-off: while the form is open, it holds an unsaved favorite, and
          leaving the page to ask the agent would discard it. With no form open
          (a move or a remove failed), nothing is lost, so the hand-off shows. */}
      <ErrorNotice id={saveErrorId} variant="inline" message={saveError} askAgent={!draft} />
    </div>
  )
  return <SettingsField label={label} hint={hint} configKey="dashboard.session_favorites">{body}</SettingsField>
}
