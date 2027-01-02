/**
 * App-contributed rows on the file-change row under an assistant reply
 * (`contributes.fileMenuItems` with the `file-change-row` surface, #61246).
 *
 * The first row an app contributes for a file is a one-click button on the
 * file's row; any further rows sit behind a "..." button in the same
 * `FileRowMenu` the Files tab opens, so a contributed row looks and dispatches
 * the same on every surface. Activation POSTs the same `FileMenuContext` the
 * file viewer's overflow menu sends, with this surface's name, under the
 * session key of the chat whose transcript holds the row (`ownerSlot`), which
 * need not be the active chat.
 *
 * The controls sit behind a divider, as their own group of at most two
 * buttons (the inline row and "..."), apart from the row's own chevron and
 * filename.
 */
import { useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { QueryClientContext } from '@tanstack/react-query'
import { MoreHorizontal } from 'lucide-react'
import FileRowMenu, { type FileRowMenuAnchor } from './FileRowMenu'
import {
  FileMenuItemIcon,
  FileMenuItemLabel,
  invokeFileMenuItem,
  useFileMenuItems,
  visibleFileMenuItems,
  type ContributedFileMenuItem,
  type ReportFileMenuError,
} from '../apps/fileMenuContributions'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { i18nT } from '../i18n/t'
import { Btn, IconButton } from './ui'

const FILE_CHANGE_ROW_SURFACE = 'file-change-row' as const

const NO_ITEMS: readonly ContributedFileMenuItem[] = []

function ResolvedItems({ children }: { children: (items: readonly ContributedFileMenuItem[]) => ReactNode }) {
  return <>{children(useFileMenuItems(FILE_CHANGE_ROW_SURFACE))}</>
}

/**
 * Hands `children` the rows enabled apps contribute to the file-change row.
 *
 * The rows are read off the shared `['apps']` query, and `useQuery` throws with
 * no `QueryClientProvider`. The file-change card also renders where none is
 * mounted (an app host's message renderer, a test that renders the card
 * alone), so there it gets no rows instead of taking the reply down.
 */
export function FileChangeRowItems({ children }: { children: (items: readonly ContributedFileMenuItem[]) => ReactNode }) {
  const client = useContext(QueryClientContext)
  if (!client) return <>{children(NO_ITEMS)}</>
  return <ResolvedItems>{children}</ResolvedItems>
}

/**
 * Whether the file a row names was on disk when the turn ended.
 *
 * `after_read` is the turn-end read's answer. A message from before that field
 * carries none; there an empty `after` is either an emptied file or a deleted
 * one, so the row offers no app action rather than one that names a missing file.
 */
export function fileChangeOnDisk(fc: { after: string; after_read?: boolean }): boolean {
  if (fc.after_read !== undefined) return fc.after_read === true
  return fc.after !== ''
}

export default function FileChangeAppActions({ path, items, ownerSlot, onError, onStart }: {
  path: string
  items: readonly ContributedFileMenuItem[]
  ownerSlot: string
  onError: ReportFileMenuError
  /** A new action is starting: the host clears the last one's failure. */
  onStart: () => void
}) {
  const visible = useMemo(() => visibleFileMenuItems(items, { path, kind: 'file' }), [items, path])
  const [menu, setMenu] = useState<FileRowMenuAnchor | null>(null)
  // An app list refresh can leave no row for the menu while it is open; the
  // menu goes with it, so no hidden layer keeps answering Escape.
  const hasMenuRows = visible.length > 1
  useEffect(() => { if (!hasMenuRows) setMenu(null) }, [hasMenuRows])
  useEscapeLayer(!!menu && hasMenuRows, () => { menu?.close(); return 'take' }, ESCAPE_PRIORITY.menu)
  useEffect(() => {
    if (!menu) return
    const onPointer = (e: PointerEvent) => {
      if (e.target instanceof Element) {
        if (e.target.closest('[data-file-tree-context-menu-root]')) return
        // The "..." button's own click toggles the menu closed.
        if (menu.anchorElement.contains(e.target)) return
      }
      menu.close()
    }
    document.addEventListener('pointerdown', onPointer, true)
    return () => document.removeEventListener('pointerdown', onPointer, true)
  }, [menu])
  if (visible.length === 0) return null
  const [first, ...rest] = visible
  const dispatch = (item: ContributedFileMenuItem) => {
    onStart()
    invokeFileMenuItem(item, { surface: FILE_CHANGE_ROW_SURFACE, path, kind: 'file' }, onError, ownerSlot)
  }
  const toggleMenu = (el: HTMLElement) => {
    if (menu) { menu.close(); return }
    // Opening the menu starts the next action, so the last failure goes.
    onStart()
    const r = el.getBoundingClientRect()
    setMenu({
      anchorElement: el,
      anchorRect: { top: r.top, right: r.right, bottom: r.bottom, left: r.left, width: r.width, height: r.height },
      // `preventScroll`: the menu also closes when the transcript scrolls the
      // row away, and focusing the trigger must not scroll it back.
      close: () => { setMenu(null); el.focus({ preventScroll: true }) },
    })
  }
  return (
    // The row's own click opens or toggles the file; these controls are buttons,
    // which the row's click handler already leaves alone.
    <span data-fcc-app-actions className="flex min-w-0 shrink items-center gap-1 border-l border-border pl-2">
      <Btn
        type="button"
        data-testid={`fcc-app-action-${first.app}-${first.id}`}
        onClick={e => { e.stopPropagation(); dispatch(first) }}
        className="flex min-w-0 max-w-[220px] items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-sans text-muted hover:text-text hover:bg-bg-hover bg-transparent border border-border cursor-pointer"
      >
        <FileMenuItemIcon name={first.icon} />
        <FileMenuItemLabel item={first} />
      </Btn>
      {hasMenuRows && (
        <IconButton
          type="button"
          data-testid="fcc-app-actions-more"
          aria-label={i18nT('pages.chatPage.more_actions')}
          title={i18nT('pages.chatPage.more_actions')}
          aria-haspopup="menu"
          aria-expanded={!!menu}
          onClick={e => { e.stopPropagation(); toggleMenu(e.currentTarget) }}
          className="flex shrink-0 items-center justify-center w-[22px] h-[22px] rounded text-muted hover:text-text hover:bg-bg-hover bg-transparent border-none cursor-pointer"
        >
          <MoreHorizontal size={14} className="lucide-inline" />
        </IconButton>
      )}
      {menu && hasMenuRows && (
        <FileRowMenu
          node={{ path, kind: 'file' }}
          anchor={menu}
          projectRoot=""
          hostFileActions={false}
          contrib={{ surface: FILE_CHANGE_ROW_SURFACE, items: rest, ownerSlot }}
          onError={onError}
        />
      )}
    </span>
  )
}
