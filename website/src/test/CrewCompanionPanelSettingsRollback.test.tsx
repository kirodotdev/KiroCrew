/**
 * The panel's settings controls change on the click, before the desktop app has
 * answered. When `updateConfig` reports the write was NOT saved (a refusal, or the
 * gateway unreachable, both of which the bridge returns as `false`), the control
 * must go back to what is actually stored rather than keep claiming the new value.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, act } from '@testing-library/react'
import { BREAK_PRESETS, BREAK_DEFAULT_MINS } from '../apps/crew-companion/constants'
import { i18nT } from '../i18n/t'

const mocks = vi.hoisted(() => ({
  api: {
    remindersList: vi.fn(),
    remindersRemove: vi.fn(),
    getCrewCompanionConfig: vi.fn(),
    updateConfig: vi.fn(),
    onConfigUpdated: vi.fn(),
  },
}))

vi.mock('../apps/crew-companion/petBridge', () => ({
  petBridge: mocks.api,
  galleryApi: mocks.api,
}))

const api = mocks.api

const { SettingsView } = await import('../apps/crew-companion/PanelViews')

// The stored interval and two other presets, taken from the presets themselves.
// STORED is not the view's default, so seeing it proves the first read landed.
const [STORED, OTHER, THIRD] = [
  ...BREAK_PRESETS.filter((m) => m !== BREAK_DEFAULT_MINS),
  BREAK_DEFAULT_MINS,
]
// A custom interval that is not one of the presets.
const CUSTOM = Math.max(...BREAK_PRESETS) + 1

const switches = () => screen.getAllByRole('switch') as HTMLInputElement[]
const preset = (mins: number) => screen.getByRole('radio', { name: String(mins) })
const customField = () => screen.getByRole('spinbutton') as HTMLInputElement
// Each refused save names its own setting.
const SAVE_FAILED = {
  breaks: i18nT('apps.crewCompanion.view.saveFailedBreaks'),
  interval: i18nT('apps.crewCompanion.view.saveFailedInterval'),
  session: i18nT('apps.crewCompanion.view.saveFailedSession'),
}
const LOAD_FAILED = i18nT('apps.crewCompanion.view.loadFailed')
const failNotice = () => screen.queryByText(
  (text) => Object.values(SAVE_FAILED).includes(text),
)

/** Hold every save open; answer them later, in any order. */
function holdSaves() {
  const answers: Array<(saved: boolean) => void> = []
  api.updateConfig.mockImplementation(() => new Promise<boolean>((r) => answers.push(r)))
  return answers
}

/**
 * Answer save `i` and wait until the view has handled that answer: awaiting the
 * same promise queues behind the view's own `.then` on it.
 */
async function answer(answers: Array<(saved: boolean) => void>, i: number, saved: boolean) {
  await act(async () => {
    answers[i](saved)
    await api.updateConfig.mock.results[i].value
  })
}

/** Render and wait until the stored config has been read into the view. */
async function renderLoaded() {
  render(<SettingsView />)
  await waitFor(() => expect(preset(STORED)).toHaveAttribute('aria-checked', 'true'))
}

beforeEach(() => {
  // Reset, not clear: a test's own answer (a failed read, a held save) must not
  // carry into the next one.
  vi.resetAllMocks()
  api.getCrewCompanionConfig.mockResolvedValue({
    breakNudgesEnabled: true,
    sessionNotificationsEnabled: true,
    breakReminderMins: STORED,
  })
  api.updateConfig.mockResolvedValue(false)
  api.onConfigUpdated.mockImplementation(() => () => {})
})

afterEach(() => {
  cleanup()
})

describe('SettingsView puts a control back when the save is not taken', () => {
  it('break nudges switch returns to on', async () => {
    await renderLoaded()

    fireEvent.click(switches()[0])

    expect(api.updateConfig).toHaveBeenCalledWith({ breakNudgesEnabled: false })
    await waitFor(() => expect(switches()[0].checked).toBe(true))
    expect(screen.getByText(SAVE_FAILED.breaks)).toBeInTheDocument()
  })

  it('task alerts switch returns to on', async () => {
    await renderLoaded()

    fireEvent.click(switches()[1])

    expect(api.updateConfig).toHaveBeenCalledWith({ sessionNotificationsEnabled: false })
    await waitFor(() => expect(switches()[1].checked).toBe(true))
    expect(screen.getByText(SAVE_FAILED.session)).toBeInTheDocument()
  })

  it('interval preset returns to the stored one', async () => {
    await renderLoaded()

    fireEvent.click(preset(OTHER))

    expect(api.updateConfig).toHaveBeenCalledWith({ breakReminderMins: OTHER })
    await waitFor(() => expect(preset(STORED)).toHaveAttribute('aria-checked', 'true'))
    expect(screen.getByText(SAVE_FAILED.interval)).toBeInTheDocument()
    expect(preset(OTHER)).toHaveAttribute('aria-checked', 'false')
  })

  it('custom interval returns to the stored one', async () => {
    await renderLoaded()

    fireEvent.focus(customField())
    fireEvent.change(customField(), { target: { value: String(CUSTOM) } })
    fireEvent.blur(customField())

    expect(api.updateConfig).toHaveBeenCalledWith({ breakReminderMins: CUSTOM })
    await waitFor(() => expect(preset(STORED)).toHaveAttribute('aria-checked', 'true'))
    expect(customField().value).toBe('')
  })

  it('two refused picks in a row still end on the stored interval', async () => {
    // Both saves are held open, then refused in click order: the second click's
    // "before" value is the first click's unsaved pick, not what is stored.
    const answers = holdSaves()
    await renderLoaded()

    fireEvent.click(preset(OTHER))
    fireEvent.click(preset(THIRD))
    expect(answers).toHaveLength(2)
    await answer(answers, 0, false)
    await answer(answers, 1, false)

    await waitFor(() => expect(preset(STORED)).toHaveAttribute('aria-checked', 'true'))
    expect(preset(OTHER)).toHaveAttribute('aria-checked', 'false')
    expect(preset(THIRD)).toHaveAttribute('aria-checked', 'false')
  })

  it('an older refusal while the newer pick is still pending leaves the newer pick', async () => {
    const answers = holdSaves()
    await renderLoaded()

    fireEvent.click(preset(OTHER))
    fireEvent.click(preset(THIRD))
    await answer(answers, 0, false)
    expect(preset(THIRD)).toHaveAttribute('aria-checked', 'true')
    expect(failNotice()).not.toBeInTheDocument()

    await answer(answers, 1, false)
    await waitFor(() => expect(preset(STORED)).toHaveAttribute('aria-checked', 'true'))
    expect(failNotice()).toBeInTheDocument()
  })

  it('an older refusal answering after a newer taken pick keeps the newer pick', async () => {
    const answers = holdSaves()
    await renderLoaded()

    fireEvent.click(preset(OTHER))
    fireEvent.click(preset(THIRD))
    await answer(answers, 1, true)
    expect(preset(THIRD)).toHaveAttribute('aria-checked', 'true')
    await answer(answers, 0, false)

    expect(preset(THIRD)).toHaveAttribute('aria-checked', 'true')
    expect(failNotice()).not.toBeInTheDocument()
  })

  it('a refused pick keeps a custom value being typed', async () => {
    const answers = holdSaves()
    await renderLoaded()

    fireEvent.click(preset(OTHER))
    fireEvent.focus(customField())
    fireEvent.change(customField(), { target: { value: String(CUSTOM) } })
    await answer(answers, 0, false)

    await waitFor(() => expect(preset(STORED)).toHaveAttribute('aria-checked', 'true'))
    expect(customField().value).toBe(String(CUSTOM))
  })

  it('the next save clears the not-saved notice', async () => {
    await renderLoaded()
    fireEvent.click(switches()[1])
    await waitFor(() => expect(failNotice()).toBeInTheDocument())

    api.updateConfig.mockResolvedValue(true)
    fireEvent.click(switches()[0])

    expect(failNotice()).not.toBeInTheDocument()
  })

  it('keeps the new value when the save is taken', async () => {
    api.updateConfig.mockResolvedValue(true)
    await renderLoaded()

    fireEvent.click(switches()[1])
    fireEvent.click(preset(OTHER))

    expect(api.updateConfig).toHaveBeenCalledTimes(2)
    await act(async () => {
      await Promise.all(api.updateConfig.mock.results.map((r) => r.value))
    })
    expect(switches()[1].checked).toBe(false)
    expect(preset(OTHER)).toHaveAttribute('aria-checked', 'true')
    expect(failNotice()).not.toBeInTheDocument()
  })

  it('says the view did not load when the first read answers nothing', async () => {
    api.getCrewCompanionConfig.mockResolvedValue(null)
    render(<SettingsView />)

    expect(await screen.findByText(LOAD_FAILED)).toBeInTheDocument()
  })

  it('says the view did not load when the first read is rejected', async () => {
    api.getCrewCompanionConfig.mockRejectedValue(new Error('offline'))
    render(<SettingsView />)

    expect(await screen.findByText(LOAD_FAILED)).toBeInTheDocument()
  })

  it('a failed re-read keeps a custom value being typed and the next good read clears the notice', async () => {
    let notify: () => void = () => {}
    api.onConfigUpdated.mockImplementation((cb: () => void) => { notify = cb; return () => {} })
    await renderLoaded()

    fireEvent.focus(customField())
    fireEvent.change(customField(), { target: { value: String(CUSTOM) } })
    api.getCrewCompanionConfig.mockResolvedValueOnce(null)
    act(() => notify())

    expect(await screen.findByText(LOAD_FAILED)).toBeInTheDocument()
    expect(customField().value).toBe(String(CUSTOM))

    act(() => notify())
    await waitFor(() => expect(screen.queryByText(LOAD_FAILED)).not.toBeInTheDocument())
  })

  it('a config:updated broadcast still updates the view', async () => {
    let notify: () => void = () => {}
    api.onConfigUpdated.mockImplementation((cb: () => void) => { notify = cb; return () => {} })
    await renderLoaded()

    api.getCrewCompanionConfig.mockResolvedValue({
      breakNudgesEnabled: true,
      sessionNotificationsEnabled: false,
      breakReminderMins: OTHER,
    })
    notify()

    await waitFor(() => expect(preset(OTHER)).toHaveAttribute('aria-checked', 'true'))
    expect(switches()[1].checked).toBe(false)
  })
})
