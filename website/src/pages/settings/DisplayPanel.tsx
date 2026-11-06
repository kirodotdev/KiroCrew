import { Loader2, Eye, Type, SquareTerminal, FileCode, Palette, PanelLeft, Monitor, Sun, Moon, FolderOpen, Clock } from 'lucide-react'
import { useState, useMemo, useEffect, useRef } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { useZoomCtx } from '../../hooks/ZoomProvider'
import type { FontFamily } from '../../hooks/useZoom'
import { useTheme } from '../../hooks/useTheme'
import { useThemeSheetsPrewarm } from '../../hooks/themeSheetsPrewarm'
import type { ColorTheme, ModePreference } from '../../hooks/useTheme'
import { useUIMode } from '../../hooks/useUIMode'
import { SettingsSection, SettingsCard, SettingsSelect, SettingsStepper, SettingsButtonGroup, SettingsInput, SettingsCombobox, SettingsToggle } from '../../components/settings'
import { SettingsSubNav, type SubNavItem } from '../../components/SettingsSubNav'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn, Input } from '../../components/ui'
import { useThemeEditor, ThemeEditorPanel } from '../../components/themeEditor'
import Modal from '../../components/Modal'
import { useAppSelector, useAppDispatch } from '../../store'
import { isElectron } from '../../lib/electron'
import { setSessionDefaultColor, setSessionColorsMode, setSessionColorsPalette, setSessionColorsIntensity, setSessionHeaderBand } from '../../store/dashboardSlice'
import { useSessionPalette } from '../../hooks/useSessionPalette'
import { PALETTE_NAMES, INTENSITY_NAMES, paletteSlot } from '../../utils/sessionColors'
import type { DefaultColorSetting, PaletteName, IntensityName, SessionColorMode } from '../../utils/sessionColors'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import { useOptimisticConfigPaths, setConfigPathValue } from './useOptimisticConfigPaths'
import { parseErrorCode } from '../../utils/errorReport'
import { clampTintCount, RECENT_TINT_COUNT } from '../../utils/recencyTint'
import { useLanguage } from '../../i18n/LanguageProvider'
import { AUTO_LANGUAGE, PICKABLE_LANGUAGES, languageLabel } from '../../i18n/languages'
import {
  useTerminalFont,
  setTerminalFontFamily,
  setTerminalFontSize,
  setTerminalCursorStyle,
  setTerminalCopyOnSelect,
  setTerminalCtrlCopyPaste,
  DEFAULT_TERMINAL_FONT_SIZE,
  TERMINAL_CURSOR_STYLES,
} from '../../hooks/useTerminalFont'
import { FONT_FAMILY_OPTIONS, OPENDYSLEXIC_MONO_FAMILY_NAME } from '../../utils/fontFamilyOptions'
import { isMac } from '../../utils/platform'
import { useFontOptions } from '../../hooks/useFontOptions'
import { isFontInstalled, monospaceFontStack, proportionalFontStack } from '../../utils/fontDetect'

import { i18nT } from '../../i18n/t'
import { useGatewayPlatform } from '../../hooks/useGatewayPlatform'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { useTerminalEnabledCache } from '../../hooks/useTerminalEnabled'
import { LockedByPolicyBadge } from '../../components/settingRef/LockedByPolicyBadge'
import { withDeadline } from '../../lib/withDeadline'
import { ThemeDroppedRulesNotice } from './ThemeDroppedRulesNotice'
import { ThemeExperienceSettings } from './ThemeExperienceSettings'
import { TaskRunnerSetting } from './TaskRunnerSetting'
import { ThemeScheduleMethodSetting } from './ThemeScheduleMethodSetting'
import { ChannelsSetting } from './ChannelsSetting'
import ErrorNotice from '../../components/ErrorNotice'
import { REMOTE_EDITORS } from '../../utils/remoteEditorUrl'
import { useImeGuard } from '../../hooks/useImeGuard'
import { isLatitude, isLongitude, type ThemeSchedule } from '../../utils/themeSchedule'
import { useBranding } from '../../hooks/useBranding'
import { useLiquidGlass } from '../../hooks/useLiquidGlass'
import { useExplorePreview } from '../../hooks/usePreviewFlag'
import { useCloseAction } from '../../hooks/useCloseAction'
import { useTrayIcon } from '../../hooks/useTrayIcon'
import { useMinimizeToTray } from '../../hooks/useMinimizeToTray'
import { usePersistedBool } from '../../hooks/usePersistedBool'
import { STANDALONE_REOPEN_KEY, isStandaloneDisplay } from '../../lib/standaloneLastRoute'
import { toggleAppNavHidden, useAppNavHidden } from '../../lib/appNavHidden'
import { BUILTIN_SURFACE_NAV } from '../../surfaces/surfaceData'
import { REVERSE_TRACKPAD_SWIPE_KEY, shellNaturalScrolling } from '../../lib/scrollTouch'
import { TranslucentPanelsPreview } from './TranslucentPanelsPreview'
import { TouchLayoutSetting } from './TouchLayoutSetting'
import { canOpenExternalTerminal, detectExternalTerminals } from '../../lib/externalTerminal'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'
import { canPickFolderNatively, hasNativeFolderPicker, pickFolderNatively } from '../../lib/electron'
/**
 * Lightweight inline spinner (no modal / progress bar — matches the "status,
 * not ceremony" preference). Colors come from theme CSS vars via Tailwind
 * (`text-muted`), never hardcoded. Under prefers-reduced-motion the rotating
 * glyph is replaced by a static "…" so nothing animates.
 */
function StatusSpinner() {
  const reduce = useReducedMotion()
  if (reduce) {
    return <span className="text-[13px] leading-none text-muted" aria-hidden="true">…</span>
  }
  return (
    <motion.span
      className="inline-flex text-muted"
      aria-hidden="true"
      animate={{ rotate: 360 }}
      transition={{ repeat: Infinity, ease: 'linear', duration: 0.8 }}
    >
      <Loader2 className="w-3.5 h-3.5" />
    </motion.span>
  )
}

/** Spinner + label pair with a polite live region for screen readers. */
function StatusIndicator({ label }: { label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-[12px] text-muted" role="status" aria-live="polite">
      <StatusSpinner />
      {label}
    </span>
  )
}

// Intensity values are stored ids; each one renders through its own catalog key.
const INTENSITY_LABEL_KEYS = {
  soft: 'pages.settings.displayPanel.intensity_soft',
  clear: 'pages.settings.displayPanel.intensity_clear',
  vivid: 'pages.settings.displayPanel.intensity_vivid',
  bold: 'pages.settings.displayPanel.intensity_bold',
  intense: 'pages.settings.displayPanel.intensity_intense',
} as const satisfies Record<IntensityName, string>

/** Why the tray icon switch is locked on, which the switch's description points at. */
const TRAY_ICON_LOCKED_NOTE_ID = 'tray-icon-locked-note'
/** Why the minimize-to-tray switch is locked off. */
const MINIMIZE_TO_TRAY_LOCKED_NOTE_ID = 'minimize-to-tray-locked-note'
/** The locked-by-policy note under the Terminal panel switch, which its description points at. */
const TERMINAL_LOCKED_NOTE_ID = 'terminal-locked-note'

export function DisplayPanel({ basePath, embed = false }: { basePath?: string; embed?: boolean } = {}) {
  const ime = useImeGuard()
  const { language, resolved: resolvedLanguage, detected: detectedLanguage, setLanguage, syncFailed: langSyncFailed, catalogFailed: langCatalogFailed } = useLanguage()
  const { zoom, zoomSupported, zoomIn, zoomOut, setZoom, family, setFontFamily, customFontFamily, setCustomFontFamily, customFontLigatures, setCustomFontLigatures } = useZoomCtx()
  // Shortcut label for the zoom hint/description: ⌘ on macOS, Ctrl elsewhere.
  const modKey = /mac/i.test(navigator.platform) ? '⌘' : 'Ctrl'
  const {
    preference,
    setTheme,
    schedule,
    setSchedule,
    scheduleSaveFailed,
    colorTheme,
    setColorTheme,
    allThemes,
    customThemesUpdatedAt,
    loadCustomThemes,
    themeSwitching,
    overridesDropReport,
    installedThemeLoadFailed,
    customThemesLoadError,
    customThemesLoaded,
    customThemeDataMap,
    prewarmThemeSheets,
  } = useTheme()
  // The theme picker is on this panel: ready the installed packs once it is idle.
  useThemeSheetsPrewarm(prewarmThemeSheets)
  // Scheduled's times are saved on blur: a time field reports every segment it
  // edits, and '' while one is cleared, so saving each edit would re-theme the
  // dashboard and write the workspace once per keystroke. After a refused save
  // the unchanged pair is saved again, so leaving a field is the retry.
  const [scheduleDraft, setScheduleDraft] = useState<Partial<ThemeSchedule>>({})
  const commitSchedule = () => {
    const next = { ...schedule, ...scheduleDraft }
    setScheduleDraft({})
    const changed = next.light !== schedule.light || next.dark !== schedule.dark
    if (next.light && next.dark && (changed || scheduleSaveFailed)) setSchedule(next)
  }
  // While the sun decides here, the two times are only the fallback for where no location is set.
  const sunDecides = preference === 'schedule' && schedule.method === 'sun'
    && isLatitude(schedule.latitude) && isLongitude(schedule.longitude)
  // The load-error notice is shown only for a pack that is actually unstyled.
  // `installedThemeLoadFailed` is derived in the provider from the selection,
  // the catalog and the detail map, so a failed reload whose last good detail
  // is still in the map (render-cache seed or carry-forward) is false: the
  // theme stays on screen and no notice contradicts it. The copy names the way
  // out that exists for this pack: an installed pack can be reinstalled, an
  // editor-created one can only be edited or swapped.
  const showThemeLoadError = installedThemeLoadFailed
  const isInstalledTheme = allThemes.find((t) => t.value === colorTheme)?.installed === true
  const { uiMode, setUIMode } = useUIMode()
  const editor = useThemeEditor()
  const { liquidGlass, setLiquidGlass } = useLiquidGlass()
  const { closeAction, closeActionSupported, closeActionPending, closeActionFailed, setCloseAction } = useCloseAction()
  const { trayIcon, trayIconSupported, trayIconPending, trayIconFailed, setTrayIcon } = useTrayIcon(closeAction)
  const {
    minimizeToTray, minimizeToTraySupported, minimizeToTrayPending, minimizeToTrayFailed, setMinimizeToTray,
  } = useMinimizeToTray(trayIcon.show)
  // Offered only where a tray can bring the window back (never on macOS).
  const minimizeToTrayOffered = minimizeToTraySupported && minimizeToTray.offered
  // "Show search in the top bar", on by default. useAppShell reads the same key
  // to draw the header, and usePersistedBool keeps the two readers in step.
  const [topbarSearch, setTopbarSearch] = usePersistedBool('mc-topbar-search', true)
  // "Show Discover in the sidebar", on by default: Discover's nav id in this
  // browser's sidebar hidden set (lib/appNavHidden.ts) means off.
  const discoverHidden = useAppNavHidden().has(BUILTIN_SURFACE_NAV.apps.navId)
  // "Reopen where I left off", off by default and offered only in the installed
  // app (#29497 decision). lib/standaloneLastRoute.ts reads the same key.
  const [reopenLastPage, setReopenLastPage] = usePersistedBool(STANDALONE_REOPEN_KEY, false)
  const standaloneApp = useMemo(() => isStandaloneDisplay(), [])
  // "Reverse trackpad swipe", off by default. The side-panel
  // swipe reads the same key through lib/scrollTouch `naturalScrolling`, only
  // when neither the wheel nor the desktop shell says how Natural scrolling is
  // set, so the row is hidden where the shell already knows.
  const [reverseTrackpadSwipe, setReverseTrackpadSwipe] = usePersistedBool(REVERSE_TRACKPAD_SWIPE_KEY, false)
  const shellKnowsNaturalScrolling = useMemo(() => shellNaturalScrolling() !== null, [])
  const { botName, directLocal } = useBranding()
  const termFont = useTerminalFont()
  // Probed families become picker rows previewed in their own family, so the
  // Powerline sample answers "will my prompt theme render" before the choice is
  // committed. The default row's value is the empty string the store already uses
  // for "no explicit family" — see useTerminalFont.
  const { families: fontFamilies, accessSupported: fontAccessSupported, lastResult: fontDetectResult, enumerate: enumerateFonts } = useFontOptions()
  // The row's own name, rendered in its own family, IS the preview. No specimen
  // string beside it: a 5-glyph sample is the part a reader would have to
  // scrutinise, yet it sits in the sublabel slot the component styles as
  // recede-into-the-background metadata — and the trigger folds a sublabel into
  // "<family> (<sample>)" once a font is picked.
  const fontPreview = (family: string) => ({
    previewFontFamily: monospaceFontStack(family),
  })
  // Only the font names are memoized. The default row's label is a CATALOG
  // string, and caching one across renders is what makes it stick in the wrong
  // language: i18next resolves its resources after the first paint, so a label
  // captured in a memo keeps the English fallback that first render returned and
  // no dep change ever invalidates it. Resolved inline instead, like the
  // description beside it.
  const fontRows = useMemo(
    () => fontFamilies.map(family => ({ value: family, label: family, ...fontPreview(family) })),
    [fontFamilies],
  )
  // The bundled OpenDyslexicMono row sits between the Default row and the OS-
  // detected list. Always selectable regardless of what Local Font Access
  // reports, because the browser has the family loaded from the page's own
  // @font-face declaration. Users who pick OpenDyslexic for the dashboard can
  // apply OpenDyslexicMono to the terminal without having to type the family
  // name. A future bundled mono face becomes a second inlined row.
  const fontOptions = [
    { value: '', label: i18nT('pages.settings.displayPanel.terminal_font_default') },
    {
      value: OPENDYSLEXIC_MONO_FAMILY_NAME,
      label: OPENDYSLEXIC_MONO_FAMILY_NAME,
      ...fontPreview(OPENDYSLEXIC_MONO_FAMILY_NAME),
    },
    ...fontRows,
  ]
  // A literal key per branch, never an assembled one: a key built from parts is
  // invisible to the catalog reference scanner, so a missing translation would
  // ship as a raw identifier instead of failing the gate.
  //
  // `added` reports too, even though the list grows: the user most likely to run
  // this action is the one whose filter matched nothing, and a filter that also
  // hides every newly added family leaves the popup pixel-identical after a
  // permission grant — which reads as the grant having failed.
  const fontDetectStatus = fontDetectResult === 'checking'
    ? i18nT('pages.settings.displayPanel.terminal_font_detect_checking')
    : fontDetectResult === 'added'
      ? i18nT('pages.settings.displayPanel.terminal_font_detect_added')
      : fontDetectResult === 'denied'
        ? i18nT('pages.settings.displayPanel.terminal_font_detect_denied')
        : fontDetectResult === 'none'
          ? i18nT('pages.settings.displayPanel.terminal_font_detect_none')
          : undefined

  // ── Custom font picker ──
  // Shown only when the Font Family option below is "Custom". It names any
  // installed family, which useZoom applies to --font-body app-wide (the custom
  // family flows to chat, titles and folders by inheritance). Same component and
  // two-layer detection as the terminal picker, but 'all' mode (this is prose,
  // so proportional families are offered too) with previews in a proportional
  // stack. Empty string = nothing typed yet; useZoom then falls back to the Sans
  // stack, so Custom never renders as the browser default serif.
  const {
    families: customFontFamilies,
    accessSupported: customFontAccessSupported,
    lastResult: customFontDetectResult,
    enumerate: enumerateCustomFonts,
  } = useFontOptions('all', resolvedLanguage)
  const customFontPreview = (fam: string) => ({ previewFontFamily: proportionalFontStack(fam) })
  const customFontOptions = useMemo(
    () => customFontFamilies.map(fam => ({ value: fam, label: fam, ...customFontPreview(fam) })),
    [customFontFamilies],
  )
  const customFontDetectStatus = customFontDetectResult === 'checking'
    ? i18nT('pages.settings.displayPanel.custom_font_detect_checking')
    : customFontDetectResult === 'added'
      ? i18nT('pages.settings.displayPanel.custom_font_detect_added')
      : customFontDetectResult === 'none'
          ? i18nT('pages.settings.displayPanel.custom_font_detect_none')
          : undefined
  // A denied Local Font Access permission is an error, not a plain status line:
  // it is surfaced through ErrorNotice (errors-use-error-notice) rather than the
  // combobox's actionStatus slot, which styles its text as recede-into-the-
  // background metadata. The typed free-text path still works, so this is a
  // notice, not a blocker.
  const customFontDetectError = customFontDetectResult === 'denied'
    ? i18nT('pages.settings.displayPanel.custom_font_detect_denied')
    : null

  const dispatch = useAppDispatch()
  const { paletteColors: colors, colorMode, paletteName, intensity, boost } = useSessionPalette()
  const defaultColor = useAppSelector(s => s.dashboard.sessionDefaultColor) as DefaultColorSetting
  const defaultSlot = typeof defaultColor === 'number' ? paletteSlot(defaultColor, colors.length) : null
  const headerBand = useAppSelector(s => s.dashboard.sessionHeaderBand !== false)

  // Recency-tint count is persisted server-side (dashboard.recent_tint_count) via the shared
  // kirocrewConfig query, so the choice follows the user across browsers/restarts.
  const qc = useQueryClient()
  type KirocrewCfg = {
    dashboard?: {
      recent_tint_count?: number
      show_unread_dot?: boolean
      expand_linked_items?: boolean
      command_bar_enabled?: boolean
      milestones_enabled?: boolean
      terminal?: { enabled?: boolean; shell?: string; completion?: { enabled?: boolean }; reuse_current?: boolean; external_app?: string }
      remote_editor?: { editor?: string; host?: string }
    }
  }
  const mcQ = useQuery<KirocrewCfg>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  // Per-path optimistic display shared by the tint and shell saves below.
  // Both PATCH the same ['kirocrewConfig'] object, so a whole-object
  // onMutate snapshot here is a live race: a tint rollback would restore a
  // pre-shell-save snapshot, transiently reverting an in-flight shell save
  // (and vice versa). Each control instead renders `shown(path, server)`;
  // full lifecycle contract in useOptimisticConfigPaths.ts. The sidebar tint
  // (which reads the same query) re-ranks when the save is accepted rather
  // than at click time — the stepper itself stays instant via the overlay.
  const overlay = useOptimisticConfigPaths(qc)
  const recentTintCount = clampTintCount(mcQ.data?.dashboard?.recent_tint_count)
  const shownTintCount = overlay.shown('dashboard.recent_tint_count', recentTintCount)
  // A failed tint save used to roll the stepper back and refetch with no
  // message — the number simply snapped back, which reads as a stuck control.
  // Same shape as the shell field's `onFailure` below: one line of local error
  // state. It is cleared by `onSupersede` when the NEXT save starts — not on
  // success, because a success callback is not token-guarded here: an older
  // save resolving after a newer one failed would wipe the newer failure.
  const [tintError, setTintError] = useState<string | null>(null)
  const tintMut = useMutation(overlay.mutationOpts<number>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: number) => api.patchConfig('dashboard.recent_tint_count', value),
    path: () => 'dashboard.recent_tint_count',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as KirocrewCfg, 'dashboard.recent_tint_count', value),
    onFailure: () => setTintError(i18nT('pages.settings.displayPanel.recent_tint_save_failed')),
    onSupersede: () => setTintError(null),
  }))
  // Steps are computed from the SHOWN count so rapid clicks stack on the
  // in-flight value instead of re-incrementing a stale server value.
  const setTintCount = (n: number) => tintMut.mutate(clampTintCount(n))

  // The per-row unread dot on sidebar cards (dashboard.show_unread_dot). On by
  // default; only a literal `false` hides it, the same rule ChatSidebar reads.
  const shownUnreadDot = overlay.shown('dashboard.show_unread_dot', mcQ.data?.dashboard?.show_unread_dot !== false)
  const [unreadDotError, setUnreadDotError] = useState<string | null>(null)
  const unreadDotMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.show_unread_dot', value),
    path: () => 'dashboard.show_unread_dot',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as KirocrewCfg, 'dashboard.show_unread_dot', value),
    onFailure: () => setUnreadDotError(i18nT('pages.settings.displayPanel.show_unread_dot_save_failed')),
    onSupersede: () => setUnreadDotError(null),
  }))

  // Session cards start with their linked-items strip open (dashboard.expand_linked_items).
  // Off by default; only a literal `true` is on, the same rule ChatSidebar reads.
  const shownExpandLinks = overlay.shown('dashboard.expand_linked_items', mcQ.data?.dashboard?.expand_linked_items === true)
  const [expandLinksError, setExpandLinksError] = useState<string | null>(null)
  const expandLinksMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.expand_linked_items', value),
    path: () => 'dashboard.expand_linked_items',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as KirocrewCfg, 'dashboard.expand_linked_items', value),
    onFailure: () => setExpandLinksError(i18nT('pages.settings.displayPanel.expand_linked_items_save_failed')),
    onSupersede: () => setExpandLinksError(null),
  }))

  // What the quick-search shortcut opens (dashboard.command_bar_enabled): the
  // Command Bar launcher, or with it off the search palette. On by default; only a
  // literal `false` is off, the same rule the shell reads.
  const shownCommandBar = overlay.shown('dashboard.command_bar_enabled', mcQ.data?.dashboard?.command_bar_enabled !== false)
  const [commandBarError, setCommandBarError] = useState<string | null>(null)
  const commandBarMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.command_bar_enabled', value),
    path: () => 'dashboard.command_bar_enabled',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as KirocrewCfg, 'dashboard.command_bar_enabled', value),
    onFailure: () => setCommandBarError(i18nT('pages.settings.displayPanel.command_bar_save_failed')),
    onSupersede: () => setCommandBarError(null),
  }))

  // Explore (RFC "Milestones for New-User Feature Discovery" 4.9): the main
  // switch. Default on; only a literal `false` is off. Shown only when the
  // gateway's config carries the key: an older gateway refuses the write, and
  // a toggle that can only fail is worse than none. Hidden too while the
  // Explore Feature Preview is off, since nothing it switches is drawn then.
  const explorePreview = useExplorePreview()
  const milestonesSupported = explorePreview && typeof mcQ.data?.dashboard?.milestones_enabled === 'boolean'
  const shownMilestones = overlay.shown('dashboard.milestones_enabled', mcQ.data?.dashboard?.milestones_enabled !== false)
  const [milestonesError, setMilestonesError] = useState<string | null>(null)
  const milestonesMutOpts = (path: 'dashboard.milestones_enabled') => {
    const opts = overlay.mutationOpts<boolean>({
      queryKey: ['kirocrewConfig'],
      mutationFn: (value: boolean) => api.patchConfig(path, value),
      path: () => path,
      displayValue: v => v,
      applyToCache: (cached, value) => setConfigPathValue(cached as KirocrewCfg, path, value),
      onFailure: () => setMilestonesError(i18nT('pages.settings.displayPanel.milestones_save_failed')),
      onSupersede: () => setMilestonesError(null),
    })
    return {
      ...opts,
      // The indicator, panel and empty state read the switch through the milestones route.
      onSettled: (...args: Parameters<typeof opts.onSettled>) => {
        opts.onSettled(...args)
        void qc.invalidateQueries({ queryKey: ['milestones'] })
      },
    }
  }
  const milestonesMut = useMutation(milestonesMutOpts('dashboard.milestones_enabled'))

  // Default shell for the built-in terminal — persisted server-side
  // (dashboard.terminal.shell) because the SHELL is spawned by the gateway
  // host, unlike the terminal font above, which is a per-client rendering
  // choice and stays in localStorage. Drafted locally and committed on blur so
  // a half-typed path is never persisted. The overlay keeps the just-saved
  // value shown after onSuccess clears the draft, because React Query serves
  // the stale cache while refetching — without it the value would blink back
  // to the previous one for a round-trip, which reads as a failed save.
  // Errors are mapped from the response's machine-readable `code` to catalog
  // keys: the backend's English sentence must never render verbatim in a
  // 12-language dashboard.
  const serverShell = mcQ.data?.dashboard?.terminal?.shell ?? ''
  const shownShell = overlay.shown('dashboard.terminal.shell', serverShell)
  const [shellDraft, setShellDraft] = useState<string | null>(null)
  const [shellError, setShellError] = useState<string | null>(null)
  const shellOpts = overlay.mutationOpts<string>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: string) => api.patchConfig('dashboard.terminal.shell', value),
    path: () => 'dashboard.terminal.shell',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as KirocrewCfg, 'dashboard.terminal.shell', value),
    onFailure: e => {
      const code = e instanceof ApiError ? parseErrorCode(e.body) : undefined
      setShellError(i18nT(
        code === 'shell_not_executable'
          ? 'pages.settings.displayPanel.terminal_shell_not_executable'
          : 'pages.settings.displayPanel.terminal_shell_save_failed',
      ))
    },
    onSupersede: () => setShellError(null),
  })
  const shellMut = useMutation({
    ...shellOpts,
    onSuccess: (data: unknown, value: string, token: number) => {
      setShellDraft(null)
      setShellError(null)
      return shellOpts.onSuccess(data, value, token)
    },
  })
  const commitShell = () => {
    if (shellDraft === null) return
    const value = shellDraft.trim()
    if (value === shownShell) {
      setShellDraft(null)
      setShellError(null)
      return
    }
    shellMut.mutate(value)
  }

  // The Terminal tab's completion popup (dashboard.terminal.completion.enabled).
  // Server-side like the shell, because the gate lives in the completion
  // route: with it off the gateway answers every listing request with nothing,
  // so the popup never opens and no menu can steal a key. Default on; only a
  // literal `false` reads as off — the same rule the backend applies, so a
  // hand-edited `"false"` string cannot show as off here while the popup keeps
  // appearing. Same per-path overlay as the shell field, so a slow save
  // cannot roll back an in-flight sibling.
  const serverCompletion = mcQ.data?.dashboard?.terminal?.completion?.enabled !== false
  const shownCompletion = overlay.shown('dashboard.terminal.completion.enabled', serverCompletion)
  const [completionError, setCompletionError] = useState<string | null>(null)
  const completionMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.terminal.completion.enabled', value),
    path: () => 'dashboard.terminal.completion.enabled',
    displayValue: v => v,
    applyToCache: (cached, value) =>
      setConfigPathValue(cached as KirocrewCfg, 'dashboard.terminal.completion.enabled', value),
    onFailure: () => setCompletionError(i18nT('pages.settings.displayPanel.terminal_completion_save_failed')),
    onSupersede: () => setCompletionError(null),
  }))
  // A Windows gateway answers every completion request with an empty list:
  // the command tier's PATH filter refuses every directory there and the path
  // tier has no shell cwd. That reply is the same one the off setting gets, so
  // the switch would look on while nothing ever pops up. It shows as off and
  // unavailable instead, with the stored value left untouched. A non-owner
  // reads the platform as unknown and keeps the plain switch.
  const completionUnavailable = useGatewayPlatform() === 'windows'

  // The whole Terminal panel (dashboard.terminal.enabled), owner-only. Only a
  // literal `false` reads as off, the backend's rule. The accepted value is
  // also written into the `terminal-enabled` query cache, whose mirror in the
  // shell hides or shows this tab's rail and dock at once. No refetch is
  // issued here: the config watcher applies the flip within its poll, and a
  // refetch landing before that reads the pre-flip bit from the gateway's
  // 30 s gate cache as a fresh answer, overwriting the write for a minute.
  const { owner: viewerIsOwner } = useViewerIsNotOwner()
  // A security policy that refuses the terminal locks the switch; the list route
  // says so, and a refused enable (403 below) says so too.
  const terminalLocked = useTerminalEnabledCache().data?.locked_by_policy === true
  const serverTerminalEnabled = mcQ.data?.dashboard?.terminal?.enabled !== false
  const shownTerminalEnabled = overlay.shown('dashboard.terminal.enabled', serverTerminalEnabled)
  const [terminalEnabledError, setTerminalEnabledError] = useState<string | null>(null)
  const [disableConfirm, setDisableConfirm] = useState<{ count: number | null } | null>(null)
  // The off click's list look may report a policy lock this tab has not seen
  // yet; the gateway still accepts `false` under a lock, so the accepted write
  // has to carry the lock or the row reads as switchable until the next 403.
  const lookSawPolicyLock = useRef(false)
  const terminalEnabledMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: async (value: boolean) => {
      const d = await api.patchConfig('dashboard.terminal.enabled', value)
      qc.setQueryData(['terminal-enabled'], { enabled: value, locked_by_policy: !value && lookSawPolicyLock.current, sessions: [] })
      return d
    },
    path: () => 'dashboard.terminal.enabled',
    displayValue: v => v,
    applyToCache: (cached, value) =>
      setConfigPathValue(cached as KirocrewCfg, 'dashboard.terminal.enabled', value),
    onFailure: e => {
      const code = e instanceof ApiError ? parseErrorCode(e.body) : undefined
      if (code === 'terminal_locked_by_policy') {
        qc.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: true, sessions: [] })
        setTerminalEnabledError(null)
        return
      }
      setTerminalEnabledError(i18nT(
        code === 'config_overlay_owned'
          ? 'pages.settings.displayPanel.terminal_enabled_overlay_owned'
          : 'pages.settings.displayPanel.terminal_enabled_save_failed',
      ))
    },
    onSupersede: () => setTerminalEnabledError(null),
  }))
  // Off ends every running shell, so the switch asks first when the gateway
  // registry (the cross-window truth, not this tab's tabs) lists any. A look
  // that fails or is refused cannot rule and asks too.
  const askToDisableTerminal = async () => {
    let count: number | null = null
    lookSawPolicyLock.current = false
    try {
      const r = await withDeadline(10_000, undefined, s => api.terminalSessions(s))
      const j = r.ok ? await r.json() : null
      if (Array.isArray(j?.sessions)) count = j.sessions.length
      lookSawPolicyLock.current = j?.locked_by_policy === true
    } catch { /* cannot rule: ask */ }
    if (count === 0) terminalEnabledMut.mutate(false)
    else setDisableConfirm({ count })
  }

  // Run-in-terminal tab reuse (dashboard.terminal.reuse_current). Server-side
  // and off by default — the run-in-terminal handler reads it on each click, so
  // a flip takes effect with no restart. Only a literal `true` reads as on, the
  // same rule the backend applies, so a hand-edited non-boolean cannot show as
  // on here while the handler still opens a fresh tab. Same per-path overlay as
  // the shell and completion fields, so a slow save cannot roll back a sibling.
  const serverReuseCurrent = mcQ.data?.dashboard?.terminal?.reuse_current === true
  const shownReuseCurrent = overlay.shown('dashboard.terminal.reuse_current', serverReuseCurrent)
  const [reuseCurrentError, setReuseCurrentError] = useState<string | null>(null)
  const reuseCurrentMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.terminal.reuse_current', value),
    path: () => 'dashboard.terminal.reuse_current',
    displayValue: v => v,
    applyToCache: (cached, value) =>
      setConfigPathValue(cached as KirocrewCfg, 'dashboard.terminal.reuse_current', value),
    onFailure: () => setReuseCurrentError(i18nT('pages.settings.displayPanel.terminal_reuse_current_save_failed')),
    onSupersede: () => setReuseCurrentError(null),
  }))

  // The terminal app "Open in external terminal" starts
  // (dashboard.terminal.external_app; "" = none, the default). Desktop app
  // only, against a gateway on this machine: the launch bridge exists nowhere
  // else, and the gateway refuses the launch from anywhere else anyway. The
  // choices are the allowlisted apps the desktop shell finds installed, so the
  // picker never offers an app that cannot start; a stored pick that is no
  // longer installed shows as None. The picker waits for the desktop shell's
  // answer: a window it answers as not capable (a remote crew reached through
  // an SSH tunnel also reads as direct-local) shows no picker and no error,
  // rather than one that appears and then vanishes.
  const externalTerminalCapable = directLocal && canOpenExternalTerminal()
  const externalAppsQ = useQuery({
    queryKey: ['externalTerminalApps'],
    queryFn: detectExternalTerminals,
    enabled: externalTerminalCapable,
  })
  const showExternalAppPicker = externalTerminalCapable
    && (externalAppsQ.isError || externalAppsQ.data?.capable === true)
  const externalApps = externalAppsQ.data?.apps ?? []
  const serverExternalApp = mcQ.data?.dashboard?.terminal?.external_app ?? ''
  const shownExternalApp = overlay.shown('dashboard.terminal.external_app', serverExternalApp)
  const pickedExternalApp = externalApps.some(a => a.id === shownExternalApp) ? shownExternalApp : ''
  const [externalAppError, setExternalAppError] = useState<string | null>(null)
  const externalAppMut = useMutation(overlay.mutationOpts<string>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: string) => api.patchConfig('dashboard.terminal.external_app', value),
    path: () => 'dashboard.terminal.external_app',
    displayValue: v => v,
    applyToCache: (cached, value) =>
      setConfigPathValue(cached as KirocrewCfg, 'dashboard.terminal.external_app', value),
    onFailure: () => setExternalAppError(i18nT('pages.settings.displayPanel.terminal_external_app_save_failed')),
    onSupersede: () => setExternalAppError(null),
  }))

  // The side panel ⋯ menu's "Open in <editor>" link (dashboard.remote_editor.*).
  // Saved on the gateway, which serves it to that menu through branding, so
  // each save refetches branding too. The host is drafted and committed on blur
  // like the shell; the gateway refuses a host with a port, path or scheme.
  const remoteEditorMutOpts = (
    path: 'dashboard.remote_editor.editor' | 'dashboard.remote_editor.host',
    setError: (message: string | null) => void,
    failedMessage: (e: unknown) => string,
  ) => {
    const opts = overlay.mutationOpts<string>({
      queryKey: ['kirocrewConfig'],
      mutationFn: (value: string) => api.patchConfig(path, value),
      path: () => path,
      displayValue: v => v,
      applyToCache: (cached, value) => setConfigPathValue(cached as KirocrewCfg, path, value),
      onFailure: e => setError(failedMessage(e)),
      onSupersede: () => setError(null),
    })
    return {
      ...opts,
      onSettled: (...args: Parameters<typeof opts.onSettled>) => {
        opts.onSettled(...args)
        void qc.invalidateQueries({ queryKey: ['branding'] })
      },
    }
  }
  const shownRemoteEditor = overlay.shown('dashboard.remote_editor.editor', mcQ.data?.dashboard?.remote_editor?.editor ?? '')
  const [remoteEditorError, setRemoteEditorError] = useState<string | null>(null)
  const remoteEditorMut = useMutation(remoteEditorMutOpts(
    'dashboard.remote_editor.editor', setRemoteEditorError,
    () => i18nT('pages.settings.displayPanel.remote_editor_save_failed'),
  ))
  const shownRemoteHost = overlay.shown('dashboard.remote_editor.host', mcQ.data?.dashboard?.remote_editor?.host ?? '')
  const [remoteHostDraft, setRemoteHostDraft] = useState<string | null>(null)
  const [remoteHostError, setRemoteHostError] = useState<string | null>(null)
  // Shown after a host save lands, until the user types again: the field saves
  // on blur, so this line is the only sign the save happened.
  const [remoteHostSaved, setRemoteHostSaved] = useState(false)
  const remoteHostOpts = remoteEditorMutOpts(
    'dashboard.remote_editor.host', setRemoteHostError,
    // A 400 is the gateway refusing the host's format; anything else is not.
    e => i18nT(e instanceof ApiError && e.status === 400
      ? 'pages.settings.displayPanel.remote_editor_host_save_failed'
      : 'pages.settings.displayPanel.remote_editor_host_save_error'),
  )
  const remoteHostMut = useMutation({
    ...remoteHostOpts,
    onSuccess: (data: unknown, value: string, token: number) => {
      setRemoteHostDraft(null)
      setRemoteHostError(null)
      setRemoteHostSaved(true)
      return remoteHostOpts.onSuccess(data, value, token)
    },
  })
  const commitRemoteHost = () => {
    if (remoteHostDraft === null) return
    const value = remoteHostDraft.trim()
    if (value === shownRemoteHost) {
      setRemoteHostDraft(null)
      setRemoteHostError(null)
      return
    }
    remoteHostMut.mutate(value)
  }

  // ── Install theme from a GitHub repo, a folder on the gateway host, or a
  // `.zip` the browser picks (the only source a phone or a remote browser has) ──
  const [installType, setInstallType] = useState<'github' | 'local' | 'upload'>('github')
  const [installValue, setInstallValue] = useState('')
  const [installFile, setInstallFile] = useState<File | null>(null)
  const installFileInputRef = useRef<HTMLInputElement>(null)
  const [installBusy, setInstallBusy] = useState(false)
  const [installError, setInstallError] = useState<string | null>(null)
  // An install landed but the follow-up catalog refresh failed, so the new pack
  // is not listed yet and was not selected. That failure is rendered at once
  // under the picker (it must not wait for the invalidated refetch to SETTLE in
  // error, which may take a retry); the user picks the pack from the list once
  // it is current. No deferred auto-select: a selection made minutes later by a
  // background refetch, possibly with the user gone, is a theme swap nobody
  // asked for. The notice is withdrawn the next time the list changes.
  const [installRefreshFailed, setInstallRefreshFailed] = useState(false)
  // The slug that install left unlisted, so a USER-INITIATED Retry that
  // succeeds can finish the install by selecting it -- the notice's own
  // instruction, kept. Never read by an effect: a background refetch landing
  // minutes later must not restyle the dashboard unprompted.
  const installedUnlistedSlugRef = useRef<string | null>(null)
  // `customThemesUpdatedAt` moves whenever a catalog fetch LANDS. Neither
  // `allThemes` (rebuilt every render) nor `customThemes` (structurally shared:
  // a deep-equal listing, e.g. a reinstall of an already-listed pack, keeps its
  // reference) can serve as that signal.
  const catalogSeenRef = useRef(customThemesUpdatedAt)
  useEffect(() => {
    if (catalogSeenRef.current !== customThemesUpdatedAt) {
      catalogSeenRef.current = customThemesUpdatedAt
      setInstallRefreshFailed(false)
      installedUnlistedSlugRef.current = null
    }
  }, [customThemesUpdatedAt])
  // Retry of the catalog list from its notice: busy while the fetch runs so a
  // failed retry is visibly a retry that ran, not a click that did nothing.
  const [catalogRetrying, setCatalogRetrying] = useState(false)
  const retryCatalog = async () => {
    setCatalogRetrying(true)
    try {
      if (await loadCustomThemes()) {
        setInstallRefreshFailed(false)
        const slug = installedUnlistedSlugRef.current
        installedUnlistedSlugRef.current = null
        if (slug) setColorTheme(`custom-${slug}` as ColorTheme)
      }
    } finally { setCatalogRetrying(false) }
  }
  // Phase for the install status indicator: fetching (api.installTheme in
  // flight) → applying (auto-selecting the freshly installed theme).
  const [installPhase, setInstallPhase] = useState<'fetching' | 'applying' | null>(null)
  // Something to install: a chosen zip, or a typed/picked location.
  const installReady = installType === 'upload' ? !!installFile : !!installValue.trim()

  // Browse… for a local theme folder. Only the desktop shell can open the
  // OS-native folder chooser (a browser tab cannot read real paths), so the
  // button shows only once the shell confirms a pick can work on this machine.
  // The chosen folder just fills the field: it is validated by the same
  // install call as a typed path, and the user still presses Install.
  const [nativePickReady, setNativePickReady] = useState(false)
  const [nativePickBusy, setNativePickBusy] = useState(false)
  useEffect(() => {
    if (installType !== 'local' || !hasNativeFolderPicker()) return
    let live = true
    canPickFolderNatively().then(ok => { if (live) setNativePickReady(ok) })
    return () => { live = false }
  }, [installType])
  const browseThemeFolder = async () => {
    if (nativePickBusy || installBusy) return
    setNativePickBusy(true)
    setInstallError(null)
    try {
      const result = await pickFolderNatively()
      if (result.status === 'picked') setInstallValue(result.path)
      else if (result.status === 'failed') setInstallError(i18nT('pages.settings.displayPanel.browse_theme_folder_failed'))
    } finally {
      setNativePickBusy(false)
    }
  }

  const handleInstall = async () => {
    const v = installValue.trim()
    const file = installType === 'upload' ? installFile : null
    if ((installType === 'upload' ? !file : !v) || installBusy) return
    setInstallBusy(true)
    setInstallError(null)
    // A new attempt owns the notices: the previous attempt's stale-list state
    // is replaced by this one's outcome.
    setInstallRefreshFailed(false)
    installedUnlistedSlugRef.current = null
    setInstallPhase('fetching')
    try {
      const res = file
        ? await api.installThemeZip(file)
        : await api.installTheme(
            installType === 'github'
              ? ({ type: 'github', url: v } as const)
              : ({ type: 'local', path: v } as const),
          )
      if (!res?.ok) {
        setInstallError(res?.error || i18nT('pages.settings.displayPanel.install_failed'))
        return
      }
      setInstallPhase('applying')
      // Select only once the catalog carries the new pack: selecting a slug the
      // catalog lacks is read by self-repair as dangling and reset. On a failed
      // refresh the pack is installed but not yet listed; the failure is the
      // catalog query's to report (`customThemesLoadError` -> the
      // `installed_themes_refresh_failed` notice under the picker), and the
      // user picks the pack from the list once it is current.
      const refreshed = await loadCustomThemes()
      if (refreshed && res.slug) {
        setColorTheme(`custom-${res.slug}` as ColorTheme)
      } else if (!refreshed) {
        // The install landed but the list refresh did not: the picker's notice
        // says so at once (it keys on this state, not only on a SETTLED catalog
        // error, which the invalidated refetch may take a retry to reach) and
        // carries the Retry.
        setInstallRefreshFailed(true)
        installedUnlistedSlugRef.current = res.slug ?? null
      }
      setInstallValue('')
      setInstallFile(null)
      if (installFileInputRef.current) installFileInputRef.current.value = ''
    } catch (e) {
      setInstallError(e instanceof Error ? e.message : i18nT('pages.settings.displayPanel.install_failed'))
    } finally {
      setInstallBusy(false)
      setInstallPhase(null)
    }
  }

  // The shell field (terminal pane) and the recency-tint stepper (sidebar pane)
  // are both disabled while this query is not successful. The notice rides the
  // SubNav banner slot so a failed read explains the greyed control on whichever
  // pane the rail opens, instead of sitting in one unmounted case.
  const configBanner = mcQ.isError ? (
    // No hand-off: this is a config READ failure carrying its own Retry, and
    // showing it discards nothing — the `shellDraft` and `installValue` drafts
    // on the panes below stay put, so an ErrorNotice hand-off would only risk
    // navigating those unsaved values away.
    <ErrorNotice
      className="mb-2 animate-rise"
      message={i18nT('pages.settings.displayPanel.config_load_failed')}
    />
  ) : null

  const railItems: SubNavItem[] = [
    { key: 'view', label: i18nT('pages.settings.displayPanel.view'), icon: <Eye size={16} /> },
    { key: 'zoom', label: i18nT('pages.settings.displayPanel.zoom_font'), icon: <Type size={16} /> },
    { key: 'terminal', label: i18nT('pages.settings.displayPanel.terminal'), icon: <SquareTerminal size={16} /> },
    { key: 'remote-editor', label: i18nT('pages.settings.displayPanel.remote_editor'), icon: <FileCode size={16} /> },
    { key: 'theme', label: i18nT('pages.settings.displayPanel.theme'), icon: <Palette size={16} /> },
    { key: 'sidebar', label: i18nT('pages.settings.displayPanel.sidebar_colors'), icon: <PanelLeft size={16} /> },
  ]

  return (
    <SettingsSubNav
      items={railItems}
      basePath={basePath}
      guideTargetPrefix="settings.sub.display."
      railWidth={220}
      listLabel={i18nT('settings.tabs.display.label')}
      banner={configBanner}
    >
      {active => {
        switch (active) {

        case 'view':
          return (
      <>
      <SettingsSection title={i18nT('pages.settings.displayPanel.view')}>
        <SettingsCard>
          {/* Options are built from SUPPORTED_LANGUAGES, so shipping a new
              language needs no change here. The Auto entry names what the host's
              own preferences resolve to ("Auto — 简体中文"), so the user can see
              what picking Auto gets them. The suffix comes from `detected`, not
              the active language, so it shows what the host asks for instead of
              echoing the current selection.

              The label is plain "Auto", NOT "Auto (follow browser)": in the
              desktop app there is no browser preference to follow — the locale
              comes from the OS — so the resolved language after the em dash is
              what answers the question, on every surface. */}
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
              the picker preserves the user's choice. Keep that mismatch visible
              until a later switch succeeds. Persistence can fail independently,
              so each active failure keeps its own notice. Neither offers a
              hand-off: navigating away would discard `shellDraft` or
              `installValue` further down this panel when either contains
              unsaved input. */}
          {langCatalogFailed && (
            <ErrorNotice
              variant="inline"
              message={i18nT('settings.display.language.catalog_failed')}
            />
          )}
          {langSyncFailed && (
            <ErrorNotice
              variant="inline"
              message={i18nT('settings.display.language.sync_failed')}
            />
          )}
          <SettingsButtonGroup label={i18nT('pages.settings.displayPanel.interface')} hint={i18nT('pages.settings.displayPanel.chat_bubbles_or_cli_style_line_by_line_output')} value={uiMode}
            options={[
              { value: 'chat', label: i18nT('pages.settings.displayPanel.interface_chat') },
              { value: 'cli', label: 'CLI' },
            ]}
            onChange={v => setUIMode(v as 'chat' | 'cli')} />
          <TouchLayoutSetting />
          {/* The translucent panels (the Liquid Glass primitive: the message
              box, the chips, the Settings search capsule, the list search
              fields, the notification panes) are opt-in. Off (the default)
              they are solid cards -- the same rules the app applies under the
              OS's own reduced-transparency setting, so the two paths cannot
              look different. On, they render as frosted glass over whatever
              scrolls under them. Browser-local, like the font family: it is
              about how this screen renders, so it sits with the other
              how-the-UI-draws choices (interface style) rather than with the
              theme catalog. The preview under the row is the real Glass
              primitive over a skeleton transcript, so it follows the switch
              live and shows what the setting changes before the user leaves
              Settings. */}
          {/* The switch and its preview are one row, so the preview sits inside
              the row's inset instead of running to the box edges. */}
          <div>
            <SettingsToggle
              label={i18nT('pages.settings.displayPanel.translucent_panels')}
              hint={i18nT('pages.settings.displayPanel.translucent_panels_desc')}
              checked={liquidGlass}
              onChange={setLiquidGlass}
            />
            <TranslucentPanelsPreview placeholder={i18nT('components.chatInput.message_placeholder', { bot: botName })} />
          </div>
          {/* The top bar's search box, on by default. Browser-local like the
              switch above, because it is about how much room this window gives
              the top bar: off, the box's centre track goes to the controls on
              either side (`.topbar-no-search`), so the CPU/MEM/DSK readouts stay
              inline in narrower windows. The search shortcut does not read it. */}
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.show_topbar_search')}
            hint={i18nT('pages.settings.displayPanel.show_topbar_search_desc')}
            checked={topbarSearch}
            onChange={setTopbarSearch}
          />
          {/* Per device and off by default: an existing install keeps opening
              at Sessions until its owner turns this on. A browser tab always
              opens the URL typed, so the row shows only in the installed app. */}
          {standaloneApp && (
            <SettingsToggle
              label={i18nT('pages.settings.displayPanel.reopen_last_page')}
              hint={i18nT('pages.settings.displayPanel.reopen_last_page_desc')}
              checked={reopenLastPage}
              onChange={setReopenLastPage}
            />
          )}
          {/* Per browser and off by default. Chrome and Firefox do not tell a
              page how macOS Natural scrolling is set, so with it off the
              side-panel swipe runs backwards there until this is on. Hidden in
              the desktop app on macOS, whose shell reports the setting. */}
          {!shellKnowsNaturalScrolling && (
            <SettingsToggle
              label={i18nT('pages.settings.displayPanel.reverse_trackpad_swipe')}
              hint={i18nT('pages.settings.displayPanel.reverse_trackpad_swipe_desc')}
              checked={reverseTrackpadSwipe}
              onChange={setReverseTrackpadSwipe}
            />
          )}
          {/* Saved in config.json, unlike the switch above: it decides which surface
              the shortcut opens for this crew, on every browser. */}
          <SettingsToggle
            configKey="dashboard.command_bar_enabled"
            label={i18nT('pages.settings.displayPanel.command_bar')}
            description={i18nT('pages.settings.displayPanel.command_bar_desc')}
            checked={shownCommandBar}
            onChange={v => commandBarMut.mutate(v)}
            disabled={commandBarMut.isPending || !mcQ.isSuccess}
          />
          {/* No hand-off: `shellDraft` and `installValue` are unsaved local drafts
              on this panel that navigation would discard. */}
          <ErrorNotice message={commandBarError} variant="inline" />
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
          {/* No hand-off: `shellDraft` and `installValue` are unsaved local drafts
              on this panel that navigation would discard. */}
          <ErrorNotice message={milestonesError} variant="inline" />
          <TaskRunnerSetting />
          {/* Per browser, unlike its neighbours: off takes only the Discover row
              off the rails, and Search Everywhere still lists Discover. */}
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.show_discover')}
            hint={i18nT('pages.settings.displayPanel.show_discover_hint')}
            checked={!discoverHidden}
            onChange={on => { if (on === discoverHidden) toggleAppNavHidden(BUILTIN_SURFACE_NAV.apps.navId) }}
          />
          <ChannelsSetting />
        </SettingsCard>
      </SettingsSection>
      {/* Desktop app only: shown once the main process answers for the main
          window's dashboard (useCloseAction, useTrayIcon, useMinimizeToTray),
          local or remote gateway. */}
      {closeActionSupported && (
        <SettingsSection title={i18nT('pages.settings.displayPanel.desktop_app')}>
          <SettingsCard>
            <SettingsToggle
              settingId="display.keep-running-in-the-background-after-closing-the-window"
              label={i18nT('pages.settings.displayPanel.keep_running_when_window_closed')}
              hint={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_desc')}
              checked={closeAction === 'background'}
              disabled={closeActionPending}
              onChange={on => setCloseAction(on ? 'background' : 'quit')}
            />
            {/* No hand-off: navigating away would discard `shellDraft` or
                `installValue` further down this panel. The switch already
                shows the unchanged value, so toggling again is the retry. */}
            {closeActionFailed && (
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')}
              />
            )}
            {trayIconSupported && (
              <SettingsToggle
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
            {/* No hand-off, for the same drafts as the close row above. */}
            {trayIconFailed && (
              <ErrorNotice
                variant="inline"
                message={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')}
              />
            )}
            {minimizeToTrayOffered && (
              <SettingsToggle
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
            {/* No hand-off, for the same drafts as the close row above. */}
            {minimizeToTrayFailed && (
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

        case 'zoom':
          return (
      <SettingsSection title={i18nT('pages.settings.displayPanel.zoom_font')}>
        <SettingsCard>
          {zoomSupported ? (
            <SettingsStepper label={i18nT('pages.settings.displayPanel.zoom_level')} hint={i18nT('pages.settings.displayPanel.native_window_zoom_tip', { mod: modKey })} value={zoom} suffix="%" onIncrement={zoomIn} onDecrement={zoomOut} onSet={setZoom} min={50} max={300} />
          ) : (
            <div className="flex items-center justify-between gap-4 py-1.5">
              <div className="flex flex-col gap-0.5">
                <span className="text-[13px] font-semibold text-text">{i18nT('pages.settings.displayPanel.zoom_level')}</span>
                <span className="text-[12px] text-muted">{i18nT('pages.settings.displayPanel.use_your_browser_s_zoom_your_browser_remembers_i')}</span>
              </div>
              <span className="flex items-center gap-1 text-[12px] text-muted whitespace-nowrap">
                <kbd className="px-1.5 py-0.5 rounded border border-border bg-bg-elevated text-text font-mono text-[11px]">{modKey}</kbd>
                <kbd className="px-1.5 py-0.5 rounded border border-border bg-bg-elevated text-text font-mono text-[11px]">+</kbd>
                <span>/</span>
                <kbd className="px-1.5 py-0.5 rounded border border-border bg-bg-elevated text-text font-mono text-[11px]">−</kbd>
              </span>
            </div>
          )}
          {/* Discoverability only, and deliberately not a control. Font size
              belongs to the Electron shell, and the renderer has no bridge to
              it: the one review deleted for having no consumer would have to
              come back as a write channel on this surface, which is a security
              review this change does not need. So this line says where the
              ladder is and how it differs from the zoom above it. Gated on
              isElectron because a browser tab has no View menu to point at. */}
          {isElectron && (
            <div className="py-1.5">
              <span className="text-[12px] text-muted">
                {i18nT('pages.settings.displayPanel.content_text_size_tip')}
              </span>
            </div>
          )}
          <SettingsButtonGroup label={i18nT('pages.settings.displayPanel.font_family')} hint={i18nT('pages.settings.displayPanel.ui_font_family_for_the_dashboard_code_font_follo')} value={family}
            options={FONT_FAMILY_OPTIONS.map(o => ({ value: o.value, label: o.labelKey ? i18nT(o.labelKey) : o.label! }))}
            onChange={v => setFontFamily(v as FontFamily)} />
          {/* Only when "Custom" is picked above: choose ANY installed family for
              --font-body app-wide (chat, titles and folders inherit it). Same
              browser-side detection as the terminal picker; a Nerd Font renders
              its glyphs and index.css turns on ligatures while Custom is active.
              Empty = nothing chosen yet, and useZoom falls back to the Sans stack. */}
          {family === 'custom' && (
            <>
            <SettingsCombobox
              label={i18nT('pages.settings.displayPanel.custom_font_family')}
              hint={i18nT('pages.settings.displayPanel.custom_font_family_desc')}
              value={customFontFamily}
              options={customFontOptions}
              onChange={setCustomFontFamily}
              triggerFallback={customFontFamily || i18nT('pages.settings.displayPanel.custom_font_choose')}
              searchPlaceholder={i18nT('pages.settings.displayPanel.custom_font_search')}
              customValueOption={typed => (isFontInstalled(typed)
                ? {
                  label: i18nT('pages.settings.displayPanel.custom_font_use_typed', { value: typed }),
                  ...customFontPreview(typed),
                }
                : {
                  label: i18nT('pages.settings.displayPanel.custom_font_use_typed', { value: typed }),
                  sublabel: i18nT('pages.settings.displayPanel.custom_font_not_detected'),
                })}
              action={customFontAccessSupported
                ? { label: i18nT('pages.settings.displayPanel.custom_font_detect'), onSelect: enumerateCustomFonts }
                : undefined}
              actionStatus={customFontDetectStatus}
            />
            {/* A denied Local Font Access permission surfaces here, not as a
                muted status line. askAgent ON: the Custom font value persists
                live on change and the typed free-text path stays available, so
                there is no unsaved draft to lose — the hand-off may navigate to
                chat freely. */}
            <ErrorNotice message={customFontDetectError} variant="inline" askAgent />
            {/* Ligatures are the reason many pick a coding font here, so default
                on — but a programming font's =>/!= ligatures are divisive, so this
                turns them off without leaving Custom. Only shown in Custom mode. */}
            <SettingsToggle
              label={i18nT('pages.settings.displayPanel.custom_font_ligatures')}
              hint={i18nT('pages.settings.displayPanel.custom_font_ligatures_desc')}
              checked={customFontLigatures}
              onChange={setCustomFontLigatures}
            />
            </>
          )}
        </SettingsCard>
      </SettingsSection>
          )

        case 'terminal':
          return (
      <SettingsSection title={i18nT('pages.settings.displayPanel.terminal')}>
        <SettingsCard>
          {!embed && viewerIsOwner && (
            <>
              <SettingsToggle
                label={i18nT('pages.settings.displayPanel.terminal_enabled')}
                description={i18nT('pages.settings.displayPanel.terminal_enabled_desc')}
                checked={shownTerminalEnabled}
                onChange={v => { if (v) terminalEnabledMut.mutate(true); else void askToDisableTerminal() }}
                disabled={!mcQ.isSuccess || terminalEnabledMut.isPending || terminalLocked}
                describedBy={terminalLocked ? TERMINAL_LOCKED_NOTE_ID : undefined}
                configKey="dashboard.terminal.enabled"
              />
              {terminalLocked && (
                <div id={TERMINAL_LOCKED_NOTE_ID} className="flex items-center gap-2 text-[12px] text-muted" data-testid="terminal-locked-note">
                  <LockedByPolicyBadge />
                  <span>{i18nT('components.lockedByPolicyBadge.tooltip')}</span>
                </div>
              )}
              {/* No hand-off: `shellDraft` and `installValue` further down this
                  panel are unsaved local state, and the hand-off's navigation
                  unmounts the whole panel with them. */}
              <ErrorNotice message={terminalEnabledError} variant="inline" />
              <Modal
                open={disableConfirm !== null}
                onClose={() => setDisableConfirm(null)}
                title={i18nT('pages.settings.displayPanel.terminal_disable_confirm_title')}
                maxWidth={480}
                footer={(
                  <>
                    <Btn type="button" onClick={() => setDisableConfirm(null)}>
                      {i18nT('components.confirmDialog.cancel')}
                    </Btn>
                    <Btn type="button" danger onClick={() => { setDisableConfirm(null); terminalEnabledMut.mutate(false) }}>
                      {i18nT('pages.settings.displayPanel.terminal_disable_confirm_ok')}
                    </Btn>
                  </>
                )}
              >
                <p className="text-[13px] text-text m-0">
                  {disableConfirm?.count === null
                    ? i18nT('pages.settings.displayPanel.terminal_disable_confirm_body_unknown')
                    : i18nT('pages.settings.displayPanel.terminal_disable_confirm_body', { count: disableConfirm?.count ?? 0 })}
                </p>
              </Modal>
            </>
          )}
          {/* Detected families, not free text alone: the fonts that matter are the
              ones installed on the machine RENDERING the terminal, which is the
              browser's machine — xterm rasterizes client-side while the pty lives on
              the gateway host, so a host-side enumeration would list the wrong
              computer whenever the dashboard is reached over a tunnel. Hence probing
              in the browser (see useFontOptions), with the typed value still
              committable because the probe can only confirm names it is handed.
              resolveTerminalFontFamily quotes multi-word names and appends a
              monospace fallback, and the change is pushed live onto open terminals
              by CliPanel's font subscription. */}
          <SettingsCombobox
            label={i18nT('pages.settings.displayPanel.terminal_font_family')}
            hint={i18nT('pages.settings.displayPanel.terminal_font_family_desc')}
            value={termFont.fontFamily}
            options={fontOptions}
            onChange={setTerminalFontFamily}
            triggerFallback={termFont.fontFamily || i18nT('pages.settings.displayPanel.terminal_font_default')}
            searchPlaceholder={i18nT('pages.settings.displayPanel.terminal_font_search')}
            customValueOption={typed => (isFontInstalled(typed)
              ? {
                label: i18nT('pages.settings.displayPanel.terminal_font_use_typed', { value: typed }),
                ...fontPreview(typed),
              }
              // No preview for a name that did not resolve. Styling the sample
              // with an uninstalled family renders it in the fallback, which is
              // indistinguishable from a confirmed font — the row would quietly
              // confirm a typo, which is the failure this picker exists to end.
              // Still committable: the family may be installed later, or on
              // another machine this preference is not synced to.
              : {
                label: i18nT('pages.settings.displayPanel.terminal_font_use_typed', { value: typed }),
                sublabel: i18nT('pages.settings.displayPanel.terminal_font_not_detected'),
              })}
            action={fontAccessSupported
              ? { label: i18nT('pages.settings.displayPanel.terminal_font_detect'), onSelect: enumerateFonts }
              : undefined}
            actionStatus={fontDetectStatus}
          />
          <SettingsStepper
            label={i18nT('pages.settings.displayPanel.terminal_font_size')}
            hint={i18nT('pages.settings.displayPanel.terminal_font_size_desc')}
            value={termFont.fontSize}
            onIncrement={() => setTerminalFontSize(termFont.fontSize + 1)}
            onDecrement={() => setTerminalFontSize(termFont.fontSize - 1)}
            onReset={() => setTerminalFontSize(DEFAULT_TERMINAL_FONT_SIZE)}
          />
          {/* Cursor shape — a per-client xterm render option (not a host
              setting), so it rides the same localStorage store as the font
              above and CliPanel's font subscription repaints every open
              terminal when it changes. Defaults to block so no one's terminal
              changes unless they ask; bar and underline are the thin cursors
              the request wanted and most editors use. The option labels are a
              literal key per branch, never an assembled one, so the catalog
              reference scanner can see each. */}
          <SettingsButtonGroup
            label={i18nT('pages.settings.displayPanel.terminal_cursor_style')}
            hint={i18nT('pages.settings.displayPanel.terminal_cursor_style_desc')}
            value={termFont.cursorStyle}
            options={TERMINAL_CURSOR_STYLES.map(style => ({
              value: style,
              label:
                style === 'block'
                  ? i18nT('pages.settings.displayPanel.terminal_cursor_style_block')
                  : style === 'bar'
                    ? i18nT('pages.settings.displayPanel.terminal_cursor_style_bar')
                    : i18nT('pages.settings.displayPanel.terminal_cursor_style_underline'),
            }))}
            onChange={v => setTerminalCursorStyle(v as (typeof TERMINAL_CURSOR_STYLES)[number])}
          />
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.terminal_copy_on_select')}
            hint={i18nT('pages.settings.displayPanel.terminal_copy_on_select_desc')}
            checked={termFont.copyOnSelect}
            onChange={setTerminalCopyOnSelect}
          />
          {/* Not on macOS: Cmd+C and Cmd+V already copy and paste there, and
              Ctrl+C stays the shell's interrupt. */}
          {!isMac && (
            <SettingsToggle
              label={i18nT('pages.settings.displayPanel.terminal_ctrl_copy_paste')}
              hint={i18nT('pages.settings.displayPanel.terminal_ctrl_copy_paste_desc')}
              checked={termFont.ctrlCopyPaste}
              onChange={setTerminalCtrlCopyPaste}
            />
          )}
          {/* Free text with commit-on-blur, mirroring the font field above: the
              gateway host's installed shells cannot be enumerated from the
              browser (reading /etc/shells is host-side and absent on some
              systems), so the user names the shell and the backend validates
              it is an executable before persisting. No placeholder: a raw
              path is Latin the en-XA render gate flags, and it is not
              translatable copy — the description carries the guidance. */}
          {/* Disabled while the save is in flight: a slow PATCH's onSuccess
              clears the draft, and text typed in the meantime would vanish
              with it. Locking the field for the round-trip makes that
              interleaving unrepresentable (same pattern as SttSettings). */}
          <SettingsInput
            label={i18nT('pages.settings.displayPanel.terminal_shell')}
            description={i18nT('pages.settings.displayPanel.terminal_shell_desc')}
            hint={i18nT('pages.settings.displayPanel.terminal_shell_hint')}
            value={shellDraft ?? shownShell}
            onChange={setShellDraft}
            onBlur={commitShell}
            disabled={shellMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.terminal.shell"
            aria-label={i18nT('pages.settings.displayPanel.terminal_shell')}
          />
          {/* No hand-off: shellDraft (terminal shell path) is uncommitted —
              a rejected path stays in the field for the user to fix, and the
              hand-off would navigate away from it. */}
          <ErrorNotice message={shellError} variant="inline" />
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.terminal_completion')}
            hint={i18nT('pages.settings.displayPanel.terminal_completion_desc')}
            description={completionUnavailable ? i18nT('pages.settings.displayPanel.terminal_completion_unavailable_windows') : undefined}
            checked={!completionUnavailable && shownCompletion}
            onChange={v => completionMut.mutate(v)}
            disabled={!mcQ.isSuccess || completionUnavailable}
            configKey="dashboard.terminal.completion.enabled"
          />
          {/* No hand-off: the toggle itself has no draft (it saves on click),
              but `shellDraft` above and `installValue` further down this panel
              are unsaved local state, and the hand-off's navigation unmounts
              the whole panel with them. Same rule as the language notice. */}
          <ErrorNotice message={completionError} variant="inline" />
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.terminal_reuse_current')}
            description={i18nT('pages.settings.displayPanel.terminal_reuse_current_desc_summary')} hint={i18nT('pages.settings.displayPanel.terminal_reuse_current_desc')}
            checked={shownReuseCurrent}
            onChange={v => reuseCurrentMut.mutate(v)}
            disabled={reuseCurrentMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.terminal.reuse_current"
          />
          {/* No hand-off: same unsaved-draft reason as the completion toggle
              above — `shellDraft` and `installValue` on this panel would be
              discarded by the hand-off's navigation. */}
          <ErrorNotice message={reuseCurrentError} variant="inline" />
          {showExternalAppPicker && (
            <>
              <SettingsSelect
                label={i18nT('pages.settings.displayPanel.terminal_external_app')}
                description={
                  externalAppsQ.isSuccess && externalApps.length === 0
                    ? i18nT('pages.settings.displayPanel.terminal_external_app_none_found')
                    : i18nT('pages.settings.displayPanel.terminal_external_app_desc')
                }
                value={pickedExternalApp}
                options={['', ...externalApps.map(a => a.id)]}
                optionLabels={[i18nT('pages.settings.displayPanel.terminal_external_app_none'), ...externalApps.map(a => a.label)]}
                onChange={v => externalAppMut.mutate(v)}
                disabled={
                  externalAppMut.isPending
                  || !mcQ.isSuccess
                  || !externalAppsQ.isSuccess
                  || (externalApps.length === 0 && pickedExternalApp === '')
                }
                configKey="dashboard.terminal.external_app"
              />
              {/* No hand-off: same unsaved-draft reason as the toggles above. */}
              <ErrorNotice message={externalAppError} variant="inline" />
              {/* A failed detection is reported, never shown as "nothing
                  installed", and carries its own Retry (as the Files tab's
                  notice for the same check does) so it is not a dead end.
                  No hand-off: same unsaved-draft reason. */}
              {externalAppsQ.isError && (
                <div className="flex items-center gap-3">
                  <ErrorNotice
                    message={i18nT('pages.settings.displayPanel.terminal_external_app_detect_failed')}
                    variant="inline"
                    testId="settings-external-terminal-detect-error"
                  />
                  <Btn
                    type="button"
                    disabled={externalAppsQ.isFetching}
                    aria-busy={externalAppsQ.isFetching || undefined}
                    onClick={() => { void externalAppsQ.refetch() }}
                  >
                    {i18nT('pages.settings.displayPanel.terminal_external_app_detect_retry')}
                  </Btn>
                </div>
              )}
            </>
          )}
        </SettingsCard>
      </SettingsSection>
          )

        case 'remote-editor':
          return (
      <SettingsSection title={i18nT('pages.settings.displayPanel.remote_editor')}>
        <SettingsCard>
          <SettingsSelect
            label={i18nT('pages.settings.displayPanel.remote_editor_editor')}
            description={i18nT('pages.settings.displayPanel.remote_editor_editor_desc')}
            value={shownRemoteEditor}
            options={['', ...Object.keys(REMOTE_EDITORS)]}
            optionLabels={[i18nT('pages.settings.displayPanel.remote_editor_off'), ...Object.values(REMOTE_EDITORS)]}
            onChange={v => remoteEditorMut.mutate(v)}
            disabled={remoteEditorMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.remote_editor.editor"
          />
          {/* No hand-off: `remoteHostDraft` below is unsaved local state the
              hand-off's navigation would discard. */}
          <ErrorNotice message={remoteEditorError} variant="inline" />
          <SettingsInput
            label={i18nT('pages.settings.displayPanel.remote_editor_host')}
            description={i18nT('pages.settings.displayPanel.remote_editor_host_desc')}
            value={remoteHostDraft ?? shownRemoteHost}
            placeholder={i18nT('pages.settings.displayPanel.remote_editor_host_placeholder')}
            onChange={v => {
              setRemoteHostSaved(false)
              setRemoteHostDraft(v)
            }}
            onBlur={commitRemoteHost}
            disabled={remoteHostMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.remote_editor.host"
            aria-label={i18nT('pages.settings.displayPanel.remote_editor_host')}
          />
          {/* No hand-off: a refused host stays in the field to fix. */}
          <ErrorNotice message={remoteHostError} variant="inline" />
          {remoteHostSaved && !remoteHostError && (
            <span role="status" className="text-[12px] text-muted">
              {i18nT('pages.settings.displayPanel.remote_editor_host_saved')}
            </span>
          )}
        </SettingsCard>
      </SettingsSection>
          )

        case 'theme':
          return (
      <>
      <SettingsSection title={i18nT('pages.settings.displayPanel.theme')}>
        <SettingsCard>
          <div className="flex items-center gap-2">
            <div className="flex-1 min-w-0">
              <SettingsSelect label={i18nT('pages.settings.displayPanel.theme')} hint={i18nT('pages.settings.displayPanel.select_a_theme_for_the_dashboard')} value={colorTheme}
                options={allThemes.map(t => t.value)} optionLabels={allThemes.map(t => t.label)}
                onChange={v => setColorTheme(v as ColorTheme)} />
            </div>
            {themeSwitching && <StatusIndicator label={i18nT('pages.settings.displayPanel.applying')} />}
          </div>
          <ThemeExperienceSettings colorTheme={colorTheme} customThemeDataMap={customThemeDataMap} />
          {/* The installed-theme catalog failed to load (gateway still booting,
              tunnel error): without this the picker just lacks the installed
              rows and the selected theme renders unstyled with no reason on
              screen. The provider keeps retrying; this reports the wait.
              No hand-off: `installValue` (the GitHub URL / local path below) may
              be half-typed, and the hand-off's navigation would discard it. */}
          {(customThemesLoadError || installRefreshFailed) && (
            <div className="flex items-center gap-3">
              <ErrorNotice
                variant="inline"
                message={i18nT(
                  installRefreshFailed
                    ? 'pages.settings.displayPanel.installed_themes_refresh_failed_after_install'
                    : customThemesLoaded
                      ? 'pages.settings.displayPanel.installed_themes_refresh_failed'
                      : 'pages.settings.displayPanel.installed_themes_load_failed',
                )}
              />
              {/* A settled refetch failure does not retry on its own (the boot
                  loop does, hence no button while nothing has loaded), so the
                  notice carries the retry rather than being a dead end. */}
              {(customThemesLoaded || installRefreshFailed) && (
                <Btn
                  type="button"
                  disabled={catalogRetrying}
                  aria-busy={catalogRetrying || undefined}
                  onClick={() => { void retryCatalog() }}
                >
                  {i18nT(catalogRetrying
                    ? 'pages.settings.displayPanel.retrying_theme_list'
                    : 'pages.settings.displayPanel.retry_theme_list')}
                </Btn>
              )}
            </div>
          )}
          {/* Surface scoper-dropped overrides.css rules for the ACTIVE
              theme. The slug guard is belt-and-braces for the switch race — the
              provider clears the report on theme change, but a stale report must
              never be attributed to the wrong pack. */}
          {overridesDropReport && colorTheme === `custom-${overridesDropReport.slug}` && (
            <ThemeDroppedRulesNotice report={overridesDropReport} />
          )}
          {/* The active custom theme's detail fetch failed AND no last good
              detail is in the map, so its variables and branding are not on
              screen: say so and name the way out instead of leaving the picker
              showing a theme that is not applied. `installedThemeLoadFailed` is
              derived by the provider (listed pack, detail absent from the map),
              so a failed reload with the render-cache seed still applied keeps
              the screen themed and gets no notice. Two copies: an installed pack
              can be reinstalled; an editor-created pack has no install source,
              so it is told to edit or pick another. The flag is the provider's
              trigger only; the rejection is never shown. No hand-off:
              the `shellDraft` and `installValue` fields further down this panel
              are unsaved local state, and the navigation unmounts the panel. */}
          {showThemeLoadError && (
            <ErrorNotice
              message={isInstalledTheme
                ? i18nT('pages.settings.displayPanel.installed_theme_could_not_be_loaded')
                : i18nT('pages.settings.displayPanel.custom_theme_could_not_be_loaded')}
            />
          )}
          <SettingsButtonGroup label={i18nT('pages.settings.displayPanel.mode')} hint={i18nT('pages.settings.displayPanel.light_or_dark_appearance_for_the_dashboard')} value={preference}
            options={[
              { value: 'system', label: i18nT('pages.settings.displayPanel.theme_mode_auto'), icon: <Monitor className="w-3.5 h-3.5" /> },
              { value: 'light', label: i18nT('pages.settings.displayPanel.theme_mode_light'), icon: <Sun className="w-3.5 h-3.5" /> },
              { value: 'dark', label: i18nT('pages.settings.displayPanel.theme_mode_dark'), icon: <Moon className="w-3.5 h-3.5" /> },
              { value: 'schedule', label: i18nT('pages.settings.displayPanel.theme_mode_scheduled'), icon: <Clock className="w-3.5 h-3.5" /> },
            ]}
            onChange={v => setTheme(v as ModePreference)} />
          {preference === 'schedule' && (
            <>
              <ThemeScheduleMethodSetting />
              <SettingsInput type="time" label={sunDecides ? i18nT('pages.settings.displayPanel.theme_schedule_light_from_fallback') : i18nT('pages.settings.displayPanel.theme_schedule_light_from')}
                hint={sunDecides ? i18nT('pages.settings.displayPanel.theme_schedule_fixed_fallback_hint') : i18nT('pages.settings.displayPanel.theme_schedule_light_from_hint')}
                value={scheduleDraft.light ?? schedule.light}
                onChange={light => setScheduleDraft(d => ({ ...d, light }))} onBlur={commitSchedule} configKey="dashboard.theme_schedule_light" />
              <SettingsInput type="time" label={sunDecides ? i18nT('pages.settings.displayPanel.theme_schedule_dark_from_fallback') : i18nT('pages.settings.displayPanel.theme_schedule_dark_from')}
                hint={sunDecides ? i18nT('pages.settings.displayPanel.theme_schedule_fixed_fallback_hint') : i18nT('pages.settings.displayPanel.theme_schedule_dark_from_hint')}
                value={scheduleDraft.dark ?? schedule.dark}
                onChange={dark => setScheduleDraft(d => ({ ...d, dark }))} onBlur={commitSchedule} configKey="dashboard.theme_schedule_dark" />
              {/* No hand-off: navigating away would discard `scheduleDraft`,
                  `shellDraft` or `installValue` on this panel. Leaving a time
                  field is the retry. */}
              {scheduleSaveFailed && (
                <ErrorNotice
                  variant="inline"
                  message={i18nT('pages.settings.displayPanel.theme_schedule_save_failed')}
                />
              )}
            </>
          )}

          {allThemes.filter(t => t.custom).length > 0 && (
            <div className="flex flex-col gap-1.5 pt-2">
              <span className="text-[12px] text-muted font-medium uppercase tracking-[.04em]">{i18nT('pages.settings.displayPanel.custom_installed_themes')}</span>
              {allThemes.filter(t => t.custom).map(t => (
                <div key={t.value} className="flex items-center justify-between px-3 py-2 rounded-md bg-bg-elevated border border-border">
                  <span className="text-[13px] text-text font-medium">{t.label}</span>
                  <div className="flex items-center gap-2">
                    {!t.installed && (
                      <button className="text-[13px] text-muted hover:text-text cursor-pointer bg-transparent border-none transition-colors" onClick={() => editor.openEditTheme(t.value.replace('custom-', ''))}>{i18nT('pages.settings.displayPanel.edit')}</button>
                    )}
                    <button className="text-[13px] text-muted hover:text-danger cursor-pointer bg-transparent border-none transition-colors" onClick={() => editor.handleDelete(t.value.replace('custom-', ''))}>{i18nT('pages.settings.displayPanel.delete')}</button>
                  </div>
                </div>
              ))}
            </div>
          )}
          <div className="pt-1">
            <button className="px-2.5 py-1 rounded-md text-[13px] font-medium border border-dashed border-border-strong text-muted hover:text-accent hover:border-accent cursor-pointer transition-all bg-transparent" onClick={editor.openNewTheme}>{i18nT('pages.settings.displayPanel.new_theme')}</button>
          </div>

          <div className="flex flex-col gap-1.5 pt-2">
            <span className="text-[12px] text-muted font-medium uppercase tracking-[.04em]">{i18nT('pages.settings.displayPanel.install_theme')}</span>
            <div className="flex items-center gap-2">
              {/* minWidth floors the trigger so the row does not reflow when the
                  value flips to the wider "Local folder" — the native select it
                  replaced sized itself to its widest option, and the location
                  input beside it is `flex-1`, so an auto-width trigger would
                  resize the input on every change. */}
              <SimpleSelect
                options={['github', 'local', 'upload']}
                optionLabels={[
                  i18nT('pages.settings.displayPanel.github'),
                  i18nT('pages.settings.displayPanel.local_folder'),
                  i18nT('pages.settings.displayPanel.zip_file'),
                ]}
                value={installType}
                onChange={v => setInstallType(v as 'github' | 'local' | 'upload')}
                aria-label={i18nT('pages.settings.displayPanel.theme_source')}
                style={{ minWidth: 140 }}
              />
              {/* The shared `Input`, not a hand-styled one: it carries the same
                  `px-3 py-2 text-sm bg-bg-elevated` recipe as the dropdown
                  trigger beside it, so the row's three controls line up. The
                  raw input this replaces ran `px-2.5 py-1.5 text-[13px] bg-bg`
                  and sat visibly shorter and darker than the picker. */}
              {installType === 'upload' ? (
                <>
                  {/* The native picker stays hidden: its unstyled "Choose File"
                      control does not match the row, so a Btn opens it and the
                      picked file's name stands where the location field was. */}
                  <input ref={installFileInputRef} type="file" accept=".zip,application/zip" hidden
                    aria-label={i18nT('pages.settings.displayPanel.choose_zip_file')}
                    data-testid="theme-zip-input"
                    onChange={e => setInstallFile(e.target.files?.[0] ?? null)} />
                  <Btn type="button" onClick={() => installFileInputRef.current?.click()}
                    className="min-w-0 flex-1 justify-start px-3 py-2 text-sm">
                    <span className="truncate">
                      {installFile ? installFile.name : i18nT('pages.settings.displayPanel.choose_zip_file')}
                    </span>
                  </Btn>
                </>
              ) : (
                <Input aria-label={i18nT('pages.settings.displayPanel.theme_source_location')} value={installValue}
                  onChange={e => setInstallValue(e.target.value)}
                  {...ime.bindEnter({ onEnter: () => handleInstall() })}
                  placeholder={installType === 'github' ? 'https://github.com/user/theme' : '/path/to/theme'}
                  className="min-w-0" />
              )}
              {installType === 'local' && nativePickReady && (
                <Btn type="button" onClick={browseThemeFolder} disabled={nativePickBusy || installBusy}
                  className="shrink-0 whitespace-nowrap px-3 py-2 text-sm">
                  <FolderOpen size={14} aria-hidden="true" />
                  {i18nT('pages.settings.displayPanel.browse_theme_folder')}
                </Btn>
              )}
              {/* Install turns primary once there is something to install (a
                  typed or picked path, or a chosen zip), so the next step after
                  Browse… reads as the action to take rather than a faint label. */}
              <Btn onClick={handleInstall}
                disabled={installBusy || !installReady}
                primary={installReady}
                aria-live="polite"
                className="shrink-0 px-3 py-2 text-sm">
                {installBusy && <StatusSpinner />}
                {installBusy ? (installPhase === 'applying' ? i18nT('pages.settings.displayPanel.applying') : i18nT('pages.settings.displayPanel.fetching')) : i18nT('pages.settings.displayPanel.install')}
              </Btn>
            </div>
            {/* No hand-off: installValue (the GitHub URL / local path just typed)
                or the picked .zip is still in place on failure — the user corrects
                it there, and navigating to the chat would discard it. */}
            <ErrorNotice message={installError} variant="inline" />
          </div>
        </SettingsCard>
      </SettingsSection>

      {/* The shared Modal owns the backdrop, Escape dismissal, the focus
          trap/restore, the scroll lock and the keyboard isolation the
          hand-rolled overlay lacked, and it portals to document.body so the
          editor still escapes the SettingsCard's card-glow stacking context.
          The panel rises from z-[49] to Modal's own z-[100]/[101] layer, which
          is what puts it above the floating theme-experience toggle instead of
          under it. The dialog keeps its accessible name from its own title.

          `guardAccidentalDismiss` is gated on the editor being dirty, because
          Escape dismissal is a path this conversion ADDS and `closeEditor`
          discards the draft unconditionally: on an untouched form both
          accidental exits still work (Escape is the capability the issue asks
          for), and once a name or a colour has been entered only the explicit
          exits — the header close button and the panel's own Cancel — close it.
          It is also held while the delete confirmation is open above it, so the
          Escape that cancels that confirmation does not close the editor too. */}
      <Modal
        open={editor.editorOpen}
        onClose={editor.closeEditor}
        title={editor.isEditing ? i18nT('pages.settings.displayPanel.edit_theme') : i18nT('pages.settings.displayPanel.create_theme')}
        maxWidth={672}
        guardAccidentalDismiss={editor.isDirty || editor.confirmingDelete}
      >
        <ThemeEditorPanel editor={editor} />
      </Modal>
      </>
          )

        case 'sidebar':
          return (
      <>
      <SettingsSection title={i18nT('pages.settings.displayPanel.sidebar_colors')}>
        <SettingsCard>
          <SettingsButtonGroup
            label={i18nT('pages.settings.displayPanel.palette')}
            hint={i18nT('pages.settings.displayPanel.choose_a_color_palette_for_your_sidebar_sessions')}
            value={paletteName}
            options={PALETTE_NAMES.map(p => ({ value: p, label: p === 'categorical' ? i18nT('pages.settings.displayPanel.palette_categorical') : p.charAt(0).toUpperCase() + p.slice(1) }))}
            onChange={v => dispatch(setSessionColorsPalette(v as PaletteName))}
          />
          <SettingsButtonGroup
            label={i18nT('pages.settings.displayPanel.intensity')}
            hint={i18nT('pages.settings.displayPanel.how_visible_the_color_tint_is_on_sidebar_rows')}
            value={intensity}
            options={INTENSITY_NAMES.map(n => ({ value: n, label: i18nT(INTENSITY_LABEL_KEYS[n]) }))}
            onChange={v => dispatch(setSessionColorsIntensity(v as IntensityName))}
          />
          <SettingsButtonGroup
            label={i18nT('pages.settings.displayPanel.display_mode')}
            hint={i18nT('pages.settings.displayPanel.how_the_session_color_is_applied_to_the_row')}
            value={colorMode}
            options={[{ value: 'tint', label: i18nT('pages.settings.displayPanel.color_mode_solid_tint') }, { value: 'gradient', label: i18nT('pages.settings.displayPanel.color_mode_gradient') }]}
            onChange={v => dispatch(setSessionColorsMode(v as SessionColorMode))}
          />
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.color_thread_header')}
            hint={i18nT('pages.settings.displayPanel.color_thread_header_hint')}
            checked={headerBand}
            onChange={v => dispatch(setSessionHeaderBand(v))}
          />
          <SettingsStepper
            label={i18nT('pages.settings.displayPanel.highlight_recent_sessions')}
            hint={i18nT('pages.settings.displayPanel.highlight_the_n_most_recently_active_sessions_wi')}
            value={shownTintCount}
            onIncrement={() => setTintCount(shownTintCount + 1)}
            onDecrement={() => setTintCount(shownTintCount - 1)}
            onReset={() => setTintCount(RECENT_TINT_COUNT)}
            disabled={!mcQ.isSuccess}
          />
          {/* Outside the stepper row so the row's own value/buttons stay the
              only things inside it. No hand-off: `shellDraft` and `installValue`
              share this panel and the navigation would unmount them. */}
          <ErrorNotice message={tintError} variant="inline" />
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.show_unread_dot')}
            checked={shownUnreadDot}
            onChange={v => unreadDotMut.mutate(v)}
            disabled={unreadDotMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.show_unread_dot"
          />
          {/* No hand-off: `shellDraft` and `installValue` are unsaved local drafts
              on this panel that navigation would discard. */}
          <ErrorNotice message={unreadDotError} variant="inline" />
          {/* Color swatches use raw buttons — circular color dots don't fit SettingsButtonGroup's text-button pattern */}
          <div className="flex flex-col gap-1.5 py-1.5" data-setting-label={i18nT('pages.settings.displayPanel.default_for_new_sessions')}>
            <span className="text-[13px] font-semibold text-text" id="display-default-session-color-label">{i18nT('pages.settings.displayPanel.default_for_new_sessions')}</span>
            <RadioChipGroup className="flex flex-wrap items-center gap-1.5" ariaLabelledBy="display-default-session-color-label">
              <button type="button" aria-label={i18nT('pages.settings.displayPanel.no_color')} {...radioChip(defaultColor === null)} className={`w-7 h-7 rounded-full border-2 cursor-pointer transition-transform hover:brightness-125 swatch-cue ${defaultColor === null ? 'border-accent scale-110' : 'border-border'}`} style={{ background: 'var(--bg-accent)', backgroundImage: 'linear-gradient(135deg, transparent 45%, var(--danger) 45%, var(--danger) 55%, transparent 55%)' }} onClick={() => dispatch(setSessionDefaultColor(null))} title={i18nT('pages.settings.displayPanel.no_color')} />
              {colors.map((c, i) => (
                <button type="button" key={i} aria-label={i18nT('pages.settings.displayPanel.color', { n: i + 1 })} {...radioChip(defaultSlot === i)} className={`w-7 h-7 rounded-full border-2 cursor-pointer transition-transform hover:brightness-125 swatch-cue ${defaultSlot === i ? 'border-accent scale-110' : 'border-border'}`} style={{ background: `linear-gradient(135deg, color-mix(in srgb, ${c} ${boost.activePct[i]}%, var(--bg-accent)) 50%, color-mix(in srgb, ${c} ${boost.idlePct[i]}%, var(--bg-accent)) 50%)` }} onClick={() => dispatch(setSessionDefaultColor(i))} title={i18nT('pages.settings.displayPanel.color', { n: i + 1 })} />
              ))}
              <button type="button" {...radioChip(defaultColor === 'auto')} className={`flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] font-medium cursor-pointer border transition-all ${defaultColor === 'auto' ? 'bg-accent-subtle text-accent border-accent' : 'bg-transparent text-muted border-border hover:border-border-strong hover:text-text'}`} onClick={() => dispatch(setSessionDefaultColor('auto'))}>{i18nT('pages.settings.displayPanel.auto')}</button>
            </RadioChipGroup>
          </div>
        </SettingsCard>
      </SettingsSection>
      {/* Not a color setting, so it has its own section, named with the
          "session cards" term the other card settings use. */}
      <SettingsSection title={i18nT('pages.settings.displayPanel.session_cards')}>
        <SettingsCard>
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.expand_linked_items')}
            hint={i18nT('pages.settings.displayPanel.expand_linked_items_desc')}
            checked={shownExpandLinks}
            onChange={v => expandLinksMut.mutate(v)}
            disabled={expandLinksMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.expand_linked_items"
          />
          {/* No hand-off: `shellDraft` and `installValue` are unsaved local drafts
              on this panel that navigation would discard. */}
          <ErrorNotice message={expandLinksError} variant="inline" />
        </SettingsCard>
      </SettingsSection>
      </>
          )

        default:
          return null
        }
      }}
    </SettingsSubNav>
  )
}
