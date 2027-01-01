import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'
import { useState, useMemo, useEffect, useId, useRef, useCallback } from 'react'
import { matchPath, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Bookmark, Globe, X, Loader2, LayoutDashboard, Table as TableIcon, Folder as FolderIcon, FolderPlus, ChevronDown, Star, FileText, FilePlus, Shapes } from 'lucide-react'
import { useCollapseOnScroll, CHROME_ATTR } from '../hooks/useCollapseOnScroll'
import { DndContext, DragOverlay, MeasuringStrategy, type DragEndEvent, type DragStartEvent } from '@dnd-kit/core'
import SegmentedControl from '../components/SegmentedControl'
import { api } from '../api/client'
import { frontUntilRead } from '../api/readGate'
import { PageHeader, Btn, SearchInput, EmptyState, Input } from '../components/ui'
import ErrorNotice, { HiddenWhileWaiting } from '../components/ErrorNotice'
import SimpleSelect from '../components/SimpleSelect'
import { useIsMobile } from '../hooks/useIsMobile'
import { useMenuOpensDialog } from '../hooks/useMenuOpensDialog'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator } from '../components/ui/dropdown-menu'
import ArtifactFolderDeleteDialog from '../components/ArtifactFolderDeleteDialog'
import { DndActiveProbe } from '../components/dnd'
import { useArtifactFolders, useInvalidateArtifactFolders, useMoveArtifactToFolder, type MoveArtifactOptions } from '../hooks/useArtifactFolders'
import useMoveUndo from '../hooks/useMoveUndo'
import MoveUndoBar from '../components/MoveUndoBar'
import { AnimatePresence } from 'framer-motion'
import { useDndSensors } from '../hooks/useDndSensors'
import { childFolders, isDescendantFolder, folderSubtreeStats } from '../utils/artifactFolderTree'
import { useCloudDeploymentEnabled } from '../hooks/useCloudDeploymentEnabled'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_ARTIFACT_DEPLOY } from '../utils/previewFlags'
import { IMPORT_ACCEPT } from '../lib/artifactImport'
import { haptic } from '../lib/haptic'
import type { Artifact, ArtifactFolder, PublishProviderDescriptor, SessionDoc } from '../types'
import { docFileType, FolderColorSwatches, FolderGlyph, FolderNameInput, LibraryTable, LibraryTree } from '../components/library/LibraryTable'
import SessionDocPreview from '../components/library/SessionDocPreview'
import ArtifactScopeChips, { type ArtifactChatScopeParam } from '../components/library/ArtifactScopeChips'
import type { SortKey, SortState, LibraryDrag, FolderActions } from '../components/library/LibraryTable'
import { useColumnCount } from '../hooks/useColumnCount'
import { useConfirm } from '../components/ConfirmDialog'
import PageIntro from '../components/PageIntro'
import { usePageIntro } from '../hooks/usePageIntro'
import { appPathname } from '../lib/basePath'

import { i18nT } from '../i18n/t'
import { LiveSitesNotice } from '../components/library/LiveSiteLink'
import { uiLocation } from '../uiLocations/uiLocation'
import { useGuideSelection } from '../guide/guidePredicates'

import { KIND_OPTIONS, ARTIFACT_SORT_STORAGE_KEY, readPersistedSort, sortArtifacts } from './artifactsPageModel'
import {
  artifactLibraryCollision,
  snapOverlayToCursor,
  FolderCard,
  FolderCardGrid,
  FolderBreadcrumbBar,
} from './ArtifactsPageFolders'
import { type GridEntry, VIRTUALIZE_AT, LibraryMasonry } from './ArtifactsPageGallery'
import { CollapsibleChrome, SessionDocsGallery, RemoteBrowseSection } from './ArtifactsPageSections'
import { useArtifactsPageCreate } from './useArtifactsPageCreate'
import { ArtifactsSideNav, type LibrarySelection } from './ArtifactsPageSideNav'
import { ArtifactsHome, ArtifactCardGrid } from './ArtifactsPageHome'
import { ArtifactsQuickCreate } from './ArtifactsPageQuickCreate'

export { VIRTUALIZE_AT } from './ArtifactsPageGallery'

export default function ArtifactsPage() {  const navigate = useNavigate()
  const qc = useQueryClient()
  // Hides the AWS deploy console entry when the platform withholds cloud
  // deployment — otherwise the option is visible and only explains itself after
  // a click.
  const cloudDeployEnabled = useCloudDeploymentEnabled()
  // Artifact Deploy is a Feature Preview: the route stays reachable, but the
  // product does not offer it until the operator opts in, because every door
  // leads to spending in a real AWS account and to content on the open internet.
  const deployPreview = usePreviewFlag(PREVIEW_ARTIFACT_DEPLOY)
  const [typedFilter, setFilter] = useState('')
  // A phone's keyboard puts a space behind each word it suggests.
  const filter = typedFilter.trim()
  const isMobile = useIsMobile()
  const [tagFilter, setTagFilter] = useState('')
  const [kindFilter, setKindFilter] = useState<string>('')
  // Default to "All" artifacts, but remember the last visit's choice: if the
  // user last selected "Starred", start there again.
  const [pinnedOnly, setPinnedOnly] = useState(
    () => safeGetItem('mc-artifacts-pinned-only') === '1',
  )
  const [view, setView] = useState<'grid' | 'table'>(
    () => (safeGetItem('mc-artifacts-view') === 'table' ? 'table' : 'grid'),
  )
  // Table column sort persists beside the view choice; null renders the
  // server's order, and stale storage safely falls back to that default.
  const [sort, setSort] = useState<SortState>(readPersistedSort)
  const handleSort = useCallback((key: SortKey) => {
    const next: SortState = sort?.key !== key
      ? { key, dir: 'asc' }
      : sort.dir === 'asc'
        ? { key, dir: 'desc' }
        : null
    setSort(next)
    safeSetItem(ARTIFACT_SORT_STORAGE_KEY, JSON.stringify(next))
  }, [sort])

  // ── Folder browse scope ──────────────────────────────────────
  // The open folder rides the URL (?folder=<id>) so gallery navigation is
  // back-button-friendly and linkable. Any active filter bypasses folder
  // scoping entirely — matches show flat across all folders.
  const [searchParams, setSearchParams] = useSearchParams()
  const currentFolderId = searchParams.get('folder') || ''
  // The root ('') is All artifacts on a desktop, where an empty URL is Home: a
  // breadcrumb's root segment or leaving a deleted top-level folder lands on
  // the full list it names. A phone has no Home, so its root stays the bare URL.
  const openFolder = useCallback((folderId: string) => {
    setSearchParams(folderId ? { folder: folderId } : isMobile ? {} : { scope: 'all' }, { replace: false })
  }, [setSearchParams, isMobile])
  const { folders } = useArtifactFolders()
  // ── Chat scope ───────────────────────────────────────────────
  // ?touched_by=<slot> and ?chat_folder=<id> narrow the library to what one
  // chat, or the chats filed in one sidebar folder, created, read or edited.
  // The server resolves both. Each renders as a dismissible chip, and like any
  // other filter an active scope lists matches flat across all folders.
  const touchedByScope = searchParams.get('touched_by') || ''
  const chatFolderScope = searchParams.get('chat_folder') || ''
  const chatScopeActive = !!(touchedByScope || chatFolderScope)
  const clearChatScope = useCallback((param: ArtifactChatScopeParam) => {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete(param)
      return next
    }, { replace: false })
  }, [setSearchParams])
  const filtersActive = !!(filter || tagFilter || kindFilter || pinnedOnly || chatScopeActive)
  // Unsaved session documents are not artifact records, so a chat scope (which
  // the server applies to records only) hides them like a tag or star filter does.
  const hideSessionDocs = pinnedOnly || !!tagFilter || chatScopeActive
  // If the URL points at a deleted/unknown folder, treat it as root rather
  // than showing a phantom empty view.
  const scopeFolderId = folders.some(f => f.id === currentFolderId) ? currentFolderId : ''

  // ── Side list (desktop) ──────────────────────────────────────
  // Home, All artifacts or one folder, carried by the URL like the folder
  // scope: `?folder=<id>`, `?scope=all`, or neither for Home. A phone keeps the
  // folder cards and has no Home, so none of this applies there.
  const sideNav = !isMobile
  const selection: LibrarySelection = scopeFolderId
    ? { kind: 'folder', id: scopeFolderId }
    : searchParams.get('scope') === 'all' ? { kind: 'all' } : { kind: 'home' }
  const selectNav = useCallback((sel: LibrarySelection) => {
    setSearchParams(
      sel.kind === 'folder' ? { folder: sel.id } : sel.kind === 'all' ? { scope: 'all' } : {},
      { replace: false },
    )
  }, [setSearchParams])
  // "All artifacts" lists every artifact flat, across folders, like a filter.
  const flatAll = sideNav && selection.kind === 'all'
  // The Starred toggle is not offered on Home, so a persisted Starred choice
  // must not take Home over either.
  const isHome = sideNav && selection.kind === 'home'
    && !(filter || tagFilter || kindFilter || chatScopeActive)

  // Tree expansion for the table view — client-local by design (§2.5):
  // collapsed by default, expanded ids persisted per browser.
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(() => {
    try {
      const raw = JSON.parse(safeGetItem('mc-artifact-folders-expanded') || '[]')
      return new Set(Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : [])
    } catch { return new Set() }
  })
  const toggleExpanded = useCallback((id: string) => {
    setExpandedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      safeSetItem('mc-artifact-folders-expanded', JSON.stringify([...next]))
      return next
    })
  }, [])

  const invalidateFolders = useInvalidateArtifactFolders()
  // The folder saves that run, and why one was refused since `stay` was last asked. A refusal goes when its mutation
  // saves again, as that one's own error does. `keptBy` has the refusals that keep the user here, for the banner: a
  // mutation knows the error of its latest save alone. They go the same way.
  const runningSaves = useRef(new Set<Promise<unknown>>())
  const saveRefused = useRef<{ create?: unknown; update?: unknown }>({})
  const [keptBy, setKeptBy] = useState<{ create?: unknown; update?: unknown }>({})
  const untilSaved = <T,>(by: 'create' | 'update', save: Promise<T>) => {
    delete saveRefused.current[by]
    setKeptBy(kept => ({ ...kept, [by]: undefined }))
    const over = save.catch(e => { saveRefused.current[by] = e; seenErrors.current.push(e) }).finally(() => { runningSaves.current.delete(over) })
    runningSaves.current.add(over)
    return save
  }
  const createFolderMut = useMutation({
    mutationFn: (body: { name: string; parent_id?: string }) => untilSaved('create', api.createArtifactFolder(body)),
    onSuccess: invalidateFolders,
  })
  const updateFolderMut = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { name?: string; parent_id?: string; order?: number; icon?: string; color?: string }; onCommitted?: () => void }) =>
      untilSaved('update', api.updateArtifactFolder(id, body)),
    // Optimistic, mirroring ChatSidebar's folder mutation: the drag-move undo
    // offer (useMoveUndo) requires its `apply` to make the destination visible
    // at once — an armed offer is DROPPED the moment live state stops matching
    // it, so a folder move that only became visible on the post-settle refetch
    // would retire its own offer in the gap between ack and refetch.
    onMutate: async ({ id, body }) => {
      await qc.cancelQueries({ queryKey: ['artifact-folders'] })
      const before = qc.getQueryData<{ folders: ArtifactFolder[] }>(['artifact-folders'])?.folders.find(f => f.id === id)
      qc.setQueryData<{ folders: ArtifactFolder[] }>(['artifact-folders'], old =>
        old ? { ...old, folders: old.folders.map(f => (f.id === id ? { ...f, ...body } : f)) } : old,
      )
      return { id, body, before }
    },
    // The ack rides the mutation VARIABLES: TanStack Query's observer only
    // invokes the LATEST call's per-call callbacks, so a per-call
    // `mutate(..., { onSuccess })` would drop the ack whenever a rename/color/
    // order mutation started before the drag's PATCH settled — and the drag's
    // undo offer would never go live.
    onSuccess: (_data, vars) => vars.onCommitted?.(),
    // Field-scoped compare-and-set rollback, NOT a whole-list snapshot restore:
    // a snapshot taken before this mutation would clobber every LATER
    // concurrent optimistic change (another move, a rename) when this one
    // fails. Restore only the fields this mutation set, and only where the
    // cache still holds this mutation's own optimistic value.
    onError: (_err, _vars, ctx) => {
      if (!ctx?.before) return
      const { id, body, before } = ctx
      qc.setQueryData<{ folders: ArtifactFolder[] }>(['artifact-folders'], old =>
        old ? {
          ...old,
          folders: old.folders.map(f => {
            if (f.id !== id) return f
            const cur = { ...f } as Record<string, unknown>
            const opt = body as Record<string, unknown>
            const prev = before as unknown as Record<string, unknown>
            for (const k of Object.keys(opt)) if (cur[k] === opt[k]) cur[k] = prev[k]
            return cur as unknown as ArtifactFolder
          }),
        } : old,
      )
    },
    onSettled: invalidateFolders,
  })
  // A mutation like the create and rename above, so a refused delete reaches
  // the page banner (mutErr).
  const deleteFolderMut = useMutation({
    mutationFn: ({ folder, deleteContents }: { folder: ArtifactFolder; deleteContents: boolean }) =>
      api.deleteArtifactFolder(folder.id, deleteContents),
    onSettled: (_data, _err, { folder }) => {
      // If we were inside the deleted subtree, pop back to its parent.
      if (scopeFolderId && isDescendantFolder(folders, folder.id, scopeFolderId)) {
        openFolder(folder.parent_id || '')
      }
      invalidateFolders()
    },
  })
  const [deletingFolder, setDeletingFolder] = useState<ArtifactFolder | null>(null)
  const moveArtifact = useMoveArtifactToFolder()

  const [creatingFolder, setCreatingFolder] = useState(false)
  const [newFolderColor, setNewFolderColor] = useState('')
  // Which folder is being renamed, and from where. A folder can show in the
  // side list AND in the main column (a tree row, a subfolder card); two
  // autofocused editors would steal focus from each other and the blur would
  // close the rename, so only the site that opened it draws the editor.
  const [renaming, setRenaming] = useState<{ id: string; site: 'nav' | 'main' } | null>(null)
  const renamingFolderId = renaming?.id ?? null
  const setRenamingFolderId = useCallback((id: string | null) => {
    setRenaming(id ? { id, site: 'main' } : null)
  }, [])
  const [folderRenameAnnouncement, setFolderRenameAnnouncement] = useState('')

  // The emoji icon is derived by a background LLM task server-side after
  // create/rename — refetch shortly after so it pops in without a reload.
  const scheduleIconRefetch = useCallback(() => {
    window.setTimeout(() => qc.invalidateQueries({ queryKey: ['artifact-folders'] }), 5000)
    window.setTimeout(() => qc.invalidateQueries({ queryKey: ['artifact-folders'] }), 15000)
  }, [qc])

  const handleNewFolder = useCallback(() => { setNewFolderColor(''); setCreatingFolder(true) }, [])
  // New folder opens a name field from the phone's add menu, which must not take
  // the focus back as it closes.
  const addMenuLayer = useMenuOpensDialog()
  const commitNewFolder = useCallback((name: string) => {
    setCreatingFolder(false)
    // In the gallery, create inside the folder being browsed; the tree view
    // creates at root (nest afterwards via drag or the folder menu).
    // With the side list, a new folder goes inside the selected folder in
    // either view.
    const parent = sideNav
      ? scopeFolderId
      : view === 'grid' && !filtersActive ? scopeFolderId : ''
    createFolderMut.mutate({
      name,
      ...(parent ? { parent_id: parent } : {}),
      ...(newFolderColor ? { color: newFolderColor } : {}),
    })
    scheduleIconRefetch()
  }, [createFolderMut, sideNav, view, filtersActive, scopeFolderId, newFolderColor, scheduleIconRefetch])
  const {
    addFileInputRef,
    addError,
    setAddError,
    pickHint,
    setPickHint,
    addArtifactMut,
    handleAddArtifact,
    handleAddArtifactFile,
    newArtifactMut,
    handleNewArtifact,
    newCanvasMut,
    handleNewCanvas,
  } = useArtifactsPageCreate({ qc, navigate, invalidateFolders, view, filtersActive, scopeFolderId, sideNav })

  const folderActions = useMemo<FolderActions>(() => ({
    onOpen: openFolder,
    onRename: (f) => setRenamingFolderId(f.id),
    onMove: (f, newParentId) => {
      if (isDescendantFolder(folders, f.id, newParentId)) return
      if ((f.parent_id || '') !== newParentId) updateFolderMut.mutate({ id: f.id, body: { parent_id: newParentId } })
    },
    onDelete: (f) => {
      // An empty folder (no artifacts, no subfolders anywhere in its subtree)
      // has nothing at stake — delete it immediately, no choice dialog.
      const stats = folderSubtreeStats(folders, f.id)
      if (stats.artifactCount === 0 && stats.subfolderCount === 0) {
        deleteFolderMut.mutate({ folder: f, deleteContents: false })
        return
      }
      setDeletingFolder(f)
    },
    onSetColor: (f, color) => {
      if ((f.color || '') !== color) updateFolderMut.mutate({ id: f.id, body: { color } })
    },
    renamingId: renamingFolderId,
    onRenameSubmit: (f, name) => {
      setRenamingFolderId(null)
      if (name && name !== f.name) {
        setFolderRenameAnnouncement('')
        updateFolderMut.mutate({ id: f.id, body: { name }, onCommitted: () => setFolderRenameAnnouncement(i18nT('pages.artifactsPage.folder_renamed_to', { name })) })
        scheduleIconRefetch()
      }
    },
    onRenameCancel: () => setRenamingFolderId(null),
  }), [openFolder, updateFolderMut, deleteFolderMut, folders, renamingFolderId, scheduleIconRefetch, setRenamingFolderId])
  // The side list's copy: a rename it opens shows its own editor only, and a
  // rename opened in the main column shows none here.
  const navFolderActions = useMemo<FolderActions>(() => ({
    ...folderActions,
    onRename: (f) => setRenaming({ id: f.id, site: 'nav' }),
    renamingId: renaming?.site === 'nav' ? renaming.id : null,
  }), [folderActions, renaming])
  const mainFolderActions = useMemo<FolderActions>(() => ({
    ...folderActions,
    renamingId: renaming?.site === 'main' ? renaming.id : null,
  }), [folderActions, renaming])

  const confirmDeleteFolder = useCallback(async (deleteContents: boolean) => {
    if (!deletingFolder) return
    try {
      await deleteFolderMut.mutateAsync({ folder: deletingFolder, deleteContents })
    } catch {
      // The refusal is held in deleteFolderMut.error and shown on the page banner.
    } finally {
      setDeletingFolder(null)
    }
  }, [deletingFolder, deleteFolderMut])

  // With no server-side filter the list is the same unfiltered read the tag
  // options below make, so it takes their cache entry: one request per open
  // or refetch answers both.
  const listFiltered = !!(tagFilter || kindFilter || chatScopeActive)
  const { data, isLoading, error, refetch } = useQuery<{ artifacts: Artifact[]; output_cap?: number }>({
    queryKey: listFiltered
      ? ['artifacts', { tag: tagFilter, kind: kindFilter, touchedBy: touchedByScope, chatFolder: chatFolderScope }]
      : ['artifacts', 'all-tags'],
    queryFn: ctx =>
      frontUntilRead(ctx, () => api.artifacts({
        tag: tagFilter || undefined,
        kind: kindFilter || undefined,
        touchedBy: touchedByScope || undefined,
        chatFolder: chatFolderScope || undefined,
      })),
  })

  // Separate unfiltered query that drives the tag dropdown options so users
  // can switch between tags without first resetting to "all tags". Without
  // this, allTags would be derived only from currently-filtered results and
  // co-occurring tags would disappear when one is selected.
  const allTagsQ = useQuery<{ artifacts: Artifact[]; output_cap?: number }>({
    queryKey: ['artifacts', 'all-tags'],
    queryFn: () => api.artifacts({}),
  })
  const allTagsData = allTagsQ.data

  // Memoized so hooks depending on `artifacts` (the undo-bar useCallback and
  // the tag/starred useMemos) see a stable reference between fetches — the
  // bare `|| []` fallback minted a fresh array every render, which the
  // exhaustive-deps rule flags once per consuming hook.
  const artifacts = useMemo(() => data?.artifacts || [], [data?.artifacts])

  // ── Drag-move undo ────────────────────────────────────────────────────────
  // The offer's whole lifecycle — pending until the server acks, one-way to
  // gone, superseded latched on a third-party placement, plus the 8s deadline
  // and its hover hold — lives in useMoveUndo (ChatSidebar's session drag is
  // the precedent). This surface supplies only the deps that are specific to
  // the library: where an artifact (or a folder) sits, how to move it, and
  // whether a folder id is still real. Two instances because the library has
  // two draggable kinds with different locate/apply pairs; only DRAG-initiated
  // moves arm them ("Move to folder…" menus name their destination). The two
  // offers share ONE visual slot: arming either DISMISSES the other, so a
  // displaced offer is retired rather than hidden — a hidden-but-live offer
  // would resurrect when the winner retires, and its exiting bar would hold a
  // second ⌘Z listener able to undo a move the user no longer sees.
  const locateArtifact = useCallback((slug: string) => {
    // The unfiltered list sees every artifact; the filtered one is a fallback
    // for the brief window before the all-tags query has resolved. Both are
    // patched optimistically by useMoveArtifactToFolder, so either is current.
    const a = allTagsData?.artifacts?.find(x => x.slug === slug)
      ?? artifacts.find(x => x.slug === slug)
    // `undefined` = artifact gone (retire the offer); `null` = unfiled root.
    return a ? (a.folder_id || null) : undefined
  }, [allTagsData, artifacts])
  const libFolderExists = useCallback(
    (folderId: string) => folders.some(f => f.id === folderId),
    [folders],
  )
  const applyArtifactMove = useCallback((slug: string, folderId: string | null, opts?: MoveArtifactOptions) => {
    moveArtifact(slug, folderId ?? '', opts)
  }, [moveArtifact])
  const {
    offer: artifactMove,
    arm: armArtifactMove,
    undo: undoArtifactMove,
    dismiss: dismissArtifactMove,
    bar: artifactUndoBar,
  } = useMoveUndo({ locate: locateArtifact, apply: applyArtifactMove, folderExists: libFolderExists })
  const locateLibFolder = useCallback((folderId: string) => {
    const f = folders.find(x => x.id === folderId)
    // `undefined` = folder deleted (retire the offer); `null` = top level.
    return f ? (f.parent_id || null) : undefined
  }, [folders])
  const applyLibFolderMove = useCallback((folderId: string, parentId: string | null, opts?: MoveArtifactOptions) => {
    // Same guards as the drop site: undo replays the ORIGIN parent, and if the
    // origin was dragged inside this folder's own subtree meanwhile, replaying
    // it would create a cycle the server rejects — no-op instead (the offer is
    // already retired by then, so nothing lingers on screen).
    if (parentId && (parentId === folderId || isDescendantFolder(folders, folderId, parentId))) return
    updateFolderMut.mutate({ id: folderId, body: { parent_id: parentId ?? '' }, onCommitted: opts?.onCommitted })
  }, [folders, updateFolderMut])
  const {
    offer: folderMove,
    arm: armFolderMove,
    undo: undoFolderMove,
    dismiss: dismissFolderMove,
    bar: folderUndoBar,
  } = useMoveUndo({ locate: locateLibFolder, apply: applyLibFolderMove, folderExists: libFolderExists })

  // ── Library drag-and-drop ─────────────────────────────────────────────────
  // One DndContext covers both views. Artifact → folder-drop moves it; folder
  // → folder-drop nests it into the target, cycle-guarded. (Folders sort
  // alphabetically, so there is no manual sibling reorder.)
  //
  // Split mouse/touch sensors so a finger can both SCROLL and drag; the split
  // and its WebKit reasoning live in the shared hook. 6px of mouse travel is
  // this surface's own choice: a plain click opens the card, so the threshold
  // has to clear a click without demanding a long drag. No keyboard sensor -
  // this DndContext files things rather than sorting a ring, so the sortable
  // coordinate getter would have nothing to walk.
  const dndSensors = useDndSensors({ distance: 6 })
  const [activeDrag, setActiveDrag] = useState<LibraryDrag | null>(null)
  // The folder the drag is currently over (''=unfile target, null=none) —
  // drives group highlighting: hovering anywhere over an expanded folder's
  // region (its rows included) lights the whole folder up as the drop target.
  const [overFolderId, setOverFolderId] = useState<string | null>(null)
  const handleDragOver = useCallback((e: { over: DragEndEvent['over'] }) => {
    const o = e.over?.data.current as { type?: string; folderId?: string } | undefined
    setOverFolderId(o?.type === 'folder-drop' ? (o.folderId ?? '') : null)
  }, [])
  // The one place the drag mirror is torn down: end, cancel and the
  // reconciler below all go through it so none can leave a piece behind.
  const resetLibraryDrag = useCallback(() => {
    setActiveDrag(null)
    setOverFolderId(null)
  }, [])
  const handleDragStart = useCallback((e: DragStartEvent) => {
    // Past the sensor's hold/distance constraint: the card is really picked up.
    haptic('medium')
    const d = e.active.data.current as LibraryDrag | undefined
    if (d?.type === 'artifact' || d?.type === 'folder') setActiveDrag(d)
  }, [])
  const handleDragEnd = useCallback((e: DragEndEvent) => {
    resetLibraryDrag()
    const a = e.active.data.current as LibraryDrag | undefined
    const o = e.over?.data.current as { type?: string; folderId?: string } | undefined
    if (!a || o?.type !== 'folder-drop') return
    const target = o.folderId ?? ''
    const dest = target ? folders.find(f => f.id === target) : undefined
    if (a.type === 'artifact') {
      // arm() performs the move AND parks its inverse; a drop back onto the
      // folder the artifact already sits in arms (and moves, and dismisses)
      // nothing.
      if ((a.folderId || '') === target) return
      // Past the guards: the move really arms, so the drop seats here and a
      // same-folder release is felt as nothing, like a release over empty space.
      haptic('light')
      dismissFolderMove()
      armArtifactMove({
        itemKey: a.slug,
        fromFolderId: a.folderId || null,
        toFolderId: target || null,
        toFolderName: dest?.name ?? null,
        toFolderColor: dest?.color,
        itemTitle: a.name,
      })
      return
    }
    // Folder drop = nest into the target (cycle-guarded — a folder can never
    // be dropped into itself or its own subtree). Siblings sort
    // alphabetically, so there is no manual reorder: a same-parent drop is a
    // no-op.
    if (a.id === target) return
    if (isDescendantFolder(folders, a.id, target)) return
    const dragged = folders.find(f => f.id === a.id)
    if (!dragged) return
    if ((dragged.parent_id || '') === target) return
    haptic('light')
    dismissArtifactMove()
    armFolderMove({
      itemKey: a.id,
      fromFolderId: dragged.parent_id || null,
      toFolderId: target || null,
      toFolderName: dest?.name ?? null,
      toFolderColor: dest?.color,
      itemTitle: dragged.name,
    })
  }, [folders, armArtifactMove, armFolderMove, dismissArtifactMove, dismissFolderMove, resetLibraryDrag])
  const handleDragCancel = resetLibraryDrag
  // Which DndContexts hold an active drag, as reported by DndActiveProbe. A
  // ref, not state: the probe writes it from a layout effect and the
  // reconciler reads it from a passive effect in the same commit.
  const dndActiveContexts = useRef(new Set<string>())
  const reportDndActive = useCallback((id: string, active: boolean) => {
    if (active) dndActiveContexts.current.add(id)
    else dndActiveContexts.current.delete(id)
  }, [])
  // Reconcile the mirror with dnd-kit's store after every commit: a live
  // mirror with no context reporting a drag is a gesture whose end dnd-kit
  // never delivered. Deliberately dependency-free, and two ref reads wide.
  useEffect(() => {
    if (activeDrag === null && overFolderId === null) return
    if (dndActiveContexts.current.size > 0) return
    resetLibraryDrag()
  })

  const allTags = useMemo(() => {
    const s = new Set<string>()
    for (const a of allTagsData?.artifacts || []) for (const t of a.tags || []) s.add(t)
    return Array.from(s).sort()
  }, [allTagsData])

  // Registered publish providers gate the ENTIRE remote-browse surface: the
  // public edition ships an empty registry, so this resolves to [] and no
  // remote section renders (zero extra requests beyond this one probe).
  const providersQ = useQuery<{ providers: PublishProviderDescriptor[] }>({
    queryKey: ['publish-providers', 'widget'],
    queryFn: () => api.getArtifactPublishProviders('widget'),
    staleTime: 300_000,
  })
  const providersData = providersQ.data
  const discoveryProviders = useMemo(
    () =>
      (providersData?.providers || []).filter(
        (p) =>
          // `available: false` means the provider's tooling is not installed on
          // this machine, so every browse request it could make fails. The
          // publish picker still lists such a provider — publishing installs the
          // tooling on first use, so hiding the destination there would make it
          // undiscoverable — but browsing has no equivalent: there is nothing to
          // list and no action in this section that would install anything, so
          // its only possible rendering is an error card. Omitted by older
          // gateways, hence the explicit `!== false` rather than a truthy test.
          p.available !== false &&
          (p.discovery_model.list_mine ||
            p.discovery_model.list_shared_with_me ||
            p.discovery_model.list_public),
      ),
    [providersData],
  )

  const visible = useMemo(() => {
    let list = artifacts
    if (pinnedOnly) list = list.filter((a) => a.pinned)
    if (!filter) return list
    const q = filter.toLowerCase()
    return list.filter(
      (a) =>
        a.name.toLowerCase().includes(q) ||
        a.slug.toLowerCase().includes(q) ||
        (a.description || '').toLowerCase().includes(q) ||
        (a.session_title || '').toLowerCase().includes(q),
    )
  }, [artifacts, filter, pinnedOnly])

  // Column-sorted rows for the table views. The tree view buckets by folder
  // after sorting, so rows sort within each folder. The gallery has no
  // columns, so it keeps the server's order.
  const sortedVisible = useMemo(() => sortArtifacts(visible, sort), [visible, sort])

  // Browse-mode gallery scoping: no filters → only artifacts filed in the open
  // folder (a dangling folder_id degrades to unfiled). Any filter active →
  // flat matches across all folders (§2.6), except a folder picked in the
  // desktop side list: the heading names it, so a filter narrows inside it.
  // The tree table buckets for itself.
  const sideNavFolder = sideNav && !!scopeFolderId
  const scopedVisible = useMemo(() => {
    if ((filtersActive && !sideNavFolder) || flatAll) return visible
    const ids = new Set(folders.map(f => f.id))
    return visible.filter(a => {
      const fid = a.folder_id && ids.has(a.folder_id) ? a.folder_id : ''
      return fid === scopeFolderId
    })
  }, [visible, filtersActive, sideNavFolder, flatAll, folders, scopeFolderId])
  // The table's rows for one selected folder in the side list: that folder's
  // own artifacts, column-sorted, rather than the whole tree.
  const sortedScoped = useMemo(() => sortArtifacts(scopedVisible, sort), [scopedVisible, sort])
  const tableShowsFolder = sideNavFolder

  // Subfolder cards shown above the gallery masonry (browse mode only). The
  // side list already shows the top level, so with it only a folder's own
  // subfolders get cards.
  const subfolders = useMemo(
    () => (filtersActive || flatAll || (sideNav && !scopeFolderId) ? [] : childFolders(folders, scopeFolderId)),
    [filtersActive, flatAll, sideNav, folders, scopeFolderId],
  )
  // Artifacts filed directly in each folder, for the side list's counts.
  const folderCounts = useMemo(() => {
    const m = new Map<string, number>()
    for (const a of allTagsData?.artifacts || []) {
      if (a.folder_id) m.set(a.folder_id, (m.get(a.folder_id) ?? 0) + 1)
    }
    return m
  }, [allTagsData])

  // Up to three preview artifacts per subfolder card — direct children first,
  // then deeper descendants, so every folder card gives a visual glimpse of
  // what's filed inside it.
  const folderPreviews = useMemo(() => {
    const map = new Map<string, Artifact[]>()
    for (const f of subfolders) {
      const direct = artifacts.filter((a) => (a.folder_id || '') === f.id)
      let pool = direct
      if (direct.length < 3) {
        const deeper = artifacts.filter(
          (a) => a.folder_id && a.folder_id !== f.id && isDescendantFolder(folders, f.id, a.folder_id),
        )
        pool = [...direct, ...deeper]
      }
      map.set(f.id, pool.slice(0, 3))
    }
    return map
  }, [subfolders, artifacts, folders])

  const deleteMut = useMutation({
    mutationFn: (slug: string) => api.deleteArtifact(slug),
    // The folder cards' counts come from the folder list, so a removal
    // re-reads it along with the artifact list.
    onSuccess: invalidateFolders,
  })

  const pinMut = useMutation({
    mutationFn: ({ slug, pinned }: { slug: string; pinned: boolean }) => api.setArtifactPinned(slug, pinned),
    onSuccess: (_data, { slug, pinned }) => {
      // Patch the detail entry too, so opening the artifact right after starring
      // shows the new state instead of a stale chip for up to staleTime. Same
      // shape-preserving spread useArtifactFolders uses — never invalidate this
      // key for a pin: a content refetch can move an open editor's baseline.
      qc.setQueryData(
        ['artifact', slug],
        (old: Artifact | undefined) => (old ? { ...old, pinned } : old),
      )
      qc.invalidateQueries({ queryKey: ['artifacts'] })
    },
  })
  const handleTogglePin = useCallback((a: Artifact) => {
    pinMut.mutate({ slug: a.slug, pinned: !a.pinned })
  }, [pinMut])
  const pinningSlug = pinMut.isPending ? (pinMut.variables as { slug: string }).slug : null

  // "All" view firehose: non-code docs produced across all sessions. Only
  // fetched when All is active (Starred is the default, so this stays idle then).
  const sessionDocsQ = useQuery<{ docs: SessionDoc[] }>({
    queryKey: ['artifact-session-docs'],
    queryFn: () => api.artifactSessionDocs(),
    // Home lists these in its output row whatever the Starred choice is.
    enabled: (isHome || !pinnedOnly) && !chatScopeActive,
    staleTime: 30_000,
  })
  // A suffixed slug means the canonical one still serves the older artifact, so without
  // surfacing it the user cannot tell the two apart. Non-fatal, hence its own notice.
  const [collisionNotice, setCollisionNotice] = useState<{ slug: string; collidedWith: string } | null>(null)
  const collisionNoticeRef = useRef<HTMLDivElement | null>(null)
  // The star lives in table/tree rows too, which can sit a viewport below this
  // notice, so bring it into view rather than trusting it to be on screen.
  useEffect(() => {
    if (!collisionNotice) return
    collisionNoticeRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
    collisionNoticeRef.current?.focus?.()
  }, [collisionNotice])
  // Read-only preview of an unsaved session doc (row click). Lives at the page
  // so all three views (gallery / table / tree) share one modal instance.
  const [previewDoc, setPreviewDoc] = useState<SessionDoc | null>(null)
  const handlePreviewDoc = useCallback((d: SessionDoc) => setPreviewDoc(d), [])
  // A successful save's ONLY other effects are removals — the row unmounts,
  // the preview closes — so without this notice the save is indistinguishable
  // from the document vanishing. Transient by design: it acknowledges, then
  // gets out of the way (the new card in the library above is the durable
  // evidence). role="status" on the render makes it a polite live region.
  const [savedNotice, setSavedNotice] = useState<{ name: string } | null>(null)
  useEffect(() => {
    if (!savedNotice) return
    const t = setTimeout(() => setSavedNotice(null), 6_000)
    return () => clearTimeout(t)
  }, [savedNotice])
  const materializeMut = useMutation({
    mutationFn: ({ path, sessionKey }: { path: string; sessionKey?: string }) => api.materializeArtifact(path, sessionKey),
    onSuccess: (data, vars) => {
      // Only a colliding promote may replace the notice: clearing it here would
      // wipe an unread warning when the next document promotes cleanly.
      if (data?.slug_collided_with) {
        setCollisionNotice({ slug: data.slug, collidedWith: data.slug_collided_with })
      } else {
        // The collision banner already says "your document was saved as …",
        // so the plain acknowledgment only renders for the clean case —
        // both at once would announce the same save twice.
        setSavedNotice({ name: vars.path.split(/[\\/]/).pop() || vars.path })
      }
      // A materialize started from the preview modal finishes the modal's job:
      // the document is now a real artifact (its row unmounts), so close the
      // preview rather than leave it showing a doc that no longer exists.
      setPreviewDoc((prev) => (prev && prev.path === vars.path ? null : prev))
      qc.invalidateQueries({ queryKey: ['artifacts'] })
      qc.invalidateQueries({ queryKey: ['artifact-session-docs'] })
    },
  })
  const handleMaterialize = useCallback(
    (path: string, sessionKey?: string) => materializeMut.mutate({ path, sessionKey }),
    [materializeMut],
  )
  const materializingPath = materializeMut.isPending
    ? ((materializeMut.variables as { path: string } | undefined)?.path ?? null)
    : null
  const sessionDocs = useMemo(() => {
    let docs = (sessionDocsQ.data?.docs || []).filter((d) => !d.saved)
    if (kindFilter) docs = docs.filter((d) => docFileType(d.path) === kindFilter)
    if (filter) {
      const q = filter.toLowerCase()
      docs = docs.filter((d) =>
        d.name.toLowerCase().includes(q) ||
        d.path.toLowerCase().includes(q) ||
        (d.session_title || '').toLowerCase().includes(q))
    }
    return docs
  }, [sessionDocsQ.data, filter, kindFilter])

  const handleOpen = useCallback((slug: string) => navigate(`/artifacts/${slug}`), [navigate])

  const gridEntries = useMemo<GridEntry[]>(
    () => scopedVisible.map((a) => ({ kind: 'local' as const, key: a.slug, art: a })),
    [scopedVisible],
  )
  // The library is where an artifact is chosen; opening one makes the pick,
  // reported by the artifact's own page (ArtifactDetailPage).
  // Home lists every record (filed ones included), so it offers a pick
  // whenever the library holds one; the other views offer what they draw.
  const homeArtifacts = allTagsData?.artifacts ?? artifacts
  useGuideSelection('artifact_open', {
    selected: false,
    available: isHome ? homeArtifacts.length > 0 : gridEntries.length > 0,
  })

  const { confirm, confirmDialog, confirmOpen } = useConfirm()
  const deleteHeld = useOwnerOnlyAction('artifact.delete')
  const folderContentsHeld = useOwnerOnlyAction('artifact_folder.delete_contents')
  const handleDelete = useCallback(async (a: Artifact) => {
    if (confirmOpen || (deleteMut.isPending && deleteMut.variables === a.slug)) return
    const slug = a.slug
    const ok = await confirm({
      title: i18nT('pages.artifactsPage.remove_from_library'),
      // The catalog string holds a paragraph break. Splitting it avoids pre-line, which would
      // let the slug add breaks of its own.
      body: i18nT('pages.artifactsPage.remove_artifact_confirm', { slug }).split('\n\n').map((paragraph, i) => (
        <p key={i} className="mt-2 first:mt-0">{paragraph}</p>
      )),
      confirmLabel: i18nT('pages.artifactsPage.remove_from_library'),
    })
    if (ok) deleteMut.mutate(slug)
  }, [confirm, confirmOpen, deleteMut])

  const errMessage = error ? (error instanceof Error ? error.message : String(error)) : null
  const asMessage = (e: unknown) => (e instanceof Error ? e.message : String(e))
  // pinMut and the folder mutations report here too: the star and the folder
  // controls live inside rows the library components own, so the page banner
  // is the one surface every one of them can reach.
  const mutErr = deleteMut.error
    ? asMessage(deleteMut.error)
    : addArtifactMut.error
      ? asMessage(addArtifactMut.error)
      : newArtifactMut.error
        ? asMessage(newArtifactMut.error)
        : newCanvasMut.error
          ? asMessage(newCanvasMut.error)
          : materializeMut.error
          ? asMessage(materializeMut.error)
          : pinMut.error
            ? asMessage(pinMut.error)
            : createFolderMut.error
              ? asMessage(createFolderMut.error)
              : updateFolderMut.error
                ? asMessage(updateFolderMut.error)
                : deleteFolderMut.error
                  ? asMessage(deleteFolderMut.error)
                  : null
  const resetMutErrors = () => {
    deleteMut.reset(); addArtifactMut.reset(); newArtifactMut.reset(); newCanvasMut.reset(); materializeMut.reset()
    pinMut.reset(); createFolderMut.reset(); updateFolderMut.reset(); deleteFolderMut.reset()
    setAddError(null)
    saveRefused.current = {}
    setKeptBy({})
  }
  // The errors that stand, in the order they came. While `keptBy` has one of them, the banner shows the latest.
  const errors: unknown[] = [error, ...[deleteMut, addArtifactMut, newArtifactMut, newCanvasMut, materializeMut, pinMut, createFolderMut, updateFolderMut, deleteFolderMut].map(m => m.error), addError, ...Object.values(saveRefused.current), ...Object.values(keptBy)].filter(Boolean)
  const seenErrors = useRef<unknown[]>([])
  const byArrival = [...seenErrors.current.filter(e => errors.includes(e)), ...errors.filter(e => !seenErrors.current.includes(e))]
  useEffect(() => { seenErrors.current = byArrival })
  // The inline folder-name inputs (new folder, rename) are the only unsaved
  // drafts on this page; the filter box is a query, not content.
  const handoffSafe = !creatingFolder && !renamingFolderId
  // For a chat that the page guide asked for, read when it is ready: with a folder name
  // open, or this visit over, the user stays where they are.
  const staysHere = useRef(false)
  useEffect(() => {
    staysHere.current = !handoffSafe
    return () => { staysHere.current = true }
  }, [handoffSafe])
  // A press on the guide's button saves an open folder name, and only this page shows a refusal. So the
  // page is left when no save runs any more, and a refusal keeps the user here, for one press.
  const stay = async () => {
    while (runningSaves.current.size) await Promise.all(runningSaves.current)
    const refused = saveRefused.current
    saveRefused.current = {}
    setKeptBy(refused)
    return Object.keys(refused).length > 0 || staysHere.current || !matchPath('/artifacts', appPathname()) || undefined
  }
  const intro = usePageIntro('artifacts')
  const introVisit = useId()

  // Hooks must run before the `isLoading` early return below, so the scroll
  // wiring lives here rather than beside the JSX it feeds.
  //
  // Measure once so the gallery and page use the same column count. Small
  // galleries are content-sized; one-column LibraryList uses the page scroller.
  const [galleryWidthRef, cols] = useColumnCount(300)
  // Without remote sections, multi-column masonry fills the remaining page
  // height and owns the axis. That mode must not add a nearly travel-free outer
  // scroller where a swipe would stop after a few pixels.
  // Remote lists are independent content below the saved gallery. Keep them
  // in normal page flow rather than shrinking them into a height-locked column.
  // Use provider capability, not asynchronously loaded rows, so pending, empty,
  // filtered, and failed remote reads all keep the same scroll ownership.
  // A desktop draws the card grid in page flow, never the virtualized masonry.
  // While the page guide shows, the page scrolls too: above a height-locked gallery
  // it would leave a low window no room for the cards.
  const galleryOwnsScroll = !sideNav && view === 'grid' && gridEntries.length >= VIRTUALIZE_AT && cols > 1
    && discoveryProviders.length === 0 && !intro.shown
  // Hide-on-scroll for the page's own chrome. At 390x844 the title, subtitle,
  // heading row and filter rows pin 317px — 38% of the viewport — above a 527px
  // gallery. This is only reachable when the masonry owns the axis (so, several
  // columns on a short viewport); at one column the chrome scrolls away with the
  // page instead, which tracks the finger 1:1 and needs no animation, no
  // threshold and no settle window.
  //
  // Narrow only: at desktop heights the chrome is a small fraction of the column
  // and moving it on scroll would be motion nobody asked for.
  const chromeHostRef = useRef<HTMLDivElement | null>(null)
  const chromeCollapsed = useCollapseOnScroll(chromeHostRef, isMobile && galleryOwnsScroll)

  if (isLoading) return <>{confirmDialog}<div className="p-6 text-muted">{i18nT('pages.artifactsPage.loading')}</div></>

  // Both controls below are rendered ONCE and placed differently per width, not
  // duplicated per branch: the view switcher owns a framer `layoutId`, and two
  // live elements sharing one id fight over the same animated indicator.
  const viewSwitcher = (
    <SegmentedControl
      segments={[
        { key: 'grid', label: i18nT('pages.artifactsPage.gallery'), icon: <LayoutDashboard size={13} />, tooltip: i18nT('pages.artifactsPage.masonry_preview_gallery') },
        { key: 'table', label: i18nT('pages.artifactsPage.table'), icon: <TableIcon size={13} />, tooltip: i18nT('pages.artifactsPage.compact_table') },
      ]}
      value={view}
      onChange={(v) => { setView(v); safeSetItem('mc-artifacts-view', v) }}
      layoutId="artifact-view"
      // This control sits in a content-hugging group, so measuring that
      // group only measures the control itself and the collapse never
      // settles. Even on its own line the two labelled segments do not fit
      // beside the create actions at 320px, and they are the widest thing
      // in the row.
      collapse={false}
      compact={isMobile}
    />
  )
  const starredToggle = (
    <div className="inline-flex items-center rounded-lg border border-border bg-bg-elevated p-0.5" role="group" aria-label={i18nT('pages.artifactsPage.filter_starred')}>
      <button
        type="button"
        onClick={() => { setPinnedOnly(true); safeSetItem('mc-artifacts-pinned-only', '1') }}
        aria-pressed={pinnedOnly}
        {...uiLocation('artifacts.starred')}
        className={`px-2.5 py-1 rounded-md text-[12px] font-medium transition-colors cursor-pointer border-none inline-flex items-center gap-1 ${pinnedOnly ? 'bg-accent text-accent-fg' : 'bg-transparent text-muted hover:text-text'}`}
      >
        <Star size={12} className={pinnedOnly ? 'fill-current' : ''} /> {i18nT('pages.artifactsPage.starred')}
      </button>
      <button
        type="button"
        onClick={() => { setPinnedOnly(false); safeSetItem('mc-artifacts-pinned-only', '0') }}
        aria-pressed={!pinnedOnly}
        className={`px-2.5 py-1 rounded-md text-[12px] font-medium transition-colors cursor-pointer border-none ${!pinnedOnly ? 'bg-accent text-accent-fg' : 'bg-transparent text-muted hover:text-text'}`}
      >
        {i18nT('pages.artifactsPage.all')}
      </button>
    </div>
  )

  // Scroll ownership and the hide-on-scroll wiring are decided above, before the
  // `isLoading` early return, because hooks cannot run after it.
  return (
    <>
      {confirmDialog}
      {/* One DndContext spans the side list, breadcrumb, folder cards and
          gallery/table so artifacts and folders can be dragged between all
          of them. It renders no DOM of its own. */}
      <DndContext
        sensors={dndSensors}
        collisionDetection={artifactLibraryCollision}
        measuring={{ droppable: { strategy: MeasuringStrategy.Always } }}
        onDragStart={handleDragStart}
        onDragOver={handleDragOver}
        onDragEnd={handleDragEnd}
        onDragCancel={handleDragCancel}
      >
      <DndActiveProbe report={reportDndActive} />
      <div className="flex-1 min-h-0 flex">
      {sideNav && (
        <ArtifactsSideNav
          selection={selection}
          onSelect={selectNav}
          folders={folders}
          actions={navFolderActions}
          expandedIds={expandedIds}
          onToggleExpand={toggleExpanded}
          totalCount={allTagsData?.artifacts?.length ?? artifacts.length}
          counts={folderCounts}
          creatingFolder={creatingFolder}
          newFolderColor={newFolderColor}
          onPickNewFolderColor={setNewFolderColor}
          onCommitNewFolder={commitNewFolder}
          onCancelNewFolder={() => setCreatingFolder(false)}
          onNewFolder={handleNewFolder}
        />
      )}
      {/* The scroll host carries NO padding of its own: `PageHeader` brings the
        * page gutter with it, and doubling that would put the title 32px in
        * while the cards it labels stay at 16px. The gutter lives on the inner
        * content wrapper instead.
        *
        * The header sits INSIDE this element so that, when the page owns the
        * axis, it scrolls away with the content by physics — 1:1 with the
        * finger, no animation and no threshold. When the masonry owns the axis
        * this element does not scroll, and the header collapses instead. */}
      <div
        ref={chromeHostRef}
        data-testid="artifacts-scroll-host"
        className={`flex-1 min-w-0 min-h-0 flex flex-col ${
          galleryOwnsScroll ? 'overflow-hidden' : 'overflow-y-auto'
        }`}
      >
        {/* shrink-0 so flex cannot absorb the header the way it absorbed the
          * folder region: inside an `overflow-hidden` column a squeezed child
          * has nothing able to scroll it back into view. */}
        <div className="shrink-0">
          <CollapsibleChrome collapsed={chromeCollapsed}>
            <PageHeader title={i18nT('pages.artifactsPage.artifacts')} subtitle={i18nT('pages.artifactsPage.widgets_files_and_snippets_live_tracked_with_ver')} />
          </CollapsibleChrome>
        </div>
      <div
        ref={intro.contentRef}
        tabIndex={intro.focusable ? -1 : undefined}
        className={`px-4 md:px-6 ${intro.focusable ? 'outline-none' : ''} ${
          galleryOwnsScroll ? 'flex flex-col flex-1 min-h-0' : 'pb-8'
        }`}
      >
        {intro.shown && <PageIntro page="artifacts" className="pl-rail-offset-0 pr-rail-offset-0" visit={introVisit} stay={stay} onClose={intro.close} onTurnOff={intro.turnOff} />}
        {/* No hand-off while a folder-name input (new folder / rename) is
            open — its text is unsaved and the hand-off unmounts this page.
            Otherwise every failure here is a read or an action on persisted
            artifacts, so nothing is lost. */}
        <ErrorNotice
          message={Object.values(keptBy).some(Boolean) ? asMessage(byArrival.at(-1)) : errMessage || mutErr || addError}
          onDismiss={resetMutErrors}
          askAgent={handoffSafe}
          className="mb-4 animate-rise"
        />
        {pickHint && (
          <div role="status" className="mb-4 flex items-start gap-3 text-[13px] text-muted pl-rail-offset-0 pr-rail-offset-0">
            <span className="flex-1 min-w-0">{pickHint}</span>
            <Btn aria-label={i18nT('app.dismiss')} onClick={() => setPickHint(null)} className="shrink-0"><X className="lucide-inline" /></Btn>
          </div>
        )}
        {/* Auxiliary reads (tag options, remote providers, session docs): each
            failure gets its own notice + Retry so the section it feeds does
            not simply vanish. Same hand-off decision as the banner above. The
            tag read hits the same endpoint as the list, so while the list's own
            failure is up its notice would only repeat that one. */}
        {([
          [allTagsQ, 'all-tags'],
          [providersQ, 'providers'],
          [sessionDocsQ, 'session-docs'],
        ] as const).map(([q, id]) => q.isError && !(id === 'all-tags' && errMessage) && (
          <div key={id} className="mb-4 flex items-start gap-2">
            <ErrorNotice message={asMessage(q.error)} askAgent={handoffSafe} className="flex-1" />
            <HiddenWhileWaiting message={asMessage(q.error)}><Btn onClick={() => q.refetch()} className="shrink-0">{i18nT('pages.artifactsPage.retry')}</Btn></HiddenWhileWaiting>
          </div>
        ))}
        {/* The public-web links on the entries come from one site listing. */}
        <LiveSitesNotice askAgent={handoffSafe} />

        {savedNotice && (
          <div className="mb-4 bg-ok-subtle border border-ok/20 rounded-lg pl-rail-offset-3 pr-rail-offset-3 py-3 flex items-center gap-3 animate-rise" role="status">
            <Star size={16} className="text-ok shrink-0" aria-hidden="true" />
            <div className="flex-1 min-w-0 text-sm text-ok break-words">
              {i18nT('pages.artifactsPage.saved_to_library_notice', { name: savedNotice.name })}
            </div>
            {/* Filled, with the strong edge: the plain edge vanishes on the tint. */}
            <Btn aria-label={i18nT('app.dismiss')} onClick={() => setSavedNotice(null)} className="text-ok/60 hover:text-ok shrink-0 border-border-strong bg-bg-elevated"><X className="lucide-inline" /></Btn>
          </div>
        )}
        {collisionNotice && (
          <div ref={collisionNoticeRef} tabIndex={-1} className="mb-4 bg-warn-subtle border border-warn/20 rounded-lg pl-rail-offset-3 pr-rail-offset-3 py-3 flex items-start gap-3 animate-rise" role="status">
            <span className="text-warn text-lg shrink-0"><AlertTriangle className="lucide-inline" aria-hidden="true" /></span>
            <div className="flex-1 min-w-0">
              <div className="text-sm text-warn font-medium">{i18nT('pages.artifactsPage.promote_slug_taken_title')}</div>
              <div className="text-[13px] text-warn/90 mt-0.5 break-words">
                {i18nT('pages.artifactsPage.promote_slug_taken_body', { slug: collisionNotice.slug, taken: collisionNotice.collidedWith })}
              </div>
              {/* Both slugs are addresses the cards never render, so each needs
                * its own way in. Slugs run long, so stack before overflowing.
                * The opaque fill keeps each button's edge visible on the warn tint. */}
              <div className="flex flex-col sm:flex-row sm:items-center gap-2 mt-2 min-w-0">
                <Btn className="min-w-0 break-all text-left border-border-strong bg-bg-elevated" onClick={() => handleOpen(collisionNotice.slug)}>
                  {i18nT('pages.artifactsPage.promote_slug_taken_open', { slug: collisionNotice.slug })}
                </Btn>
                <Btn className="min-w-0 break-all text-left border-border-strong bg-bg-elevated" onClick={() => handleOpen(collisionNotice.collidedWith)}>
                  {i18nT('pages.artifactsPage.promote_slug_taken_open_older', { taken: collisionNotice.collidedWith })}
                </Btn>
              </div>
            </div>
            <Btn aria-label={i18nT('app.dismiss')} onClick={() => setCollisionNotice(null)} className="text-warn/60 hover:text-warn shrink-0 border-border-strong bg-bg-elevated"><X className="lucide-inline" /></Btn>
          </div>
        )}

        {/* Collapses with the page title on the way down. The heading row and
          * the filters are the other 180px of the 317px of pinned chrome; the
          * breadcrumb and folder cards below stay put because they are content,
          * not chrome. */}
        <CollapsibleChrome collapsed={chromeCollapsed} outsetX>
        {/* `flex-wrap` moves the ACTION GROUP to its own line when the title
          * cannot share one with it — it does not let the button row itself
          * wrap, which is what would cost the row its ranking. Without it the
          * title is the flex item that gives, and at 320px it is squeezed to a
          * few pixels while the view switcher still hangs off the right edge. */}
        <div className="flex items-center justify-between gap-3 mb-3 flex-wrap pl-rail-offset-0 pr-rail-offset-0">
          <h3 className="text-sm font-semibold text-text-strong">
            {!sideNav
              ? i18nT('pages.artifactsPage.your_artifacts')
              : selection.kind === 'folder'
                ? (folders.find(f => f.id === selection.id)?.name ?? '')
                : selection.kind === 'all'
                  ? i18nT('pages.artifactsPage.all_artifacts')
                  : i18nT('pages.artifactsPage.home')}
          </h3>
          <div className="flex items-center gap-2">
            {/* Phone: a split button. Creating a blank document is the common
              * verb and gets the zero-click path; importing a file keeps its
              * muscle memory one click away under the caret. A desktop gets
              * the quick-create tiles below the toolbar instead, which carry
              * the registered UI locations. */}
            {isMobile && (
            <div className="flex items-center">
              <Btn
                onClick={handleNewArtifact}
                disabled={newArtifactMut.isPending}
                className="flex items-center gap-1.5 rounded-r-none"
                title={i18nT('pages.artifactsPage.start_a_new_blank_document_in_the_library')}
                {...uiLocation('artifacts.new-mobile')}
              >
                {newArtifactMut.isPending ? <Loader2 size={13} className="animate-spin" /> : <FilePlus size={13} />} {i18nT('pages.artifactsPage.new_artifact')}
              </Btn>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Btn
                    // On a phone this menu also holds the folder action, so an
                    // add-only name would under-promise its contents — and the
                    // name is all a screen reader gets from a chevron.
                    aria-label={i18nT('pages.artifactsPage.more_actions')}
                    disabled={addArtifactMut.isPending}
                    // The caret holds only a 13px icon, so its content box is
                    // ~7px shorter than the labelled half next to it (whose
                    // text line-height sets the split button's height). The
                    // parent centres it, which shows as a gap above AND below
                    // the caret — `self-stretch` makes it take the row's height
                    // instead, keeping the seam a single continuous edge without
                    // pinning a literal height that the label's font would
                    // outgrow.
                    className="rounded-l-none border-l-0 px-1 self-stretch"
                  >
                    {addArtifactMut.isPending ? <Loader2 size={13} className="animate-spin" /> : <ChevronDown size={13} />}
                  </Btn>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" onCloseAutoFocus={addMenuLayer.onCloseAutoFocus}>
                  <DropdownMenuItem onSelect={handleAddArtifact}>
                    <FileText size={13} className="text-muted shrink-0" /> {i18nT('pages.artifactsPage.import_from_a_file')}
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={handleNewCanvas} disabled={newCanvasMut.isPending} data-testid="artifacts-new-canvas">
                    {newCanvasMut.isPending ? <Loader2 size={13} className="animate-spin shrink-0" /> : <Shapes size={13} className="text-muted shrink-0" />} {i18nT('pages.artifactsPage.new_canvas')}
                  </DropdownMenuItem>
                  {/* On a phone this menu is also where the folder action lives:
                    * three peer controls do not fit a 320px line in the wide
                    * locales (fr/it/bn run ~40% longer than en), and clipping
                    * one off the edge is the only worse outcome than moving it
                    * one tap away. Creating is the row's verb, so creating is
                    * what keeps the visible slot. */}
                  {isMobile && (
                    <>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem onSelect={() => addMenuLayer.openField(handleNewFolder)}>
                        <FolderPlus size={13} className="text-muted shrink-0" /> {i18nT('pages.artifactsPage.new_folder')}
                      </DropdownMenuItem>
                    </>
                  )}
                  {/* Deploy LEAVES the page rather than filtering it, so on a
                    * phone it is the one control in the toolbar that can move
                    * behind a tap without costing anything: keeping it visible
                    * is what forced the filter row to wrap and left a lone
                    * right-floated button on a line of its own. */}
                  {isMobile && cloudDeployEnabled && deployPreview && (
                    <>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem onSelect={() => navigate('/deploy')}>
                        <Globe size={13} className="text-muted shrink-0" /> {i18nT('pages.artifactsPage.artifact_deploy')}
                      </DropdownMenuItem>
                    </>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
            )}
            <Input
              ref={addFileInputRef}
              type="file"
              accept={IMPORT_ACCEPT}
              aria-label={i18nT('pages.artifactsPage.add_a_file_from_your_computer_to_the_library')}
              className="hidden"
              onChange={handleAddArtifactFile}
            />
            {/* On a phone the view switcher moves down to pair with the Starred
              * toggle: both answer "what am I looking at", and putting them on
              * one justified row gives the toolbar's last line a left AND a
              * right edge instead of a single stranded control. */}
            {!isMobile && viewSwitcher}
          </div>
        </div>
        {/* Narrow-first toolbar: one control per row, every row spanning the
          * full content width, so the four rows share one left edge and one
          * right edge. A single `flex-wrap` row is what produced the scatter —
          * it broke wherever the widths happened to land (search + kind on one
          * line, a right-floated Deploy alone on the next, a left-aligned
          * toggle on a third), giving every line a different x. From `md` up
          * `md:contents` dissolves the mobile grouping wrappers so the same
          * children are direct flex items again and the desktop row is
          * byte-for-byte the layout it was. */}
        <div className="flex flex-col gap-2 mb-3 pl-rail-offset-0 pr-rail-offset-0 md:flex-row md:flex-wrap md:items-center">
            <SearchInput
              placeholder={i18nT('pages.artifactsPage.filter_by_name_slug_description')}
              value={typedFilter}
              onChange={(e) => setFilter(e.target.value)}
            />
            {/* The "all" row of each filter is the empty string, the value both
                filters initialise to. SimpleSelect routes '' through an internal
                sentinel, so it stays a selectable option as long as '' is present
                in `options` — which is why it leads each array and takes its
                visible label from the matching `optionLabels` slot. */}
            <div className="flex gap-2 md:contents">
              <div className="flex-1 min-w-0 md:flex-initial">
                <SimpleSelect
                  options={[...KIND_OPTIONS]}
                  optionLabels={KIND_OPTIONS.map((k) => (k ? i18nT('pages.artifactsPage.kind_option', { kind: k }) : i18nT('pages.artifactsPage.all_kinds')))}
                  value={kindFilter}
                  aria-label={i18nT('pages.artifactsPage.filter_by_kind')}
                  onChange={setKindFilter}
                />
              </div>
              {/* The popup is exactly this trigger's width, so a trigger sized to
                  its own placeholder would clip the user-defined tag names it
                  lists. Floor the TRIGGER, not the panel — that keeps the two in
                  lockstep while leaving the rows readable. The floor is desktop
                  only: sharing the row half-and-half already gives the trigger
                  ~179px at 390px, and a hard 180px floor on a phone would push
                  the pair past the viewport instead. */}
              <div className="flex-1 min-w-0 md:flex-initial md:min-w-[180px]">
                <SimpleSelect
                  options={['', ...allTags]}
                  optionLabels={[i18nT('pages.artifactsPage.all_tags'), ...allTags.map((t) => `${i18nT('pages.artifactsPage.tag')} ${t}`)]}
                  value={tagFilter}
                  aria-label={i18nT('pages.artifactsPage.filter_by_tag')}
                  onChange={setTagFilter}
                />
              </div>
            </div>
            {cloudDeployEnabled && !isMobile && deployPreview && (
              <Btn onClick={() => navigate('/deploy')} className="flex items-center gap-1.5 ml-auto" title={i18nT('pages.artifactsPage.artifact_deploy_aws_profiles_and_published_sites')} {...uiLocation('artifacts.deploy')}>
                <Globe size={13} /> {i18nT('pages.artifactsPage.artifact_deploy')}
              </Btn>
            )}
            {isMobile
              ? (
                <div className="flex items-center justify-between gap-2">
                  {starredToggle}
                  {viewSwitcher}
                </div>
              )
              // Home already separates kept from not kept, so it offers no
              // Starred filter.
              : !isHome && starredToggle}
          </div>
          <ArtifactScopeChips touchedBy={touchedByScope} chatFolder={chatFolderScope} onClear={clearChatScope} askAgent={handoffSafe} />
          {sideNav && (
            <ArtifactsQuickCreate
              onNewDoc={handleNewArtifact}
              newDocBusy={newArtifactMut.isPending}
              onNewCanvas={handleNewCanvas}
              newCanvasBusy={newCanvasMut.isPending}
              onImport={handleAddArtifact}
              importBusy={addArtifactMut.isPending}
              onNewFolder={handleNewFolder}
            />
          )}
        </CollapsibleChrome>

            {/* Folder rename announcement — always mounted so the live region is present for any view. */}
            <span className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="folder-rename-status">{folderRenameAnnouncement}</span>
            {/* A failed read with nothing cached falls through to the truthful
              * placeholder below: Home's "nothing yet" lines would claim an
              * empty library the page never read. */}
            {/* The picker a guide's "choose the artifact" step points at
              * (artifacts.list): one region around whichever view is drawn,
              * so Home, the card grid, the masonry and the table share it.
              * It passes the flex column through when the masonry owns the
              * page's scroll axis. */}
            <div
              {...uiLocation('artifacts.list')}
              aria-label={i18nT('pages.artifactsPage.your_artifacts')}
              className={galleryOwnsScroll ? 'flex flex-col flex-1 min-h-0' : ''}
            >
            {isHome && !(errMessage && artifacts.length === 0) ? (
              <ArtifactsHome
                artifacts={homeArtifacts}
                sessionDocs={sessionDocs}
                outputCap={allTagsData?.output_cap ?? data?.output_cap}
                folders={folders}
                view={view}
                // Home ignores the Starred filter, so "See all" turns it off:
                // it would otherwise hide the very records Home just listed.
                onSeeAll={() => { setPinnedOnly(false); safeSetItem('mc-artifacts-pinned-only', '0'); selectNav({ kind: 'all' }) }}
                handlers={{
                  onOpen: handleOpen,
                  onTogglePin: handleTogglePin,
                  pinningSlug,
                  onMaterialize: handleMaterialize,
                  materializingPath,
                  onPreviewDoc: handlePreviewDoc,
                }}
              />
            ) : (<>
            {/* Everything between the chrome and the gallery is capped and
              * scrolls itself once the gallery owns the page's scroll axis.
              *
              * Without the cap this content is a plain flex sibling of a
              * `flex-1 min-h-0` gallery inside an `overflow-hidden` column, so a
              * tall stack of folder cards is absorbed by flex-shrink and there is
              * NOTHING that can scroll it into view. Measured at 390x844 with a
              * 700px stand-in above the gallery: it rendered at 562px (squeezed
              * 138px), the gallery collapsed to 0px — the artifact list vanishes
              * outright — and no ancestor scroller could reach either
              * (`docScrollable: 0`).
              *
              * `shrink-0` is what stops the squeeze; `max-h-[45%]` is what leaves
              * the gallery a floor to live in. Below the virtualization threshold
              * the page column still scrolls, so no cap is wanted there. Marked
              * as chrome so scrolling this region does not also hide the toolbar
              * above it. */}
            <div
              {...(galleryOwnsScroll ? { [CHROME_ATTR]: '' } : {})}
              className={galleryOwnsScroll ? 'shrink-0 max-h-[45%] overflow-y-auto px-1' : ''}
            >
            {view === 'grid' && !filtersActive && scopeFolderId && (
              <FolderBreadcrumbBar folders={folders} currentFolderId={scopeFolderId} onNavigate={openFolder} />
            )}
            {/* With the side list, a new folder is named there instead. */}
            {view === 'grid' && (subfolders.length > 0 || (creatingFolder && !filtersActive && !sideNav)) && (
              <FolderCardGrid>
                {creatingFolder && !filtersActive && !sideNav && (
                  <div className="mb-3 rounded-lg border border-accent bg-card p-3" style={newFolderColor ? { borderLeft: `3px solid ${newFolderColor}` } : undefined}>
                    <div className="h-[84px] rounded-md border border-dashed border-border flex items-center justify-center text-muted mb-2.5">
                      <FolderPlus size={22} className="opacity-50" />
                    </div>
                    <div className="flex items-center gap-2">
                      <FolderIcon size={17} className="shrink-0" style={{ color: newFolderColor || 'var(--accent)' }} />
                      <div className="min-w-0 flex-1">
                        <FolderNameInput
                          placeholder={i18nT('pages.artifactsPage.new_folder_name')}
                          onCommit={commitNewFolder}
                          onCancel={() => setCreatingFolder(false)}
                        />
                      </div>
                    </div>
                    <div className="mt-2">
                      <FolderColorSwatches size={14} value={newFolderColor} onPick={setNewFolderColor} />
                    </div>
                  </div>
                )}
                {subfolders.map((f) => (
                  <FolderCard
                    key={f.id}
                    folder={f}
                    folders={folders}
                    previewArtifacts={folderPreviews.get(f.id) ?? []}
                    actions={mainFolderActions}
                  />
                ))}
              </FolderCardGrid>
            )}
            {(view !== 'grid' || filtersActive) && creatingFolder && !sideNav && (
              <div className="mb-2 max-w-[360px]">
                <div className="flex items-center gap-2">
                  <FolderPlus size={15} className="shrink-0" style={{ color: newFolderColor || 'var(--accent)' }} />
                  <div className="min-w-0 flex-1">
                    <FolderNameInput
                      placeholder={i18nT('pages.artifactsPage.new_folder_name')}
                      onCommit={commitNewFolder}
                      onCancel={() => setCreatingFolder(false)}
                    />
                  </div>
                </div>
                <div className="mt-1.5 ml-6">
                  <FolderColorSwatches size={13} value={newFolderColor} onPick={setNewFolderColor} />
                </div>
              </div>
            )}

            {/* Session docs render ABOVE the masonry: at ≥30 artifacts the
              * virtualized gallery becomes a viewport-height scroller, and a
              * section after it would hide below the fold — the exact
              * discoverability gap this feature exists to close. Table/tree
              * views fold the docs into their own rows instead. Skipped while
              * folder-scoped (docs are unfiled) and in the Starred view. */}
            {view === 'grid' && !hideSessionDocs && ((filtersActive && !sideNavFolder) || !scopeFolderId) && (
              <CollapsibleChrome collapsed={chromeCollapsed} outsetX>
                <SessionDocsGallery
                  docs={sessionDocs}
                  pending={sessionDocsQ.isPending}
                  onMaterialize={handleMaterialize}
                  materializingPath={materializingPath}
                  onPreview={handlePreviewDoc}
                />
              </CollapsibleChrome>
            )}
            </div>

            {errMessage && artifacts.length === 0 ? (
              /* The list query FAILED with nothing cached — the library's
                 contents are unknown, not absent. Rendered in EVERY view mode
                 (grid, table, filtered or not): the persisted-Table lane must
                 not show an empty tree over intact artifacts, which is the
                 exact misread #10867 describes. The error itself (message +
                 agent hand-off) is already on screen in the page-level
                 <ErrorNotice> banner above (errors-use-error-notice); this
                 placeholder exists so the gallery does not claim "No
                 artifacts yet" about a library it never read. Retry heals
                 every read that fails under the same trigger: the list, the
                 tag options, and the folder list. */
              <EmptyState
                testId="artifacts-error-state"
                icon={<AlertTriangle className="lucide-inline" />}
                title={i18nT('pages.artifactsPage.couldn_t_load_your_artifacts')}
                action={<Btn onClick={() => { void refetch(); void allTagsQ.refetch(); void qc.invalidateQueries({ queryKey: ['artifact-folders'] }) }}>{i18nT('pages.artifactsPage.retry')}</Btn>}
              />
            ) : gridEntries.length === 0 && (view === 'grid' || filtersActive) ? (
              (artifacts.length === 0 && folders.length === 0 && !chatScopeActive) ? (
                <EmptyState
                  icon={<Bookmark className="lucide-inline" />}
                  title={i18nT('pages.artifactsPage.no_artifacts_yet')}
                  subtitle={sessionDocs.length > 0 && !pinnedOnly
                    ? i18nT('pages.artifactsPage.star_a_document_in_from_your_chats_to_save_it_he')
                    : i18nT('pages.artifactsPage.click_the_bookmark_icon_on_any_rendered_widget_i')}
                />
              ) : (
                <div className="text-muted italic px-2.5 py-3.5 text-sm">
                  {filtersActive
                    ? i18nT('pages.artifactsPage.no_artifacts_match_your_filters')
                    : scopeFolderId
                      ? (subfolders.length ? i18nT('pages.artifactsPage.no_artifacts_directly_in_this_folder') : i18nT('pages.artifactsPage.this_folder_is_empty_drag_artifacts_onto_it_to_f'))
                      // All artifacts lists every record across folders, so
                      // an empty list there means the library has none.
                      : flatAll
                        ? i18nT('pages.artifactsPage.no_artifacts_yet')
                        : i18nT('pages.artifactsPage.no_unfiled_artifacts_everything_is_filed_in_fold')}
                </div>
              )
            ) : view === 'grid' && sideNav ? (
              // Desktop: the same equal-height cards as Home, not the masonry.
              <ArtifactCardGrid
                artifacts={scopedVisible}
                folders={folders}
                onDelete={deleteHeld ? undefined : handleDelete}
                deletingSlug={deleteMut.isPending ? (deleteMut.variables as string) : null}
                h={{
                  onOpen: handleOpen,
                  onTogglePin: handleTogglePin,
                  pinningSlug,
                  onMaterialize: handleMaterialize,
                  materializingPath,
                  onPreviewDoc: handlePreviewDoc,
                }}
              />
            ) : view === 'grid' ? (
              <LibraryMasonry
                entries={gridEntries}
                cols={cols}
                widthRef={galleryWidthRef}
                scrollerRef={chromeHostRef}
                fillPage={galleryOwnsScroll}
                onOpen={handleOpen}
                onDelete={deleteHeld ? undefined : handleDelete}
                deletingSlug={deleteMut.isPending ? (deleteMut.variables as string) : null}
                onTogglePin={handleTogglePin}
                pinningSlug={pinningSlug}
              />
            ) : filtersActive || tableShowsFolder || flatAll ? (
              // All artifacts lists every record flat, so a desktop table
              // there is one list (each row a guide pick), never the tree,
              // which mounts a filed row only inside an expanded folder.
              <LibraryTable
                items={tableShowsFolder ? sortedScoped : sortedVisible}
                sort={sort}
                onSort={handleSort}
                onOpen={handleOpen}
                onDelete={deleteHeld ? undefined : handleDelete}
                deletingSlug={deleteMut.isPending ? (deleteMut.variables as string) : null}
                onTogglePin={handleTogglePin}
                pinningSlug={pinningSlug}
                // Session documents are never filed, so a folder lists none.
                sessionDocs={hideSessionDocs || tableShowsFolder ? [] : sessionDocs}
                onMaterialize={pinnedOnly ? undefined : handleMaterialize}
                onPreviewDoc={handlePreviewDoc}
                materializingPath={materializingPath}
              />
            ) : (
              <LibraryTree
                items={sortedVisible}
                sort={sort}
                onSort={handleSort}
                folders={folders}
                expandedIds={expandedIds}
                onToggleExpand={toggleExpanded}
                folderActions={mainFolderActions}
                onOpen={handleOpen}
                onDelete={deleteHeld ? undefined : handleDelete}
                deletingSlug={deleteMut.isPending ? (deleteMut.variables as string) : null}
                onTogglePin={handleTogglePin}
                pinningSlug={pinningSlug}
                overFolderId={overFolderId}
                dragActive={!!activeDrag}
                sessionDocs={hideSessionDocs ? [] : sessionDocs}
                onMaterialize={pinnedOnly ? undefined : handleMaterialize}
                onPreviewDoc={handlePreviewDoc}
                materializingPath={materializingPath}
              />
            )}
            </>)}
            </div>

            <DragOverlay dropAnimation={null} modifiers={[snapOverlayToCursor]}>
              {activeDrag && (
                <div className="flex items-center gap-2 rounded-lg border border-accent bg-card px-3 py-2 shadow-lg text-sm text-text-strong max-w-[260px]">
                  {activeDrag.type === 'folder' ? (
                    (() => {
                      const gf = folders.find((f) => f.id === activeDrag.id)
                      return gf
                        ? <FolderGlyph folder={gf} size={14} />
                        : <FolderIcon size={14} className="text-accent shrink-0" />
                    })()
                  ) : (
                    <Bookmark size={14} className="text-accent shrink-0" />
                  )}
                  <span className="truncate">{activeDrag.name}</span>
                </div>
              )}
            </DragOverlay>

          <ArtifactFolderDeleteDialog
            folder={deletingFolder}
            folders={folders}
            keepContentsOnly={folderContentsHeld}
            onConfirm={confirmDeleteFolder}
            onClose={() => setDeletingFolder(null)}
          />

          {/* Read-only preview of an unsaved session document (row click in any
            * view). The header star materializes it; on success the modal
            * closes via materializeMut.onSuccess. */}
          <SessionDocPreview
            doc={previewDoc}
            onClose={() => setPreviewDoc(null)}
            onMaterialize={handleMaterialize}
            materializingPath={materializingPath}
          />

        {/* Remote browse — one section per discovery-capable registered
            publish provider. The public edition registers no provider, so
            discoveryProviders is [] and NOTHING renders (inert surface). */}
        {discoveryProviders.map((p) => (
          <RemoteBrowseSection
            key={p.name}
            provider={p}
            onForked={(slug) => { qc.invalidateQueries({ queryKey: ['artifacts'] }); qc.invalidateQueries({ queryKey: ['remote-artifacts', p.name] }); navigate(`/artifacts/${slug}`) }}
            onCloned={(slug) => { qc.invalidateQueries({ queryKey: ['artifacts'] }); qc.invalidateQueries({ queryKey: ['remote-artifacts', p.name] }); navigate(`/artifacts/${slug}`) }}
          />
        ))}
        </div>
      </div>
      </div>
      </DndContext>

      {/* Drag-move confirmation + undo. Deliberately a SIBLING of the scroll
          host (exactly as ChatSidebar renders it below the session lanes), so
          it can never scroll away with the library and never covers the card
          that just moved — the page shifts up by its height while it is up.
          One slot for both offer kinds: arming either dismisses the other, so
          at most one offer (and one ⌘Z listener) exists at a time. */}
      <AnimatePresence initial={false}>
        {artifactMove?.live && (
          <MoveUndoBar key={artifactMove.id} moved={artifactMove}
            onUndo={() => undoArtifactMove(artifactMove.id)}
            onHoldChange={artifactUndoBar.onHoldChange}
            remainingMs={artifactUndoBar.remainingMs}
            paused={artifactUndoBar.paused}
            /* The card leaves the current view on drop, so the row must say
               WHICH card went — the sidebar's bar omits this because its row
               visibly relocates instead of vanishing. */
            showItemTitle />
        )}
        {folderMove?.live && (
          <MoveUndoBar key={folderMove.id} moved={folderMove}
            onUndo={() => undoFolderMove(folderMove.id)}
            onHoldChange={folderUndoBar.onHoldChange}
            remainingMs={folderUndoBar.remainingMs}
            paused={folderUndoBar.paused}
            showItemTitle />
        )}
      </AnimatePresence>
    </>
  )
}

