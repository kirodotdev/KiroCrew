/**
 * No new paragraph of English UI copy.
 *
 * A screen shows controls, their labels and their state. A sentence stays on
 * it only when a reader would make a real mistake without it, and an
 * explanation a reader wants once goes into the row's InfoTip. A catalog value
 * over MAX_WORDS words is a paragraph, which no row, tip or notice needs. A
 * Settings page also has a lower cap: a row there is a name and a control.
 *
 * The values that were already longer are listed in the baseline file, one list
 * per cap, and each list only shrinks. A value over both caps is in both lists. Text that an agent reads instead of a person is exempt.
 *
 * The rule and its questions: website/docs/frontend-conventions.md,
 * "UI copy: show, don't describe". Translations follow English, so the scan
 * reads the English source.
 */

import { describe, it, expect } from 'vitest'

import baseline from './uiCopyLength.baseline.json'
import { CATALOGS } from './catalogs'

const MAX_WORDS = 40
const MAX_SETTINGS_WORDS = 20

/** Whether *key* is copy of a Settings page. */
function onSettings(key: string): boolean {
  return key.startsWith('pages.settings.') || key.startsWith('desktopAgent.card.')
}

const CAPS = [
  { name: 'English UI copy', max: MAX_WORDS, applies: () => true, listed: baseline.keys },
  { name: 'Settings copy', max: MAX_SETTINGS_WORDS, applies: onSettings, listed: baseline.settings },
]

// Keys whose value is sent to an agent, never shown to a reader as copy.
function sentToAgent(key: string): boolean {
  return (
    key.startsWith('utils.schedulePresets.') ||
    key.startsWith('uiLocations.') ||
    key.endsWith('_prompt')
  )
}

function strings(node: unknown, path: string, out: Array<[string, string]>): void {
  if (typeof node === 'string') out.push([path, node])
  else if (node && typeof node === 'object') {
    for (const [k, v] of Object.entries(node)) strings(v, path ? `${path}.${k}` : k, out)
  }
}

function words(text: string): number {
  return text.split(/\s+/).filter(Boolean).length
}

const en = (CATALOGS as Record<string, { translation: Record<string, unknown> }>).en.translation

function overCap(max: number, applies: (key: string) => boolean): string[] {
  const all: Array<[string, string]> = []
  strings(en, '', all)
  return all
    .filter(([k, v]) => !sentToAgent(k) && applies(k) && words(v) > max)
    .map(([k]) => k)
    .sort()
}

describe.each(CAPS)('$name stays under $max words', ({ max, applies, listed }) => {
  it('adds no value over the cap', () => {
    // Shorten the new value, or move the detail into a doc. Never add its key
    // to the baseline.
    const allowed = new Set<string>(listed)
    expect(overCap(max, applies).filter((k) => !allowed.has(k))).toEqual([])
  })

  it('lists no baseline key that is now under the cap', () => {
    // A key you shortened or removed leaves the baseline in the same change.
    const over = new Set(overCap(max, applies))
    expect(listed.filter((k) => !over.has(k))).toEqual([])
  })

  it('keeps the baseline sorted and free of repeats', () => {
    expect(listed).toEqual([...new Set(listed)].sort())
  })
})

describe('the scan', () => {
  it('reads the English catalog', () => {
    const all: Array<[string, string]> = []
    strings(en, '', all)
    expect(all.length).toBeGreaterThan(1000)
  })

  it.each([
    ['Restart required.', 2, false],
    [Array(41).fill('word').join(' '), 41, true],
    [Array(40).fill('word').join(' '), 40, false],
  ])('counts %#', (text, count, over) => {
    expect(words(text)).toBe(count)
    expect(words(text) > MAX_WORDS).toBe(over)
  })

  it.each([
    ['pages.settings.browserPanel.choice_auto_note', true],
    ['desktopAgent.card.screenshots', true],
    ['desktopAgent.panel.steer', false],
    ['pages.chatPage.title', false],
  ])('counts %s as Settings copy: %s', (key, settings) => {
    expect(onSettings(key)).toBe(settings)
  })

  it('exempts text sent to an agent', () => {
    expect(sentToAgent('utils.schedulePresets.ci_failure_triage_message')).toBe(true)
    expect(sentToAgent('pages.settings.sttSettings.decoder_agent_prompt')).toBe(true)
    expect(sentToAgent('uiLocations.description.composer_project_aws_profile')).toBe(true)
    expect(sentToAgent('pages.settings.chatPanel.optimize_before_sending_note')).toBe(false)
  })
})
