/**
 * Settings -> Security -> Browser: the owner's switch for
 * `browser.local_network_access` (`SecurityPanel.tsx` mounts `BrowserSecuritySection`).
 *
 * On (the default), Kiro's Chromium lets pages reach private-network addresses
 * this machine can reach; loopback stays blocked either way
 * (`browser_harness/local_network.py`). The value is read at the next browser
 * start, which the visible Off line says; the On and Off lines are two catalog
 * strings so each side of the trade-off reads on its own. A VIEW over `GET /api/config/kirocrew`, written
 * with the generic one-path `PATCH`, as Settings > Browser writes its keys. A
 * failed read draws no switch: a default shown for a state we could not read may
 * be the wrong one.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Btn, SkeletonToggleRow } from '../../components/ui'
import { SettingsCard, SettingsSection, SettingsToggle } from '../../components/settings'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'
import OwnerOnly from '../../components/OwnerOnly'
import { reportForError } from '../../utils/errorReport'

export const LOCAL_NETWORK_KEY = 'browser.local_network_access'
/** The shipped default of `config/sections_browser.py`, when the key is absent. */
const LOCAL_NETWORK_DEFAULT = true

/** The slice of `/api/config/kirocrew` this section reads. */
interface BrowserCfgShape { browser?: { local_network_access?: unknown } }

function LocalNetworkCard() {
  const qc = useQueryClient()
  // Shared cache entry with the Security rail and Settings > Browser.
  const { data, isLoading, isError, error, isFetching, refetch } = useQuery<BrowserCfgShape>({
    queryKey: ['kirocrewConfig'],
    queryFn: api.kirocrewConfig,
  })
  const set = useMutation({
    mutationFn: (enabled: boolean) => api.patchConfig(LOCAL_NETWORK_KEY, enabled),
    // Re-read on every settlement: a write that landed but lost its response
    // must not leave the old position on screen.
    onSettled: () => void qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }),
  })
  const stored = isError ? undefined : data?.browser?.local_network_access
  const checked = typeof stored === 'boolean' ? stored : LOCAL_NETWORK_DEFAULT

  return (
    <SettingsCard>
      {isLoading ? (
        <div data-testid="browser-local-network-loading" aria-busy="true">
          <SkeletonToggleRow />
        </div>
      ) : isError ? (
        <ErrorNotice
          message={i18nT('pages.settings.securityPanel.browserSection.read_failed')}
          askAgent
          report={reportForError(error)}
          testId="browser-local-network-read-failed"
          footer={
            <Btn onClick={() => { void refetch() }} disabled={isFetching} data-testid="browser-local-network-retry">
              {i18nT('pages.settings.securityPanel.credential_redaction_retry')}
            </Btn>
          }
        />
      ) : (
        <>
          <OwnerOnly action="config.security" askAgent>
          <div data-testid="browser-local-network-row">
            <SettingsToggle
              label={i18nT('pages.settings.securityPanel.browserSection.local_network_label')}
              description={
                <>
                  <span className="block">{i18nT('pages.settings.securityPanel.browserSection.local_network_desc')}</span>
                  <span className="block mt-0.5">{i18nT('pages.settings.securityPanel.browserSection.local_network_off')}</span>
                </>
              }
              hint={i18nT('pages.settings.securityPanel.browserSection.local_network_hint')}
              checked={checked}
              busy={set.isPending}
              configKey={LOCAL_NETWORK_KEY}
              onChange={enabled => set.mutate(enabled)}
            />
          </div>
          </OwnerOnly>
          {set.isError && (
            <ErrorNotice
              variant="inline"
              className="mt-1"
              message={i18nT('pages.settings.securityPanel.browserSection.write_failed')}
              askAgent
              report={reportForError(set.error)}
              testId="browser-local-network-write-failed"
            />
          )}
        </>
      )}
    </SettingsCard>
  )
}

/** Settings -> Security -> Browser. */
export function BrowserSecuritySection() {
  return (
    <SettingsSection title={i18nT('pages.settings.securityPanel.browserSection.section_title')}>
      <LocalNetworkCard />
    </SettingsSection>
  )
}
