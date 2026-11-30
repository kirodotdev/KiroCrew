import { useId, useState, type ReactNode } from 'react'
import { Zap, ChevronRight, TriangleAlert } from 'lucide-react'
import ErrorNotice, { ErrorNoticeMenuItem, type ErrorNoticeMenuItemComponent } from '../../components/ErrorNotice'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { mcpToolStatus, type McpToolStatus } from '../../lib/mcpLoadedTools'
import {
  mcpSessionExtraNoTools,
  mcpSessionExtraServers,
  mcpSessionFailureReason,
  mcpSessionGaveNoTools,
  mcpSessionHasReport,
  mcpSessionNeedsRestart,
  mcpSessionServerState,
  type McpSessionServerState,
  type McpUnusableHow,
  type McpUnusableServer,
} from '../../lib/mcpSessionReport'
import type { McpSessionReport } from '../../types'

export interface McpServerLite {
  name: string
  enabled?: boolean
}
export interface McpToolsInfo {
  tools?: string[]
  disabledTools?: string[]
}

/** Status dot styling per tool state (theme tokens only — no hardcoded color). */
export const DOT_CLASS: Record<McpToolStatus, string> = {
  active: 'bg-ok', // loaded this session
  deferred: 'bg-transparent border border-border', // hollow — spec not sent yet
  disabled: 'bg-muted', // turned off for this server
}
const STATUS_LABEL_KEY: Record<McpToolStatus, string> = {
  active: 'pages.chatPage.tool_status_loaded',
  deferred: 'pages.chatPage.tool_status_deferred',
  disabled: 'pages.chatPage.tool_status_disabled',
}

/**
 * Per-server indicator for what THIS session reported.
 *
 * A RING, where the tool dots are filled circles: the two vocabularies share
 * this panel and colour is already spent on state, so shape has to carry which
 * question a mark answers. Without that, "loaded this session" and "started in
 * this session" are the same green dot and "deferred" and "no report yet" are
 * the same hollow one — four labels, two marks, and a reader cannot tell which
 * legend governs which row.
 *
 * `no_report` is dashed rather than solid because it means "not known", not "a
 * reported absence" — the drain is time bounded and a late frame still arrives.
 */
export const SESSION_DOT_CLASS: Record<McpSessionServerState, string> = {
  started: 'border-2 border-ok',
  failed: 'border-2 border-danger',
  awaiting_auth: 'border-2 border-warn',
  no_report: 'border border-dashed border-muted',
}
const SESSION_LABEL_KEY: Record<McpSessionServerState, string> = {
  started: 'pages.chatPage.mcp_session_started',
  failed: 'pages.chatPage.mcp_session_failed',
  awaiting_auth: 'pages.chatPage.mcp_session_awaiting_auth',
  no_report: 'pages.chatPage.mcp_session_no_report',
}
const UNUSABLE_LABEL_KEY: Record<McpUnusableHow, string> = {
  signed_out: 'pages.chatPage.mcp_worker_signed_out',
  failed: 'pages.chatPage.mcp_worker_failed',
  awaiting_auth: 'pages.chatPage.mcp_worker_awaiting_auth',
  no_tools: 'pages.chatPage.mcp_worker_no_tools',
}

/**
 * The chat session-options dropdown's MCP view: a "MCP Servers (n/m enabled)" header,
 * the Tool Search mode line, and an expandable per-server list.
 *
 * TWO different facts are on screen, and keeping them distinguishable is the
 * point. The server LIST and its enabled flags are configuration — the agent
 * spec on disk, from `/api/mcp/active` — so they describe the host, not this
 * session. `sessionReport` is the session's own answer, published by the backend
 * from the registration frames its ACP session actually received; when it is
 * present each server's leading dot shows that instead. A server with no report
 * renders as UNREPORTED, never as absent: the backend's drain is time bounded
 * and a late frame still arrives, so claiming absence here would reintroduce the
 * false authority this split exists to remove.
 *
 * The tool rows' loaded/deferred/disabled dot is a third thing again — a
 * client-side approximation derived from the tool_search results and MCP tool
 * calls in the messages this tab holds (see deriveLoadedMcpTools).
 */
export default function McpToolsPanel({
  servers,
  toolsByServer,
  loaded,
  toolSearchOn,
  loading,
  sessionReport,
  workerUnusable = [],
  menuItem,
  renderSignIn,
}: {
  servers: McpServerLite[]
  toolsByServer: Record<string, McpToolsInfo>
  loaded: Set<string>
  toolSearchOn: boolean
  loading: boolean
  sessionReport?: McpSessionReport | null
  /** A Bot chat's worker sessions' servers they could not use (`mcpUnusableServers`). */
  workerUnusable?: McpUnusableServer[]
  /** The host menu's item, for the worker notice's sibling hand-off; absent outside a menu. */
  menuItem?: ErrorNoticeMenuItemComponent
  /** The control that starts the sign-in of a server this session reports
   *  waiting for one, drawn by the host (the chat menu draws a menu item, so the
   *  keyboard reaches it). Drawn only where the report says a message naming the
   *  server starts it (`sign_in_by_name`). */
  renderSignIn?: (name: string) => ReactNode
}) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const toggle = (name: string) =>
    setExpanded(prev => {
      const next = new Set(prev)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })

  const enabledCount = servers.filter(s => s.enabled !== false).length
  const hasSessionReport = mcpSessionHasReport(sessionReport)
  const extraServers = hasSessionReport
    ? mcpSessionExtraServers(servers.map(s => s.name), sessionReport)
    : []
  // A server the session waits on that the configured list does not hold (one
  // the session got at spawn) still gets its Sign in row, outside the count.
  const configuredNames = new Set(servers.map(s => s.name))
  const extraAwaitingAuth = renderSignIn && !loading && sessionReport?.sign_in_by_name === true
    ? [...new Set(sessionReport.awaiting_auth ?? [])].filter(name => !configuredNames.has(name))
    : []
  const extraNoTools = hasSessionReport
    ? mcpSessionExtraNoTools(servers.map(s => s.name), sessionReport)
    : []
  const workerNoticeId = useId()
  const workerLine = (list: McpUnusableServer[]) =>
    i18nT('pages.chatPage.mcp_worker_unusable', {
      names: fmtList(
        list.map(u =>
          i18nT('pages.chatPage.mcp_worker_unusable_item', { name: u.name, how: i18nT(UNUSABLE_LABEL_KEY[u.how]) }),
        ),
        { style: 'narrow' },
      ),
    })
  // Waiting for authorization has not failed, so it is status, not an error.
  const workerFailed = workerUnusable.filter(u => u.how !== 'awaiting_auth')
  const workerWaiting = workerUnusable.filter(u => u.how === 'awaiting_auth')
  const workerMessage = workerLine(workerFailed)
  // Names past the report's cap are counted, not listed: say how many.
  const noToolsOmitted = sessionReport?.no_tools_omitted ?? 0

  return (
    <div>
      <div className="text-[11px] uppercase tracking-wider text-muted font-semibold mb-1.5">
        {/* McpInfoButton's header key, so both MCP views word the count the
            same way: it counts enabled entries, not connected ones. */}
        {servers.length > 0
          ? i18nT('pages.chat.mcpInfoButton.mcp_servers_count', { count: enabledCount, total: servers.length })
          : i18nT('pages.chatPage.mcp_servers_2')}
      </div>
      <div className="flex items-center gap-1.5 text-[11px] mb-0.5">
        <Zap size={11} className={toolSearchOn ? 'text-ok' : 'text-muted'} />
        <span className={`font-medium ${toolSearchOn ? 'text-ok' : 'text-muted'}`}>
          {toolSearchOn ? i18nT('pages.chatPage.tool_search_deferred') : i18nT('pages.chatPage.tool_search_full')}
        </span>
      </div>
      <div className="text-[11px] text-muted mb-2 leading-snug">
        {toolSearchOn ? i18nT('pages.chatPage.tool_search_deferred_hint') : i18nT('pages.chatPage.tool_search_full_hint')}
      </div>
      {!loading && servers.length > 0 && (
        <div className="flex items-center gap-2.5 flex-wrap text-[10px] text-muted mb-2">
          <span className="inline-flex items-center gap-1">
            <span className={`w-1.5 h-1.5 rounded-full ${DOT_CLASS.active}`} />
            {i18nT('pages.chatPage.tool_status_loaded')}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className={`w-1.5 h-1.5 rounded-full ${DOT_CLASS.deferred}`} />
            {i18nT('pages.chatPage.tool_status_deferred')}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className={`w-1.5 h-1.5 rounded-full ${DOT_CLASS.disabled}`} />
            {i18nT('pages.chatPage.tool_status_disabled')}
          </span>
        </div>
      )}
      {!loading && servers.length > 0 && (hasSessionReport || enabledCount > 0) && (
        // The tool rows' dots and the server rows' dots share a shape but not a
        // vocabulary, so the tool legend alone would invite reading a server dot
        // as a tool state. No `title` on these swatches: the per-server dot owns
        // that, and duplicating it would make the tooltip ambiguous.
        //
        // With no report, only an enabled row draws a session mark, and it is
        // always `no_report`. So the legend shows when such a row exists and
        // lists that state alone: the other three would read as though a report
        // had ruled them out. Each swatch takes the size the rows draw it at.
        <div className="flex items-center gap-2.5 flex-wrap text-[10px] text-muted mb-2">
          {(hasSessionReport
            ? (['started', 'failed', 'awaiting_auth', 'no_report'] as McpSessionServerState[])
            : (['no_report'] as McpSessionServerState[])
          ).map(st => (
            <span key={st} className="inline-flex items-center gap-1">
              <span
                className={`${hasSessionReport ? 'w-2 h-2' : 'w-1.5 h-1.5'} rounded-full ${SESSION_DOT_CLASS[st]}`}
              />
              {i18nT(SESSION_LABEL_KEY[st])}
            </span>
          ))}
        </div>
      )}
      {loading ? (
        <div className="text-muted text-[12px] italic">{i18nT('pages.chatPage.loading')}</div>
      ) : (
        servers.map(s => {
          const info = toolsByServer[s.name] || {}
          const tools = info.tools || []
          const isOpen = expanded.has(s.name)
          const enabledTools = tools.filter(t => !(info.disabledTools || []).includes(t))
          const totalLoadable = enabledTools.length
          const loadedN = toolSearchOn
            ? enabledTools.filter(
                t => mcpToolStatus(s.name, t, { loaded, disabledTools: info.disabledTools, toolSearchOn }) === 'active',
              ).length
            : totalLoadable
          const serverDim = s.enabled === false
          const sessionState = mcpSessionServerState(s.name, sessionReport)
          const sessionReason = mcpSessionFailureReason(s.name, sessionReport)
          const sessionLabel = i18nT(SESSION_LABEL_KEY[sessionState])
          const gaveNoTools = hasSessionReport && mcpSessionGaveNoTools(s.name, sessionReport)
          const needsRestart = hasSessionReport && mcpSessionNeedsRestart(s.name, sessionReport)
          const canSignIn = !!renderSignIn && sessionState === 'awaiting_auth' && sessionReport?.sign_in_by_name === true
          // With a report in hand the mark answers "did this start HERE" and is
          // drawn as a ring. Without one the configured `enabled` flag is a read of
          // mcp.json, so painting it `ok` claimed a session nobody had measured.
          // The row's own opacity still carries disabled.
          const serverDotClass = hasSessionReport
            ? `w-2 h-2 ${SESSION_DOT_CLASS[sessionState]}`
            : `w-1.5 h-1.5 ${serverDim ? 'bg-muted' : SESSION_DOT_CLASS.no_report}`
          const toggleRow = () => {
            if (tools.length) toggle(s.name)
          }
          return (
            <div key={s.name} className={serverDim ? 'opacity-40' : ''}>
              <button
                type="button"
                tabIndex={0}
                onClick={e => {
                  e.preventDefault()
                  e.stopPropagation()
                  toggleRow()
                }}
                onKeyDown={e => {
                  // Radix menu roving-focus manages arrow keys; handle Enter/Space
                  // here so keyboard users can expand a server row.
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    e.stopPropagation()
                    toggleRow()
                  }
                }}
                className="w-full flex items-center gap-2 py-0.5 text-[12px] bg-transparent border-none p-0 text-left cursor-pointer"
                aria-expanded={tools.length ? isOpen : undefined}
              >
                <span
                  className={`rounded-full shrink-0 ${serverDotClass}`}
                  // With no report, `sessionState` is `no_report`, so the label
                  // names the dashed ring. A disabled row with no report stays
                  // untitled: its filled dot means "disabled", which a
                  // report-shaped caption would contradict.
                  title={
                    hasSessionReport
                      ? sessionReason
                        ? `${sessionLabel}: ${sessionReason}`
                        : sessionLabel
                      : serverDim
                        ? undefined
                        : sessionLabel
                  }
                />
                <code className="text-text flex-1 inline-flex items-center gap-1 min-w-0">
                  <span className="truncate">{s.name}</span>
                  {/* The ring stays "started" (the server did start), so the
                      problem needs its own mark on the name, where a reader
                      scanning the rows will see it. */}
                  {gaveNoTools && (
                    <TriangleAlert size={11} className="text-warn shrink-0" aria-hidden="true" />
                  )}
                </code>
                {totalLoadable > 0 && toolSearchOn && (
                  <span className="text-[10px] text-muted tabular-nums">
                    {loadedN}/{totalLoadable}
                  </span>
                )}
                {tools.length > 0 && (
                  <ChevronRight size={11} className={`text-muted transition-transform ${isOpen ? 'rotate-90' : ''}`} />
                )}
              </button>
              {/* A server that failed to start HERE is an error, not a legend
                  entry: the ring + tooltip alone left it invisible to keyboard
                  and touch users and to anyone not hovering. Rendered whether or
                  not the report carried a reason. Dropdown, no draft → hand-off on. */}
              {hasSessionReport && sessionState === 'failed' && (
                <div className="ml-3.5 mb-1">
                  <ErrorNotice
                    variant="inline"
                    message={sessionReason ? `${sessionLabel}: ${sessionReason}` : sessionLabel}
                    askAgent
                  />
                  {/* A credential-shaped failure is not final: a new session loads
                      the server once the credential works. Say so in body text,
                      not muted text: it is the row's one actionable line. */}
                  {needsRestart && (
                    <div role="status" className="mt-0.5 text-[11px] text-text leading-snug">
                      {i18nT('pages.chatPage.mcp_session_restart_to_load', { name: s.name })}
                    </div>
                  )}
                </div>
              )}
              {/* The notice row shows once per gateway run; this item stays while the server waits. */}
              {hasSessionReport && canSignIn && <div className="ml-3.5 mb-1">{renderSignIn?.(s.name)}</div>}
              {/* Started, yet gave this session no tools: most often a tool name
                  that clashes with another server's, which the backend resolves
                  by silently dropping one server's whole set. Text, not just a
                  colour, so it reads without hovering. */}
              {gaveNoTools && (
                <div role="status" className="ml-3.5 mb-1 text-[11px] text-warn leading-snug">
                  {i18nT('pages.chatPage.mcp_session_no_tools')}
                </div>
              )}
              {isOpen && (
                <div className="ml-3.5 mb-1 space-y-0.5">
                  {tools.length === 0 ? (
                    <div className="text-[11px] text-muted italic">{i18nT('pages.chatPage.no_tools')}</div>
                  ) : (
                    tools.map(t => {
                      const st = mcpToolStatus(s.name, t, {
                        loaded,
                        disabledTools: info.disabledTools,
                        toolSearchOn,
                      })
                      const textCls =
                        st === 'disabled'
                          ? 'text-muted line-through opacity-60'
                          : st === 'active'
                            ? 'text-text'
                            : 'text-muted'
                      return (
                        <div
                          key={t}
                          className={`flex items-center gap-1.5 text-[11px] font-mono ${textCls}`}
                          title={i18nT(STATUS_LABEL_KEY[st])}
                        >
                          <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${DOT_CLASS[st]}`} />
                          {t}
                        </div>
                      )
                    })
                  )}
                </div>
              )}
            </div>
          )
        })
      )}
      {extraAwaitingAuth.map(name => (
        <div key={name} className="mt-1 text-[12px]">
          <code className="text-text block truncate">{name}</code>
          <div className="ml-3.5 mb-1">{renderSignIn?.(name)}</div>
        </div>
      ))}
      {extraServers.length > 0 && (
        // Session truth the configured list structurally cannot show: the backend
        // starts the agent spec's own servers as well as the ones Kiro Crew
        // injects on the wire, so dropping these would leave the same blind spot
        // pointing the other way.
        //
        // Deliberately NOT gated on `loading`: the caller passes
        // `loading={servers.length === 0}`, which is also true when the host
        // simply has NO configured servers — so gating here hid a session's real
        // servers permanently in exactly the case where they are the only thing
        // there is to show.
        <div className="mt-2 pt-2 border-t border-border text-[10px] text-muted leading-snug">
          {i18nT('pages.chatPage.mcp_session_also_started', { names: fmtList(extraServers, { style: 'narrow' }) })}
        </div>
      )}
      {(extraNoTools.length > 0 || noToolsOmitted > 0) && (
        // A spec-declared server is often absent from the configured list, and
        // that is exactly the clash case, so it is named here instead of lost.
        <div role="status" className="mt-2 text-[11px] text-warn leading-snug">
          {i18nT('pages.chatPage.mcp_session_no_tools_also', {
            names: fmtList([...extraNoTools, ...(noToolsOmitted > 0 ? [`+${noToolsOmitted}`] : [])], { style: 'narrow' }),
          })}
        </div>
      )}
      {workerFailed.length > 0 && (
        // A Bot's own servers start only in its worker sessions, so this
        // session's report never names them: say which the workers could not use.
        // The chat still works, so partial. Inside the menu the hand-off is a
        // sibling menu item, which the menu's roving focus reaches; outside one
        // the notice carries it.
        <div data-testid="mcp-worker-unusable" className="mt-2">
          {menuItem ? (
            <>
              <ErrorNotice id={workerNoticeId} variant="inline" impact="partial" message={workerMessage} />
              <ErrorNoticeMenuItem Item={menuItem} message={workerMessage} describedBy={workerNoticeId} />
            </>
          ) : (
            <ErrorNotice variant="inline" impact="partial" message={workerMessage} askAgent />
          )}
        </div>
      )}
      {workerWaiting.length > 0 && (
        <div data-testid="mcp-worker-waiting" role="status" className="mt-2 text-[11px] text-warn leading-snug">
          {workerLine(workerWaiting)}
        </div>
      )}
    </div>
  )
}
