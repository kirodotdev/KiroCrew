import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { setFocusModeEnabled, useFocusMode } from '../../hooks/useFocusMode'
import { isEmbeddedPane } from '../../lib/embedded'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/**
 * Start in Focus Mode (`dashboard.focus_mode_default`, Settings → General →
 * Controls). Off by default, and then nothing here runs: focus mode starts off as
 * it always has. On, the page turns focus mode on once, when the shared config
 * query first answers, so the shortcut and the top-bar toggle still turn it off
 * until the next reload. Only a literal `true` is on; a failed read is off.
 *
 * Decided once per document, not per mount: the shell can remount, and a second
 * decision would undo the user's own toggle. For the same reason a person who
 * toggled focus mode before the config answered keeps their choice: once the
 * mode has been on in this document the default no longer applies, even if a
 * second toggle has turned it off again. The setting is never applied:
 * - where focus mode is not offered (`useFocusModeOffered`: a phone or a touch
 *   screen), since the hidden chrome comes back only on hover;
 * - in an embedded pane, which follows the host window's focus mode instead
 *   (`EmbeddedHostBridge`), so a pane never sends its own default up;
 * - when the caller says to skip (a popout or `/embed/` window, which has no
 *   shell chrome to hide).
 */
let decided = false
let toggledBeforeDecision = false

export function useFocusModeDefault({ offered, skip }: { offered: boolean; skip: boolean }): void {
  const { enabled } = useFocusMode()
  const { data: on, isSuccess, isError } = useQuery({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    select: (cfg: { dashboard?: { focus_mode_default?: boolean } }) => cfg.dashboard?.focus_mode_default === true,
  })
  // Focus mode starts off in every document, so seeing it on before the decision
  // means the person (or the host window) already chose.
  if (enabled && !decided) toggledBeforeDecision = true
  useEffect(() => {
    if (decided || !(isSuccess || isError)) return
    decided = true
    if (toggledBeforeDecision) return
    if (on === true && offered && !skip && !isEmbeddedPane()) setFocusModeEnabled(true)
  }, [on, isSuccess, isError, offered, skip])
}

/** Test seam: let the next page load decide again. */
export function __resetFocusModeDefault(): void {
  decided = false
  toggledBeforeDecision = false
}
registerModuleStateReset(__resetFocusModeDefault)
