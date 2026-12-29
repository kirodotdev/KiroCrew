/**
 * Settings ▸ Chat's dashboard-side server state: the `dashboardConfig` read, the
 * value its controls show and the two writes (a key patch, the default memory mode),
 * plus the Discovery page's Feature Tips and feature-video reads. `ChatPanel` calls
 * it once per render, after the optimistic overlay it reads and before its own
 * kirocrewConfig read.
 */
import { useRef } from 'react'
import { useQuery, useMutation, type QueryClient } from '@tanstack/react-query'
import type { DashboardConfig, MemoryMode } from '../chat/ChatSettings'
import { api, type FeatureVideoStatus } from '../../api/client'
import { useAppSelector } from '../../store'
import { serializeDefaultMemoryModeUpdate } from '../../api/queryClient'
import { i18nT } from '../../i18n/t'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import type { useOptimisticConfigPaths } from './useOptimisticConfigPaths'
import {
  FEATURE_VIDEO_POLL_MS, DEFAULT_MEMORY_MODE_PATH,
} from './chatPanelOptions'
import { apiErrorCode, saveFailureText } from '../../api/apiError'
import type { SessionFavorite } from '../../lib/sessionFavoritesWire'

type OptimisticOverlay = ReturnType<typeof useOptimisticConfigPaths>

/** Tries a favorites write makes before a save that keeps losing to others fails. */
const FAVORITES_SAVE_ATTEMPTS = 3
const isFavoritesConflict = (err: unknown) => apiErrorCode(err) === 'session_favorites_changed'

export function useChatPanelDashboard({
  qc, setPathSaveError, clearOwnPathError, overlay,
}: {
  qc: QueryClient
  setPathSaveError: (path: string, msg: string) => void
  clearOwnPathError: (path: string) => void
  overlay: OptimisticOverlay
}) {
  // Each favorites write, keyed by its patch: the list it was built on, whether
  // the editor that started it is still on screen to report its own failure (per
  // save, not one shared flag: an editor mounted after the save began never
  // heard of it), and whether a conflict is retried rather than reported.
  const favoriteSaves = useRef(new WeakMap<object, { base: SessionFavorite[], shown: () => boolean, retries: boolean }>())
  // ── Dashboard config (server-side) ──
  const dashQ = useQuery<DashboardConfig>({
    queryKey: ['dashboardConfig'],
    queryFn: fetchDashboardConfig,
  })
  // Shown config: the in-flight save when one is pending, else the server's.
  // Toggles both render this and BUILD THEIR PAYLOAD from it (setDash), so a
  // second toggle during a save carries the first one's value forward.
  const dashCfg = overlay.shown(
    'dashboardConfig',
    dashQ.data ?? { restore_sessions: false, restore_window_minutes: 30, merge_queued_messages: false, default_memory_mode: 'persistent' as const, new_chat_crew_mode: false, new_chat_previous_project: false, widget_density: 'more' as const, verbosity: 'answer_only' as const, preferred_language: '', quick_send: false, session_grid: false, tail_fork_enabled: false, fork_inherits_pin: true, link_previews: false, link_patterns: [], mcp_app_panel: false, auto_open_git_panel: false, side_panel_always_open: false, side_panel_pin_summary: false, auto_open_conductor_board: true, session_card_source_links: true, session_card_message_preview: true, folder_suggestions_enabled: true, folder_suggestions_auto_apply: false, project_tags_enabled: true, topic_tags_enabled: false, model_picker_hidden_models: [] },
  )
  const shownDefaultMemoryMode = overlay.shown(
    DEFAULT_MEMORY_MODE_PATH,
    dashCfg.default_memory_mode,
  )

  // ── Feature Tips opt-out (server-side per-user state) ──
  const tipsQ = useQuery<{ enabled_config: boolean; opted_out: boolean }>({
    queryKey: ['tipsStatus'],
    queryFn: () => api.tipsStatus(),
  })
  const tipsOpts = overlay.mutationOpts<boolean>({
    queryKey: ['tipsStatus'],
    mutationFn: (enable: boolean) => api.tipsFeedback('', enable ? 'optin' : 'optout'),
    path: () => 'tipsStatus.opted_out',
    displayValue: enable => !enable,
    applyToCache: (cached, enable) => ({ ...(cached as { enabled_config: boolean; opted_out: boolean }), opted_out: !enable }),
    onFailure: (err: unknown) => setPathSaveError('tipsStatus.opted_out', saveFailureText(err, i18nT('pages.settings.chatPanel.failed_to_save_tips_preference'))),
    onSupersede: clearOwnPathError,
  })
  const tipsMut = useMutation({
    ...tipsOpts,
    onSettled: (data: unknown, err: unknown, enable: boolean, token: number | undefined) => {
      tipsOpts.onSettled(data, err, enable, token)
      // Drop any cached/in-flight tip so a running Chat view can't display a
      // tip fetched before the preference changed.
      qc.removeQueries({ queryKey: ['tips-next'] })
    },
  })
  const tipsConfigOff = tipsQ.data ? !tipsQ.data.enabled_config : false
  const shownOptedOut = overlay.shown('tipsStatus.opted_out', tipsQ.data?.opted_out)

  // ── Feature-video cache (read-only readout + one manual action) ──
  //
  // Both calls carry the ACTIVE SLOT's key. The status route's read gate reads
  // "not restricted" for a missing key and for the shared `dashboard:ui`
  // placeholder alike, so a request without one is served the permanent
  // engagement history even from a temporary session -- the one kind of session
  // whose contract is that reads are withheld. Naming the slot is what makes the
  // server's own gate reachable, exactly as the startup modal does for the two
  // routes it calls.
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const fvSessionKey = activeSlot ? `dashboard:${activeSlot}` : undefined
  //
  // Polled rather than pushed, and only while this panel is mounted: the clips
  // are fetched by a background pass that reports no events, so the only way to
  // watch it move is to ask. 15s is slow enough to be free and quick enough that
  // a clip finishing feels live. Closing the panel unmounts this and the polling
  // stops with it -- which is why the interval is safe to leave running.
  //
  // The key is IN the query key: a restricted slot and an ordinary one get
  // different answers from the same route, so one cache entry for both would
  // serve whichever landed first.
  const fvQ = useQuery<FeatureVideoStatus>({
    queryKey: ['featureVideoStatus', fvSessionKey],
    queryFn: () => api.featureVideoStatus(fvSessionKey),
    refetchInterval: FEATURE_VIDEO_POLL_MS,
  })
  // Kicks the background pass and returns immediately; the readout above is what
  // reports progress, so this refetches once rather than tracking the work.
  const fvFetchMut = useMutation({
    mutationFn: () => api.featureVideoFetchAll(fvSessionKey),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['featureVideoStatus'] }) },
  })
  const fv = fvQ.data
  /**
   * One line, three states, in the order that the most specific wins.
   *
   * Returns null while the read is still out, when the feature is off, and when
   * the gateway reports no cache at all -- so the row is absent rather than
   * showing a zero-of-zero that reads like an empty cache, or a policy that was
   * never stated.
   */
  const featureVideoStatusLine = (): string | null => {
    if (!fv || !fv.enabled) return null
    // No `download_enabled` means this gateway has no cache to report -- the
    // route answers 200 with an older payload that carries none of these
    // fields. Show nothing rather than reading the absence as `false`, which
    // would put a download policy on screen that does not exist.
    if (fv.download_enabled === undefined) return null
    if (fv.downloading) {
      // The title is what a reader recognises. The id is only the fallback for
      // a gateway that predates `downloading_title`, or a manifest entry with no
      // title: dropping it there would hide which clip is moving.
      return i18nT('pages.settings.chatPanel.feature_videos_downloading', {
        title: fv.downloading_title || fv.downloading,
      })
    }
    if (!fv.download_enabled) {
      return i18nT('pages.settings.chatPanel.feature_videos_downloads_disabled')
    }
    return i18nT('pages.settings.chatPanel.feature_videos_cached', {
      cached: fv.cached, total: fv.total, release: fv.release,
    })
  }
  const featureVideoLine = featureVideoStatusLine()

  // Only the CHANGED keys go on the wire, the way `BrowserPanel`'s own dashboard
  // mutation already does it: the config handler applies whichever keys the body
  // carries, so a full-object PUT rebuilt from this tab's cache would write every
  // OTHER setting back at its cached value -- clobbering one that a second tab
  // (or `kirocrew config set`) changed after we cached it.
  //
  // The overlay still displays and caches the WHOLE object, so the patch is
  // merged in both places. Merging onto the SHOWN config rather than the server
  // value is what keeps the property above -- a second toggle during an in-flight
  // save carries the first one's value forward -- and the monotonic token still
  // keeps a slow earlier save from clobbering a newer one's display or cache write.
  const dashMut = useMutation(overlay.mutationOpts<Partial<DashboardConfig>>({
    queryKey: ['dashboardConfig'],
    // A favorites write names the list it was built on, so the server refuses it
    // if another save changed the list since (`session_favorites_changed`).
    mutationFn: (patch: Partial<DashboardConfig>) => {
      const favorites = favoriteSaves.current.get(patch)
      return api.updateDashboardConfig(favorites ? { ...patch, session_favorites_base: favorites.base } : patch)
    },
    path: () => 'dashboardConfig',
    displayValue: patch => ({ ...dashCfg, ...patch }),
    applyToCache: (cached, patch) => ({ ...(cached as DashboardConfig), ...patch }),
    onFailure: (err: unknown, patch) => {
      // The favorites editor that made this save says why under its list; the
      // page banner would report the same failure a second time. Once that
      // editor is gone, the banner is the only place left to say it.
      const favorites = favoriteSaves.current.get(patch)
      if (favorites && (favorites.shown() || (favorites.retries && isFavoritesConflict(err)))) return
      setPathSaveError('dashboardConfig', saveFailureText(err, i18nT('pages.settings.chatPanel.failed_to_save_dashboard_config')))
    },
    onSupersede: clearOwnPathError,
  }))
  // The favorites editor writes the whole list, so each change is applied to
  // the list as saved now: `['dashboardConfig']` never goes stale on its own,
  // and a list rebuilt from this tab's copy would drop a favorite another tab
  // saved since. A failed read is reported where a failed write would be.
  // The read goes around the shared query, not through it: a failed fetch on
  // `['dashboardConfig']` would put the whole page in its load-error state.
  // The write lands only while that list is still the saved one; when another
  // save got in between, the change is applied again to the list it left.
  // *shown* answers whether the editor that asked is still on screen.
  const saveFavorites = async (change: (saved: SessionFavorite[]) => SessionFavorite[], shown: () => boolean) => {
    for (let attempt = 1; ; attempt++) {
      let saved: DashboardConfig
      try {
        saved = await fetchDashboardConfig()
        qc.setQueryData(['dashboardConfig'], saved)
      } catch (err) {
        if (!shown()) setPathSaveError('dashboardConfig', saveFailureText(err, i18nT('pages.settings.chatPanel.failed_to_save_dashboard_config')))
        throw err
      }
      const base = saved.session_favorites ?? []
      const patch: Partial<DashboardConfig> = { session_favorites: change([...base]) }
      const retries = attempt < FAVORITES_SAVE_ATTEMPTS
      favoriteSaves.current.set(patch, { base, shown, retries })
      try {
        return await dashMut.mutateAsync(patch)
      } catch (err) {
        if (!(retries && isFavoritesConflict(err))) throw err
      }
    }
  }
  const defaultModeMut = useMutation(overlay.mutationOpts<MemoryMode>({
    queryKey: ['dashboardConfig'],
    mutationFn: (value: MemoryMode) => serializeDefaultMemoryModeUpdate(
      value,
      () => api.updateDashboardConfig({ default_memory_mode: value }),
    ),
    path: () => DEFAULT_MEMORY_MODE_PATH,
    displayValue: value => value,
    applyToCache: (cached, value) => ({
      ...(cached as DashboardConfig),
      default_memory_mode: value,
    }),
    onFailure: (err: unknown) => setPathSaveError(DEFAULT_MEMORY_MODE_PATH, saveFailureText(err, i18nT('pages.settings.chatPanel.failed_to_save_dashboard_config'))),
    onSupersede: clearOwnPathError,
  }))
  return {
    dashQ, dashCfg, shownDefaultMemoryMode, tipsQ, tipsMut, tipsConfigOff, shownOptedOut, fvQ,
    fvFetchMut, fv, featureVideoLine, dashMut, defaultModeMut, saveFavorites,
  }
}
