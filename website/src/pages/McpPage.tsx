import { lazy, Suspense, useCallback, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { ChevronDown, Plus, Server, Share2, Store, SquareTerminal, X } from 'lucide-react'
import ErrorBoundary from '../components/ErrorBoundary'
import RestartButton from '../components/RestartButton'
import { Btn, ContentSkeleton, IconButton, PageHeader } from '../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../components/ui/dropdown-menu'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../components/ui/tabs'
import { useMenuOpensDialog } from '../hooks/useMenuOpensDialog'
import { i18nT } from '../i18n/t'
import { guideAnchor } from '../uiLocations/targetRegistry'
import { uiLocation } from '../uiLocations/uiLocation'
import { McpStagedEditsProvider, useMcpHandoffWouldLoseEdits } from './connections/mcpStagedEditsContext'
import type { McpAddOutcome } from './overview/McpAddServerDialog'
import McpOwnServerDialog from './overview/McpOwnServerDialog'
import McpTab from './overview/McpTab'
import { MCP_CHANGE_NOTE_ID } from './overview/mcpServerModel'
import { MCP_SERVER_PARAM } from './overview/useMcpRowHighlight'

/** Lazy: Browse and Sharing each read their own data and open less often. */
const McpBrowse = lazy(() => import('./overview/McpBrowse'))
const McpManagement = lazy(() => import('./settings/McpManagement').then(m => ({ default: m.McpManagement })))

/** `?view=` picks the view, the convention Customize's Skills tab already reads.
 *  Installed is the default and is written as no param. */
const VIEW_PARAM = 'view'
type McpPageView = 'installed' | 'browse' | 'sharing'

/**
 * MCP Servers: Installed (the servers and their details), Browse (add one from a
 * source) and Sharing (one copy of a server for every chat). Settings →
 * Connections & MCP and Customize → MCP Servers both show this page, so the two
 * are always the same. `embedded` drops the page header, since the panel around
 * it draws the title and does the scrolling.
 */
export default function McpPage({ embedded }: { embedded?: boolean } = {}) {
  const page = (
    <McpStagedEditsProvider>
      <ErrorBoundary><McpPageBody /></ErrorBoundary>
    </McpStagedEditsProvider>
  )
  if (embedded) return page
  return (
    <>
      <PageHeader title={i18nT('pages.mcpPage.title')} />
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-8 md:px-6">{page}</div>
    </>
  )
}

function McpPageBody() {
  const [params, setParams] = useSearchParams()
  const asked = params.get(VIEW_PARAM)
  const view: McpPageView = asked === 'sharing' || asked === 'browse' ? asked : 'installed'
  const [adding, setAdding] = useState(false)
  // Something was saved that a chat already open does not have.
  const [saved, setSaved] = useState(false)
  const onSaved = useCallback(() => setSaved(true), [])
  // The last change was saved, but the agent's own config did not get it: chats do not
  // have it, new ones neither. The list says so, and "Saved" waits.
  const [notApplied, setNotApplied] = useState(false)
  // Everything the last add saved: one paste can hold several servers, and the address
  // names only the one to open.
  const [added, setAdded] = useState<readonly string[]>([])
  const stagedEdits = useMcpHandoffWouldLoseEdits()
  const offerRestart = saved && !notApplied
  const queryClient = useQueryClient()
  const onRestarted = () => {
    setSaved(false)
    // The restart wrote the agent's config again: a save that was not in it is now, and a
    // program installed since is found.
    setNotApplied(false)
    void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
  }
  const { openerRef: addButton, rememberOpener, openLayer, onCloseAutoFocus } = useMenuOpensDialog()

  // A selector, not a stack: switching views replaces the history entry.
  const go = (next: McpPageView, server?: string) => setParams(prev => {
    const updated = new URLSearchParams(prev)
    if (next === 'installed') updated.delete(VIEW_PARAM)
    else updated.set(VIEW_PARAM, next)
    if (server) updated.set(MCP_SERVER_PARAM, server)
    return updated
  }, { replace: true })
  const showAdded = (names: string[], outcome: McpAddOutcome) => {
    setNotApplied(outcome === 'not_applied')
    if (outcome === 'done') onSaved()
    setAdded(names)
    go('installed', names[0])
  }

  return (
    <>
      <Tabs value={view} onValueChange={v => go(v as McpPageView)} layoutId="mcp-page-view" className="min-w-0">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <TabsList aria-label={i18nT('pages.mcpPage.title')}>
            <TabsTrigger value="installed">
              <Server size={14} />
              {/* On the label: the index and the guide need an element that takes the
                  markers as-is. One spread: the anchor's registering ref rides in as
                  the location's own. */}
              <span {...uiLocation('mcp.servers-view', guideAnchor('mcp.servers-tab').ref)} data-guide-anchor="mcp.servers-tab">{i18nT('pages.mcpServers.view_installed')}</span>
            </TabsTrigger>
            <TabsTrigger value="browse">
              <Store size={14} />
              <span {...uiLocation('mcp.add-server')}>{i18nT('pages.mcpServers.view_browse')}</span>
            </TabsTrigger>
            <TabsTrigger value="sharing">
              <Share2 size={14} />
              <span {...uiLocation('mcp.sharing-view')}>{i18nT('pages.mcpPage.view_sharing')}</span>
            </TabsTrigger>
          </TabsList>
          <DropdownMenu>
            <DropdownMenuTrigger asChild onPointerDown={rememberOpener} onKeyDown={rememberOpener} onClick={rememberOpener}>
              <Btn primary aria-describedby={view === 'sharing' ? undefined : MCP_CHANGE_NOTE_ID} {...uiLocation('mcp.add-custom', guideAnchor('mcp.add-custom').ref)} data-guide-anchor="mcp.add-custom"><Plus size={14} /> {i18nT('pages.mcpServers.add')} <ChevronDown size={13} /></Btn>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" onCloseAutoFocus={onCloseAutoFocus}>
              <DropdownMenuItem onSelect={() => go('browse')}><Store size={14} /> {i18nT('pages.mcpServers.add_find')}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => openLayer(() => setAdding(true))}><SquareTerminal size={14} /> {i18nT('pages.mcpServers.add_own')}</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
        {/* Before the act, not after it: each of the three restarts the shared process that
            runs the servers. Sharing has its own line for its own switches. */}
        {view !== 'sharing' && <p id={MCP_CHANGE_NOTE_ID} className="mb-4 mt-0 text-[12.5px] text-text">{i18nT('pages.mcpServers.change_restarts_chats')}</p>}
        {/* Mounted on the other views too (hidden): the list holds staged, unapplied
            switches in its own state. */}
        <TabsContent value="installed" guideScope="open:mcp.servers-view" className="min-w-0" forceMount hidden={view !== 'installed'}>
          <McpTab added={added} onSaved={onSaved} notApplied={notApplied} onNotApplied={setNotApplied} />
        </TabsContent>
        <TabsContent value="browse" className="min-w-0">
          <Suspense fallback={<ContentSkeleton rows={6} />}><McpBrowse askAgent={!stagedEdits} onAdded={(name, outcome) => showAdded([name], outcome)} /></Suspense>
        </TabsContent>
        <TabsContent value="sharing" className="min-w-0">
          {/* Where a server goes is this view's subject, and a Bot's worker gets one only
              from that Bot's own abilities (docs/architecture/agent-mcp-and-skill-reach.md). */}
          <p className="mb-3 mt-0 text-[12px] leading-snug text-muted">{i18nT('pages.mcpPage.bot_workers_note')}</p>
          <Suspense fallback={<ContentSkeleton rows={6} />}><McpManagement /></Suspense>
        </TabsContent>
      </Tabs>

      {/* A server reaches a chat that is already running only after its session is
          relaunched. The confirm says what restarts and what is kept. While switches
          are staged neither line shows: the bar would cover Apply, and a second Apply
          would read as the same one. */}
      {!stagedEdits && (
        <div
          role={offerRestart ? 'status' : undefined}
          data-testid={offerRestart ? 'mcp-restart-bar' : undefined}
          className={offerRestart
            ? 'sticky bottom-3 z-10 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent bg-bg-elevated px-4 py-3 shadow-lg'
            // Still here with nothing saved: a config file edited by hand needs it too.
            : 'mt-8 flex flex-wrap items-center justify-end gap-x-3 gap-y-1.5 border-t border-border pt-4'}
        >
          <span className={offerRestart ? 'text-[13px] text-text' : 'text-[12px] text-muted'}>{i18nT(offerRestart ? 'pages.mcpServers.saved_not_in_chats' : 'pages.mcpServers.restart_hint')}</span>
          <span className="flex items-center gap-2">
            {/* One button for both, so its "restarted" is still read when the bar goes. */}
            <RestartButton quiet={!offerRestart} onRestarted={onRestarted} />
            {offerRestart && <IconButton aria-label={i18nT('pages.mcpServers.later')} onClick={() => setSaved(false)}><X size={16} /></IconButton>}
          </span>
        </div>
      )}
      <McpOwnServerDialog open={adding} returnFocusTo={addButton} askAgent={!stagedEdits} onClose={() => setAdding(false)} onSaved={(names, applied, on) => showAdded(names, !applied ? 'not_applied' : on ? 'done' : 'off')} />
    </>
  )
}
