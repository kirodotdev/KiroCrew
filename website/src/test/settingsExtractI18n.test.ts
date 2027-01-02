import { describe, it, expect } from 'vitest'

import { extractFromSource } from '../../scripts/settingsExtract'

/**
 * Guards the i18n awareness of the settings extractor.
 *
 * The extractor feeds `SETTINGS_REGISTRY`, which powers command-palette settings
 * search. It must resolve `label={t('...')}` calls, not just string literals: a
 * label matched only as a string literal leaves a t()-wrapped setting silently
 * un-searchable — the control still renders, but no query can find it, with no
 * type error and no failing render test. These cases pin the resolution
 * behaviour so a future refactor of the regexes can't quietly break it.
 *
 * `DisplayPanel.tsx` is used as the filename because the extractor only emits
 * entries for files in its panel→tab map.
 */

const FILE = 'DisplayPanel.tsx'

describe('settingsExtract — i18n-aware label resolution', () => {
  it('resolves a t() label to its English catalog value', () => {
    const { entries } = extractFromSource(
      `<SettingsSelect label={t('settings.display.language.label')} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(1)
    expect(entries[0]).toMatchObject({
      label: 'Language',
      labelKey: 'settings.display.language.label',
    })
  })

  it('resolves a t() description alongside a t() label', () => {
    const { entries } = extractFromSource(
      `<SettingsSelect
         label={t('settings.display.language.label')}
         description={t('pages.settings.chatPanel.background_compaction_cost')}
         value={x} onChange={f} />`,
      FILE,
    )
    expect(entries[0].description).toBe('Each summary uses credits.')
  })

  it('accepts double quotes and inner whitespace in the t() call', () => {
    const { entries } = extractFromSource(
      `<SettingsSelect label={ t( "settings.display.language.label" ) } value={x} onChange={f} />`,
      FILE,
    )
    expect(entries[0].label).toBe('Language')
  })

  it('retains the exact key from an i18nT() label', () => {
    const { entries } = extractFromSource(
      `<SettingsSelect label={i18nT('settings.display.language.label')} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries[0]).toMatchObject({
      label: 'Language',
      labelKey: 'settings.display.language.label',
    })
  })

  it('still extracts plain string literals', () => {
    // Un-converted panels must keep working — the extractor has to handle a
    // partially-converted tree, which is the normal state mid-migration.
    const { entries } = extractFromSource(
      `<SettingsToggle label="Zoom Level" description="Native window zoom" value={x} onChange={f} />`,
      FILE,
    )
    expect(entries[0].label).toBe('Zoom Level')
    expect(entries[0].description).toBe('Native window zoom')
  })

  it('skips a t() label whose key is not in the catalog', () => {
    // Emitting the raw key would put `settings.nope.missing` in the search
    // index as if it were a label — worse than not indexing the setting.
    const { entries, skipped } = extractFromSource(
      `<SettingsSelect label={t('settings.nope.missing')} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(0)
    expect(skipped).toBe(1)
  })

  it('reads a conditional pair of translation calls as its plain (else) key', () => {
    // A row whose label is reworded under a condition (Scheduled's time fields
    // while the sun decides) stays indexed under its own label and hint.
    const { entries } = extractFromSource(
      `<SettingsInput type="time"
         label={sunDecides ? i18nT('pages.settings.displayPanel.theme_schedule_light_from_fallback') : i18nT('pages.settings.displayPanel.theme_schedule_light_from')}
         hint={sunDecides ? i18nT('pages.settings.browserPanel.cred_domains_tip') : i18nT('pages.settings.computerUsePanel.more_tokens_tip')}
         value={x} onChange={f} configKey="dashboard.theme_schedule_light" />`,
      FILE,
    )
    expect(entries).toHaveLength(1)
    expect(entries[0]).toMatchObject({
      label: 'Light from',
      labelKey: 'pages.settings.displayPanel.theme_schedule_light_from',
      hint: 'A higher number uses more tokens.',
      configKey: 'dashboard.theme_schedule_light',
    })
  })

  it('reads a hint hidden under a condition as its plain (else) key', () => {
    // A tip dropped in one layout stays on the row in the other, so palette
    // search and the agent registry keep it.
    const { entries } = extractFromSource(
      `<SettingsButtonGroup
         label={i18nT('settings.display.language.label')}
         hint={phoneLayout ? undefined : i18nT('pages.settings.computerUsePanel.more_tokens_tip')}
         value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(1)
    expect(entries[0].hint).toBe('A higher number uses more tokens.')
  })

  it('still skips a label hidden under a condition', () => {
    // Only a hint may be absent in one branch: a row always has a label.
    const { entries, skipped } = extractFromSource(
      `<SettingsSelect label={flag ? undefined : i18nT('settings.display.language.label')} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(0)
    expect(skipped).toBe(1)
  })

  it('still skips a genuinely dynamic label', () => {
    const { entries, skipped } = extractFromSource(
      `<SettingsSelect label={someVariable} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(0)
    expect(skipped).toBe(1)
  })
})

describe('settingsExtract — quote-aware JSX prop parsing', () => {
  it('does not terminate tag early on > inside a double-quoted prop value', () => {
    const { entries } = extractFromSource(
      `<SettingsSelect label="Threshold" description="lower = more, > 50% is aggressive" value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(1)
    expect(entries[0].label).toBe('Threshold')
    expect(entries[0].description).toBe('lower = more, > 50% is aggressive')
  })

  it('does not terminate tag early on > inside a single-quoted expression prop', () => {
    // Single-quoted strings inside JSX expression braces
    const { entries } = extractFromSource(
      `<SettingsToggle label="Check" description={'if count > limit'} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(1)
    expect(entries[0].label).toBe('Check')
    expect(entries[0].description).toBe('if count > limit')
  })

  it('handles } inside a quoted string within a JSX expression', () => {
    const { entries } = extractFromSource(
      `<SettingsSelect label={t('settings.display.language.label')} description={"use } carefully"} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(1)
    expect(entries[0].label).toBe('Language')
    expect(entries[0].description).toBe('use } carefully')
  })

  it('handles > inside a JSX expression string', () => {
    const { entries } = extractFromSource(
      `<SettingsInput label="Limit" description={"values > 100 are capped"} value={x} onChange={f} />`,
      FILE,
    )
    expect(entries).toHaveLength(1)
    expect(entries[0].label).toBe('Limit')
    expect(entries[0].description).toBe('values > 100 are capped')
  })

  it('reads past a JSX comment in a prop whose prose holds an apostrophe or a brace', () => {
    const { entries, skipped } = extractFromSource(
      `<SettingsInput label="Model" configKey="agent.model" after={<div>{/* keeps a user's focus } */}<b /></div>} value={x} onChange={f} />`,
      FILE,
    )
    expect(skipped).toBe(0)
    expect(entries).toHaveLength(1)
    expect(entries[0].label).toBe('Model')
    expect(entries[0].configKey).toBe('agent.model')
  })
})
