import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Download, Loader2, X } from 'lucide-react'

import { i18nT } from '../i18n/t'
import { updateInfoQuery } from '../api/updateInfoQuery'
import { useAppSelector } from '../store'
import { foldStableStamp } from '../utils/displayVersion'
import { compareVersions } from '../utils/releaseVersion'
import type { UpdateState } from '../hooks/useUpdateSubscription'
import { editionOwnsUpdatePrompts, gatewayStopCommand } from '../hooks/useUpdateSubscription'
import { useInstallDispatch } from '../hooks/useInstallDispatch'
import { useUpdateReminders } from '../hooks/useUpdateReminders'
import { useDialogFocusTrap } from '../hooks/useDialogFocusTrap'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from './chat-input/escapeOwners'
import { CopyCommand } from './agentHarness/CopyCommand'
import ErrorNotice from './ErrorNotice'
import MarkdownRenderer from './MarkdownRenderer'

// Escape stays on this modal's own Escape-stack layer (below), so the trap is
// wired with Escape off and a stable no-op in its place.
const NO_ESCAPE = () => {}

/**
 * Keep keystrokes inside the dialog away from the page's global shortcuts, as
 * `Modal` does: one of those would open a second overlay whose own trap then
 * fights this one for focus. Escape is left to the Escape stack.
 */
function isolateKeys(e: ReactKeyboardEvent) {
  if (e.key !== 'Escape') e.stopPropagation()
}

/**
 * The "update ready" dialog node. Mounted only while the dialog is open, so the
 * focus trap's focus-in and focus-restore run on the dialog's own open and close.
 */
function UpdateReadyDialog({ label, dialogRef, children }: { label: string; dialogRef: RefObject<HTMLDivElement>; children: ReactNode }) {
  // Tab stays inside and focus returns on close.
  useDialogFocusTrap(dialogRef, NO_ESCAPE, { handleEscape: false })
  // Focus lands on the dialog node rather than its first control: the dialog
  // can open by itself mid-typing, and a Space or Enter meant for the composer
  // must not press its dismiss button. Declared after the trap, so it runs
  // after the trap's focus-in and the trap still holds the element to restore.
  useEffect(() => {
    dialogRef.current?.focus({ preventScroll: true })
  }, [dialogRef])
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- the handler only stops keystrokes reaching page shortcuts; it performs no action, so there is nothing for a keyboard user to reach
    <div
      ref={dialogRef}
      tabIndex={-1}
      className="bg-card border border-border rounded-xl shadow-xl w-[460px] max-w-[90vw] flex flex-col overflow-hidden outline-hidden"
      role="dialog"
      aria-modal="true"
      aria-label={label}
      onKeyDown={isolateKeys}
    >
      {children}
    </div>
  )
}
/**
 * In-app "update ready" modal for the packaged desktop app.
 *
 * Consumes the shared ['update-state'] query cache populated by the
 * useUpdateSubscription hook (mounted once in shell/appShell.tsx). When an update has
 * finished downloading we surface this modal so the user can choose when it
 * installs. "Install when I quit" only ARMS the update: nothing stops or
 * restarts while the app runs, and the install happens on the user's own quit,
 * after the bundled gateway has stopped. Once armed (the main process re-emits
 * 'downloaded' with `armed: true`) the dialog says so and offers "Restart now",
 * a plain quit and relaunch whose quit applies the armed update.
 *
 * Replayed states (payload.replayed — seeded from getInfo() after a renderer
 * reload) never open the modal: the user already saw and possibly dismissed
 * this prompt before the reload, and a staged build re-offers itself through
 * the About card and nav dot. Only a LIVE 'downloaded' event interrupts.
 *
 * Below the minimum version the dialog is `locked` (see there) until the
 * build is set to install on quit: it cannot be closed, and a replayed state
 * opens it too.
 *
 * No-ops entirely in the browser (query cache never gets populated without
 * the Electron preload), so it's safe to mount unconditionally in App.
 */

/**
 * `held`: another update dialog (What's new) is on screen, whose app switch
 * can itself start a download. The prompt waits for it to close.
 */
export default function UpdateModal({ held = false }: { held?: boolean } = {}) {
  const { data: update } = useQuery<UpdateState | null>({
    queryKey: ['update-state'],
    queryFn: () => null,
    enabled: false, // populated by useUpdateSubscription (shell/appShell.tsx)
    staleTime: Infinity,
  })

  // Which surface the user closed: the "update ready" dialog or the install
  // takeover. One value names it, so closing the dialog never hides a later
  // install started from Settings > About.
  const [dismissed, setDismissed] = useState<'ready' | 'takeover' | null>(null)
  // Re-open on each fresh "downloaded" event (version change resets dismiss).
  // Replayed payloads are excluded from both the reset and the open: a reload
  // must not undo the user's dismissal of this same staged version.
  const [lastVersion, setLastVersion] = useState<string | undefined>(undefined)
  if (update?.state === 'downloaded' && !update.replayed && update.version !== lastVersion) {
    setLastVersion(update.version)
    setDismissed(null)
  }
  // A new install attempt shows its takeover again, even after the user left
  // an earlier failure with Back to dashboard.
  if (update?.state === 'installing' && dismissed === 'takeover') setDismissed(null)

  // Install-and-restart, with its one-way latch and the reset for a refused or
  // aborted handoff (see useInstallDispatch).
  const {
    installMutation, dispatched: installing, dispatchInstall,
    armed, canArmOnQuit, canRestartNow, restartNow, restartNowPending, restartNowFailed,
  } = useInstallDispatch(update)

  // Mandatory update: the gateway says this install is below the minimum
  // version, and the downloaded build reaches it. The dialog is then locked
  // (no close control; neither an earlier Later nor a reload keeps it shut)
  // only until the person sets the build to install on quit, and only while
  // that button can be pressed. Once set, it can be closed.
  // Nothing restarts until the person presses the restart button.
  const gwRequired = useAppSelector(s => s.dashboard.status?.update_required === true)
  const gwMinVersion = useAppSelector(s => s.dashboard.status?.update_min_version) || ''
  const downloaded = update?.state === 'downloaded'
  // The followed channel: a promoted stable build keeps its candidate's stamp
  // and is folded before the comparison, as the update-found prompt does. A
  // read that fails leaves the stamp unfolded, so the dialog stays the ordinary
  // one: like every other floor check, it fails toward the closable dialog.
  const { data: info } = useQuery({ ...updateInfoQuery, enabled: downloaded && gwRequired })
  // An unorderable version or floor never locks the dialog.
  const required = downloaded && gwRequired && !!update.version
    && (compareVersions(foldStableStamp(update.version, info?.channel), gwMinVersion) ?? -1) >= 0
  const locked = required && !installMutation.isError && !armed && canArmOnQuit
  // A dialog the lock opened stays until the person closes it: an arm that
  // succeeds or fails drops the lock, and what it says must still show.
  const [lockOpened, setLockOpened] = useState(false)
  if (locked && !lockOpened) {
    setLockOpened(true)
    setDismissed(null)
  }
  if (!locked && lockOpened && dismissed !== null) setLockOpened(false)

  // An edition whose own update widget owns the prompts (editionOwnsUpdatePrompts)
  // gets no ready dialog: on its lane `downloaded` also answers an arm the widget
  // made, and the widget already says when that update installs.
  // "Remind me about updates" turned off (Settings > About) keeps the ready
  // dialog shut: the staged build waits in Settings > About. A locked dialog
  // (a required update) opens either way, and so does one the lock opened.
  const remindersOn = useUpdateReminders({ enabled: downloaded }).on
  const open = downloaded && !held && !editionOwnsUpdatePrompts(update)
    && (locked || ((lockOpened || (remindersOn && !update.replayed)) && dismissed === null))

  // Escape dismisses the modal (unless an install is in flight), matching the
  // backdrop-click affordance and keeping the overlay keyboard-accessible. It
  // answers through the page-wide Escape stack (#25202), so one press closes
  // the dialog and leaves a flyout or menu open underneath. During an install
  // the press passes to the layer below, as it reached the page before. A
  // press from inside another dialog in front (the command bar) is that
  // dialog's.
  const readyRef = useRef<HTMLDivElement>(null)
  useEscapeLayer(open && !locked, e => {
    if (e.isComposing || escapeFromAnotherDialog(e, readyRef.current)) return 'yield'
    if (installing) return 'pass'
    setDismissed('ready')
    return 'take'
  }, ESCAPE_PRIORITY.dialog)

  // A live 'installing' push takes over the whole screen: the gateway is
  // being stopped ON PURPOSE, so every surface underneath is about to look
  // dead (offline pill, failed requests) — hiding them is the point. There is
  // deliberately no dismiss affordance and no Escape handling: the app
  // relaunches itself on success.
  //
  // A FAILED install must not simply unmount this surface: the user is
  // staring at a full-screen "Installing update…" and nothing else, so a
  // silent vanish leaves them unable to tell failed from succeeded (the
  // detailed failure card lives in Settings > About, which nothing points
  // them at). Render the failure in place instead, on the same surface, with
  // a dismiss affordance — the gateway is being restored by the main process
  // (onInstallFailed), so dismissing returns to a working dashboard.
  const installFailed = update?.state === 'error' && update.phase === 'install'
  // A refusal because the gateway kept running names the command that stops
  // it: without that step every retry is refused the same way.
  const refusedStopCommand = installFailed ? gatewayStopCommand(update) : null
  const refusalNotice = refusedStopCommand ? (
    <div className="w-full max-w-sm px-6 flex flex-col gap-1">
      {/* The hand-off navigates to chat UNDER this z-[100] overlay, so it
          also dismisses the overlay -- the same clear as Back to dashboard. */}
      <ErrorNotice
        variant="inline"
        askAgent
        onHandoff={() => setDismissed('takeover')}
        message={i18nT('pages.settings.aboutPanel.update_error_gateway_still_running')}
        testId="update-modal-gateway-refusal"
      />
      <CopyCommand><code data-testid="update-modal-gateway-stop-command">{refusedStopCommand}</code></CopyCommand>
    </div>
  ) : null
  const showsWindowsInstaller = update?.installHandoff === 'windows-installer'
  const takeover = update?.state === 'installing' || (installFailed && dismissed !== 'takeover')
  // The takeover takes focus when it appears. The "update ready" dialog it
  // replaces gives focus back to its opener as it unmounts, and that opener now
  // sits hidden under this screen. This effect runs after that restore.
  const takeoverRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (takeover) takeoverRef.current?.focus({ preventScroll: true })
  }, [takeover])
  if (takeover) {
    return (
      <div
        ref={takeoverRef}
        tabIndex={-1}
        className="fixed inset-0 z-[100] bg-bg/95 backdrop-blur-md flex flex-col items-center justify-center gap-3 animate-rise outline-hidden p-safe"
        role="alert"
        aria-busy={!installFailed}
        aria-label={i18nT(installFailed
          ? 'components.updateModal.install_failed'
          : 'components.updateModal.installing_update')}
      >
        {installFailed ? (
          <>
            <span className="text-3xl text-danger"><AlertTriangle className="lucide-inline" /></span>
            <div className="text-lg font-bold text-text-strong">{i18nT('components.updateModal.install_failed')}</div>
            {refusalNotice ?? (
              <div className="w-full max-w-sm px-6">
                <ErrorNotice
                  variant="inline"
                  askAgent
                  onHandoff={() => setDismissed('takeover')}
                  message={i18nT('components.updateModal.install_failed_body')}
                  testId="update-modal-install-failed"
                />
              </div>
            )}
            <button
              type="button"
              className="mt-1 px-3 py-1.5 text-sm rounded-md bg-accent text-accent-fg hover:opacity-90 cursor-pointer"
              onClick={() => setDismissed('takeover')}
            >
              {i18nT('components.updateModal.back_to_dashboard')}
            </button>
          </>
        ) : (
          <>
            <span className="text-3xl text-accent"><Loader2 className="lucide-inline animate-spin" /></span>
            <div className="text-lg font-bold text-text-strong">{i18nT('components.updateModal.installing_update')}</div>
            <p className="text-sm text-muted max-w-sm text-center px-6">
              {i18nT('components.updateModal.installing_update_body')}
              {showsWindowsInstaller && ` ${i18nT('components.updateModal.windows_installer_handoff')}`}
            </p>
          </>
        )}
      </div>
    )
  }

  if (!open) return null

  const version = update!.version || ''
  const notes = (update!.notes || '').trim()
  const dismiss = () => { if (!installing && !locked) setDismissed('ready') }
  // The header is the dialog's status claim, so it follows a rejected request:
  // "Update ready" above a failure notice would leave both standing. Each key
  // stays a literal argument so the i18n key gate can resolve it.
  const header = installMutation.isError
    ? i18nT('components.updateModal.install_failed')
    : required
      ? i18nT('components.updateFoundModal.update_required')
      : i18nT('components.updateModal.update_ready')

  return (
    // The dismissible "update ready" dialog is ordinary chrome, not the
    // full-screen takeover above: it renders inside the App shell's
    // `relative z-[1]` root (NOT portaled to the body-level overlay root like Modal), so it
    // sits at z-[65] — above every chat-page layer it must cover (sessions
    // flyout z-[59], its drawer morph z-[60], the focus-peek rail toggle
    // z-[61], the focus-mode rail inline z 62 and its drag strips z 63) and
    // below the shell's z-[70] toast/menu band and its own z-[100] installing
    // takeover. Modal.tsx's z-[100] is NOT the reference here: Modal portals to
    // the body-level overlay root, a separate stacking context, while a z-[100] in THIS
    // context would tie the DOM-earlier takeover and win on document order,
    // painting a dismissible dialog over the surface meant to hide everything.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- the scrim is a button unless the dialog is locked; a locked one dismisses nothing, so it is presentation, as in UpdateFoundModal
    <div
      className="fixed inset-0 z-[65] bg-bg/80 backdrop-blur-xs flex items-center justify-center animate-rise p-safe"
      role={locked ? 'presentation' : 'button'}
      tabIndex={-1}
      aria-label={locked ? undefined : i18nT('components.updateModal.dismiss_update_dialog')}
      // Only dismiss when the click lands on the backdrop itself, not when it
      // bubbles up from the dialog — avoids needing a stopPropagation handler
      // (and its a11y warning) on the non-interactive dialog element.
      onClick={e => { if (e.target === e.currentTarget) dismiss() }}
      onKeyDown={e => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); dismiss() } }}
    >
      <UpdateReadyDialog label={header} dialogRef={readyRef}>
        <div className="flex items-center justify-between px-4 py-2.5 border-b border-border bg-bg-elevated">
          <div className="flex items-center gap-2">
            <Download className="lucide-inline text-accent" size={16} />
            <span className="text-sm font-semibold text-text">{header}</span>
          </div>
          {!locked && (
            <button
              type="button"
              className="text-muted hover:text-text cursor-pointer bg-transparent border-none disabled:opacity-50"
              onClick={dismiss}
              disabled={installing}
              aria-label={i18nT('components.updateModal.dismiss')}
            >
              <X size={16} />
            </button>
          )}
        </div>

        <div className="px-4 py-3 text-sm text-text">
          {/* While the request has failed, the failure notice below is the only
              status claim: "ready to install" beside "failed to install" leaves
              the reader unable to tell which is true, or whether retrying helps. */}
          {!installMutation.isError && !armed && (
            <p>{i18nT('components.updateModal.kirocrew')} {version && <span className="font-semibold">{version}</span>} {i18nT('components.updateModal.is_downloaded_and_ready_to_install')}</p>
          )}
          {armed && (
            <p data-testid="update-modal-armed">{i18nT('components.updateModal.armed_installs_on_quit', { version })}</p>
          )}
          {required && !installMutation.isError && (
            // Why the update is required.
            <p data-testid="update-modal-required-note" className="mt-2 text-[12px] text-danger">
              {i18nT('components.updateFoundModal.this_version_is_below_minimum', { version: gwMinVersion })}
            </p>
          )}
          {notes && (
            // MarkdownRenderer, matching UpdateFoundModal: notes come from
            // CHANGELOG.md (headings, bold, lists), so a pre-wrap paragraph
            // prints the raw markdown syntax.
            <div data-testid="update-ready-notes" className="mt-2 text-[13px] text-muted max-h-40 overflow-auto">
              <MarkdownRenderer content={notes} />
            </div>
          )}
          {/* Not beside a failed request: "will close and relaunch automatically"
              would contradict the failure notice below it. */}
          {!canArmOnQuit && !armed && (
            <p className="mt-2 text-[12px] text-muted" data-testid="update-modal-app-too-old">
              {i18nT('components.updateModal.armed_app_too_old')}
            </p>
          )}
          {!installMutation.isError && !armed && canArmOnQuit && (
            <p className="mt-2 text-[12px] text-muted">
              {i18nT('components.updateModal.install_on_quit_timing')}
              {showsWindowsInstaller && ` ${i18nT('components.updateModal.windows_installer_handoff')}`}
            </p>
          )}
          {/* The restart request itself was refused or threw: nothing restarted,
              and the update is still armed for the next quit. */}
          {armed && restartNowFailed && (
            <div className="mt-2">
              <ErrorNotice
                variant="inline"
                message={i18nT('components.updateModal.restart_now_failed')}
                askAgent
                onHandoff={() => setDismissed('ready')}
                testId="update-modal-restart-error"
              />
            </div>
          )}
          {/* The install IPC itself rejected (the main process threw before any
              update state was pushed), so nothing else on screen reports it and
              the button simply re-arms. askAgent on: the modal holds no draft, and
              the hand-off closes it so the chat it opens is visible. */}
          {installMutation.isError && (
            <div className="mt-2">
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.settings.aboutPanel.update_error_install_unknown')}
                askAgent
                onHandoff={() => setDismissed('ready')}
                testId="update-modal-install-error"
              />
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 px-4 py-2.5 border-t border-border bg-bg-elevated">
          {!locked && (
            <button
              type="button"
              className="px-3 py-1.5 text-sm text-muted hover:text-text bg-transparent border-none cursor-pointer disabled:opacity-50"
              onClick={dismiss}
              disabled={installing}
            >
              {i18nT('components.updateModal.later')}
            </button>
          )}
          {armed ? (
            canRestartNow && (
              <button
                type="button"
                className="px-3 py-1.5 text-sm rounded-md bg-accent text-accent-fg hover:opacity-90 cursor-pointer disabled:opacity-50"
                onClick={restartNow}
                disabled={restartNowPending}
              >
                {restartNowPending
                  ? i18nT('components.updateModal.restarting')
                  : i18nT('components.updateModal.restart_now')}
              </button>
            )
          ) : canArmOnQuit && (
            <button
              type="button"
              className="px-3 py-1.5 text-sm rounded-md bg-accent text-accent-fg hover:opacity-90 cursor-pointer disabled:opacity-50"
              onClick={dispatchInstall}
              disabled={installing}
            >
              {installMutation.isError
                ? i18nT('pages.settings.aboutPanel.try_again')
                : i18nT('components.updateModal.install_on_quit')}
            </button>
          )}
        </div>
      </UpdateReadyDialog>
    </div>
  )
}
