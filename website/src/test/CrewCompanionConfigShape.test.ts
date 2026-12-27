/**
 * Where the companion's pages read the settings they share with the app's backend: the
 * accessory under `kiro`, the custom presets from the route that answers a GET.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const APP = join(__dirname, '..', 'apps', 'crew-companion')
const read = (f: string) => readFileSync(join(APP, f), 'utf8')

describe('the dress-up prop is read from its nested key', () => {
  it('by the overlay', () => {
    expect(read('pet.tsx')).toMatch(/kiro\?\.\s*accessory/)
  })
})

describe('config reads go to an endpoint that answers GET', () => {
  it('custom presets are read from the reminders snapshot, not the POST-only config path', () => {
    const src = read('petBridge.ts')
    // Assert on the CALL, not the surrounding prose: the comment above it names
    // CONFIG_PATH to explain why it is wrong, which a text search would count.
    const call = src.match(/presetsLoadCustom\(\)[\s\S]*?getJson<[^>]*>\((\w+)\)/)
    expect(call?.[1]).toBe('REMINDERS_PATH')
  })

  it('presets are still SAVED to the config path, which is the POST route', () => {
    const src = read('petBridge.ts')
    const saver = src.slice(src.indexOf('async presetsSaveCustom('))
    expect(saver.slice(0, saver.indexOf('},'))).toContain('CONFIG_PATH')
  })
})
