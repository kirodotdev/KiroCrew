import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useBottomTerminal } from '../hooks/useBottomTerminal'
import StatusNotice from './StatusNotice'
import { SettingsLink } from './SettingsLink'
import { useTerminalEnabledCache, useTrustedTerminalAnswer } from '../hooks/useTerminalEnabled'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { appPathname, isRelayedPane } from '../lib/basePath'
import { isFramedOrEmbeddedPath } from '../lib/framedWindow'

import { i18nT } from '../i18n/t'

export const TERMINAL_SWITCH_TARGET = {
  tab: 'display',
  sub: 'terminal',
  highlight: 'key:dashboard.terminal.enabled',
} as const

/** Whether an "Open Terminal settings" link may show: the owner, outside a
 *  relayed Remote Crew pane (whose Settings hides the switch), in a window with
 *  a Settings route, while the `terminal-enabled` query is settled (not fetching,
 *  last fetch not failed) on `enabled: false` with `locked_by_policy` absent or
 *  `false`. A running or failed read may hold an answer from before a lock. */
export function useTerminalSwitchLink(): boolean {
  const owner = useTerminalHostOwner()
  const { answer, fetching } = useTrustedTerminalAnswer()
  const unlockedOff = !fetching && answer?.enabled === false
    && (answer.locked_by_policy === undefined || answer.locked_by_policy === false)
  return owner && unlockedOff && !isFramedOrEmbeddedPath(appPathname())
}

/** Whether this viewer may change the Terminal switch from this page: the gateway
 *  does not keep `config.security` from them (`OWNER_RULES`, which holds the switch),
 *  it has said who the viewer is, and the page is not a relayed Remote Crew pane, which
 *  has no Terminal and whose Settings hides the switch whatever the host's own answer
 *  says. Every off notice, the Settings switch and its search entry read it here. */
export function useTerminalHostOwner(
  /** `false` reads only the cached answers: the Command Bar's root issues no request. */
  { fetch = true }: { fetch?: boolean } = {},
): boolean {
  const { owner, notOwner, unsaid } = useViewerIsNotOwner(undefined, fetch)
  const heldOnRead = useOwnerOnlyAction('config.security', undefined, fetch)
  // When not fetching, `useOwnerOnlyAction` returns false (holds nothing), so read the
  // cached owner-only list here: a teammate the list names, or any viewer with no answer
  // yet, is held, as the hook would hold them. The hook's own observer on that list
  // re-renders this when it lands, so no second observer overrides its options.
  const cachedList = useQueryClient().getQueryData<string[] | null>([...sharedCrewKeys.viewer, 'owner-only-actions'])
  const held = fetch
    ? heldOnRead
    : !owner && (!notOwner || (cachedList?.includes('config.security') ?? true))
  return !held && !unsaid && !isRelayedPane()
}

// Per page load: the strip returns on reload while the panel stays off, and
// dismissing it leaves the restored tabs for the owner who turns it back on.
let dismissed = false

/**
 * The strip that takes the docked terminal's slot while the gateway says the
 * terminal is turned off by configuration (`dashboard.terminal.enabled`) and the
 * tab store still holds tabs: the one place the hidden dock is explained. Zero
 * tabs renders nothing, like any other feature that is simply off. Only the
 * owner sees it, and only on an explicit off answer: a teammate is answered off
 * whatever the switch says.
 */
export default function TerminalOffNotice() {
  const { tabs } = useBottomTerminal()
  const answer = useTerminalEnabledCache().data
  const owner = useTerminalHostOwner()
  const showLink = useTerminalSwitchLink()
  const [, rerender] = useState(0)
  if (answer?.enabled !== false || !owner || tabs.length === 0 || dismissed) return null
  const locked = answer.locked_by_policy === true
  return (
    <div className="shrink-0 flex flex-wrap items-center gap-2 px-3 py-1.5 border-t border-border bg-bg" data-testid="terminal-off-notice">
      <StatusNotice
        className="min-w-0 flex-1"
        message={i18nT(locked ? 'components.terminalOffNotice.message_policy' : 'components.terminalOffNotice.message')}
        onDismiss={() => { dismissed = true; rerender(n => n + 1) }}
      />
      {showLink && (
        <SettingsLink
          {...TERMINAL_SWITCH_TARGET}
          className="shrink-0 inline-flex items-center px-2.5 py-1 rounded-md border border-border text-[13px] text-text no-underline hover:border-border-strong hover:bg-bg-hover"
        >
          {i18nT('components.terminalOffNotice.open_settings')}
        </SettingsLink>
      )}
    </div>
  )
}
