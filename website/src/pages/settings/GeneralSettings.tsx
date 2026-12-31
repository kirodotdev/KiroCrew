import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { SettingsSection, SettingsCard, SettingsSelect, SettingsToggle } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { useLanguage } from '../../i18n/LanguageProvider'
import { AUTO_LANGUAGE, PICKABLE_LANGUAGES, languageLabel } from '../../i18n/languages'
import { useExplorePreview } from '../../hooks/usePreviewFlag'
import { useCloseAction } from '../../hooks/useCloseAction'
import { useTrayIcon } from '../../hooks/useTrayIcon'
import { useMinimizeToTray } from '../../hooks/useMinimizeToTray'
import { usePetContentProtection } from '../../hooks/usePetContentProtection'
import { usePersistedBool } from '../../hooks/usePersistedBool'
import { STANDALONE_REOPEN_KEY, isStandaloneDisplay } from '../../lib/standaloneLastRoute'
import { REVERSE_TRACKPAD_SWIPE_KEY, shellNaturalScrolling } from '../../lib/scrollTouch'
import { useOptimisticConfigPaths, setConfigPathValue } from './useOptimisticConfigPaths'
import { TouchLayoutSetting } from './TouchLayoutSetting'
import { saveFailureText } from '../../api/apiError'

/** Why the tray icon switch is locked on, which the switch's description points at. */
const TRAY_ICON_LOCKED_NOTE_ID = 'tray-icon-locked-note'
/** Why the minimize-to-tray switch is locked off. */
const MINIMIZE_TO_TRAY_LOCKED_NOTE_ID = 'minimize-to-tray-locked-note'

type GeneralCfg = {
  dashboard?: {
    command_bar_enabled?: boolean
    focus_mode_default?: boolean
    milestones_enabled?: boolean
  }
}

/**
 * Settings > General: choices about the whole app that are not how it looks.
 * Language comes first, because it is the one a new user looks for first.
 * The desktop app's window choices follow, shown only in the desktop app.
 */
export function GeneralSettings() {
  const { language, detected: detectedLanguage, setLanguage, syncFailed: langSyncFailed, catalogFailed: langCatalogFailed } = useLanguage()
  const { closeAction, closeActionSupported, closeActionPending, closeActionFailed, setCloseAction } = useCloseAction()
  const { trayIcon, trayIconSupported, trayIconPending, trayIconFailed, setTrayIcon } = useTrayIcon(closeAction)
  const {
    minimizeToTray, minimizeToTraySupported, minimizeToTrayPending, minimizeToTrayFailed, setMinimizeToTray,
  } = useMinimizeToTray(trayIcon.show)
  // Offered only where a tray can bring the window back (never on macOS).
  const minimizeToTrayOffered = minimizeToTraySupported && minimizeToTray.offered
  const {
    petContentProtection, petContentProtectionSupported, petContentProtectionPending,
    petContentProtectionFailed, setPetContentProtection,
  } = usePetContentProtection()
  // "Show search in the top bar", on by default. useAppShell reads the same key
  // to draw the header, and usePersistedBool keeps the two readers in step.
  const [topbarSearch, setTopbarSearch] = usePersistedBool('mc-topbar-search', true)
  // "Reopen where I left off", off by default and offered only in the installed
  // app (#29497 decision). lib/standaloneLastRoute.ts reads the same key.
  const [reopenLastPage, setReopenLastPage] = usePersistedBool(STANDALONE_REOPEN_KEY, false)
  const standaloneApp = useMemo(() => isStandaloneDisplay(), [])
  // "Reverse trackpad swipe", off by default. The side-panel swipe reads the
  // same key through lib/scrollTouch `naturalScrolling`, only when neither the
  // wheel nor the desktop shell says how Natural scrolling is set, so the row
  // is hidden where the shell already knows.
  const [reverseTrackpadSwipe, setReverseTrackpadSwipe] = usePersistedBool(REVERSE_TRACKPAD_SWIPE_KEY, false)
  const shellKnowsNaturalScrolling = useMemo(() => shellNaturalScrolling() !== null, [])

  const qc = useQueryClient()
  const mcQ = useQuery<GeneralCfg>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  // Per-path optimistic display, so a slow save never rolls back a sibling
  // control's in-flight save of the same ['kirocrewConfig'] object.
  const overlay = useOptimisticConfigPaths(qc)

  // What the quick-search shortcut opens (dashboard.command_bar_enabled): the
  // Command Bar launcher, or with it off the search palette. On by default;
  // only a literal `false` is off, the same rule the shell reads.
  const shownCommandBar = overlay.shown('dashboard.command_bar_enabled', mcQ.data?.dashboard?.command_bar_enabled !== false)
  const [commandBarError, setCommandBarError] = useState<string | null>(null)
  const commandBarMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.command_bar_enabled', value),
    path: () => 'dashboard.command_bar_enabled',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as GeneralCfg, 'dashboard.command_bar_enabled', value),
    onFailure: (err: unknown) => setCommandBarError(saveFailureText(err, i18nT('pages.settings.displayPanel.command_bar_save_failed'))),
    onSupersede: () => setCommandBarError(null),
  }))

  // Start in Focus Mode (dashboard.focus_mode_default): off by default; only a
  // literal `true` is on, the same rule the shell reads (useFocusModeDefault).
  const shownFocusModeDefault = overlay.shown('dashboard.focus_mode_default', mcQ.data?.dashboard?.focus_mode_default === true)
  const [focusModeDefaultError, setFocusModeDefaultError] = useState<string | null>(null)
  const focusModeDefaultMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.focus_mode_default', value),
    path: () => 'dashboard.focus_mode_default',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as GeneralCfg, 'dashboard.focus_mode_default', value),
    onFailure: (err: unknown) => setFocusModeDefaultError(saveFailureText(err, i18nT('pages.settings.displayPanel.focus_mode_default_save_failed'))),
    onSupersede: () => setFocusModeDefaultError(null),
  }))

  // Explore's main switch. Default on; only a literal `false` is off. Shown only
  // when the gateway's config carries the key: an older gateway refuses the
  // write, and a toggle that can only fail is worse than none. Hidden too while
  // the Explore Feature Preview is off, since nothing it switches is drawn then.
  const explorePreview = useExplorePreview()
  const milestonesSupported = explorePreview && typeof mcQ.data?.dashboard?.milestones_enabled === 'boolean'
  const shownMilestones = overlay.shown('dashboard.milestones_enabled', mcQ.data?.dashboard?.milestones_enabled !== false)
  const [milestonesError, setMilestonesError] = useState<string | null>(null)
  const milestonesOpts = overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.milestones_enabled', value),
    path: () => 'dashboard.milestones_enabled',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as GeneralCfg, 'dashboard.milestones_enabled', value),
    onFailure: (err: unknown) => setMilestonesError(saveFailureText(err, i18nT('pages.settings.displayPanel.milestones_save_failed'))),
    onSupersede: () => setMilestonesError(null),
  })
  const milestonesMut = useMutation({
    ...milestonesOpts,
    // The indicator, panel and empty state read the switch through the milestones route.
    onSettled: (...args: Parameters<typeof milestonesOpts.onSettled>) => {
      milestonesOpts.onSettled(...args)
      void qc.invalidateQueries({ queryKey: ['milestones'] })
    },
  })

  return (
    <>
      <SettingsSection title={i18nT('pages.settings.displayPanel.general_language')}>
        <SettingsCard>
          {/* Options are built from SUPPORTED_LANGUAGES, so shipping a new
              language needs no change here. The Auto entry names what the
              host's own preferences resolve to ("Auto — 简体中文"); the suffix
              comes from `detected`, not the active language, so it shows what
              the host asks for. Plain "Auto", NOT "Auto (follow browser)": in
              the desktop app the locale comes from the OS. */}
          <SettingsSelect
            label={i18nT('settings.display.language.label')}
            hint={i18nT('settings.display.language.description')}
            value={language}
            options={[AUTO_LANGUAGE, ...PICKABLE_LANGUAGES.map(l => l.code)]}
            optionLabels={[
              `${i18nT('settings.display.language.auto')} — ${languageLabel(detectedLanguage)}`,
              ...PICKABLE_LANGUAGES.map(l => l.label),
            ]}
            onChange={setLanguage}
          />
          {/* A catalog failure leaves the previous language active even though
              the picker keeps the user's choice; persistence can fail on its
              own, so each failure keeps its own notice. No hand-off: Import /
              Export below may hold a picked file navigation would discard. */}
          {langCatalogFailed && (
            <ErrorNotice variant="inline" message={i18nT('settings.display.language.catalog_failed')} />
          )}
          {langSyncFailed && (
            <ErrorNotice variant="inline" message={i18nT('settings.display.language.sync_failed')} />
          )}
        </SettingsCard>
      </SettingsSection>
      <SettingsSection title={i18nT('pages.settings.displayPanel.general_controls')}>
        <SettingsCard>
          <TouchLayoutSetting />
          {/* Browser-local: it is about how much room this window gives the top
              bar. Off, the box's centre track goes to the controls on either
              side (`.topbar-no-search`). The search shortcut does not read it. */}
          <SettingsToggle
            /* no-config-key: browser-local preference */
            label={i18nT('pages.settings.displayPanel.show_topbar_search')}
            hint={i18nT('pages.settings.displayPanel.show_topbar_search_desc')}
            checked={topbarSearch}
            onChange={setTopbarSearch}
          />
          {/* Per device and off by default. A browser tab always opens the URL
              typed, so the row shows only in the installed app. */}
          {standaloneApp && (
            <SettingsToggle
              /* no-config-key: browser-local preference */
              label={i18nT('pages.settings.displayPanel.reopen_last_page')}
              hint={i18nT('pages.settings.displayPanel.reopen_last_page_desc')}
              checked={reopenLastPage}
              onChange={setReopenLastPage}
            />
          )}
          {/* Per browser and off by default. Chrome and Firefox do not tell a
              page how macOS Natural scrolling is set. Hidden in the desktop app
              on macOS, whose shell reports the setting. */}
          {!shellKnowsNaturalScrolling && (
            <SettingsToggle
              /* no-config-key: browser-local preference */
              label={i18nT('pages.settings.displayPanel.reverse_trackpad_swipe')}
              hint={i18nT('pages.settings.displayPanel.reverse_trackpad_swipe_desc')}
              checked={reverseTrackpadSwipe}
              onChange={setReverseTrackpadSwipe}
            />
          )}
          {/* No hand-off: retry here so Import / Export keeps its picked file. */}
          {mcQ.isError && (
            <ErrorNotice
              message={i18nT('settings.advanced.load_error')}
              actions={<button type="button" onClick={() => { void mcQ.refetch() }} disabled={mcQ.isFetching}>
                {i18nT('pages.settings.aboutPanel.retry')}
              </button>}
            />
          )}
          {/* Saved in config.json: it decides which surface the shortcut opens
              for this crew, on every browser. */}
          <SettingsToggle
            configKey="dashboard.command_bar_enabled"
            label={i18nT('pages.settings.displayPanel.command_bar')}
            hint={i18nT('pages.settings.displayPanel.command_bar_desc')}
            checked={shownCommandBar}
            onChange={v => commandBarMut.mutate(v)}
            disabled={commandBarMut.isPending || !mcQ.isSuccess}
          />
          {/* No hand-off: Import / Export below may hold a picked file that
              navigation would discard. The switch shows the unchanged value,
              so toggling again is the retry. */}
          <ErrorNotice message={commandBarError} variant="inline" />
          {/* Saved in config.json, so every browser on this crew opens the same
              way. Read once per page load: switching it changes the next load,
              not this one. */}
          <SettingsToggle
            configKey="dashboard.focus_mode_default"
            label={i18nT('pages.settings.displayPanel.focus_mode_default')}
            hint={i18nT('pages.settings.displayPanel.focus_mode_default_desc')}
            checked={shownFocusModeDefault}
            onChange={v => focusModeDefaultMut.mutate(v)}
            disabled={focusModeDefaultMut.isPending || !mcQ.isSuccess}
          />
          {/* No hand-off, for the same Import / Export file as the row above. */}
          <ErrorNotice message={focusModeDefaultError} variant="inline" />
          {milestonesSupported && (
            <SettingsToggle
              configKey="dashboard.milestones_enabled"
              label={i18nT('pages.settings.displayPanel.milestones')}
              hint={i18nT('pages.settings.displayPanel.milestones_hint')}
              checked={shownMilestones}
              onChange={v => milestonesMut.mutate(v)}
              disabled={milestonesMut.isPending || !mcQ.isSuccess}
            />
          )}
          {/* No hand-off, for the same Import / Export file as the row above. */}
          <ErrorNotice message={milestonesError} variant="inline" />
        </SettingsCard>
      </SettingsSection>
      {/* Desktop app only: shown once the main process answers for the main
          window's dashboard (useCloseAction, useTrayIcon, useMinimizeToTray,
          usePetContentProtection), local or remote gateway. */}
      {closeActionSupported && (
        <SettingsSection title={i18nT('pages.settings.displayPanel.desktop_app')}>
          <SettingsCard>
            <SettingsToggle
              /* no-config-key: desktop app store, not config.json */
              settingId="display.keep-running-in-the-background-after-closing-the-window"
              label={i18nT('pages.settings.displayPanel.keep_running_when_window_closed')}
              hint={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_desc')}
              checked={closeAction === 'background'}
              disabled={closeActionPending}
              onChange={on => setCloseAction(on ? 'background' : 'quit')}
            />
            {/* No hand-off: navigating away would discard a file picked in
                Import / Export below. The switch already shows the unchanged
                value, so toggling again is the retry. */}
            {closeActionFailed && (
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')}
              />
            )}
            {trayIconSupported && (
              <SettingsToggle
                /* no-config-key: desktop app store, not config.json */
                settingId="display.show-tray-icon"
                label={i18nT('pages.settings.displayPanel.show_tray_icon')}
                hint={i18nT('pages.settings.displayPanel.show_tray_icon_desc')}
                checked={trayIcon.show}
                disabled={trayIconPending || !trayIcon.canHide}
                describedBy={trayIcon.canHide ? undefined : TRAY_ICON_LOCKED_NOTE_ID}
                onChange={setTrayIcon}
              />
            )}
            {/* Outside the toggle row, so it is not dimmed with the disabled switch. */}
            {trayIconSupported && !trayIcon.canHide && (
              <p id={TRAY_ICON_LOCKED_NOTE_ID} className="text-[12px] text-muted">
                {i18nT('pages.settings.displayPanel.show_tray_icon_locked')}
              </p>
            )}
            {/* No hand-off, for the same Import / Export file as the close row above. */}
            {trayIconFailed && (
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')}
              />
            )}
            {minimizeToTrayOffered && (
              <SettingsToggle
                /* no-config-key: desktop app store, not config.json */
                settingId="display.minimize-to-tray"
                label={i18nT('pages.settings.displayPanel.minimize_to_tray')}
                hint={i18nT('pages.settings.displayPanel.minimize_to_tray_desc')}
                checked={minimizeToTray.on}
                disabled={minimizeToTrayPending || !minimizeToTray.canEnable}
                describedBy={minimizeToTray.canEnable ? undefined : MINIMIZE_TO_TRAY_LOCKED_NOTE_ID}
                onChange={setMinimizeToTray}
              />
            )}
            {minimizeToTrayOffered && !minimizeToTray.canEnable && (
              <p id={MINIMIZE_TO_TRAY_LOCKED_NOTE_ID} className="text-[12px] text-muted">
                {i18nT('pages.settings.displayPanel.minimize_to_tray_locked')}
              </p>
            )}
            {/* No hand-off, for the same Import / Export file as the close row above. */}
            {minimizeToTrayFailed && (
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')}
              />
            )}
            {petContentProtectionSupported && (
              <SettingsToggle
                /* no-config-key: desktop app store, not config.json */
                settingId="general.hide-pets-from-screen-capture"
                label={i18nT('pages.settings.displayPanel.hide_pets_from_screen_capture')}
                hint={i18nT('pages.settings.displayPanel.hide_pets_from_screen_capture_desc')}
                checked={petContentProtection}
                disabled={petContentProtectionPending}
                onChange={setPetContentProtection}
              />
            )}
            {/* No hand-off, for the same Import / Export file as the close row above. */}
            {petContentProtectionFailed && (
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')}
              />
            )}
          </SettingsCard>
        </SettingsSection>
      )}
    </>
  )
}
