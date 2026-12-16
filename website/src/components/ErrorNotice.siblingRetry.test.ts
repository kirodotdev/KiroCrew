/**
 * A Retry a page draws beside its notice, outside it, hides while that notice
 * shows only the wait line (`HiddenWhileWaiting`), so the connection banner's
 * Retry is the one on screen during an outage.
 *
 * The scan: an `<ErrorNotice>` whose `message` (or props spread) is not one
 * fixed catalog sentence, followed within 7 lines by a `<Btn>`/`<button>` whose next lines
 * mention refetch, retry, try_again, reload or refresh, with no
 * `HiddenWhileWaiting` on that control. A notice with a fixed sentence of its
 * own keeps its card during an outage, so its Retry is explained and is not
 * counted. App SDK embeds, built-in app copies and pop-out windows draw no
 * banner, so they are not scanned.
 *
 * KNOWN lists the sites not moved yet, per file. It only shrinks: a new site
 * fails, and so does a file whose count dropped until its entry is lowered.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = join(__dirname, '..')
const SKIP = [/^app-sdk\//, /^apps\/[^/]+\//, /^pages\/AppPopoutFrame\.tsx$/]
const RETRY = /refetch|retry|try_again|reload|refresh/i
const CONTROL = /<(Btn|button)\b/
const FIXED = /^(?:\{\s*(?:i18nT|t)\(\s*['"][\w.]+['"]\s*\)\s*\}|"[^"]*")/

const KNOWN: Record<string, number> = {
  'apps/BuiltinAppRoute.tsx': 1,
  'cards/CardResultLine.tsx': 1,
  'cards/ChangeCard.tsx': 1,
  'components/AppHost.tsx': 1,
  'components/AwsConsentGate.tsx': 1,
  'components/ChatPanePickerMenus.tsx': 1,
  'components/CliPanel.tsx': 1,
  'components/CrewAvatarLibraryTab.tsx': 1,
  'components/InstancesViewport.tsx': 1,
  'components/IssuePanel.tsx': 2,
  'components/KasLoginGate.tsx': 2,
  'components/McpBrowserModal.tsx': 1,
  'components/MobileConnectModal.tsx': 1,
  'components/ModelEffortDropdown.tsx': 1,
  'components/ProjectPicker.tsx': 1,
  'components/PullRequestPanel.tsx': 1,
  'components/SkillPickerMenu.tsx': 1,
  'components/SlashCommandMenu.tsx': 1,
  'components/appstore/GitMissingNotice.tsx': 1,
  'components/crew/CrewEditorNextDialog.tsx': 1,
  'components/library/LiveSiteLink.tsx': 1,
  'components/library/SessionDocPreview.tsx': 1,
  'components/markdown/ClosedSessionNotice.tsx': 1,
  'components/milestones/MilestonesSheet.tsx': 1,
  'linkPreview/LinkPreviewLayer.tsx': 1,
  'pages/AppDetailPage.tsx': 1,
  'pages/AppPage.tsx': 1,
  'pages/ArtifactDeployPage.tsx': 3,
  'pages/ArtifactsPage.tsx': 1,
  'pages/ArtifactsPageSections.tsx': 1,
  'pages/MigrationPage.tsx': 1,
  'pages/ScheduleCrewmateRosterNotice.tsx': 1,
  'pages/chat-sidebar/CreatorFilter.tsx': 1,
  'pages/chat-sidebar/SearchDock.tsx': 2,
  'pages/chat/BrowserLiveCardViews.tsx': 1,
  'pages/chat/FilesHomePanel.tsx': 1,
  'pages/chat/KnowledgePicker.tsx': 1,
  'pages/chat/command-center/SessionDashboardsPage.tsx': 1,
  'pages/chat/command-center/SessionStatusFrame.tsx': 1,
  'pages/chat/crew-window/CrewChatWindow.tsx': 2,
  'pages/developer/StrandsProvidersCard.tsx': 1,
  'pages/knowledge/KnowledgeGraph.tsx': 1,
  'pages/knowledge/SettingsTab.tsx': 1,
  'pages/members/CrewDynamicDashboard.tsx': 1,
  'pages/members/CrewProfileSettings.tsx': 1,
  'pages/members/FargateCrewView.tsx': 1,
  'pages/members/MembersPageThread.tsx': 1,
  'pages/overview/EmbeddingSetupStatus.tsx': 1,
  'pages/overview/KiroPowersTab.tsx': 1,
  'pages/overview/MemoryGraphTab.tsx': 1,
  'pages/overview/MemoryRecordsEditor.tsx': 1,
  'pages/overview/PromptsTab.tsx': 1,
  'pages/overview/TokenStackedAreaChart.tsx': 1,
  'pages/overview/WorkflowLibraryTab.tsx': 1,
  'pages/overview/memoryGraph/GraphNotices.tsx': 2,
  'pages/overview/memoryPage/MemoryAudit.tsx': 2,
  'pages/overview/memoryPage/MemoryList.tsx': 2,
  'pages/overview/memoryRecordParts.tsx': 1,
  'pages/settings/ChatPanel.tsx': 3,
  'pages/settings/ComputerUseSetupDialog.tsx': 1,
  'pages/settings/DecisionsProviderPicker.tsx': 1,
  'pages/settings/DisplayPanel.tsx': 1,
  'pages/settings/McpManagement.tsx': 1,
  'pages/settings/McpManagementHero.tsx': 1,
  'pages/settings/SsmInvite.tsx': 1,
  'pages/settings/TailscaleInvites.tsx': 1,
  'pierre/PierreImpl.tsx': 1,
  'pierre/PierreWorkspaceTreeImpl.tsx': 2,
}

function files(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) files(p, out)
    else if (name.endsWith('.tsx') && !name.includes('.test.')) out.push(p)
  }
  return out
}

function unguardedSites(text: string): number {
  const lines = text.split('\n')
  let count = 0
  for (let i = 0; i < lines.length; i++) {
    if (!/<ErrorNotice(\s|$)/.test(lines[i])) continue
    let end = i
    while (end < Math.min(lines.length - 1, i + 15) && !lines[end].includes('/>')) end++
    const tag = lines.slice(i, end + 1).join('\n')
    // A message given through a props spread ({...loadFailure(...)}) is not a fixed sentence either.
    const message = /message=(.*)/.exec(tag)?.[1].trim() ?? (/\{\s*\.\.\./.test(tag) ? '{...}' : null)
    if (!message || FIXED.test(message)) continue
    const after = lines.slice(end + 1, end + 8)
    const at = after.findIndex((line, k) => CONTROL.test(line) && RETRY.test(after.slice(k, k + 7).join('\n')))
    if (at < 0) continue
    if (after.slice(Math.max(0, at - 2), at + 1).some(line => line.includes('HiddenWhileWaiting'))) continue
    count++
  }
  return count
}

describe('a Retry beside a notice hides while the notice waits', () => {
  it('no new unguarded site, and KNOWN only shrinks', () => {
    const found: Record<string, number> = {}
    for (const path of files(SRC)) {
      const rel = relative(SRC, path).split(sep).join('/')
      if (SKIP.some(re => re.test(rel))) continue
      const n = unguardedSites(readFileSync(path, 'utf8'))
      if (n > 0) found[rel] = n
    }
    expect(found).toEqual(KNOWN)
  })
})
