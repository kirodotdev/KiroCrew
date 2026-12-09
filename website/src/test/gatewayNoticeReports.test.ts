/**
 * A notice that shows a gateway failure in its own translated words passes that
 * failure's report (`report={reportForError(err)}`): the api client records every
 * failed gateway call, and the report is the only link from such a notice to it.
 * The agent hand-off reads it to name the failing call, and the offline band
 * (#34355) reads it to tell a gateway failure from one the browser raised.
 * This scan finds every `<ErrorNotice>` in a file that talks to the gateway whose
 * message is translated text only, or a variable the file sets to translated text,
 * and requires `report=` on it, or a count below with why it is not a gateway
 * failure (a clipboard, a picker, input checks, policy text) or why its call is
 * secret-bearing.
 *
 * What it cannot see: a notice whose failure flag arrives through props from
 * another file, and a message built in a variable from something other than i18nT.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'

const SRC = join(__dirname, '..')

/** The file talks to the gateway: the api client, a query, a mutation. */
const GATEWAY = /from '(\.\.\/)+api\/|from '\.\/api\/|useQuery\(|useMutation\(|useSuspenseQuery\(|\bapi\.[a-zA-Z]/

/** File -> how many of its translated-only notices are not gateway failures, and why. */
const NOT_GATEWAY: Record<string, { count: number; why: string }> = {
  'pages/developer/CrewmateHarnessLine.tsx': { count: 2, why: 'sign-in lapse read from a successful readout; no call failed' },
  'components/CrashReportNotice.tsx': { count: 1, why: 'reveal goes through the desktop crash-report bridge, not the gateway' },
  'app-sdk/PullRequestPanel.tsx': { count: 1, why: 'refusal text: the app\'s manifest does not declare the read; no request is sent' },
  'pages/chat-sidebar/HistoryPane.tsx': { count: 1, why: 'known limit #49869: search.ts keeps only a boolean' },
  'components/library/SessionDocPreview.tsx': { count: 1, why: 'known limit #49869: fetchFileRead uses a raw fetch that records no report' },
  'app-sdk/FileTree.tsx': { count: 1, why: 'no scoped client declared for the tree path; static not-available text' },
  'app-sdk/messageRenderers.tsx': { count: 1, why: 'clipboard write refused' },
  'apps/dev-fleet/DevFleetPage.tsx': { count: 1, why: 'known limit #49869: adopted app copy this repo must not edit' },
  'apps/workflows/WorkflowsPage.tsx': { count: 1, why: 'policy text: app is disabled, enable it from Apps' },
  'cards/MemorySendOutcome.tsx': { count: 1, why: 'stored copy-stop reason from the card result; no gateway call failed' },
  'components/AgentImportFlow.tsx': { count: 2, why: 'same: unreadable sources listed in a successful scan reply, not a fail; source_unreadable comes inside a successful gateway reply (the reader ' },
  'components/CliPanel.tsx': { count: 3, why: 'OSC52 clipboard copy failed in the browser; clipboard copy failed; terminal early input capped locally; no gateway call' },
  'components/FolderConfigModal.tsx': { count: 1, why: 'the person\'s own icon input was rejected (validation)' },
  'components/IssuePanel.tsx': { count: 1, why: 'failedSections arrive inside a successful gateway reply (the provider ' },
  'components/KasLoginGate.tsx': { count: 3, why: 'clipboard copy of the sign-in link failed; fellBack is set from a sign-in poll/begin answer (loopback_* codes); t; replaceWarning is set from a successful autho' },
  'components/KiroAccountModal.tsx': { count: 2, why: 'needsSignIn(usage): the gateway answered signin-required/rejected; the usage read answered that the stored sign-in was refused; not a fai' },
  'components/KiroCliSignInInTerminal.tsx': { count: 2, why: 'clipboard copy failed; kiro-cli signed-out state reported by a successful read; no failed cal' },
  'components/KiroSignInDialog.tsx': { count: 1, why: 'clipboard copy of the request id failed' },
  'components/McpBrowserModal.tsx': { count: 1, why: '409 name conflict: the gateway answered and refused the person\'s chose' },
  'components/PullRequestPanel.tsx': { count: 2, why: 'gateway answered: the provider CLI on this machine is logged out; the ; gateway read succeeded; failedSections are provider sections reported ' },
  'components/RemoteCrewSetupSkip.tsx': { count: 1, why: 'desktop bridge window.remoteCrewSetupAPI.start() threw, no gateway cal' },
  'components/SessionAutomationPopover.tsx': { count: 1, why: 'monitor stopped with terminal reason provider_setup: a state explanati' },
  'components/SketchDialog.tsx': { count: 1, why: 'lazy Excalidraw chunk failed, caught by an ErrorBoundary (render throw' },
  'components/TagManagerList.tsx': { count: 1, why: 'agent_store_degraded flag inside a successful payload, a policy/disabl' },
  'components/TailnetDirectLink.tsx': { count: 1, why: 'clipboard copy failed' },
  'components/UpdateFoundModal.tsx': { count: 2, why: 'desktop updater bridge window.updateAPI.getInfo read failed, no gatewa; pending_apply_error is a field the gateway status reports, not a faile' },
  'components/UpdateModal.tsx': { count: 4, why: 'desktop install refused because the gateway kept running (updater IPC ; desktop updater install failed (update.state from the shell); window.updateAPI.install I' },
  'components/WebPreviewPanel.tsx': { count: 1, why: 'browser frame-src refused a navigation inside the preview frame' },
  'components/WindowsTitlebarMenu.tsx': { count: 1, why: 'desktop app menu refused the item (shell IPC)' },
  'components/crew/CrewApprovalsEditor.tsx': { count: 1, why: 'template.available false in a successful payload' },
  'components/crew/CrewEditorNextDialog.tsx': { count: 1, why: 'template.available false in a successful payload' },
  'components/globalChatSearch/GlobalChatSearchDialog.tsx': { count: 1, why: 'copySessionLink is a clipboard write only' },
  'components/managedEnv/SandboxCrewRowActions.tsx': { count: 1, why: 'environment status \'error\' from a successful list read: an outcome, no' },
  'components/milestones/ExploreIntroVideo.tsx': { count: 2, why: 'already covered: the catch calls recordError({source:\'api\', message: t; already covered: video onError calls recordError({source:\'api\', messag' },
  'components/notifications/NotificationDetailPanel.tsx': { count: 1, why: 'already hidden offline: the notice renders only inside gatewayConnecte' },
  'components/settingRef/CopyCommandButton.tsx': { count: 1, why: 'clipboard copy failed' },
  'components/themeEditor.tsx': { count: 1, why: 'clipboard copy failed' },
  'linkOpen/LinkOpenLayer.tsx': { count: 1, why: 'clipboard copy failed' },
  'messageActions/MessageActionLayer.tsx': { count: 1, why: 'clipboard copy failed' },
  'pages/AppDetailPage.tsx': { count: 1, why: 'stored boot-time import failure of a built-in app (app.unavailable fro' },
  'pages/CrewBoardPage.tsx': { count: 1, why: 'shows a stored report_undelivered record from a read that succeeded, n' },
  'pages/HooksPage.tsx': { count: 1, why: 'rescan mutation succeeded and the gateway answered false (not applied)' },
  'pages/chat-sidebar/resumeAll.tsx': { count: 1, why: 'writeResumeAllDismissed is a localStorage write, no gateway call' },
  'pages/chat/AssistantMessage.tsx': { count: 1, why: 'clipboard copy failure' },
  'pages/chat/InitialPromptSubmenu.tsx': { count: 1, why: 'clipboard copy failure' },
  'pages/chat/SideChat.tsx': { count: 1, why: 'gateway answered 200 with config_unavailable=true; no call failed' },
  'pages/chat/SidePanel.tsx': { count: 1, why: 'ErrorBoundary fallback for a render throw' },
  'pages/chat/crew-window/CrewChatWindow.tsx': { count: 1, why: 'peer caps answered 200 with unavailable agents; no call failed' },
  'pages/connections/OAuthAppPanel.tsx': { count: 1, why: 'clipboard copy failed' },
  'pages/developer/AgentBackendTab.tsx': { count: 1, why: 'probe answered installed \'unknown\' in data that loaded; no gateway cal' },
  'pages/knowledge/SourcesList.tsx': { count: 3, why: 'message is the upload\'s own caught e.message (pages/knowledge/index.ts; stored last_search outcome on a source row that loaded; stored source sync status \'error' },
  'pages/members/CrewDynamicDashboard.tsx': { count: 7, why: '403 owner_only refusal: a policy explanation, retry reads the same; broken band: gateway answered state \'error\'; no call failed; candidate frame never came up (; 1 known limit #49869: the send failure mixes outcomes whose errors the host drops' },
  'pages/overview/McpUnreadableFilesNotice.tsx': { count: 1, why: 'per-file reason from data that loaded' },
  'pages/overview/SkillsAuditModal.tsx': { count: 1, why: 'local selection problem (member missing / draft open) from onSelectMem' },
  'pages/overview/SkillsTab.tsx': { count: 2, why: 'same disk conflict, in-editor copy; save refused for a disk conflict by a gateway that answered; a choice ' },
  'pages/overview/UsageTab.tsx': { count: 2, why: 'counts in usage data that loaded (refused transcripts); counts in usage data that loaded (unreadable session dirs)' },
  'pages/overview/WakaTimeTab.tsx': { count: 3, why: 'OAuth redirect result \'error\' from the URL, not a dashboard call; desktop shell bridge (openWakaTimeInBrowser) failed to open the browse; local check: dashboard' },
  'pages/settings/AboutPanel.tsx': { count: 8, why: 'checkMutation calls desktopApi.check() (Electron IPC); clipboard copy failed; desktop updater state pushed over Electron IPC, not a gateway call; downloadMutati' },
  'pages/settings/AboutPanelGatewayUpdate.tsx': { count: 2, why: 'clipboard copy failed; pending_apply_error is a field of a status answer the gateway gave (no' },
  'pages/settings/AboutPanelUpdateFlow.tsx': { count: 1, why: 'clipboard copy failed' },
  'pages/settings/ChannelFolderBackfill.tsx': { count: 2, why: 'report.failed counts come inside a successful api.backfillChannelFolde; report.reason comes inside a successful api.backfillChannelFolder answ' },
  'pages/settings/ComputerUsePanel.tsx': { count: 1, why: 'cfg.policy_error is a parse problem the gateway reports in a successfu' },
  'pages/settings/DisplayPanel.tsx': { count: 2, why: 'detectExternalTerminals uses the desktop bridge (Electron IPC); 1 known limit #49869: the installed-theme failure is derived, its rejection dropped in fetchCatalog' },
  'pages/settings/GeneralSettings.tsx': { count: 4, why: 'locale catalog load (i18next changeLanguage), not an api call; no erro; window.closeActionAPI (Electron IPC); window.minimizeToTrayAPI (Electron IPC); window.tr' },
  'pages/settings/McpManagement.tsx': { count: 1, why: 'launch-moved notice: only the gateway\'s compare-and-set 409 answer, wh' },
  'pages/settings/NotificationsPanel.tsx': { count: 1, why: 'sound settings write to localStorage failed (quota), no gateway call' },
  'pages/settings/PeopleModes.tsx': { count: 1, why: 'team config refused by gateway: a state the gateway reported, not a fa' },
  'pages/settings/PeopleSources.tsx': { count: 1, why: 'clipboard write refused' },
  'pages/settings/RemoteCrewPanelCrewRow.tsx': { count: 1, why: 'clipboard copy failed' },
  'pages/settings/RemoteCrewPanelLaunch.tsx': { count: 1, why: 'clipboard copy failed' },
  'pages/settings/RemoteCrewPanelSetupCards.tsx': { count: 1, why: 'identityUnknownCause: the gateway answered with discovery unknown; no ' },
  'pages/settings/SecretsPanel.tsx': { count: 3, why: 'clipboard write refused; data.managed_error: the gateway answered and reported a config problem; item.corrupt: a state the gateway reported, no call failed' },
  'pages/settings/SecurityPanelRedaction.tsx': { count: 1, why: 'owner-only: a fact about the viewer (owner gate), not a failure to rec' },
  'pages/settings/SecurityPanelSafetySwitches.tsx': { count: 1, why: 'view.degraded: the gateway answered with a degraded state; no call fai' },
  'pages/settings/SecurityPanelSshAgent.tsx': { count: 1, why: 'owner-gate refusal: a permission fact about the viewer, not a failure' },
  'pages/settings/SecurityPanelTailnet.tsx': { count: 1, why: 'clipboard write refused' },
  'pages/settings/SecurityPanelTrust.tsx': { count: 1, why: 'corrupt flag from a successful trusted-registries read: file state, no' },
  'pages/settings/SlackCodePanel.tsx': { count: 1, why: 'overlay file unreadable, reported in a successful config read' },
  'pages/settings/SlackManifestUpdate.tsx': { count: 3, why: 'checkFailed(reading): the gateway answered; the Slack call behind it f; clipboard write refused; token-rejected status comes from a gateway answer that succeede' },
  'pages/settings/SlackPanel.tsx': { count: 3, why: 'clipboard write refused; overlay file unreadable: a state the gateway reported, no call failed; client-side ID validation in TagListEditor' },
  'pages/settings/SttSettings.tsx': { count: 2, why: 'decoder download failure reported by the gateway\'s status read (gatewa; push-to-talk save refused by localStorage' },
  'pages/settings/TailscaleInvites.tsx': { count: 2, why: 'clipboard copy failed' },
  'pierre/PierreWorkspaceTreeImpl.tsx': { count: 1, why: 'unreadable folders listed in tree data that loaded' },
  'selectionActions/SelectionActionLayer.tsx': { count: 1, why: 'clipboard copy failed' },
}

/** File -> notices on a gateway failure that get NO report, because the failing call's
 *  request or answer can carry a secret value and a report can be staged in
 *  sessionStorage for the agent hand-off. */
const SECRET_BEARING: Record<string, { count: number; why: string }> = {
  'components/McpCustomServerModal.tsx': { count: 1, why: 'add/update sends the server\'s env values and headers' },
  'pages/overview/McpRowSignIn.tsx': { count: 1, why: 'the mint answer carries the OAuth sign-in token' },
  'pages/developer/DeepSeekKeyCard.tsx': { count: 1, why: 'reads the secrets list for the key' },
  'pages/developer/StrandsSetupCard.tsx': { count: 1, why: 'reads the secrets list for the key' },
  'pages/settings/DecisionsHostedKeyField.tsx': { count: 2, why: 'save sends the hosted model key; reads the secrets list' },
  'pages/settings/SecretsPanel.tsx': { count: 5, why: 'save sends a secret value (2); delete acts on a vault entry (2); reads the secrets list (1)' },
  'pages/settings/WeixinPanel.tsx': { count: 1, why: 'QR status poll names the sign-in session' },
  'pages/settings/WhatsAppPanel.tsx': { count: 1, why: 'QR status answer carries the pairing code' },
}

/** File -> notices in files the offline band PR (#48925) also edits, whose report lands
 *  with it. That PR empties this list. */
const PENDING_OFFLINE_BAND: Record<string, number> = {
  'components/ArtifactPanel.tsx': 1,
  'components/CliPanel.tsx': 1,
  'components/KasLoginGate.tsx': 1,
  'components/WebPreviewPanel.tsx': 2,
  'components/milestones/MilestonesSheet.tsx': 2,
  'components/themeEditor.tsx': 1,
  'linkOpen/LinkOpenLayer.tsx': 1,
  'pages/chat/ActivityViewer.tsx': 5,
  'pages/chat/SessionSummaryTab.tsx': 1,
  'pages/chat/SidePanel.tsx': 1,
  'pages/chat/crew-window/CrewChatWindow.tsx': 4,
  'pages/chat-sidebar/SearchDock.tsx': 1,
  'pages/members/CrewDynamicDashboard.tsx': 4,
  'pages/overview/McpTab.tsx': 2,
  'pages/settings/ChatPanel.tsx': 1,
  'pages/settings/ComputerUsePanel.tsx': 4,
  'pages/settings/DesktopGatewayRestartRow.tsx': 1,
  'pages/settings/DisplayPanel.tsx': 5,
  'pages/settings/GeneralSettings.tsx': 2,
  'pages/settings/NotificationsPanel.tsx': 2,
  'pages/settings/SecurityPanelTailnet.tsx': 2,
  'pages/settings/SlackManifestUpdate.tsx': 1,
  'pages/settings/SlackPanel.tsx': 3,
  'pages/settings/SttSettings.tsx': 1,
  'pages/settings/VoicePanel.tsx': 4,
  'selectionActions/SelectionActionLayer.tsx': 1,
}

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, entry.name)
    if (entry.isDirectory()) { if (entry.name !== 'test' && entry.name !== 'node_modules') walk(p, out) }
    else if (entry.name.endsWith('.tsx') && !entry.name.includes('.test.')) out.push(p)
  }
  return out
}

/** The opening tag from `<ErrorNotice` to its `>`, skipping braces and strings. */
function openingTag(s: string, start: number): string {
  let depth = 0
  let quote: string | null = null
  for (let i = start; i < s.length; i++) {
    const c = s[i]
    if (quote) {
      if (c === '\\') { i++; continue }
      if (c === quote) quote = null
    } else if (c === '\'' || c === '"' || c === '`') quote = c
    else if (c === '{') depth++
    else if (c === '}') depth--
    else if (c === '>' && depth === 0) return s.slice(start, i + 1)
  }
  return s.slice(start)
}

function messageExpr(tag: string): string | null {
  const m = /(?<![\w-])message=\{/.exec(tag)
  if (!m) return null
  let depth = 1
  let j = m.index + m[0].length
  const begin = j
  while (j < tag.length && depth) {
    if (tag[j] === '{') depth++
    else if (tag[j] === '}') depth--
    j++
  }
  return tag.slice(begin, j - 1)
}

/** Only translated text in every branch it can show; conditions may read anything. */
export function translatedOnly(expr: string | null): boolean {
  if (expr === null) return false
  let e = expr
  for (let k = 0; k < 5; k++) e = e.replace(/i18nT\((?:[^()]|\([^()]*\))*\)/g, 'T')
  e = e.replace(/'[^']*'|"[^"]*"/g, 'S')
  if (!/\bT\b/.test(e)) return false
  const parts = e.split(/\?|:/)
  const branches = e.includes('?') ? parts.slice(1) : [e]
  return branches.every(b => (b.match(/[A-Za-z_$][\w$.]*/g) ?? []).every(id => ['T', 'S', 'null', 'undefined'].includes(id)))
}

/** The message is a plain variable that the file sets to translated text
 *  (`setError(i18nT(...))`, `error = i18nT(...)`), so no gateway call carried it. */
export function variableHoldsTranslation(expr: string | null, source: string): boolean {
  if (expr === null) return false
  const m = /^\s*([A-Za-z_$][\w$]*)(\??\.message)?\s*$/.exec(expr)
  if (!m) return false
  const name = m[1]
  const setter = `set${name[0].toUpperCase()}${name.slice(1)}`
  return new RegExp(`\\b${setter}\\(\\s*i18nT\\(`).test(source) || new RegExp(`\\b${name}\\s*=\\s*i18nT\\(`).test(source)
}

/** File -> translated-only notices with no `report=`. */
export function scan(): Record<string, number> {
  const found: Record<string, number> = {}
  for (const path of walk(SRC)) {
    const s = readFileSync(path, 'utf8')
    if (!GATEWAY.test(s)) continue
    const file = relative(SRC, path).split('\\').join('/')
    for (const m of s.matchAll(/<ErrorNotice\b/g)) {
      const tag = openingTag(s, m.index)
      if (/(?<![\w-])report=/.test(tag)) continue
      const expr = messageExpr(tag)
      if (translatedOnly(expr) || variableHoldsTranslation(expr, s)) found[file] = (found[file] ?? 0) + 1
    }
  }
  return found
}

describe('offline band: a notice on a gateway failure names it', () => {
  it('gives every translated-only notice in a gateway file its report, or says why it is not one', () => {
    const found = scan()
    const unexplained = Object.entries(found)
      .filter(([file, n]) => n !== (NOT_GATEWAY[file]?.count ?? 0) + (SECRET_BEARING[file]?.count ?? 0) + (PENDING_OFFLINE_BAND[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} translated-only notice(s) without report=, ${NOT_GATEWAY[file]?.count ?? 0} listed as not a gateway failure, ${SECRET_BEARING[file]?.count ?? 0} secret-bearing, ${PENDING_OFFLINE_BAND[file] ?? 0} pending #48925`)
    expect(unexplained).toEqual([])
  })

  it('lists no file whose notices are all accounted for elsewhere', () => {
    const found = scan()
    const stale = [...Object.keys(NOT_GATEWAY), ...Object.keys(SECRET_BEARING), ...Object.keys(PENDING_OFFLINE_BAND)].filter(file => !found[file])
    expect(stale).toEqual([])
  })

  it('gives a Retry wrapper the report its notice has', () => {
    const missing: string[] = []
    for (const path of walk(SRC)) {
      const s = readFileSync(path, 'utf8')
      if (!s.includes('<OnlineOnly')) continue
      const file = relative(SRC, path).split('\\').join('/')
      const notices = [...s.matchAll(/<ErrorNotice\b/g)].map(m => ({ at: m.index, tag: openingTag(s, m.index) }))
      const norm = (e: string | null) => (e ?? '').replace(/\s+/g, ' ').trim()
      for (const m of s.matchAll(/<OnlineOnly\b/g)) {
        const tag = openingTag(s, m.index)
        if (/(?<![\w-])report=/.test(tag)) continue
        // The notice this Retry belongs to: the nearest one before it with the same message.
        const own = notices.filter(n => n.at < m.index && norm(messageExpr(n.tag)) === norm(messageExpr(tag))).pop()
        if (own && /(?<![\w-])report=/.test(own.tag)) missing.push(`${file}:${s.slice(0, m.index).split('\n').length}`)
      }
    }
    expect(missing).toEqual([])
  })

  it('gives a hand-off menu item the report its notice has', () => {
    const missing: string[] = []
    for (const path of walk(SRC)) {
      const s = readFileSync(path, 'utf8')
      if (!s.includes('<ErrorNoticeMenuItem')) continue
      const file = relative(SRC, path).split('\\').join('/')
      const norm = (e: string | null) => (e ?? '').replace(/\s+/g, ' ').trim()
      const notices = [...s.matchAll(/<ErrorNotice\b(?!MenuItem)/g)].map(m => openingTag(s, m.index))
      for (const m of s.matchAll(/<ErrorNoticeMenuItem\b/g)) {
        const tag = openingTag(s, m.index)
        if (/(?<![\w-])report=/.test(tag)) continue
        const own = notices.find(n => norm(messageExpr(n)) === norm(messageExpr(tag)))
        if (own && /(?<![\w-])report=/.test(own)) missing.push(`${file}:${s.slice(0, m.index).split('\n').length}`)
      }
    }
    expect(missing).toEqual([])
  })

  it('reads translated text, not error text, as translated-only', () => {
    expect(translatedOnly("i18nT('a.b')")).toBe(true)
    expect(translatedOnly("failed ? i18nT('a.b') : ''")).toBe(true)
    expect(translatedOnly("errMessage(error)")).toBe(false)
    expect(translatedOnly("failed ? errMessage(error) : i18nT('a.b')")).toBe(false)
    expect(variableHoldsTranslation('saveError', "setSaveError(i18nT('a.b'))")).toBe(true)
    expect(variableHoldsTranslation('saveError', 'setSaveError(errMessage(e))')).toBe(false)
  })
})
