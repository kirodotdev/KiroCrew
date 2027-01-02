import { createContext, startTransition, useContext } from 'react'
import { useIsMutating } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'

import { i18nT } from '../i18n/t'
import { rememberActivePane } from '../lib/activePaneMemory'
import { appPathname } from '../lib/basePath'
import { isFramedOrEmbeddedPath } from '../lib/framedWindow'
import { useAppDispatch } from '../store'
import { setActiveId } from '../store/instancesSlice'
import { settingsPath } from './settingsPath'
import { Btn } from './ui'

/** How a setup screen lets the app behind it open; null where the screen may not. */
export const SettingsExitContext = createContext<(() => void) | null>(null)

/**
 * The app was opened from a setup screen's Settings button on this page load, so
 * first run's own chapters wait for the next load instead of covering Settings.
 */
export const LeftForSettingsContext = createContext(false)

function Exit({ leave }: { leave: () => void }) {
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  // A setup action still running (a repair, an update, a switch) reports its failure on this screen alone.
  const setupBusy = useIsMutating() > 0
  const openSettings = () => {
    // Settings is the local Crew's page: a remote Crew this window showed before a reload would cover it.
    rememberActivePane(null)
    dispatch(setActiveId(null))
    // One transition, as BrowserRouter applies the address in one: the app must not mount at the old
    // address first, where the chat page would write its own over Settings.
    startTransition(() => {
      leave()
      navigate(settingsPath({ tab: 'agent' }))
    })
  }
  return (
    <div className="mt-5 border-t border-border pt-4 text-[13px]" data-testid="setup-settings-exit">
      <Btn type="button" disabled={setupBusy} onClick={openSettings}>
        {i18nT('components.firstRunHarnessSetup.open_settings')}
        <ArrowRight className="lucide-inline" aria-hidden="true" />
      </Btn>
    </div>
  )
}

/**
 * The way from a setup screen to the Settings page it names. Not in a pop-out or
 * an embedded pane: its router sends Settings back into its own frame.
 */
export default function SetupSettingsExit() {
  const leave = useContext(SettingsExitContext)
  return leave && !isFramedOrEmbeddedPath(appPathname()) ? <Exit leave={leave} /> : null
}
