/**
 * The engine download notice, the two engine feature previews and the
 * auto-compaction hint call the engine "Kiro Agent", the name Settings > Agent
 * Harness shows (#22882), in every shipped catalog. None of them says "KAS".
 */
import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'

const GENERATED = new Set(SUPPORTED_LANGUAGES.filter(l => l.devOnly).map(l => l.code))

const KEYS = [
  'components.kasEngineNotice.downloading',
  'components.kasEngineNotice.downloading_progress',
  'components.kasEngineNotice.failed_title',
  'pages.developer.featurePreviewsTab.kas_subagents',
  'pages.developer.featurePreviewsTab.kas_subagents_desc',
  'pages.developer.featurePreviewsTab.kas_background_jobs',
  'pages.developer.featurePreviewsTab.kas_background_jobs_desc',
  'pages.settings.chatPanel.context_usage_at_which_auto_compaction_triggers',
]

function value(lang: string, key: string): unknown {
  let node: unknown = CATALOGS[lang].translation
  for (const part of key.split('.')) node = (node as Record<string, unknown> | undefined)?.[part]
  return node
}

describe('engine copy names Kiro Agent', () => {
  for (const lang of Object.keys(CATALOGS).filter(code => !GENERATED.has(code))) {
    it(`${lang} says Kiro Agent and never KAS`, () => {
      for (const key of KEYS) {
        expect(`${key}: ${value(lang, key)}`).toContain('Kiro Agent')
        expect(`${key}: ${value(lang, key)}`).not.toContain('KAS')
      }
    })
  }
})
