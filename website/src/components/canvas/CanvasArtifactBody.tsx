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
 * with an empty canvas.
 *
 * The page's own exits and its Snapshot reach these saves through
 * `canvasPending`: they flush what is waiting first, and ask before dropping
 * edits a failed or refused save left on this page.
 *
 * The full page draws its own controls outside this lazily loaded body, so they
 * stay while its chunk loads or fails: the body reports its save state through
 * `onStatus` and renders its notices into the page's `noticeSlot`.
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
import { usePublishNavigationStake, useRegisterNavigationLeaveGuard } from '../NavigationLeaveGuard'
import { Btn } from '../ui'
import CanvasEditor from './CanvasEditor'
import { storedImageSrc } from './canvasImages'
import { parseCanvas, serializeCanvas, type Canvas } from './canvasModel'
import { registerCanvasPending } from './canvasPending'

/** How long after the last change a canvas saves. */
const SAVE_DELAY_MS = 700

type SaveState = 'saved' | 'pending' | 'saving' | 'conflict' | 'failed'

const isConflict = (err: unknown) => err instanceof ApiError && err.status === 409

const isOwnToken = (own: ReadonlySet<string>, token: string | undefined) => !!token && own.has(token)

export default function CanvasArtifactBody({ artifact, isCurrent, onStatus, noticeSlot }: {
  artifact: Artifact
  isCurrent: boolean
  /** Hands the page the save state, or why the canvas is read-only (null when there is nothing
   *  to say), for its own controls. Without it the canvas shows that text as a chip in its
   *  top-left corner. */
  onStatus?: (status: string | null) => void
  /** Where the page wants this canvas's notices (a failed or refused save, an unreadable
   *  document): under its own controls. Without it they float in the canvas's own corner. */
  noticeSlot?: HTMLElement | null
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
  // opens read-only rather than saving blind over the file. A canvas whose
  // shown content had text masked is read-only too: an autosave writes the whole
  // document, so it would put the placeholders over the text they hide.
  const redacted = !!artifact.content_redacted && !ownMasked
  // Set by Reload, which adopts a read of its own ahead of the page's copy.
  const [readRedacted, setReadRedacted] = useState(false)
  const editable = isCurrent && !!artifact.content_token && !redacted && !readRedacted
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
  const resolvingRef = useRef(false)
  const [resolving, setResolving] = useState(false)
  // Bumped whenever content from outside replaces the canvas, so the editor
  // drops an undo history that describes a document no longer on screen.
  const [epoch, setEpoch] = useState(0)
  const { confirm, confirmDialog } = useConfirm()

  // What the server holds as far as this page knows: the bytes last read or
  // written, and the token that names them.
  const baseRef = useRef(content)
  const tokenRef = useRef(artifact.content_token)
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

  // A deferred read is reconsidered whenever the draft becomes clean. Own
  // tokens and the base token are ignored as a whole, bytes included, so an
  // echo cannot roll back either the canvas or its next save's token.
  const reconcile = useCallback(() => {
    if (draftRef.current || inFlight.current) return
    const { content: body, parsed: read, token, redacted: readIsRedacted } = latest.current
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
        // The adopted read's mask status can change even when its bytes do not.
        setReadRedacted(readIsRedacted)
      }
    }
    // Untokened file reads reconcile by bytes without replacing the save token.
    // Same bytes under a new token (a past version's identical copy, a read the
    // page already holds): take the token, keep the canvas and its undo history.
    if (body === baseRef.current) return
    baseRef.current = body
    setCanvas(read.ok ? read.canvas : null)
    setEpoch(e => e + 1)
    setError(null)
    setState('saved')
  }, [isCurrent, setState])
  // The save's finally clears inFlight before this post-render effect runs.
  useEffect(reconcile, [artifact.content, artifact.content_token, artifact.content_redacted, isCurrent, state, reconcile])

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
        const saved = await api.updateArtifact(artifact.slug, { content: body, snapshot: false, expected_token: expected })
        baseRef.current = body
        const token = (saved as Artifact | undefined)?.content_token
        tokenRef.current = token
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

  const shown = useRef({ canvas, isCurrent })
  shown.current = { canvas, isCurrent }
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
    if (!editableRef.current) return
    setCanvas(next)
    draftRef.current = next
    if (stateRef.current === 'conflict') return
    setState('pending')
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => { void save() }, SAVE_DELAY_MS)
  }, [save, setState])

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
      ownTokens.current.clear()
      setOwn(null)
      // What was read may be masked before the page's own copy refreshes to say so.
      setReadRedacted(!!live.content_redacted)
      setCanvas(next.ok ? next.canvas : null)
      setEpoch(e => e + 1)
      setError(null)
      setState('saved')
      void qc.invalidateQueries({ queryKey: ['artifact', artifact.slug] })
    } catch (err) {
      setState('failed')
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
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      resolvingRef.current = false
      setResolving(false)
    }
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
    ? (!isCurrent ? t('components.canvas.past_version') : redacted || readRedacted ? t('components.canvas.hidden_text') : t('components.canvas.linked_file'))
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

  const notices = (
    <>
      {state === 'conflict' && (
        <ErrorNotice
          title={t('components.canvas.conflict_title')}
          message={t('components.canvas.conflict_message')}
          // No hand-off: this canvas holds edits that are not saved anywhere yet, and the hand-off navigates away.
          footer={(
            <div className="mt-2 flex gap-2">
              <Btn disabled={resolving} onClick={() => { void reload() }}>{t('components.canvas.conflict_reload')}</Btn>
              <Btn primary disabled={resolving} onClick={() => { void overwrite() }}>{t('components.canvas.conflict_keep_mine')}</Btn>
            </div>
          )}
        />
      )}
      {state === 'failed' && (
        <ErrorNotice
          title={t('components.canvas.save_failed_title')}
          message={error}
          // No hand-off: the failed save is still only on this page, and the hand-off navigates away.
          footer={<div className="mt-2"><Btn onClick={retry}>{t('components.canvas.save_retry')}</Btn></div>}
        />
      )}
    </>
  )

  // The canvas takes the whole page, edge to edge with no border or rounding. Without the
  // page's controls, the status chip and the save notices float over its top-left corner.
  return (
    <div className="relative min-h-0 min-w-0 flex-1" data-testid="canvas-artifact-page">
      {confirmDialog}
      <div data-testid="canvas-artifact" className="absolute inset-0 overflow-hidden">
        <CanvasEditor canvas={canvas} onChange={onChange} readOnly={!editable} epoch={epoch} documentId={artifact.slug}
          imageSrc={imageSrc} uploadImage={artifact.source_path && !artifact.source_copy_only ? undefined : uploadImage} />
      </div>
      {noticeSlot ? placeNotices(notices) : (
        <div className="pointer-events-none absolute left-3 right-3 top-3 flex flex-col items-start gap-2" style={{ zIndex: 10 }}>
          {!onStatus && statusChip}
          <div className="pointer-events-auto w-full max-w-[520px]">{notices}</div>
        </div>
      )}
    </div>
  )
}
