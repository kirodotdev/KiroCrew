import { lazy, Suspense, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { Navigate, useLocation } from 'react-router-dom'
import { BookOpen, Users, MessageSquareText, Webhook, Compass, Workflow, Library, FileCode2, Puzzle, Server, Zap } from 'lucide-react'
import { api } from '../api/client'
import SidePanelLayout from '../components/SidePanelLayout'
import ErrorBoundary from '../components/ErrorBoundary'
import ErrorNotice from '../components/ErrorNotice'
import { PinSurfaceButton } from '../components/PinSurfaceButton'
import SkillDraftingStatus from '../components/SkillDraftingStatus'
import { useIsMobile } from '../hooks/useIsMobile'
import { useProvider } from '../providers'
import KiroCrewAgentsPage from './KiroCrewAgentsPage'
import HooksPage from './HooksPage'
import { legacyConnectionsTarget } from './connections/connectionsLinks'
import { SkillsTab, PromptsTab, SteeringTab } from './overview'
import WorkflowLibraryTab from './overview/WorkflowLibraryTab'
import KiroPowersTab from './overview/KiroPowersTab'
import { useMcpShareRefusedCount } from './overview/mcpShareRefusedQuery'
import { CLIENT_SECRET_SERVER_PARAM } from './overview/mcpClientSecretLink'
import { ContentSkeleton } from '../components/ui'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_AUTOMATIONS } from '../utils/previewFlags'

// The custom-agent editor is a drill-in most sessions never open; its chunk is
// fetched on the first visit rather than riding in the dashboard shell.
const AgentTemplatesTab = lazy(() => import('./overview/AgentTemplatesTab'))

// The Knowledge tab is its own chunk: the sources list, the ingestion
// controls and the remote-source form are the largest first-party code on
// this page and only one of eight tabs reaches them, so they sit behind the
// same lazy boundary App.tsx gives its heavy pages (SessionsPage, MembersPage)
// rather than in the App chunk that scripts/check-bundle-size.mjs budgets.
const KnowledgePage = lazy(() => import('./KnowledgePage'))

// MCP Servers: the server list, the sharing hero and its gateway queries are
// their own chunk, fetched on the first visit to the tab.
const McpPage = lazy(() => import('./McpPage'))

// Automations (Feature Preview `automations`): its own chunk, fetched only when
// the preview is on and the tab is opened.
const AutomationsTab = lazy(() => import('./overview/AutomationsTab'))


export default function CapabilitiesPage() {
  const provider = useProvider()
  const isMobile = useIsMobile()
  const { t } = useTranslation()

  const { search, hash } = useLocation()
  const legacyTarget = legacyConnectionsTarget(search, hash)

  // Generated skill candidates wait for approval in the Skills tab's review
  // queue, which only renders while that tab is open. The page remembers the
  // last tab and opens on Crewmates otherwise, so without a count on the
  // Skills row a waiting candidate is invisible from every other tab. Same key
  // and fetcher as the queue itself, so the two read one cache entry and the
  // `skills.pending_changed` frame refreshes both.
  const { data: pendingSkills, error: pendingSkillsError } = useQuery<{ pending?: unknown[]; check_hours?: number | null }>({
    queryKey: ['skills-pending'],
    queryFn: () => api.skillsPending(),
  })
  // Undefined until the first answer and while no check for skills can run: then no hours and no last check show.
  const skillCheckHours = pendingSkills?.check_hours ?? undefined
  const pendingList = pendingSkills?.pending
  const pendingSkillCount = Array.isArray(pendingList) ? pendingList.length : 0
  // Shared servers waiting for an approval; the Customize rail row carries the
  // same count (shell/nav/railBadges.ts).
  const mcpWaitingCount = useMcpShareRefusedCount()
  const automationsPreview = usePreviewFlag(PREVIEW_AUTOMATIONS)
  // A failed read leaves the count at 0, which would read as "nothing is
  // waiting". The rail footer says the check failed instead, from every tab.
  const pendingSkillsNotice = pendingSkillsError ? (
    <>
      {/* No hand-off: the footer stays beside whichever tab is open, and the
          hand-off navigates to chat, unmounting that tab. A skill edit in
          progress lives only in the Skills tab's local state, with no leave
          guard to ask first, so the click would discard the draft. */}
      <ErrorNotice
        title={t('pages.capabilitiesPage.skills_awaiting_review_failed')}
        message={pendingSkillsError.message}
        messagePlacement="below"
        testId="capabilities-pending-skills-failure"
      />
    </>
  ) : undefined

  const tabs = useMemo(() => {
    // Three-group rail. Groups are display labels (SidePanelLayout keys group
    // membership on string identity), so each is computed once per render and
    // shared across its tabs; the memo below re-runs on language change via `t`.
    const groupAgent = t('pages.capabilitiesPage.group_agent')
    const groupKnowledge = t('pages.capabilitiesPage.group_knowledge_instructions')
    const groupAutomation = t('pages.capabilitiesPage.group_automation')
    return [
      { key: 'crews', label: t('pages.capabilitiesPage.crews_label'), icon: <Users size={16} />, description: t('pages.capabilitiesPage.crews_description'), group: groupAgent },
      // The custom agents crewmates and chats run. Beside Crewmates because a
      // crewmate is built from a custom agent; the tab manages the shared files
      // themselves.
      { key: 'templates', label: t('pages.capabilitiesPage.templates_label'), icon: <FileCode2 size={16} />, description: t('pages.capabilitiesPage.templates_description'), group: groupAgent },
      { key: 'skills', label: t('pages.capabilitiesPage.skills_label'), icon: <BookOpen size={16} />, description: t('pages.capabilitiesPage.skills_description'), group: groupAgent, badge: { count: pendingSkillCount, label: t('pages.capabilitiesPage.skills_awaiting_review', { count: pendingSkillCount }) } },
      // MCP Servers sits beside Skills: both are what the agent can use.
      // `view` (Sharing) is a drill-in, so a rail pick opens the Servers view.
      { key: 'mcp-servers', label: t('nav.mcp_servers'), icon: <Server size={16} />, description: t('pages.capabilitiesPage.mcp_servers_description'), group: groupAgent, drillInParams: ['view', CLIENT_SECRET_SERVER_PARAM], badge: { count: mcpWaitingCount, label: t('pages.capabilitiesPage.mcp_servers_waiting', { count: mcpWaitingCount }) } },
      // Powers and Agent Plugins installed for Kiro, listed read-only: none is
      // loaded yet, and each row says why (agent-plugins spec §6).
      { key: 'powers', label: t('pages.capabilitiesPage.powers_label'), icon: <Puzzle size={16} />, description: t('pages.capabilitiesPage.powers_description'), group: groupAgent },
      // Knowledge lives here rather than on the main rail: its consumer is the
      // agent (retrieval), and the human's intent on this surface is "manage
      // what the agent knows" — the same asset-management intent as Prompts and
      // Steering. The old /knowledge route redirects (App.tsx). `Library`, not
      // `BookOpen`: Skills already carries BookOpen in this same rail.
      // `fixedContent`: the page is a full-height flex shell (graph view,
      // Virtuoso-style internal scrolling), so its pane must contain it.
      { key: 'knowledge', label: t('pages.capabilitiesPage.knowledge_label'), icon: <Library size={16} />, description: t('pages.capabilitiesPage.knowledge_description'), group: groupKnowledge, fixedContent: true },
      { key: 'prompts', label: t('pages.capabilitiesPage.prompts_label'), icon: <MessageSquareText size={16} />, description: t('pages.capabilitiesPage.prompts_description', { registry: provider.labels.pluginRegistryName || 'packages' }), group: groupKnowledge },
      { key: 'steering', label: t('pages.capabilitiesPage.steering_label'), icon: <Compass size={16} />, description: t('pages.capabilitiesPage.steering_description'), group: groupKnowledge },
      { key: 'hooks', label: t('pages.capabilitiesPage.hooks_label'), icon: <Webhook size={16} />, description: t('pages.capabilitiesPage.hooks_description'), group: groupAutomation },
      { key: 'workflows', label: t('pages.capabilitiesPage.workflows_label'), icon: <Workflow className="lucide-inline" />, description: t('pages.capabilitiesPage.workflows_description'), group: groupAutomation },
      // Everything that starts work on its own, read-only; only while its preview is on.
      ...(automationsPreview ? [{ key: 'automations', label: t('pages.capabilitiesPage.automations_label'), icon: <Zap size={16} />, group: groupAutomation }] : []),
    ]
    // `t` is a real dependency, not decoration: it subscribes to the language, so
    // a memo keyed only on `provider` would keep whichever language's labels it
    // first computed and the rail would stay in the old language after a switch.
  }, [provider, t, pendingSkillCount, mcpWaitingCount, automationsPreview])

  // Before the layout mounts: it would otherwise remember a tab that is gone.
  if (legacyTarget) return <Navigate to={legacyTarget} replace />

  return (
    <SidePanelLayout title={t('pages.capabilitiesPage.agent_capabilities')} tabs={tabs} rememberKey="capabilities" footer={pendingSkillsNotice} headerRight={<PinSurfaceButton defaultTab={tabs[0]?.key} />}>
      {tab => <>
        {tab === 'crews' && <KiroCrewAgentsPage embedded />}
        {/* ErrorBoundary around the lazy chunk: a stale chunk request after a
            deploy rejects the import, and without a local boundary that rejection
            would replace the whole dashboard with the app-shell error screen. */}
        {tab === 'templates' && <ErrorBoundary><Suspense fallback={<ContentSkeleton rows={6} />}><AgentTemplatesTab /></Suspense></ErrorBoundary>}
        {/* A phone's open tab has no rail footer to report a failed read. No hand-off: a skill edit may be unsaved. */}
        {tab === 'skills' && <><SkillDraftingStatus reportsFailure={isMobile} className="mb-2" showsLast={skillCheckHours !== undefined} /><SkillsTab checkHours={skillCheckHours} /></>}
        {tab === 'mcp-servers' && <ErrorBoundary><Suspense fallback={<ContentSkeleton rows={6} />}><McpPage embedded /></Suspense></ErrorBoundary>}
        {tab === 'powers' && <KiroPowersTab />}
        {/* ErrorBoundary preserves the crash isolation the /knowledge route
            used to provide: the page lazy-loads the Graph chunk, and a stale
            chunk after a deploy would otherwise reject through to the root
            boundary and take the whole dashboard down with it. The Suspense
            covers the page's own chunk the same way, with the skeleton the
            Templates tab shows while its chunk loads: a null fallback leaves
            the pane empty on the first visit after a deploy. */}
        {tab === 'knowledge' && <ErrorBoundary><Suspense fallback={<ContentSkeleton rows={6} />}><KnowledgePage embedded /></Suspense></ErrorBoundary>}
        {tab === 'steering' && <SteeringTab />}
        {tab === 'hooks' && <HooksPage embedded />}
        {tab === 'prompts' && <PromptsTab />}
        {tab === 'workflows' && <WorkflowLibraryTab />}
        {tab === 'automations' && <ErrorBoundary><Suspense fallback={<ContentSkeleton rows={6} />}><AutomationsTab /></Suspense></ErrorBoundary>}
      </>}
    </SidePanelLayout>
  )
}
