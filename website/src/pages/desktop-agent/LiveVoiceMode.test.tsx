/** Settings: what the picked voice does: three short names under the switch, each with the line that tells it from the others. */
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
let choice: { chosen: string; converse: boolean; acts: boolean; providers: unknown }
const save = vi.fn()

beforeEach(() => {
  choice = { chosen: NOVA.name, converse: false, acts: false, providers: [NOVA] }
  save.mockReset()
  vi.spyOn(api, 'getDuplexVoiceChoice').mockImplementation(async () => choice)
  vi.spyOn(api, 'setDuplexVoiceChoice').mockImplementation(async (name, converse = false, _over, acts = false) => {
    save(name, converse, acts)
    choice = { ...choice, chosen: name, converse, acts }
    return { chosen: name }
  })
  vi.spyOn(api, 'awsConsent').mockResolvedValue({ granted: true, profile: 'p', region: 'us-east-1', account: '1', identityResolved: true } as never)
})
afterEach(() => { vi.restoreAllMocks() })

const ANYONE = 'Anyone near the microphone can approve steps, like changing a file.'
const LINES = {
  'Talk and use my apps': 'Clicks and types in your apps. You press Send, Pay and Delete.',
  'Talk and hand out work': 'Starts agents on your tasks and tells you the results.',
  'Dictate to the agent': 'Writes down what you say and sends it to the agent.',
}
/** What the row says, whichever choice is picked. */
function says() {
  for (const [name, line] of Object.entries(LINES)) expect(screen.getByRole('radio', { name })).toHaveAccessibleDescription(line)
  expect(screen.getAllByTestId('live-voice-line').map(one => one.textContent)).toEqual(Object.values(LINES))
  expect(screen.getAllByText(ANYONE)).toHaveLength(1)
}

it('says under each name what tells it from the others, and once for all who can approve a step', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByRole('radio', { name: 'Dictate to the agent' }, CHAIN)).toBeChecked()
  expect(screen.getAllByRole('radio')[0]).toBe(screen.getByRole('radio', { name: 'Talk and use my apps' }))
  says()
  expect(save).not.toHaveBeenCalled()
  // The account in one word: its number shows only while something is to be confirmed or repaired.
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toHaveTextContent('AWS accountReady')
  expect(screen.queryByTestId('aws-consent-account')).toBeNull()
  for (const name of ['Talk and hand out work', 'Talk and use my apps', 'Dictate to the agent']) {
    await userEvent.click(screen.getByRole('radio', { name }))
    await waitFor(() => expect(screen.getByRole('radio', { name })).toBeChecked(), CHAIN)
    says()
  }
  expect(save.mock.calls).toEqual([[NOVA.name, true, false], [NOVA.name, true, true], [NOVA.name, false, false]])
})

it.each([[NOVA, false], [{ ...NOVA, name: 'acme', label: 'Acme Live' }, true]])('says where the text goes for a provider that is not the person’s AWS account', async (provider, named) => {
  choice = { ...choice, chosen: provider.name, providers: [provider] }
  renderWithProviders(<DuplexVoiceRow />)
  await screen.findByRole('radio', { name: 'Talk and use my apps' }, CHAIN)
  const said = screen.getByTestId('desktop-agent-live-voice-hears').textContent
  expect(said).toBe(named ? `${ANYONE} What it hears and reads goes to Acme Live.` : ANYONE)
})

it.each([['is not in use', { chosen: '' }], ['cannot talk by itself', { providers: [{ ...NOVA, converses: false }] }]])('has no such choice for a provider that %s', async (_why, extra) => {
  choice = { ...choice, ...extra }
  renderWithProviders(<DuplexVoiceRow />)
  await screen.findByTestId('desktop-agent-live-voice')
  await waitFor(() => expect(api.awsConsent).toHaveBeenCalled())
  expect(screen.queryByRole('radio')).toBeNull()
})

it('keeps each name of the choice to five words, and each line to a dozen', () => {
  const { works, talks, reads, works_line, talks_line, reads_line, talks_anyone } = en.desktopAgent.talk
  for (const text of [works, talks, reads]) expect(text.split(/\s+/).length).toBeLessThanOrEqual(5)
  for (const text of [works_line, talks_line, reads_line, talks_anyone]) expect(text.split(/\s+/).length).toBeLessThanOrEqual(12)
})
