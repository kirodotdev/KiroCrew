// SettingsSelect wraps Radix Select, which needs pointer APIs jsdom lacks — the
// same lightweight mock the SettingsSelect unit tests use, so options are real
// role="option" nodes we can read without opening a portal.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'

import { LANG_STORAGE_KEY } from '../i18n/detect'
import * as LanguageModule from '../i18n/LanguageProvider'

import { renderGeneralSettings } from './generalSettingsTestHelpers'

// The language picker lives in Settings > General.
const renderGeneral = () => renderGeneralSettings()

/** Open the Language dropdown and return the Auto row's text,
 *  e.g. "Auto — 简体中文". */
function autoOptionText(): string {
  fireEvent.click(screen.getByRole('combobox', { name: 'Language' }))
  const texts = screen.getAllByRole('option').map(o => o.textContent ?? '')
  const auto = texts.find(t => /Auto|自动/.test(t))
  expect(auto, `no Auto row among ${JSON.stringify(texts)}`).toBeTruthy()
  return auto as string
}

describe('GeneralSettings — language picker Auto row', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('names the BROWSER language, not the selected one', () => {
    // Explicit English on a Chinese browser: the annotation answers "what does
    // Auto give me?", so it must say 简体中文. Reading the ACTIVE language here
    // instead would echo the selection ("— English") on every browser, which is
    // both uninformative and wrong.
    localStorage.setItem(LANG_STORAGE_KEY, 'en')
    vi.spyOn(navigator, 'languages', 'get').mockReturnValue(['zh-CN', 'en'])

    renderGeneral()

    expect(autoOptionText()).toContain('简体中文')
  })

  it('falls back to the default language when the browser matches nothing', () => {
    localStorage.setItem(LANG_STORAGE_KEY, 'zh-CN')
    // Klingon is deliberately not a product locale. A plausible future language
    // would make this assert the opposite of its name when its catalog lands.
    vi.spyOn(navigator, 'languages', 'get').mockReturnValue(['tlh-US'])

    renderGeneral()

    const text = autoOptionText()
    expect(text).toContain('English')
    expect(text).not.toContain('简体中文')
  })

  // The endonym, not the English name: a user looking for Korean scans for
  // 한국어. `languages.ts` is the only place these strings live, so a language
  // registered there and missing from the picker fails here.
  it.each([['Japanese', '日本語'], ['Korean', '한국어']])(
    'offers %s as a display language',
    (_language, endonym) => {
      renderGeneral()

      fireEvent.click(screen.getByRole('combobox', { name: 'Language' }))
      expect(screen.getByRole('option', { name: endonym })).toBeInTheDocument()
    },
  )
})

describe('GeneralSettings — catalog load failure', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders the failure without a hand-off that would discard drafts', () => {
    vi.spyOn(LanguageModule, 'useLanguage').mockReturnValue({
      language: 'zh-CN',
      resolved: 'zh-CN',
      detected: 'en',
      setLanguage: vi.fn(),
      syncFailed: false,
      catalogFailed: true,
    })

    renderGeneral()

    expect(screen.getByRole('alert')).toHaveTextContent(/couldn't load the selected language/i)
    expect(screen.queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
  })

  it('renders catalog and persistence failures independently', () => {
    vi.spyOn(LanguageModule, 'useLanguage').mockReturnValue({
      language: 'zh-CN',
      resolved: 'en',
      detected: 'en',
      setLanguage: vi.fn(),
      syncFailed: true,
      catalogFailed: true,
    })

    renderGeneral()

    const alerts = screen.getAllByRole('alert')
    expect(alerts).toHaveLength(2)
    expect(alerts[0]).toHaveTextContent(/couldn't load the selected language/i)
    expect(alerts[1]).toHaveTextContent(/couldn't save this to your Kiro Crew config/i)
    expect(screen.queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
  })
})
