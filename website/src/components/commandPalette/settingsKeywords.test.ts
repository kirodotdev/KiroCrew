import { describe, it, expect, vi } from 'vitest'
import { SETTINGS_REGISTRY } from './settingsRegistry.gen'
import { SETTINGS_KEYWORDS } from './settingsKeywords'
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
