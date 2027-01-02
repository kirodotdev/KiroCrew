import { useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  BookOpen,
  Brain,
  CalendarClock,
  FileSearch,
  FolderOpen,
  Loader2,
  Plug,
  RefreshCw,
  Settings2,
  ShieldCheck,
  Sparkles,
  type LucideIcon,
} from 'lucide-react'
import {
  api,
  ApiError,
  type AgentImportApplyRequest,
  type AgentImportApplyResponse,
  type AgentImportConflictStrategy,
  type AgentImportSource,
} from '../api/client'
import { parseErrorCode, reportForError } from '../utils/errorReport'
import { PREVIEW_FIRST_RUN_CARDS } from '../utils/previewFlags'
import { apiErrorCode, CONFIG_UNREADABLE_CODE, configUnreadableSetupMessage, saveFailureText } from '../api/apiError'
import { withOriginLink } from './withOriginLink'
import { fmtList, fmtNumber } from '../i18n/format'
import { useDocumentImeLatch } from '../hooks/useImeGuard'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { useReducedMotion } from '../hooks/useReducedMotion'
import { useLocalCrewHidden } from './overlayRoot'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from './chat-input/escapeOwners'
import { Btn, SendBtn } from './ui'
import ErrorNotice from './ErrorNotice'
import AgentSpecNotRewrittenNotice, { agentSpecNotRewritten } from './AgentSpecNotRewrittenNotice'
import OnboardingChapterShell, { OnboardingShellContext } from './OnboardingChapterShell'

import { i18nT } from '../i18n/t'
type Stage = 1 | 2 | 3 | 4

/** The wizard's stages, in order. Only the COUNT is ever displayed (the "2 of 4"
 *  eyebrow) — each stage's on-screen heading and description are separate,
 *  already-localised strings in `stageHeader`. This used to be an array of
 *  English stage NAMES ('Sources', 'Categories', 'Review', 'Results') that
 *  nothing rendered, which read like a label table needing translation and was
 *  not one. Typed as `Stage[]` so an id here has to be a real stage. */
const STAGES: Stage[] = [1, 2, 3, 4]
/* A DENYLIST, not an allowlist. An allowlist of known source ids would silently
 * hide a source an edition registered through the backend's import-source
 * registry, which is the one thing this list must not do. What still needs
 * naming is the inverse: Quick is a first-run setup mode, never an import
 * source, and it must not appear as an import option even if it ever reaches
 * this payload. The backend rejects the id too; this is the second line. */
const NON_SOURCE_IDS = new Set(['quick'])
const SUPPORTED_CATEGORY_IDS = new Set([
  'instructions',
  'memories',
  'workspaces',
  'mcp_servers',
  'skills',
  'schedules',
  'settings',
])
const CATEGORY_ICONS: Record<string, LucideIcon> = {
  instructions: BookOpen,
  memories: Brain,
  workspaces: FolderOpen,
  mcp_servers: Plug,
  skills: Sparkles,
  schedules: CalendarClock,
  settings: Settings2,
}

function supportedCategories(source: AgentImportSource) {
  return source.categories.filter(category =>
    category.count > 0
    && SUPPORTED_CATEGORY_IDS.has(category.id),
  )
}

function eligibleSources(sources: AgentImportSource[]): AgentImportSource[] {
  return sources.filter(source =>
    source.detected
    && !NON_SOURCE_IDS.has(source.id)
    && supportedCategories(source).length > 0,
  )
}

type SkipReasonKind =
  | 'prose' | 'unreadable' | 'credentials' | 'too_large' | 'invalid'
  | 'unsupported' | 'excluded' | 'path_rejected' | 'other'

/** The kind of a scan skip reason. The scan reports one of dozens of backend
 *  codes (`onboarding_scan.py` and the source readers), so each is read by its
 *  kind, not listed one by one. A reason already written as prose (a gateway
 *  that sends a sentence) is its own kind and is shown as it came. */
function skipReasonKind(reason: string): SkipReasonKind {
  if (!/^[a-z0-9]+(_[a-z0-9]+)*$/.test(reason)) return 'prose'
  if (reason === 'source_unreadable' || /(^read_failed|_read_failed|_open_failed)$/.test(reason)) return 'unreadable'
  if (/credential|secret/.test(reason)) return 'credentials'
  if (/(_limit|_too_large|_too_long|_truncated)$/.test(reason)) return 'too_large'
  // The scan marks these as unsupported, not broken: a store or schedule it
  // cannot carry over yet.
  if (/^unsupported_|_unsupported$|_unavailable$|^unstable_|^ambiguous_|^timezone_required$/.test(reason)
    && reason !== 'workspace_unavailable') return 'unsupported'
  if (/^invalid_|^workspace_|^empty_/.test(reason)) return 'invalid'
  if (/_excluded$|^sensitive_path_rejected$/.test(reason)) return 'excluded'
  if (/_rejected$|^outside_source_root$/.test(reason)) return 'path_rejected'
  return 'other'
}

/** A scan skip reason in the reader's language. The code stays on the row's
 *  `data-reason` for support, and an unknown code still reads as a plain
 *  "skipped" rather than as the raw identifier. */
export function skipReasonText(reason: string): string {
  switch (skipReasonKind(reason)) {
    case 'prose': return reason
    case 'unreadable': return i18nT('components.agentImportFlow.files_could_not_be_read')
    case 'credentials': return i18nT('components.agentImportFlow.skip_reason_credentials')
    case 'too_large': return i18nT('components.agentImportFlow.skip_reason_too_large')
    case 'invalid': return i18nT('components.agentImportFlow.skip_reason_invalid')
    case 'unsupported': return i18nT('components.agentImportFlow.skip_reason_unsupported')
    case 'excluded': return i18nT('components.agentImportFlow.skip_reason_excluded')
    case 'path_rejected': return i18nT('components.agentImportFlow.skip_reason_path_rejected')
    case 'other': return i18nT('components.agentImportFlow.skip_reason_other')
  }
}

function errorMessage(error: unknown, fallback: string): string {
  // The shared transport has already replaced an auth-expired denial with its
  // actionable, localized sign-in instructions. Preserve that message before
  // considering the route fallback: gateway auth bodies also carry a `code`,
  // and treating every coded response alike would turn "sign in again" into a
  // futile "try again".
  if (error instanceof ApiError && error.authRequired && error.message) {
    return error.message
  }
  if (error instanceof ApiError) {
    const code = parseErrorCode(error.body)
    // `_caller` is the handler's defense-in-depth owner gate. Normally the
    // shared auth middleware refuses first; if this 401 reaches the component,
    // retrying the import cannot add the missing identity. Use existing
    // localized recovery copy instead of the operation's retry fallback.
    if (code === 'auth_required') {
      return i18nT('components.kiroPrerequisiteGate.sign_in_again_to_continue')
    }
    // A backend `code` means the refusal is already identified, so *fallback*
    // -- which every call site supplies from the i18n catalog -- describes it in
    // the reader's language. The server's own `error` prose for these routes is
    // English produced in Python ("invalid request", "request failed") that
    // never passes through a catalog, and it says strictly less than the
    // fallback does. An error with no code keeps rendering its message: there
    // it may be the only detail available.
    if (code) return fallback
  }
  return error instanceof Error && error.message ? error.message : fallback
}

/** The completed-flag write's failure, in the reader's language. A refusal the
 *  gateway names by a code with a way forward (`config_unreadable`,
 *  `file_pending_review`) says so and links the place to fix it; the footer's
 *  "Close setup for now" stays the way out. */
function completionErrorMessage(error: unknown): string {
  // Only the done mark failed here: an import already run stays written, so
  // "nothing was saved" would be false and send the person to import again.
  if (apiErrorCode(error) === CONFIG_UNREADABLE_CODE) return configUnreadableSetupMessage()
  return saveFailureText(
    error,
    errorMessage(error, i18nT('components.agentImportFlow.could_not_save_onboarding_state')),
  )
}

// Animated "Importing…" label — cycles the trailing dots between ".", ".." and
// "..." while an import is in flight. The dots span reserves width so the
// button doesn't jitter as they grow. Ticking text is motion too: under reduced
// motion the label holds still, and the disabled button still says it is busy.
function ImportingLabel() {
  const [dots, setDots] = useState('.')
  const reduceMotion = useReducedMotion()
  useEffect(() => {
    if (reduceMotion) return
    const id = setInterval(() => setDots(d => (d.length >= 3 ? '.' : `${d}.`)), 400)
    return () => clearInterval(id)
  }, [reduceMotion])
  return (
    <>
      {i18nT('components.agentImportFlow.importing')}<span className="inline-block w-3 text-left">{reduceMotion ? '' : dots}</span>
    </>
  )
}

export type AgentImportExit = 'done' | 'skip' | 'empty'

/** The one rule for how the chapter ended: an import that ran wins over how it closed. */
function importExit(imported: boolean, byItself: boolean): AgentImportExit {
  return imported ? 'done' : byItself ? 'empty' : 'skip'
}

/** Two runs of one import as one answer. The second sends the same picks: the first run's items come back as
 *  old, or as imported where a provider replaces Crew's memory. What it settled more is what is new. */
function addRun(before: AgentImportApplyResponse | null, run: AgentImportApplyResponse): AgentImportApplyResponse {
  if (!before) return run
  const { summary: past, came_over: then } = before
  const { summary: last, came_over: now } = run
  const more = Math.max(0, last.imported + last.deduplicated - past.imported - past.deduplicated)
  const came = Math.min(last.imported, more)
  return {
    ...run,
    summary: { ...last, imported: past.imported + came, deduplicated: past.deduplicated + more - came },
    came_over: then && now && { skills: then.skills + now.skills, instructions: [...then.instructions, ...now.instructions] },
  }
}

export default function AgentImportFlow({
  initialOpen,
  keepOpenWhenEmpty = false,
  onComplete,
  onSkipAll,
  onDismiss,
}: {
  initialOpen: boolean
  // First run finishes this chapter by itself when the scan finds nothing to
  // import. A replay the user asked for keeps the empty result on screen, or the
  // click is answered by a dialog that closes before it shows anything.
  keepOpenWhenEmpty?: boolean
  // How the chapter ended: `done` once the person ran an import (whatever it
  // brought in), `skip` when they left without running one, `empty` when it
  // finished by itself with nothing to import. No value when the person left
  // without the completed flag being saved.
  onComplete: (exit?: AgentImportExit) => void
  // "Skip all" abandons the whole first-run flow (import + onboarding tour) and
  // drops the user straight into the product. Falls back to onComplete when the
  // host does not provide a distinct skip-all path. The value is how this
  // chapter itself ended, as `onComplete` gives it.
  onSkipAll?: (exit?: AgentImportExit) => void
  // The flow closed itself without finishing: an "Ask the agent" hand-off took the
  // user to chat. The host drops its open signal so the flow can open again, and
  // does NOT mark the chapter done, because nothing was imported or skipped.
  onDismiss?: () => void
}) {
  const [open, setOpen] = useState(initialOpen)
  const [stage, setStage] = useState<Stage>(1)
  // The last import that landed. A conflict resolution re-runs the apply, and
  // a new run clears the mutation's own result while it is in flight and keeps
  // none after a failure; the results screen reads this so its counts and its
  // resolution buttons stay put across a re-apply, whatever that one does.
  const [lastApplied, setLastApplied] = useState<AgentImportApplyResponse | null>(null)
  // Whether the person ran an import while this flow was open. Every exit reads
  // it through `exitOf`, so a later "Skip import" or an empty rescan (after
  // "Import another") still ends the chapter as done.
  const importedOnce = useRef(false)
  const exitOf = (byItself: boolean) => importExit(importedOnce.current, byItself)
  // The first-run preview: the results step says in plain words what came over.
  const plainWords = usePreviewFlag(PREVIEW_FIRST_RUN_CARDS)
  // A run that failed may have brought items over, and no answer says which.
  const runFailed = useRef(false)
  const [scanGeneration, setScanGeneration] = useState(0)
  const [selectedSources, setSelectedSources] = useState<Set<string>>(new Set())
  const [strategy, setStrategy] = useState<AgentImportConflictStrategy>('skip')
  const [selectedCategories, setSelectedCategories] = useState<Record<string, Set<string>>>({})
  // Which exit the last failed completed-flag write was for, so "Continue
  // without saving" takes the user where they were going, not somewhere else.
  const [failedExit, setFailedExit] = useState<'complete' | 'skipAll' | null>(null)
  // The focus trap queries the dialog element. Inside a persistent shell host
  // the dialog is host-owned, so use its ref; standalone we own it locally.
  const shellHost = useContext(OnboardingShellContext)
  const localDialogRef = useRef<HTMLDivElement>(null)
  const dialogRef = shellHost?.dialogRef ?? localDialogRef
  const headingRef = useRef<HTMLHeadingElement>(null)
  const previousFocusRef = useRef<HTMLElement | null>(null)
  const previousInitialOpenRef = useRef(initialOpen)
  const initializedScanGenerationRef = useRef<number | null>(null)
  // Shared IME latch for the Tab trap below: a Tab that lands during an IME
  // composition (or its post-`compositionend` window) is choosing a candidate,
  // not leaving the field, so the trap must decline it instead of yanking
  // focus and aborting the composition (`useDialogFocusTrap` is the reference
  // consumer of the same seam).
  const imeLatch = useDocumentImeLatch(open)

  const scanQuery = useQuery({
    queryKey: ['agent-import-scan', scanGeneration],
    queryFn: () => api.onboardingImportScan(),
    enabled: open,
    retry: false,
    refetchOnWindowFocus: false,
  })
  const sources = useMemo(
    () => eligibleSources(scanQuery.data?.sources ?? []),
    [scanQuery.data?.sources],
  )

  /* Sources the backend DETECTED but could not read. A source-level diagnostic
   * (empty category id) means the whole source failed, not one of its categories.
   * These must never be treated as "nothing found": with no eligible sources the
   * auto-complete effect below would mark first-run import done and close the
   * dialog, so a user whose only agent hits a reader bug would never learn their
   * setup was detected and would never be re-offered the import. */
  const unreadableSources = useMemo(
    () => (scanQuery.data?.skipped ?? [])
      .filter(item => item.reason === 'source_unreadable')
      .map(item => item.source),
    [scanQuery.data?.skipped],
  )

  const resetFlow = (refresh: boolean) => {
    setLastApplied(null)
    setStage(1)
    setSelectedSources(new Set())
    setSelectedCategories({})
    setStrategy('skip')
    applyMutation.reset()
    completionMutation.reset()
    skipAllMutation.reset()
    setFailedExit(null)
    runFailed.current = false
    if (refresh) setScanGeneration(value => value + 1)
  }

  const applyPayload = useMemo<AgentImportApplyRequest>(() => ({
    sources: sources
      .filter(source => selectedSources.has(source.id))
      .map(source => ({
        id: source.id,
        categories: supportedCategories(source)
          .filter(category => selectedCategories[source.id]?.has(category.id))
          .map(category => category.id),
      }))
      .filter(source => source.categories.length > 0),
    conflict_strategy: strategy,
  }), [selectedCategories, selectedSources, sources, strategy])

  const applyMutation = useMutation({
    // Takes the strategy as an argument so a resolution click cannot race the
    // re-render: `setStrategy(...)` then `mutate()` in one handler would send
    // the payload memoized for the PREVIOUS strategy and silently repeat the
    // unresolved import.
    mutationFn: (override?: AgentImportConflictStrategy) =>
      api.onboardingImportApply(
        override ? { ...applyPayload, conflict_strategy: override } : applyPayload,
      ),
    onSuccess: (data) => {
      importedOnce.current = true
      const run = runFailed.current ? { ...data, came_over: undefined } : data
      setLastApplied(before => addRun(plainWords ? before : null, run))
      setStage(4)
    },
    onError: () => {
      runFailed.current = true
      setLastApplied(before => before && { ...before, came_over: undefined })
    },
  })
  const completionMutation = useMutation({
    mutationFn: (_exit: AgentImportExit) => api.onboardingImportState({ completed: true }),
    onSuccess: (_saved, exit) => {
      setOpen(false)
      onComplete(exit)
    },
    onError: () => setFailedExit('complete'),
  })
  const skipAllMutation = useMutation({
    mutationFn: () => api.onboardingImportState({ completed: true }),
    onSuccess: () => {
      setOpen(false)
      const exit = exitOf(false)
      if (onSkipAll) onSkipAll(exit)
      else onComplete(exit)
    },
    onError: () => setFailedExit('skipAll'),
  })

  useEffect(() => {
    if (
      !open
      || keepOpenWhenEmpty
      || !scanQuery.data
      || scanQuery.isError
      || sources.length > 0
      || unreadableSources.length > 0
      || completionMutation.isPending
      || completionMutation.isSuccess
      || completionMutation.isError
    ) return
    completionMutation.mutate(importExit(importedOnce.current, true))
  }, [
    completionMutation,
    keepOpenWhenEmpty,
    open,
    scanQuery.data,
    scanQuery.isError,
    sources.length,
    unreadableSources.length,
  ])

  useEffect(() => {
    if (initialOpen && !previousInitialOpenRef.current) {
      resetFlow(true)
      // A new opening starts with no import run; "Import another" keeps it.
      importedOnce.current = false
      setOpen(true)
    } else if (!initialOpen && previousInitialOpenRef.current) {
      setOpen(false)
    }
    previousInitialOpenRef.current = initialOpen
    // `initialOpen` is an opening signal. Replay is handled independently.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialOpen])

  useEffect(() => {
    if (
      !scanQuery.data
      || initializedScanGenerationRef.current === scanGeneration
    ) return
    const detected = eligibleSources(scanQuery.data.sources)
    setSelectedSources(new Set(detected.map(source => source.id)))
    setSelectedCategories(Object.fromEntries(
      detected.map(source => [
        source.id,
        new Set(supportedCategories(source).map(category => category.id)),
      ]),
    ))
    initializedScanGenerationRef.current = scanGeneration
  }, [scanGeneration, scanQuery.data])

  useEffect(() => {
    if (!open) return
    previousFocusRef.current = document.activeElement as HTMLElement | null
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = previousOverflow
      previousFocusRef.current?.focus()
    }
  }, [open])

  useEffect(() => {
    if (open) headingRef.current?.focus()
    // shellHost?.sectionSlot: in host mode the heading is portaled a pass after
    // open, so re-run once the section slot exists to move initial focus to it.
  }, [open, stage, scanQuery.isPending, scanQuery.isError, applyMutation.status, shellHost?.sectionSlot])

  const skip = () => {
    if (!completionMutation.isPending && !applyMutation.isPending && !skipAllMutation.isPending) {
      completionMutation.mutate(exitOf(false))
    }
  }
  const skipAll = () => {
    if (!completionMutation.isPending && !applyMutation.isPending && !skipAllMutation.isPending) {
      skipAllMutation.mutate()
    }
  }

  // Hidden with the local Crew, this chapter still hears keys on the page
  // (components/overlayRoot): Escape would skip first run unseen, and the Tab
  // trap would swallow Tab on the Crew in front.
  const crewHidden = useLocalCrewHidden()
  // Escape means SKIP ALL, not "skip import": one keystroke abandons the whole
  // of first run, exactly like the header control. It still cannot bypass the
  // mandatory Privacy chapter — that is the host's job, and both exits route
  // through it (see shell/boot/firstRun.tsx). It answers through the page-wide
  // Escape stack (#25202), so one press skips and does not also close a flyout
  // or menu left open under the chapter. An Escape that ends IME composition,
  // or a press from inside another dialog in front, is not a skip.
  useEscapeLayer(open, e => {
    if (e.isComposing || escapeFromAnotherDialog(e, dialogRef.current)) return 'yield'
    skipAll()
    return 'take'
  }, ESCAPE_PRIORITY.dialog)
  useEffect(() => {
    if (!open || crewHidden) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return
      const focusable = Array.from(dialogRef.current?.querySelectorAll<HTMLElement>(
        'button:not([disabled]), input:not([disabled]), [href], [tabindex]:not([tabindex="-1"])',
      ) ?? []).filter(element => element.getAttribute('aria-hidden') !== 'true')
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      const activeIndex = focusable.indexOf(document.activeElement as HTMLElement)
      const wrapsBackward = event.shiftKey && activeIndex <= 0
      const wrapsForward = !event.shiftKey && (activeIndex < 0 || activeIndex === focusable.length - 1)
      // A mid-dialog Tab is the browser's to move, so it is also not the
      // trap's to claim — claiming it would consume legitimate navigation
      // inside the post-composition latch window.
      if (!wrapsBackward && !wrapsForward) return
      // A Tab the IME owns must not cycle focus — the user is choosing a
      // candidate, not leaving the field. `claimKey` owns the whole decline;
      // it must run before the preventDefault() and focus move so the IME
      // keeps the key (see its contract in useImeGuard.ts).
      if (!imeLatch.claimKey(event)) return
      event.preventDefault()
      ;(wrapsBackward ? last : first).focus()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, crewHidden, dialogRef, imeLatch])

  if (!open) return null

  const toggleSource = (id: string) => {
    setSelectedSources(current => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }
  const toggleCategory = (sourceId: string, categoryId: string) => {
    setSelectedCategories(current => {
      const categories = new Set(current[sourceId] ?? [])
      if (categories.has(categoryId)) categories.delete(categoryId)
      else categories.add(categoryId)
      return { ...current, [sourceId]: categories }
    })
  }
  const selectedItemCount = applyPayload.sources.reduce(
    (total, selection) => total + selection.categories.reduce((sourceTotal, categoryId) => {
      const source = sources.find(candidate => candidate.id === selection.id)
      const category = source?.categories.find(candidate => candidate.id === categoryId)
      return sourceTotal + (category?.count ?? 0)
    }, 0),
    0,
  )
  const beginImport = () => {
    applyMutation.mutate(undefined)
  }
  const importAnother = () => resetFlow(true)
  // Both mutations PUT the identical completed-onboarding payload to the same
  // endpoint, so one failure message covers them and every existing render site
  // reports either. Without this a rejected write on the "Skip all" path (the
  // header control, or Escape) would leave the dialog open with no feedback at
  // all — the user presses Escape, nothing happens, and nothing says why.
  const completionError = completionMutation.error ?? skipAllMutation.error
  const completionMessage = completionError ? completionErrorMessage(completionError) : ''
  // The way out when the flag will not save. Without it the flow was a trap:
  // every exit, "Skip all" and Escape included, re-sent the same PUT, and a
  // failure no retry clears (an unparseable config.json, which also reads the
  // flag as false and reopens this flow on every load) left the whole dashboard
  // behind this dialog. Leaving is local to this page load; the server still
  // has the flag unset, so the flow is offered again once the write can land.
  const leaveWithoutSaving = () => {
    setOpen(false)
    if (failedExit === 'skipAll' && onSkipAll) onSkipAll()
    else onComplete()
  }

  // Every "Ask the agent" in this flow opens chat, so every one closes the dialog
  // (or the chat sits under its focus trap) and tells the host it is closed (or a
  // later "Import setup" opens nothing, because the host's signal never changed).
  const handOffToChat = () => {
    setOpen(false)
    onDismiss?.()
  }
  const isBusy = completionMutation.isPending || applyMutation.isPending || skipAllMutation.isPending
  // Disabled while ANY request is in flight, like every sibling control: leaving
  // mid-import would unmount the flow before its results (and any conflict to
  // resolve) are shown.
  const completionFooter = completionError && failedExit ? (
    <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
      <Btn type="button" disabled={isBusy} onClick={leaveWithoutSaving}>
        {i18nT('components.agentImportFlow.close_setup_for_now')}
      </Btn>
      <span className="text-xs text-muted">
        {i18nT('components.agentImportFlow.close_setup_for_now_hint')}
      </span>
    </div>
  ) : null
  const hasSelection = applyPayload.sources.length > 0

  // The lines under "Import complete". They speak of skills and instructions alone.
  const resultLines = () => {
    const came = lastApplied?.came_over
    const picked = (category: string) => applyPayload.sources.filter(s => s.categories.includes(category)).map(s => s.id)
    const asked = picked('instructions')
    if (!plainWords || !came || picked('skills').length + asked.length === 0) {
      // "Ready" would contradict the notice when the agent spec did not follow.
      return agentSpecNotRewritten(lastApplied) ? '' : i18nT('components.agentImportFlow.your_selected_setup_is_ready_in_kiro_crew')
    }
    if (came.skills + came.instructions.length === 0) return i18nT('components.agentImportFlow.nothing_new_came_over')
    const names = (ids: string[]) => fmtList(sources.filter(s => ids.includes(s.id)).map(s => s.name))
    const from = names(came.instructions)
    const notFrom = names(asked.filter(id => !came.instructions.includes(id)))
    return [
      came.skills > 0 ? i18nT('components.agentImportFlow.skills_came_over', { count: came.skills, n: fmtNumber(came.skills) }) : '',
      from && i18nT('components.agentImportFlow.instructions_came_over', { tools: from }),
      notFrom && i18nT('components.agentImportFlow.no_new_instructions', { tools: notFrom }),
    ].join('\n')
  }

  // Per-stage navigation buttons, rendered in the shared pinned footer bar
  // (right side). The footer's left side shows the stage indicator.
  const stepFooterNav = (() => {
    if (stage === 1) {
      return (
        <>
          <Btn type="button" className="h-9 rounded-lg px-4" disabled={isBusy} onClick={skip}>{i18nT('components.agentImportFlow.skip_import')}</Btn>
          <SendBtn
            type="button"
            disabled={selectedSources.size === 0}
            onClick={() => setStage(2)}
          >
            {i18nT('components.agentImportFlow.continue')}
          </SendBtn>
        </>
      )
    }
    if (stage === 2) {
      return (
        <>
          <Btn type="button" className="h-9 rounded-lg px-4" onClick={() => setStage(1)}>
            {i18nT('components.agentImportFlow.back')}
          </Btn>
          <SendBtn type="button" disabled={!hasSelection} onClick={() => setStage(3)}>
            {i18nT('components.agentImportFlow.continue')}
          </SendBtn>
        </>
      )
    }
    if (stage === 3) {
      return (
        <>
          <Btn type="button" className="h-9 rounded-lg px-4" disabled={applyMutation.isPending} onClick={() => setStage(2)}>
            {i18nT('components.agentImportFlow.back')}
          </Btn>
          <SendBtn type="button" disabled={applyMutation.isPending} onClick={beginImport}>
            {applyMutation.isPending ? <ImportingLabel /> : i18nT('components.agentImportFlow.import_selected')}
          </SendBtn>
        </>
      )
    }
    return (
      <>
        {/* Held while ANY request runs, a conflict resolution included: Import
            another resets the flow under a running import, and Continue would
            close it before that import's result or remaining conflict shows. */}
        <Btn type="button" className="h-9 rounded-lg px-4" disabled={isBusy} onClick={importAnother}>
          <RefreshCw className="lucide-inline" /> {i18nT('components.agentImportFlow.import_another')}
        </Btn>
        <SendBtn
          type="button"
          disabled={isBusy}
          onClick={() => completionMutation.mutate(exitOf(false))}
        >
          {completionMutation.isPending && <Loader2 className="lucide-inline animate-spin" />}
          {/* After a failed write this button re-sends the same write, so it says
              so; the way out without one is the notice's own button. */}
          {completionMutation.isError
            ? i18nT('components.agentImportFlow.try_again')
            : i18nT('components.agentImportFlow.continue')}
        </SendBtn>
      </>
    )
  })()

  // The stepper footer shows for the four real stages, but not for the
  // full-panel scanning / error / empty states or the mid-import spinner.
  const showStepFooter =
    !scanQuery.isPending
    && !scanQuery.isError
    && sources.length > 0

  // Stage title + description, rendered in the FIXED header region (not the
  // scroll body) so they stay put while the stage content scrolls. Returns null
  // for the results stage and the full-panel scanning / error / empty states,
  // which carry their own centered headings in the body.
  const stageHeader = (() => {
    if (!showStepFooter) return null
    const headings: Record<Stage, { title: string; description: string }> = {
      1: {
        title: i18nT('components.agentImportFlow.choose_sources'),
        description: i18nT('components.agentImportFlow.kiro_crew_found_agent_setup_on_this_gateway_host'),
      },
      2: {
        title: i18nT('components.agentImportFlow.select_items_to_import'),
        description: i18nT('components.agentImportFlow.import_all_your_supported_work_or_handpick_what'),
      },
      3: {
        title: i18nT('components.agentImportFlow.review_import'),
        description: i18nT('components.agentImportFlow.review_the_merge_before_kiro_crew_changes_local'),
      },
      4: {
        title: i18nT('components.agentImportFlow.import_complete'),
        // The preview's lines are in the body, which scrolls: several would push the counts out of a short window.
        description: plainWords ? '' : resultLines(),
      },
    }
    const { title, description } = headings[stage]
    return (
      <div className="mt-6">
        <h1 ref={headingRef} tabIndex={-1} className="text-2xl font-semibold text-text-strong outline-hidden">
          {title}
        </h1>
        {description && <p className="mt-2 text-sm leading-relaxed text-muted">{description}</p>}
      </div>
    )
  })()

  const stageContent = (() => {
    if (scanQuery.isPending) {
      return (
        <div className="flex min-h-[360px] flex-col items-center justify-center text-center">
          <Loader2 className="lucide-inline animate-spin text-accent" />
          <h1 ref={headingRef} tabIndex={-1} className="mt-4 text-2xl font-semibold text-text-strong outline-hidden">
            {i18nT('components.agentImportFlow.scanning_for_agent_setup')}
          </h1>
          <p className="mt-2 text-sm text-muted">{i18nT('components.agentImportFlow.checking_supported_tools_on_this_gateway_host')}</p>
        </div>
      )
    }
    if (scanQuery.isError) {
      return (
        <div className="flex min-h-[360px] flex-col items-center justify-center text-center">
          <AlertTriangle className="lucide-inline text-danger" />
          <h1 ref={headingRef} tabIndex={-1} className="mt-4 text-2xl font-semibold text-text-strong outline-hidden">
            {i18nT('components.agentImportFlow.we_could_not_scan_agent_setup')}
          </h1>
          {/* Scan-failed state: no selections exist yet, so the hand-off loses
              nothing. ONE notice, even when Skip all / Escape then fail to save:
              the save failure joins this notice as a second line with the way out,
              rather than a second red box and a second ask-agent link for what
              the reader sees as one stuck screen. The hand-off closes the modal,
              or the chat it opens would sit underneath it. */}
          <ErrorNotice
            askAgent
            onHandoff={handOffToChat}
            testId="agent-import-scan-error"
            className="mt-2 max-w-lg text-left"
            message={errorMessage(scanQuery.error, i18nT('components.agentImportFlow.the_gateway_returned_an_unexpected_error'))}
            report={reportForError(scanQuery.error)}
            footer={completionMessage ? (
              <div data-testid="agent-import-completion-error">
                <p className="mt-2">{withOriginLink(completionMessage)}</p>
                {completionFooter}
              </div>
            ) : null}
          />
          <SendBtn type="button" className="mt-5" onClick={() => scanQuery.refetch()}>
            <RefreshCw className="lucide-inline" /> {i18nT('components.agentImportFlow.try_again')}
          </SendBtn>
        </div>
      )
    }
    if (sources.length === 0 && unreadableSources.length > 0) {
      /* Detected but unreadable is NOT "nothing found" — saying so would deny
       * something the user has and offer no way forward. Name the source and
       * give them the retry, exactly as a scan-level error does.
       *
       * "Try again" alone would be a dead end: `source_unreadable` means a
       * PERSISTENT reader failure, so the retry predictably fails, and this state
       * suppresses auto-complete so the dialog re-offers on every first run. Skip
       * import is the escape that settles it without forfeiting the whole tour,
       * which is what the header's "Skip all" would cost. */
      return (
        <div className="flex min-h-[360px] flex-col items-center justify-center text-center">
          <AlertTriangle className="lucide-inline text-danger" />
          <h1 ref={headingRef} tabIndex={-1} className="mt-4 text-2xl font-semibold text-text-strong outline-hidden">
            {i18nT('components.agentImportFlow.found_setup_kirocrew_could_not_read')}
          </h1>
          {/* Persistent reader failure reported by the gateway — exactly what the
              agent can diagnose. No selections exist in this full-panel state. */}
          <ErrorNotice
            askAgent
            onHandoff={handOffToChat}
            testId="agent-import-unreadable-error"
            className="mt-2 max-w-lg text-left"
            message={i18nT('components.agentImportFlow.found_setup_but_could_not_read_it', {
              sources: fmtList(unreadableSources),
            })}
          />
          <div className="mt-5 flex items-center gap-3">
            {/* `isFetching`, NOT `isPending`: a refetch of already-cached data
              * leaves `isPending` false, so without this the primary action on a
              * PERSISTENT failure gave no spinner, no text change and no disabled
              * state — it read as a dead button on every click. */}
            <SendBtn
              type="button"
              disabled={scanQuery.isFetching}
              onClick={() => scanQuery.refetch()}
            >
              {scanQuery.isFetching
                ? <Loader2 className="lucide-inline animate-spin" />
                : <RefreshCw className="lucide-inline" />}
              {i18nT('components.agentImportFlow.try_again')}
            </SendBtn>
            <Btn type="button" disabled={isBusy} onClick={skip}>
              {isBusy && <Loader2 className="lucide-inline animate-spin" />}
              {i18nT('components.agentImportFlow.skip_import')}
            </Btn>
          </div>
          {/* Full-panel state: nothing selected yet, so the hand-off loses nothing. */}
          <ErrorNotice
            askAgent
            onHandoff={handOffToChat}
            testId="agent-import-completion-error"
            className="mt-4 max-w-lg text-left"
            message={completionMessage}
            footer={completionFooter}
          />
        </div>
      )
    }
    if (sources.length === 0) {
      return (
        <div className="flex min-h-[360px] flex-col items-center justify-center text-center">
          <FileSearch className="lucide-inline text-muted" />
          <h1 ref={headingRef} tabIndex={-1} className="mt-4 text-2xl font-semibold text-text-strong outline-hidden">
            {i18nT('components.agentImportFlow.no_supported_setup_found')}
          </h1>
          <p className="mt-2 max-w-lg text-sm leading-relaxed text-muted">
            {i18nT('components.agentImportFlow.kirocrew_did_not_find_supported_setup_to_import')}
          </p>
          <SendBtn
            type="button"
            className="mt-5"
            disabled={isBusy}
            onClick={skip}
          >
            {isBusy && <Loader2 className="lucide-inline animate-spin" />}
            {i18nT('components.agentImportFlow.skip_import')}
          </SendBtn>
          {/* Full-panel state: nothing selected yet, so the hand-off loses nothing. */}
          <ErrorNotice
            askAgent
            onHandoff={handOffToChat}
            testId="agent-import-completion-error"
            className="mt-4 max-w-lg text-left"
            message={completionMessage}
            footer={completionFooter}
          />
        </div>
      )
    }
    if (stage === 1) {
      return (
        <>
          {/* When SOME sources are readable the full-panel state above does not
            * fire, so an unreadable source would otherwise leave no trace at the
            * one screen where the user decides what to import — they would read
            * its absence as "unsupported". Name it here, next to the picker. */}
          {/* No hand-off: the stage-1 source/category selections (selectedSources,
              selectedCategories) are unsaved wizard state. */}
          {unreadableSources.length > 0 && (
            <ErrorNotice
              testId="agent-import-stage1-unreadable-error"
              className="mb-4"
              message={i18nT('components.agentImportFlow.some_setup_could_not_be_read', {
                sources: fmtList(unreadableSources),
              })}
            />
          )}
          <ErrorNotice
            testId="agent-import-completion-error"
            className="mb-4"
            message={completionMessage}
            footer={completionFooter}
          />
          <div className="space-y-3">
            {sources.map(source => {
              const count = supportedCategories(source).reduce((sum, category) => sum + category.count, 0)
              const inputId = `agent-import-source-${source.id}`
              return (
                <label
                  key={source.id}
                  htmlFor={inputId}
                    className={`flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors ${
                      selectedSources.has(source.id)
                        ? 'border-accent bg-accent-subtle shadow-sm'
                        : 'border-border bg-bg hover:border-accent/50'
                    }`}
                  >
                  <input
                    id={inputId}
                    type="checkbox"
                    aria-label={i18nT('components.agentImportFlow.source_item_count', { name: source.name, count })}
                    className="mt-1 h-4 w-4 accent-[var(--accent)]"
                    checked={selectedSources.has(source.id)}
                    onChange={() => toggleSource(source.id)}
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block font-semibold text-text-strong">{source.name}</span>
                    {source.detail && <span className="mt-1 block break-words text-[13px] text-muted">{source.detail}</span>}
                  </span>
                  <span className="shrink-0 text-[13px] font-medium text-muted">{i18nT('components.agentImportFlow.found_count', { count })}</span>
                </label>
              )
            })}
          </div>
        </>
      )
    }
    if (stage === 2) {
      return (
        <>
          {/* No hand-off: the category selections (selectedCategories) are unsaved
              wizard state. Rendered here too so a header "Skip all" failure on
              this stage is not silent. */}
          <ErrorNotice
            testId="agent-import-completion-error"
            className="mb-4"
            message={completionMessage}
            footer={completionFooter}
          />
          <div className="space-y-5">
            {sources.filter(source => selectedSources.has(source.id)).map(source => (
              <fieldset key={source.id} aria-label={i18nT('components.agentImportFlow.source_categories', { name: source.name })}>
                <legend className="mb-2 text-sm font-semibold text-text-strong">{source.name}</legend>
                <div className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-bg shadow-sm">
                  {supportedCategories(source).map(category => {
                    const CategoryIcon = CATEGORY_ICONS[category.id] ?? Settings2
                    return (
                      <label
                        key={category.id}
                        htmlFor={`agent-import-category-${source.id}-${category.id}`}
                        className="flex cursor-pointer items-start gap-3 p-4 transition-colors hover:bg-bg-hover"
                      >
                        <CategoryIcon className="lucide-inline mt-0.5 shrink-0 text-muted" />
                        <span className="min-w-0 flex-1">
                          <span className="block font-medium text-text">
                            {category.label} ({category.count})
                          </span>
                          {category.description && (
                            <span className="mt-1 block text-[13px] leading-relaxed text-muted">
                              {category.description}
                            </span>
                          )}
                        </span>
                        <input
                          id={`agent-import-category-${source.id}-${category.id}`}
                          type="checkbox"
                          aria-label={`${category.label}, ${category.count}`}
                          className="mt-1 h-4 w-4 shrink-0 accent-[var(--accent)]"
                          checked={selectedCategories[source.id]?.has(category.id) ?? false}
                          onChange={() => toggleCategory(source.id, category.id)}
                        />
                      </label>
                    )
                  })}
                </div>
              </fieldset>
            ))}
          </div>
          <p className="mt-5 text-center text-[13px] text-muted">
            {i18nT('components.agentImportFlow.your_existing_kirocrew_setup_will_not_be_affecte')}
          </p>
        </>
      )
    }
    if (stage === 3) {
      return (
        <>
          {/* No hand-off: the stage-3 review holds the selections and the conflict
              strategy, none of which is saved until the import applies. */}
          {applyMutation.isError && (
            <ErrorNotice
              testId="agent-import-apply-error"
              className="mb-4"
              message={errorMessage(applyMutation.error, i18nT('components.agentImportFlow.the_import_did_not_finish_please_try_again'))}
            />
          )}
          <ErrorNotice
            testId="agent-import-completion-error"
            className="mb-4"
            message={completionMessage}
            footer={completionFooter}
          />
          <section className="rounded-lg border border-ok/30 bg-ok-subtle p-4">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-text-strong">
              <ShieldCheck className="lucide-inline text-ok" /> {i18nT('components.agentImportFlow.merge_only')}
            </h2>
            <p className="mt-2 text-sm leading-relaxed text-muted">
              {i18nT('components.agentImportFlow.existing_kirocrew_setup_is_never_overwritten_mat')}
            </p>
          </section>
          <section className="mt-6">
            <h2 className="text-sm font-semibold text-text-strong">{i18nT('components.agentImportFlow.selected_setup')}</h2>
            <div className="mt-2 divide-y divide-border rounded-xl border border-border bg-bg">
              {applyPayload.sources.map(selection => {
                const source = sources.find(candidate => candidate.id === selection.id)
                return (
                  <div key={selection.id} className="flex items-start justify-between gap-4 p-4">
                    <div>
                      <p className="font-medium text-text">{source?.name ?? selection.id}</p>
                      <p className="mt-1 text-[13px] text-muted">
                        {selection.categories.map(categoryId =>
                          source?.categories.find(category => category.id === categoryId)?.label ?? categoryId,
                        ).join(', ')}
                      </p>
                    </div>
                    <span className="shrink-0 text-[13px] font-medium text-muted">
                      {i18nT('components.agentImportFlow.category_count', { count: selection.categories.length })}
                    </span>
                  </div>
                )
              })}
            </div>
            <p className="mt-2 text-[13px] text-muted">{i18nT('components.agentImportFlow.items_selected_count', { count: selectedItemCount })}</p>
          </section>
          <section className="mt-6">
            <h2 className="text-sm font-semibold text-text-strong">{i18nT('components.agentImportFlow.not_imported')}</h2>
            <p className="mt-2 text-[13px] leading-relaxed text-muted">
              {i18nT('components.agentImportFlow.credentials_remain_with_their_source_rules_hooks')}
            </p>
            {(scanQuery.data?.skipped?.length ?? 0) > 0 && (
              <div className="mt-3 divide-y divide-border rounded-xl border border-border bg-bg">
                {scanQuery.data?.skipped?.map((item, index) => (
                  <div key={`${item.source}-${item.category}-${index}`} className="flex items-start justify-between gap-4 p-3">
                    <div>
                      <p className="text-[13px] font-medium text-text">
                        {item.category ? `${item.source}: ${item.category}` : item.source}
                      </p>
                      {/* A caught failure is an error; any other skip is a note.
                          No hand-off: the source and category picks are unsaved wizard state. */}
                      {item.failed ? (
                        <div className="mt-1" data-reason={item.reason}>
                          <ErrorNotice
                            variant="inline"
                            testId="agent-import-skip-read-error"
                            message={skipReasonText(item.reason)}
                          />
                        </div>
                      ) : (
                        <p className="mt-1 text-[13px] text-muted" data-reason={item.reason}>
                          {skipReasonText(item.reason)}
                        </p>
                      )}
                    </div>
                    {item.count !== undefined && <span className="font-mono text-[13px] text-muted">{item.count}</span>}
                  </div>
                ))}
              </div>
            )}
          </section>
        </>
      )
    }

    const resolving = applyMutation.isPending ? applyMutation.variables : undefined
    const summary = lastApplied?.summary
    return (
      <>
        {plainWords && (
          <div data-testid="agent-import-result-lines" className="mb-4 space-y-2 text-sm leading-relaxed text-muted empty:hidden">
            {resultLines().split('\n').filter(Boolean).map(line => <p key={line}>{line}</p>)}
          </div>
        )}
        {/* No hand-off: it would unmount this modal, and with it the results of
            the import that landed (`lastApplied`) and the only place the
            remaining conflicts can be resolved (Keep both / Replace mine below).
            The title says the import itself is saved, under the
            "Import complete" heading. */}
        {applyMutation.isError && (
          <ErrorNotice
            testId="agent-import-resolve-error"
            title={i18nT('components.agentImportFlow.resolve_failed_title')}
            className="mb-4"
            message={errorMessage(applyMutation.error, i18nT('components.agentImportFlow.the_import_did_not_finish_please_try_again'))}
          />
        )}
        <dl className="grid grid-cols-1 divide-y divide-border rounded-xl border border-border bg-bg sm:grid-cols-3 sm:divide-x sm:divide-y-0 [&>div]:flex [&>div]:flex-col [&>div]:justify-end">
          <div className="p-4 text-center">
            <dt className="text-[13px] text-muted">{plainWords ? i18nT('components.agentImportFlow.came_over') : i18nT('components.agentImportFlow.imported')}</dt>
            <dd className="mt-1 text-2xl font-semibold text-text-strong">{summary?.imported ?? 0}</dd>
          </div>
          <div className="p-4 text-center">
            {/* "Already known" on purpose, also for a time zone or theme kept at another value:
                the setting is known, though not the incoming value. The label names why items
                were left alone, and this holds for every kind of item counted here. */}
            <dt className="text-[13px] text-muted">{plainWords ? i18nT('components.agentImportFlow.not_new') : i18nT('components.agentImportFlow.deduplicated')}</dt>
            <dd className="mt-1 text-2xl font-semibold text-text-strong">{summary?.deduplicated ?? 0}</dd>
          </div>
          <div className="p-4 text-center">
            <dt className="text-[13px] text-muted">{plainWords ? i18nT('components.agentImportFlow.not_brought_over') : i18nT('components.agentImportFlow.skipped')}</dt>
            <dd className="mt-1 text-2xl font-semibold text-text-strong">{summary?.skipped ?? 0}</dd>
          </div>
        </dl>
        {agentSpecNotRewritten(lastApplied) && <AgentSpecNotRewrittenNotice className="mt-4" />}
        {!!summary?.resolvable_conflicts && (
          <div
            className="mt-5 rounded-lg border border-warn/30 bg-warn/10 p-3 text-sm"
            role="status"
          >
            <p className="font-medium text-text-strong">
              {summary.resolvable_conflicts === 1
                ? i18nT('components.agentImportFlow.one_item_already_exists_with_different_content')
                : `${summary.resolvable_conflicts} ${i18nT(
                  'components.agentImportFlow.items_already_exist_with_different_content',
                )}`}
            </p>
            <p className="mt-1 text-[13px] text-muted">
              {i18nT('components.agentImportFlow.nothing_was_changed_import_the_new_copy_alongsid')}
            </p>
            {/* The pressed one spins while it runs: every button on this step
                waits for it, so the spinner is the only sign it is working. */}
            {/* The stock Btn is transparent, so on the warn tint it has no edge until hovered. */}
            <div className="mt-3 flex flex-wrap gap-2">
              <Btn
                type="button"
                className="border-border-strong bg-bg-elevated"
                disabled={isBusy}
                aria-busy={resolving === 'rename'}
                onClick={() => { setStrategy('rename'); applyMutation.mutate('rename') }}
              >
                {resolving === 'rename' && <Loader2 className="lucide-inline animate-spin" />}
                {i18nT('components.agentImportFlow.keep_both')}
              </Btn>
              <Btn
                type="button"
                className="border-border-strong bg-bg-elevated"
                disabled={isBusy}
                aria-busy={resolving === 'overwrite'}
                onClick={() => { setStrategy('overwrite'); applyMutation.mutate('overwrite') }}
              >
                {resolving === 'overwrite' && <Loader2 className="lucide-inline animate-spin" />}
                {i18nT('components.agentImportFlow.replace_mine')}
              </Btn>
            </div>
          </div>
        )}
        {/* Import already applied; only the completed flag failed to persist, so
            the hand-off loses nothing. */}
        <ErrorNotice
          askAgent
          onHandoff={handOffToChat}
          testId="agent-import-completion-error"
          className="mt-5"
          message={completionMessage}
          footer={completionFooter}
        />
      </>
    )
  })()

  return (
    <OnboardingChapterShell
      dialogRef={dialogRef}
      ariaLabel={i18nT('components.agentImportFlow.import_agent_setup')}
      panelHeadline={i18nT('components.agentImportFlow.bring_your_crew_with_you')}
      panelBody={i18nT('components.agentImportFlow.bring_your_supported_setup_sessions_memories_wor')}
      panelFootnote={i18nT('components.agentImportFlow.merge_only_setup_credentials_stay_where_they_are')}
      eyebrow={
        <>
          {showStepFooter
            ? i18nT('components.agentImportFlow.import_setup_stage', { stage: fmtNumber(stage), stages: fmtNumber(STAGES.length) })
            : i18nT('components.agentImportFlow.import_setup')}
        </>
      }
      onSkipAll={skipAll}
      skipDisabled={isBusy}
      header={stageHeader}
      footer={showStepFooter ? stepFooterNav : undefined}
    >
      {stageContent}
    </OnboardingChapterShell>
  )
}
