import { describe, expect, it } from 'vitest'
import { storeDisplayName, storeUsersLine } from '../pages/overview/MemoryStoreCard'
import type { MemoryStoreSummary } from '../types'
import type { MemberRosterRow } from '../api/client'
import { profileMemoryLabel, type TFn } from '../pages/members/membersPageModel'
import { i18nT } from '../i18n/t'

const row = (over: Partial<MemoryStoreSummary>): MemoryStoreSummary => ({
  name: 'member-x', is_default: false, lineage: 'crew', exists: true, semantic_count: 0, episodic_count: 0,
  lessons_count: 0, facets_supported: true, backup_count: 0, newest_backup: null, ...over,
})

describe('storeDisplayName', () => {
  it('names the shared store Global memory and a bot store by its display name', () => {
    expect(storeDisplayName(row({ name: 'default', is_default: true }))).toBe(i18nT('memoryPage.global_memory'))
    expect(storeDisplayName(row({ owner_member: 'finance-reviewer', owner_display_name: 'Finance Reviewer' }))).toBe('Finance Reviewer')
    expect(storeDisplayName(row({ owner_member: 'finance-reviewer', owner_display_name: '' }))).toBe('finance-reviewer')
  })

  it('keeps the declared name of a store with no owner', () => {
    expect(storeDisplayName(row({ name: 'shared-legacy-notes' }))).toBe('shared-legacy-notes')
  })

})

describe('profileMemoryLabel', () => {
  const t = i18nT as unknown as TFn
  const bot = (over: Partial<MemberRosterRow>) => ({ name: 'reviewer', ...over }) as MemberRosterRow

  it('names the store a bot uses but does not own', () => {
    expect(profileMemoryLabel(bot({ name: 'default', memory_store: 'default' }), t)).toBe(i18nT('memoryPage.global_memory'))
    expect(profileMemoryLabel(bot({ memory_version: 1, memory_store: 'default' }), t)).toBe(i18nT('memoryPage.global_memory'))
    expect(profileMemoryLabel(bot({ memory_version: 1, memory_store: 'team-notes' }), t)).toBe('team-notes')
  })
})

describe('storeUsersLine', () => {
  it('says who uses the shared store and a bot-owned store, and nothing for a store with no owner', () => {
    expect(storeUsersLine(row({ name: 'default', is_default: true }))).toBe(i18nT('memoryPage.global_users'))
    expect(storeUsersLine(row({ owner_member: 'finance-reviewer', owner_display_name: 'Finance Reviewer' }))).toBe(i18nT('memoryPage.bot_users', { name: 'Finance Reviewer' }))
    expect(storeUsersLine(row({ name: 'shared-legacy-notes' }))).toBeUndefined()
  })
})

describe('storeUsersLine for the first bot', () => {
  it('says "this bot" while the first bot has no name of its own, and its name once it has one', () => {
    expect(storeUsersLine(row({ owner_member: 'mate', owner_display_name: '' }))).toBe(i18nT('memoryPage.this_bot_users'))
    expect(storeUsersLine(row({ owner_member: 'mate', owner_display_name: 'Ada' }))).toBe(i18nT('memoryPage.bot_users', { name: 'Ada' }))
  })
})
