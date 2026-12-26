/**
 * With vector memory on, lessons are `lesson.*` rows in the Memory page's
 * Memories list, so the Lessons info tip and the vector-edit refusal send the
 * user there by the tab label the page renders (`memoryV2.tab_memories`), in
 * every shipped locale. The generated pseudolocale pads every value, so it is
 * skipped.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'

const GENERATED = new Set(SUPPORTED_LANGUAGES.filter(l => l.devOnly).map(l => l.code))

type Translation = { memoryV2: Record<string, string>; pages: { overview: { memoryTab: Record<string, string> } } }

describe('lessons copy names the Memories tab by its label', () => {
  const shipped = Object.keys(CATALOGS).filter(code => !GENERATED.has(code))

  it.each(shipped)('%s: the Lessons tip and edit_vector name tab_memories', code => {
    const translation = CATALOGS[code].translation as unknown as Translation
    const tab = translation.memoryV2.tab_memories
    const memoryTab = translation.pages.overview.memoryTab
    expect(memoryTab.persistent_lessons_injected_into_every_session_a).toContain(tab)
    expect(memoryTab.edit_vector).toContain(tab)
  })

  it('en names no Semantic tab or browser', () => {
    const memoryTab = (CATALOGS.en.translation as unknown as Translation).pages.overview.memoryTab
    expect(memoryTab.persistent_lessons_injected_into_every_session_a).not.toContain('Semantic')
    expect(memoryTab.edit_vector).not.toContain('Semantic')
  })
})
