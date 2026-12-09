/**
 * A canvas artifact on its detail page: the editor, always live, saving itself.
 *
 * A canvas has no edit mode. Every change is saved a moment after the last one
 * as a silent live save (`snapshot: false`), so dragging a sticky around never
 * adds a numbered version; the page's Snapshot control still takes one. Each
 * save carries the token of the content it was based on, so a canvas changed
 * elsewhere (another tab, an agent) is never overwritten: the save is refused,
 * autosave stops, and the person picks between reloading and keeping theirs.
 *
 * A past version, and a document that is not a canvas, open read-only. The
 * second matters: saving over content the editor cannot read would replace it
 * with an empty canvas. A canvas whose read masked some text stays editable: the
 * save carries the placeholders, and the server puts the hidden text back under
 * each one the save still holds (`artifact_masked_merge.py`).
 *
 * The page's own exits and its Snapshot reach these saves through
 * `canvasPending`: they flush what is waiting first, and ask before dropping
 * edits a failed or refused save left on this page.
 *
 * The full page draws its own controls outside this lazily loaded body, so they
 * stay while its chunk loads or fails: the body reports its save state through
 * `onStatus` and renders its notices into the page's `noticeSlot`.
 *
 * The board's surface (`useCanvasSurfaceUi`) adds the dock's Thread and Kiro tools,
 * thread pins, section protection and the conductor's input above the dock. A thread's
 * or the conductor's conversation opens in the page's right column through `sideSlot`:
 * the body says when it wants the column (`onSideOpen`) and closes it when the page
 * gives the column to something else (`sideOpen` turning false).
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import type { Artifact } from '../../types'
import { useConfirm } from '../ConfirmDialog'
import ErrorNotice from '../ErrorNotice'
import { copyToClipboard } from '../../utils/clipboard'
import { usePublishNavigationStake, useRegisterNavigationLeaveGuard } from '../NavigationLeaveGuard'
import { Btn } from '../ui'
import CanvasEditor from './CanvasEditor'
import CanvasEmbedBody from './CanvasEmbedBody'
import type { EmbedRenderer } from './CanvasEmbed'
import { storedImageSrc } from './canvasImages'
import { parseCanvas, serializeCanvas, type BoardMode, type Canvas } from './canvasModel'
import { registerCanvasPending } from './canvasPending'
import { useCanvasPlayback, type CanvasCamera } from './playback/useCanvasPlayback'
import { useCanvasSurfaceUi } from './surface/useCanvasSurfaceUi'
import BoardModePicker from './surface/BoardModePicker'
import BoardModeChip from './BoardModeChip'
import { usePatternMenu } from './usePatternMenu'
import { boardModeMenu } from './boardModeMenu'

/** How long after the last change a canvas saves. */
/** An embed's pointer drawn live: an artifact as its viewer shows it, or a Bot's Dashboard. */
const renderEmbed: EmbedRenderer = (file, { live }) => <CanvasEmbedBody file={file} live={live} />

const SAVE_DELAY_MS = 700

type SaveState = 'saved' | 'pending' | 'saving' | 'conflict' | 'failed'

const isConflict = (err: unknown) => err instanceof ApiError && err.status === 409

type Refusal = 'stale' | 'refused' | 'copied' | 'restored' | 'edited'

/** The route's refusal `code` for each masked-merge refusal a 400 can be. */
const REFUSAL_BY_CODE: Record<string, Refusal> = {
  masked_merge_stale: 'stale',
  masked_merge_refused: 'refused',
  masked_merge_copied: 'copied',
  masked_merge_restored: 'restored',
  masked_merge_edited: 'edited',
}

/** Which masked-merge refusal a 400 is, from the route's `code`; `null` for any other error. */
function maskedRefusal(err: unknown): Refusal | null {
  if (!(err instanceof ApiError) || err.status !== 400) return null
  try {
    const code = (JSON.parse(err.body) as { code?: unknown }).code
    return typeof code === 'string' ? REFUSAL_BY_CODE[code] ?? null : null
  } catch {
    return null
  }
}

const isOwnToken = (own: ReadonlySet<string>, token: string | undefined) => !!token && own.has(token)

export default function CanvasArtifactBody({ artifact, isCurrent, onStatus, noticeSlot, sideSlot, sideOpen, onSideOpen }: {
  artifact: Artifact
  isCurrent: boolean
  /** Hands the page the save state, or why the canvas is read-only (null when there is nothing
   *  to say), for its own controls. Without it the canvas shows that text as a chip in its
   *  top-left corner. */
  onStatus?: (status: string | null) => void
  /** Where the page wants this canvas's notices (a failed or refused save, an unreadable
   *  document): under its own controls. Without it they float in the canvas's own corner. */
  noticeSlot?: HTMLElement | null
  /** Where the page wants a surface conversation: its right column. Without it the
   *  conversation docks at the board's own right edge. */
  sideSlot?: HTMLElement | null
  /** Whether the page's column is showing this body's conversation. */
  sideOpen?: boolean
  /** Told when this body opens or closes a conversation for the column. */
  onSideOpen?: (open: boolean) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  // Every token this page's saves made current or replaced: each names content
  // no newer than what the page shows. The save loop and the sync read the ref
  // between renders; the state holds the same set, with the bytes the last save
  // wrote, for rendering. Reload clears both.
  const ownTokens = useRef(new Set<string>())
  const [own, setOwn] = useState<{ tokens: ReadonlySet<string>; body: string } | null>(null)
  // A masked read named by one of those tokens masks only bytes this page wrote
  // or replaced, so the page keeps showing the bytes its last save wrote instead.
  const ownMasked = isCurrent && !!artifact.content_redacted && !!artifact.content_token && !!own && own.tokens.has(artifact.content_token)
  const content = ownMasked ? own.body : artifact.content ?? ''
  // Every save names the token of the content it was based on, which is what
  // stops it overwriting a change made elsewhere. A canvas that mirrors a file
  // on disk has no token to name (the store compares nothing for it), so it
  // opens read-only rather than saving blind over the file.
  const editable = isCurrent && !!artifact.content_token
  const editableRef = useRef(editable)
  editableRef.current = editable
  const parsed = useMemo(() => parseCanvas(content), [content])
  // A picture the store holds for this canvas; any other `file` (an imported board's) has no address here.
  const imageSrc = useCallback(
    (file: string) => storedImageSrc(artifact.slug, file),
    [artifact.slug],
  )
  const uploadImage = useCallback((file: File) => api.uploadCanvasImage(artifact.slug, file), [artifact.slug])
  const [canvas, setCanvas] = useState<Canvas | null>(parsed.ok ? parsed.canvas : null)
  const [state, setStateNow] = useState<SaveState>('saved')
  const [error, setError] = useState<string | null>(null)
  // A refused masked merge fails the same way on every retry, so its notice
  // offers a reload instead.
  const [refusal, setRefusal] = useState<Refusal | null>(null)
  // Whether the text on screen came from a masked read, so it holds placeholders
  // for values the server keeps. A credential the owner types stays as typed on
  // this page: the save's reply is never taken over the page's own copy.
  const [maskedRead, setMaskedRead] = useState(!!artifact.content_redacted)
  const maskedReadRef = useRef(maskedRead)
  const [copied, setCopied] = useState<'ok' | 'failed' | null>(null)
  const resolvingRef = useRef(false)
  const [resolving, setResolving] = useState(false)
  // Bumped whenever content from outside replaces the canvas, so the editor
  // drops an undo history that describes a document no longer on screen.
  const [epoch, setEpoch] = useState(0)
  const { confirm, confirmDialog } = useConfirm()
  // The save loop is defined below the surface; its sends reach it through this ref.
  const flushRef = useRef<() => Promise<boolean>>(async () => true)
  const beforeSend = useCallback(() => flushRef.current(), [])
  const surface = useCanvasSurfaceUi({ slug: artifact.slug, isCurrent, shapes: canvas?.shapes ?? [], beforeSend })
  const surfaceOpen = !!surface.panel
  useEffect(() => { onSideOpen?.(surfaceOpen) }, [onSideOpen, surfaceOpen])
  useEffect(() => () => onSideOpen?.(false), [onSideOpen])
  // The page gave its column to its own chat, comments or activity: close ours.
  const { closePanel } = surface
  const sideWas = useRef(sideOpen)
  useEffect(() => {
    if (sideWas.current && sideOpen === false && surfaceOpen) closePanel()
    sideWas.current = sideOpen
  }, [sideOpen, surfaceOpen, closePanel])
  // A change that arrives while the person is talking to the board's agents plays
  // on the board step by step; any other outside change appears at once.
  const camera = useRef<CanvasCamera | null>(null)
  const playback = useCanvasPlayback({ camera, thinking: isCurrent && surface.agentRunning })
  const playRef = useRef<(before: Canvas, after: Canvas) => void>(() => {})
  playRef.current = (before, after) => {
    if (!surface.conversing || !isCurrent) return
    if (playback.start(before, after)) (document.activeElement as HTMLElement | null)?.blur?.()
  }
  const playingRef = useRef(false)
  playingRef.current = playback.playing

  // What the server holds as far as this page knows: the bytes last read or
  // written, and the token that names them.
  const baseRef = useRef(content)
  const tokenRef = useRef(artifact.content_token)
  // The token of the read whose placeholders the canvas holds. It moves with
  // tokenRef except on "Keep mine", which saves the old draft against the live
  // token: the server then refuses a merge that would pair old placeholders with
  // the newer version's hidden values.
  const placeholdersRef = useRef(artifact.content_token)
  const liveBeforeHistory = useRef<string | null>(null)
  const draftRef = useRef<Canvas | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const inFlight = useRef<Promise<void> | null>(null)
  // The save loop reads the state between renders (after an await, from a
  // timer), so the ref moves in the same call as the state, never a render later.
  const stateRef = useRef<SaveState>('saved')
  const setState = useCallback((next: SaveState) => {
    stateRef.current = next
    setStateNow(next)
  }, [])
  // Only a new page read replaces this ref; a local render cannot replace a
  // newer Reload response with the page's still-stale copy.
  const latest = useRef({ content, parsed, token: artifact.content_token, redacted: !!artifact.content_redacted })
  useEffect(() => {
    const body = artifact.content ?? ''
    latest.current = { content: body, parsed: parseCanvas(body), token: artifact.content_token, redacted: !!artifact.content_redacted }
  }, [artifact.content, artifact.content_token, artifact.content_redacted])
  const takeRead = useCallback((redacted: boolean) => {
    maskedReadRef.current = redacted
    setMaskedRead(redacted)
  }, [])

  // What the screen shows, for handlers that run between renders.
  const shown = useRef({ canvas, isCurrent })
  shown.current = { canvas, isCurrent }

  // A deferred read is reconsidered whenever the draft becomes clean. Own
  // tokens and the base token are ignored as a whole, bytes included, so an
  // echo cannot roll back either the canvas or its next save's token.
  const reconcile = useCallback(() => {
    if (draftRef.current || inFlight.current) return
    const { content: body, parsed: read, token, redacted } = latest.current
    if (!isCurrent) {
      // Keep the live bytes and token together while snapshots replace the view.
      if (liveBeforeHistory.current === null) liveBeforeHistory.current = baseRef.current
    } else {
      // An own-token echo must leave the live canvas, not the last snapshot.
      if (liveBeforeHistory.current !== null) {
        baseRef.current = liveBeforeHistory.current
        liveBeforeHistory.current = null
        const live = parseCanvas(baseRef.current)
        setCanvas(live.ok ? live.canvas : null)
        setEpoch(e => e + 1)
      }
      if (token) {
        if (isOwnToken(ownTokens.current, token) || token === tokenRef.current) return
        tokenRef.current = token
        placeholdersRef.current = token
        takeRead(redacted)
      }
    }
    // Untokened file reads reconcile by bytes without replacing the save token.
    // Same bytes under a new token (a past version's identical copy, a read the
    // page already holds): take the token, keep the canvas and its undo history.
    if (body === baseRef.current) return
    baseRef.current = body
    const before = shown.current.canvas
    if (before && read.ok) playRef.current(before, read.canvas)
    setCanvas(read.ok ? read.canvas : null)
    setEpoch(e => e + 1)
    setError(null)
    setState('saved')
  }, [isCurrent, setState, takeRead])
  // The save's finally clears inFlight before this post-render effect runs.
  useEffect(reconcile, [artifact.content, artifact.content_token, isCurrent, state, reconcile])

  const save = useCallback((): Promise<void> => {
    timer.current = null
    if (inFlight.current) return inFlight.current
    const draft = draftRef.current
    if (!draft || stateRef.current === 'conflict') return Promise.resolve()
    const body = serializeCanvas(draft)
    if (body === baseRef.current) { draftRef.current = null; setState('saved'); return Promise.resolve() }
    setState('saving')
    const run = (async () => {
      try {
        const expected = tokenRef.current
        // placeholders_token marks a save built from a masked read, and names that
        // read. Only the editor sends it; a page showing no placeholder omits it, so
        // its text (literal placeholder text included) is written as sent.
        const saved = await api.updateArtifact(artifact.slug, {
          content: body, snapshot: false, expected_token: expected,
          ...(maskedReadRef.current ? { placeholders_token: placeholdersRef.current } : {}),
        })
        baseRef.current = body
        const token = (saved as Artifact | undefined)?.content_token
        tokenRef.current = token
        placeholdersRef.current = token
        if (token) {
          ownTokens.current.add(token)
          if (expected) ownTokens.current.add(expected)
          setOwn({ tokens: new Set(ownTokens.current), body })
        } else {
          ownTokens.current.clear()
          setOwn(null)
        }
        if (draftRef.current === draft) draftRef.current = null
        setError(null)
        setState(draftRef.current ? 'pending' : 'saved')
        void qc.invalidateQueries({ queryKey: ['artifact', artifact.slug] })
      } catch (err) {
        if (isConflict(err)) {
          setState('conflict')
        } else {
          setState('failed')
          setRefusal(maskedRefusal(err))
          setError(err instanceof Error ? err.message : String(err))
        }
      } finally {
        inFlight.current = null
      }
      // Changes made while that save was on the wire go out next. The cast is for
      // the compiler: the ref changed across the await, which narrowing cannot see.
      const now = stateRef.current as SaveState
      if (draftRef.current && now !== 'conflict' && now !== 'failed') {
        timer.current = setTimeout(() => { void save() }, SAVE_DELAY_MS)
      }
    })()
    inFlight.current = run
    return run
  }, [artifact.slug, qc, setState])

  /** Send what is waiting now. `true` once the server holds what this page shows. */
  const flush = useCallback(async (): Promise<boolean> => {
    // A save can find more edits waiting when it lands, so go round until none
    // are; the bound only stops a person typing through a flush from holding it.
    for (let round = 0; round < 4; round++) {
      if (timer.current) { clearTimeout(timer.current); timer.current = null }
      if (inFlight.current) { await inFlight.current; continue }
      if (!draftRef.current) return true
      if (stateRef.current === 'conflict') return false
      await save()
      const now = stateRef.current as SaveState
      if (now === 'conflict' || now === 'failed') return false
    }
    return !draftRef.current && !inFlight.current
  }, [save])
  flushRef.current = flush

  /** What the screen shows on the current version, waiting edits included. */
  const currentDocument = useCallback((): string | null => {
    const { canvas: now, isCurrent: live } = shown.current
    return live && now ? serializeCanvas(now) : null
  }, [])

  /** Drop this page's unsaved edits, then reconcile any deferred server read. */
  const discard = useCallback(() => {
    if (timer.current) { clearTimeout(timer.current); timer.current = null }
    draftRef.current = null
    const base = parseCanvas(baseRef.current)
    setCanvas(base.ok ? base.canvas : null)
    setEpoch(e => e + 1)
    setError(null)
    setState('saved')
    reconcile()
  }, [reconcile, setState])

  useEffect(() => registerCanvasPending(artifact.slug, { flush, discard, document: currentDocument }), [artifact.slug, flush, discard, currentDocument])

  // Leaving unmounts the only copy of edits the server does not hold yet, so an
  // exit waits for them. A waiting or in-flight save is finished here, while the
  // page still exists to show if it fails; the exit is refused meanwhile, and the
  // next one goes through once the save has landed. The guard cannot resume the
  // exit itself: the shell's registry does not pass its target. Edits a failed or
  // refused save left behind ask before they are dropped.
  usePublishNavigationStake(state !== 'saved')
  useRegisterNavigationLeaveGuard(() => {
    const now = stateRef.current
    if (now === 'saved' && !draftRef.current && !inFlight.current) return true
    if (now === 'pending' || now === 'saving') {
      void flush()
      return false
    }
    void confirm({
      title: t('pages.artifactDetailPage.discard_unsaved_changes'),
      confirmLabel: t('pages.artifactDetailPage.discard_changes_button'),
    }).then(ok => { if (ok) discard() })
    return false
  })

  const onChange = useCallback((next: Canvas) => {
    // A Reload or Keep mine in flight replaces the canvas: an edit made meanwhile would be
    // saved against the token the replacement is about to move. The board is also
    // locked while a change plays: the editor shows a display copy.
    if (!editableRef.current || resolvingRef.current || playingRef.current) return
    setCanvas(next)
    draftRef.current = next
    if (stateRef.current === 'conflict') return
    setState('pending')
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => { void save() }, SAVE_DELAY_MS)
  }, [save, setState])
  const patterns = usePatternMenu(canvas, onChange)
  /** Puts the board in *mode*; Whiteboard is the default and stores no mode. */
  const setMode = useCallback((mode: BoardMode) => {
    const now = shown.current.canvas
    if (!now || (now.mode ?? 'whiteboard') === mode) return
    const { mode: _old, ...rest } = now
    void _old
    onChange(mode === 'whiteboard' ? rest : { ...rest, mode })
  }, [onChange])

  // Leaving the page saves what is waiting rather than dropping it; closing the
  // tab with a save outstanding asks first.
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (draftRef.current) e.preventDefault()
    }
    window.addEventListener('beforeunload', warn)
    return () => {
      window.removeEventListener('beforeunload', warn)
      if (timer.current) { clearTimeout(timer.current); void save() }
    }
  }, [save])

  /** Drop this page's edits and show what the server holds now. */
  const reload = async () => {
    if (resolvingRef.current) return
    resolvingRef.current = true
    setResolving(true)
    if (timer.current) clearTimeout(timer.current)
    try {
      const live = await api.artifact(artifact.slug) as Artifact
      const body = live.content ?? ''
      const next = parseCanvas(body)
      latest.current = { content: body, parsed: next, token: live.content_token, redacted: !!live.content_redacted }
      draftRef.current = null
      baseRef.current = body
      liveBeforeHistory.current = null
      tokenRef.current = live.content_token
      placeholdersRef.current = live.content_token
      takeRead(!!live.content_redacted)
      setCopied(null)
      ownTokens.current.clear()
      setOwn(null)
      setCanvas(next.ok ? next.canvas : null)
      setEpoch(e => e + 1)
      setError(null)
      setState('saved')
      void qc.invalidateQueries({ queryKey: ['artifact', artifact.slug] })
    } catch (err) {
      setState('failed')
      setRefusal(null)
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      resolvingRef.current = false
      setResolving(false)
    }
  }

  /** Keep this page's canvas: save it over whatever changed elsewhere. */
  const overwrite = async () => {
    if (resolvingRef.current) return
    resolvingRef.current = true
    setResolving(true)
    try {
      const live = await api.artifact(artifact.slug) as Artifact
      tokenRef.current = live.content_token
      baseRef.current = live.content ?? ''
      liveBeforeHistory.current = null
      setState('pending')
      await save()
    } catch (err) {
      setState('failed')
      setRefusal(null)
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      resolvingRef.current = false
      setResolving(false)
    }
  }

  // What a masked conflict leaves the owner: the text of the shapes they edited, to put
  // somewhere safe before Reload drops it.
  const copyMine = async () => {
    const base = parseCanvas(baseRef.current)
    const was = new Map(base.ok ? base.canvas.shapes.map(s => [s.id, s.text]) : [])
    const texts = (canvas?.shapes ?? []).filter(s => s.text)
    const edited = texts.filter(s => was.get(s.id) !== s.text)
    setCopied(await copyToClipboard((edited.length ? edited : texts).map(s => s.text).join('\n\n')) ? 'ok' : 'failed')
  }

  const retry = () => {
    setError(null)
    setState('pending')
    void save()
  }

  const status = state === 'saving' ? t('components.canvas.status_saving')
    : state === 'pending' ? t('components.canvas.status_pending')
      : state === 'saved' ? t('components.canvas.status_saved') : null
  const readOnlyNote = !editable
    ? (!isCurrent ? t('components.canvas.past_version') : t('components.canvas.linked_file'))
    : null
  const chipText = !canvas ? null : editable ? status : readOnlyNote
  useEffect(() => { onStatus?.(chipText) }, [onStatus, chipText])
  // Unmounted (another artifact, a failed reload of the chunk), it has no state to report.
  useEffect(() => () => onStatus?.(null), [onStatus])
  /** The page's slot when it has one, else in place. */
  const placeNotices = (notices: ReactNode) => (noticeSlot ? createPortal(notices, noticeSlot) : notices)

  if (!canvas) {
    return (
      <div className="flex min-w-0 flex-1 flex-col items-start gap-3 p-3" data-testid="canvas-artifact-page">
        {/* No hand-off: on the canvas page (noticeSlot set) the page also holds the comment column, whose
            add, reply and edit drafts are not saved anywhere yet, and the hand-off navigates away. On its own,
            nothing here is unsaved, so the agent can be asked to repair the stored document. */}
        {noticeSlot
          ? placeNotices(<ErrorNotice title={t('components.canvas.unreadable_title')} message={t('components.canvas.unreadable_message')} className="w-full max-w-[520px]" />)
          : <ErrorNotice title={t('components.canvas.unreadable_title')} message={t('components.canvas.unreadable_message')} askAgent className="w-full max-w-[520px]" />}
      </div>
    )
  }

  const statusChip = chipText && (
    <div data-testid={editable ? 'canvas-save-status' : 'canvas-readonly-note'} aria-live="polite"
      className="pointer-events-none rounded-md bg-bg-elevated px-2 py-0.5 text-[11px] text-muted shadow-sm">
      {chipText}
    </div>
  )

  // A failed copy reads as a failure: only an untried or successful copy is the green primary button.
  const copyButton = (
    <Btn primary={copied !== 'failed'} danger={copied === 'failed'} onClick={() => { void copyMine() }}>
      {t(copied === 'ok' ? 'components.canvas.conflict_copied' : copied === 'failed' ? 'components.canvas.conflict_copy_failed' : 'components.canvas.conflict_copy_mine')}
    </Btn>
  )

  const notices = (
    <>
      {editable && maskedRead && state !== 'conflict' && state !== 'failed' && (
        <div data-testid="canvas-masked-note" className="text-[12px] text-text">
          {t('components.canvas.masked_saved_note')}
        </div>
      )}
      {state === 'conflict' && (
        <ErrorNotice
          title={t('components.canvas.conflict_title')}
          // A masked canvas cannot be saved over the newer version (its placeholders would pair with
          // the other writer's hidden values), so Keep my version would only end in a refusal.
          message={t(maskedRead ? 'components.canvas.conflict_masked_message' : 'components.canvas.conflict_message')}
          // No hand-off: this canvas holds edits that are not saved anywhere yet, and the hand-off navigates away.
          footer={(
            <div className="mt-2 flex gap-2">
              <Btn disabled={resolving} onClick={() => { void reload() }}>{t('components.canvas.conflict_reload')}</Btn>
              {maskedRead
                ? copyButton
                : <Btn primary disabled={resolving} onClick={() => { void overwrite() }}>{t('components.canvas.conflict_keep_mine')}</Btn>}
            </div>
          )}
        />
      )}
      {state === 'failed' && (
        <ErrorNotice
          title={t('components.canvas.save_failed_title')}
          message={refusal === 'stale' ? t('components.canvas.masked_stale_message')
            : refusal === 'copied' ? t('components.canvas.masked_copied_message')
              : refusal === 'restored' ? t('components.canvas.masked_restored_message')
                : refusal === 'edited' ? t('components.canvas.masked_edited_message')
                  : refusal === 'refused' ? t('components.canvas.masked_refused_message') : error}
          // No hand-off: the failed save is still only on this page, and the hand-off navigates away.
          footer={(
            <div className="mt-2 flex gap-2">
              {refusal
                ? <Btn disabled={resolving} onClick={() => { void reload() }}>{t('components.canvas.conflict_reload')}</Btn>
                : <Btn onClick={retry}>{t('components.canvas.save_retry')}</Btn>}
              {refusal === 'stale' && copyButton}
            </div>
          )}
        />
      )}
      {surface.notice}
    </>
  )

  // The canvas takes the whole page, edge to edge with no border or rounding. Without the
  // page's controls, the status chip and the save notices float over its top-left corner.
  return (
    <div className="relative min-h-0 min-w-0 flex-1" data-testid="canvas-artifact-page">
      {confirmDialog}
      {patterns.dialog}
      <div data-testid="canvas-artifact" className="absolute inset-0 overflow-hidden">
        <CanvasEditor canvas={playback.display ?? canvas} onChange={onChange} readOnly={!editable} epoch={epoch} camera={camera} documentId={artifact.slug}
          imageSrc={imageSrc} renderEmbed={renderEmbed} uploadImage={artifact.source_path && !artifact.source_copy_only ? undefined : uploadImage}
          overlay={surface.overlay} extraMenuItems={editable ? (at, ids) => [...patterns.menuItems(at, ids), ...surface.menuItems(at, ids), ...boardModeMenu(canvas, onChange)] : undefined}
          hostTools={editable ? surface.hostTools : undefined} aboveDock={editable ? surface.aboveDock : undefined}
          besideZoom={<BoardModeChip mode={canvas.mode} onPick={editable ? setMode : undefined} />} />
        {playback.layer}
        {editable && surface.choosingMode && (
          // Above the board, clear of the dock and the conductor's input at its foot.
          <div className="pointer-events-none absolute inset-x-0 bottom-[140px] top-0 flex items-center justify-center" style={{ zIndex: 9 }}>
            <BoardModePicker current={canvas.mode}
              onPick={mode => setMode(mode)}
              onStart={(mode, prompt) => { setMode(mode); surface.startWith(prompt) }}
              onSkip={surface.skipChoosing} />
          </div>
        )}
      </div>
      {/* A page that has a column passes its slot, null until the column has mounted. */}
      {surface.panel && (sideSlot === undefined
        ? <div className="absolute bottom-0 right-0 top-0 flex border-l border-border bg-card" style={{ zIndex: 11 }}>{surface.panel}</div>
        : sideSlot && createPortal(surface.panel, sideSlot))}
      {noticeSlot ? placeNotices(notices) : (
        <div className="pointer-events-none absolute left-3 right-3 top-3 flex flex-col items-start gap-2" style={{ zIndex: 10 }}>
          {!onStatus && statusChip}
          <div className="pointer-events-auto w-full max-w-[520px]">{notices}</div>
        </div>
      )}
    </div>
  )
}
