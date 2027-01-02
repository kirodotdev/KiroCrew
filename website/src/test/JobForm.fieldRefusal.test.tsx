/** The gateway refuses a field with a `code`; the form says which field in the
 *  dashboard's language, with the gateway's text under it. */

import { cleanup, fireEvent, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import i18next from 'i18next'

import '../i18n/all'
import { renderWithProviders } from './helpers'
import JobForm from '../components/JobForm'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import type { CronJob } from '../types'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    models: vi.fn().mockResolvedValue([]),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))

const refusal = (code: string, error: string) => new ApiError(400, error, JSON.stringify({ error, code }))
const JOB = { id: 'j1', name: 'a', message: 'm', schedule: '', enabled: true, every_secs: 3600 } as CronJob

const save = async (job?: CronJob) => {
  const onSubmitError = vi.fn()
  renderWithProviders(
    <JobForm layout="vertical" agents={[]} defaultAgent="" onSaved={() => {}} onSubmitError={onSubmitError} job={job} prefill={{ name: 'a', message: 'm', schedMode: 'weekly', weekDays: [1] } as never} />,
  )
  // An edit that moves nothing sends no request, so one field is changed first.
  if (job) fireEvent.change(document.getElementById('jobform-time-limit')!, { target: { value: '45' } })
  await userEvent.click(screen.getByRole('button', { name: job ? 'Speichern' : 'Erstellen' }))
  return onSubmitError
}

describe('JobForm field refusals', () => {
  beforeEach(async () => {
    vi.mocked(api.createCron).mockReset()
    vi.mocked(api.updateCron).mockReset()
    await i18next.changeLanguage('de')
  })
  // Unmounted first: a language change re-renders a form still on screen.
  afterEach(async () => { cleanup(); await i18next.changeLanguage('en') })

  it('names the refused field in German on create', async () => {
    vi.mocked(api.createCron).mockRejectedValue(refusal('invalid_schedule', 'schedule: must be a string'))
    const onSubmitError = await save()
    const text = 'Der Wert für „Zeitplan“ ist zu lang oder ungültig.'
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByText('schedule: must be a string')).toHaveClass('text-muted')
    expect(onSubmitError).toHaveBeenCalledWith(text, true, 'a', undefined)
  })

  it('names the refused field in German on update', async () => {
    vi.mocked(api.updateCron).mockRejectedValue(refusal('invalid_name', 'name: exceeds max length 500'))
    const onSubmitError = await save(JOB)
    const text = 'Der Wert für „Name“ ist zu lang oder ungültig.'
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByText('name: exceeds max length 500')).toHaveClass('text-muted')
    expect(onSubmitError).toHaveBeenCalledWith(text, true, 'a', undefined)
  })

  it('shows the gateway text under the general failure for an unknown code on update', async () => {
    vi.mocked(api.updateCron).mockRejectedValue(refusal('cron_store_busy', 'try again shortly'))
    await save(JOB)
    expect(await screen.findByText('Speichern fehlgeschlagen')).toBeInTheDocument()
    expect(screen.getByText('try again shortly')).toHaveClass('text-muted')
  })

  const named = (label: string) => `Der Wert für „${label}“ ist zu lang oder ungültig.`
  it.each([
    ['invalid_message', named('Nachricht')],
    ['invalid_cron_expression', named('Cron-Ausdruck')],
    ['at_in_past', 'Die Ausführungszeit liegt in der Vergangenheit. Wähle ein späteres Datum und eine spätere Uhrzeit.'],
    ['at_out_of_range', 'Die Ausführungszeit liegt zu weit von heute entfernt. Wähle ein näheres Datum.'],
    ['invalid_channel', named('Kanal-ID')],
    ['invalid_timezone', named('Zeitzone')],
    ['invalid_agent', named('Agent')],
    ['invalid_model', named('Modell')],
  ])('words %s as: %s', async (code, text) => {
    vi.mocked(api.createCron).mockRejectedValue(refusal(code, 'refused'))
    await save()
    expect(await screen.findByText(text)).toBeInTheDocument()
  })

  it.each([
    ['cron_store_busy', 'try again shortly'],
    ['invalid_at_time', "02:30 on 2030-03-31 does not exist in Europe/Berlin (the zone's clocks skip it); pick a time the zone has"],
  ])('keeps the gateway text for %s', async (code, text) => {
    vi.mocked(api.createCron).mockRejectedValue(refusal(code, text))
    await save()
    expect(await screen.findByText(text)).toBeInTheDocument()
  })
})
