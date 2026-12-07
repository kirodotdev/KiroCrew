import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { Package, X, CheckCircle } from 'lucide-react'
import { useDialogFocusTrap } from '../../hooks/useDialogFocusTrap'
import { useAppSelector } from '../../store'
import { api } from '../../api/client'
import { updateAffordance } from '../../utils/updateAffordance'
import { baseRelease, compareVersions, isNewSection, notesPredateRunningRelease } from '../../utils/releaseVersion'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import Clickable from '../../components/Clickable'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import ErrorNotice from '../../components/ErrorNotice'
import { RELEASE_DIALOG_FRAME, ReleaseNotesBox } from '../../components/ReleaseNotesDialog'
import { reportForError, type ErrorReport } from '../../utils/errorReport'
import { InAppUpdateFlow, InstalledRestartStep, useInstalledAndWaiting } from '../../pages/settings/AboutPanelUpdateFlow'
import WhatsNewAutoUpdateToggle from '../../components/WhatsNewAutoUpdateToggle'
import { i18nT } from '../../i18n/t'

/**
 * The gateway self-update flow the shell hosts: the post-update changelog (which
 * sections this launch owes, and whether it has decided yet), Update Now and its
 * failure, and the overlay's open state while an update runs.
 */
export function useUpdateFlow() {
  const updateProgress = useAppSelector(s => s.dashboard.updateProgress)
  // Can the GATEWAY replace its own code? False on a wheel install and on a
  // desktop bundle, where `POST /api/update` answers 400/409.
  const canApplyUpdate = useAppSelector(s => s.dashboard.status?.update_can_apply)
  const canArmUpdate = useAppSelector(s => s.dashboard.status?.update_can_arm)
  const updateCommand = useAppSelector(s => s.dashboard.status?.update_command) || ''
  const updateTargetVersion = useAppSelector(
    s => s.dashboard.status?.update_latest_version_display
      || s.dashboard.status?.update_latest_version
      || '',
  )
  // The raw build, for matching the status frame's installed or armed version.
  const updateTargetRawVersion = useAppSelector(s => s.dashboard.status?.update_latest_version) || ''
  // Availability and capability are separate facts; `updateAffordance` is the one
  // place that combines them, so the modal and the nav badge cannot disagree.
  const affordance = updateAffordance({
    updateAvailable: useAppSelector(s => s.dashboard.status?.update_available),
    canApply: canApplyUpdate,
    canArm: canArmUpdate,
    command: updateCommand,
  })
  const version = useAppSelector(s => s.dashboard.status?.version) || '—'
  const [updating, setUpdating] = useState(false)
  const [showUpdateModal, setShowUpdateModal] = useState(false)
  const [changes, setChanges] = useState('')
  // Set to the newest shown section's version when the modal is showing an
  // EARLIER release's notes because this build's release has none in the file
  // yet; '' otherwise. Drives the notice above the notes.
  const [staleNotesFrom, setStaleNotesFrom] = useState('')
  const [showChangelog, setShowChangelog] = useState(false)
  // The effect below has decided whether this launch owes the changelog: set on
  // every branch, a failed fetch included. Launch surfaces that must wait for
  // What's new (the app release-notes dialog) hold on it and on `showChangelog`.
  const [changelogSettled, setChangelogSettled] = useState(false)
  const [fullChangelog, setFullChangelog] = useState('')
  const [showFull, setShowFull] = useState(false)
  const [updateError, setUpdateError] = useState('')
  // Close update modal when progress clears (simulation complete or cancelled)
  useEffect(() => {
    if ((!updateProgress || updateProgress.step === 'done') && (updating || showUpdateModal)) {
      setUpdating(false)
      setShowUpdateModal(false)
    }
  }, [updateProgress]) // eslint-disable-line react-hooks/exhaustive-deps

  // Show changelog on first load after version change (auto-update)
  useEffect(() => {
    if (!version || version === '—') return
    const lastSeen = safeGetItem('mc-last-version')
    if (lastSeen === version) { setChangelogSettled(true); return }
    // First visit — no baseline to diff, just record current version
    if (!lastSeen) { safeSetItem('mc-last-version', version); setChangelogSettled(true); return }
    // Version changed — show the sections in `lastSeen < v <= version`, and
    // nothing else. Both bounds are load-bearing, and the missing UPPER one is
    // the reported bug: `main` is bumped a minor ahead of the released line and a
    // release's notes are written when it ships, so the newest section in the
    // file is routinely OLDER than the running build. A 0.6.0 build was opening a
    // modal headed `[0.4.0]` — the last released line — offering to update to it.
    //
    // The lower bound is a version COMPARISON rather than the old equality test
    // against the last-seen heading. Every build between two releases has no
    // section of its own, so equality matched nothing and the slice ran to
    // end-of-file, which is how the stale section got in.
    api.changelog().then(d => {
      if (!d.content) return
      const filtered: string[] = []
      let include = false
      let newest = ''
      // Does the file carry a section for the release this build is (a
      // prerelease of)? Only then is "not published yet" a false claim.
      let hasOwnRelease = false
      const runningRelease = baseRelease(version)
      for (const line of d.content.split('\n')) {
        // ANY level-2 heading ends the preceding section, matching the renderer
        // (`changelog.py:_H2_RE`). Keying only on `## [` left an unversioned
        // heading and its body inside whichever section came before it.
        if (/^##\s+\S/.test(line)) {
          const v = line.match(/^##\s+\[([^\]]+)\]/)?.[1]
          include = !!v && isNewSection(v, lastSeen, version)
          if (include && v && (!newest || (compareVersions(v, newest) ?? 0) > 0)) newest = v
          if (v && runningRelease && compareVersions(baseRelease(v) ?? '', runningRelease) === 0) hasOwnRelease = true
        }
        if (include) filtered.push(line)
      }
      const text = filtered.join('\n').trim()
      // No qualifying section means this build's release has no notes yet, which
      // is the normal state on a dev build. Say nothing: the modal exists to
      // deliver notes, and one carrying someone else's is worse than none.
      if (text) {
        setChanges(text)
        setStaleNotesFrom(!hasOwnRelease && notesPredateRunningRelease(newest, version) ? newest : '')
        setShowChangelog(true)
      }
    }).then(() => {
      // Stamp the version ONLY on a response we actually read. The old `finally`
      // stamped it either way, so a single failed fetch retired that version's
      // release notes for good -- there is no second chance once the baseline says
      // the user has seen them.
      safeSetItem('mc-last-version', version)
    }).catch(() => {
      // A failure is not an answer. The notes may still be waiting, so leave the
      // baseline alone for the next launch to retry.
    }).finally(() => {
      // Decided either way, the dialog open or not: `showChangelog` holds what waits on it.
      setChangelogSettled(true)
    })
  }, [version])  
  const handleUpdate = useCallback(async () => {
    setShowChangelog(false)
    setUpdateError('')
    setUpdating(true)
    try {
      // Arms the update for the next start: nothing installs or restarts now.
      await api.applyUpdate()
      setUpdating(false)
    } catch (err: unknown) {
      setUpdating(false)
      let msg = i18nT('app.update_failed_2')
      const errMessage = err instanceof Error ? err.message : ''
      try {
        const parsed = JSON.parse(errMessage || '')
        if (parsed.error) msg = parsed.error
      } catch { if (errMessage) msg = errMessage }
      setUpdateError(msg)
    }
  }, [])
  return {
    updating, setUpdating, showUpdateModal, setShowUpdateModal, changes, staleNotesFrom, showChangelog, setShowChangelog,
    changelogSettled,
    fullChangelog,
    setFullChangelog, showFull, setShowFull, updateError, setUpdateError, handleUpdate, version, affordance,
    updateCommand, updateTargetVersion, updateTargetRawVersion,
  }
}

/**
 * Keep keystrokes inside an update dialog away from the page's global
 * shortcuts (the command palette, session jumps), as `Modal` does: one of those
 * would open a second overlay that this dialog's capture-phase trap then fights
 * for focus. Escape is left to travel; the trap owns it in the capture phase.
 */
function isolateKeys(e: KeyboardEvent) {
  if (e.key !== 'Escape') e.stopPropagation()
}

/** The changelog dialog a version change opens, with the update offer beneath the notes. */
export function ChangelogModal({ flow, updateAvailable }: { flow: ReturnType<typeof useUpdateFlow>; updateAvailable: boolean }) {
  if (!(flow.showChangelog && !flow.updating)) return null
  return <ChangelogDialog flow={flow} updateAvailable={updateAvailable} />
}

/** The open changelog dialog. Mounted only while open, so the focus trap's
 *  focus-in and focus-restore run on the dialog's own open and close. */
function ChangelogDialog({ flow, updateAvailable }: { flow: ReturnType<typeof useUpdateFlow>; updateAvailable: boolean }) {
  const {
    changes, staleNotesFrom, setShowChangelog,
    fullChangelog, setFullChangelog, showFull, setShowFull, handleUpdate, version, affordance, updateCommand,
    updateTargetVersion,
    updateTargetRawVersion,
  } = flow
  const close = useCallback(() => { setShowChangelog(false); setShowFull(false) }, [setShowChangelog, setShowFull])
  const waiting = useInstalledAndWaiting(updateTargetRawVersion || updateTargetVersion)
  // Escape closes like the X button; Tab stays inside; focus returns on close.
  const dialogRef = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(dialogRef, close)
  // One full-changelog fetch at a time: a second click while it is in flight
  // starts none, so no later answer can reopen what the user hid. An answer
  // that lands after the dialog closed is dropped too.
  const fetchingFull = useRef(false)
  const mounted = useRef(true)
  const [fullError, setFullError] = useState<{ message: string; report?: ErrorReport } | null>(null)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const toggleFull = async () => {
    if (showFull) { setShowFull(false); return }
    if (fullChangelog) { setShowFull(true); return }
    if (fetchingFull.current) return
    fetchingFull.current = true
    setFullError(null)
    try {
      const d = await api.changelog()
      if (!mounted.current) return
      setFullChangelog(d.content || '')
      setShowFull(true)
    } catch (e) {
      // The toggle itself is the retry. The report carries the request's
      // details to the agent hand-off.
      if (mounted.current) setFullError({ message: i18nT('app.couldn_t_load_full_changelog'), report: reportForError(e) })
    } finally {
      fetchingFull.current = false
    }
  }
  return (
    <Clickable className="fixed inset-0 z-[100] flex items-center justify-center bg-bg/60 backdrop-blur-xs animate-rise p-safe" onClick={e => { if (e && e.target === e.currentTarget) close() }}>
      {/* Sized for a real release, not a patch note: a minor's section runs
          to hundreds of lines, and the old max-w-md / max-h-56 box showed a
          dozen of them. The dialog is bounded by the viewport and laid out as
          a column so only the notes (and the full changelog, when opened)
          scroll while the header and the update affordance stay on screen.
          One width for both states, so "view full changelog" does not make
          the dialog jump; opening it pins the notes to a shorter box and
          gives the full changelog the rest of the dialog's height. */}
      {/* The scrim is a `role="button"`, whose pointer cursor every child
          inherits. `cursor-auto` gives the card the arrow and its notes the
          text cursor; its own buttons keep the pointer. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- the handler only stops keystrokes reaching page shortcuts; it performs no action, so there is nothing for a keyboard user to reach */}
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label={i18nT('app.changelog')} data-testid="changelog-modal" onKeyDown={isolateKeys} className={`${RELEASE_DIALOG_FRAME} p-6 overflow-y-auto cursor-auto`}>
        <div className="flex justify-between items-center mb-4 shrink-0">
          <div className="text-sm font-bold text-text-strong"><Package className="lucide-inline" /> {i18nT('app.v')}{version}</div>
          <button aria-label={i18nT('app.close')} className="text-muted text-[13px] cursor-pointer hover:text-text" onClick={close}><X className="lucide-inline" /></button>
        </div>
        {/* The notes are this modal's PAYLOAD, not a garnish on an update
            offer, so they are no longer gated on `updateAvailable`. The
            modal opens on a version CHANGE — the reader already has the
            build — and the common case right after an update is that no
            further update is pending, which is exactly when the old gate
            replaced the notes with "You're on the latest version" and
            delivered nothing. Availability is a separate fact and now has
            its own row below. */}
        <div className="text-[13px] font-medium text-muted uppercase tracking-wider mb-2 shrink-0">{i18nT('app.what_s_new')}</div>
        {/* Notes are written when a STABLE release ships, so a prerelease or
            dev build (main runs a minor ahead) has no section of its own and
            is shown the previous release's notes under its own version in
            the header. Say so, rather than let those read as this build's. */}
        {staleNotesFrom && (
          <div role="note" data-testid="changelog-stale-notice" className="text-[13px] text-muted mb-2 shrink-0">
            {i18nT('app.release_notes_not_published_yet', { release: baseRelease(version), shown: staleNotesFrom })}
          </div>
        )}
        {/* The bottom fade marks that the notes continue past the box edge
            instead of leaving a line sliced mid-height; the padding lets the
            last line scroll clear of the fade. The fade sits on an inner
            scroller so the box's own border stays intact. */}
        <ReleaseNotesBox testId="changelog-notes" className={`mb-4 transition-[max-height] duration-300 motion-reduce:transition-none ${showFull ? 'max-h-[30vh] shrink-0' : 'max-h-[60vh]'}`}>
          <div className="text-[13px] text-text leading-relaxed"><MarkdownRenderer content={changes} /></div>
        </ReleaseNotesBox>
        <div className="shrink-0">
        {updateAvailable ? (
          affordance === 'apply' ? (
            <button className="w-full py-2 rounded-lg text-[13px] font-medium cursor-pointer bg-accent text-accent-fg border-none hover:opacity-90 transition-opacity" onClick={handleUpdate}>
              {i18nT('app.update_when_i_restart')}
            </button>
          ) : affordance === 'arm' && waiting ? (
            // Installed, or armed for the next start: only a restart is left.
            <InstalledRestartStep version={updateTargetVersion} onHandoff={() => setShowChangelog(false)} />
          ) : affordance === 'arm' ? (
            <InAppUpdateFlow
              version={updateTargetVersion}
              rawVersion={updateTargetRawVersion}
              onHandoff={() => setShowChangelog(false)}
            />
          ) : affordance === 'command' ? (
            // A non-managed source install cannot use host-local approval.
            // Its installer remains a manual recovery command.
            <div className="p-2.5 bg-bg rounded-lg border border-border font-mono text-[12px] text-text break-all"
              data-testid="modal-update-command">
              {updateCommand}
            </div>
          ) : null
        ) : (
          <div className="text-sm text-muted py-4 text-center"><CheckCircle className="lucide-inline" /> {i18nT('app.you_re_on_the_latest_version')}</div>
        )}
        </div>
        <div className="shrink-0">
          <WhatsNewAutoUpdateToggle onHandoff={() => setShowChangelog(false)} />
        </div>
        {/* The full changelog takes the dialog's remaining height, with a
            floor: on a short viewport the fixed rows above can consume all
            of it, and the dialog then scrolls rather than collapsing this
            box to zero height. */}
        <div className={`mt-3 pt-3 border-t border-border flex flex-col flex-1 ${showFull ? 'min-h-[10rem]' : 'min-h-0'}`}>
          <button className="self-start shrink-0 text-[13px] text-muted cursor-pointer hover:text-text transition-colors bg-transparent border-none p-0 font-body" onClick={toggleFull}>{showFull ? i18nT('app.hide_full_changelog') : i18nT('app.view_full_changelog')}</button>
          {fullError && (
            <ErrorNotice variant="inline" className="mt-2" message={fullError.message} report={fullError.report} askAgent onHandoff={close} testId="changelog-full-error" />
          )}
          {showFull && fullChangelog && (
            <ReleaseNotesBox testId="changelog-full" className="mt-2 flex-1">
              <div className="text-[13px] text-text leading-relaxed"><MarkdownRenderer content={fullChangelog} /></div>
            </ReleaseNotesBox>
          )}
        </div>
      </div>
    </Clickable>
  )
}

/**
 * The overlay and dialog root of the update-failed dialog App.tsx draws. App
 * mounts it only while there is an error, so the focus trap's focus-in and
 * focus-restore run on the dialog's own open and close.
 */
export function UpdateErrorDialogFrame({ setError, children }: { setError: (msg: string) => void; children: ReactNode }) {
  const dismiss = useCallback(() => setError(''), [setError])
  // Escape dismisses like the Dismiss button; Tab stays inside; focus returns on close.
  const dialogRef = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(dialogRef, dismiss)
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- the handler only stops keystrokes reaching page shortcuts; it performs no action, so there is nothing for a keyboard user to reach
    <div ref={dialogRef} className="fixed inset-0 z-[100] flex items-center justify-center bg-bg/80 backdrop-blur-xs animate-rise p-safe" role="dialog" aria-modal="true" aria-label={i18nT('app.update_error')} onKeyDown={isolateKeys}>
      {children}
    </div>
  )
}
