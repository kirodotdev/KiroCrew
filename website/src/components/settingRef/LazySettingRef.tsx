/**
 * `<SettingRef>` for surfaces on the first load, which load it, and the
 * settings registry it resolves a key against, with their first chip.
 *
 * Until the chunk lands the chip is the key as plain code, the way SettingRef
 * draws a key it cannot link.
 */
import type { SettingRefProps } from './SettingRef'
import { lazyRetry } from '../lazyRetry'
import { i18nT } from '../../i18n/t'

// No hand-off: a chip sits in a line of text, often beside a chat composer's unsent draft.
const LoadedSettingRef = lazyRetry<SettingRefProps>(() => import('./SettingRef').then((m) => ({ default: m.SettingRef })), {
  layout: 'inline',
  title: () => i18nT('components.errorBoundary.something_went_wrong'),
  scope: 'setting-ref',
  askAgent: false,
})

export function SettingRef(props: SettingRefProps) {
  return (
    <LoadedSettingRef
      {...props}
      loading={<code className="text-xs font-mono px-1 py-0.5 rounded bg-bg-accent border border-border">{props.configKey}</code>}
    />
  )
}
