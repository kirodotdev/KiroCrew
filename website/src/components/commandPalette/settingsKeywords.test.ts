import { afterEach, describe, it, expect, vi } from 'vitest'
import { i18next } from '../../i18n/all'
import { SETTINGS_REGISTRY } from './settingsRegistry.gen'
import { FORMER_NAME_KEYS, SETTINGS_KEYWORDS } from './settingsKeywords'
import { createSettingsProvider } from './providers/settingsProvider'
import { GATEWAY_AUTO_UPDATE_SETTING_ID, scoreSettingEntry } from './settingsSearchCore'
import { settingRowMatch } from '../commandBar/commandBarOverlayModel'
import { rankRootRows } from '../commandBar/rootIndex'

it.each(['how long models think', 'think before answering', 'thinking time'])(
  'finds default reasoning effort by the hint phrase "%s"',
  async query => {
    const provider = createSettingsProvider(vi.fn(), {
      decisionsEnabled: true,
      tipsEnabled: true,
      updateSwitches: { app: true, gateway: true },
    })
    const results = await Promise.resolve(provider.search(query))
    expect(results[0]?.id).toBe('settings:chat.default-reasoning-effort')
  },
)

// The General tab's import sections hold buttons, not settings: their search
// words are the only way the Settings search and the Command Bar reach them.
it.each([
  ['import', 'general.back-up-restore-configuration'],
  ['snapshot', 'general.back-up-restore-configuration'],
  ['import sessions', 'general.import-from-another-agent'],
])(
  'finds the import section for "%s" in the Settings search and the Command Bar',
  async (query, id) => {
    const provider = createSettingsProvider(vi.fn(), {
      decisionsEnabled: true,
      tipsEnabled: true,
      updateSwitches: { app: true, gateway: true },
    })
    const results = await Promise.resolve(provider.search(query))
    expect(results[0]?.id).toBe(`settings:${id}`)
    const rows = SETTINGS_REGISTRY.map(e => ({
      id: e.id, title: e.label, group: 'settings' as const, kind: 'navigate' as const,
      match: (q: string) => settingRowMatch(q, e),
    }))
    expect(rankRootRows(rows, query, {}, 0).map(r => r.id)).toContain(id)
  },
)

describe('settingsKeywords integrity', () => {
  it('every SETTINGS_KEYWORDS key maps to a real SETTINGS_REGISTRY id', () => {
    const registryIds = new Set(SETTINGS_REGISTRY.map(e => e.id))
    const deadKeys: string[] = []
    for (const key of Object.keys(SETTINGS_KEYWORDS)) {
      if (!registryIds.has(key)) {
        deadKeys.push(key)
      }
    }
    expect(deadKeys, `Dead keyword IDs not in registry: ${deadKeys.join(', ')}`).toEqual([])
  })

  // These words are also the guide's (find_ui) English search terms, so a new
  // setting needs words a person would use for it, not only its label.
  it('every SETTINGS_REGISTRY setting has search words', () => {
    const missing = SETTINGS_REGISTRY.map(e => e.id).filter(id => !(SETTINGS_KEYWORDS[id]?.length))
    expect(missing, `Add words for these settings to settingsKeywords.ts: ${missing.join(', ')}`).toEqual([])
  })
})

describe('the About update switches are found by the words people use', () => {
  const hits = (query: string) =>
    SETTINGS_REGISTRY.filter(e => scoreSettingEntry(query, e) !== null).map(e => e.id)

  it.each(['auto update', 'auto-update', 'automatic updates', 'auto update on restart', 'auto-update on restart', 'nightly update', 'auto download'])(
    'finds the overnight switch for %j',
    query => {
      expect(hits(query)).toContain(GATEWAY_AUTO_UPDATE_SETTING_ID)
    },
  )

  it('does not offer it for update notifications, which it does not control', () => {
    expect(hits('update notifications')).not.toContain(GATEWAY_AUTO_UPDATE_SETTING_ID)
  })
})

describe('a renamed row is found by its earlier name, in the reader\'s language too', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it.each([
    ['en', 'Enable computer use', 'computer-use.enable-computer-use'],
    ['en', 'Let Kiro Crew click and type in your apps', 'computer-use.enable-computer-use'],
    ['zh-CN', '允许 Kiro Crew 在应用中点击和输入', 'computer-use.enable-computer-use'],
    ['zh-CN', '附带截图', 'computer-use.automatic-screenshots-in-chats'],
    ['zh-CN', '流式', 'voice.show-words-while-i-speak'],
    ['zh-CN', '听写面板', 'voice.animation-while-recording'],
    ['de', 'Nach oben rechts wischen', 'voice.slide-to-send-on-the-phone'],
    ['ja', 'リモートクルー管理を有効化', 'instances.enable-remote-crew-management'],
    ['en', 'Loop check-ins', 'developer.keep-a-chat-s-loops-running-through-a-restart'],
    ['de', 'Loop-Nachfragen', 'developer.keep-a-chat-s-loops-running-through-a-restart'],
  ])('%s: finds %j', async (lang, query, id) => {
    await i18next.changeLanguage(lang)
    expect(SETTINGS_REGISTRY.filter(e => scoreSettingEntry(query, e) !== null).map(e => e.id)).toContain(id)
  })

  it('names only rows that exist', () => {
    const ids = new Set(SETTINGS_REGISTRY.map(e => e.id))
    expect(Object.keys(FORMER_NAME_KEYS).filter(id => !ids.has(id))).toEqual([])
  })
})

describe('a row whose help text left the page is still found by what that text said', () => {
  it.each([
    ['favicon', 'chat.link-previews'],
    ['IP address', 'chat.link-previews'],
    ['xoxb-', 'channels.slack-bot-token-slack'],
    ['OAuth & Permissions', 'channels.slack-bot-token-slack'],
    ['system notification', 'notifications.notify-when-a-background-chat-finishes'],
    ['Apple Account email', 'channels.allowed-handles-imessage'],
    ['/kirocrew channels', 'channels.tracked-channels-slack'],
    ['run in terminal', 'display.reuse-the-current-terminal'],
    ['search palette', 'general.use-command-bar'],
    ['xapp-', 'channels.slack-app-token-slack'],
    ['clipboard', 'chat.copy-on-select'],
    ['Mochi', 'general.hide-pets-from-screen-capture'],
    ['Crew Companion', 'general.hide-pets-from-screen-capture'],
    ['Firefox', 'general.reverse-trackpad-swipe'],
    ['merge requests', 'chat.pr-and-issue-chips-on-session-cards'],
    ['clipboard', 'display.copy-on-select'],
    ['Modern Standby', 'chat.prevent-sleep-while-running'],
    ['two-finger swipe', 'general.reverse-trackpad-swipe'],
    ['powerline', 'display.font'],
    ['~/.ssh/config', 'display.ssh-host'],
    ['$SHELL', 'display.default-shell'],
    ['Ctrl+K', 'general.use-command-bar'],
    ['!conductor', 'channels.always-use-conductor-mode-slack'],
    ['excalidraw', 'chat.mcp-apps-in-side-panel'],
    ['rate-limited', 'chat.fallback-model'],
    ['screen saver', 'computer-use.keep-the-screen-awake-while-computer-use-runs'],
  ])('finds %j', (query, id) => {
    expect(SETTINGS_REGISTRY.filter(e => scoreSettingEntry(query, e) !== null).map(e => e.id)).toContain(id)
  })
})

describe('the Kiro Agent preview switches are found by their earlier KAS labels', () => {
  const hits = (query: string) =>
    SETTINGS_REGISTRY.filter(e => scoreSettingEntry(query, e) !== null).map(e => e.id)

  it.each([
    ['KAS sub-agents', 'developer.kiro-agent-sub-agents'],
    ['KAS background jobs', 'chat.move-long-commands-to-the-background-automatically'],
  ])('finds %j', (query, id) => {
    expect(hits(query)).toContain(id)
  })
})
