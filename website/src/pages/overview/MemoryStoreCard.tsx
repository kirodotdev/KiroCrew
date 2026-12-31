import { useQuery } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import { Brain } from 'lucide-react'
import { api } from '../../api/client'
import { retryPolicy } from '../../api/queryClient'
import { parseErrorCode } from '../../utils/errorReport'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import SimpleSelect from '../../components/SimpleSelect'
import CrewAvatar from '../../components/CrewAvatar'
import { crewDisplayName } from '../../components/AgentSelector'
import { isAssistantMember } from '../../lib/assistantMember'
import { fmtNumber, fmtDateTimeNumeric } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { MemoryStoreSummary } from '../../types'
import { queryReadFailed } from '../../utils/queryReadFailed'
import { useIsMobile } from '../../hooks/useIsMobile'

/**
 * The Memory tab's scope header: which memory store the page is reading, what is
 * in it, and the member that owns it.
 *
 * Also the owner of the store-scope vocabulary the sibling cards share — the
 * query keys, the retry policy, and {@link MemoryScopeNotice}. One module holds
 * them so a refusal reads identically on every card that can hit it.
 */

/** React Query key for the store listing. Its own resource, with no store
 *  parameter: `GET /api/memory/stores` enumerates every silo and is owner-gated
 *  unconditionally. */
export const MEMORY_STORES_KEY = ['memory-stores'] as const

export { MEMORY_QUERY_PREFIXES } from '../../api/memoryQueryKeys'

/** Statuses whose refusal is settled: the owner gate, an undeclared store name,
 *  and a lineage that has no facets. A retry cannot change any of those answers,
 *  it only delays the sentence the card is about to render. Everything else keeps
 *  the client's default ladder, which is what still buys the 429 tunnel retries. */
const SETTLED_REFUSAL_STATUSES: ReadonlySet<number> = new Set([400, 403, 404, 409])

const STORE_USERS_LINE = 'block truncate px-1 text-[11px] font-normal leading-4 text-muted'
/** The id of the phone's own row for the line, which the switcher names as its description. */
const STORE_USERS_ROW_ID = 'memory-store-users-row'
const STORE_USERS_PILL_ID = 'memory-store-users-pill'


/** Retry policy for every store-scoped memory query. */
export const memoryQueryRetry = (failureCount: number, error: unknown): boolean => {
  const status = (error as { status?: unknown } | null)?.status
  if (typeof status === 'number' && SETTLED_REFUSAL_STATUSES.has(status)) return false
  return retryPolicy(failureCount, error)
}

/** The machine-readable `code` a memory route put in its refusal body, if any.
 *  Read structurally rather than through `instanceof ApiError`, because the class
 *  identity does not survive a module mock that omits the export — and a helper
 *  that throws while rendering an error is worse than one that misses a code. */
export function memoryErrorCode(error: unknown): string | undefined {
  const body = (error as { body?: unknown } | null)?.body
  return parseErrorCode(typeof body === 'string' ? body : undefined)
}

/** The server's own sentence for a refusal. Backend strings have no catalog path,
 *  so this is rendered verbatim and is the fallback for a code this UI does not
 *  recognise — a blank card is the one outcome that must not happen. */
function serverMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? '')
}

/**
 * A readable line for a store-scoped read that was refused.
 *
 * Renders nothing when there is no error. The recognised codes get a sentence
 * that says what to DO; anything else falls through to the server's message, so
 * an unrecognised refusal still explains itself.
 */
export function MemoryScopeNotice({ error }: { error: unknown }) {
  if (!error) return null
  const code = memoryErrorCode(error)
  const title = code === 'owner_only' ? i18nT('pages.overview.memoryStoreCard.only_the_signed_in_dashboard_owner_can_address_a')
    : code === 'unknown_memory_store' ? i18nT('pages.overview.memoryStoreCard.this_install_does_not_declare_a_memory_store_by')
    : code === 'store_unavailable' ? i18nT('pages.overview.memoryStoreCard.this_store_is_declared_but_its_database_could_no') : undefined
  // No hand-off: these notices share a page with editable memory documents.
  return <ErrorNotice title={title} message={serverMessage(error)} />
}

/** The store listing, shared by every caller through React Query's key dedupe so
 *  the tab issues one request however many cards ask for the list. */
export function useMemoryStores(refreshOnMount = false) {
  return useQuery({
    queryKey: MEMORY_STORES_KEY,
    queryFn: () => api.memoryStores(),
    retry: memoryQueryRetry,
    // The page's scope header refreshes member avatars when returning from the
    // editor. Nested provenance/source consumers keep sharing the settled list.
    refetchOnMount: refreshOnMount ? 'always' : true,
  })
}

/** Stable empty listing, so a pending query does not hand consumers a fresh array
 *  identity on every render and re-run their effects. */
export const NO_MEMORY_STORES: readonly MemoryStoreSummary[] = []

/** The member identity is authoritative; directory names never seed a face. */
export function MemoryStoreAvatar({ summary, size = 24 }: { summary?: MemoryStoreSummary; size?: number }) {
  return summary?.owner_member && !summary.is_default
    ? <CrewAvatar seed={summary.owner_member} avatar={summary.owner_avatar} size={size} />
    // Global memory's own colour: a fixed tile hue, never the accent or a status tone (mock S2).
    : <span data-testid="global-memory-avatar" className="inline-flex shrink-0 items-center justify-center rounded-full text-[color:var(--tile-fg)]" style={{ width: size, height: size, background: 'var(--tile-blue)' }} aria-hidden="true"><Brain style={{ width: size * 0.62, height: size * 0.62 }} /></span>
}

/** A count the listing could not read comes back as `null`, which means "not
 *  known" and must never render as a zero — that would report an unreadable silo
 *  as an empty one. */
function CountValue({ value }: { value: number | null | undefined }) {
  if (value === null || value === undefined) {
    return <span className="text-muted">{i18nT('pages.overview.memoryStoreCard.unknown')}</span>
  }
  return <>{fmtNumber(value)}</>
}

/** The store's counts and backups: the store picker's summary line,
 *  and the Settings tab's store card on a bot's page. */
export function MemoryStoreStats({ selected }: { selected: MemoryStoreSummary }) {
  return (
    <div className="flex gap-4 items-center flex-wrap text-[13px]">
      <span className="text-muted">
        {selected.memory_version === 2 ? <Trans
          i18nKey="memoryV2.store_facts_rules"
          components={{ v: <span className="text-text"><CountValue value={selected.semantic_count} /></span> }}
        /> : <>{i18nT('pages.overview.vectorMemoryCard.semantic')} <span className="text-text"><CountValue value={selected.semantic_count} /></span></>}
      </span>
      <span className="text-muted">
        {selected.memory_version === 2 ? <Trans
          i18nKey="memoryV2.store_experiences"
          components={{ v: <span className="text-text"><CountValue value={selected.episodic_count} /></span> }}
        /> : <>{i18nT('pages.overview.vectorMemoryCard.episodic')} <span className="text-text"><CountValue value={selected.episodic_count} /></span></>}
      </span>
      <span className="text-muted">
        <Trans
          i18nKey="pages.overview.memoryStoreCard.backups"
          components={{ v: <span className="text-text"><CountValue value={selected.backup_count} /></span> }}
        />
      </span>
      {selected.newest_backup && (
        <span className="text-muted">
          <Trans
            i18nKey="pages.overview.memoryStoreCard.newest_backup"
            components={{ v: <span className="text-text">{fmtDateTimeNumeric(selected.newest_backup)}</span> }}
          />
        </span>
      )}
    </div>
  )
}

/** The one name a user reads for a store: "Global memory" for the shared store,
 *  the owning bot's display name for a bot's store, and the declared name for a
 *  store with no owner (a hand-declared store has no other name). */
export function storeDisplayName(summary: Pick<MemoryStoreSummary, 'name' | 'is_default' | 'owner_member' | 'owner_display_name'>): string {
  if (summary.is_default) return i18nT('memoryPage.global_memory')
  if (summary.owner_member) return crewDisplayName({ name: summary.owner_member, display_name: summary.owner_display_name })
  return summary.name
}

/** The owning bot's config key when another listed store shows the same name,
 *  so two bots that share a display name can be told apart; otherwise
 *  undefined. A bot whose name already is its key needs no suffix. It reads the
 *  whole store listing itself, so a list a caller narrowed (the copy dialog
 *  leaves out the page's own store) cannot hide the other bot of that name. */
export function useStoreNameKey(): (summary: MemoryStoreSummary) => string | undefined {
  const rows = useMemoryStores().data?.stores ?? NO_MEMORY_STORES
  return summary => {
    if (summary.is_default || !summary.owner_member) return undefined
    const name = storeDisplayName(summary)
    if (name === summary.owner_member) return undefined
    return rows.some(r => r.name !== summary.name && storeDisplayName(r) === name) ? summary.owner_member : undefined
  }
}

/** Who uses a store, for the one row that reads like another: the one bot
 *  that owns the store (its own chats, workers and schedules all run on it).
 *  Global memory gets no line: a bot of that name gets its key, and a bot
 *  named like it but for spacing keeps its own line, so the two rows differ
 *  without Global's.
 *  A store with no owner gets none either, because the listing cannot tell
 *  how many bots use it. */
export function storeUsersLine(summary: Pick<MemoryStoreSummary, 'name' | 'is_default' | 'owner_member' | 'owner_display_name'>): string | undefined {
  if (summary.is_default) return undefined
  // The first bot with no name of its own is shown under the generic "Bot" name
  // (crewDisplayName), so its line says "this bot" instead of repeating the word.
  if (summary.owner_member && isAssistantMember({ name: summary.owner_member }) && !summary.owner_display_name?.trim()) return i18nT('memoryPage.this_bot_users')
  if (summary.owner_member) return i18nT('memoryPage.bot_users', { name: storeDisplayName(summary) })
  return undefined
}

/** A store's name, with its bot's config key after it in muted text when
 *  another listed store shows the same name. `showKey={false}` leaves the key
 *  out where the name needs all the room (the phone's switcher pill). */
export function StoreName({ summary, showKey = true }: { summary: MemoryStoreSummary; showKey?: boolean }) {
  const nameKey = useStoreNameKey()
  const key = showKey ? nameKey(summary) : undefined
  return <>{storeDisplayName(summary)}{key && <span className="font-normal text-muted"> {key}</span>}</>
}

/** Where a translated sentence holds the store's name: a private-use character no
 *  catalog value contains, which the translator puts back as given. */
const STORE_NAME_SLOT = '\uE000'

/** A translated sentence that names another store, with that name drawn as
 *  {@link StoreName}, so two bots of one display name read apart here as in the
 *  picker. `render` returns the sentence with its name placeholder set to `slot`. */
export function StoreNameSentence({ render, summary }: { render: (slot: string) => string; summary: MemoryStoreSummary }) {
  const [before, after = ''] = render(STORE_NAME_SLOT).split(STORE_NAME_SLOT)
  return <>{before}<StoreName summary={summary} />{after}</>
}

/** The store listing and what a pick sends on the wire, shared by the switcher and its notices.
 *  `store` is the store every card on the page is reading; `''` means none is named, so the
 *  requests carry no `store=` and the gateway serves the global store. */
function useStorePicker(store: string, onStoreChange: (store: string) => void) {
  const stores = useMemoryStores(true)
  const rows = stores.data?.stores ?? NO_MEMORY_STORES
  // The store the caller ALREADY reads with no `store=` on the wire, named by the
  // gateway rather than inferred from a session header. The content routes
  // always serve the global store when the parameter is absent.
  const active = stores.data?.active ?? ''
  // What the picker DISPLAYS is `store` when one is named and the active store
  // otherwise. The two are deliberately not the same value; see `pick` below.
  const shown = store || active
  const selected = rows.find(s => s.name === shown)
  /** Translate a picked store into what goes ON THE WIRE.
   *
   * Picking the store the caller already reads sends NOTHING, and that is the
   * whole point of keeping the two apart. Sending `store=<active>` would be
   * semantically identical and behaviourally worse in two ways: the parameter's
   * presence takes the owner gate, so an install with no configured owner would
   * meet a refusal on a page that worked before; and it changes the value the
   * document cards are keyed on, which REMOUNTS them and silently discards a draft
   * the user had already typed — the save that follows then writes the stale
   * server copy back and reports success.
   *
   * Naming a different store still sends it and takes the owner gate.
   */
  const pick = (name: string) => onStoreChange(name === active ? '' : name)
  const nameKey = useStoreNameKey()
  // The picker names each store and nothing else. A store keeps its users line
  // only when another row reads the same, name and key together as the list
  // draws them (runs of spaces show as one): a bot whose name is its config key
  // beside a store with no owner declared under that name, or a bot named like
  // another bot's name and key. The open list and the closed control follow it alike.
  const rowText = (s: MemoryStoreSummary) => [storeDisplayName(s), nameKey(s)].filter(Boolean).join(' ').replace(/\s+/g, ' ').trim()
  const readsLikeAnother = (s: MemoryStoreSummary) => rows.some(r => r.name !== s.name && rowText(r) === rowText(s))
  // Never show a private directory name as the bot: a V2 store waits for its owner.
  const pending = !selected || (selected.memory_version === 2 && !selected.owner_member)
  const users = !selected || pending || !readsLikeAnother(selected) ? undefined : storeUsersLine(selected)
  return { stores, rows, shown, selected, pick, nameKey, readsLikeAnother, pending, users }
}

/** The memory page header's store switcher: the store's face, its short name
 *  (which opens the store picker), and who uses it only when that name reads
 *  like another store's. */
export function MemoryStoreSwitcher({ store, onStoreChange }: { store: string; onStoreChange: (store: string) => void }) {
  const { rows, shown, selected, pick, nameKey, readsLikeAnother, pending, users } = useStorePicker(store, onStoreChange)
  const name = pending || !selected ? i18nT('pages.overview.memoryTab.loading') : storeDisplayName(selected)
  // The whole pill is the picker's trigger: the face, the name, the chevron and the
  // padding all open the list, with one hover and focus state.
  const phone = useIsMobile()
  // On a phone the line leaves the pill for a row of its own (MemoryStoreUsersRow),
  // so the header row keeps its width for the name and the actions.
  const inPill = users && !phone
  const face = <span className="flex min-w-0 items-center gap-1.5 py-1 pl-1.5 text-left sm:gap-2.5 sm:pl-2.5">
    <MemoryStoreAvatar summary={pending ? undefined : selected} size={28} />
    <span className="min-w-0">
      {/* A phone wraps the name rather than cutting it, and drops the muted key first. */}
      <span data-testid="memory-store-name" className={phone ? 'block whitespace-normal px-1 [overflow-wrap:anywhere]' : 'block truncate px-1'}>{pending || !selected ? name : <StoreName summary={selected} showKey={!phone} />}</span>
      {/* Hidden from the trigger's own text: the switcher names it as its description, so it is read once. */}
      {inPill && <>{' '}<span id={STORE_USERS_PILL_ID} data-testid="memory-store-users" aria-hidden="true" className={STORE_USERS_LINE}>{users}</span></>}
    </span>
  </span>
  return (
    <div data-testid="memory-store-switcher" className="flex min-h-12 min-w-0 max-w-full cursor-pointer items-center rounded-lg border border-border bg-card transition-colors hover:bg-bg-hover focus-within:border-accent [&_*]:cursor-pointer">
      <div className="min-w-0 flex-1">
        <SimpleSelect
          aria-label={i18nT('pages.overview.memoryStoreCard.memory_store')}
          // The list's rows name the store only, so the switcher names the line
          // as its description wherever the line is drawn: its own row on a phone,
          // the pill elsewhere, on touch and pointer alike.
          aria-describedby={users ? (phone ? STORE_USERS_ROW_ID : STORE_USERS_PILL_ID) : undefined}
          title={selected ? storeDisplayName(selected) : undefined}
          variant="title"
          className="h-auto min-h-12 w-full"
          options={rows.map(s => s.name)}
          optionLabels={rows.map(storeDisplayName)}
          optionNotes={rows.map(nameKey)}
          optionSublines={rows.map(s => readsLikeAnother(s) ? storeUsersLine(s) : undefined)}
          optionIcons={rows.map(s => <MemoryStoreAvatar key={s.name} summary={s} />)}
          // The trigger hugs the short name, so the list sizes to its longest store
          // label instead (up to 22rem, then each row truncates with a tooltip).
          contentClassName="w-max min-w-[var(--radix-select-trigger-width)] max-w-[min(22rem,calc(100vw-2rem))]"
          triggerContent={face}
          triggerFallback={name}
          value={shown}
          onChange={pick}
          disabled={rows.length === 0}
        />
      </div>
    </div>
  )
}

/** On a phone, who uses the store when its row reads like another, on its own
 *  row under the header so it wraps instead of being cut. Hidden from screen
 *  readers: the switcher names it as its description. */
export function MemoryStoreUsersRow({ store }: { store: string }) {
  const phone = useIsMobile()
  const { users } = useStorePicker(store, () => {})
  if (!phone || !users) return null
  return <p id={STORE_USERS_ROW_ID} data-testid="memory-store-users-row" aria-hidden="true" className="m-0 text-[11px] leading-4 text-muted [overflow-wrap:anywhere]">{users}</p>
}

/** What the switcher's row cannot say: a refused or failed store list (with
 *  Retry), and a store whose database file cannot be read. */
export function MemoryStoreNotices({ store }: { store: string }) {
  const { stores, selected } = useStorePicker(store, () => {})
  return (
    <>
      <MemoryScopeNotice error={stores.error} />
      {queryReadFailed(stores) && selected && <Btn className="min-h-11 w-fit aria-disabled:opacity-30 aria-disabled:cursor-default" aria-disabled={stores.isFetching || undefined} onClick={() => { if (!stores.isFetching) void stores.refetch() }}>{i18nT('memoryV2.retry_identity')}</Btn>}
      {/* No hand-off: these notices share a page with editable memory documents. */}
      <ErrorNotice message={selected?.unavailable_reason && i18nT('pages.overview.memoryStoreCard.this_store_is_declared_but_its_database_could_no')} />
      {selected && !selected.exists && !selected.unavailable_reason && (
        <p className="text-[12px] leading-relaxed text-warn">
          {i18nT('pages.overview.memoryStoreCard.this_store_has_no_database_file_that_can_be_read')}
        </p>
      )}
    </>
  )
}
