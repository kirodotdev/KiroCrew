import { describe, it, expect } from 'vitest'
import {
  EMPTY_FAVORITE, favoriteClashes, favoriteFromSession, favoriteRowLabel, favoriteRowLines,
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

  it("names the folder of a favorite's project after its agent", () => {
    expect(favoriteSummary(fav({ agent: 'local-agent', agent_kind: 'template', project: '/work/repo/', model: 'm-small' })))
      .toBe('local-agent · repo · m-small')
    expect(favoriteSummary(fav({ agent: 'local-agent', agent_kind: 'template', project: 'C:\\work\\repo' }))).toBe('local-agent · repo')
  })

  it('two projects of one folder name read differently: each shows its whole path', () => {
    const a = fav({ agent: 'local-agent', agent_kind: 'template', project: '/work/client-a/service' })
    const b = fav({ agent: 'local-agent', agent_kind: 'template', project: '/work/client-b/service/' })
    const other = fav({ agent: 'local-agent', agent_kind: 'template', project: '/work/tools' })
    const clashes = favoriteClashes([a, b, other])
    expect(favoriteSummary(a, undefined, clashes)).toBe('local-agent · /work/client-a/service')
    expect(favoriteSummary(b, undefined, clashes)).toBe('local-agent · /work/client-b/service/')
    expect(favoriteSummary(other, undefined, clashes)).toBe('local-agent · tools')
    // The same project saved twice is no clash: both rows start the same place.
    expect(favoriteClashes([a, { ...a, model: 'm' }]).paths.size).toBe(0)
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
  // `kirocrew-agent` is the default template; `reviewer` is a global template;
  // the session resolves `local-agent` from its project.
  const SCOPE = { defaultTemplate: 'kirocrew-agent', projectTemplates: new Set(['local-agent']) }

  it("leaves out an effort only one harness offers, so the saved favorite stays valid", () => {
    expect(favoriteFromSession({ model: 'm', reasoning_effort: 'minimal' }, SCOPE).reasoning_effort).toBe('')
    expect(favoriteFromSession({ model: 'm', reasoning_effort: 'xhigh' }, SCOPE).reasoning_effort).toBe('xhigh')
  })

  it('a persistent session saves as "follow the default"; Incognito and Temporary are kept', () => {
    expect(favoriteFromSession({ model: 'm', memory_mode: 'persistent' }, SCOPE).memory_mode).toBe('')
    expect(favoriteFromSession({ model: 'm' }, SCOPE).memory_mode).toBe('')
    expect(favoriteFromSession({ model: 'm', memory_mode: 'incognito' }, SCOPE).memory_mode).toBe('incognito')
    expect(favoriteFromSession({ model: 'm', memory_mode: 'temporary' }, SCOPE).memory_mode).toBe('temporary')
  })

  it('copies the session setup', () => {
    expect(favoriteFromSession({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: 'persistent' }, SCOPE))
      .toEqual(fav({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high' }))
  })

  it('a template the session resolves from its project keeps that project; a Bot or the default agent does not', () => {
    expect(favoriteFromSession({ agent: 'local-agent', agent_kind: 'template', project: '/work/repo' }, SCOPE).project).toBe('/work/repo')
    expect(favoriteFromSession({ agent: 'kirocrew-bot', agent_kind: 'member', project: '/work/repo' }, SCOPE).project).toBe('')
    expect(favoriteFromSession({ agent: 'local-agent', project: '/work/repo' }, SCOPE).project).toBe('')
    expect(favoriteFromSession({ model: 'm', agent_kind: 'template', project: '/work/repo' }, SCOPE).project).toBe('')
  })

  it('a plain New chat saves as the default agent, without its per-chat folder', () => {
    // The server stamps an agent-less chat with the default template, and a
    // session folder root gives it a fresh folder: neither was picked.
    expect(favoriteFromSession({ agent: 'kirocrew-agent', agent_kind: 'template', model: 'm', project: '/home/dev/sessions/chat-1' }, SCOPE))
      .toEqual(fav({ model: 'm' }))
  })

  it("a project's own template named like the default keeps its agent and project", () => {
    // The project's spec shadows the global default of its name: the chat runs
    // that spec, which only that directory resolves.
    const shadowing = { ...SCOPE, projectTemplates: new Set(['kirocrew-agent']) }
    expect(favoriteFromSession({ agent: 'kirocrew-agent', agent_kind: 'template', project: '/work/repo' }, shadowing))
      .toEqual(fav({ agent: 'kirocrew-agent', agent_kind: 'template', project: '/work/repo' }))
  })

  it('a global template does not keep the directory it ran in', () => {
    expect(favoriteFromSession({ agent: 'reviewer', agent_kind: 'template', project: '/home/dev/sessions/chat-2' }, SCOPE))
      .toEqual(fav({ agent: 'reviewer', agent_kind: 'template' }))
  })

  it("saves no project when the session's roster could not be read", () => {
    expect(favoriteFromSession({ agent: 'local-agent', agent_kind: 'template', project: '/work/repo' }, { ...SCOPE, projectTemplates: null }).project).toBe('')
  })

  it("keeps an explicit 'auto' and drops a kind with no agent", () => {
    expect(favoriteFromSession({ model: 'auto', agent_kind: 'member', memory_mode: 'temporary' }, SCOPE))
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
