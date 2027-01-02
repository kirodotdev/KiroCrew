import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import React from 'react'
import { i18next } from '../i18n/all'
import type { Card } from '../api/cards'
import { APP_GRANT_FIELD, APP_INSTALL_GRANT_FIELD, APP_TOOL_FIELD, AppToolsBody } from './AppToolsBody'
import { cardChanges, specFor } from './cardRegistry'
import { crewApiInstallEntries, crewApiScopeLine, runsToolsUnasked } from '../components/appstore/crewApiScopes'
import { hostDataLine } from '../components/appstore/hostData'
import { desktopCapabilityLine } from '../components/appstore/desktopCapabilities'
import { chatLaunchLine, chatLaunchScopeLine, knownChatLaunch } from '../components/appstore/chatLaunch'

function card(changes: Card['changes'], kind = 'app.install'): Card {
  return { id: 'cc_1', kind, params: { name: 'notes' }, changes, status: 'pending' } as unknown as Card
}

const ROWS: Card['changes'] = [
  { label: 'App', after: 'notes' },
  { field: APP_TOOL_FIELD, label: 'notes_search', after: 'Search your notes.' },
  { field: APP_TOOL_FIELD, label: 'notes_add', after: '' },
  { field: APP_INSTALL_GRANT_FIELD, label: 'api', after: '/api/status' },
  { field: APP_GRANT_FIELD, label: 'network', after: 'api.example.invalid' },
]

describe('AppToolsBody', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('lists every agent tool the press approves, by name and description', () => {
    render(<AppToolsBody card={card(ROWS)} disabled={false} />)
    const tools = screen.getByTestId('app-card-tool-list')
    expect(within(tools).getAllByRole('listitem').map(li => li.textContent)).toEqual([
      'notes_searchSearch your notes.',
      'notes_add',
    ])
    expect(screen.getByTestId('app-card-tools').textContent).toContain('Tools for your agents')
  })

  it('says in one plain line that the app can ask for more on its page, with no tip', () => {
    const rows = [
      { field: APP_GRANT_FIELD, label: 'network', after: 'api.example.invalid' },
      { field: APP_GRANT_FIELD, label: 'harnessRequirements', after: 'tools_allowlist' },
      { field: APP_GRANT_FIELD, label: 'futureFamily', after: 'on' },
    ]
    const { container } = render(<AppToolsBody card={card(rows)} disabled={false} />)
    const later = screen.getByTestId('app-card-grants')
    expect(later.textContent).toBe('More permissions the app can ask for later, on its page')
    expect(container.textContent).not.toContain("Approve on the app's page")
    // The app's page says what each is when it asks: the card names none of them.
    expect(screen.queryByTestId('app-card-grant-list')).toBeNull()
    expect(within(later).queryByRole('button')).toBeNull()
    expect(container.querySelector('[title]')).toBeNull()
  })

  it('lists the grants the install approves apart, under their own heading', () => {
    render(<AppToolsBody card={card(ROWS)} disabled={false} />)
    expect(screen.getByTestId('app-card-install-grants').textContent).toContain('Installing also allows')
    expect(within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem').textContent)
      .toBe("Use parts of Kiro CrewIt can call Kiro Crew's API at the paths it lists./api/status")
  })

  it('names each grant as the app page does and says what it lets the app do', () => {
    const rows = [
      { field: APP_INSTALL_GRANT_FIELD, label: 'events', after: 'notification' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'cron', after: 'yes' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'memory', after: 'shared' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'spawn', after: 'yes' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'webhookSource', after: 'yes' },
    ]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const items = within(screen.getByTestId('app-card-install-grant-list')).getAllByRole('listitem')
    expect(items.map(li => li.textContent)).toEqual([
      'Get and send live updatesIt gets live updates from Kiro Crew of the kinds it names, such as notifications, and can send updates of those kinds to the dashboard.notification',
      'Run on a scheduleIt can add jobs of its own that run on a schedule.',
      'Use the memory your chats shareIt can read and add to the memory your chats share.',
      // The update prompt's title is already the sentence: said once.
      'It can start sub-agents that work in the background.',
      // The trust prompt's heading and sentence, naming the source as the app.
      i18next.t('components.appstore.trustAppModal.webhook_source_heading')
        + i18next.t('components.appstore.trustAppModal.webhook_source_desc', { source: 'notes' }),
    ])
  })

  it('shows a grant with no manifest key in the row or in a tip', () => {
    const rows = [
      { field: APP_INSTALL_GRANT_FIELD, label: 'api', after: '/api/status' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'cron', after: 'yes' },
    ]
    const { container } = render(<AppToolsBody card={card(rows)} disabled={false} />)
    const [api, cron] = within(screen.getByTestId('app-card-install-grant-list')).getAllByRole('listitem')
    // The path it calls is shown as written; the manifest key is not.
    expect([...api.querySelectorAll('code')].map(c => c.textContent)).toEqual(['/api/status'])
    expect(api.textContent).not.toContain('api /api/status')
    expect(cron.textContent).not.toContain('cron')
    expect(within(api).queryByRole('button')).toBeNull()
    expect(within(cron).queryByRole('button')).toBeNull()
    expect(container.textContent).not.toContain('app.json')
  })

  it('names each saved-data entry the install approves, as the trust prompt does', () => {
    const rows = [{ field: APP_INSTALL_GRANT_FIELD, label: 'hostData', after: 'export.sessions, export.snapshot, export.later' }]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    const lines = within(item).getAllByTestId('app-card-grant-line').map(li => li.textContent)
    // One line per entry, as the Crew API row has: pressing Install copies the
    // person's chats and saved data (memory included), and the card says so.
    expect(lines).toEqual([hostDataLine('export.snapshot'), hostDataLine('export.sessions')])
    expect(lines.join(' ')).toMatch(/chat sessions/)
    expect(lines.join(' ')).toMatch(/memory/)
    // An entry this build does not know is shown as written.
    expect(within(item).getAllByTestId('app-card-grant-entry').map(c => c.textContent)).toEqual(['export.later'])
  })

  it('names each desktop capability the install approves, and an unknown one as written', () => {
    const rows = [{ field: APP_INSTALL_GRANT_FIELD, label: 'desktopCapabilities', after: 'screenCapture, somethingNew' }]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(within(item).getAllByTestId('app-card-grant-line').map(li => li.textContent)).toEqual([desktopCapabilityLine('screenCapture')])
    expect(within(item).getAllByTestId('app-card-grant-entry').map(c => c.textContent)).toEqual(['somethingNew'])
  })

  it('names the agents and the chats a chat launch grant opens, as the trust prompt does', () => {
    const declared = { agents: ['notes-writer'], folder: 'Notes', keyPrefix: 'notes-' }
    const rows = [{ field: APP_INSTALL_GRANT_FIELD, label: 'chatLaunch', after: JSON.stringify(declared) }]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    const launch = knownChatLaunch(declared)!
    const lines = within(item).getAllByTestId('app-card-grant-line').map(li => li.textContent)
    expect(lines).toEqual([chatLaunchLine(launch, 'trust'), chatLaunchScopeLine(launch)])
    expect(item.textContent).toContain('notes-writer')
    expect(item.textContent).not.toContain('{')
  })

  it.each([
    ['api', '=/api/status, /api/crons/*/enable', ['=/api/status', '/api/crons/*/enable']],
    ['events', 'notification, session_title_ready', ['notification', 'session_title_ready']],
    ['mcpTools', 'memory_recall', ['memory_recall']],
    ['githubCli', 'GET repos/{owner}/{repo}/pulls', ['GET repos/{owner}/{repo}/pulls']],
    ['workflows', 'daily-digest', ['daily-digest']],
    ['awsCli', 's3 ls, sts get-caller-identity', ['aws s3 ls', 'aws sts get-caller-identity']],
  ])('lists the %s entries the install approves under its line, as written', (label, after, shown) => {
    render(<AppToolsBody card={card([{ field: APP_INSTALL_GRANT_FIELD, label, after }])} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(within(item).getAllByTestId('app-card-grant-line').length).toBeGreaterThan(0)
    expect(within(item).getAllByTestId('app-card-grant-entry').map(c => c.textContent)).toEqual(shown)
  })

  it('says in words what a chat launch it cannot read opens, with no raw text', () => {
    const rows = [{ field: APP_INSTALL_GRANT_FIELD, label: 'chatLaunch', after: "{'agents': ['notes-writer'], 'folder': 'Notes'}" }]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(within(item).getAllByTestId('app-card-grant-line').map(li => li.textContent)).toEqual([
      i18next.t('components.appstore.permissionDescriptions.chat_launch'),
    ])
    expect(within(item).queryByTestId('app-card-grant-entry')).toBeNull()
    expect(item.textContent).not.toContain('{')
  })

  it('lists no entry for a grant that names none', () => {
    const rows = [
      { field: APP_INSTALL_GRANT_FIELD, label: 'mcpTools', after: '' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'cron', after: 'yes' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'exposeToApps', after: 'board' },
    ]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    expect(screen.queryByTestId('app-card-grant-entry')).toBeNull()
  })

  it('shows the manifest key of a family nothing explains', () => {
    const rows = [{ field: APP_INSTALL_GRANT_FIELD, label: 'futureFamily', after: 'on' }]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(item.textContent).toBe('futureFamilyon')
    expect(within(item).queryByRole('button')).toBeNull()
  })

  it('says in words what every manifest permission family lets the app do', () => {
    const families = [
      'api', 'events', 'mcpTools', 'storage', 'cron', 'memory', 'network', 'sessionApproval',
      'memberThreads', 'spawn', 'harnessRequirements', 'jobs', 'bots', 'proposeCrewmate',
      'agentTurns', 'chatSlots', 'sandboxedChildren', 'githubCli', 'crewApi', 'workflows',
      'hiddenSessions', 'chatLaunch', 'workerAutoApprove', 'reachableByUserSessions',
      'desktopCapabilities', 'browserSites', 'browserReadOnly', 'browserRecipes', 'kiroOperations',
      'connectionCalls', 'browser', 'webhookSource', 'mcpInventory', 'awsCli', 'members',
      'unattended', 'slack', 'pods', 'pullRequests', 'hosts', 'webhookConnections', 'hostData',
      'exposeToApps',
    ]
    const rows = families.map(label => ({ field: APP_INSTALL_GRANT_FIELD, label, after: 'yes' }))
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const items = within(screen.getByTestId('app-card-install-grant-list')).getAllByRole('listitem')
    expect(items).toHaveLength(families.length)
    for (const [i, li] of items.entries()) {
      // No row shows its manifest key, in the row or in a tip.
      expect(within(li).queryByRole('button'), families[i]).toBeNull()
      expect([...li.querySelectorAll('code')].map(c => c.textContent), families[i]).not.toContain(families[i])
    }
  })

  it('says what each Crew API scope lets the app do, as the App Store does', () => {
    const scopes = ['conversations:read', 'bots:chat', 'turns.unattended:fs_read']
    const rows = [
      { field: APP_INSTALL_GRANT_FIELD, label: 'crewApi', after: scopes.join(', ') },
      { field: APP_GRANT_FIELD, label: 'members', after: 'yes' },
    ]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    const lines = within(item).getAllByTestId('app-card-grant-line').map(li => li.textContent)
    // Each scope in words, a tool it runs unasked included, and with Bots of its own
    // that tool again for their work, as the install approves it.
    expect(lines).toEqual(
      crewApiInstallEntries(scopes, true).map(s => crewApiScopeLine(s, runsToolsUnasked(scopes))),
    )
    expect(lines).toContain(crewApiScopeLine('turns.unattended:fs_read'))
    expect(lines).toContain(crewApiScopeLine('turns.unattended.bots:fs_read'))
    expect(item.textContent).not.toContain('turns.unattended')
  })

  it('gives no Crew API scope line and no session line a tip', () => {
    const rows = [
      { field: APP_INSTALL_GRANT_FIELD, label: 'crewApi', after: 'conversations:read, turns.unattended:fs_read' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'reachableByUserSessions', after: 'read, send' },
      { field: APP_INSTALL_GRANT_FIELD, label: 'members', after: 'yes' },
    ]
    const { container } = render(<AppToolsBody card={card(rows)} disabled={false} />)
    const [crewApi, reach] = within(screen.getByTestId('app-card-install-grant-list')).getAllByRole('listitem')
    expect(within(crewApi).getAllByTestId('app-card-grant-line')).toHaveLength(3)
    expect(within(reach).getAllByTestId('app-card-grant-line')).toHaveLength(2)
    expect(container.querySelector('[title]')).toBeNull()
    expect(container.textContent).not.toContain('turns.unattended')
    expect(container.textContent).not.toContain('reachableByUserSessions')
  })

  it('says which of read and send its sessions allow your chats', () => {
    const reach = (after: string) => {
      const { unmount } = render(<AppToolsBody card={card([{ field: APP_INSTALL_GRANT_FIELD, label: 'reachableByUserSessions', after }])} disabled={false} />)
      const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
      const lines = within(item).queryAllByTestId('app-card-grant-line').map(li => li.textContent)
      unmount()
      return lines
    }
    const read = i18next.t('pages.appDetailPage.user_session_reach_read')
    const send = i18next.t('pages.appDetailPage.user_session_reach_send')
    expect(reach('read')).toEqual([read])
    expect(reach('send')).toEqual([send])
    expect(reach('read, send')).toEqual([read, send])
    // An entry the host ignores allows nothing, so no line says it does.
    expect(reach('stop')).toEqual([])
  })

  it('says an API grant calls the paths it lists, not that it changes them', () => {
    render(<AppToolsBody card={card([{ field: APP_INSTALL_GRANT_FIELD, label: 'api', after: '=/api/status' }])} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(item.textContent).not.toMatch(/change/i)
    expect(item.textContent).toContain(i18next.t('components.appstore.permissionDescriptions.api'))
  })

  it('says an events grant also lets the app send those events to the dashboard', () => {
    render(<AppToolsBody card={card([{ field: APP_INSTALL_GRANT_FIELD, label: 'events', after: 'notification' }])} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(item.textContent).toMatch(/send/)
    expect(item.textContent).toMatch(/dashboard/)
  })

  it('says a harness grant the install approves is a request that may move a run, as the app page does', () => {
    render(<AppToolsBody card={card([{ field: APP_INSTALL_GRANT_FIELD, label: 'harnessRequirements', after: 'tools_allowlist' }])} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(item.textContent).toContain(i18next.t('pages.appDetailPage.grants_reconsent_harness_requirements'))
  })

  it("names a grant and says what it does in the reader's language", async () => {
    await i18next.changeLanguage('zh-CN')
    const rows = [{ field: APP_INSTALL_GRANT_FIELD, label: 'cron', after: 'yes' }]
    render(<AppToolsBody card={card(rows)} disabled={false} />)
    const item = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(item.textContent).not.toContain('Run on a schedule')
    expect(item.textContent).toContain(i18next.t('components.appstore.permissionDescriptions.cron'))
    expect(item.textContent).not.toContain('cron')
  })

  it('draws nothing for a card with no tool or grant rows', () => {
    const { container } = render(<AppToolsBody card={card([{ label: 'App', after: 'notes' }], 'app.enable')} disabled={false} />)
    expect(container.textContent).toBe('')
  })

  it('draws the tools of every app card kind whose press approves them', () => {
    // The shared change list leaves the tool rows out, so each of these kinds draws them.
    for (const kind of ['app.install', 'app.update', 'app.enable']) {
      expect(specFor(kind)?.Body).toBe(AppToolsBody)
    }
  })

  it('leaves the tool and grant rows out of the shared change list', () => {
    expect(cardChanges(card(ROWS))).toEqual([{ label: 'App', after: 'notes' }])
  })

  it('renders publisher text as text, never as markup', () => {
    const rows = [{ field: APP_TOOL_FIELD, label: 'x', after: '<img src=x onerror=alert(1)>' }]
    const { container } = render(<AppToolsBody card={card(rows)} disabled={false} />)
    expect(container.querySelector('img')).toBeNull()
    expect(container.textContent).toContain('<img src=x onerror=alert(1)>')
  })
})
