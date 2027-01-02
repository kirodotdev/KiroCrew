import { useId, useImperativeHandle, useRef } from 'react'
import { motion } from 'framer-motion'
import { Braces, Copy, Ellipsis, Globe, KeyRound, LayoutGrid, LogIn, RefreshCw, Terminal, Trash2, Wrench } from 'lucide-react'
import Clickable from '../../components/Clickable'
import { Btn, IconButton, Toggle } from '../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import { GROUP_MOVE } from '../../hooks/useGroupMoves'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { i18nT } from '../../i18n/t'
import type { McpHarnessSignInUnused, McpServer } from '../../types'
import ProviderLogo, { PROVIDER_LOGO_SLUGS } from '../connections/ProviderLogo'
import { HarnessSignInNote } from './McpRowSignIn'
import { McpServerStatus } from './McpServerStatus'
import { canCheck, isEditable, isRemovable, mcpSourceLabel, type McpFix, type McpStatusKind } from './mcpServerModel'

/** What the page can do to one server. */
export interface McpServerOps {
  signIn: (s: McpServer) => void
  reconnect: (s: McpServer) => void
  edit: (s: McpServer) => void
  remove: (s: McpServer) => void
  copyPath: (s: McpServer) => void
}

export function McpServerIcon({ server, dim }: { server: McpServer; dim?: boolean }) {
  const slug = server.name.toLowerCase()
  const icon = PROVIDER_LOGO_SLUGS.includes(slug)
    ? <ProviderLogo slug={slug} size={18} />
    : server.app ? <LayoutGrid size={18} /> : server.url ? <Globe size={18} /> : <Terminal size={18} />
  return <span aria-hidden="true" className={`grid h-9 w-9 shrink-0 place-items-center rounded-lg border border-border bg-bg-elevated text-text-strong ${dim ? 'opacity-50' : ''}`}>{icon}</span>
}

/**
 * The button for the one step that fixes this server (`mcpFix`), or nothing when
 * nothing here does. The row and the details show the same one, so the fix never
 * depends on having opened the row first.
 */
export function McpFixButton({ server: s, fix, ops, primary }: { server: McpServer; fix: McpFix | null; ops: McpServerOps; primary?: boolean }) {
  switch (fix) {
    case 'copy_path': return <Btn onClick={() => ops.copyPath(s)}><Copy size={13} /> {i18nT('pages.overview.mcpTab.copy_path')}</Btn>
    case 'sign_in': return <Btn primary={primary} onClick={() => ops.signIn(s)}><LogIn size={13} /> {i18nT('pages.mcpServers.sign_in')}</Btn>
    case 'fix_key': return <Btn primary={primary} onClick={() => ops.edit(s)}><KeyRound size={13} /> {i18nT('pages.mcpServers.fix_key')}</Btn>
    case 'edit': return <Btn primary={primary} onClick={() => ops.edit(s)}><Wrench size={13} /> {i18nT('pages.mcpServers.edit_setup')}</Btn>
    case 'reconnect': return <Btn primary={primary} onClick={() => ops.reconnect(s)}><RefreshCw size={13} /> {i18nT('pages.mcpServers.reconnect')}</Btn>
    default: return null
  }
}

function RowMenu({ server: s, kind, busy, ops }: { server: McpServer; kind: McpStatusKind; busy: boolean; ops: McpServerOps }) {
  const { openerRef, rememberOpener, openLayer, onCloseAutoFocus } = useMenuOpensDialog()
  // Focus is back on the menu's button before the dialog opens, so closing the
  // dialog returns it there.
  const openDialog = (open: (s: McpServer) => void) => openLayer(() => { openerRef.current?.focus({ preventScroll: true }); open(s) })
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild onPointerDown={rememberOpener} onKeyDown={rememberOpener} onClick={rememberOpener}><IconButton aria-label={i18nT('pages.mcpServers.more_for', { name: s.name })}><Ellipsis size={16} /></IconButton></DropdownMenuTrigger>
      <DropdownMenuContent align="end" onCloseAutoFocus={onCloseAutoFocus}>
        <DropdownMenuItem disabled={!canCheck(kind)} onSelect={() => ops.reconnect(s)}><RefreshCw size={13} /> {i18nT('pages.mcpServers.reconnect')}</DropdownMenuItem>
        {isEditable(s) && <DropdownMenuItem onSelect={() => openDialog(ops.edit)}><Braces size={13} /> {i18nT('pages.mcpServers.edit_setup')}</DropdownMenuItem>}
        {isRemovable(s) && <>
          <DropdownMenuSeparator />
          <DropdownMenuItem disabled={busy} onSelect={() => openDialog(ops.remove)}><span className="flex items-center gap-2 text-danger-text"><Trash2 size={13} /> {i18nT('pages.mcpServers.remove')}</span></DropdownMenuItem>
        </>}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** One server: its name, one status, one reason, one fix, its switch and a menu.
 *  Everything else is in the details the row opens. */
export default function McpServerRow({ server: s, kind, reason, checkFailed, signInNote, on, staged, switchDisabled, switchTitle, fix, busy, open, compact, phone, marked, layoutKey, moved, rowRef, ops, onOpen, onToggle }: {
  server: McpServer
  kind: McpStatusKind
  reason: string
  /** The last Reconnect could not run: `reason` says so. */
  checkFailed: boolean
  /** Chats run on a harness that does not use this row's sign-in, so the row says so
   *  before anyone presses it. */
  signInNote?: McpHarnessSignInUnused
  on: boolean
  /** The switch was moved and waits for Apply. */
  staged: boolean
  switchDisabled: boolean
  switchTitle?: string
  fix: McpFix | null
  /** An Apply is running. */
  busy: boolean
  open: boolean
  /** Details are open beside the list, so the row keeps only what names it. */
  compact: boolean
  phone: boolean
  /** The server a link named. */
  marked: boolean
  /** Changes when a server changes group, the only time rows slide (`useGroupMoves`). */
  layoutKey: number
  /** That change was this server's own. */
  moved: boolean
  rowRef?: React.Ref<HTMLDivElement>
  ops: McpServerOps
  onOpen: () => void
  onToggle: () => void
}) {
  // The status sits in its own column only where there is room for one.
  const stacked = compact || phone
  const said = useId()
  const layoutId = `mcp-server:${s.name}`
  // `motion.div` reads its ref once, when it mounts, and a row is named by a link later.
  const el = useRef<HTMLDivElement>(null)
  useImperativeHandle(rowRef, () => el.current!, [])
  return (
    // One element in every group (`layoutId`): a server that was just fixed slides to
    // Ready, so the eye can follow it there.
    <motion.div
      ref={el}
      layout="position"
      layoutId={layoutId}
      layoutDependency={layoutKey}
      transition={GROUP_MOVE}
      data-layout-id={layoutId}
      data-testid="mcp-server-row"
      data-server={s.name}
      data-staged={staged ? 'true' : undefined}
      data-highlighted={marked ? 'true' : undefined}
      className={`flex flex-wrap items-center gap-x-3 border-t border-border px-4 transition-colors first:rounded-t-xl first:border-t-0 last:rounded-b-xl hover:bg-bg-hover ${moved ? 'relative z-[1]' : ''} ${marked ? 'bg-accent/10' : open ? 'bg-bg-hover' : 'bg-card'} ${staged ? 'shadow-[inset_2px_0_0_0_var(--warn)]' : ''}`}
    >
      {/* Beside the controls, never around them: a button that holds a switch hides
          the switch from a screen reader. */}
      <Clickable
        aria-label={i18nT('pages.mcpServers.open_details', { name: s.name })}
        aria-describedby={!compact && reason ? `${said}-status ${said}-reason` : `${said}-status`}
        aria-expanded={open}
        onClick={onOpen}
        className="flex min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-md py-3 focus-ring"
      >
        <McpServerIcon server={s} dim={kind === 'off' || kind === 'blocked'} />
        <div className="min-w-0 flex-1">
          {/* One line high: a source with no room beside the name wraps out of sight
              whole, so the name is never the one cut. */}
          <div className="flex h-[21px] min-w-0 flex-wrap items-baseline gap-x-2 overflow-hidden">
            <span className="max-w-full truncate text-[14px] font-semibold leading-[21px] text-text-strong">{s.name}</span>
            {!stacked && <span className="text-[12px] leading-[21px] text-muted">{mcpSourceLabel(s)}</span>}
          </div>
          {stacked && <div id={`${said}-status`} className="mt-0.5"><McpServerStatus kind={kind} className="text-[12px]" /></div>}
          {!compact && reason && <div id={`${said}-reason`} role={checkFailed ? 'alert' : undefined} className={`mt-0.5 text-[12px] leading-snug ${staged ? 'text-warn-text' : checkFailed ? 'text-danger-text' : 'text-muted'}`} data-testid="mcp-row-reason">{reason}</div>}
        </div>
        {!stacked && <span id={`${said}-status`} className="w-[140px] shrink-0"><McpServerStatus kind={kind} /></span>}
      </Clickable>
      {!compact && (
        <div className={phone ? 'order-last basis-full pb-3 pl-12 empty:hidden' : 'flex w-[128px] shrink-0 justify-end'}>
          <McpFixButton server={s} fix={fix} ops={ops} />
        </div>
      )}
      <div className="flex shrink-0 items-center gap-2">
        <span title={switchTitle} className="inline-flex"><Toggle checked={on} disabled={switchDisabled} onChange={onToggle} label={i18nT('pages.mcpServers.use_server', { name: s.name })} /></span>
        <RowMenu server={s} kind={kind} busy={busy} ops={ops} />
      </div>
      {signInNote && <div className="order-last basis-full pb-3 pl-12"><HarnessSignInNote note={signInNote} /></div>}
    </motion.div>
  )
}
