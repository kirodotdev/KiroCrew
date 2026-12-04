import { describe, it, expect } from 'vitest'
import {
  EMPTY_FAVORITE, favoriteFromSession, favoriteHarnessFor, favoriteHarnessMismatch, favoriteRowLabel,
  favoriteSetsSomething, favoriteSummary, type SessionFavorite,
} from './sessionFavorites'

const fav = (over: Partial<SessionFavorite>): SessionFavorite => ({ ...EMPTY_FAVORITE, ...over })

describe('favoriteSummary', () => {
  it('lists only what the favorite sets, in agent · model · effort · mode order', () => {
    expect(favoriteSummary(fav({ agent: 'kirocrew-bot', model: 'm-large', reasoning_effort: 'high' })))
      .toBe('kirocrew-bot · m-large · High')
    expect(favoriteSummary(fav({ agent: 'kirocrew-agent', model: 'm-small', memory_mode: 'temporary' })))
      .toBe('kirocrew-agent · m-small · Temporary')
  })

  it('leaves the defaults implied: persistent memory and the model default effort say nothing', () => {
    expect(favoriteSummary(fav({ model: 'm-small' }))).toBe('m-small')
  })

  it('names an agent through the label the roster gives it', () => {
    expect(favoriteSummary(fav({ agent: 'research-agent' }), name => (name === 'research-agent' ? 'Research' : name)))
      .toBe('Research')
  })
})

describe('favoriteRowLabel', () => {
  it('prefers the label, else the summary', () => {
    expect(favoriteRowLabel(fav({ label: 'Deep research', model: 'm-large' }))).toBe('Deep research')
    expect(favoriteRowLabel(fav({ model: 'm-large' }))).toBe('m-large')
  })
})

describe('harness', () => {
  it('a model picked on another harness does not fit the active one', () => {
    expect(favoriteHarnessMismatch(fav({ model: 'm', backend: 'claude' }), 'kas')).toBe(true)
    expect(favoriteHarnessMismatch(fav({ model: 'm', backend: 'kas' }), 'kas')).toBe(false)
  })

  it('a favorite with no model, or no recorded harness, fits any harness', () => {
    expect(favoriteHarnessMismatch(fav({ memory_mode: 'temporary', backend: 'claude' }), 'kas')).toBe(false)
    expect(favoriteHarnessMismatch(fav({ model: 'm' }), 'kas')).toBe(false)
  })

  it('an unread active harness disables nothing', () => {
    expect(favoriteHarnessMismatch(fav({ model: 'm', backend: 'claude' }), undefined)).toBe(false)
  })

  it('records the active harness only beside a model', () => {
    expect(favoriteHarnessFor('m', 'kas')).toBe('kas')
    expect(favoriteHarnessFor('', 'kas')).toBe('')
  })
})

describe('favoriteFromSession', () => {
  it("leaves out an effort only one backend offers, so the saved favorite stays valid", () => {
    expect(favoriteFromSession({ model: 'm', reasoning_effort: 'minimal' }, 'pi').reasoning_effort).toBe('')
    expect(favoriteFromSession({ model: 'm', reasoning_effort: 'xhigh' }, 'kas').reasoning_effort).toBe('xhigh')
  })

  it('copies the session setup and the harness its model runs on', () => {
    expect(favoriteFromSession({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: 'persistent' }, 'kas'))
      .toEqual(fav({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', backend: 'kas' }))
  })

  it("reads 'auto' as no model and drops a kind with no agent", () => {
    expect(favoriteFromSession({ model: 'auto', agent_kind: 'member', memory_mode: 'temporary' }, 'kas'))
      .toEqual(fav({ memory_mode: 'temporary' }))
  })
})

describe('favoriteSetsSomething', () => {
  it('is false only for a favorite that would start a plain New chat', () => {
    expect(favoriteSetsSomething(EMPTY_FAVORITE)).toBe(false)
    expect(favoriteSetsSomething(fav({ label: 'Name only' }))).toBe(false)
    expect(favoriteSetsSomething(fav({ memory_mode: 'incognito' }))).toBe(true)
    expect(favoriteSetsSomething(fav({ reasoning_effort: 'low' }))).toBe(true)
  })
})
