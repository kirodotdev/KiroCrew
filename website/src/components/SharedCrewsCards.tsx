/**
 * SharedCrewsCards: Settings > Remote Crew's "Shared with me" section, the Crews
 * the signed-in person can open through the Kiro relay, and the "Set up a new
 * Shared Crew" card under it that points at the AWS Management Console.
 *
 * The relay list also holds the person's own machines: a `PERSONAL` Crew hosts on
 * their own Kiro sign-in, so no admin shared it. Those rows are left out of
 * "Shared with me" and listed under "My Crews" (`MyRelayCrewsList`): inside the
 * panel's own My Crews section when the page draws one, or in a My Crews section
 * of their own here (`withMyCrews`), shown only when there is one.
 *
 * The list is the one behind the Crew switcher's Team Crews group
 * (`useRelayViewerCrews`, one cached read of `GET /api/relay-viewer/crews`), so
 * the two surfaces cannot disagree. Both cards render nothing while that hook
 * is hidden: no list is loaded, or the read was refused (signed out, remote
 * access off). Rows
 * open a Crew the same way the switcher does (`openRelayCrewTab`, the endpoint ID
 * only): a tab in the desktop app's main window, a new tab in a browser.
 *
 * shortcut: no role chip and no member count. The crews answer carries neither
 * (`_entry` in `src/kiro_crew/dashboard/handlers/relay_viewer.py`); add them
 * here once CPS and the route return them.
 */
import { useCallback, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { useInRouterContext } from 'react-router-dom'
import { ArrowRight, ExternalLink, Users } from 'lucide-react'
import type { RelayCrewEntry } from '../api/client'
import {
  clearRelayCrewsUnseen, isRelayCrewOnline, isSignedOutRefusal, noteRelayCrewsWatched, openRelayCrewTab, recordRelayCrewsSeen, relayCrewStatusText, relayRefusalText,
  useRelayViewerCrews, RELAY_DOMAIN_SETTING,
} from '../hooks/useRelayViewerCrews'
import { useAppDispatch } from '../store'
import { isEmbeddedPane } from '../lib/embedded'
import { relayPaneBridge } from '../lib/relayCrewPanes'
import { Card, PanelSectionHeader } from './ui'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { i18nT } from '../i18n/t'
import { KIRO_SIGN_IN_TARGET } from '../pages/developer/kiroSignInLink'
import { SettingsLink } from './SettingsLink'
import { accountProviderLabel } from './kasProviderLabel'

/** The AWS Management Console home. A reviewer call: no Kiro or Amazon Q
 *  Developer console link exists in the codebase to reuse. */
const AWS_CONSOLE_URL = 'https://console.aws.amazon.com/'

/** The way from a signed-out refusal to the Kiro account tab, where the sign-in is. */
function KiroAccountLink() {
  const inRouter = useInRouterContext()
  if (!inRouter) return null
  return (
    <SettingsLink
      {...KIRO_SIGN_IN_TARGET}
      data-testid="shared-crews-kiro-account-link"
      className="inline-flex items-center gap-1 text-[13px] text-accent hover:underline focus-ring-accent"
    >
      {i18nT('settings.tabs.kiroAccount.go_to')}
      <ArrowRight className="lucide-inline" aria-hidden="true" />
    </SettingsLink>
  )
}

/** A row's notice: the text it shows, and the refusal code behind it when an
 *  open was refused (none for a seen-state save that failed). */
interface RowRefusal { text: string; code?: string }

function SharedCrewRow({ crew, refusal, onOpen }: {
  crew: RelayCrewEntry
  refusal: RowRefusal | undefined
  onOpen: (endpointId: string) => void
}) {
  const { t } = useTranslation()
  const online = isRelayCrewOnline(crew)
  const inWindow = relayPaneBridge() !== null
  const kind = crew.crewType.toUpperCase()
  const type = kind === 'TEAM'
    ? t('components.relayCrews.type_team')
    : kind === 'PERSONAL' ? t('components.relayCrews.type_personal') : crew.crewType
  return (
    <li>
      <button
        type="button"
        data-testid="shared-crew-row"
        data-online={online ? 'true' : 'false'}
        // Focusable while offline, so its tooltip still says why it won't open.
        aria-disabled={online ? undefined : true}
        aria-label={t('components.relayCrews.open_crew', { name: crew.name })}
        // With the pane calls the Crew opens in this window, so no own-window title or mark.
        title={online ? (inWindow ? undefined : t('components.relayCrews.opens_own_window')) : t('components.relayCrews.refusal_offline')}
        onClick={() => { if (online) onOpen(crew.endpointId) }}
        className={`w-full flex items-center gap-3 px-2 py-2 rounded-md text-left ${online ? 'hover:bg-bg-hover' : 'opacity-70 cursor-default'}`}
      >
        <span className="w-8 h-8 shrink-0 grid place-items-center rounded-md bg-accent-subtle text-accent" aria-hidden>
          <Users size={16} />
        </span>
        <span className="flex flex-col min-w-0 flex-1">
          <span className="truncate text-sm font-medium text-text-strong">{crew.name}</span>
          <span className="flex items-center gap-1.5 min-w-0 text-[12px] text-muted">
            <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${online ? 'bg-[var(--ok)]' : 'bg-[var(--muted)]'}`} aria-hidden />
            <span className="truncate">{relayCrewStatusText(crew)}</span>
            <span aria-hidden>·</span>
            <span className="shrink-0 text-[11px] px-1.5 rounded border border-border">{type}</span>
          </span>
        </span>
        {/* The whole row is the Open button; this is its visible label. */}
        {online && (
          <span className="shrink-0 inline-flex items-center gap-1 rounded-md bg-accent text-accent-fg text-[12px] font-medium px-2.5 py-1" aria-hidden>
            {t('components.sharedCrews.open')} {!inWindow && <ExternalLink size={12} />}
          </span>
        )}
      </button>
      {refusal && (isSignedOutRefusal(refusal.code) ? (
        <StatusNotice tone="info" message={refusal.text} className="mx-2 mb-1" testId="shared-crew-refusal" footer={<div className="mt-1"><KiroAccountLink /></div>} />
      ) : (
        // askAgent on: this tab's only unsaved inputs (the add-crew and edit-crew
        // forms) live in the store, so the hand-off's navigation loses nothing.
        <ErrorNotice variant="inline" message={refusal.text} className="px-2 pb-1" testId="shared-crew-refusal" askAgent />
      ))}
    </li>
  )
}

/** A relay Crew that hosts on this person's own Kiro sign-in: one of their own
 *  machines, not a Crew an admin shared with them. */
export function isPersonalRelayCrew(crew: RelayCrewEntry): boolean {
  return crew.crewType.toUpperCase() === 'PERSONAL'
}

/** The rows of one relay list, each opening its Crew and holding its own notice. */
function RelayCrewList({ crews, label, testId }: { crews: RelayCrewEntry[]; label: string; testId?: string }) {
  const [refusals, setRefusals] = useState<Record<string, RowRefusal>>({})
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  const onOpen = useCallback((endpointId: string) => {
    setRefusals(prev => {
      const { [endpointId]: _dropped, ...rest } = prev
      return rest
    })
    const name = crews.find(c => c.endpointId === endpointId)?.name ?? ''
    noteRelayCrewsWatched(queryClient)
    void openRelayCrewTab(endpointId, name, dispatch).then(res => {
      if (!res.ok) {
        setRefusals(prev => ({ ...prev, [endpointId]: { text: relayRefusalText(res.error), code: res.error } }))
        return
      }
      // Opened, so it is seen, as an Open from the switcher records it.
      void recordRelayCrewsSeen([endpointId]).then(({ saved, failed }) => {
        void clearRelayCrewsUnseen(queryClient, saved)
        if (failed) setRefusals(prev => ({ ...prev, [endpointId]: { text: i18nT('components.relayCrews.seen_not_saved') } }))
      })
    })
  }, [crews, dispatch, queryClient])
  return (
    <ul aria-label={label} data-testid={testId} className="divide-y divide-border">
      {crews.map(c => (
        <SharedCrewRow key={c.endpointId} crew={c} refusal={refusals[c.endpointId]} onOpen={onOpen} />
      ))}
    </ul>
  )
}

/** The person's own relay Crews, as rows of My Crews. Nothing while the list is
 *  hidden or holds none of them. Reads the same cached list as SharedCrewsCards. */
export function MyRelayCrewsList() {
  const { t } = useTranslation()
  const { hidden, crews } = useRelayViewerCrews(!isEmbeddedPane())
  const mine = crews.filter(isPersonalRelayCrew)
  if (hidden || mine.length === 0) return null
  return <RelayCrewList crews={mine} label={t('pages.settings.remoteCrewPanel.my_crews')} testId="my-relay-crews" />
}

/** `withMyCrews`: draw the person's own Crews in a My Crews section of this
 *  component's own. Off where the page already has a My Crews section that lists
 *  them (`MyRelayCrewsList`), so the page never shows two. */
export default function SharedCrewsCards({ withMyCrews = true }: { withMyCrews?: boolean } = {}) {
  const { t } = useTranslation()
  // An embedded pane shows no list, so it reads none, like the list's other mounts.
  const { hidden, crews: listed, account, failed, offDomain } = useRelayViewerCrews(!isEmbeddedPane())
  // Which account the list was read for: said here, not in the Crew switcher,
  // whose Remote Crews group lists every remote Crew. Left out for an account
  // with no label; no e-mail, the gateway sends none.
  const provider = account ? accountProviderLabel(account.accountType, account.startUrl) : ''
  // The person's own machines are not shared with them, so they are not listed here.
  const mine = listed.filter(isPersonalRelayCrew)
  const crews = listed.filter(c => !isPersonalRelayCrew(c))
  if (hidden) return null
  const myCrews = t('pages.settings.remoteCrewPanel.my_crews')
  return (
    <>
      {withMyCrews && mine.length > 0 && (
        <section aria-label={myCrews} data-testid="shared-crews-my-crews" className="space-y-2">
          <PanelSectionHeader label={myCrews} count={mine.length} />
          <Card>
            <MyRelayCrewsList />
          </Card>
        </section>
      )}
      <section aria-label={t('components.sharedCrews.section_title')} className="space-y-2">
        <PanelSectionHeader label={t('components.sharedCrews.section_title')} count={crews.length} />
        <Card data-testid="shared-crews-card">
          <p className="text-[12px] text-muted mb-2">{t('components.sharedCrews.managed_by_admin')}</p>
          {provider && <p className="text-[12px] text-muted mb-2 break-words" data-testid="shared-crews-account">{t('app.signed_in_with', { provider })}</p>}
          {/* askAgent on: this tab's drafts live in the store. The rows below are the last list loaded. */}
          {failed && <ErrorNotice variant="inline" impact={listed.length > 0 ? 'partial' : 'blocking'} message={t(listed.length > 0 ? 'components.relayCrews.refresh_failed' : 'components.relayCrews.refusal_list_generic')} className="pb-2" testId="shared-crews-refresh-failed" askAgent />}
          {/* askAgent on, as above: a wrong dev setting is one the agent can find and explain. */}
          {offDomain && <ErrorNotice variant="inline" impact="partial" message={t('components.relayCrews.off_domain', { setting: RELAY_DOMAIN_SETTING })} className="pb-2" testId="shared-crews-off-domain" askAgent />}
          {crews.length === 0 ? (
            !failed && !offDomain && <div className="text-[13px] text-muted py-1" data-testid="shared-crews-empty">{t('components.sharedCrews.empty')}</div>
          ) : (
            <RelayCrewList crews={crews} label={t('components.sharedCrews.section_title')} />
          )}
        </Card>
        <Card data-testid="shared-crews-setup-card">
          <div className="text-text font-medium mb-1">{t('components.sharedCrews.setup_title')}</div>
          <p className="text-[12px] text-muted mb-2">{t('components.sharedCrews.setup_desc')}</p>
          <a className="text-accent text-[13px] font-medium hover:underline inline-flex items-center gap-1" href={AWS_CONSOLE_URL} target="_blank" rel="noreferrer">
            {t('components.sharedCrews.open_console')} <ExternalLink className="lucide-inline" aria-hidden />
          </a>
        </Card>
      </section>
    </>
  )
}
