import { afterEach, describe, expect, it } from 'vitest'
import { creatorParent } from './creatorParent'
import { conductorDefaultPicker, resetCrewModeCatalog, setCrewModeCatalog } from './crewMode'
import { canCarryCard, isRootSession } from '../pages/chat/command-center/model'
import { slotLineage } from '../pages/chat/closedOutsideHere'
import { makeKindOf } from '../pages/chat-sidebar/kindSections'
import { codeChannelCrews } from '../pages/chat-sidebar/codeChannelCrew'
import type { Slot } from '../pages/chat-sidebar/types'
import type { ChatSlot } from '../types'

const NEST = { slot: 'work', key: 'work', via: 'nest' as const }
const CREATOR = { slot: 'work', key: 'work' }
const chat = (o: Partial<ChatSlot>) => ({ key: 'helper', messages: 0, ...o }) as ChatSlot
const row = (o: Partial<Slot>) => ({ running: false, messages: 1, ...o }) as Slot

describe('creatorParent', () => {
  it('returns a creator edge and drops an owner-named nest edge', () => {
    expect(creatorParent(CREATOR)).toBe(CREATOR)
    expect(creatorParent({ slot: 'gone', key: 'lead', ancestor: true })).toEqual({ slot: 'gone', key: 'lead', ancestor: true })
    expect(creatorParent(NEST)).toBeNull()
    expect(creatorParent(null)).toBeNull()
    expect(creatorParent(undefined)).toBeNull()
  })
})

describe('a tab nested by the host owner is still a root', () => {
  afterEach(() => resetCrewModeCatalog())

  it('owns a dashboard package', () => {
    expect(isRootSession(chat({ parent: NEST }))).toBe(true)
    expect(isRootSession(chat({ parent: CREATOR }))).toBe(false)
  })

  it('carries a dashboard card', () => {
    expect(canCarryCard(chat({ parent: NEST }))).toBe(true)
    expect(canCarryCard(chat({ parent: CREATOR }))).toBe(false)
  })

  it('keeps the conductor default agent picker', () => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'])
    const conductor = { agent: 'kirocrew-conductor', agent_kind: 'template', crew_mode_root: true }
    expect(conductorDefaultPicker({ ...conductor, parent: NEST }, 'kirocrew-conductor')).toBe(true)
    expect(conductorDefaultPicker({ ...conductor, parent: CREATOR }, 'kirocrew-conductor')).toBe(false)
  })

  it('keeps it for a released conductor, whose birth stamp stays', () => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'])
    const released = { agent: 'kirocrew-conductor', agent_kind: 'template', created_by: 'work' }
    expect(conductorDefaultPicker({ ...released, crew_mode_root: true }, 'kirocrew-conductor')).toBe(true)
    expect(conductorDefaultPicker({ ...released, crew_mode_root: false, crew_root: 'work' }, 'kirocrew-conductor')).toBe(false)
    expect(conductorDefaultPicker(released, 'kirocrew-conductor')).toBe(false)
  })

  it('lists no nest parent among the chats it was dispatched from', () => {
    expect(slotLineage(chat({ parent: NEST }))).toEqual([])
    expect(slotLineage(chat({ parent: CREATOR }))).toEqual(['work'])
  })

  it('is not filed under a Bot that only its nest parent descends from', () => {
    const live = [row({ key: 'mate', agent_kind: 'member' }), row({ key: 'work', parent: { key: 'mate' } })]
    const kindOf = makeKindOf(live)
    expect(kindOf(row({ key: 'helper', parent: { ...NEST } }))).toBe('normal')
    expect(kindOf(row({ key: 'helper', parent: { key: 'work' } }))).toBe('mate')
  })

  it('is not folded as a code channel conductor worker', () => {
    const code = { channel_name: 'fix-login', status: 'active' as const, web_url: 'https://slack.com/app_redirect?channel=C0CODE1&team=T0TEAM1' }
    const rows = [row({ key: 'work', code_channel: code }), row({ key: 'helper', parent: NEST }), row({ key: 'w1', parent: CREATOR })]
    expect(codeChannelCrews(rows).get('work')!.map(s => s.key)).toEqual(['w1'])
  })
})
