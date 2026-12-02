/**
 * The memory switcher's Global pill draws `memoryPage.global_name_with_users`,
 * one key that holds the same words as `memoryPage.global_memory` and
 * `memoryPage.global_users`. In every shipped catalog the merged value is those
 * two values, name first, so a change to either one cannot leave the pill
 * reading different words from the rest of the memory page.
 *
 * The generated pseudolocale is left out: it wraps and accents each value on its
 * own, so the merged value is not the two wrapped values put together. It
 * regenerates from `en.json` and cannot drift on its own.
 */
import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'

const GENERATED = new Set(SUPPORTED_LANGUAGES.filter(l => l.devOnly).map(l => l.code))

function memoryPage(lang: string): Record<string, unknown> {
  return CATALOGS[lang].translation.memoryPage as Record<string, unknown>
}

describe('memoryPage.global_name_with_users', () => {
  for (const lang of Object.keys(CATALOGS).filter(code => !GENERATED.has(code))) {
    it(`${lang} is its own global_memory and global_users, in one name and users pair`, () => {
      const page = memoryPage(lang)
      expect(page.global_name_with_users).toBe(`<name>${page.global_memory}</name> <users>${page.global_users}</users>`)
    })
  }
})
