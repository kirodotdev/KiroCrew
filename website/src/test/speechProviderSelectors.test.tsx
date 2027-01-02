/**
 * The STT and TTS provider pickers render from the gateway's served provider
 * list, and fall back to today's hardcoded options when an older gateway serves
 * none.
 *
 * `acme` stands for a provider a composed edition registered. The cases pinned
 * here: the fallback keeps today's options in today's order with no new text; a
 * registered provider appears after the built-ins in both pickers; and an
 * unavailable one stays selectable with its reason and a sign-in hint under the
 * picker.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, cleanup, waitFor, within } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import { initI18n } from '../i18n'
import { api } from '../api/client'
import { VoicePanel } from '../pages/settings/VoicePanel'
import SttSettings from '../pages/settings/SttSettings'
import { parseSpeechProviders, speechProviderNotice } from '../lib/speechProviders'

vi.mock('../pages/settings/SttSettings', async importOriginal => {
  const real = await importOriginal<typeof import('../pages/settings/SttSettings')>()
  // VoicePanel mounts SttSettings below its own card. Stubbed only inside the
  // VoicePanel cases, so each picker is the only Provider combobox on screen.
  return { default: (props: { cardIndex?: number }) => (stubStt ? <div data-testid="stt-stub" /> : <real.default {...props} />) }
})
let stubStt = false

beforeEach(async () => {
  // Radix Select schedules deferred work on open/close; see SettingsVoicePanelCoverage.
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.stubGlobal('jest', vi)
  await initI18n('en')
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { enumerateDevices: async () => [] },
  })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

const ACME_READY = { name: 'acme', label: 'Acme Speech', builtin: false, available: true, reason: null, action: null }
const ACME_SIGNED_OUT = {
  ...ACME_READY,
  available: false,
  reason: 'Not signed in to Acme.',
  action: { kind: 'login', label: 'Acme account' },
}
/** A provider whose check timed out: a failure, not a missing prerequisite. */
const ACME_CHECK_FAILED = { ...ACME_READY, available: false, reason: 'the provider did not answer in time', error: true }
const builtin = (name: string) => ({ name, label: name, builtin: true, available: true, reason: null, action: null })

async function optionNames(picker: RegExp): Promise<string[]> {
  fireEvent.click(screen.getByRole('combobox', { name: picker }))
  const opts = await screen.findAllByRole('option', undefined, { timeout: 5_000 })
  const names = opts.map(o => o.textContent ?? '')
  fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
  return names
}

/* ── the parser ───────────────────────────────────────────────────────────── */

describe('parseSpeechProviders', () => {
  it('returns null when there is no list to render from', () => {
    expect(parseSpeechProviders(undefined)).toBeNull()
    expect(parseSpeechProviders([])).toBeNull()
    expect(parseSpeechProviders('local')).toBeNull()
  })

  it('reads bare names as available built-ins', () => {
    expect(parseSpeechProviders(['local', 'transcribe'])?.map(p => [p.name, p.builtin, p.available]))
      .toEqual([['local', true, true], ['transcribe', true, true]])
  })

  it('drops malformed and repeated entries, and an unknown action kind', () => {
    const out = parseSpeechProviders([
      builtin('local'), { label: 'no name' }, 7, null, builtin('local'),
      { ...ACME_SIGNED_OUT, action: { kind: 'install', label: 'x' } },
    ])
    expect(out?.map(p => p.name)).toEqual(['local', 'acme'])
    expect(out?.[1].action).toBeNull()
  })

  it('reads `error` only when it is exactly true', () => {
    const out = parseSpeechProviders([ACME_CHECK_FAILED, { ...ACME_SIGNED_OUT, error: 'yes' }, ACME_SIGNED_OUT])
    expect(out?.map(p => p.error)).toEqual([true])
    expect(parseSpeechProviders([{ ...ACME_SIGNED_OUT, error: 'yes' }])?.[0].error).toBe(false)
    expect(parseSpeechProviders(['local'])?.[0].error).toBe(false)
  })

  it('gives a notice only for an unavailable registered provider', () => {
    const served = parseSpeechProviders([{ ...builtin('local'), available: false, reason: 'x' }, ACME_SIGNED_OUT])
    expect(speechProviderNotice(served, 'local')).toBeNull()
    expect(speechProviderNotice(served, 'acme')?.reason).toBe('Not signed in to Acme.')
    expect(speechProviderNotice(null, 'acme')).toBeNull()
  })
})

/* ── TTS: Settings ▸ Voice ▸ Text-to-Speech ───────────────────────────────── */

function seedVoice(over: Record<string, unknown>) {
  type VoiceConfig = Awaited<ReturnType<typeof api.voiceConfig>>
  const cfg = {
    enabled: false, provider: 'system', voice: 'Ruth', engine: 'generative', rate: '100%',
    autoSpeak: false, aws_profile: '', region: '', system_voice: '', ...over,
  } as VoiceConfig
  vi.spyOn(api, 'voiceConfig').mockResolvedValue(cfg)
  vi.spyOn(api, 'voiceVoices').mockResolvedValue({ voices: [], provider: cfg.provider, language_code: cfg.language_code } as never)
  vi.spyOn(api, 'voiceSystemVoices').mockResolvedValue({ available: true, voices: [] })
  vi.spyOn(api, 'updateVoiceConfig').mockImplementation(async (patch: object) => ({ ...cfg, ...patch }) as VoiceConfig)
  stubStt = true
  return renderWithProviders(<VoicePanel />)
}

const TTS_BUILTINS = ['System (built-in)', 'Amazon Polly (cloud)']

describe('TTS provider picker', () => {
  it('falls back to today\'s options, in order, when the gateway serves no list', async () => {
    seedVoice({})
    await screen.findByRole('combobox', { name: /Provider/ }, { timeout: 5_000 })
    expect(await optionNames(/Provider/)).toEqual(TTS_BUILTINS)
    expect(screen.queryByTestId('tts-provider-notice')).toBeNull()
  })

  it('lists a registered provider after the built-ins', async () => {
    seedVoice({ provider: 'acme', providers: [builtin('system'), builtin('polly'), ACME_READY] })
    await screen.findByRole('combobox', { name: /Provider/ }, { timeout: 5_000 })
    expect(await optionNames(/Provider/)).toEqual([...TTS_BUILTINS, 'Acme Speech'])
    expect(screen.queryByTestId('tts-provider-notice')).toBeNull()
  })

  it('keeps an unavailable provider selected, with its reason and a sign-in hint', async () => {
    seedVoice({ provider: 'acme', providers: [builtin('system'), builtin('polly'), ACME_SIGNED_OUT] })
    const notice = await screen.findByTestId('tts-provider-notice', undefined, { timeout: 5_000 })
    expect(notice.textContent).toContain('Not signed in to Acme.')
    expect(screen.getByTestId('tts-provider-notice-login').textContent).toBe('Sign in with your Acme account to use it.')
    expect(screen.getByRole('combobox', { name: /Provider/ }).textContent).toContain('Acme Speech')
    // A prerequisite is status text, not an error.
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows a failed check as an error with the agent hand-off', async () => {
    seedVoice({ provider: 'acme', providers: [builtin('system'), builtin('polly'), ACME_CHECK_FAILED] })
    const notice = await screen.findByTestId('tts-provider-notice', undefined, { timeout: 5_000 })
    expect(notice.getAttribute('role')).toBe('alert')
    expect(notice.textContent).toContain('the provider did not answer in time')
    expect(within(notice).getByRole('button', { name: /agent/i })).toBeTruthy()
    expect(screen.queryByTestId('tts-provider-notice-login')).toBeNull()
  })
})

/* ── TTS: the voice of a registered provider ──────────────────────────────── */

const FRENCH = [
  { id: 'Lea', name: 'Léa', languageCode: 'fr-FR', gender: 'Female' },
  { id: 'Remi', name: 'Rémi', languageCode: 'fr-FR', gender: 'Male' },
]
const VOICE_PICKER = /^Voice$/

describe('TTS voice picker of a registered provider', () => {
  type Listed = { voices: unknown[]; provider?: string; language_code?: string }
  const seedAcme = (voices: () => Promise<Listed>, over: Record<string, unknown> = {}) => {
    const view = seedVoice({
      provider: 'acme', providers: [builtin('system'), builtin('polly'), ACME_READY],
      language_code: 'fr-FR', language_codes: ['', 'en-US', 'fr-FR'], ...over,
    })
    vi.spyOn(api, 'voiceVoices').mockImplementation((async () => ({ provider: 'acme', language_code: 'fr-FR', ...await voices() })) as never)
    return view
  }

  it('offers the listed voices and saves the one picked', async () => {
    const { queryClient } = seedAcme(async () => ({ voices: FRENCH }), { voice: 'Lea' })
    const cfg = await api.voiceConfig()
    let voice = 'Lea'
    vi.spyOn(api, 'voiceConfig').mockImplementation(async () => ({ ...cfg, voice }) as never)
    vi.spyOn(api, 'updateVoiceConfig').mockImplementation(async (patch: object) => {
      voice = (patch as { voice: string }).voice
      return { ok: true } as never
    })
    const picker = await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
    expect(picker.textContent).toContain('Léa (fr-FR F)')
    fireEvent.click(picker)
    fireEvent.click(await screen.findByRole('option', { name: 'Rémi (fr-FR M)' }))
    await waitFor(() => expect(api.updateVoiceConfig).toHaveBeenCalledWith({ voice: 'Remi' }))
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    await waitFor(() => expect(picker).toBeEnabled())
    expect(picker).toHaveTextContent('Rémi (fr-FR M)')
    expect(api.voiceVoices).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('voice-list-note')).toBeNull()
  })

  it.each(['Rémi', 'remi'])('keeps a saved %s separate from the listed Remi', async voice => {
    seedAcme(async () => ({ voices: FRENCH }), { voice })
    const picker = await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
    expect(picker).toHaveTextContent(voice)
    expect(await optionNames(VOICE_PICKER)).toEqual(['Provider default', voice, 'Léa (fr-FR F)', 'Rémi (fr-FR M)'])
    expect(screen.getByTestId('voice-list-note')).toHaveTextContent(voice)
  })

  it('keeps a saved voice the list does not hold, and says so', async () => {
    seedAcme(async () => ({ voices: FRENCH }), { voice: 'Nova' })
    const note = await screen.findByTestId('voice-list-note', undefined, { timeout: 5_000 })
    expect(note.textContent).toContain('Nova is not in this list.')
    expect(await optionNames(VOICE_PICKER)).toEqual(['Provider default', 'Nova', 'Léa (fr-FR F)', 'Rémi (fr-FR M)'])
  })

  it.each([[FRENCH], [[]]])('says that a list is not whole, not that a saved voice should be replaced', async voices => {
    seedAcme(async () => ({ voices, omitted: 1 }), { voice: 'Nova' })
    const note = await screen.findByTestId('voice-list-note', undefined, { timeout: 5_000 })
    expect(note).toHaveTextContent(/^Not all voices of this provider are shown\.$/)
  })

  it.each(['Ruth', ''])('names an unchosen voice (%j) as the default of the provider', async voice => {
    seedAcme(async () => ({ voices: FRENCH }), { voice })
    const picker = await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
    expect(picker).toHaveTextContent('Provider default')
    expect(await optionNames(VOICE_PICKER)).toEqual(['Provider default', 'Léa (fr-FR F)', 'Rémi (fr-FR M)'])
    expect(screen.queryByTestId('voice-list-note')).toBeNull()
  })

  it('goes back to the default of the provider after a voice was chosen', async () => {
    const { queryClient } = seedAcme(async () => ({ voices: FRENCH }), { voice: 'Lea' })
    const cfg = await api.voiceConfig()
    let saved = {}
    vi.spyOn(api, 'voiceConfig').mockImplementation(async () => ({ ...cfg, ...saved }) as never)
    vi.spyOn(api, 'updateVoiceConfig').mockImplementation(async (patch: object) => { saved = patch; return { ok: true } as never })
    const picker = await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
    fireEvent.click(picker)
    fireEvent.click(await screen.findByRole('option', { name: 'Provider default' }))
    await waitFor(() => expect(api.updateVoiceConfig).toHaveBeenCalledWith({ voice: 'Ruth' }))
    // The settings read after the save must leave the picker on the default.
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    await waitFor(() => expect(picker).toBeEnabled())
    expect(picker).toHaveTextContent('Provider default')
  })

  it('shows no picker for a provider that lists no voices', async () => {
    seedAcme(async () => ({ voices: [] }))
    await screen.findByRole('combobox', { name: /Language/ }, { timeout: 5_000 })
    await waitFor(() => expect(api.voiceVoices).toHaveBeenCalled())
    expect(screen.queryByRole('combobox', { name: VOICE_PICKER })).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('refuses the list of Polly for a registered provider', async () => {
    seedAcme(async () => ({ voices: FRENCH, provider: undefined, language_code: undefined }))
    expect(await screen.findByText('Could not load the voice list.', undefined, { timeout: 5_000 })).toBeTruthy()
    expect(screen.queryByRole('combobox', { name: VOICE_PICKER })).toBeNull()
  })

  it('shows no error on an older gateway, which names no provider', async () => {
    seedAcme(async () => ({ voices: [], provider: undefined, language_code: undefined }))
    await waitFor(() => expect(api.voiceVoices).toHaveBeenCalled(), { timeout: 5_000 })
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(screen.queryByText('Could not load the voice list.')).toBeNull()
  })

  it('shows a failed list as an error that Retry clears', async () => {
    let fail = true
    seedAcme(async () => { if (fail) throw new Error('502'); return { voices: FRENCH } })
    expect(await screen.findByText('Could not load the voice list.', undefined, { timeout: 5_000 })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })).toBeTruthy()
  })

  describe('when the language changes', () => {
    const ENGLISH = [{ id: 'Ruth', name: 'Ruth', languageCode: 'en-US', gender: 'Female' }]

    /** A gateway that answers each list for the language SAVED when it reads the config.
     *  A save stays on its way until the returned function lands it. */
    const seedGateway = async (list: (saved: () => string) => Promise<Listed>) => {
      let saved = 'fr-FR'
      const saving: ((accepted: boolean) => void)[] = []
      const view = seedAcme(() => list(() => saved), { voice: 'Lea' })
      const cfg = await api.voiceConfig()
      vi.spyOn(api, 'voiceConfig').mockImplementation(async () => ({ ...cfg, language_code: saved }) as never)
      vi.spyOn(api, 'updateVoiceConfig').mockImplementation(async (patch: object) => {
        await new Promise<void>((resolve, reject) => {
          saving.push(accepted => {
            if (accepted) resolve()
            else reject(new Error('write refused'))
          })
        })
        saved = (patch as { language_code?: string }).language_code ?? saved
        return { ok: true } as never
      })
      const landSave = async (accepted = true) => {
        await waitFor(() => expect(saving).toHaveLength(1), { timeout: 5_000 })
        await act(async () => { saving.pop()!(accepted) })
      }
      return { ...view, landSave }
    }
    const pickLanguage = async (name: RegExp) => {
      fireEvent.click(await screen.findByRole('combobox', { name: /Language/ }, { timeout: 5_000 }))
      fireEvent.click(await screen.findByRole('option', { name }))
    }
    const voicesOf = (language: string) => ({ voices: language === 'fr-FR' ? FRENCH : ENGLISH, language_code: language })

    it('lists the new voices though the list is slower than the save', async () => {
      const lists: (() => void)[] = []
      const { landSave } = await seedGateway(async saved => {
        const language = saved()
        await new Promise<void>(r => { lists.push(r) })
        return voicesOf(language)
      })
      const answerLists = async () => {
        await waitFor(() => expect(lists).not.toHaveLength(0), { timeout: 5_000 })
        lists.splice(0).forEach(answer => answer())
      }
      await answerLists()
      await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
      await pickLanguage(/en-US/)
      await landSave()
      await answerLists()
      await screen.findByTestId('voice-list-note', undefined, { timeout: 5_000 })
      expect(await optionNames(VOICE_PICKER)).toEqual(['Lea', 'Ruth (en-US F)'])
    })

    it('drops a list still on its way for the old language', async () => {
      const gates: (() => void)[] = []
      // Reads the config only when released, so the first request answers in English.
      const { landSave } = await seedGateway(async saved => {
        await new Promise<void>(r => { gates.push(r) })
        return voicesOf(saved())
      })
      await waitFor(() => expect(gates).toHaveLength(1), { timeout: 5_000 })
      await pickLanguage(/en-US/)
      await landSave()
      await waitFor(() => expect(gates).toHaveLength(2), { timeout: 5_000 })

      // Back to French with the first request still out: it is asked for again, not waited for.
      await pickLanguage(/fr-FR/)
      await landSave()
      await waitFor(() => expect(gates).toHaveLength(3), { timeout: 5_000 })
      gates[2]()
      await waitFor(() => expect(screen.getByRole('combobox', { name: VOICE_PICKER }).textContent).toContain('Léa (fr-FR F)'), { timeout: 5_000 })
    })

    it('refuses a list for a language another tab has saved', async () => {
      const { queryClient } = await seedGateway(async () => voicesOf('en-US'))
      expect(await screen.findByText('Could not load the voice list.', undefined, { timeout: 5_000 })).toBeTruthy()
      expect(queryClient.getQueryData(['voiceVoices', 'acme', 'fr-FR'])).toBeUndefined()
      expect(screen.queryByRole('combobox', { name: VOICE_PICKER })).toBeNull()

      const cfg = await api.voiceConfig()
      vi.spyOn(api, 'voiceConfig').mockResolvedValue({ ...cfg, language_code: 'en-US' } as never)
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
      await screen.findByTestId('voice-list-note', undefined, { timeout: 5_000 })
      expect(await optionNames(VOICE_PICKER)).toEqual(['Lea', 'Ruth (en-US F)'])
    })

    it('reads no list while the settings are being read again', async () => {
      const { queryClient } = await seedGateway(async saved => voicesOf(saved()))
      await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
      const cfg = await api.voiceConfig()
      let answer = () => {}
      vi.spyOn(api, 'voiceConfig').mockImplementation(() => new Promise(resolve => { answer = () => resolve(cfg as never) }))
      // The language may be about to change, so the listed voices are held back too.
      act(() => { void queryClient.invalidateQueries({ queryKey: ['voiceConfig'] }) })
      await waitFor(() => expect(screen.getByRole('combobox', { name: VOICE_PICKER })).toBeDisabled())
      await act(async () => { answer() })
      await waitFor(() => expect(screen.getByRole('combobox', { name: VOICE_PICKER })).toBeEnabled())

      queryClient.removeQueries({ queryKey: ['voiceVoices'] })
      const reads = vi.mocked(api.voiceVoices).mock.calls.length
      act(() => { void queryClient.invalidateQueries({ queryKey: ['voiceConfig'] }) })
      await act(async () => { await vi.advanceTimersByTimeAsync(100) })
      expect(api.voiceVoices).toHaveBeenCalledTimes(reads)
      await act(async () => { answer() })
      await waitFor(() => expect(api.voiceVoices).toHaveBeenCalledTimes(reads + 1))
    })

    it('saves nothing from a menu left open while the settings are read again', async () => {
      const { queryClient } = await seedGateway(async saved => voicesOf(saved()))
      fireEvent.click(await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 }))
      const remi = await screen.findByRole('option', { name: 'Rémi (fr-FR M)' })
      vi.spyOn(api, 'voiceConfig').mockImplementation(() => new Promise(() => {}))
      act(() => { void queryClient.invalidateQueries({ queryKey: ['voiceConfig'] }) })
      await act(async () => { await vi.advanceTimersByTimeAsync(100) })
      fireEvent.click(remi)
      await act(async () => { await vi.advanceTimersByTimeAsync(100) })
      expect(api.updateVoiceConfig).not.toHaveBeenCalled()
    })

    it('offers no voice from an earlier list once a new read fails', async () => {
      let fail = false
      const { queryClient } = await seedGateway(async saved => { if (fail) throw new Error('502'); return voicesOf(saved()) })
      await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
      fail = true
      await act(async () => { await queryClient.invalidateQueries({ queryKey: ['voiceVoices'] }) })
      expect(await screen.findByText('Could not load the voice list.', undefined, { timeout: 5_000 })).toBeTruthy()
      expect(screen.queryByRole('combobox', { name: VOICE_PICKER })).toBeNull()
    })

    it('reads an empty list again when it named no provider', async () => {
      let switched = true
      const { queryClient } = await seedGateway(async saved => switched
        ? { voices: [], provider: undefined, language_code: undefined } : voicesOf(saved()))
      await waitFor(() => expect(api.voiceVoices).toHaveBeenCalledTimes(1), { timeout: 5_000 })
      expect(screen.queryByRole('combobox', { name: VOICE_PICKER })).toBeNull()
      switched = false
      let answer = () => {}
      const cfg = await api.voiceConfig()
      vi.spyOn(api, 'voiceConfig').mockImplementation(() => new Promise(resolve => { answer = () => resolve(cfg as never) }))
      act(() => { void queryClient.invalidateQueries({ queryKey: ['voiceConfig'] }) })
      await act(async () => { await vi.advanceTimersByTimeAsync(100) })
      await act(async () => { answer() })
      expect(await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })).toBeTruthy()
    })

    it('does not let Retry read the old language while the new one is being saved', async () => {
      const { landSave, queryClient } = await seedGateway(async saved => voicesOf(saved()))
      await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
      await expect(queryClient.fetchQuery({
        queryKey: ['voiceVoices', 'acme', 'en-US'],
        queryFn: async () => { throw new Error('502') },
      })).rejects.toThrow('502')

      await pickLanguage(/en-US/)
      const retry = await screen.findByRole('button', { name: 'Retry' })
      expect(retry).toBeDisabled()
      fireEvent.click(retry)
      expect(api.voiceVoices).toHaveBeenCalledTimes(1)
      await landSave()
      await screen.findByTestId('voice-list-note', undefined, { timeout: 5_000 })
      expect(await optionNames(VOICE_PICKER)).toEqual(['Lea', 'Ruth (en-US F)'])
    })

    it.each([true, false])('reads no list in a reopened panel until the save settles (accepted: %s)', async accepted => {
      const { landSave, queryClient, rerender } = await seedGateway(async saved => voicesOf(saved()))
      await screen.findByRole('combobox', { name: VOICE_PICKER }, { timeout: 5_000 })
      await pickLanguage(/en-US/)
      await waitFor(() => expect(api.updateVoiceConfig).toHaveBeenCalledWith({ language_code: 'en-US' }))

      rerender(<VoicePanel key="reopened" />)
      expect(await screen.findByRole('combobox', { name: /Language/ })).toBeDisabled()
      await act(async () => { await vi.advanceTimersByTimeAsync(100) })
      expect(api.voiceVoices).toHaveBeenCalledTimes(1)
      const picker = screen.queryByRole('combobox', { name: VOICE_PICKER })
      if (picker) expect(picker).toBeDisabled()

      await landSave(accepted)
      await waitFor(() => expect(queryClient.isMutating()).toBe(0))
      if (accepted) {
        await screen.findByTestId('voice-list-note', undefined, { timeout: 5_000 })
        expect(await optionNames(VOICE_PICKER)).toEqual(['Lea', 'Ruth (en-US F)'])
      } else {
        await waitFor(() => expect(screen.getByRole('combobox', { name: /Language/ })).toHaveTextContent('fr-FR'))
        await waitFor(() => expect(screen.getByRole('combobox', { name: VOICE_PICKER })).toBeEnabled())
        expect(await optionNames(VOICE_PICKER)).toEqual(['Provider default', 'Léa (fr-FR F)', 'Rémi (fr-FR M)'])
      }
    })
  })
})

/* ── STT: Settings ▸ Voice ▸ Speech-to-Text ───────────────────────────────── */

function seedStt(over: Record<string, unknown>, status: Record<string, unknown> = {}) {
  stubStt = false
  vi.spyOn(api, 'sttConfig').mockResolvedValue({
    enabled: true, provider: 'local', model: 'base', available: true, streaming: false,
    streaming_providers: ['local', 'apple', 'transcribe'], language_codes: ['en-US'], prereqs: [],
    transcribe_languages_min: 2, transcribe_languages_max: 5, ...over,
  } as never)
  vi.spyOn(api, 'sttStatus').mockResolvedValue({
    available: true, code: '', detail: '', models: [], ...status,
    download: { step: 'idle', model: '', downloaded_bytes: 0, total_bytes: 0, error: '' },
  } as never)
  vi.spyOn(api, 'awsConsent').mockResolvedValue({ consented: true } as never)
  vi.spyOn(api, 'sttVocabularies').mockResolvedValue({ vocabularies: [] } as never)
  renderWithProviders(<SttSettings />)
}

const STT_PICKER = /^Provider/

describe('STT provider picker', () => {
  it('falls back to today\'s options, in order, when the gateway serves no list', async () => {
    seedStt({})
    await screen.findByRole('combobox', { name: STT_PICKER }, { timeout: 5_000 })
    expect(await optionNames(STT_PICKER)).toEqual(['Local (runs on this machine)', 'Transcribe (AWS)'])
    expect(screen.queryByTestId('stt-provider-notice')).toBeNull()
  })

  it('lists a registered provider after the built-ins', async () => {
    seedStt({ providers: [builtin('local'), builtin('transcribe'), builtin('off'), ACME_READY] })
    await screen.findByRole('combobox', { name: STT_PICKER }, { timeout: 5_000 })
    const names = await optionNames(STT_PICKER)
    expect(names.at(-1)).toBe('Acme Speech')
    expect(names).toHaveLength(4)
  })

  it('keeps an unavailable provider selected, with its reason and a sign-in hint', async () => {
    seedStt({ provider: 'acme', providers: [builtin('local'), builtin('transcribe'), ACME_SIGNED_OUT] })
    const notice = await screen.findByTestId('stt-provider-notice', undefined, { timeout: 5_000 })
    expect(notice.textContent).toContain('Not signed in to Acme.')
    expect(screen.getByTestId('stt-provider-notice-login').textContent).toBe('Sign in with your Acme account to use it.')
  })

  it('says the reason once, under an "unavailable" badge, for the real backend code', async () => {
    // What the STT status endpoint serves for a registered provider whose check() said no.
    seedStt(
      { provider: 'acme', available: false, providers: [builtin('local'), builtin('transcribe'), ACME_SIGNED_OUT] },
      { available: false, code: 'stt_provider_unavailable', detail: 'Not signed in to Acme.' },
    )
    const notice = await screen.findByTestId('stt-provider-notice', undefined, { timeout: 5_000 })
    expect(notice.getAttribute('role')).toBe('status')
    expect(await screen.findByText('unavailable')).toBeTruthy()
    expect(screen.queryByText('not installed')).toBeNull()
    expect(screen.getAllByText('Not signed in to Acme.')).toHaveLength(1)
  })

  it('shows a failed check as an error, with the hand-off while no draft is open', async () => {
    seedStt({ provider: 'acme', providers: [builtin('local'), builtin('transcribe'), ACME_CHECK_FAILED] })
    const notice = await screen.findByTestId('stt-provider-notice', undefined, { timeout: 5_000 })
    expect(notice.getAttribute('role')).toBe('alert')
    expect(notice.textContent).toContain('the provider did not answer in time')
    expect(within(notice).getByRole('button', { name: /agent/i })).toBeTruthy()
  })
})
