import type * as React from 'react'
import { useId, useState, useRef } from 'react'
import { ChevronRight, ChevronDown, ChevronUp, MoreVertical, Pencil, PenLine, Trash2, Star, ExternalLink, Loader2, X, Share2, FileText, FolderOpen, Folder as FolderIcon } from 'lucide-react'
import { openPopout } from '../../utils/artifactPopout'
import { Badge, Btn, Input, IconButton } from '../ui'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator } from '../ui/dropdown-menu'
import { timeAgo as _timeAgo } from '../../utils/timeAgo'
import FolderMoveSubmenu from '../FolderMoveSubmenu'
import OfflineMenuReason, { OfflineReasonRow } from '../OfflineMenuReason'
import { offlineMenuRow, offlineProps } from '../../utils/offline'
import { useConnected, useGatewayConnecting } from '../../hooks/useConnected'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { DndDraggable, DndDroppable } from '../dnd'
import { childFolders, isDescendantFolder, folderSubtreeStats } from '../../utils/artifactFolderTree'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useScrollEdges } from '../../hooks/useScrollEdges'
import { FOLDER_COLOR_PALETTE } from '../folderColorCatalog'
import { i18nT } from '../../i18n/t'
import { publicationBadgeLabel, usePublicationProviderName } from '../../lib/publicationBadge'
import { LiveSiteLink } from './LiveSiteLink'
import { ArtifactActionDetails, ArtifactActionsMenu, hasArtifactMenuItems } from './artifactActions'
import ErrorNotice from '../ErrorNotice'
import { useOpenInEditor } from '../FilePathMenu'
import { canOpenFileInEditor, editorAcceptsPath } from '../../lib/electron'
import { usePathKind } from '../../hooks/usePathKind'
import { useBranding } from '../../hooks/useBranding'
import { guidePick } from '../../uiLocations/targetRegistry'
import { compareText } from '../../i18n/format'
import type { Artifact, ArtifactFolder, SessionDoc } from '../../types'

export type SortKey = 'name' | 'slug' | 'kind' | 'source' | 'version' | 'tags' | 'updated'
export type SortState = { key: SortKey; dir: 'asc' | 'desc' } | null

export const KIND_BADGE: Record<Artifact['kind'], 'ok' | 'err' | 'warn' | 'aim'> = {
  widget: 'aim',
  html: 'ok',
  markdown: 'ok',
  svg: 'warn',
  json: 'ok',
  text: 'ok',
  canvas: 'aim',
  webapp: 'aim',
  image: 'warn',
  // A crewmate's dashboard package. `aim` with `widget` and `webapp`, the other
  // two kinds whose content is a thing that RUNS rather than a document someone
  // reads: a package is what a dashboard page is composed from.
  //
  // Without an entry the lookup in the row below answers `undefined` and the badge
  // falls back to its default tone, so a package reads as an ordinary document in
  // the one place its versions and its revert live.
  dashboard: 'aim',
}

/** An artifact's kind as a small pill, sized to sit beside 11-13px row text
 *  rather than above it. The library table, the masonry and the card grid all
 *  draw the kind through this. */
export function KindPill({ kind }: { kind: Artifact['kind'] }) {
  return (
    <Badge variant={KIND_BADGE[kind]} className="text-[10.5px] leading-4 px-1.5 py-0 font-sans">
      {kind}
    </Badge>
  )
}

export function isoToTs(iso: string): number {
  if (!iso) return 0
  const t = Date.parse(iso)
  return Number.isFinite(t) ? Math.floor(t / 1000) : 0
}

/** Infer an artifact `kind` for a session document from its extension.
 * Mirrors the backend's DOC_EXTENSIONS (.md/.markdown/.mdx → markdown;
 * .txt/.rst → text). */
export function docFileType(path: string): Artifact['kind'] {
  const ext = path.split('.').pop()?.toLowerCase() || ''
  return ext === 'txt' || ext === 'rst' ? 'text' : 'markdown'
}

/** The session documents in the column sort's order, for the rows drawn after
 * the artifacts. The page sorts only the artifacts, so without this the
 * documents keep the gateway's newest-first order under a head that shows
 * another column sorted. Slug, version and tags hold no value for a document,
 * so those sorts (and no sort) keep the gateway's order; the sort is stable. */
export function sortSessionDocs(docs: SessionDoc[], sort: SortState): SessionDoc[] {
  if (!sort) return docs
  const value: ((d: SessionDoc) => string) | null =
    sort.key === 'name' ? (d) => d.name
      : sort.key === 'kind' ? (d) => docFileType(d.path)
        : sort.key === 'source' ? (d) => d.session_title || ''
          : sort.key === 'updated' ? (d) => d.updated_at || ''
            : null
  if (!value) return docs
  const mul = sort.dir === 'desc' ? -1 : 1
  return [...docs].sort((a, b) => {
    const av = value(a)
    const bv = value(b)
    // Updated: the same byte-order ISO compare the artifacts' sort uses.
    const c = sort.key === 'updated' ? (av < bv ? -1 : av > bv ? 1 : 0) : compareText(av, bv)
    return c * mul
  })
}

/** Payload carried by draggable cards/rows; routes the drop in handleDragEnd. */
export type LibraryDrag =
  | { type: 'artifact'; slug: string; name: string; folderId: string }
  | { type: 'folder'; id: string; name: string }

export type FolderActions = {
  onOpen: (folderId: string) => void
  onRename: (f: ArtifactFolder) => void
  onMove: (f: ArtifactFolder, newParentId: string) => void
  onDelete: (f: ArtifactFolder) => void
  onSetColor: (f: ArtifactFolder, color: string) => void
  /** Folder currently in inline-rename mode (its card/row swaps the name for an input). */
  renamingId: string | null
  onRenameSubmit: (f: ArtifactFolder, name: string) => void
  onRenameCancel: () => void
}

/** Curated folder color palette (works on light + dark themes). '' = none. */
/** Swatch strip for picking a folder color ('' clears back to default).
 *  The palette is the shared folder catalog (folderColorCatalog.tsx), so
 *  artifact folders and chat folders offer the same hues and the aria labels
 *  reuse the localized color names. */
export function FolderColorSwatches({ value, onPick, size = 16, disabled = false }: { value?: string; onPick: (color: string) => void; size?: number; disabled?: boolean }) {
  return (
    // Nested opacity MULTIPLIES: a per-button `disabled:` dim on top of this row's
    // would render the strip at 0.4 × 0.4 ≈ 16%, reading as absent rather than inert.
    <div className={`flex items-center gap-1.5 flex-wrap ${disabled ? 'opacity-40' : ''}`} role="radiogroup" aria-label={i18nT('pages.artifactsPage.folder_color')}>
      {FOLDER_COLOR_PALETTE.map(({ value: c, label }) => (
        <button
          key={c}
          type="button"
          role="radio"
          aria-checked={value === c}
          aria-label={label()}
          title={label()}
          disabled={disabled}
          onClick={(e) => { e.stopPropagation(); if (disabled) return; onPick(c) }}
          onPointerDown={(e) => e.stopPropagation()}
          className={`rounded-full border cursor-pointer hover:brightness-125 swatch-cue disabled:cursor-not-allowed ${
            value === c ? 'ring-2 ring-accent ring-offset-1 ring-offset-bg border-transparent' : 'border-border'
          }`}
          style={{ width: size, height: size, background: c }}
        />
      ))}
      <button
        type="button"
        role="radio"
        aria-checked={!value}
        aria-label={i18nT('pages.artifactsPage.no_color')}
        title={i18nT('pages.artifactsPage.no_color')}
        disabled={disabled}
        onClick={(e) => { e.stopPropagation(); if (disabled) return; onPick('') }}
        onPointerDown={(e) => e.stopPropagation()}
        className={`rounded-full border cursor-pointer hover:brightness-125 swatch-cue disabled:cursor-not-allowed flex items-center justify-center text-muted bg-transparent ${
          !value ? 'ring-2 ring-accent ring-offset-1 ring-offset-bg border-transparent' : 'border-border hover:border-border-strong'
        }`}
        style={{ width: size, height: size }}
      >
        <X size={Math.max(8, size - 7)} />
      </button>
    </div>
  )
}

/** Folder glyph — same composition as the chat sidebar's FolderGlyph: the
 * Lucide Folder icon is always the icon (design-token colorable, CSS-sized,
 * fixed footprint), with the auto-derived emoji overlaid as a small badge on
 * the closed folder's flat face. Expanded folders show the open glyph alone
 * (its angled flap has no flat face for the badge). */
export function FolderGlyph({ folder, size = 16, open = false }: { folder: ArtifactFolder; size?: number; open?: boolean }) {
  const Glyph = open ? FolderOpen : FolderIcon
  return (
    <span className="relative inline-flex shrink-0 items-center justify-center" style={{ width: size, height: size }}>
      <Glyph size={size} className="shrink-0" style={{ color: folder.color || 'var(--accent)' }} />
      {folder.icon && !open && (
        <span
          aria-hidden
          className="absolute inset-x-0 bottom-0 flex items-center justify-center leading-none pointer-events-none"
          style={{ top: Math.round(size * 0.42), fontSize: Math.max(7, Math.round(size * 0.52)) }}
        >
          {folder.icon}
        </span>
      )}
    </span>
  )
}

/** Inline folder-name editor (create + rename) — the same native pattern the
 * chat sidebar uses for slot/folder renames: autofocused input, Enter commits,
 * Escape cancels, blur commits a non-empty value. IME-guarded. */
export function FolderNameInput({ initial = '', placeholder = 'Folder name', onCommit, onCancel, onClose }: {
  initial?: string
  placeholder?: string
  onCommit: (name: string) => void
  onCancel: () => void
  /** Called with the reason the editor closed; omit for create-only uses. */
  onClose?: (reason: 'enter' | 'escape' | 'blur') => void
}) {
  const [value, setValue] = useState(initial)
  const cancelledRef = useRef(false)
  const enterRef = useRef(false)
  const noteId = useId()
  const connected = useConnected()
  const ime = useImeGuard()
  return (
    <>
      <Input
        autoFocus
        value={value}
        placeholder={placeholder}
        aria-label={placeholder}
        // NOT `offlineProps`: this textbox still ACCEPTS typing while offline, so its
        // aria-disabled and "… disabled" name would deny the draft it is holding.
        aria-describedby={connected ? undefined : noteId}
        title={connected ? undefined : i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.save_folder_names') })}
        onChange={(e) => setValue(e.target.value)}
        onClick={(e) => e.stopPropagation()}
        onMouseDown={(e) => e.stopPropagation()}
        onPointerDown={(e) => e.stopPropagation()}
        className="w-full bg-transparent border border-accent rounded px-1.5 py-0.5 text-text-strong outline-hidden text-sm select-text focus-ring"
        {...ime.bindEnter<HTMLInputElement>({
          onFocus: (e) => (e.target as HTMLInputElement).select(),
          onEnter: () => { enterRef.current = true; (document.activeElement as HTMLInputElement)?.blur() },
          onEscape: () => { cancelledRef.current = true; onCancel(); onClose?.('escape') },
          onBlur: () => {
            if (cancelledRef.current) { cancelledRef.current = false; return }
            const viaEnter = enterRef.current
            enterRef.current = false
            const name = value.trim()
            // Gating the control that OPENS this editor only covers the open. A
            // gateway that drops while it is open still reaches this commit, whose
            // caller closes the editor before mutating — so the typed name would go
            // to a write that cannot land and vanish with the field. Returning here
            // leaves the caller's editing flag set, which keeps this input mounted
            // and its draft intact until the connection is back. An empty field has
            // no draft to keep, so it still abandons: holding it would strand the
            // editor with Escape as the only exit, which a coarse pointer lacks.
            if (!connected) {
              if (!name) { onCancel(); onClose?.(viaEnter ? 'enter' : 'blur') }
              return
            }
            if (name) onCommit(name)
            else onCancel()
            onClose?.(viaEnter ? 'enter' : 'blur')
          },
        })}
      />
      {/* A held draft the user cannot see reads as a dead field, which is the
          silent refusal this gating exists to end. It has to be visible rather
          than a `title`: a coarse pointer opens no tooltip, and the gallery this
          field also serves carries no surface-wide reason row.

          The copy promises only what the draft actually has. It survives for as
          long as this input stays mounted and no longer — unmounting the host
          discards it. So the note names that cost outright instead of asking
          for the field to be kept open and leaving the consequence unsaid. */}
      {!connected && (
        <OfflineReasonRow id={noteId} testId="folder-name-offline-held" className="mt-1" message={i18nT('utils.offline.name_not_saved_keep_field_open')} />
      )}
    </>
  )
}

/** Shared "…" menu for a folder (gallery card + table row). The move submenu
 * excludes the folder's own subtree — a folder can't become its own descendant. */
export function FolderMenu({ folder, folders, actions }: { folder: ArtifactFolder; folders: ArtifactFolder[]; actions: FolderActions }) {
  const moveTargets = folders.filter(f => !isDescendantFolder(folders, folder.id, f.id))
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  // Rename mounts an autofocused inline field. Opened straight from `onSelect`,
  // the menu's focus trap pulls focus back out of it and the close then
  // restores the trigger; the field's blur commits the unchanged name and
  // rename mode ends before a key is typed. `openLayer` opens it after the
  // menu's close commit and keeps that close from restoring the trigger.
  const menuLayer = useMenuOpensDialog()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          onClick={(e) => e.stopPropagation()}
          className="p-1 rounded text-muted hover:text-text transition-colors cursor-pointer bg-transparent border-none"
          title={i18nT('pages.artifactsPage.folder_actions')}
          aria-label={i18nT('pages.artifactsPage.actions_for_folder', { name: folder.name })}
        >
          <MoreVertical size={13} />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()} onCloseAutoFocus={menuLayer.onCloseAutoFocus}>
        <DropdownMenuItem
          {...offlineMenuRow(connected, i18nT('utils.offline.rename_folders'), i18nT('pages.artifactsPage.rename'), () => menuLayer.openLayer(() => actions.onRename(folder)), connecting)}
        >
          <Pencil size={13} className="text-muted shrink-0" /> {i18nT('pages.artifactsPage.rename')}
        </DropdownMenuItem>
        <FolderMoveSubmenu
          variant="dropdown"
          folders={moveTargets}
          currentFolderId={folder.parent_id || null}
          // Dimmed with its siblings; the pick is refused here, at the sink.
          onPick={(pid) => { if (!connected) return; actions.onMove(folder, pid || '') }}
        />
        <DropdownMenuSeparator />
        {/* Color swatches live inline (not a menu item) so picking one doesn't
            navigate — the menu closes after the pick via the row's own click. */}
        <div className="px-2 py-1.5">
          <div className="text-[11px] text-muted mb-1.5">{i18nT('pages.artifactsPage.color')}</div>
          <FolderColorSwatches value={folder.color} disabled={!connected} onPick={(c) => actions.onSetColor(folder, c)} />
        </div>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          className="text-danger"
          {...offlineMenuRow(connected, i18nT('utils.offline.delete_folders'), i18nT('pages.artifactsPage.delete'), () => actions.onDelete(folder), connecting)}
        >
          <Trash2 size={13} className="shrink-0" /> {i18nT('pages.artifactsPage.delete')}
        </DropdownMenuItem>
        {/* LAST, and only while offline: a row arriving mid-menu would shift Delete
            under a mid-aim pointer. */}
        <OfflineMenuReason testId="artifact-folder-offline-reason" connecting={connecting} />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** Column headers shared by the flat table and the folder tree table. Data
 * columns sort on click (asc → desc → default); the star and Actions columns
 * are control columns and stay plain. */
/**
 * One declared column of a library-shaped table.
 *
 * The table CHROME is shared and the ROW is not, deliberately. Two surfaces
 * render this table today -- the artifact library and the AWS Control cloud
 * drive -- and their rows have nothing in common: an artifact row carries a
 * drag payload, a popout, a pin and a publication badge keyed on `slug`, while a
 * drive row carries an S3 key with download, share and delete. Forcing one row
 * component to serve both would be a props union that is a conditional in
 * disguise. What they DO share is the header: the `th` styling, the sort
 * control, and the pinned Actions cell with its measured seam -- which is the
 * part that is easy to get subtly wrong and expensive to keep in sync by hand.
 */
export type LibraryColumn = {
  /** Sort key, or '' for a column that does not sort (a star or icon gutter). */
  key: SortKey | ''
  /** Already-translated header label. '' renders an empty cell with aria-label. */
  label: string
  /** Width / min-width utilities for this column. */
  className?: string
  /** Accessible name when `label` is empty. */
  ariaLabel?: string
}

/** The artifact library's own nine columns, unchanged. */
export const ARTIFACT_COLUMNS: LibraryColumn[] = [
  { key: '', label: '', className: 'w-[40px] text-center', ariaLabel: 'pages.artifactsPage.starred' },
  { key: 'name', label: 'pages.artifactsPage.name', className: 'min-w-[160px]' },
  { key: 'slug', label: 'pages.artifactsPage.slug', className: 'w-[180px]' },
  { key: 'kind', label: 'pages.artifactsPage.kind', className: 'w-[100px]' },
  { key: 'source', label: 'pages.artifactsPage.source', className: 'w-[110px]' },
  { key: 'version', label: 'pages.artifactsPage.ver', className: 'w-[60px]' },
  { key: 'tags', label: 'pages.artifactsPage.tags', className: 'min-w-[160px]' },
  { key: 'updated', label: 'pages.artifactsPage.updated', className: 'w-[110px]' },
]

/**
 * The surface a pinned cell sits ON, so its opaque fill and its seam gradient
 * paint the same colour as the page behind the table. `--card` and `--bg`
 * differ in every theme, so a cell that always paints `bg-card` inside a table
 * with no card fill renders as a permanently tinted right-hand stripe.
 */
export type TableSurface = 'card' | 'bg'

/** The opaque fill + `right-full` gradient pair for a pinned cell on a surface. */
export const PINNED_SURFACE: Record<TableSurface, { fill: string; seam: string }> = {
  card: { fill: 'bg-card', seam: 'from-card' },
  bg: { fill: 'bg-bg', seam: 'from-bg' },
}

export function LibraryTableHead({ sort, onSort, edgeRight = false, columns = ARTIFACT_COLUMNS, actionsLabelKey = 'pages.artifactsPage.actions', surface = 'card' }: {
  sort: SortState
  onSort: (key: SortKey) => void
  edgeRight?: boolean
  /** Data columns, in order. The Actions column is not one of them: it is
   *  written literally below because its pin is the fragile part. */
  columns?: LibraryColumn[]
  actionsLabelKey?: string
  /** What the table sits on; the pinned cell paints that colour. */
  surface?: TableSurface
}) {
  const pinned = PINNED_SURFACE[surface]
  const th = 'text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium'
  const sortable = (key: SortKey, label: string, extra: string) => {
    const active = sort?.key === key
    return (
      <th
        key={key}
        className={`${th} ${extra}`}
        aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined}
      >
        <Btn
          type="button"
          onClick={() => onSort(key)}
          className={`bg-transparent border-none p-0 gap-1 rounded-none text-[12px] font-medium uppercase tracking-[.04em] hover:bg-transparent active:scale-100 ${active ? 'text-text hover:text-text' : 'text-muted hover:text-text'}`}
        >
          {label}
          {active && (sort.dir === 'asc'
            ? <ChevronUp size={12} className="shrink-0" aria-hidden="true" />
            : <ChevronDown size={12} className="shrink-0" aria-hidden="true" />)}
        </Btn>
      </th>
    )
  }
  return (
    <thead>
      <tr>
        {columns.map((c, i) => (
          c.key
            ? sortable(c.key, i18nT(c.label), c.className ?? '')
            : (
              <th
                key={`c${i}`}
                className={`${th} ${c.className ?? ''}`}
                aria-label={c.ariaLabel ? i18nT(c.ariaLabel) : undefined}
              >
                {c.label ? i18nT(c.label) : null}
              </th>
            )
        ))}
        {/* Actions is the last column, and the declared widths total
            past a phone (and a rail-narrowed desktop pane), so at rest it
            starts beyond the scroll edge and every open/delete costs a
            horizontal scroll. Pinned `sticky right-0` on an OPAQUE `bg-card`
            (the default cell background is transparent and the scrolling
            columns would show through the pin). The seam is TWO parts, both
            gated on the measured overflow flag so a table that fits renders
            neither: a 1px child div (NOT `border-l` — under Preflight's
            `border-collapse: collapse` a cell border belongs to the collapsed
            table grid and paints at the cell's layout slot, so it stays behind
            while the sticky cell travels) and a `right-full` gradient hung just
            left of the pin (says "columns continue"). Same treatment as the
            hooks and schedule tables, adapted for auto layout where a
            wrapper-anchored cue cannot know the pinned column's left edge. */}
        <th className={`${th} w-[120px] sticky right-0 ${pinned.fill}`}>
          {edgeRight && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
          {edgeRight && <div aria-hidden="true" className={`pointer-events-none absolute right-full top-0 bottom-0 w-6 bg-gradient-to-l ${pinned.seam} to-transparent`} />}
          {i18nT(actionsLabelKey)}
        </th>
      </tr>
    </thead>
  )
}

/** One artifact row, shared by the flat table and the folder tree. Draggable
 * onto folder rows / the Unfiled lane (indent nests it under its folder). */
export function ArtifactRow({ a, onOpen, onDelete, deletingSlug, onTogglePin, pinningSlug = null, indent = 0, dropFolderId, dropHighlight = false, edgeRight = false }: {
  a: Artifact
  onOpen: (slug: string) => void
  onDelete?: (a: Artifact) => void
  deletingSlug: string | null
  /** Toggle the artifact's pin/favorite mark. */
  onTogglePin: (a: Artifact) => void
  /** Slug whose pin toggle is in flight (disables its star to avoid double-fire). */
  pinningSlug?: string | null
  indent?: number
  /** True while the table's scroller hides columns past its right edge — gates
   * the pinned Actions cell's seam + fade so a table that fits shows neither. */
  edgeRight?: boolean
  /** When set, the row also accepts drops, filing the dragged item into this
   * folder (''=unfile) — so dropping anywhere over an expanded folder's
   * region (or the Unfiled section) works, not just on the header row. */
  dropFolderId?: string
  /** True while the active drag hovers anywhere over this row's folder region. */
  dropHighlight?: boolean
}) {
  // The row's own writes go to the gateway, so they gate like every other sink.
  const rowConnected = useConnected()
  const rowConnecting = useGatewayConnecting()
  const providerName = usePublicationProviderName(a.publication)
  const inner = (setDropRef?: (el: HTMLElement | null) => void) => (
    <DndDraggable id={`artifact-row:${a.slug}`} data={{ type: 'artifact', slug: a.slug, name: a.name, folderId: a.folder_id || '' } satisfies LibraryDrag}>
      {({ setNodeRef, listeners, isDragging }) => (
        <tr
          // The artifact's name as the row shows it: a guide's pick outlines
          // the one row named exactly like this (artifacts.list).
          {...guidePick(a.name, (el: Element | null) => { setNodeRef(el as HTMLElement | null); setDropRef?.(el as HTMLElement | null) })}
          {...listeners}
          style={{ opacity: isDragging ? 0.4 : 1 }}
          className={`group/artrow transition-colors cursor-pointer ${dropHighlight ? 'bg-accent/10' : 'hover:bg-bg-hover'}`}
          onClick={(e) => {
            if (e.metaKey || e.ctrlKey) {
              openPopout(a.slug, a.name)
            } else {
              onOpen(a.slug)
            }
          }}
        >
          <td className="px-2.5 py-2 border-b border-border text-center">
            <button
              type="button"
              disabled={pinningSlug === a.slug}
              onClick={(e) => { e.stopPropagation(); if (!rowConnected) return; onTogglePin(a) }}
              className={`p-0.5 rounded transition-colors bg-transparent border-none disabled:cursor-default ${rowConnected ? 'cursor-pointer ' : 'opacity-40 cursor-not-allowed '}${a.pinned ? 'text-accent' : rowConnected ? 'text-muted/40 hover:text-accent' : 'text-muted'}`}
              aria-label={a.pinned ? i18nT('pages.artifactsPage.remove_star_from_artifact') : i18nT('pages.artifactsPage.star_artifact')}
              title={rowConnected ? (a.pinned ? i18nT('pages.artifactsPage.starred_click_to_unstar') : i18nT('pages.artifactsPage.star_artifact')) : undefined}
              {...offlineProps(rowConnected, i18nT('utils.offline.star_artifacts'), a.pinned ? i18nT('pages.artifactsPage.remove_star_from_artifact') : i18nT('pages.artifactsPage.star_artifact'), rowConnecting)}
              aria-pressed={!!a.pinned}
            >
              <Star size={14} className={a.pinned ? 'fill-current' : ''} />
            </button>
          </td>
          <td className="px-2.5 py-2 border-b border-border" style={indent > 0 ? { paddingLeft: `${10 + indent * 20}px` } : undefined}>
            <div className="flex items-center gap-1.5">
              <span className="text-sm text-text-strong font-medium">{a.name}</span>
              {a.publication && (
                <Share2
                  size={12}
                  className={a.publication.expired ? 'text-muted' : a.publication.last_error ? 'text-danger' : a.publication.notice ? 'text-warn' : 'text-ok'}
                  aria-label={publicationBadgeLabel(a.publication, providerName)}
                >
                  <title>{publicationBadgeLabel(a.publication, providerName)}</title>
                </Share2>
              )}
            </div>
            {a.description && <div className="text-[12px] text-muted truncate max-w-[400px]">{a.description}</div>}
            <LiveSiteLink slug={a.slug} />
            {a.publication?.last_error && !a.publication.expired && (
              <span role="presentation" className="block mt-1" onClick={(e) => e.stopPropagation()}>
                {/* The hand-off is on: this list holds no unsaved input. */}
                <ErrorNotice
                  variant="inline"
                  className="whitespace-normal"
                  title={i18nT('pages.artifactsPage.published_sync_issue')}
                  message={a.publication.last_error}
                  askAgent
                  testId="publication-sync-error"
                />
              </span>
            )}
            {/* A table row has no stretched open button, so the line stays unlifted under the sticky actions cell. */}
            <ArtifactActionDetails artifact={a} surface="list" overOpenButton={false} />
          </td>
          <td className="px-2.5 py-2 border-b border-border">
            <code className="text-[12px] text-muted">{a.slug}</code>
          </td>
          <td className="px-2.5 py-2 border-b border-border">
            <KindPill kind={a.kind} />
          </td>
          <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted truncate max-w-[180px]" title={a.session_title || a.source}>{a.session_title || a.source}</td>
          <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{i18nT('pages.artifactsPage.v')}{a.version}</td>
          <td className="px-2.5 py-2 border-b border-border">
            <div className="flex flex-wrap gap-1">
              {(a.tags || []).map((t) => (
                <span key={t} className="text-[11px] px-1.5 py-0.5 rounded bg-bg-elevated border border-border text-muted">{t}</span>
              ))}
            </div>
          </td>
          <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted">{_timeAgo(isoToTs(a.updated_at))}</td>
          {/* Pinned like the header cell, on an OPAQUE `bg-card`. The row's
              states live on the <tr>, which the opaque base would hide, so the
              overlay re-applies them beneath the controls (`-z-10` inside the
              stacking context the sticky cell creates): the `.table-striped`
              zebra keys off the row's REAL DOM position (`nth-child(even)`),
              which — unlike the hooks/schedule tables' clean `.map` index — is
              not knowable here (folder rows, artifact rows, and lane rows
              interleave), so the overlay mirrors it with the ancestor arbitrary
              variant instead of an index; the drag-file highlight and the hover
              tint layer on top, matching the <tr>. */}
          <td className="sticky right-0 bg-card px-2.5 py-2 border-b border-border">
            <div aria-hidden className={`absolute inset-0 -z-10 transition-colors [.table-striped_tbody_tr:nth-child(even)_&]:bg-[var(--card-hl)] ${dropHighlight ? 'bg-accent/10' : 'group-hover/artrow:bg-bg-hover'}`} />
            {edgeRight && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
            {edgeRight && <div aria-hidden="true" className="pointer-events-none absolute right-full top-0 bottom-0 w-6 bg-gradient-to-l from-card to-transparent" />}
            <div className="flex items-center gap-1">
              {/* With edition actions the pop-out moves into a "More actions" menu beside them. */}
              {hasArtifactMenuItems() ? <ArtifactActionsMenu artifact={a} /> : (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); openPopout(a.slug, a.name) }}
                className="p-1 rounded text-muted hover:text-text transition-colors cursor-pointer bg-transparent border-none"
                title={i18nT('pages.artifactsPage.pop_out_into_its_own_window')}
                aria-label={i18nT('pages.artifactsPage.pop_out_to_window')}
              >
                <ExternalLink size={13} />
              </button>
              )}
              {onDelete && (
              <button
                type="button"
                disabled={deletingSlug === a.slug}
                onClick={(e) => { e.stopPropagation(); if (!rowConnected) return; onDelete(a) }}
                className={`p-1 rounded text-muted transition-colors bg-transparent border-none disabled:cursor-default${rowConnected ? ' cursor-pointer hover:text-danger disabled:opacity-60' : ' opacity-40 cursor-not-allowed'}`}
                aria-label={i18nT('pages.artifactsPage.remove_from_artifacts_library')}
                title={rowConnected ? i18nT('pages.artifactsPage.remove_from_library') : undefined}
                {...offlineProps(rowConnected, i18nT('utils.offline.delete_artifacts'), i18nT('pages.artifactsPage.remove_from_artifacts_library'), rowConnecting)}
              >
                {deletingSlug === a.slug ? <Loader2 size={13} className="animate-spin" /> : <X size={13} />}
              </button>
              )}
            </div>
          </td>
        </tr>
      )}
    </DndDraggable>
  )
  if (dropFolderId === undefined) return inner()
  return (
    <DndDroppable id={`row-drop:${a.slug}`} data={{ type: 'folder-drop', folderId: dropFolderId }}>
      {({ setNodeRef }) => inner(setNodeRef)}
    </DndDroppable>
  )
}


/** The star-to-materialize affordance shared by the table/tree rows and the
 * gallery section, so the two views cannot drift (this PR is already the
 * second "feature existed in one view only" fix of this class). */
export function SessionDocStar({ d, busy, onMaterialize }: { d: SessionDoc; busy: boolean; onMaterialize: (path: string, sessionKey?: string) => void }) {
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  // `IconButton` dims itself while disabled and nested opacity multiplies, so adding
  // this layer while busy would render the star at ~12%; its own dim already refuses.
  const offlineCue = `cursor-not-allowed hover:text-muted hover:bg-transparent${busy ? '' : ' opacity-40'}`
  return (
    <IconButton
      variant="accent"
      disabled={busy}
      // stopPropagation: the star sits inside rows that open the read-only
      // preview on click — starring must not ALSO open the preview. It runs
      // before the offline return, or a refused click would bubble and open it.
      onClick={(e) => { e.stopPropagation(); if (!connected) return; onMaterialize(d.path, d.session_key) }}
      title={connected ? i18nT('pages.artifactsPage.star_creates_a_starred_artifact_from_this_docume') : undefined}
      aria-label={i18nT('pages.artifactsPage.star_document')}
      {...offlineProps(connected, i18nT('utils.offline.star_artifacts'), i18nT('pages.artifactsPage.star_document'), connecting)}
      className={`shrink-0${connected ? '' : ` ${offlineCue}`}`}
    >
      {busy ? <Loader2 size={14} className="animate-spin" /> : <Star size={14} />}
    </IconButton>
  )
}

/**
 * A session document's path, shared by the table/tree rows and the gallery
 * section for the same reason as `SessionDocStar`.
 *
 * In the desktop shell, once the gateway's path probe confirms a regular file,
 * the path is a button that opens the file in the user's editor through the
 * same shell bridge the file-path menu's "Open in editor" row uses
 * (`useOpenInEditor`). The probe is the gate that bridge relies on: it answers
 * `missing` for a sensitive or absent path, so a path the gateway would refuse
 * to read never becomes a launch. Only an absolute path of a type the shell
 * opens is probed (`editorAcceptsPath`), so a PDF, a spreadsheet or a relative
 * path is never offered a launch the shell would refuse. A plain browser tab
 * has no bridge, and a desktop window on a remote or tunnelled gateway is not
 * `directLocal` (the shell refuses to launch for a non-local dashboard, and the
 * probe describes the gateway's disk, not this machine's); neither probes, and
 * the path stays the static text it is everywhere else.
 *
 * A launch the shell still refuses (no handler app, file gone) renders in place
 * through the shared `ErrorNotice`, naming the shell's reason and pointing at
 * the preview. Both the button and the notice stop propagation: they sit inside
 * rows whose click opens the preview.
 */
export function SessionDocPath({ path, className = '' }: { path: string; className?: string }) {
  const errorId = useId()
  const { directLocal } = useBranding()
  const launchable = directLocal && canOpenFileInEditor() && editorAcceptsPath(path)
  const kind = usePathKind(launchable ? path : null)
  const { openInEditor, editorError, clearEditorError } = useOpenInEditor(path, 'file')
  if (!launchable || kind !== 'file') return <span className={className}>{path}</span>
  const label = i18nT('pages.artifactsPage.open_doc_in_editor', { path })
  return (
    <>
      <button
        type="button"
        onClick={(e) => { e.stopPropagation(); void openInEditor() }}
        title={label}
        aria-label={label}
        aria-describedby={editorError ? errorId : undefined}
        className={`${className} text-left bg-transparent border-none p-0 cursor-pointer rounded-sm hover:underline hover:text-text-strong focus-ring-accent`}
      >
        <PenLine size={11} className="lucide-inline mr-1" aria-hidden="true" />
        {path}
      </button>
      {editorError && (
        <span role="presentation" className="block basis-full min-w-0" onClick={(e) => e.stopPropagation()}>
          {/* The hand-off is on: this list holds no unsaved input. */}
          <ErrorNotice
            id={errorId}
            variant="inline"
            className="whitespace-normal"
            message={i18nT('pages.artifactsPage.open_doc_in_editor_failed', { reason: editorError })}
            onDismiss={clearEditorError}
            askAgent
            testId="session-doc-editor-error"
          />
        </span>
      )}
    </>
  )
}

/** A single unsaved session-document row (from "your chats"). Leading star
 * materializes it into a real, starred artifact; clicking the row opens the
 * read-only preview (same gesture as ArtifactRow's click-to-open). Shares the
 * same columns as ArtifactRow so both live in one unified table. */
export function SessionDocRow({ d, busy, onMaterialize, onPreview, edgeRight = false }: { d: SessionDoc; busy: boolean; onMaterialize: (path: string, sessionKey?: string) => void; onPreview?: (d: SessionDoc) => void; edgeRight?: boolean }) {
  const ftype = docFileType(d.path)
  return (
    <tr
      className={`group/docrow transition-colors hover:bg-bg-hover ${onPreview ? 'cursor-pointer' : ''}`}
      onClick={onPreview ? () => onPreview(d) : undefined}
      // Keyboard twin of the click: the row is focusable and Enter/Space open
      // the preview. The target guard keeps keys from the nested star button
      // (its own Enter/Space bubble up here) from ALSO opening the preview —
      // and preventDefault on those would cancel the star's native click.
      tabIndex={onPreview ? 0 : undefined}
      onKeyDown={onPreview ? (e) => {
        if (e.target !== e.currentTarget) return
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPreview(d) }
      } : undefined}
    >
      <td className="px-2.5 py-2 border-b border-border text-center">
        <SessionDocStar d={d} busy={busy} onMaterialize={onMaterialize} />
      </td>
      <td className="px-2.5 py-2 border-b border-border">
        <div className="flex items-center gap-1.5 min-w-0">
          <FileText size={13} className="text-ok shrink-0" />
          <span className="text-sm text-text-strong font-medium truncate">{d.name}</span>
        </div>
        <SessionDocPath path={d.path} className="block text-[11px] text-muted truncate max-w-[420px]" />
      </td>
      <td className="px-2.5 py-2 border-b border-border"><code className="text-[12px] text-muted">—</code></td>
      <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted">{ftype}</td>
      <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted truncate max-w-[180px]" title={d.session_title}>{d.session_title}</td>
      <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted">—</td>
      {/* eslint-disable-next-line jsx-a11y/control-has-associated-label -- the Tags column, empty because a session document carries none. A cell of a plain data <table> has role `cell`: it is named by its contents and an empty one is legitimately unnamed, associated with the column by the header's `th`. The rule reads every `td` as a grid's `gridcell` widget. */}
      <td className="px-2.5 py-2 border-b border-border"></td>
      <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted whitespace-nowrap">{_timeAgo(isoToTs(d.updated_at))}</td>
      {/* This row has no Actions controls, but it shares the pinned column, so
          its trailing cell must pin too — otherwise the scrolling columns show
          through where the pin sits. Same opaque base + overlay (zebra by real
          DOM position + hover) + gated seam as ArtifactRow. */}
      <td className="sticky right-0 bg-card px-2.5 py-2 border-b border-border">
        <div aria-hidden className="absolute inset-0 -z-10 transition-colors [.table-striped_tbody_tr:nth-child(even)_&]:bg-[var(--card-hl)] group-hover/docrow:bg-bg-hover" />
        {edgeRight && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
        {edgeRight && <div aria-hidden="true" className="pointer-events-none absolute right-full top-0 bottom-0 w-6 bg-gradient-to-l from-card to-transparent" />}
      </td>
    </tr>
  )
}

/** The compact table view of the local artifact library (flat —
 * rendered while any filter is active, when folder scoping is bypassed). */
export function LibraryTable({
  items,
  sort,
  onSort,
  onOpen,
  onDelete,
  deletingSlug,
  onTogglePin,
  pinningSlug,
  sessionDocs = [],
  onMaterialize,
  onPreviewDoc,
  materializingPath = null,
}: {
  items: Artifact[]
  sort: SortState
  onSort: (key: SortKey) => void
  onOpen: (slug: string) => void
  onDelete?: (a: Artifact) => void
  deletingSlug: string | null
  onTogglePin: (a: Artifact) => void
  pinningSlug: string | null
  sessionDocs?: SessionDoc[]
  onMaterialize?: (path: string, sessionKey?: string) => void
  /** Row click opens the read-only session-doc preview. */
  onPreviewDoc?: (d: SessionDoc) => void
  materializingPath?: string | null
}) {
  // The pinned Actions column's seam is painted only while the scroller hides
  // columns. Auto layout means the ROWS set scrollWidth (a filter emptying
  // rows, a locale switch re-labelling headers, a webfont load), none of which
  // resize the scroller's own box — so the table is the observed content node.
  const [attachScroller, edges, , attachTable] = useScrollEdges<HTMLDivElement>()
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  return (
    <>
      <div ref={attachScroller} className="overflow-x-auto">
        <table ref={attachTable} className="w-full border-collapse table-striped">
          <LibraryTableHead sort={sort} onSort={onSort} edgeRight={edges.right} />
          <tbody>
            {items.map((a) => (
              <ArtifactRow key={a.slug} a={a} onOpen={onOpen} onDelete={onDelete} deletingSlug={deletingSlug} onTogglePin={onTogglePin} pinningSlug={pinningSlug} edgeRight={edges.right} />
            ))}
            {onMaterialize && sortSessionDocs(sessionDocs, sort).map((d) => (
              <SessionDocRow key={d.path} d={d} busy={materializingPath === d.path} onMaterialize={onMaterialize} onPreview={onPreviewDoc} edgeRight={edges.right} />
            ))}
          </tbody>
        </table>
      </div>
      {/* The dimmed row controls carry their reason in a `title`, which a coarse
          pointer never shows, so the reason needs a visible channel. LAST for the
          same reason the folder menu's row is last: arriving on disconnect above
          the rows would shift one under a mid-aim pointer, and here that misses
          the control and opens the artifact instead. Outside the horizontal
          scroller so panning the columns cannot carry it off screen. */}
      {/* Sticky because last-in-DOM alone puts it below the fold in a long
          library: the row travels up to the scrollport's bottom edge and only
          settles when the region's end scrolls in. `bg-bg` must stay opaque —
          while travelling it covers `bg-card` rows. */}
      {!connected && (
        <OfflineReasonRow testId="artifact-table-offline-reason" className="sticky bottom-0 z-[1] bg-bg px-2.5 py-1.5" message={connecting ? i18nT('app.gateway_connecting') : undefined} />
      )}
    </>
  )
}


/** Folder header row in the tree table: collapsible (chevron / row click),
 * draggable (reorder among siblings, nest elsewhere), droppable. */
export function FolderRow({ folder, folders, depth, expanded, onToggle, actions, dropHighlight = false }: {
  folder: ArtifactFolder
  folders: ArtifactFolder[]
  depth: number
  expanded: boolean
  onToggle: (id: string) => void
  actions: FolderActions
  /** True while the active drag hovers anywhere over this folder's region
   * (header row or any row inside it) — lights the whole folder up. */
  dropHighlight?: boolean
}) {
  const stats = folderSubtreeStats(folders, folder.id)
  const Chevron = expanded ? ChevronDown : ChevronRight
  const renaming = actions.renamingId === folder.id
  const rowRef = useRef<HTMLTableRowElement | null>(null)
  const restoreRowFocus = (reason: 'enter' | 'escape' | 'blur') => {
    if (reason !== 'blur') requestAnimationFrame(() => rowRef.current?.focus({ preventScroll: true }))
  }
  return (
    <DndDroppable id={`folder-row-drop:${folder.id}`} data={{ type: 'folder-drop', folderId: folder.id }}>
      {({ setNodeRef: setDropRef, isOver }) => (
        <DndDraggable id={`folder-row:${folder.id}`} data={{ type: 'folder', id: folder.id, name: folder.name } satisfies LibraryDrag}>
          {({ setNodeRef: setDragRef, listeners, isDragging }) => (
            <tr
              ref={(el) => { setDropRef(el); setDragRef(el); rowRef.current = el }}
              tabIndex={-1}
              {...(renaming ? {} : listeners)}
              onClick={() => { if (!renaming) onToggle(folder.id) }}
              style={{ opacity: isDragging ? 0.4 : 1 }}
              className={`group cursor-pointer transition-colors focus-ring-accent-inset ${isOver || dropHighlight ? 'bg-accent/15' : 'hover:bg-bg-hover'}`}
            >
              <td colSpan={9} className="px-2.5 py-1.5 border-b border-border" style={depth > 0 ? { paddingLeft: `${10 + depth * 20}px` } : undefined}>
                <div className={`flex items-center gap-1.5 rounded transition-shadow ${isOver || dropHighlight ? 'ring-2 ring-inset ring-accent/50 px-1 -mx-1' : ''}`}>
                  {renaming ? (
                    <>
                      <Chevron size={13} className="text-muted shrink-0" />
                      <FolderGlyph folder={folder} size={14} open={expanded} />
                      <span className="min-w-0 flex-1 max-w-[280px]">
                        <FolderNameInput
                          initial={folder.name}
                          placeholder={i18nT('pages.artifactsPage.rename_folder')}
                          onCommit={(name) => actions.onRenameSubmit(folder, name)}
                          onCancel={actions.onRenameCancel}
                          onClose={restoreRowFocus}
                        />
                      </span>
                    </>
                  ) : (
                    // The row is not a tab stop (tabIndex -1 is only the rename
                    // editor's focus return) and the ⋯ menu has no expand item,
                    // so this button is the keyboard's only way into a folder.
                    // A sibling of the menu button, never its parent. It stops
                    // the click so the row's own handler does not toggle twice.
                    <button
                      type="button"
                      aria-expanded={expanded}
                      onClick={(e) => { e.stopPropagation(); onToggle(folder.id) }}
                      className="flex items-center gap-1.5 min-w-0 p-0 bg-transparent border-none rounded cursor-pointer text-left focus-ring-accent"
                    >
                      <Chevron size={13} aria-hidden className="text-muted shrink-0" />
                      <FolderGlyph folder={folder} size={14} open={expanded} />
                      <span className="text-sm text-text-strong font-medium truncate">{folder.name}</span>
                    </button>
                  )}
                  <span className="text-[11px] text-muted">
                    {stats.artifactCount}{stats.subfolderCount > 0 ? ` · ${i18nT('pages.artifactsPage.folder', { count: stats.subfolderCount })}` : ''}
                  </span>
                  {/* The cell spans the whole table, which scrolls sideways on a
                      phone, so `ml-auto` would park the always-visible touch menu
                      past the viewport edge. Touch keeps it inline after the count. */}
                  <span className="ml-auto [@media(hover:none)]:ml-0 opacity-0 group-hover:opacity-100 has-[:focus-visible]:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity">
                    <FolderMenu folder={folder} folders={folders} actions={actions} />
                  </span>
                </div>
              </td>
            </tr>
          )}
        </DndDraggable>
      )}
    </DndDroppable>
  )
}

/** Nested, collapsible tree table (browse mode): folders in pre-order with
 * their artifacts indented beneath, Unfiled at the end. Collapsed by default —
 * expansion is client-local (localStorage), by design (§2.5). */
export function LibraryTree({ items, sort, onSort, folders, expandedIds, onToggleExpand, folderActions, onOpen, onDelete, deletingSlug, onTogglePin, pinningSlug, overFolderId, dragActive, sessionDocs = [], onMaterialize, onPreviewDoc, materializingPath = null }: {
  items: Artifact[]
  sort: SortState
  onSort: (key: SortKey) => void
  folders: ArtifactFolder[]
  expandedIds: ReadonlySet<string>
  onToggleExpand: (id: string) => void
  folderActions: FolderActions
  onOpen: (slug: string) => void
  onDelete?: (a: Artifact) => void
  deletingSlug: string | null
  onTogglePin: (a: Artifact) => void
  pinningSlug: string | null
  /** Folder the active drag currently hovers (''=Unfiled, null=none). */
  overFolderId: string | null
  /** True while any library drag is in flight. */
  dragActive: boolean
  sessionDocs?: SessionDoc[]
  onMaterialize?: (path: string, sessionKey?: string) => void
  /** Row click opens the read-only session-doc preview. */
  onPreviewDoc?: (d: SessionDoc) => void
  materializingPath?: string | null
}) {
  // See LibraryTable: the pinned Actions seam is gated on measured overflow,
  // and auto layout makes the table (not the scroller's box) the content node.
  const [attachScroller, edges, , attachTable] = useScrollEdges<HTMLDivElement>()
  // Names the Unfiled drop lane from its own visible "Unfiled N" text rather
  // than a duplicate translated string. Instance-scoped because two trees can
  // mount at once (library page + a side panel) and a repeated id would point
  // both lanes at the first one's label.
  const unfiledLabelId = useId()
  const docsLabelId = useId()
  const folderIds = new Set(folders.map(f => f.id))
  const byFolder = new Map<string, Artifact[]>()
  for (const a of items) {
    // Dangling folder_id (deleted folder) degrades to Unfiled.
    const fid = a.folder_id && folderIds.has(a.folder_id) ? a.folder_id : ''
    const bucket = byFolder.get(fid)
    if (bucket) bucket.push(a)
    else byFolder.set(fid, [a])
  }
  const rows: React.ReactNode[] = []
  const walk = (parentId: string, depth: number, visited: Set<string>) => {
    for (const f of childFolders(folders, parentId)) {
      if (visited.has(f.id) || depth > 20) continue
      visited.add(f.id)
      const expanded = expandedIds.has(f.id)
      rows.push(
        <FolderRow
          key={`folder:${f.id}`}
          folder={f}
          folders={folders}
          depth={depth}
          expanded={expanded}
          onToggle={onToggleExpand}
          actions={folderActions}
          dropHighlight={overFolderId === f.id}
        />,
      )
      if (expanded) {
        for (const a of byFolder.get(f.id) || []) {
          rows.push(
            <ArtifactRow
              key={a.slug}
              a={a}
              onOpen={onOpen}
              onDelete={onDelete}
              deletingSlug={deletingSlug}
              onTogglePin={onTogglePin}
              pinningSlug={pinningSlug}
              indent={depth + 1}
              dropFolderId={f.id}
              dropHighlight={overFolderId === f.id}
              edgeRight={edges.right}
            />,
          )
        }
        walk(f.id, depth + 1, visited)
      }
    }
  }
  walk('', 0, new Set())
  const unfiled = byFolder.get('') || []
  const unfiledHot = overFolderId === ''
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  return (
    <>
      <div ref={attachScroller} className="overflow-x-auto">
      <table ref={attachTable} className="w-full border-collapse table-striped">
        <LibraryTableHead sort={sort} onSort={onSort} edgeRight={edges.right} />
        <tbody>
          {rows}
          {folders.length > 0 && (
            <DndDroppable id="unfiled-lane" data={{ type: 'folder-drop', folderId: '' }}>
              {({ setNodeRef, isOver }) => (
                <tr ref={setNodeRef} aria-labelledby={unfiledLabelId} className={`transition-colors ${isOver || unfiledHot ? 'bg-accent/15' : ''}`}>
                  <td colSpan={9} className="px-2.5 border-b border-border" style={{ paddingTop: dragActive ? 10 : 6, paddingBottom: dragActive ? 10 : 6 }}>
                    <div className={`flex items-center gap-2 rounded transition-all ${
                      dragActive ? `border border-dashed px-2 py-1.5 ${isOver || unfiledHot ? 'border-accent text-text' : 'border-border text-muted'}` : ''
                    }`}>
                      <span id={unfiledLabelId} className="text-[11px] uppercase tracking-[.04em] text-muted font-medium">
                        {i18nT('pages.artifactsPage.unfiled')} {unfiled.length}
                      </span>
                      {dragActive && (
                        <span className="text-[11px] text-muted italic">{i18nT('pages.artifactsPage.drop_here_to_unfile')}</span>
                      )}
                    </div>
                  </td>
                </tr>
              )}
            </DndDroppable>
          )}
          {unfiled.map((a) => (
            <ArtifactRow
              key={a.slug}
              a={a}
              onOpen={onOpen}
              onDelete={onDelete}
              deletingSlug={deletingSlug}
              onTogglePin={onTogglePin}
              pinningSlug={pinningSlug}
              dropFolderId={folders.length > 0 ? '' : undefined}
              dropHighlight={unfiledHot}
              edgeRight={edges.right}
            />
          ))}
          {onMaterialize && sessionDocs.length > 0 && (
            // Its own labelled lane, so the Unfiled count above is not read as
            // covering these rows (#9910). Not a DndDroppable: a session doc has
            // no store slug to file, so there is no drop target to offer.
            <tr aria-labelledby={docsLabelId}>
              <td colSpan={9} className="px-2.5 border-b border-border" style={{ paddingTop: 6, paddingBottom: 6 }}>
                <span id={docsLabelId} className="text-[11px] uppercase tracking-[.04em] text-muted font-medium">
                  {i18nT('pages.artifactsPage.from_your_chats')} · {sessionDocs.length}
                </span>
              </td>
            </tr>
          )}
          {onMaterialize && sortSessionDocs(sessionDocs, sort).map((d) => (
            <SessionDocRow key={d.path} d={d} busy={materializingPath === d.path} onMaterialize={onMaterialize} onPreview={onPreviewDoc} edgeRight={edges.right} />
          ))}
        </tbody>
      </table>
      </div>
      {/* See LibraryTable: LAST, so arriving on disconnect cannot shift a row
          under a mid-aim pointer, and outside the scroller so panning keeps it.
          Sticky for the same below-the-fold reason, on the same opaque token. */}
      {!connected && (
        <OfflineReasonRow testId="artifact-table-offline-reason" className="sticky bottom-0 z-[1] bg-bg px-2.5 py-1.5" message={connecting ? i18nT('app.gateway_connecting') : undefined} />
      )}
    </>
  )
}

