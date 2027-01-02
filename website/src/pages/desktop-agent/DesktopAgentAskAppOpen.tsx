import type { ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { desktopAgentBridge, useDesktopAgentConfig } from '../../hooks/useDesktopAgent'
import { i18nT } from '../../i18n/t'

/**
 * Open for the Ask {{productName}} section of Settings > Computer Use
 * (DesktopAgentCard): it starts the Ask app nested in the desktop app, as a
 * Dock click does, and the app shows the panel. `button` goes in the section's
 * header, beside the heading that names the app, and `error` under it. Both
 * are null outside the desktop app that runs this gateway, until its config is
 * read, in a build that does not carry the Ask app, and while the desktop
 * agent is not offered or off; the shortcut step
 * in the same section turns it on. Like the section's other steps it does not
 * follow the Computer Use switch: Open is disabled only while a click is in
 * flight. An Open the app answers with no, or that fails, says so in one line.
 */
export function useAskAppOpen(): { button: ReactNode; error: ReactNode } {
  const bridge = desktopAgentBridge()
  const config = useDesktopAgentConfig()
  const open = useMutation({ mutationFn: () => bridge!.openAskApp!() })
  if (!bridge?.openAskApp || config?.offered !== true || !config.enabled || config.askApp !== true) return { button: null, error: null }
  const failed = open.isError || open.data === false
  return {
    button: (
      <Btn
        onClick={() => open.mutate()}
        disabled={open.isPending}
        busy={open.isPending}
        data-testid="desktop-agent-open-ask-app"
      >
        {i18nT('desktopAgent.open_ask_app')}
      </Btn>
    ),
    error: (
      // No hand-off: the limit fields under More on this page hold drafts that commit on blur.
      <ErrorNotice
        variant="inline"
        message={failed ? i18nT('desktopAgent.open_ask_app_failed') : null}
        testId="desktop-agent-open-ask-app-error"
        className="pb-2"
      />
    ),
  }
}
