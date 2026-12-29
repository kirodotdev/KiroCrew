/** Settings > Computer Use: who hears and speaks live, only when this edition has such a provider. */
import { beforeEach, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { DUPLEX_VOICE_CHOICE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { renderWithProviders } from '../../test/helpers'
import { i18nT } from '../../i18n/t'
import DuplexVoiceRow from './DuplexVoiceRow'

const ACME = { name: 'acme', label: 'Acme Live', description: "Acme's cloud service. Sound is not kept after the conversation.", builtin: false, available: true, reason: null, action: null, error: false }
const BETA = { ...ACME, name: 'beta', label: 'Beta Talk', description: '<b>Beta</b> keeps it: [read](https://beta.example/a)' }
const HEARS = i18nT('desktopAgent.card.live_voice_hears', { stop: 'Stop listening', speak: 'Speak replies' })
const press = async (name: string) => userEvent.click(await screen.findByRole('button', { name }))

let read: ReturnType<typeof vi.spyOn>
let save: ReturnType<typeof vi.spyOn>
let has: (record: { chosen: string; missing?: string; providers: unknown[] }) => void

beforeEach(() => {
  vi.restoreAllMocks()
  // The record: a press writes it, and only a read shows it.
  let record: { chosen: string; providers: unknown[] } = { chosen: '', providers: [ACME] }
  read = vi.spyOn(api, 'getDuplexVoiceChoice').mockImplementation(async () => record)
  has = next => { record = next }
  save = vi.spyOn(api, 'setDuplexVoiceChoice').mockImplementation(async provider => {
    record = { chosen: provider, providers: record.providers }
    return { chosen: provider }
  })
})

it.each([
  ['with no provider registered', () => read.mockResolvedValue({ chosen: '', providers: [] })],
  ['when the gateway has no such route', () => read.mockRejectedValue(new ApiError(404, 'not found'))],
])('draws nothing %s', async (_case, answer) => {
  answer()
  const { container } = renderWithProviders(<DuplexVoiceRow />)
  await waitFor(() => expect(read).toHaveBeenCalled())
  await waitFor(() => expect(container.querySelector('[data-testid="desktop-agent-live-voice"]')).toBeNull())
})

it('says that the choices could not be read, and reads them again', async () => {
  read.mockRejectedValueOnce(new Error('500'))
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByTestId('desktop-agent-live-voice-unread')).toHaveAttribute('role', 'alert')
  await userEvent.click(screen.getByTestId('desktop-agent-live-voice-retry'))
  expect(await screen.findByTestId('desktop-agent-live-voice')).toBeVisible()
})

it('puts no button on an old choice when reading it again failed', async () => {
  read.mockResolvedValueOnce({ chosen: 'acme', providers: [ACME] }).mockRejectedValueOnce(new Error('500'))
  const { queryClient } = renderWithProviders(<DuplexVoiceRow />)
  await screen.findByRole('button', { name: 'Turn off Acme Live' })
  await queryClient.invalidateQueries({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY })
  expect(await screen.findByTestId('desktop-agent-live-voice-unread')).toHaveAttribute('role', 'alert')
  expect(screen.getAllByRole('button')).toEqual([screen.getByTestId('desktop-agent-live-voice-retry')])
  await userEvent.click(screen.getByTestId('desktop-agent-live-voice-retry'))
  expect(await screen.findByRole('button', { name: 'Use Acme Live' })).toBeVisible()
})

it('one press uses the provider, beside what it hears, and one press turns it off', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  expect((await screen.findByTestId('desktop-agent-live-voice-acme')).textContent).toBe(`Acme Live${HEARS}${ACME.description}Use Acme Live`)
  await press('Use Acme Live')
  // The button is the state: it keeps its place, so the keyboard is still on it.
  expect(await screen.findByRole('button', { name: 'Turn off Acme Live' })).toHaveFocus()
  expect(screen.getByTestId('desktop-agent-live-voice-acme').textContent).toBe(`Acme Live is on${HEARS}${ACME.description}Turn off`)
  expect(save).toHaveBeenLastCalledWith('acme')
  expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
  await press('Turn off Acme Live')
  expect(await screen.findByRole('button', { name: 'Use Acme Live' })).toBeVisible()
  expect(save).toHaveBeenLastCalledWith('')
})

it('takes a double click for one press, so the second never turns it on again', async () => {
  has({ chosen: 'acme', providers: [ACME] })
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.dblClick(await screen.findByRole('button', { name: 'Turn off Acme Live' }))
  expect(await screen.findByRole('button', { name: 'Use Acme Live' })).toBeVisible()
  expect(save.mock.calls).toEqual([['']])
})

it('gives each of several providers its line and button, and Use of another one switches', async () => {
  has({ chosen: 'acme', providers: [ACME, BETA] })
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText('Beta Talk')).toBeVisible()
  expect(screen.getByText('Acme Live is on')).toBeVisible()
  expect(screen.getAllByRole('button', { name: /^Turn off/ })).toHaveLength(1)
  await press('Use Beta Talk')
  expect(await screen.findByRole('button', { name: 'Use Acme Live' })).toBeVisible()
  expect(save.mock.calls).toEqual([['beta']])
  expect(screen.getByTestId('desktop-agent-live-voice-beta')).toHaveTextContent('Beta Talk is on')
  expect(screen.getAllByRole('button', { name: /^Turn off/ })).toHaveLength(1)
})

it('links to the page of a provider that has one, outside the app, and to nothing else', async () => {
  has({ chosen: '', providers: [{ ...ACME, learn_more_url: 'HTTPS://acme.example/voice' }, { ...BETA, learn_more_url: 'http://beta.example' }] })
  renderWithProviders(<DuplexVoiceRow />)
  const link = await screen.findByRole('link')
  expect(link).toHaveTextContent('Learn more')
  expect(link).toHaveAccessibleName('Learn more about Acme Live')
  expect(link).toHaveAttribute('href', 'HTTPS://acme.example/voice')
  expect(link).toHaveAttribute('target', '_blank')
  expect(link).toHaveAttribute('rel', 'noopener noreferrer')
})

it('Turn off works while a pick of another provider still waits', async () => {
  has({ chosen: 'acme', providers: [ACME, BETA] })
  renderWithProviders(<DuplexVoiceRow />)
  save.mockImplementationOnce(() => new Promise(() => {}))
  await press('Use Beta Talk')
  await press('Turn off Acme Live')
  expect(save.mock.calls).toEqual([['beta'], ['']])
  expect(await screen.findByRole('button', { name: 'Use Acme Live' })).toBeVisible()
})

it("shows each provider's own sentence under its line, as text and never as a link or markup", async () => {
  has({ chosen: 'acme', providers: [ACME, BETA] })
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText(ACME.description)).toBeVisible()
  const beta = screen.getByText(BETA.description)
  expect(beta.children).toHaveLength(0)
  expect(screen.queryByRole('link')).toBeNull()
})

it('names a picked provider this edition lacks, and Turn off takes it and the row away', async () => {
  has({ chosen: '', missing: 'Gone Live', providers: [] })
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByTestId('desktop-agent-live-voice-missing')).toHaveTextContent('Gone Live Not availableTurns back on if Gone Live returns.')
  expect(screen.queryByRole('button', { name: /^Use / })).toBeNull()
  expect(screen.getByRole('button', { name: 'Turn off Gone Live' })).toHaveTextContent('Turn off Gone Live')
  await press('Turn off Gone Live')
  await waitFor(() => expect(screen.queryByTestId('desktop-agent-live-voice')).toBeNull())
  expect(save.mock.calls).toEqual([['']])
})

it('says so when a press could not be saved, and still shows the provider in use', async () => {
  has({ chosen: 'acme', providers: [ACME] })
  save.mockRejectedValue(new Error('500'))
  renderWithProviders(<DuplexVoiceRow />)
  await press('Turn off Acme Live')
  expect(await screen.findByTestId('desktop-agent-live-voice-error')).toHaveTextContent(i18nT('desktopAgent.card.save_failed'))
  expect(screen.getByRole('button', { name: 'Turn off Acme Live' })).toBeVisible()
})

it('shows what the record says after a press, not the answer to it: another window may have pressed since', async () => {
  save.mockImplementation(async () => { has({ chosen: 'acme', providers: [ACME] }); return { chosen: '' } })
  has({ chosen: 'acme', providers: [ACME] })
  renderWithProviders(<DuplexVoiceRow />)
  await press('Turn off Acme Live')
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  expect(screen.getByRole('button', { name: 'Turn off Acme Live' })).toBeVisible()
})
