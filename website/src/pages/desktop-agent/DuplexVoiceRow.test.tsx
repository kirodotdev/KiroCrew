/** Settings > Computer Use: Live conversation, one switch, only when this edition has such a provider. */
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
const NOVA = { ...ACME, name: 'amazon-nova-sonic', label: 'Amazon Nova Sonic', description: 'the gateway’s English' }
const theSwitch = () => screen.findByRole('switch', { name: 'Live conversation' })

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

it('puts no switch on an old choice when reading it again failed', async () => {
  read.mockResolvedValueOnce({ chosen: 'acme', providers: [ACME] }).mockRejectedValueOnce(new Error('500'))
  const { queryClient } = renderWithProviders(<DuplexVoiceRow />)
  expect(await theSwitch()).toBeChecked()
  await queryClient.invalidateQueries({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY })
  expect(await screen.findByTestId('desktop-agent-live-voice-unread')).toHaveAttribute('role', 'alert')
  expect(screen.queryByRole('switch')).toBeNull()
  await userEvent.click(screen.getByTestId('desktop-agent-live-voice-retry'))
  expect(await theSwitch()).not.toBeChecked()
})

it('is one switch with one line under it, and one press each turns it on and off', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  const on = await theSwitch()
  expect(screen.getByTestId('desktop-agent-live-voice').textContent).toBe(`Live conversation${ACME.description}`)
  await userEvent.click(on)
  await waitFor(async () => expect(await theSwitch()).toBeChecked())
  expect(save).toHaveBeenLastCalledWith('acme')
  // On, one more: who it hears.
  expect(screen.getByTestId('desktop-agent-live-voice-hears')).toHaveTextContent('In a conversation it hears everyone near the microphone.')
  expect(await theSwitch()).toHaveAccessibleDescription(/everyone near the microphone/)
  await userEvent.click(await theSwitch())
  await waitFor(async () => expect(await theSwitch()).not.toBeChecked())
  expect(save).toHaveBeenLastCalledWith('')
})

it('says what Amazon Nova Sonic uses and costs, with no link of its own', async () => {
  has({ chosen: '', providers: [{ ...NOVA, learn_more_url: 'https://aws.example/data' }] })
  vi.spyOn(api, 'awsConsent').mockResolvedValue({ granted: false, profile: 'p', region: 'us-east-1', account: '1' } as never)
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText('What it hears and reads goes to your Amazon Web Services (AWS) account, about 1 to 2 cents a minute.')).toBeVisible()
  expect(screen.queryByText(NOVA.description)).toBeNull()
  // The guide's link stands once, at the foot of the page.
  expect(screen.queryByRole('link')).toBeNull()
})

it('takes a double click for one press, so the second never turns it on again', async () => {
  has({ chosen: 'acme', providers: [ACME] })
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.dblClick(await theSwitch())
  await waitFor(async () => expect(await theSwitch()).not.toBeChecked())
  expect(save.mock.calls).toEqual([['']])
})

it('takes a key on the switch after a double click on the link beside it', async () => {
  has({ chosen: '', providers: [{ ...ACME, learn_more_url: 'https://acme.example/voice' }] })
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.dblClick(await screen.findByRole('link'))
  ;(await theSwitch()).focus()
  await userEvent.keyboard(' ')
  await waitFor(() => expect(save.mock.calls).toEqual([['acme']]))
})

it('picks one of several providers in a menu under the switch, and the line is that one’s', async () => {
  has({ chosen: 'acme', providers: [ACME, BETA] })
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText(ACME.description)).toBeVisible()
  await userEvent.click(screen.getByRole('combobox', { name: 'Service' }))
  await userEvent.click(await screen.findByRole('option', { name: 'Beta Talk' }))
  await waitFor(() => expect(save.mock.calls).toEqual([['beta']]))
  // Its own sentence, as text and never as a link or markup.
  const beta = await screen.findByText(BETA.description)
  expect(beta.children).toHaveLength(0)
  expect(screen.queryByRole('link')).toBeNull()
  expect(screen.getAllByRole('switch')).toHaveLength(1)
})

it.each([['for one provider', { chosen: 'acme', providers: [ACME] }], ['while it is off', { chosen: '', providers: [ACME, BETA] }]])('has no menu %s', async (_case, record) => {
  has(record)
  renderWithProviders(<DuplexVoiceRow />)
  await theSwitch()
  expect(screen.queryByRole('combobox')).toBeNull()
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

it('turns off while turning it on still waits', async () => {
  save.mockImplementationOnce(() => new Promise(() => {}))
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await theSwitch())
  await waitFor(async () => expect(await theSwitch()).toBeChecked())
  await userEvent.click(await theSwitch())
  expect(save.mock.calls).toEqual([['acme'], ['']])
  await waitFor(async () => expect(await theSwitch()).not.toBeChecked())
})

it('turns off while a pick of another provider still waits', async () => {
  has({ chosen: 'acme', providers: [ACME, BETA] })
  renderWithProviders(<DuplexVoiceRow />)
  save.mockImplementationOnce(() => new Promise(() => {}))
  await userEvent.click(await screen.findByRole('combobox', { name: 'Service' }))
  await userEvent.click(await screen.findByRole('option', { name: 'Beta Talk' }))
  // The one in use hears until the other one is saved, so the row is still about it.
  await waitFor(() => expect(save.mock.calls).toEqual([['beta']]))
  expect(screen.getByText(ACME.description)).toBeVisible()
  expect(screen.queryByText(BETA.description)).toBeNull()
  await userEvent.click(await theSwitch())
  expect(save.mock.calls).toEqual([['beta'], ['']])
  await waitFor(async () => expect(await theSwitch()).not.toBeChecked())
})

it('says that a picked provider this edition lacks returns by itself, and the switch takes it and the row away', async () => {
  has({ chosen: '', missing: 'Gone Live', providers: [] })
  renderWithProviders(<DuplexVoiceRow />)
  expect(await theSwitch()).toBeChecked()
  expect(screen.getByText('Turns back on if Gone Live returns.')).toBeVisible()
  await userEvent.click(await theSwitch())
  await waitFor(() => expect(screen.queryByTestId('desktop-agent-live-voice')).toBeNull())
  expect(save.mock.calls).toEqual([['']])
})

it('says so when a press could not be saved, and still shows what is recorded', async () => {
  has({ chosen: 'acme', providers: [ACME] })
  save.mockRejectedValue(new Error('500'))
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await theSwitch())
  expect(await screen.findByTestId('desktop-agent-live-voice-error')).toHaveTextContent(i18nT('desktopAgent.card.save_failed'))
  expect(await theSwitch()).toBeChecked()
})

it('shows what the record says after a press, not the answer to it: another window may have pressed since', async () => {
  save.mockImplementation(async () => { has({ chosen: 'acme', providers: [ACME] }); return { chosen: '' } })
  has({ chosen: 'acme', providers: [ACME] })
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await theSwitch())
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  expect(await theSwitch()).toBeChecked()
})
