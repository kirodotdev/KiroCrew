import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { SettingsSection, SettingsCard, SettingsStepper, SettingsButtonGroup, SettingsToggle } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { useAppSelector, useAppDispatch } from '../../store'
import { setSessionDefaultColor, setSessionColorsMode, setSessionColorsPalette, setSessionColorsIntensity, setSessionHeaderBand } from '../../store/dashboardSlice'
import { useSessionPalette } from '../../hooks/useSessionPalette'
import { PALETTE_NAMES, INTENSITY_NAMES, paletteSlot } from '../../utils/sessionColors'
import type { DefaultColorSetting, PaletteName, IntensityName, SessionColorMode } from '../../utils/sessionColors'
import { clampTintCount, RECENT_TINT_COUNT } from '../../utils/recencyTint'
import { useOptimisticConfigPaths, setConfigPathValue } from './useOptimisticConfigPaths'
import { saveFailureText } from '../../api/apiError'

// Intensity values are stored ids; each one renders through its own catalog key.
const INTENSITY_LABEL_KEYS = {
  soft: 'pages.settings.displayPanel.intensity_soft',
  clear: 'pages.settings.displayPanel.intensity_clear',
  vivid: 'pages.settings.displayPanel.intensity_vivid',
  bold: 'pages.settings.displayPanel.intensity_bold',
  intense: 'pages.settings.displayPanel.intensity_intense',
} as const satisfies Record<IntensityName, string>

type CardsCfg = {
  dashboard?: {
    recent_tint_count?: number
    show_unread_dot?: boolean
    expand_linked_items?: boolean
  }
}

/**
 * How session rows look in the sessions list: their colors, and what a card
 * shows. Rendered at the foot of Settings > Chat > Sessions, beside the other
 * session settings, because the sessions list is where all of them show.
 *
 * The three config-backed rows (recent highlight, unread dot, linked items)
 * PATCH the shared ['kirocrewConfig'] object through a per-path optimistic
 * overlay, so a slow save never rolls back a sibling's in-flight one
 * (useOptimisticConfigPaths.ts). Each save failure is one line of local state,
 * cleared when the next save of that row starts.
 *
 * `firstCardIndex` continues the host page's card stagger (SettingsCard `index`).
 */
export function SessionColorsSettings({ firstCardIndex = 0 }: { firstCardIndex?: number } = {}) {
  const dispatch = useAppDispatch()
  const { paletteColors: colors, colorMode, paletteName, intensity, boost } = useSessionPalette()
  const defaultColor = useAppSelector(s => s.dashboard.sessionDefaultColor) as DefaultColorSetting
  const defaultSlot = typeof defaultColor === 'number' ? paletteSlot(defaultColor, colors.length) : null
  const headerBand = useAppSelector(s => s.dashboard.sessionHeaderBand !== false)

  const qc = useQueryClient()
  const mcQ = useQuery<CardsCfg>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const overlay = useOptimisticConfigPaths(qc)

  // Persisted server-side (dashboard.recent_tint_count), so the choice follows
  // the user across browsers. Steps are computed from the SHOWN count so rapid
  // clicks stack on the in-flight value instead of a stale server value.
  const shownTintCount = overlay.shown('dashboard.recent_tint_count', clampTintCount(mcQ.data?.dashboard?.recent_tint_count))
  const [tintError, setTintError] = useState<string | null>(null)
  const tintMut = useMutation(overlay.mutationOpts<number>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: number) => api.patchConfig('dashboard.recent_tint_count', value),
    path: () => 'dashboard.recent_tint_count',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as CardsCfg, 'dashboard.recent_tint_count', value),
    onFailure: (err: unknown) => setTintError(saveFailureText(err, i18nT('pages.settings.displayPanel.recent_tint_save_failed'))),
    onSupersede: () => setTintError(null),
  }))
  const setTintCount = (n: number) => tintMut.mutate(clampTintCount(n))

  // On by default; only a literal `false` hides it, the same rule ChatSidebar reads.
  const shownUnreadDot = overlay.shown('dashboard.show_unread_dot', mcQ.data?.dashboard?.show_unread_dot !== false)
  const [unreadDotError, setUnreadDotError] = useState<string | null>(null)
  const unreadDotMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.show_unread_dot', value),
    path: () => 'dashboard.show_unread_dot',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as CardsCfg, 'dashboard.show_unread_dot', value),
    onFailure: (err: unknown) => setUnreadDotError(saveFailureText(err, i18nT('pages.settings.displayPanel.show_unread_dot_save_failed'))),
    onSupersede: () => setUnreadDotError(null),
  }))

  // Off by default; only a literal `true` is on, the same rule ChatSidebar reads.
  const shownExpandLinks = overlay.shown('dashboard.expand_linked_items', mcQ.data?.dashboard?.expand_linked_items === true)
  const [expandLinksError, setExpandLinksError] = useState<string | null>(null)
  const expandLinksMut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig('dashboard.expand_linked_items', value),
    path: () => 'dashboard.expand_linked_items',
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as CardsCfg, 'dashboard.expand_linked_items', value),
    onFailure: (err: unknown) => setExpandLinksError(saveFailureText(err, i18nT('pages.settings.displayPanel.expand_linked_items_save_failed'))),
    onSupersede: () => setExpandLinksError(null),
  }))

  return (
    <>
      <SettingsSection title={i18nT('pages.settings.displayPanel.session_colors')}>
        <SettingsCard index={firstCardIndex}>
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
            options={[{ value: 'tint', label: i18nT('pages.settings.displayPanel.color_mode_solid_tint') }, { value: 'gradient', label: i18nT('pages.settings.displayPanel.color_mode_gradient') }, { value: 'row-fill', label: i18nT('pages.settings.displayPanel.color_mode_row_fill') }]}
            onChange={v => dispatch(setSessionColorsMode(v as SessionColorMode))}
          />
          <SettingsToggle
            /* no-config-key: browser-local preference */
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
              only things inside it. No hand-off: this page holds unsaved
              session-folder drafts that navigation would discard. */}
          <ErrorNotice message={tintError} variant="inline" />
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
      {/* Not color settings, so they have their own section, named with the
          "session cards" term the other card settings use. */}
      <SettingsSection title={i18nT('pages.settings.displayPanel.session_cards')}>
        <SettingsCard index={firstCardIndex + 1}>
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.show_unread_dot')}
            checked={shownUnreadDot}
            onChange={v => unreadDotMut.mutate(v)}
            disabled={unreadDotMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.show_unread_dot"
          />
          {/* No hand-off: Chat > Sessions holds unsaved session-folder drafts
              above that navigation would discard. */}
          <ErrorNotice message={unreadDotError} variant="inline" />
          <SettingsToggle
            label={i18nT('pages.settings.displayPanel.expand_linked_items')}
            hint={i18nT('pages.settings.displayPanel.expand_linked_items_desc')}
            checked={shownExpandLinks}
            onChange={v => expandLinksMut.mutate(v)}
            disabled={expandLinksMut.isPending || !mcQ.isSuccess}
            configKey="dashboard.expand_linked_items"
          />
          {/* No hand-off, for the same session-folder drafts as the row above. */}
          <ErrorNotice message={expandLinksError} variant="inline" />
        </SettingsCard>
      </SettingsSection>
    </>
  )
}
