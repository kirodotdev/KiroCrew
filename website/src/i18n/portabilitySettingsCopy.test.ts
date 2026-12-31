/**
 * The import dialog's settings-document copy exists in every locale catalog.
 *
 * A Replace import keeps this install's config.json, config.local.json and hooks.json
 * unless the box is ticked. The dialog states which files are kept or overwritten, and a
 * second line warns that the archive is foreign. i18next renders a missing key as the
 * key string itself, so a locale without one of these would show a raw key in a dialog
 * that guards a destructive action.
 */

import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

const LOCALES_DIR = path.join(__dirname, 'locales')
const PREFIX = ['pages', 'overview', 'portabilityTab']
const KEYS = [
  'import_include_settings',
  'replace_keeps_settings',
  'import_include_settings_tip',
  'replace_overwrites_settings_dialog',
  'replace_confirm_lead',
  'replace_settings_foreign_archive',
  'settings_kept_name_hooks',
  'import_settings_installed',
  'import_settings_kept',
  'import_settings_kept_replace',
  'import_settings_not_installed',
  'import_settings_added',
  'replace_import_only_backup',
]

function lookup(doc: unknown, key: string): unknown {
  let node = doc as Record<string, unknown> | undefined
  for (const part of [...PREFIX, key]) {
    if (node === undefined || node === null || typeof node !== 'object') return undefined
    node = node[part] as Record<string, unknown> | undefined
  }
  return node
}

describe('portability settings-document copy', () => {
  // en.json is the generated English catalog; en.manual.json is its hand-written source.
  const files = readdirSync(LOCALES_DIR).filter(f => f.endsWith('.json') && f !== 'en.json')

  it('is carried by every locale catalog, whatever languages the directory holds', () => {
    expect(files.length).toBeGreaterThan(0)
    expect(files).toContain('en.manual.json')
    for (const key of KEYS) {
      const carriers = files.filter(f => {
        const value = lookup(JSON.parse(readFileSync(path.join(LOCALES_DIR, f), 'utf-8')), key)
        return typeof value === 'string' && value !== ''
      })
      expect(carriers.sort(), key).toEqual([...files].sort())
    }
  })

  it('words the box-controlled kept line differently from the plain-Replace one in every locale', () => {
    // `import_settings_kept_replace` is the old, box-free text. A locale that still has
    // it under `import_settings_kept` tells the user to retry a plain Replace, which
    // keeps the same files again.
    for (const f of files) {
      const doc = JSON.parse(readFileSync(path.join(LOCALES_DIR, f), 'utf-8'))
      expect(lookup(doc, 'import_settings_kept'), f).not.toBe(lookup(doc, 'import_settings_kept_replace'))
    }
  })

  it('words the English dialog text by what the settings hold, with no file names', () => {
    const en = JSON.parse(readFileSync(path.join(LOCALES_DIR, 'en.manual.json'), 'utf-8'))
    for (const key of ['replace_keeps_settings', 'replace_overwrites_settings_dialog']) {
      expect(lookup(en, key), key).toContain('agent, approval, channel and hook settings')
      expect(lookup(en, key), key).not.toMatch(/\.json/)
    }
    // Plain words: some settings wait for a restart, and the text names none of them.
    const dialog = lookup(en, 'replace_overwrites_settings_dialog') as string
    expect(dialog).toContain('restart the gateway')
    expect(dialog).not.toMatch(/jail|skip-permissions|sandbox|process isolation/i)
  })

  it('words the box tip by what the settings hold, and says only command hooks are disabled', () => {
    const en = JSON.parse(readFileSync(path.join(LOCALES_DIR, 'en.manual.json'), 'utf-8'))
    const tip = lookup(en, 'import_include_settings_tip') as string
    expect(tip).not.toMatch(/\.json/)
    expect(tip).toMatch(/^Tick this to replace your agent, approval, channel and hook settings/)
    expect(tip).toContain('Hooks and cron jobs that run commands come back disabled or paused')
  })
})
