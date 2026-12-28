import { useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Check, Cloud, Globe, KeyRound, Laptop, Lock, Plus, RefreshCw, Settings2 } from 'lucide-react'
import { Link } from 'react-router-dom'
import { api } from '../../api/client'
import { frontUntilRead } from '../../api/readGate'
import { providerFailureLines } from '../../components/DiscoverySearchBar'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import { stripMd } from '../../components/notifications/notifMeta'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'
import { Btn, ContentSkeleton, SearchInput } from '../../components/ui'
import { useConnectionsUiEnabled } from '../../hooks/useConnectionsUi'
import { useDebouncedValue } from '../../hooks/useDebouncedValue'
import { i18nT } from '../../i18n/t'
import type { DiscoveredMcpServer } from '../../types'
import { connectionCardHref } from '../connections/connectionsLinks'
import ProviderLogo, { PROVIDER_LOGO_SLUGS } from '../connections/ProviderLogo'
import { CONNECTION_PROVIDERS } from '../connections/registry'
import McpAddServerDialog, { type McpAddOutcome } from './McpAddServerDialog'
import McpSourcesDialog from './McpSourcesDialog'

/** Below this the gateway does not search, so the starting list stays. */
const MIN_QUERY = 2
const PAGE = 50
const ALL = 'all'
const OFFICIAL = 'official'

const chipClass = (on: boolean) => `cursor-pointer rounded-full border px-3 py-1 text-[13px] transition-colors focus-ring ${on ? 'border-accent bg-accent-subtle text-accent' : 'border-border bg-transparent text-text hover:border-border-strong hover:bg-bg-hover'}`

function StoreIcon({ slug, remote }: { slug: string; remote: boolean }) {
  return (
    <span aria-hidden="true" className="grid h-9 w-9 shrink-0 place-items-center rounded-lg border border-border bg-bg-elevated text-text-strong">
      {PROVIDER_LOGO_SLUGS.includes(slug) ? <ProviderLogo slug={slug} size={18} /> : remote ? <Globe size={18} /> : <Laptop size={18} />}
    </span>
  )
}

const slugOf = (s: DiscoveredMcpServer) => (s.title || s.name).toLowerCase().replace(/[-_ ]?(mcp|server|mcp server)$/i, '').trim()
/** Nothing of it runs here. An entry that also offers a package is installed as one. */
const onlyRemote = (s: DiscoveredMcpServer) => s.methods.length === 1 && s.methods[0] === 'url'
const iconOf = (s: DiscoveredMcpServer) => <StoreIcon slug={slugOf(s)} remote={onlyRemote(s)} />

function Tag({ icon, children }: { icon: React.ReactNode; children: React.ReactNode }) {
  return <span className="inline-flex items-center gap-1 text-[12px] text-muted">{icon}{children}</span>
}

function StoreCard({ server: s, showSource, onAdd }: { server: DiscoveredMcpServer; showSource: boolean; onAdd: () => void }) {
  const name = s.title || s.name
  return (
    <li data-testid="mcp-store-card" data-id={s.id} className={`flex flex-col gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-border-strong ${s.blocked ? 'opacity-70' : ''}`}>
      <div className="flex items-center gap-3">
        {iconOf(s)}
        <div className="min-w-0 flex-1">
          <div className="truncate text-[14px] font-semibold text-text-strong" title={name}>{name}</div>
          {/* The registry id names the publisher, which a title cannot be trusted to. */}
          <div className="truncate text-[12px] text-muted" title={s.id}>{s.id}</div>
        </div>
        {s.blocked
          ? <span className="inline-flex shrink-0 items-center gap-1 text-[12px] text-muted" title={s.blocked}><Lock size={12} aria-hidden="true" /> {i18nT('pages.mcpServers.status_blocked')}</span>
          : s.installed
            ? <span className="inline-flex shrink-0 items-center gap-1 text-[12px] text-ok-text"><Check size={13} aria-hidden="true" /> {i18nT('pages.mcpServers.added')}</span>
            : <Btn aria-label={i18nT('pages.mcpServers.add_title', { name })} onClick={onAdd}><Plus size={13} /> {i18nT('pages.mcpServers.add')}</Btn>}
      </div>
      {s.description && <p className="m-0 line-clamp-3 flex-1 text-[13px] leading-snug text-text [overflow-wrap:anywhere]">{stripMd(s.description)}</p>}
      <div className="mt-auto flex flex-wrap items-center gap-x-3 gap-y-1">
        {s.methods.length > 0 && (onlyRemote(s)
          ? <Tag icon={<Cloud size={12} aria-hidden="true" />}>{i18nT('pages.mcpServers.tag_remote')}</Tag>
          : <Tag icon={<Laptop size={12} aria-hidden="true" />}>{i18nT('pages.mcpServers.tag_local')}</Tag>)}
        {showSource && <span className="text-[12px] text-muted">{s.display_provider}</span>}
        {s.deprecated && <span className="text-[12px] text-warn-text">{i18nT('pages.mcpServers.tag_deprecated')}</span>}
      </div>
    </li>
  )
}

/**
 * Browse: one search over every source, and the sources themselves. A service
 * Connections already covers is not offered as a server here; searching for it
 * shows the way to it.
 */
export default function McpBrowse({ askAgent = true, onAdded }: { askAgent?: boolean; onAdded: (name: string, outcome: McpAddOutcome) => void }) {
  const connectionsUi = useConnectionsUiEnabled()
  const [query, setQuery] = useState('')
  const [picked, setPicked] = useState(ALL)
  const [adding, setAdding] = useState<DiscoveredMcpServer | null>(null)
  const [managing, setManaging] = useState(false)
  const q = useDebouncedValue(query.trim(), 300)
  const searching = q.length >= MIN_QUERY

  const sourcesQ = useQuery({ queryKey: ['mcp-sources'], queryFn: ctx => frontUntilRead(ctx, () => api.mcpSources()) })
  const sources = sourcesQ.data?.sources ?? []
  const usable = sources.filter(s => s.enabled && s.status !== 'blocked' && s.status !== 'needs_key')
  // Popular lists servers of the official registry, so a lone other source opens on its own list.
  const only = usable.length === 1 && usable[0].id !== OFFICIAL ? usable[0].id : ALL
  // A source turned off or removed in the dialog falls back to all of them.
  const source = usable.some(s => s.id === picked) ? picked : only

  const found = useQuery({
    queryKey: ['mcp-discover', searching ? q : '', source],
    queryFn: ctx => frontUntilRead(ctx, () => {
      if (searching) return api.mcpDiscover(q, { limit: PAGE, ...(source === ALL ? {} : { provider: source }) })
      return source === ALL ? api.mcpDiscover('', { featured: true }) : api.mcpDiscover('', { provider: source, limit: PAGE })
    }),
    placeholderData: keepPreviousData,
    retry: false,
    staleTime: 30_000,
  })
  const failures = providerFailureLines(found.data?.provider_outcomes ?? [])
  const all = found.data?.results ?? []
  const covered = new Set(all.map(s => s.connection))
  const connections = connectionsUi
    ? CONNECTION_PROVIDERS.filter(p => covered.has(p.slug) || (searching && source === ALL && p.name.toLowerCase().includes(q.toLowerCase())))
    : []
  const results = all.filter(s => !(connectionsUi && s.connection))
  const stale = found.isPlaceholderData || query.trim() !== q

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <SearchInput className="w-full min-w-0 sm:w-[360px]" placeholder={i18nT('pages.mcpServers.browse_search')} aria-label={i18nT('pages.mcpServers.browse_search')} value={query} onChange={e => setQuery(e.target.value)} />
        <Btn className="sm:ml-auto" onClick={() => setManaging(true)}><Settings2 size={13} /> {i18nT('pages.mcpServers.sources')}</Btn>
      </div>
      {usable.length > 1 && (
        <RadioChipGroup ariaLabel={i18nT('pages.mcpServers.sources')} className="mb-4 flex flex-wrap gap-2">
          {[{ id: ALL, name: i18nT('pages.mcpServers.source_all') }, ...usable].map(s => (
            <Btn key={s.id} type="button" {...radioChip(source === s.id)} onClick={() => setPicked(s.id)} className={chipClass(source === s.id)}>{s.name}</Btn>
          ))}
        </RadioChipGroup>
      )}
      {found.error && <ErrorNotice className="mb-4" message={found.error instanceof Error ? found.error.message : i18nT('pages.mcpServers.browse_failed')} askAgent={askAgent} testId="mcp-browse-error" />}
      {(failures.length > 0) && (
        <div className="mb-4 flex flex-wrap items-center gap-3">
          <ErrorNotice variant="inline" className="min-w-0 flex-1" message={failures.join(' ')} askAgent={askAgent} testId="mcp-browse-source-error" />
          <HiddenWhileWaiting message={failures.join(' ')}>
            <Btn onClick={() => { void found.refetch() }} disabled={found.isFetching}><RefreshCw size={13} className={found.isFetching ? 'animate-spin motion-reduce:animate-none' : ''} /> {i18nT('pages.mcpServers.try_again')}</Btn>
          </HiddenWhileWaiting>
        </div>
      )}
      {found.isLoading ? <ContentSkeleton rows={6} /> : (
        <>
          {!searching && source === ALL && results.length + connections.length > 0 && <h3 className="mb-2 mt-0 px-1 text-[13px] font-semibold text-text-strong">{i18nT('pages.mcpServers.popular')}</h3>}
          <ul aria-busy={stale} className={`m-0 grid list-none grid-cols-[repeat(auto-fill,minmax(min(100%,280px),1fr))] gap-3 p-0 transition-opacity ${stale ? 'opacity-60' : ''}`}>
            {connections.map(p => (
              <li key={p.slug} data-testid="mcp-store-connection" className="flex items-center gap-3 rounded-xl border border-border bg-card p-4">
                <StoreIcon slug={p.slug} remote />
                <span className="min-w-0 flex-1 truncate text-[14px] font-semibold text-text-strong">{p.name}</span>
                <Link to={connectionCardHref(p.slug)} className="shrink-0 text-[13px] text-accent hover:underline">{i18nT('pages.mcpServers.open_in_connections')}</Link>
              </li>
            ))}
            {results.map(s => <StoreCard key={`${s.provider}:${s.id}`} server={s} showSource={source === ALL && usable.length > 1} onAdd={() => setAdding(s)} />)}
          </ul>
          {!stale && !found.error && results.length === 0 && connections.length === 0 && failures.length === 0 && (
            <p className="px-1 py-4 text-[13px] text-muted" role="status">{searching ? i18nT('pages.mcpServers.browse_none', { query: q }) : i18nT('pages.mcpServers.browse_empty')}</p>
          )}
        </>
      )}
      <McpAddServerDialog server={adding} icon={adding ? iconOf(adding) : <KeyRound size={18} />} askAgent={askAgent} onClose={() => setAdding(null)} onAdded={onAdded} />
      <McpSourcesDialog open={managing} sources={sources} loading={sourcesQ.isLoading} error={sourcesQ.error instanceof Error ? sourcesQ.error.message : null} askAgent={askAgent} onClose={() => setManaging(false)} />
    </>
  )
}
