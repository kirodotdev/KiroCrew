import { useId } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ChevronRight, Download, RefreshCw } from 'lucide-react'

import { useAppDispatch, useAppSelector, type RootState } from '../store'
import { setActiveId } from '../store/instancesSlice'
import { i18nT } from '../i18n/t'
import { settingsPath } from './settingsPath'
import type { UpdateState } from '../hooks/useUpdateSubscription'
import { useFailedInstall, useUpdateRemindersShown } from '../hooks/useUpdateReminders'
import { DropdownMenuItem } from './ui/dropdown-menu'
import { useGuardedLeave } from './NavigationLeaveGuard'
import HoverTip from './HoverTip'
import ErrorNotice from './ErrorNotice'
import { containerImageUpdateDue } from '../utils/releaseVersion'

/**
 * Top-bar update pill: the persistent, passive home for update state.
 *
 * Absent while there is nothing to say — it renders only when an update
 * exists (the same combined desktop-or-gateway fact the nav dot uses), so its
 * mere presence is the signal, the way a browser's update pill works. It then
 * carries the lifecycle:
 * "Update" while one is available, live percent while the desktop build
 * downloads, "Preparing the update." while it is unpacked, "Restart to update"
 * once it is staged. After an install that did not land, "Update did not
 * install": the app opens again on the old version, and nothing else on the
 * screen says so.
 *
 * Clicking always deep-links to Settings → About — the one surface with every
 * update action — rather than performing anything itself: a top-bar control
 * that installs software on a single click is a misclick hazard.
 *
 * Deliberately NOT muted by a snooze or skip: those silence the proactive
 * interruption, and a user who skipped a version still deserves a quiet,
 * visible way back in.
 *
 * "Remind me about updates" turned off (Settings → About) is what hides it, in
 * every form and state, unless the update is required
 * (`hooks/useUpdateReminders`). Settings → About still shows the update.
 */
/**
 * Is the gateway installing an update right now? An install pushes update
 * progress; its last frame is `done`, `failed` or `error`, and `restarting`
 * belongs to a restart, not an install. Shared with the About card, which drops
 * its "available" line for the installing step, so the two cannot disagree.
 */
export function selectUpdateInstalling(s: RootState): boolean {
  const step = s.dashboard.updateProgress?.step
  return !!step && !['done', 'failed', 'error', 'restarting'].includes(step)
}

/**
 * `variant="menu-item"`: the same update lifecycle (available → downloading N%
 * → ready) as a row inside a DropdownMenu, for a bar that has no room for the
 * pill — the phone chat page's single top bar holds two controls on its right
 * and the update lands as the first item of its overflow menu. Same label
 * source, same destination (Settings › About), so the two forms cannot drift.
 *
 * `variant="line"`: the same control as a full-width line, for the phone Bots
 * page while a Bot's identity stack is in the bar (`updateLineHost.ts`). No
 * pill fits beside the stack's name chip there, so the status gets a line of
 * its own below it, with its whole label in every state.
 */
/**
 * `showLabel`: keep the text at every width. The phone Crewmates bar sets it:
 * there the pill sits alone beside the bell, and a bare download glyph did not
 * say it was an update.
 */
export default function UpdatePill({ variant = 'pill', showLabel = false }: { variant?: 'pill' | 'menu-item' | 'line'; showLabel?: boolean } = {}) {
  const navigate = useNavigate()
  // Settings › About unmounts the page on screen, so ask it first: a tap on
  // the pill must not drop an unsaved draft (a New crewmate card, a Schedules
  // form) without the same confirm every other leave gets.
  const guardedLeave = useGuardedLeave()
  const target = settingsPath({ tab: 'about' })
  // The pill stays in the bar above a relay Crew tab, and Settings is the local
  // Crew's page under that pane: bring the local Crew forward first, as a rail
  // row does (shell/nav/navRow.tsx), so the click is not a navigation nobody sees.
  const dispatch = useAppDispatch()
  const relayCovered = useAppSelector(s => s.instances?.relayActive != null)
  const openAbout = () => guardedLeave(() => {
    if (relayCovered) dispatch(setActiveId(null))
    navigate(target)
  }, target)
  // `update_restart_ready`: an update is installed, or the served bundle is gone,
  // and only a restart a person chooses is left (the gateway never restarts
  // itself). It lights the pill even when no newer build is on offer.
  const restartReady = useAppSelector(s => s.dashboard.status?.update_restart_ready === true)
  // The person armed an update: it applies at the next start, never while the
  // gateway runs (`update_armed_version`).
  const armed = useAppSelector(s => !!s.dashboard.status?.update_armed_version)
  const installing = useAppSelector(selectUpdateInstalling)
  const updateAvailable = useAppSelector(
    s => s.dashboard.status?.update_available === true || s.dashboard.desktopUpdateAvailable
      || containerImageUpdateDue(s.dashboard.status)
  ) || restartReady || armed
  const { data: desktop } = useQuery<UpdateState | null>({
    queryKey: ['update-state'],
    queryFn: () => null,
    enabled: false, // populated by useUpdateSubscription (shell/appShell.tsx)
    staleTime: Infinity,
  })

  const installFailed = useFailedInstall()
  // The line's status text, which its button names as its description.
  const statusId = useId()

  // Read only while there is a pill to hide.
  const remindersShown = useUpdateRemindersShown({ enabled: updateAvailable && !installFailed })

  // An install that failed is not a reminder: the person asked for it.
  if (!installFailed && (!updateAvailable || !remindersShown)) return null

  // Status labels, not action labels: the pill only NAVIGATES (to Settings ›
  // About), so a label like "Restart to update" would promise an action the
  // click does not perform — a platform-convention trap Chrome/VS Code users
  // fall into once per release.
  let label = i18nT('components.updatePill.update_available')
  let Icon = Download
  let failure = ''
  if (desktop?.state === 'downloading' && desktop.stage === 'preparing') {
    // The bytes are here and the app unpacks them, in the About card's own words.
    label = i18nT('pages.settings.aboutPanel.install_stage_preparing')
    Icon = RefreshCw
  } else if (desktop?.state === 'downloading') {
    const pct = typeof desktop.percent === 'number' ? Math.round(desktop.percent) : null
    label = pct === null
      ? i18nT('components.updatePill.downloading')
      : i18nT('components.updatePill.downloading_percent', { percent: pct })
  } else if (desktop?.state === 'installing') {
    // The desktop app's quit-time install: the app is about to quit for it.
    label = i18nT('components.updatePill.installing')
    Icon = RefreshCw
  } else if (installFailed) {
    label = failure = i18nT('components.updatePill.did_not_install')
  } else if (desktop?.state === 'downloaded' || restartReady) {
    label = i18nT('components.updatePill.update_ready')
    Icon = RefreshCw
  } else if (installing) {
    // The gateway is building the update beside the running one (a one-click or
    // approved install): one status line, until it is installed or fails.
    label = i18nT('components.updatePill.installing')
    Icon = RefreshCw
  } else if (armed) {
    label = i18nT('components.updatePill.update_when_i_restart')
    Icon = RefreshCw
  }

  // No hand-off: this sits inside the control that opens Settings › About,
  // whose own notice of the failure asks the agent. Not announced from here: the
  // control's name hides its contents, so the alert beside it speaks.
  const status = (labelClass: string, size: number) => failure
    ? <ErrorNotice variant="inline" announce={false} message={failure} className="min-w-0" messageClassName={labelClass} />
    : <><Icon size={size} className="lucide-inline shrink-0" /><span className={labelClass}>{label}</span></>

  if (variant === 'menu-item') {
    // A menu row reads as an ACTION, and "Update available" alone promised a
    // download or a restart mid-conversation to first-time readers. The row
    // only navigates, so it names that outcome after the status, in the
    // pill's own hover/aria wording -- one key, two forms.
    return (
      <DropdownMenuItem
        data-testid="update-menu-item"
        className="[@media(hover:none)]:min-h-10"
        onSelect={openAbout}
      >
        {/* Accent on the row's own content, not on the DropdownMenuItem
            primitive (restyle ratchet): the primitive keeps its palette. */}
        <span className="flex items-center gap-2 text-accent">
          {status('', 14)}
          <span aria-hidden="true" className="text-muted">—</span>
          <span className="text-muted">{i18nT('components.updatePill.open_update_settings')}</span>
        </span>
      </DropdownMenuItem>
    )
  }

  // `variant="line"`: the whole label, wrapping rather than cut: the line is as
  // wide as the phone bar, and its height is part of the transcript's top
  // inset. An opaque ground, since it lies over the thread's top edge. Its name
  // says what a tap does; its description says which step the update is at.
  const line = variant === 'line'
  const button = (
    <button
      type="button"
      data-testid="update-pill"
      // `showLabel` caps the pill at 88px (icon plus about one word) so a
      // long label or locale truncates instead of taking the room the phone
      // Crewmates header needs beside it, even on a 320px bar.
      className={line
        ? 'flex w-full items-center justify-center gap-1.5 min-h-8 px-2.5 py-1 rounded-xl cursor-pointer text-[12px] text-center border border-accent/30 bg-[linear-gradient(var(--accent-subtle),var(--accent-subtle))] bg-bg text-accent shadow-[var(--shadow-float,var(--shadow-lg))] hover:opacity-90 transition-opacity'
        : `flex items-center gap-1.5 h-7 px-2.5 rounded-xl shrink-0 cursor-pointer text-[12px] whitespace-nowrap border border-accent/30 bg-accent-subtle text-accent hover:opacity-90 transition-opacity${showLabel ? ' min-w-0 max-w-[88px]' : ''}`}
      onClick={openAbout}
      aria-label={i18nT('components.updatePill.open_update_settings')}
      aria-describedby={line ? statusId : undefined}
    >
      {/* The text label yields at narrow widths (the icon + aria-label carry
          the meaning) so the pill cannot push the notification control out of
          a 320px top bar. On desktop the actions group's last collapse rung
          hides it for the same reason (`tb-drop-update-label`, index.css).
          With `showLabel` it stays, truncated to the capped pill. */}
      {line
        ? <span className="flex min-w-0 flex-wrap items-center justify-center gap-x-1.5">
            <span id={statusId} className="flex min-w-0 items-center gap-1.5">{status('min-w-0', 13)}</span>
            {/* Where the tap goes, in the menu row's own words (`menu-item`
                above): a "ready" or "installing" line must not read as a
                restart or an interruption. */}
            <span aria-hidden="true" className="text-muted">—</span>
            <span className="text-muted" data-testid="update-line-destination">{i18nT('components.updatePill.open_update_settings')}</span>
          </span>
        : status(showLabel ? 'min-w-0 truncate' : 'tb-drop-update-label hidden sm:inline', 13)}
      {/* The line opens a page (Settings › About) and does nothing on its own:
          the same trailing chevron the identity chip uses for navigation. */}
      {line && <ChevronRight size={13} className="shrink-0" aria-hidden="true" data-testid="update-line-chevron" />}
    </button>
  )

  return (
    <>
    {/* An alert, not a status: it is inserted with its text, since the pill is
        only mounted while it shows, and an inserted status is not read out. */}
    {failure && <span role="alert" className="sr-only">{failure}</span>}
    {/* An in-page hint, not a native `title`: the pill sits in the desktop
        window's drag band, where a `title` never paints. The line shows its
        whole label, so it needs none. */}
    {line ? button : (
      <HoverTip label={showLabel || failure ? label : i18nT('components.updatePill.open_update_settings')}>
        {button}
      </HoverTip>
    )}
    </>
  )
}
