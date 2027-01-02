import { type ReactNode, type Ref } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Check, Clock, ExternalLink, Loader2, Settings2, ShieldAlert, Target, X, Zap } from 'lucide-react'
import { api } from '../api/client'
import type { AppContributor } from '../types'
import { isRegistrySourced, type InstalledApp, type RegistryApp, type StagedGrantRows } from '../components/appstore/types'
import type { BrowserVerb } from '../components/appstore/browserVerbs'
import type { DesktopCapability } from '../components/appstore/desktopCapabilities'
import { appDescription, appDisplayName, appHighlights, appUseCases, appConfiguration } from '../components/appstore/appManifest'
import { memoryRequested } from '../components/appstore/memoryAccessLabel'
import { permissionTitle } from '../components/appstore/permissionTitles'
import SessionApprovalModes from '../components/appstore/SessionApprovalModes'
import { callsChannelApprove } from '../components/appstore/TrustAppModal'
import AppAutoUpdateCard from '../components/appstore/AppAutoUpdateCard'
import ErrorNotice from '../components/ErrorNotice'
import { Btn, Card, CardTitle } from '../components/ui'
import { fmtDateNumeric, fmtNumber, fmtList } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { findReport } from '../utils/errorReport'
import AppDetailBotGrants from './AppDetailBotGrants'
import AppDetailUnattendedTools from './AppDetailUnattendedTools'
import AppDetailCrewApiNotGiven, { CrewApiGivenBox, permissionsCardHasRows } from './AppDetailCrewApiNotGiven'
import AppDetailOwnerCeilings from './AppDetailOwnerCeilings'
import AppDetailOwnerActionGrants from './AppDetailOwnerActionGrants'
import AppDetailBrowserSites from './AppDetailBrowserSites'
import AppDetailLinks, { appRepoLinks } from './AppDetailLinks'
import AppDetailTags from './AppDetailTags'
import {
  AppDetailAgentTools, BrowserRecipesBox, BrowserVerbsBox, ChatLaunchBox, ChatSlotsBox,
  ConnectionCallsBox, DesktopCapabilitiesBox, FlagGrantBoxes, HarnessRequirementsBox, HiddenSessionsBox, KiroOperationsBox, UserSessionReachBox,
  WebhookConnectionsBox, WebhookSourceBox, WorkerAutoApproveBox, knownBrowserVerbs, knownDesktopCapabilities, reachVerbs,
} from './AppDetailGrantBoxes'

type AppDetailContentApp = RegistryApp
  & Pick<StagedGrantRows, 'agentToolsGrant' | 'browserGrant' | 'browserRecipesGrant' | 'kiroOperationsGrant' | 'connectionCallsGrant' | 'harnessRequirementsGrant' | 'crewApiGrant' | 'ownerActionsGrant' | 'membersGrant' | 'unattendedGrant' | 'slackGrant' | 'podsGrant' | 'pullRequestsGrant' | 'hostsGrant'>
  & Partial<Pick<InstalledApp, 'installedAt' | 'source'>> & {
    manifest?: Pick<InstalledApp['manifest'], 'agents' | 'skills' | 'crons' | 'repo' | 'minKiroCrewVersion'> & {
      permissions?: InstalledApp['manifest']['permissions'] & { memory?: boolean | string }
      ownerCeilings?: unknown
    }
  }

// The page calls this even when showing its loader, so refreshes do not
// change when contributor requests are cancelled.
export function useAppDetailContentState(app: AppDetailContentApp | null) {
  const queryClient = useQueryClient()
  // Contributors row (Details panel). Prefer the registry/manifest repo, then the
  // git URL the app was trusted from, then its source. GitHub-only in v1; a
  // non-GitHub value leaves the row hidden (the backend also returns [] for one).
  // The row hides entirely unless a GitHub repo URL resolves and the fetch
  // yields entries or fails; a failure is kept apart from `[]` so it does not
  // read as "no contributors".
  const repoUrl = [app?.repo, app?.manifest?.repo, app?.trustRepository, app?.source].find(
    (v): v is string => typeof v === 'string' && /^https:\/\/github\.com\//i.test(v),
  ) || ''
  const contribKey = ['app-contributors', repoUrl]
  const contribQuery = useQuery({
    queryKey: contribKey,
    queryFn: () => api.appContributors(repoUrl),
    enabled: !!repoUrl,
    // A missing gh does not fix itself between attempts; the notice's Retry does.
    retry: false,
  })
  const contributors: AppContributor[] = contribQuery.data?.contributors || []
  const contribLoading = contribQuery.isFetching && !contribQuery.isSuccess
  const contribError = contribQuery.error ? (contribQuery.error instanceof Error ? contribQuery.error.message : String(contribQuery.error)) : ''
  /** Retry bypasses the server's cached contributors (`refresh`); a failure
   *  lands in the query's own error state, so the rejection is not rethrown. */
  const retryContributors = () => {
    void queryClient.fetchQuery({ queryKey: contribKey, queryFn: () => api.appContributors(repoUrl, true), staleTime: 0, retry: false }).catch(() => {})
  }
  return { repoUrl, contributors, contribLoading, contribError, retryContributors }
}

export function AppDetailInstallLog({
  installDone, error, installRefusedForGood, installed, installLog, installLogRef, onClose,
}: {
  installDone: boolean
  error: string
  installRefusedForGood: boolean
  installed: boolean
  installLog: string
  installLogRef: Ref<HTMLPreElement>
  onClose: () => void
}) {
  return (
    <Card>
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-2">
          {!installDone && <Loader2 size={14} className="animate-spin text-accent" />}
          {installDone && !error && <Check size={14} className="text-ok" />}
          {installDone && error && !installRefusedForGood ? (
            /* The failure headline is the shared surface, not a bespoke
               "Fix with AI" button. The hand-off resolves the journal entry
               `reportInstallFailure` wrote for this exact message, so it
               carries the log tail the old button pasted by hand. The
               message itself already shows in the page banner above; this
               row states the outcome. */
            <ErrorNotice
              variant="inline"
              message={i18nT('pages.appDetailPage.install_failed')}
              report={findReport(error)}
              askAgent
            />
          ) : (
            /* Under the permanent desktop refusal's banner the row is a
               plain title naming what the panel is -- the log -- not the
               outcome: the banner already carries the explanation, the
               agent hand-off and the one dismiss, and a second red notice
               with its own copies of both left a reader unable to tell why
               there were two or which dismiss clears what. The log stays
               reachable beneath it. The title takes the verb of the path
               the banner took (Update on an installed app), so the panel
               under an update-verbed banner is not named for an install. */
            <CardTitle>
              {!installDone
                ? i18nT('pages.appDetailPage.installing')
                : error
                  ? installed
                    ? i18nT('pages.appDetailPage.update_log')
                    : i18nT('pages.appDetailPage.install_log')
                  : i18nT('pages.appDetailPage.install_complete')}
            </CardTitle>
          )}
        </div>
        <div className="flex items-center gap-2">
          {/* One dismiss while the refusal banner is up -- the banner's,
              which drops this panel too. */}
          {installDone && !installRefusedForGood && (
            <button className="text-muted hover:text-text transition-colors p-1" onClick={onClose} aria-label={i18nT('pages.appDetailPage.close')}>
              <X size={14} />
            </button>
          )}
        </div>
      </div>
      <pre
        ref={installLogRef}
        className="bg-bg border border-border rounded-lg p-3 text-[12px] text-muted whitespace-pre-wrap font-mono max-h-64 overflow-y-auto"
      >{installLog || (installDone ? '' : i18nT('pages.appDetailPage.starting_install'))}</pre>
    </Card>
  )
}

interface AppDetailContentProps {
  app: AppDetailContentApp
  state: ReturnType<typeof useAppDetailContentState>
  canUpdate: boolean
  staged: {
    stagedApi: string[]
    stagedEvents: string[]
    stagedWorkerAutoApprove: boolean
    stagedUserSessionReach: string[]
    stagedDesktopCapabilities: DesktopCapability[]
    stagedBrowser: BrowserVerb[]
  }
  onGrantsChanged: () => void
  /** The gateway's words for an approval it stored that is not in effect yet, shown by
   * the page above its cards ('' clears them). */
  onApprovalHeld?: (held: string) => void
  /** The page's notice for the rest of an enable reply ('' clears it). */
  onActionNotice?: (notice: string) => void
  screenshots: ReactNode
  mcpServers: ReactNode
  originDetails: ReactNode
  /** This page has no Disable button for the App. */
  offInLibrary?: boolean
  /** The approval notice already says the approval could not be read. */
  unreadableSaidAbove?: boolean
}

export default function AppDetailContent({
  app, state, canUpdate, staged, onGrantsChanged, onApprovalHeld, onActionNotice, screenshots, mcpServers, originDetails, offInLibrary, unreadableSaidAbove,
}: AppDetailContentProps) {
  const { repoUrl, contributors, contribLoading, contribError, retryContributors } = state
  const { stagedApi, stagedEvents, stagedWorkerAutoApprove, stagedUserSessionReach, stagedDesktopCapabilities, stagedBrowser } = staged
  // Resource lists, derived once. `manifest` is absent for a registry-only app,
  // and `normalizeInstalledApp` fills the lists for an installed one — so the
  // fallback here is the registry case, not a defence against a partial
  // manifest, and nothing below re-asserts past it (#3689).
  const agents = app.manifest?.agents || []
  const skills = app.manifest?.skills || []
  const crons = app.manifest?.crons || []
  // Source-repo and issue-tracker links for the Details card, built from the
  // repo string the card shows. appRepoLinks says which values become links.
  const { repoUrl: sourceRepoUrl, issuesUrl } = appRepoLinks(app.repo)

  // Resolve untrusted registry metadata once and use the same normalized arrays
  // for both visibility and content. Reading the raw field for visibility would
  // render an empty titled card when a third-party index supplied a string or a
  // mixed array that the resolver correctly rejects.
  const useCases = appUseCases(app)
  const configuration = appConfiguration(app)

  return (
    <>
      {/* Description */}
      <Card>
        <p className="text-sm text-muted leading-relaxed">{appDescription(app)}</p>
      </Card>

      {screenshots}

      {/* Concise operator guidance, kept separate from the marketing feature list. */}
      {(useCases.length > 0 || configuration.length > 0) && (
        <div className="grid grid-cols-[repeat(auto-fit,minmax(280px,1fr))] gap-4 mb-4">
          {useCases.length > 0 && (
            <Card>
              <CardTitle>
                <Target className="lucide-inline text-accent" />{' '}
                {i18nT('pages.appDetailPage.use_cases')}
              </CardTitle>
              <div className="grid gap-2 mt-2">
                {useCases.map((item, i) => (
                  <div key={i} className="flex items-start gap-2.5 text-[13px] text-text">
                    <span className="mt-[7px] size-1.5 rounded-full bg-accent shrink-0" />
                    <span>{item}</span>
                  </div>
                ))}
              </div>
            </Card>
          )}
          {configuration.length > 0 && (
            <Card>
              <CardTitle>
                <Settings2 className="lucide-inline text-accent" />{' '}
                {i18nT('pages.appDetailPage.configuration')}
              </CardTitle>
              <div className="grid gap-2 mt-2">
                {configuration.map((item, i) => (
                  <div key={i} className="flex items-start gap-2.5 text-[13px] text-text">
                    <span className="mt-[7px] size-1.5 rounded-full bg-accent shrink-0" />
                    <span>{item}</span>
                  </div>
                ))}
              </div>
            </Card>
          )}
        </div>
      )}

      {/* Features */}
      {(app.highlights || []).length > 0 && (
        <Card>
          <CardTitle>{i18nT('pages.appDetailPage.features')}</CardTitle>
          <div className="grid gap-2 mt-2">
            {appHighlights(app).map((h, i) => (
              <div key={i} className="flex items-start gap-2.5 text-[13px] text-text">
                <Check size={13} className="text-ok mt-0.5 shrink-0" />
                <span>{h}</span>
              </div>
            ))}
          </div>
        </Card>
      )}

      {/* Info grid */}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(280px,1fr))] gap-4 mt-4">
        {/* Permissions (transparency) */}
        {app.manifest?.permissions && permissionsCardHasRows(app.manifest.permissions, app.crewApiGrant?.approved) && (
          <Card>
            <CardTitle>{i18nT('pages.appDetailPage.permissions')}</CardTitle>
            <div className="grid gap-2 mt-2 text-[13px]">
              <CrewApiGivenBox approved={app.crewApiGrant?.approved} />
              {(app.manifest.permissions.api || []).length > 0 && (
                <div>
                  <div className="text-muted text-[11px] uppercase tracking-wider mb-1">{permissionTitle('api', app.manifest.permissions.api)}</div>
                  <div className="flex flex-wrap gap-1">
                    {(app.manifest.permissions.api || []).map((p: string) => (
                      <code key={p} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">
                        {p}
                        {stagedApi.includes(p) && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
                      </code>
                    ))}
                  </div>
                </div>
              )}
              {(app.manifest.permissions.events || []).length > 0 && (
                <div>
                  <div className="text-muted text-[11px] uppercase tracking-wider mb-1">{permissionTitle('events', app.manifest.permissions.events)}</div>
                  <div className="flex flex-wrap gap-1">
                    {(app.manifest.permissions.events || []).map((e: string) => (
                      <code key={e} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">
                        {e}
                        {stagedEvents.includes(e) && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
                      </code>
                    ))}
                  </div>
                </div>
              )}
              {(app.manifest.permissions.mcpTools || []).length > 0 && (
                <div>
                  <div className="text-muted text-[11px] uppercase tracking-wider mb-1">{permissionTitle('mcpTools', app.manifest.permissions.mcpTools)}</div>
                  <div className="flex flex-wrap gap-1">
                    {(app.manifest.permissions.mcpTools || []).map((t: string) => (
                      <code key={t} className="bg-ok-subtle border border-ok/20 px-1.5 py-0.5 rounded text-[11px] text-ok-text">{t}</code>
                    ))}
                  </div>
                </div>
              )}
              {app.manifest.permissions.sessionApproval && (
                <div className="rounded-md border border-warn/30 bg-warn-subtle px-2.5 py-2">
                  {/* Plain words first: the manifest key alone told a reader nothing
                      about what the app can do to their sessions. The key stays as
                      the secondary label so it matches the manifest they may read. */}
                  <div className="flex items-start gap-2 text-text">
                    <ShieldAlert size={13} className="mt-[2px] shrink-0 text-warn" />
                    <span>{i18nT('pages.appDetailPage.session_approval_desc')}</span>
                  </div>
                  {app.manifest.permissions.memberThreads && (
                    <div className="mt-1 text-text">
                      {i18nT('pages.appDetailPage.session_approval_member_threads')}
                    </div>
                  )}
                  {callsChannelApprove(app.manifest.permissions.api || []) && (
                    <>
                      <div className="mt-1 text-text">{i18nT('components.appstore.trustAppModal.session_approval_channels')}</div>
                      <div className="mt-1 text-text">{i18nT('components.appstore.trustAppModal.session_approval_channels_lasting')}</div>
                    </>
                  )}
                  <SessionApprovalModes
                    className="mt-1.5 text-[12px]"
                    label={i18nT('pages.appDetailPage.session_approval_modes')}
                  />
                  <div className="mt-1.5 text-[11px] text-muted">
                    {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>sessionApproval</code>
                    {app.manifest.permissions.memberThreads && <>, <code>memberThreads</code></>}
                  </div>
                </div>
              )}
              {app.manifest.permissions.workerAutoApprove && <WorkerAutoApproveBox staged={stagedWorkerAutoApprove} />}
              <FlagGrantBoxes app={app} />
              {app.manifest.permissions.chatSlots === true && <ChatSlotsBox />}
              {app.manifest.permissions.hiddenSessions === true && <HiddenSessionsBox />}
              <ChatLaunchBox declared={app.manifest.permissions.chatLaunch} />
              <UserSessionReachBox declared={reachVerbs(app.manifest.permissions.reachableByUserSessions)} staged={stagedUserSessionReach} />
              <DesktopCapabilitiesBox declared={knownDesktopCapabilities(app.manifest.permissions.desktopCapabilities)} staged={stagedDesktopCapabilities} />
              <BrowserVerbsBox declared={knownBrowserVerbs(app.manifest.permissions.browser)} staged={stagedBrowser} preview={app.browserGrant?.preview} />
              <KiroOperationsBox grant={app.kiroOperationsGrant} />
              <ConnectionCallsBox grant={app.connectionCallsGrant} />
              <HarnessRequirementsBox grant={app.harnessRequirementsGrant} />
              <BrowserRecipesBox grant={app.browserRecipesGrant} appName={app.name} enabled={app.enabled} onChanged={onGrantsChanged} />
              {app.manifest.permissions.webhookSource === true && <WebhookSourceBox source={app.name} />}
              {app.manifest.permissions.webhookConnections === true && <WebhookConnectionsBox />}
              <div className="flex flex-wrap gap-3 text-[12px] text-muted mt-1">
                {app.manifest.permissions.storage && <span className="flex items-center gap-1">{permissionTitle('storage', true)}</span>}
                {app.manifest.permissions.cron && <span className="flex items-center gap-1">{permissionTitle('cron', true)}</span>}
                {app.manifest.permissions.network && <span className="flex items-center gap-1">{permissionTitle('network', true)}</span>}
                {memoryRequested(app.manifest.permissions.memory) && <span className="flex items-center gap-1">{permissionTitle('memory', app.manifest.permissions.memory)}</span>}
              </div>
            </div>
          </Card>
        )}

        {app.installed && <><AppDetailCrewApiNotGiven appName={app.name} label={appDisplayName(app)} enabled={!!app.enabled} declined={app.crewApiGrant?.declined} approved={app.crewApiGrant?.approved} onChanged={onGrantsChanged} onApprovalHeld={onApprovalHeld} onActionNotice={onActionNotice} /><AppDetailBotGrants appName={app.name} declared={app.manifest?.permissions?.bots} crewApi={app.manifest?.permissions?.crewApi} /><AppDetailBrowserSites appName={app.name} onChanged={onGrantsChanged} /><AppDetailOwnerCeilings appName={app.name} declared={app.manifest?.ownerCeilings} /><AppDetailUnattendedTools label={appDisplayName(app)} enabled={!!app.enabled} approved={app.crewApiGrant?.approved} unknown={app.crewApiGrant?.unknown} declared={app.manifest?.permissions} ownBots={app.crewApiGrant?.ownBots} offInLibrary={offInLibrary} unreadableSaidAbove={unreadableSaidAbove} /><AppDetailOwnerActionGrants appName={app.name} declared={!!app.ownerActionsGrant} /><AppDetailAgentTools appName={app.name} enabled={!!app.enabled} grant={app.agentToolsGrant} onChanged={onGrantsChanged} /></>}

        {mcpServers}

        {/* Automatic updates: only where the gateway could update this app itself. */}
        {app.installed && canUpdate && isRegistrySourced(app) && <AppAutoUpdateCard name={app.name} />}
        <AppDetailTags tags={app.tags} />

        {/* Resources (installed only) */}
        {app.installed && (agents.length > 0 || skills.length > 0 || crons.length > 0) && (
          <Card>
            <CardTitle>{i18nT('pages.appDetailPage.resources')}</CardTitle>
            <div className="grid gap-1.5 mt-2 text-[13px]">
              {agents.length > 0 && (
                <div className="flex items-start gap-2 text-muted">
                  <Bot size={13} className="mt-0.5 shrink-0" />
                  <div>{fmtList(agents.map((a: string) => String(a.split('/').pop()?.replace('.json', '') ?? '')), { style: 'narrow' })}</div>
                </div>
              )}
              {skills.length > 0 && (
                <div className="flex items-start gap-2 text-muted">
                  <Zap size={13} className="mt-0.5 shrink-0" />
                  <div>{fmtList(skills.map((s: string) => String(s.split('/').pop() ?? '')), { style: 'narrow' })}</div>
                </div>
              )}
              {crons.length > 0 && (
                <div className="flex items-start gap-2 text-muted">
                  <Clock size={13} className="mt-0.5 shrink-0" />
                  <div>{fmtList(crons.map((c) => String(c.name ?? '')), { style: 'narrow' })}</div>
                </div>
              )}
            </div>
          </Card>
        )}

        {/* Metadata */}
        <Card>
          <CardTitle>{i18nT('pages.appDetailPage.details')}</CardTitle>
          <div className="grid gap-1.5 mt-2 text-[13px] text-muted">
            {app.repo && (
              sourceRepoUrl ? (
                <div className="flex items-center gap-1.5 flex-wrap">
                  <span className="shrink-0">{i18nT('pages.appDetailPage.repository')}</span>
                  <a
                    href={sourceRepoUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-accent no-underline hover:underline break-all"
                  >
                    {app.repo}
                    <ExternalLink size={12} className="shrink-0" aria-hidden="true" />
                  </a>
                </div>
              ) : (
                <div>{i18nT('pages.appDetailPage.repository')} {app.repo}</div>
              )
            )}
            {issuesUrl && (
              <div className="flex items-center gap-1.5 flex-wrap">
                <a
                  href={issuesUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-accent no-underline hover:underline"
                >
                  {i18nT('pages.appDetailPage.report_issue')}
                  <ExternalLink size={12} className="shrink-0" aria-hidden="true" />
                </a>
              </div>
            )}
            <AppDetailLinks links={app.links} />
            {typeof app.stargazersCount === 'number' && <div>{i18nT('pages.appDetailPage.github_stars_2', { value: fmtNumber(app.stargazersCount) })}</div>}
            {app.author && <div>{i18nT('pages.appDetailPage.author')} {app.author}</div>}
            {repoUrl && (contribLoading || contributors.length > 0 || contribError) && (
              <div className="flex items-start gap-2 flex-wrap">
                <span className="shrink-0">{i18nT('pages.appDetailPage.contributors')}</span>
                {contribLoading ? (
                  <div className="flex gap-1.5">
                    {[0, 1, 2].map(i => (
                      <span
                        key={i}
                        className="inline-block h-[22px] w-16 rounded-full animate-pulse"
                        style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}
                      />
                    ))}
                  </div>
                ) : contribError ? (
                  /* Read-only details row: the hand-off has nothing to lose. */
                  <ErrorNotice
                    message={contribError} impact="minor" askAgent
                    actions={<Btn onClick={retryContributors}>{i18nT('pages.appDetailPage.retry')}</Btn>}
                  />
                ) : (
                  <div className="flex items-center gap-1.5 flex-wrap">
                    {contributors.slice(0, 6).map(c => (
                      <span
                        key={c.login}
                        title={c.name}
                        className="inline-flex items-center gap-1.5 rounded-full pl-0.5 pr-2 py-0.5"
                        style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)' }}
                      >
                        <span
                          className="relative inline-flex h-[18px] w-[18px] items-center justify-center overflow-hidden rounded-full text-[10px]"
                          style={{ background: 'var(--accent-subtle)', color: 'var(--accent)' }}
                        >
                          <span>{(c.name || c.login).slice(0, 1).toUpperCase()}</span>
                          {c.avatarUrl && /^https:\/\/[^"')(\s]+$/.test(c.avatarUrl) && (
                            <span
                              aria-hidden="true"
                              className="absolute inset-0 rounded-full"
                              style={{ backgroundImage: `url("${c.avatarUrl}")`, backgroundSize: 'cover', backgroundPosition: 'center' }}
                            />
                          )}
                        </span>
                        <span className="text-[12px]">{c.name}</span>
                      </span>
                    ))}
                    <a
                      href={`${repoUrl.replace(/\.git$/, '').replace(/\/$/, '')}/graphs/contributors`}
                      target="_blank"
                      rel="noreferrer noopener"
                      className="inline-flex items-center rounded-full px-2 py-0.5 text-[12px] no-underline"
                      style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--muted)' }}
                    >
                      {i18nT('pages.appDetailPage.all_contributors')}
                    </a>
                  </div>
                )}
              </div>
            )}
            {app.installedAt && <div>{i18nT('pages.appDetailPage.installed_on', { date: fmtDateNumeric(app.installedAt) })}</div>}
            {originDetails}
            {app.manifest?.minKiroCrewVersion && <div>{i18nT('pages.appDetailPage.min_product_version', { version: app.manifest.minKiroCrewVersion })}</div>}
            {app.platform?.os && <div>{i18nT('pages.appDetailPage.platform_list', { os: fmtList(app.platform.os.map((o) => String(o ?? '')), { style: 'narrow' }) })}</div>}
          </div>
        </Card>
      </div>
    </>
  )
}
