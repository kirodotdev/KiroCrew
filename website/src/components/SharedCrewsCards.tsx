/**
 * SharedCrewsCards: Settings > Remote Crew's Crews the signed-in person can open
 * through the Kiro relay, and the "Set up a new Shared Crew" card that points at
 * the AWS Management Console.
 *
 * The list holds two kinds. A PERSONAL Crew is one of the person's own machines
 * hosting on their own sign-in; a TEAM Crew is one an admin shares with them.
 * Every Crew but the PERSONAL ones goes under "Shared with me" and its admin
 * note: listing the person's own machines there reads as if someone else had
 * shared them. A page with a "My Crews" section lists them there
 * (`usePersonalRelayCrews`, `PersonalRelayCrewRows`, and `pageListsPersonalCrews`
 * here); otherwise these cards draw a "My Crews" section of their own above it,
 * only when there is one.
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
import { useCallback, useMemo, useState, type ReactNode } from 'react'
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

/** One openable Crew row: the Crew's name, a status line, and an Open mark. The
 *  whole row is the Open button. Shared by the Kiro relay's rows below and a
 *  Kiro Crew Server's rows, so both read the same. */
export function CrewOpenRow({ name, online, live = online, statusText, status, mark, typeLabel, ownWindowMark, onOpen, testId = 'shared-crew-row', detail, busy = false, children }: {
  name: string
  /** Openable now; a row that isn't stays focusable and its tooltip says why. */
  online: boolean
  /** Running and reachable now, which the status dot shows; a Crew that starts
   *  when opened is openable without being live. Defaults to `online`. */
  live?: boolean
  statusText: string
  /** Drawn in place of the status dot and `statusText`, such as a state badge. */
  status?: ReactNode
  /** Drawn in place of the generic people tile, such as the Crew's own ghost. */
  mark?: ReactNode
  typeLabel: string
  /** The Crew opens in a window of its own, so the row says so. */
  ownWindowMark: boolean
  onOpen: () => void
  testId?: string
  /** One more fact on the status line, such as who shared it. */
  detail?: string
  /** An open is on its way; a second click waits for it. */
  busy?: boolean
  /** Shown under the row: why its last open was refused. */
  children?: ReactNode
}) {
  const { t } = useTranslation()
  return (
    <li>
      <button
        type="button"
        data-testid={testId}
        data-online={online ? 'true' : 'false'}
        // Focusable while offline, so its tooltip still says why it won't open.
        aria-disabled={online && !busy ? undefined : true}
        aria-busy={busy || undefined}
        aria-label={t('components.relayCrews.open_crew', { name })}
        // With the pane calls the Crew opens in this window, so no own-window title or mark.
        title={online ? (ownWindowMark ? t('components.relayCrews.opens_own_window') : undefined) : t('components.relayCrews.refusal_offline')}
        onClick={() => { if (online && !busy) onOpen() }}
        className={`w-full flex items-center gap-3 px-2 py-2 rounded-md text-left ${online ? 'hover:bg-bg-hover' : 'opacity-70 cursor-default'}`}
      >
        {mark ?? (
          <span className="w-8 h-8 shrink-0 grid place-items-center rounded-md bg-accent-subtle text-accent" aria-hidden>
            <Users size={16} />
          </span>
        )}
        <span className="flex flex-col min-w-0 flex-1">
          {/* The name wraps rather than truncates, and the status line wraps its
              parts: on a phone the Open label beside them leaves a narrow column,
              and a line that cannot wrap runs under that label. */}
          <span className="text-sm font-medium text-text-strong break-words" data-testid="crew-open-row-name">{name}</span>
          <span className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 min-w-0 text-[12px] text-muted" data-testid="crew-open-row-status">
            {status ?? (
              <>
                <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${live ? 'bg-[var(--ok)]' : 'bg-[var(--muted)]'}`} aria-hidden />
                <span className="truncate">{statusText}</span>
              </>
            )}
            <span aria-hidden>·</span>
            <span className="shrink-0 text-[11px] px-1.5 rounded border border-border">{typeLabel}</span>
          </span>
          {/* Its own line, so a phone keeps the status words whole. */}
          {detail && <span className="text-[12px] text-muted break-words">{detail}</span>}
        </span>
        {/* The whole row is the Open button; this is its visible label. */}
        {online && (
          <span className="shrink-0 inline-flex items-center gap-1 rounded-md bg-accent text-accent-fg text-[12px] font-medium px-2.5 py-1" aria-hidden>
            {ownWindowMark ? t('components.sharedCrews.open_new_window') : t('components.sharedCrews.open')} {ownWindowMark && <ExternalLink size={12} />}
          </span>
        )}
      </button>
      {children}
    </li>
  )
}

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
    <CrewOpenRow
      name={crew.name}
      online={online}
      statusText={relayCrewStatusText(crew)}
      typeLabel={type}
      ownWindowMark={!inWindow}
      onOpen={() => onOpen(crew.endpointId)}
    >
      {refusal && (isSignedOutRefusal(refusal.code) ? (
        <StatusNotice tone="info" message={refusal.text} className="mx-2 mb-1" testId="shared-crew-refusal" footer={<div className="mt-1"><KiroAccountLink /></div>} />
      ) : (
        // askAgent on: this tab's only unsaved inputs (the add-crew and edit-crew
        // forms) live in the store, so the hand-off's navigation loses nothing.
        <ErrorNotice variant="inline" message={refusal.text} className="px-2 pb-1" testId="shared-crew-refusal" askAgent />
      ))}
    </CrewOpenRow>
  )
}

const isPersonal = (c: RelayCrewEntry) => c.crewType.toUpperCase() === 'PERSONAL'

/** Opens a listed Crew as the switcher does, and keeps each row's notice. */
function useCrewOpener(crews: RelayCrewEntry[]) {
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
  return { refusals, onOpen }
}

function CrewRows({ crews, label, refusals, onOpen }: {
  crews: RelayCrewEntry[]
  label: string
  refusals: Record<string, RowRefusal>
  onOpen: (endpointId: string) => void
}) {
  return (
    <ul aria-label={label} className="divide-y divide-border">
      {crews.map(c => (
        <SharedCrewRow key={c.endpointId} crew={c} refusal={refusals[c.endpointId]} onOpen={onOpen} />
      ))}
    </ul>
  )
}

/** The person's own relay Crews through the same gate as these cards: `crews`, empty while the
 *  list is hidden; `settled`, the list answered, was refused or is off, so none of theirs is
 *  unknown (false while unread or failed, as these cards' own empty text); `refresh`, the list's
 *  paced re-read. */
export function usePersonalRelayCrews(): { crews: RelayCrewEntry[]; settled: boolean; refresh: () => void } {
  // An embedded pane shows no list, so it reads none, like the list's other mounts.
  const { hidden, crews, pending, failed, refreshOnOpen } = useRelayViewerCrews(!isEmbeddedPane())
  const personal = useMemo(() => (hidden ? [] : crews.filter(isPersonal)), [hidden, crews])
  return { crews: personal, settled: !pending && !failed, refresh: refreshOnOpen }
}

/** The person's own relay Crews as rows of the page's "My Crews" section. */
export function PersonalRelayCrewRows({ crews }: { crews: RelayCrewEntry[] }) {
  const { t } = useTranslation()
  const { refusals, onOpen } = useCrewOpener(crews)
  if (crews.length === 0) return null
  return <CrewRows crews={crews} label={t('pages.settings.remoteCrewPanel.my_crews')} refusals={refusals} onOpen={onOpen} />
}

export default function SharedCrewsCards({ pageListsPersonalCrews = false }: {
  /** The page lists the person's own Crews in its own "My Crews" section (`PersonalRelayCrewRows`). */
  pageListsPersonalCrews?: boolean
} = {}) {
  const { t } = useTranslation()
  // An embedded pane shows no list, so it reads none, like the list's other mounts.
  const { hidden, crews, account, failed, offDomain } = useRelayViewerCrews(!isEmbeddedPane())
  // Which account the list was read for: said here, not in the Crew switcher,
  // whose Remote Crews group lists every remote Crew. Left out for an account
  // with no label; no e-mail, the gateway sends none.
  const provider = account ? accountProviderLabel(account.accountType, account.startUrl) : ''
  const { refusals, onOpen } = useCrewOpener(crews)
  if (hidden) return null
  const personal = pageListsPersonalCrews ? [] : crews.filter(isPersonal)
  const shared = crews.filter(c => !isPersonal(c))
  const myCrews = t('pages.settings.remoteCrewPanel.my_crews')
  return (
    <>
      {personal.length > 0 && (
        <section aria-label={myCrews} className="space-y-2">
          <PanelSectionHeader label={myCrews} count={personal.length} />
          <Card data-testid="personal-crews-card">
            <CrewRows crews={personal} label={myCrews} refusals={refusals} onOpen={onOpen} />
          </Card>
        </section>
      )}
      <section aria-label={t('components.sharedCrews.section_title')} className="space-y-2">
        <PanelSectionHeader label={t('components.sharedCrews.section_title')} count={shared.length} />
        <Card data-testid="shared-crews-card">
          <p className="text-[12px] text-muted mb-2">{t('components.sharedCrews.managed_by_admin')}</p>
          {provider && <p className="text-[12px] text-muted mb-2 break-words" data-testid="shared-crews-account">{t('app.signed_in_with', { provider })}</p>}
          {/* askAgent on: this tab's drafts live in the store. The rows below are the last list loaded. */}
          {failed && <ErrorNotice variant="inline" impact={crews.length > 0 ? 'partial' : 'blocking'} message={t(crews.length > 0 ? 'components.relayCrews.refresh_failed' : 'components.relayCrews.refusal_list_generic')} className="pb-2" testId="shared-crews-refresh-failed" askAgent />}
          {/* askAgent on, as above: a wrong dev setting is one the agent can find and explain. */}
          {offDomain && <ErrorNotice variant="inline" impact="partial" message={t('components.relayCrews.off_domain', { setting: RELAY_DOMAIN_SETTING })} className="pb-2" testId="shared-crews-off-domain" askAgent />}
          {shared.length === 0 ? (
            !failed && !offDomain && <div className="text-[13px] text-muted py-1" data-testid="shared-crews-empty">{t('components.sharedCrews.empty')}</div>
          ) : (
            <CrewRows crews={shared} label={t('components.sharedCrews.section_title')} refusals={refusals} onOpen={onOpen} />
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
