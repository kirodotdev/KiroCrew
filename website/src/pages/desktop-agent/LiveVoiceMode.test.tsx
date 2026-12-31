/** Settings: what the picked voice does, two short names under the switch. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from '../../test/helpers'
import { api } from '../../api/client'
import en from '../../i18n/locales/en.json'
import DuplexVoiceRow from './DuplexVoiceRow'

/** The row reads the providers, then the AWS confirmation, and a press is saved before the
 *  providers are read again: two answers in a row. */
const CHAIN = { timeout: 10_000 }
const NOVA = { name: 'amazon-nova-sonic', label: 'Amazon Nova Sonic', available: true, converses: true }
let choice: { chosen: string; converse: boolean; providers: unknown }
const save = vi.fn()

beforeEach(() => {
  choice = { chosen: NOVA.name, converse: false, providers: [NOVA] }
  save.mockReset()
  vi.spyOn(api, 'getDuplexVoiceChoice').mockImplementation(async () => choice)
  vi.spyOn(api, 'setDuplexVoiceChoice').mockImplementation(async (name, converse = false) => {
    save(name, converse)
    choice = { ...choice, chosen: name, converse }
    return { chosen: name }
  })
  vi.spyOn(api, 'awsConsent').mockResolvedValue({ granted: true, profile: 'p', region: 'us-east-1', account: '1', identityResolved: true } as never)
})
afterEach(() => { vi.restoreAllMocks() })

const ANYONE = 'Anyone near the microphone can allow ordinary steps.'

it('dictates to the agent until the other name is picked, which then says what more it sends and how long it listens', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  const reads = await screen.findByRole('radio', { name: 'Dictate to the agent' }, CHAIN)
  const talks = screen.getByRole('radio', { name: 'Talk and hand out work' })
  expect(reads).toBeChecked()
  // Said before it is picked: a spoken yes can be anybody's.
  expect(screen.getByText(ANYONE)).toBeVisible()
  expect(talks).toHaveAccessibleDescription(ANYONE)
  expect(save).not.toHaveBeenCalled()
  // The account in one word: its number shows only while something is to be confirmed or repaired.
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toHaveTextContent('AWS accountReady')
  expect(screen.queryByTestId('aws-consent-account')).toBeNull()
  await userEvent.click(talks)
  await waitFor(() => expect(screen.getByRole('radio', { name: 'Talk and hand out work' })).toBeChecked(), CHAIN)
  expect(screen.getByRole('radio', { name: 'Talk and hand out work' })).toHaveAccessibleDescription(`${ANYONE} Chat names and the ends of replies go to your AWS account. While a task works it keeps listening, for an hour at most.`)
  expect(screen.getByRole('radio', { name: 'Dictate to the agent' })).not.toHaveAccessibleDescription()
  await userEvent.click(screen.getByRole('radio', { name: 'Dictate to the agent' }))
  await waitFor(() => expect(save.mock.calls).toEqual([[NOVA.name, true], [NOVA.name, false]]), CHAIN)
  await waitFor(() => expect(screen.queryByTestId('live-voice-line')).toBeNull(), CHAIN)
  expect(screen.getByText(ANYONE)).toBeVisible()
})

it('names another provider, which is not the person’s AWS account', async () => {
  choice = { chosen: 'acme', converse: true, providers: [{ ...NOVA, name: 'acme', label: 'Acme Live' }] }
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByRole('radio', { name: 'Talk and hand out work' })).toHaveAccessibleDescription(`${ANYONE} Chat names and the ends of replies go to Acme Live. While a task works it keeps listening, for an hour at most.`)
})

it.each([['is not in use', { chosen: '' }], ['cannot talk by itself', { providers: [{ ...NOVA, converses: false }] }]])('has no such choice for a provider that %s', async (_why, extra) => {
  choice = { ...choice, ...extra }
  renderWithProviders(<DuplexVoiceRow />)
  await screen.findByTestId('desktop-agent-live-voice')
  await waitFor(() => expect(api.awsConsent).toHaveBeenCalled())
  expect(screen.queryByRole('radio')).toBeNull()
})

it('keeps each name of the choice to five words, and who can answer to ten', () => {
  expect(en.desktopAgent.talk.talks_anyone.split(/\s+/).length).toBeLessThanOrEqual(10)
  for (const text of [en.desktopAgent.talk.talks, en.desktopAgent.talk.reads]) expect(text.split(/\s+/).length).toBeLessThanOrEqual(5)
})
