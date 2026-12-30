/**
 * The note under the desktop agent panel's compact question card says what
 * Dismiss does: on a card of one question the agent goes on without the
 * person's answer; on a card of several it skips all of them and goes on,
 * with the count in the catalog's own plural forms. It names the agent with
 * the word the same catalog's longer `dismiss_hint` uses, not the run, which
 * no other panel string names. The generated pseudolocale pads every value,
 * so it is skipped.
 */

import { afterEach, describe, it, expect } from 'vitest'

import { i18next } from './index'
import './all'
import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'
import { i18nT } from './t'

const GENERATED = new Set(SUPPORTED_LANGUAGES.filter(l => l.devOnly).map(l => l.code))
const SEVERAL = 'components.questionCard.dismiss_hint_short_all'

/** The agent, as each shipped catalog's `dismiss_hint` names it. */
const AGENT: Record<string, string> = {
  en: 'agent', de: 'Agent', es: 'agente', fr: 'agent', it: 'agente', pt: 'agente', ru: 'агент', tr: 'ajan',
  bn: 'এজেন্ট', hi: 'एजेंट', ja: 'エージェント', ko: '에이전트', 'zh-CN': '智能体', uk: 'агент',
}

type Translation = { components: { questionCard: Record<string, string> } }

afterEach(async () => {
  if (i18next.language !== 'en') await i18next.changeLanguage('en')
})

describe('the compact question card\'s Dismiss note', () => {
  const shipped = Object.keys(CATALOGS).filter(code => !GENERATED.has(code))
  const line = (code: string) => (CATALOGS[code].translation as unknown as Translation).components.questionCard

  it('reads, in English, that the agent goes on without your answer, or skips all of several questions', () => {
    expect(line('en').dismiss_hint_short).toBe('Dismiss: the agent goes on without your answer.')
    expect(i18nT(SEVERAL, { count: 3, n: '3' })).toBe('Dismiss: the agent skips all 3 questions and goes on.')
    expect(i18nT(SEVERAL, { count: 2, n: '2' })).toBe('Dismiss: the agent skips all 2 questions and goes on.')
  })

  it('agrees with the count in every Russian form', async () => {
    await i18next.changeLanguage('ru')
    expect(i18nT(SEVERAL, { count: 3, n: '3' })).toBe('Скрыть: агент пропустит все 3 вопроса и продолжит.')
    expect(i18nT(SEVERAL, { count: 5, n: '5' })).toBe('Скрыть: агент пропустит все 5 вопросов и продолжит.')
  })

  it('has a word for the agent in every shipped catalog', () => {
    expect(Object.keys(AGENT).sort()).toEqual([...shipped].sort())
  })

  it.each(shipped)('%s: names the agent as its longer dismiss_hint does, in every form, with the count in each form for several', code => {
    const word = AGENT[code]
    if (code !== 'en') expect(line(code).dismiss_hint).toContain(word)
    expect(line(code).dismiss_hint_short).toContain(word)
    const forms = Object.entries(line(code)).filter(([key]) => key.startsWith('dismiss_hint_short_all_'))
    expect(forms.map(([key]) => key.slice('dismiss_hint_short_all_'.length)).sort()).toEqual([...new Intl.PluralRules(code).resolvedOptions().pluralCategories].sort())
    for (const [, value] of forms) {
      expect(value).toContain(word)
      expect(value).toContain('{{n}}')
    }
  })
})
