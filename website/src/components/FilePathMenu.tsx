/**
 * Shared file-path context menu: Open in default app, Reveal in Finder / file
 * manager, Copy path. Exposed as a right-click wrapper (`FilePathMenu`); the
 * item rows themselves are a private building block (`FilePathMenuItems`).
 *
 * The two OTHER file-location surfaces (MarkdownPanel's overflow and
 * FileViewer's overflow) are custom plain-button dropdowns, not Radix
 * ContextMenus, so they cannot host Radix `ContextMenuItem`s. They dedupe by
 * reusing the shared `revealOrOpen` failure path and `useRevealLabel` platform
 * label instead of the row component — so `FilePathMenuItems` has no consumer
 * beyond this file and is deliberately NOT exported (a zero-consumer export is
 * dead surface area).
 *
 * Open/Reveal items render only when the browser is on the gateway host
 * (`directLocal`) AND that host can open a file manager right now
 * (`desktopLauncher`: the launcher `/api/reveal` starts, and on Linux a desktop
 * session for it); `useCanReveal` and `useCanOpenFile` own that gate. Remote and
 * tunneled sessions do not get them, because opening Finder on a host the user
 * is not looking at is useless. Neither does a host that cannot open one (a
 * headless Linux box, which a browser behind an `ssh -L` tunnel still reaches as
 * direct-local): there every click could only copy the path.
 *
 * The in-app items ("Open in side panel", "Pop out to window", "Show folder in
 * side panel") render whenever the host passes the matching handler, in every
 * deployment, as their own group above the native rows. "Pop out to window" also
 * needs a side-panel host above (`FilePopoutHost`). They act on the viewer's own
 * screen, so they are the menu's one action that works whether or not the
 * browser shares a machine with the gateway, including an `ssh -L` tunnel that
 * `directLocal` cannot tell apart from a local browser. They need no locality
 * gate and do not change the native rows' gates.
 *
 * The reveal label is platform-aware — it reuses the same gatewayPlatform-driven
 * wording MarkdownPanel's overflow menu uses, so the two menus name the identical
 * action identically ("Open in Finder" on macOS, "Open in File Explorer" on
 * Windows, "Show in file manager" otherwise) instead of drifting apart.
 *
 * "Open with default app" is hidden for directories: `/api/reveal` rejects an
 * `open` action on a directory (400), so offering it would be a guaranteed-fail
 * click. Reveal still applies — it shows the folder in the file manager.
 *
 * It is also hidden on a Windows gateway: files.py refuses the launch-by-
 * association verb there (platform_compat.open_with_default_app answers False,
 * so the backend degrades an `open` to a clipboard copy), which would make the
 * row promise a launch it can never perform. Reveal still works on Windows.
 */
import { type ReactNode, useCallback, useContext, useEffect, useId, useRef, useState } from 'react'
import { ExternalLink, FolderOpen, FolderTree, Copy, Check, AlertCircle, PenLine, SquareArrowOutUpRight, PanelRight } from 'lucide-react'
import {
  ContextMenu,
  ContextMenuTrigger,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuLabel,
  ContextMenuSeparator,
} from './ui/context-menu'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'
import { useBranding } from '../hooks/useBranding'
import { useGatewayPlatform } from '../hooks/useGatewayPlatform'
import { api, ApiError } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import { canOpenFileInEditor, openFileInEditor } from '../lib/electron'
import { parentDir } from '../utils/parentDir'
import { useOpenInEditor as useEditorLink } from './largeDiff/useOpenInEditor'
import { useFilePopout } from './filePopoutContext'
import { ChatRunsHereCtx } from './markdown/contexts'
import { i18nT } from '../i18n/t'

/** What the wrapped path is on disk. Directories cannot be "opened".
 *  Local to this module: passed inline as a union by callers, never imported. */
type FilePathKind = 'file' | 'dir'

/**
 * Perform a reveal/open and report, in the SHARED i18n wording, any outcome
 * other than the action itself happening.
 *
 * Exported so every file-location surface (this menu, MarkdownPanel's overflow,
 * FileViewer's overflow) funnels its reveal through one failure path instead of
 * each re-deriving its own `alert(err.message)` — a raw server string leaks
 * internal wording and drifts per surface.
 *
 * A `/api/reveal` denial for a sensitive path is a deliberate security decision
 * (files.py answers 403 for a path `is_sensitive_path` refuses), not a
 * malfunction. Flattening it into the generic "couldn't open" wording reads as a
 * bug and invites a retry, so a 403 that is NOT the auth-expiry 403
 * (`authRequired`, which has its own re-auth recovery) gets the blocked-by-policy
 * string instead. The branch keys off the status code carried on `ApiError`, not
 * the server's prose — the raw denial text never reaches the UI.
 *
 * When the host could not open the path, the backend answers the clipboard
 * fallback (`{ copy }`): it had no file manager to open, or the launcher did not
 * start. The copy is performed HERE, so `api.revealPath` stays side-effect-free,
 * and it is REPORTED here too, through `onError`: every caller named an open or
 * a reveal, so a copy in its place must never pass for that action. The callers'
 * gates (`useCanReveal`, `useCanOpenFile`) keep a host that cannot open one from
 * offering these actions at all, so this is the rare case of a launcher that
 * failed to start. If the write then fails as well, nothing was copied and the plain
 * failure wording is reported instead. `copyToClipboard` signals that by
 * RETURNING false rather than throwing (its `execCommand` fallback path — see
 * utils/clipboard.ts), so the boolean is the only evidence the clipboard changed.
 *
 * Every outcome is reported through `onError` with the (already localized)
 * message, and the caller renders it in place through the shared `ErrorNotice`
 * (the `errors-use-error-notice` rule) — there is no blocking `alert()` path any
 * more. `useRevealFailure` below is the ready-made state for a caller that has
 * nothing else to hang it on.
 */
export async function revealOrOpen(
  filePath: string,
  action: 'open' | 'reveal',
  { onError }: { onError: (message: string) => void },
): Promise<void> {
  try {
    const r = await api.revealPath(filePath, action)
    if (r.copy) {
      const copied = await copyToClipboard(r.copy)
      onError(i18nT(copied
        ? 'components.filePathMenu.reveal_copied_instead'
        : 'components.filePathMenu.reveal_failed'))
    }
  } catch (err) {
    // eslint-disable-next-line no-console -- surface reveal failures for diagnostics
    console.error('revealPath failed', err)
    const blockedByPolicy = err instanceof ApiError && err.status === 403 && !err.authRequired
    onError(i18nT(blockedByPolicy
      ? 'components.filePathMenu.reveal_blocked'
      : 'components.filePathMenu.reveal_failed'))
  }
}

/**
 * The failure state a `revealOrOpen` caller renders: pass `onError` to the
 * helper, render `<ErrorNotice message={error} onDismiss={clear} …/>` where the
 * click happened. Shared so every reveal button (folder panels, file viewer,
 * deck viewer, transcript chips) reports the same way instead of each holding
 * its own copy of the state.
 */
export function useRevealFailure(subject?: string) {
  const [error, setError] = useState<string | null>(null)
  // A failure belongs to the path it was raised for: when the caller moves on
  // to another file / folder, a late rejection for the old one must not be
  // shown under the new one.
  useEffect(() => { setError(null) }, [subject])
  const onError = useCallback((message: string) => setError(message), [])
  const clear = useCallback(() => setError(null), [])
  return { error, onError, clear }
}

/**
 * The platform-aware reveal label ("Open in Finder" / "Open in File Explorer" /
 * "Show in file manager"), read from the GATEWAY's platform.
 *
 * The single owner of this wording: MarkdownPanel's overflow and FileViewer's
 * overflow both call this instead of re-deriving the same three-arm ternary, so
 * every file-location surface names the identical action identically. `/api/reveal`
 * shells out on the gateway, so the gateway's platform is the one to name.
 */
export function useRevealLabel(): string {
  const gatewayPlatform = useGatewayPlatform()
  return gatewayPlatform === 'darwin'
    ? i18nT('components.markdownPanel.open_in_finder')
    : gatewayPlatform === 'windows'
      ? i18nT('components.markdownPanel.open_in_file_explorer')
      : i18nT('components.markdownPanel.show_in_file_manager')
}

/**
 * The ONE gate that decides whether a "Show in file manager" control is shown.
 *
 * Reveal needs two things: the browser is on the gateway host (`directLocal`),
 * and that host can open a file manager right now (`desktopLauncher`, which the
 * gateway decides from its own launcher and desktop session). `directLocal`
 * alone cannot tell: a browser behind an `ssh -L` tunnel to a headless Linux host
 * counts as direct-local, and there every reveal can only be answered with a
 * clipboard copy. Every reveal surface (this menu, both
 * overflows, the folder and project panels, the deck viewer, the path chip's
 * Shift+click hint) reads it from here, so none of them offers a file manager
 * that another one knows is not there.
 */
export function useCanReveal(): boolean {
  const { directLocal, desktopLauncher } = useBranding()
  return !!directLocal && !!desktopLauncher
}

/**
 * The ONE gate that decides whether the "Open with default app" row is shown.
 *
 * Every file-location surface (this menu, MarkdownPanel's overflow, FileViewer's
 * overflow) reads it from here rather than re-deriving `directLocal && …`, so a
 * local Windows user does not get an Open row in one menu that another menu
 * deliberately hides. Open needs everything reveal does (`useCanReveal`: the
 * browser on the gateway host, and a host that can open its desktop's
 * handlers right now), plus a file rather than a
 * directory (`/api/reveal` rejects an `open` on a dir) and a gateway that is not
 * Windows (files.py degrades an `open` to a clipboard copy there). Reveal works
 * on a Windows gateway, so that last condition is NOT folded into its gate.
 */
export function useCanOpenFile(kind?: FilePathKind): boolean {
  const canReveal = useCanReveal()
  const gatewayPlatform = useGatewayPlatform()
  return canReveal && kind !== 'dir' && gatewayPlatform !== 'windows'
}

/**
 * The ONE owner of the desktop shell's "Open in editor" launch for a path.
 *
 * It hands the PATH to the shell's shell.openPath bridge so the file opens in
 * the user's own OS default handler — the one place the built-in viewer and the
 * gateway-host reveal cannot reach. `canOpenInEditor` is true only when the
 * fileOpenAPI preload bridge exists (desktop shell, not a browser tab or the
 * PWA) and the target is not a directory. A failed launch is held as
 * `editorError` for the caller to render in place through the shared
 * `ErrorNotice`; it is separate from a gateway reveal's error, since this launch
 * happens entirely in the shell and never touches /api/reveal.
 *
 * Shared by this menu's row and the artifacts list's session-document paths, so
 * both surfaces gate, launch and report a refusal identically.
 */
export function useOpenInEditor(filePath: string, kind?: FilePathKind) {
  const canOpenInEditor = kind !== 'dir' && canOpenFileInEditor()
  const [editorError, setEditorError] = useState<string | null>(null)
  useEffect(() => { setEditorError(null) }, [filePath])
  const openInEditor = async () => {
    setEditorError(null)
    const r = await openFileInEditor(filePath)
    // The bridge always names a reason on failure (bad path, unsupported type,
    // or the OS refusal string), so there is no English fallback to translate.
    if (!r.ok) setEditorError(r.error || 'error')
  }
  const clearEditorError = useCallback(() => setEditorError(null), [])
  return { canOpenInEditor, openInEditor, editorError, clearEditorError }
}

// ── Menu-item building blocks ────────────────────────────────────────────────

/** The host's in-app openers. Each one, when passed, adds its menu row; a host
 *  with no side panel passes neither and the menu keeps its native rows only. */
interface InAppPathHandlers {
  /** Open the FILE in the host's side panel ("Open in side panel" on a file). */
  onFileOpen?: (path: string) => void
  /** Open a folder as a folder tab in the host's side panel: the directory
   *  itself on a directory ("Open in side panel"), the containing folder on a
   *  file ("Show folder in side panel", not offered for a path with no parent
   *  directory). */
  onFolderOpen?: (path: string) => void
}

interface FilePathMenuItemsProps extends InAppPathHandlers {
  /** Absolute file path to act on. */
  filePath: string
  /** Whether the path is a file or a directory. The Open item is suppressed for
   *  directories, which the reveal endpoint cannot `open`. */
  kind?: FilePathKind
  /** The line a reference such as `service.py:447` cites, which the IDE row opens
   *  the file at. Line 1 when the reference cites none. */
  line?: number
}

/**
 * The ONE owner of what a path action says about itself afterwards.
 *
 * Two outcomes, kept apart on purpose. "Copy path" flips its own label to
 * `Path copied` / `Couldn't copy the path` for 1.5s and back (the app has no
 * toast). An open or reveal never borrows that flip: what it reports — a
 * failure, or a host that could only copy the path (see `revealOrOpen`) — is
 * held as `revealError` and rendered through the shared `ErrorNotice`. When an
 * open/reveal flipped the Copy row instead, the menu read as if "Copy path" had
 * been chosen. Both consumers read it from here rather than re-deriving the
 * timer and the attempt guard: the file-path menu and the Office card's primary
 * Open button.
 *
 * `attemptRef` is what makes a late-settling write safe: it is bumped on
 * unmount and on every `filePath` change, so a resolution that arrives after
 * the component moved on cannot acknowledge a path that is no longer shown.
 *
 * `copy` replaces the write for a consumer whose clipboard text is built when
 * pressed (the session menu's Copy link builds the share URL from the slot's
 * live title); `filePath` then stays the key the status and the guard reset on.
 */
export function useCopyAck(filePath: string, copy: () => Promise<boolean> = () => copyToClipboard(filePath)) {
  const [copyStatus, setCopyStatus] = useState<'idle' | 'copied' | 'failed'>('idle')
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const copyAttemptRef = useRef(0)
  useEffect(() => () => {
    copyAttemptRef.current += 1
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current)
  }, [])
  useEffect(() => {
    copyAttemptRef.current += 1
    setCopyStatus('idle')
  }, [filePath])
  // Flip to `copied`/`failed`, then reset. Guarded by the attempt counter so a
  // stale resolution cannot acknowledge a path left behind.
  const flashCopyStatus = (attempt: number, next: 'copied' | 'failed') => {
    if (attempt !== copyAttemptRef.current) return
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current)
    setCopyStatus(next)
    copyTimerRef.current = setTimeout(() => setCopyStatus('idle'), 1500)
  }
  const copyPath = async () => {
    const attempt = ++copyAttemptRef.current
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current)
    let next: 'copied' | 'failed'
    try {
      // The boolean, not merely the absence of a throw: the `execCommand`
      // fallback reports failure by returning false.
      next = (await copy()) ? 'copied' : 'failed'
    } catch {
      next = 'failed'
    }
    flashCopyStatus(attempt, next)
  }
  // What an open/reveal reports (a failure, or a copy made in its place) is held
  // here, so the consumer renders it in place through the shared `ErrorNotice`
  // rather than a blocking `alert()`. Cleared when the path changes, on the next
  // attempt, and by the consumer's dismiss.
  const [revealError, setRevealError] = useState<string | null>(null)
  useEffect(() => { setRevealError(null) }, [filePath])
  const revealOrOpenWithAck = async (action: 'open' | 'reveal') => {
    const attempt = ++copyAttemptRef.current
    setRevealError(null)
    await revealOrOpen(filePath, action, {
      // Guarded like the copy ack: a stale outcome must not land on a path
      // this component has already moved on from.
      onError: (message) => { if (attempt === copyAttemptRef.current) setRevealError(message) },
    })
  }
  const clearRevealError = () => setRevealError(null)
  return { copyStatus, copyPath, revealOrOpenWithAck, revealError, clearRevealError }
}

/**
 * Renders the file-path action items (in-app open / Open / Reveal / Copy path)
 * as ContextMenu items. Drop these into any ContextMenuContent.
 */
function FilePathMenuItems({ filePath, kind, line, onFileOpen, onFolderOpen }: FilePathMenuItemsProps) {
  const revealErrorId = useId()
  const editorErrorId = useId()
  // `/api/reveal` refuses a path with a `..` segment and cannot expand `~`, and
  // the shell's open-file handler cannot expand `~` either (editorAcceptsPath),
  // so a path spelled that way (a home or document-relative link) gets no
  // native row that is sure to fail.
  const revealable = !filePath.startsWith('~') && !filePath.split('/').flatMap(part => part.split('\\')).includes('..')
  // The one shared Reveal gate (see useCanReveal): the browser on the gateway
  // host AND a host that can open a file manager, so no row offers one that is
  // not there.
  const canReveal = useCanReveal() && revealable
  // Shared owner of the platform-aware reveal label (see useRevealLabel) — the
  // same wording MarkdownPanel's overflow and FileViewer's overflow use.
  const revealLabel = useRevealLabel()
  const openLabel = i18nT('components.markdownPanel.open_with_default_app')
  // The one shared Open gate (see useCanOpenFile) — the same predicate the two
  // overflow menus consume, so a Windows/dir target hides Open identically.
  const canOpen = useCanOpenFile(kind) && revealable

  // In-app rows: gated on the host's handler alone, never on locality, so a
  // viewer on another machine always has an entry that acts on its own screen.
  // "Open in side panel" opens the path itself: a file in the viewer, a
  // directory as a folder tab. A file also gets its containing folder, the
  // in-app counterpart of the native reveal; a path with no parent (a
  // filesystem root, a bare relative name) has nothing to open there, so that
  // row is not offered. Its label leads with the folder, so it reads apart
  // from "Open in side panel" and not as selecting the file in a listing.
  const isDir = kind === 'dir'
  const openInPanel = (isDir ? onFolderOpen : onFileOpen) ?? null
  const containingFolder = !isDir && onFolderOpen ? parentDir(filePath) : null
  const openInPanelLabel = i18nT('components.filePathMenu.open_in_side_panel')
  const openFolderLabel = i18nT('components.filePathMenu.show_folder_in_side_panel')
  // The side panel's own "Pop out to window", one click sooner: for a file the
  // host can also open in its panel, under a side-panel host (FilePopoutHost).
  // Its label and its disabled title are the panel row's own strings, and like
  // that row it waits while the chat's panel holds unsaved edits for this file:
  // the window reads the file from disk. shortcut: a cited `:line` is dropped,
  // since the pop-out window opens a file with no line; pass it once the window
  // takes one.
  const popoutHost = useFilePopout(filePath)
  const popout = !isDir && onFileOpen ? popoutHost : null
  const popoutUnsaved = !!popout?.unsaved
  const popoutLabel = i18nT('components.markdownPanel.pop_out_to_window')
  const popoutReason = i18nT('components.markdownPanel.save_or_discard_changes_first')

  // Copy path's whole acknowledgment is the glyph flipping to a tick and back
  // (see useCopyAck, shared with the Office card). The Copy item keeps the menu
  // open on select so the confirmation is not taken off screen the instant it is
  // earned.
  const { copyStatus, copyPath, revealOrOpenWithAck, revealError, clearRevealError } = useCopyAck(filePath)
  const copyLabel = copyStatus === 'copied'
    ? i18nT('components.filePathMenu.path_copied')
    : copyStatus === 'failed'
      ? i18nT('components.filePathMenu.copy_failed')
      : i18nT('components.filePathMenu.copy_path')

  // "Open in editor" through the shell bridge (see useOpenInEditor), with its
  // own error line separate from the gateway reveal's.
  const { canOpenInEditor, openInEditor, editorError, clearEditorError } = useOpenInEditor(filePath, kind)
  const openInEditorLabel = i18nT('components.markdownPanel.open_in_editor')

  // The IDE row: this path in Kiro IDE (or the editor Settings names) through its
  // `<editor>://file` link, for any file the editor can read. It sits beside the
  // shell's default-app row above, which takes a short list of text types only. It
  // is the local link only, offered once the desktop shell confirms this window's
  // gateway runs on this computer (a tunnel from another machine does not) and the
  // path's chat is confirmed to run here too (ChatRunsHereCtx), and never the SSH
  // link: a path in a transcript may name a file on another machine.
  const chatRunsHere = useContext(ChatRunsHereCtx)
  const editorLink = useEditorLink(isDir || filePath.startsWith('~') || !chatRunsHere ? null : filePath, { remote: false })
  const editorHref = editorLink?.hrefAt(line ?? 1) ?? null
  const ideLabel = editorLink
    ? i18nT('components.markdownPanel.open_in_remote_editor', { editor: editorLink.editorName })
    : ''

  return (
    <>
      {/* A failed reveal/open, or one the host could only answer with a copy,
          renders IN the menu (which the rows keep open on select) instead of
          the old blocking alert(). askAgent on: a context menu holds no draft,
          and a policy-blocked or failed reveal is a gateway-side condition the
          agent can explain. */}
      {revealError && (
        <div className="px-2 py-1.5 max-w-[260px]">
          <ErrorNotice
            id={revealErrorId}
            variant="inline"
            className="whitespace-normal"
            message={revealError}
            onDismiss={clearRevealError}
            testId="file-path-menu-error"
          />
        </div>
      )}
      {editorError && (
        <div className="px-2 py-1.5 max-w-[260px]">
          <ErrorNotice
            id={editorErrorId}
            variant="inline"
            className="whitespace-normal"
            message={editorError}
            onDismiss={clearEditorError}
            testId="file-path-menu-editor-error"
          />
        </div>
      )}
      {openInPanel && (
        <ContextMenuItem
          onSelect={() => openInPanel(filePath)}
          aria-label={openInPanelLabel}
        >
          <PanelRight size={14} className="lucide-inline" aria-hidden="true" />
          {openInPanelLabel}
        </ContextMenuItem>
      )}
      {popout && (
        <ContextMenuItem
          onSelect={popout.open}
          disabled={popoutUnsaved}
          title={popoutUnsaved ? popoutReason : undefined}
          aria-label={popoutLabel}
        >
          <ExternalLink size={14} className="lucide-inline" aria-hidden="true" />
          {popoutLabel}
          {/* Inline as well: a disabled Radix item takes no pointer events, so
              its `title` never shows on hover. */}
          {popoutUnsaved && (
            <span className="ml-auto pl-3 text-[10px] text-muted">{popoutReason}</span>
          )}
        </ContextMenuItem>
      )}
      {containingFolder && onFolderOpen && (
        <ContextMenuItem
          onSelect={() => onFolderOpen(containingFolder)}
          aria-label={openFolderLabel}
        >
          <FolderTree size={14} className="lucide-inline" aria-hidden="true" />
          {openFolderLabel}
        </ContextMenuItem>
      )}
      {/* The in-app rows are their own group, so they do not read as variants of
          the native rows below that act on the gateway host. */}
      {(openInPanel || containingFolder) && <ContextMenuSeparator />}
      {editorHref && (
        <ContextMenuItem
          // A new window: the desktop app confirms an editor link before it
          // hands it to the OS, and refuses an in-window navigation to one.
          onSelect={() => { window.open(editorHref, '_blank', 'noopener,noreferrer') }}
          aria-label={ideLabel}
        >
          <SquareArrowOutUpRight size={14} className="lucide-inline" aria-hidden="true" />
          {ideLabel}
        </ContextMenuItem>
      )}
      {canOpenInEditor && !filePath.startsWith('~') && (
        <ContextMenuItem
          // preventDefault keeps the menu open so a launch failure can render
          // in place through editorError rather than vanishing with the menu.
          onSelect={(e) => { e.preventDefault(); void openInEditor() }}
          aria-label={openInEditorLabel}
        >
          <PenLine size={14} className="lucide-inline" />
          {openInEditorLabel}
        </ContextMenuItem>
      )}
      {editorError && (
        <ErrorNoticeMenuItem
          Item={ContextMenuItem}
          message={editorError}
          describedBy={editorErrorId}
        />
      )}
      {canOpen && (
        <ContextMenuItem
          // preventDefault keeps the menu open, matching the Copy row, so what
          // the open reports (a failure, or a launcher that did not start and
          // left only a copy) lands in the notice above while the row that was
          // chosen is still on screen.
          onSelect={(e) => { e.preventDefault(); void revealOrOpenWithAck('open') }}
          aria-label={openLabel}
        >
          <ExternalLink size={14} className="lucide-inline" />
          {openLabel}
        </ContextMenuItem>
      )}
      {canReveal && (
        <ContextMenuItem
          onSelect={(e) => { e.preventDefault(); void revealOrOpenWithAck('reveal') }}
          aria-label={revealLabel}
        >
          <FolderOpen size={14} className="lucide-inline" />
          {revealLabel}
        </ContextMenuItem>
      )}
      {revealError && (
        <ErrorNoticeMenuItem
          Item={ContextMenuItem}
          message={revealError}
          describedBy={revealErrorId}
        />
      )}
      <ContextMenuItem
        onSelect={(e) => { e.preventDefault(); void copyPath() }}
        aria-label={copyLabel}
      >
        {copyStatus === 'copied'
          ? <Check size={14} className="lucide-inline text-ok" aria-hidden="true" />
          : copyStatus === 'failed'
            ? <AlertCircle size={14} className="lucide-inline text-danger" aria-hidden="true" />
            : <Copy size={14} className="lucide-inline" aria-hidden="true" />}
        {copyLabel}
      </ContextMenuItem>
    </>
  )
}

// ── Right-click wrapper ──────────────────────────────────────────────────────

export interface FilePathMenuProps extends InAppPathHandlers {
  /** Absolute file path to act on. */
  filePath: string
  /** The element that triggers the context menu on right-click. */
  children: ReactNode
  /** File or directory — directories hide the Open item (see FilePathMenuItems). */
  kind?: FilePathKind
  /** The line a reference cites; the IDE row opens the file there (see FilePathMenuItems). */
  line?: number
  /** Head the menu with the path, which also names it: for a trigger whose
   *  text is not the path (a Markdown link), so the reader knows the target. */
  showPath?: boolean
  /** No menu for now (the trigger's own `disabled`): for a trigger that may
   *  become a path later, so it keeps one element when it does. */
  disabled?: boolean
}

/**
 * Wrap any element to give it a right-click menu with file-path actions.
 *
 * ```tsx
 * <FilePathMenu filePath="/home/user/report.md">
 *   <span className="file-title">report.md</span>
 * </FilePathMenu>
 * ```
 */
export default function FilePathMenu({ filePath, children, kind, line, onFileOpen, onFolderOpen, showPath, disabled }: FilePathMenuProps) {
  const pathLabelId = useId()
  return (
    <ContextMenu>
      {/* Radix turns the iOS long-press callout off on every trigger; one
          with no menu keeps the element's own (see MessageContextMenu). */}
      <ContextMenuTrigger asChild disabled={disabled} style={disabled ? { WebkitTouchCallout: 'inherit' } : undefined}>
        {children}
      </ContextMenuTrigger>
      <ContextMenuContent className="min-w-[180px]" onClick={e => e.stopPropagation()} aria-labelledby={showPath ? pathLabelId : undefined}>
        {showPath && (
          <>
            {/* Only a width on the primitive (shadcn/no-restyle): the path wraps
                in full on its own span, so its end is never cut off. */}
            <ContextMenuLabel id={pathLabelId} className="max-w-[260px]">
              <span className="break-all font-mono font-normal">{filePath}</span>
            </ContextMenuLabel>
            <ContextMenuSeparator />
          </>
        )}
        <FilePathMenuItems
          filePath={filePath}
          kind={kind}
          line={line}
          onFileOpen={onFileOpen}
          onFolderOpen={onFolderOpen}
        />
      </ContextMenuContent>
    </ContextMenu>
  )
}
