import { describe, it, expect } from 'vitest'
import {
  EMPTY_FAVORITE, favoriteFromSession, favoriteRowLabel, favoriteRowLines,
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

  it('leaves the defaults implied: the Default Memory Mode and the model default effort say nothing', () => {
    expect(favoriteSummary(fav({ model: 'm-small' }))).toBe('m-small')
    expect(favoriteSummary(fav({ model: 'm-small', memory_mode: 'incognito' }))).toBe('m-small · Incognito')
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

describe('favoriteRowLines', () => {
  it('puts a labelled favorite\'s summary under its label', () => {
    expect(favoriteRowLines(fav({ label: 'Deep research', model: 'm-large', reasoning_effort: 'high' })))
      .toEqual({ title: 'Deep research', detail: 'm-large · High' })
  })

  it('splits an unlabelled one into what it starts and how it runs', () => {
    expect(favoriteRowLines(fav({ agent: 'kirocrew-bot', model: 'm-large', reasoning_effort: 'low' })))
      .toEqual({ title: 'kirocrew-bot · m-large', detail: 'Low' })
    expect(favoriteRowLines(fav({ agent: 'kirocrew-bot', model: 'm-large', reasoning_effort: 'high', memory_mode: 'incognito' })))
      .toEqual({ title: 'kirocrew-bot · m-large', detail: 'High · Incognito' })
    expect(favoriteRowLines(fav({ model: 'm-large' }))).toEqual({ title: 'm-large', detail: '' })
  })

  it('moves effort and mode up when the favorite sets no agent or model', () => {
    expect(favoriteRowLines(fav({ reasoning_effort: 'high', memory_mode: 'temporary' })))
      .toEqual({ title: 'High · Temporary', detail: '' })
  })
})

describe('favoriteFromSession', () => {
  it("leaves out an effort only one harness offers, so the saved favorite stays valid", () => {
    expect(favoriteFromSession({ model: 'm', reasoning_effort: 'minimal' }).reasoning_effort).toBe('')
    expect(favoriteFromSession({ model: 'm', reasoning_effort: 'xhigh' }).reasoning_effort).toBe('xhigh')
  })

  it('a persistent session saves as "follow the default"; Incognito and Temporary are kept', () => {
    expect(favoriteFromSession({ model: 'm', memory_mode: 'persistent' }).memory_mode).toBe('')
    expect(favoriteFromSession({ model: 'm' }).memory_mode).toBe('')
    expect(favoriteFromSession({ model: 'm', memory_mode: 'incognito' }).memory_mode).toBe('incognito')
    expect(favoriteFromSession({ model: 'm', memory_mode: 'temporary' }).memory_mode).toBe('temporary')
  })

  it('copies the session setup', () => {
    expect(favoriteFromSession({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: 'persistent' }))
      .toEqual(fav({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high' }))
  })

  it("keeps an explicit 'auto' and drops a kind with no agent", () => {
    expect(favoriteFromSession({ model: 'auto', agent_kind: 'member', memory_mode: 'temporary' }))
      .toEqual(fav({ model: 'auto', memory_mode: 'temporary' }))
  })
})

describe('favoriteSetsSomething', () => {
  it('is false only for a favorite that would start a plain New chat', () => {
    expect(EMPTY_FAVORITE.memory_mode).toBe('')
    expect(favoriteSetsSomething(EMPTY_FAVORITE)).toBe(false)
    expect(favoriteSetsSomething(fav({ label: 'Name only' }))).toBe(false)
    expect(favoriteSetsSomething(fav({ memory_mode: 'incognito' }))).toBe(true)
    expect(favoriteSetsSomething(fav({ reasoning_effort: 'low' }))).toBe(true)
  })
})
