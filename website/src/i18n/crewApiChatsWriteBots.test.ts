/**
 * The install card's `chats:write` line names the Bots the App opens chats with.
 * An App that may also make Bots (`bots:create`) opens chats with those too
 * (`local_authorization.bots_in_range`), so the sentence that names the ticked Bots
 * must not say "only" in any language. The English source never did.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'

const KEYS = ['crew_api_scope_chats_write', 'crew_api_scope_chats_write_unasked', 'crew_api_scope_chats_write_own_bots', 'crew_api_scope_chats_write_unasked_own_bots']

/** Whole words meaning "only", for languages that put spaces between words. */
const ONLY_WORDS: Record<string, string[]> = {
  en: ['only'],
  de: ['nur', 'ausschließlich'],
  es: ['solo', 'sólo', 'solamente', 'únicamente'],
  fr: ['seulement', 'uniquement'],
  it: ['solo', 'soltanto', 'unicamente'],
  pt: ['só', 'somente', 'apenas'],
  ru: ['только', 'лишь'],
  tr: ['yalnızca', 'sadece'],
  hi: ['सिर्फ़', 'सिर्फ', 'केवल'],
  bn: ['শুধু', 'কেবল'],
}

/** "Only" markers for languages without spaces between words. */
const ONLY_MARKS: Record<string, RegExp> = {
  'zh-CN': /只|仅/,
  ja: /だけ|のみ/,
  ko: /Bot만|뿐/,
}

function trStrings(code: string): Record<string, string> {
  const bundle = (CATALOGS as Record<string, { translation: { components: { appstore: { trustAppModal: Record<string, string> } } } }>)[code]
  return bundle.translation.components.appstore.trustAppModal
}

/** The sentence that holds the Bots-section name (`{{card}}`). */
function botsSentence(text: string): string {
  const sentences = text.split(/(?<=[.。।])\s*/)
  return sentences.find(s => s.includes('{{card}}')) ?? ''
}

function saysOnly(code: string, sentence: string): boolean {
  const mark = ONLY_MARKS[code]
  if (mark) return mark.test(sentence)
  const words = ONLY_WORDS[code] ?? ONLY_WORDS.en
  const tokens = sentence.toLowerCase().split(/[\s,«»“”„‘’"()]+/)
  return tokens.some(t => words.includes(t))
}

describe('the chats:write line does not say "only" about the ticked Bots', () => {
  for (const { code } of SUPPORTED_LANGUAGES) {
    if (code === 'en-XA') continue
    it(`${code}`, () => {
      const strings = trStrings(code)
      for (const key of KEYS) {
        const sentence = botsSentence(strings[key] ?? '')
        expect(sentence, `${code} ${key} has no sentence naming {{card}}`).not.toBe('')
        expect(saysOnly(code, sentence), `${code} ${key}: ${sentence}`).toBe(false)
      }
    })
  }

  it('catches the wording it guards against', () => {
    expect(saysOnly('de', 'Öffnet eigene Chats, nur mit den Bots, die du unter „{{card}}“ ankreuzt.')).toBe(true)
    expect(saysOnly('zh-CN', '只用你在“{{card}}”里勾选的 Bot。')).toBe(true)
    expect(saysOnly('ko', '‘{{card}}’에서 선택한 Bot만 씁니다.')).toBe(true)
  })
})
