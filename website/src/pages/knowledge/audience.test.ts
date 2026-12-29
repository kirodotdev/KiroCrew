import { describe, expect, it } from 'vitest'
import { GLOBAL_VIEW, addAudienceBot, itemInAudience, sourceInAudience } from './audience'

const globalSource = { audience: null, audience_bot: null }
const forAda = { audience: 'member-a', audience_bot: 'ada' }
const forGone = { audience: 'member-x', audience_bot: null }

describe('the audience picker', () => {
  it('shows every source when nothing is picked', () => {
    for (const s of [globalSource, forAda, forGone]) expect(sourceInAudience(s, '')).toBe(true)
  })

  it('shows only Global sources for Global, never a source for one bot', () => {
    expect(sourceInAudience(globalSource, GLOBAL_VIEW)).toBe(true)
    expect(sourceInAudience(forAda, GLOBAL_VIEW)).toBe(false)
    expect(sourceInAudience(forGone, GLOBAL_VIEW)).toBe(false)
  })

  it('shows only that bot’s own sources for a bot', () => {
    expect(sourceInAudience(forAda, 'ada')).toBe(true)
    expect(sourceInAudience(globalSource, 'ada')).toBe(false)
    expect(sourceInAudience(forGone, 'ada')).toBe(false)
  })

  it('adds for the picked bot, and Global otherwise', () => {
    expect(addAudienceBot('ada')).toBe('ada')
    expect(addAudienceBot(GLOBAL_VIEW)).toBeUndefined()
    expect(addAudienceBot('')).toBeUndefined()
    // A bot may be named "global": its uploads stay its own, never Global.
    expect(addAudienceBot('global')).toBe('global')
    expect(sourceInAudience({ audience: 'member-g', audience_bot: 'global' }, 'global')).toBe(true)
    expect(sourceInAudience({ audience: null, audience_bot: null }, 'global')).toBe(false)
  })
})

describe('a document and the audience picker (audience.py hidden_item_sql)', () => {
  const sources = [{ id: 'g', ...globalSource }, { id: 'a', ...forAda }]
  const at = (...ids: string[]) => ids.map(source_id => ({ item_id: 'i', source_id }))

  it('follows its owner, and stays when any holder is shown', () => {
    expect(itemInAudience({ source_id: 'a', source_locations: at('a') }, sources, GLOBAL_VIEW)).toBe(false)
    expect(itemInAudience({ source_id: 'a', source_locations: at('a', 'g') }, sources, GLOBAL_VIEW)).toBe(true)
    expect(itemInAudience({ source_id: 'g', source_locations: [] }, sources, GLOBAL_VIEW)).toBe(true)
    expect(itemInAudience({ source_id: 'a', source_locations: at('a') }, sources, '')).toBe(true)
  })

  it('reads an unknown owner as none, and an unknown holder as shown', () => {
    expect(itemInAudience({ source_id: 'gone', source_locations: [] }, sources, GLOBAL_VIEW)).toBe(true)
    expect(itemInAudience({ source_id: 'gone', source_locations: at('a') }, sources, GLOBAL_VIEW)).toBe(false)
    expect(itemInAudience({ source_id: 'a', source_locations: at('gone') }, sources, GLOBAL_VIEW)).toBe(true)
  })

  it('reads a document with no owner and no holder as Global', () => {
    const bot = forAda.audience_bot
    for (const source_id of [undefined, 'gone']) {
      expect(itemInAudience({ source_id, source_locations: [] }, sources, GLOBAL_VIEW)).toBe(true)
      expect(itemInAudience({ source_id, source_locations: [] }, sources, bot)).toBe(false)
      expect(itemInAudience({ source_id, source_locations: [] }, sources, '')).toBe(true)
    }
  })
})
