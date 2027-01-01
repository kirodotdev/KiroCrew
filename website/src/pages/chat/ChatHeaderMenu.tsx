import { useEffect, useId, useMemo, useState } from 'react'
import { offlineProps } from '../../utils/offline'
import { usePaneOnline } from '../../lib/offlineReading'
import type React from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, KeyRound, MessageSquarePlus, Plug, Rows2, Save } from 'lucide-react'

import { api } from '../../api/client'
import { sendTurn } from '../../chat-core/transport/sendTurn'
import { sendFailureCopy } from '../../chat-core/transport/receiptCopy'
import ErrorNotice, { ErrorNoticeMenuItem } from '../../components/ErrorNotice'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { announceSentIn } from '../../hooks/useTranscriptAnnouncement'
import SessionActionsMenu from '../../components/SessionActionsMenu'
import SearchMenuRow from '../../components/chatHistorySearch/SearchMenuRow'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { i18nT } from '../../i18n/t'
import { deriveLoadedMcpTools } from '../../lib/mcpLoadedTools'
import { useAppSelector } from '../../store'
import type { ChatMessage, McpServer } from '../../types'
import InitialPromptSubmenu from './InitialPromptSubmenu'
import McpToolsPanel from './McpToolsPanel'

const NO_MESSAGES: ChatMessage[] = []

/** The session header's dropdown: reveal, rename, auto-title, mode, the MCP
 *  servers and initial-prompt submenus and the rest of SessionActionsMenu. Header chrome, so it
 *  lives beside the page, not in the message-content module. */
export function ChatHeaderMenu({ activeSlot, agent, onReveal, onRename, onAutoTitle, mode, sidebarOnScreen, omitPopout, triggerLabel, newSessionHere, onSplitDown, memoryMode, onPromote, promoting, onOpenSearch, arrowClass = '' }: {
  /** Class of the trigger's arrow, which a host that holds this menu draws faint. */
  arrowClass?: string
  activeSlot: string | null; agent?: string; onReveal?: () => void; onRename?: () => void; onAutoTitle?: () => void; mode?: string
  /** Whether the sidebar (and its folder-order banner) is on screen -- see SessionActionsMenu. */
  sidebarOnScreen?: boolean
  /** See SessionActionsMenu: the phone bar's ⋯ menu owns the pop-out rows. */
  omitPopout?: boolean
  /** Phone single top bar: render the session TITLE inside the trigger, after
   *  the chevron as in the desktop header, so title and menu are one control
   *  (one tap target). Absent, the trigger is the bare chevron the desktop
   *  title row places beside its own rename control. */
  triggerLabel?: React.ReactNode
  /** Phone only: a first item that opens a sibling session in the on-screen
   *  session's folder. It lives in this menu, not beside it, because the phone
   *  bar's centre cell holds two controls (AUTOSDE `max-two-buttons-per-row`). */
  newSessionHere?: { label: string; disabled?: boolean; onSelect: () => void }
  /** Desktop only: start split view with the new pane below this session. The
   *  split view button already starts the side-by-side one, so this menu has no
   *  Split right row. The Split down row sits after Pop out to window, not at the
   *  top, so Rename and Pin keep their place. It lives in this menu, not beside the
   *  split view button, because that header group already holds three buttons (the
   *  `max-two-buttons-per-row` rule). Absent when split view is off or the session
   *  already belongs to a saved split. */
  onSplitDown?: () => void
  /** Slot's memory_mode; gates the "Keep this chat" item to incognito/temporary. */
  memoryMode?: string
  /** Promotes the ephemeral slot to persistent (confirmation dialog owned by the caller). */
  onPromote?: () => void
  /** A keep is in flight; the item is disabled so a double click makes one copy. */
  promoting?: boolean
  /** Desktop only: opens this chat's history search. A first row here, not a
   *  button in the title row, whose trailing group already holds its peers
   *  (`max-two-buttons-per-row`); the row names the find shortcut. */
  onOpenSearch?: () => void
}) {
  const paneOnline = usePaneOnline()
  // Controlled open state: lets the colour-swatch row (not a Radix menu item)
  // close the menu after a pick, via the onColorPicked hook passed below.
  const [open, setOpen] = useState(false)
  // Rename and Search each open a field that takes focus; the closing menu must
  // not take it back.
  const menuLayer = useMenuOpensDialog()
  // MCP server list is fetched lazily when its submenu opens (driven by the
  // Radix Sub's open state).
  const [mcpOpen, setMcpOpen] = useState(false)
  // The slot names the chat whose live session the server asks for its backend:
  // a backend that does not read mcp.json is not listed its servers. That answer
  // changes when the session starts, so every open asks again (`staleTime: 0`
  // opts out of the client's `Infinity` default, as McpInfoButton does).
  const serversQ = useQuery<{ name: string; enabled?: boolean }[]>({
    queryKey: ['mcp-servers', agent, activeSlot],
    queryFn: () => api.mcpActive(agent || undefined, activeSlot || undefined),
    enabled: mcpOpen,
    staleTime: 0,
  })
  const mcpServersErrorId = useId()
  // Closing the menu closes its MCP submenu too, so the next open of that
  // submenu enables the server read again and asks afresh.
  const onMenuOpenChange = (next: boolean) => {
    // Its rows (New chat, Rename, sign-in) write to the gateway, so an
    // embedded pane offline does not open the menu.
    if (next && !paneOnline) return
    setOpen(next)
    if (!next) {
      setMcpOpen(false)
      setSignInFailure('')
    }
  }
  // A menu left open as the pane goes offline closes, so none of its rows
  // can be picked while the gateway is unreachable.
  useEffect(() => {
    if (paneOnline) return
    setOpen(false)
    setMcpOpen(false)
  }, [paneOnline])
  // Tool Search mode for this session's MCP tools (shared ['kirocrewConfig']
  // cache). When on, tool specs are deferred (search-and-call), so every server
  // shows as connected but its tools load only when used; when off, every spec
  // is sent each turn. Explains the "why are they all loaded?" question.
  const { data: toolSearchOn = true } = useQuery<{ agent?: { tool_search?: boolean } }, Error, boolean>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    select: (c) => c.agent?.tool_search ?? true,
    enabled: mcpOpen,
  })
  // Per-tool loaded/deferred state is derived client-side (no endpoint): the
  // full server list carries each server's tool names + disabledTools, and the
  // "loaded this session" set comes from scanning this slot's tool_search
  // results and MCP tool calls in the chat store. See deriveLoadedMcpTools for
  // the caveats.
  const fullServersQ = useQuery<McpServer[]>({
    queryKey: ['mcp-servers-full'],
    queryFn: () => api.mcpServers(),
    enabled: mcpOpen,
    // Asked again on each open, like the active list above: a tool disabled on
    // the MCP Servers page meanwhile would otherwise keep its old count here.
    staleTime: 0,
  })
  // A failed re-ask of either list keeps the earlier answer in the cache; that
  // answer may be about a session or tools that have since changed, so a failure
  // shows no list at all.
  const mcpReadFailed = serversQ.isError || fullServersQ.isError
  const servers = mcpReadFailed ? [] : serversQ.data ?? []
  const fullServers = fullServersQ.data
  const toolsByServer = useMemo(
    () => Object.fromEntries((fullServers ?? []).map(s => [s.name, { tools: s.tools, disabledTools: s.disabledTools }])),
    [fullServers],
  )
  // Only the open MCP submenu draws this set. Closed, the selection is a constant,
  // so a streamed chunk neither re-renders this always-mounted menu nor rescans.
  const sessionMessages = useAppSelector(s => (mcpOpen ? s.chat.messages : NO_MESSAGES))
  const loadedTools = useMemo(() => deriveLoadedMcpTools(sessionMessages), [sessionMessages])
  // What this slot's session actually reported about its MCP servers. Pushed by
  // the gateway onto the same `slots` array the snapshot rehydrates, so it needs
  // no query of its own — and unlike the ['mcp-servers'] query above it is keyed
  // by SLOT, which is the whole point: that query answers a question about the
  // agent's configuration and this answers one about this session.
  const sessionReport = useAppSelector(
    s => (activeSlot ? s.dashboard.slots?.find(sl => sl.key === activeSlot)?.mcp_report : null) ?? null,
  )
  // Sign in sends the message that starts a waiting server's sign-in, as typed:
  // the gateway reads that ask only from a person's own message.
  const [signInPending, setSignInPending] = useState(false)
  const [signInFailure, setSignInFailure] = useState('')
  const signIn = (name: string) => {
    // A menu left open as the pane went offline: refuse before the send.
    if (!activeSlot || signInPending || !paneOnline) return
    setSignInPending(true)
    setSignInFailure('')
    // The gateway matches the server's name, not the words around it, so the
    // sentence is in the reader's language.
    const message = i18nT('pages.chatPage.mcp_sign_in_message', { name })
    // Spoken at the send, as the composer's own send is.
    announceSentIn(activeSlot, message)
    void sendTurn({ slot: activeSlot, message }).then(receipt => {
      setSignInPending(false)
      // A failed send is named in place and the item stays; any other answer closes the menu.
      if (receipt.status === 'refused' || receipt.status === 'transport-error') {
        setSignInFailure(sendFailureCopy(receipt.status === 'refused' ? receipt.reason : undefined, false))
      } else setOpen(false)
    })
  }
  const signInErrorId = useId()
  // A menu item, not a bare button: the menu's keyboard navigation reaches only
  // its own items. Selecting it keeps the menu open until the send is answered.
  const renderSignIn = (name: string) => (
    <DropdownMenuItem
      data-testid="mcp-session-sign-in"
      disabled={signInPending || !paneOnline}
      onSelect={event => {
        event.preventDefault()
        signIn(name)
      }}
    >
      <KeyRound size={13} className="shrink-0 text-muted" aria-hidden="true" />
      {i18nT('pages.overview.mcpTab.sign_in')}
      <span className="sr-only">{name}</span>
    </DropdownMenuItem>
  )

  return (
    <DropdownMenu open={open} onOpenChange={onMenuOpenChange}>
      <DropdownMenuTrigger asChild>
        {triggerLabel !== undefined ? (
          /* No aria-label here: the visible title IS the accessible name, and the
             menu's role is appended as sr-only text -- an aria-label would replace
             the title, which on the phone this trigger is the only copy of. */
          <button data-testid="session-title-menu" data-offline-readable="" data-chat-header-focus className="flex min-w-0 items-center gap-1 px-1 py-1 rounded-md text-text-strong cursor-pointer bg-transparent border-none transition-colors hover:bg-bg-hover" aria-haspopup="menu" {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.use_session_menus')))}>
            <ChevronDown size={16} className={`shrink-0 text-muted ${arrowClass}`} />
            <span className="session-header-title text-[15px] font-semibold truncate min-w-0">{triggerLabel}</span>
            <span className="sr-only">, {i18nT('pages.chatPage.session_options')}</span>
          </button>
        ) : (
          <button data-chat-header-focus className="px-0.5 py-1 rounded-md text-muted hover:text-text cursor-pointer bg-transparent border-none transition-all" aria-label={i18nT('pages.chatPage.session_options')} {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.use_session_menus')))}>
            <ChevronDown size={14} className={arrowClass} />
          </button>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="min-w-[180px]" onCloseAutoFocus={menuLayer.onCloseAutoFocus}>
        {newSessionHere && (
          <>
            <DropdownMenuItem data-testid="mobile-new-session-here" disabled={newSessionHere.disabled} onSelect={newSessionHere.onSelect}>
              <MessageSquarePlus size={13} className="shrink-0 text-muted" /> {newSessionHere.label}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
          </>
        )}
        {activeSlot && onOpenSearch && (
          <>
            <SearchMenuRow onSelect={() => menuLayer.openField(onOpenSearch)} testId="chat-header-search" />
            <DropdownMenuSeparator />
          </>
        )}
        {activeSlot && (
        <SessionActionsMenu
          variant="dropdown"
          slotKey={activeSlot}
          mode={mode}
          sidebarOnScreen={sidebarOnScreen}
          omitPopout={omitPopout}
          // MCP servers: stateful (lazy fetch gated on the sub's open state), so
          // it stays here as an info slot rather than a generic capability.
          // "Keep this chat" is likewise threaded in as an info slot rather
          // than a peer button in the title row: a header row holds at most
          // two peer action controls (max-two-buttons-per-row), and rename +
          // regenerate-title already claim both, so a third entry point goes
          // into this existing overflow menu instead of the row.
          infoSlots={[
            (memoryMode === 'incognito' || memoryMode === 'temporary') && onPromote && (
              <DropdownMenuItem key="promote" disabled={promoting} onSelect={() => { onPromote() }}>
                <Save size={13} className="shrink-0 text-muted" /> {i18nT('pages.chatPage.keep_this_chat')}
              </DropdownMenuItem>
            ),
            <DropdownMenuSub key="mcp" onOpenChange={setMcpOpen}>
              <DropdownMenuSubTrigger>
                <Plug size={13} className="shrink-0 text-muted" />
                <span className="flex-1">{i18nT('pages.chatPage.mcp_servers')}</span>
                <ChevronRight size={12} className="text-muted" />
              </DropdownMenuSubTrigger>
              {/* Intentional tighter cap composed via min() with the primitive's
                  available-height var: 340px keeps the MCP tools submenu compact
                  while preserving the viewport never-clip floor (a bare max-h
                  would override the primitive, since cn()'s tailwind-merge dedupes
                  max-h-*). overflow is left to the primitive. The width cap is
                  min()'d with the viewport too: on a phone the submenu opens
                  inside the menu, which adds its indent and padding, and a full
                  300px panel pushed that menu past a 320px screen. */}
              <DropdownMenuSubContent className="min-w-[240px] max-w-[min(300px,calc(100vw_-_2.5rem))] max-h-[min(340px,var(--radix-dropdown-menu-content-available-height))] px-3 py-2">
                <McpToolsPanel
                  servers={servers}
                  toolsByServer={toolsByServer}
                  loaded={loadedTools}
                  toolSearchOn={toolSearchOn}
                  loading={serversQ.isPending}
                  sessionReport={sessionReport}
                  renderSignIn={renderSignIn}
                  menuItem={DropdownMenuItem}
                />
                {signInFailure && (
                  <>
                    <ErrorNotice id={signInErrorId} variant="inline" className="mt-2" message={signInFailure} />
                    <ErrorNoticeMenuItem
                      Item={DropdownMenuItem}
                      message={signInFailure}
                      describedBy={signInErrorId}
                    />
                  </>
                )}
                {/* An answer with no servers says so, in McpInfoButton's words,
                    rather than leaving the heading over nothing. */}
                {serversQ.isSuccess && !mcpReadFailed && servers.length === 0 && (
                  <div className="text-muted text-[12px] italic">{i18nT('pages.chat.mcpInfoButton.none_loaded')}</div>
                )}
                {/* A refused read says so, with the hand-off as its own menu row,
                    instead of staying on "Loading". */}
                {mcpReadFailed && (
                  <>
                    <ErrorNotice
                      id={mcpServersErrorId}
                      variant="inline"
                      className="mt-2"
                      message={i18nT('pages.chat.mcpInfoButton.load_failed')}
                    />
                    <ErrorNoticeMenuItem
                      Item={DropdownMenuItem}
                      message={i18nT('pages.chat.mcpInfoButton.load_failed')}
                      describedBy={mcpServersErrorId}
                    />
                  </>
                )}
              </DropdownMenuSubContent>
            </DropdownMenuSub>,
            // The session's first prompt, with Copy and "New session from this
            // prompt" (#25977). Read lazily from the start of the transcript.
            <InitialPromptSubmenu key="initial-prompt" slotKey={activeSlot} mode={mode} onStarted={() => setOpen(false)} />,
          ]}
          layoutSlot={onSplitDown ? (
            <DropdownMenuItem key="split-down" onSelect={() => onSplitDown()}>
              <Rows2 size={13} className="shrink-0 text-muted" /> {i18nT('components.chatPane.split_down')}
            </DropdownMenuItem>
          ) : undefined}
          onReveal={onReveal}
          onAutoTitle={onAutoTitle}
          onRename={onRename && (() => menuLayer.openField(onRename))}
          // The header controls its own menu, so close it after a colour pick.
          onColorPicked={() => setOpen(false)}
        />
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
