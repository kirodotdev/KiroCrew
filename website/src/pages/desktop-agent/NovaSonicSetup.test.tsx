/** Settings > Computer Use: turned on, Amazon Nova Sonic asks once for an AWS profile, a region and the owner's confirmation. */
import { beforeEach, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { focusManager } from '@tanstack/react-query'
import { api, type AwsConsentStatus } from '../../api/client'
import { renderWithProviders } from '../../test/helpers'
import DuplexVoiceRow from './DuplexVoiceRow'

const NOVA = { name: 'amazon-nova-sonic', label: 'Amazon Nova Sonic', description: 'the gateway’s English', builtin: false, available: true, reason: null, action: null, error: false }
const theSwitch = () => screen.findByRole('switch', { name: 'Live conversation' }, CHAIN)
const turn = async () => userEvent.click(await theSwitch())
/** Of the menu under the switch, when there are two providers. */
const choose = async (label: string) => {
  await userEvent.click(await screen.findByRole('combobox', { name: 'Service' }, CHAIN))
  await userEvent.click(await screen.findByRole('option', { name: label }))
}
/** The row reads the providers, then the confirmation, then the gate its own: three answers in a row. */
const CHAIN = { timeout: 10_000 }

let grant: { profile: string; region: string } | null
let entry: typeof NOVA | (Omit<typeof NOVA, 'reason' | 'available'> & { reason: string; available: boolean })
let chosen: string
let talks: boolean
/** The gateway's count of presses, or null for one that does not tell. */
let presses: number | null
let signedIn: boolean
let others: (typeof NOVA)[]
let asked: ReturnType<typeof vi.spyOn>
let confirmed: ReturnType<typeof vi.spyOn>
let picked: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.restoreAllMocks()
  grant = null
  entry = NOVA
  chosen = ''
  talks = false
  presses = null
  signedIn = true
  others = []
  vi.spyOn(api, 'getDuplexVoiceChoice').mockImplementation(async () => ({ chosen, converse: talks, providers: [entry, ...others], ...(presses === null ? {} : { presses }) }))
  picked = vi.spyOn(api, 'setDuplexVoiceChoice').mockImplementation(async (name, converse, over) => {
    if (presses === null) { chosen = name; return { chosen: name } }
    if (name && over !== undefined && over !== presses) return { chosen }
    chosen = name
    talks = converse === true
    return { chosen: name, presses: (presses += 1) }
  })
  asked = vi.spyOn(api, 'awsConsent').mockImplementation(async (service, target) => {
    const { profile, region } = target ?? grant ?? { profile: 'dictation', region: 'us-east-1' }
    const granted = grant?.profile === profile && grant?.region === region
    return {
      service, serviceLabel: 'Amazon Nova Sonic', profile, region, credentialSource: `profile ${profile}`,
      account: signedIn ? '123456789012' : '', arn: 'arn', identityResolved: signedIn, identityDetail: signedIn ? '' : 'the sign-in ran out', signIn: !signedIn, granted, reason: '', revokedOnAccountChange: false,
      grant: grant && { ...grant, account: '123456789012', granted_at: '2026-12-28T00:00:00+00:00' },
    } satisfies AwsConsentStatus
  })
  confirmed = vi.spyOn(api, 'grantAwsConsent').mockImplementation(async (_service, shown) => { grant = { profile: shown.profile, region: shown.region }; return {} as never })
  vi.spyOn(api, 'revokeAwsConsent').mockImplementation(async () => { grant = null; return {} as never })
})

it('starts from the dictation profile once it is turned on, and one press confirms the account and turns it on', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  expect(await theSwitch()).not.toBeChecked()
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
  await turn()
  const profile = await screen.findByLabelText('AWS profile', {}, CHAIN)
  expect(profile).toHaveValue('dictation')
  expect(await theSwitch()).toBeChecked()
  expect(screen.queryByText('the gateway’s English')).toBeNull()
  // Where it is turned on, and only there: where the voice goes.
  expect(screen.getByTestId('nova-sonic-consent')).toHaveTextContent('Your voice and the replies go to Amazon Bedrock in your AWS account.')

  await userEvent.clear(profile)
  await userEvent.type(profile, 'voice')
  // While the field differs from what was looked up, nothing can be confirmed.
  expect(screen.queryByRole('button', { name: 'Confirm and enable' })).toBeNull()
  fireEvent.blur(profile)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(confirmed).toHaveBeenCalledWith('bedrock-voice', { profile: 'voice', region: 'us-east-1', account: '123456789012' }, { profile: 'voice', region: 'us-east-1' })

  // On: one word for the account, and no number, region or consent sentence any more.
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toHaveTextContent('Ready')
  expect(picked.mock.calls).toEqual([[NOVA.name]])
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
  expect(screen.queryByTestId('aws-consent-region')).toBeNull()
  expect(screen.queryByTestId('nova-sonic-consent')).toBeNull()

  await turn()
  expect(await screen.findByRole('button', { name: 'Forget the confirmed AWS account' }, CHAIN)).toBeVisible()
  expect(screen.queryByTestId('nova-sonic-ready')).toBeNull()
  // Turned on again, it asks nothing.
  await turn()
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toBeVisible()
  expect(screen.queryByTestId('nova-sonic-consent')).toBeNull()
  expect(picked.mock.calls).toEqual([[NOVA.name], [''], [NOVA.name]])
})

it('keeps a press that came before AWS answered: a confirmed account turns on with it, once', async () => {
  grant = { profile: 'voice', region: 'us-east-1' }
  const plain = asked.getMockImplementation() as typeof api.awsConsent
  let answer = () => {}
  asked.mockImplementationOnce((service, target) => new Promise(done => { answer = () => { void plain(service as string, target as never).then(done) } }))
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  expect(await theSwitch()).toBeChecked()
  expect(picked).not.toHaveBeenCalled()
  await act(async () => answer())
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toBeVisible()
  expect(await theSwitch()).toBeChecked()
  expect(picked.mock.calls).toEqual([[NOVA.name]])
})

it('lets a press before AWS answered be taken back', async () => {
  grant = { profile: 'voice', region: 'us-east-1' }
  const plain = asked.getMockImplementation() as typeof api.awsConsent
  let answer = () => {}
  asked.mockImplementationOnce((service, target) => new Promise(done => { answer = () => { void plain(service as string, target as never).then(done) } }))
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  await turn()
  await act(async () => answer())
  expect(await screen.findByRole('button', { name: 'Forget the confirmed AWS account' }, CHAIN)).toBeVisible()
  expect(await theSwitch()).not.toBeChecked()
  // The gateway counts it, for a press that waits in another window.
  expect(picked.mock.calls).toEqual([['']])
})

it('leaves it off when it was turned off in another window while both were only setting it up', async () => {
  grant = { profile: 'voice', region: 'us-east-1' }
  presses = 5
  const plain = asked.getMockImplementation() as typeof api.awsConsent
  const answers: (() => void)[] = []
  asked.mockImplementation((service, target) => new Promise(done => { answers.push(() => { void plain(service as string, target as never).then(done) }) }))
  const here = renderWithProviders(<DuplexVoiceRow />)
  await turn()
  // The other window's Turn off, while it is being set up there: all that reaches the gateway.
  await api.setDuplexVoiceChoice('')
  await act(async () => { answers.forEach(answer => answer()) })
  await waitFor(() => expect(picked.mock.calls).toEqual([[''], [NOVA.name, false, 5]]), CHAIN)
  await waitFor(async () => expect(await theSwitch()).not.toBeChecked(), CHAIN)
  expect(chosen).toBe('')
  here.unmount()
})

it.each([['turned it off', '', false], ['changed how the other one talks', 'acme', true]])('leaves the choice alone when another window %s while AWS answered', async (_case, then, converse) => {
  grant = { profile: 'voice', region: 'us-east-1' }
  chosen = 'acme'
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  presses = 1_000
  const plain = asked.getMockImplementation() as typeof api.awsConsent
  let answer = () => {}
  asked.mockImplementationOnce((service, target) => new Promise(done => { answer = () => { void plain(service as string, target as never).then(done) } }))
  renderWithProviders(<DuplexVoiceRow />)
  await choose(NOVA.label)
  chosen = then
  talks = converse
  presses += 1
  await act(async () => answer())
  await waitFor(() => expect(picked).toHaveBeenCalledTimes(1), CHAIN)
  await waitFor(async () => expect((await theSwitch()).getAttribute('aria-checked')).toBe(String(Boolean(then))), CHAIN)
  expect([chosen, talks]).toEqual([then, converse])
})

it('writes a press that waited for AWS over what this window wrote before it', async () => {
  grant = { profile: 'voice', region: 'us-east-1' }
  chosen = 'acme'
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  presses = 2_000
  const plain = { asked: asked.getMockImplementation() as typeof api.awsConsent, picked: picked.getMockImplementation() as typeof api.setDuplexVoiceChoice }
  let answer = () => {}
  let land = () => {}
  asked.mockImplementationOnce((service, target) => new Promise(done => { answer = () => { void plain.asked(service as string, target as never).then(done) } }))
  picked.mockImplementationOnce(name => { const off = plain.picked(name as string); return new Promise(done => { land = () => { void off.then(done) } }) })
  renderWithProviders(<DuplexVoiceRow />)
  expect(await theSwitch()).toBeChecked()
  await turn()
  await turn()
  await act(async () => answer())
  await act(async () => land())
  await waitFor(() => expect(picked.mock.calls).toEqual([[''], [NOVA.name, false, 2_001]]), CHAIN)
  await waitFor(() => expect(chosen).toBe(NOVA.name), CHAIN)
})

it('keeps the way to talk when the account of the service in use is confirmed again', async () => {
  chosen = NOVA.name
  talks = true
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toBeVisible()
  expect(confirmed).toHaveBeenCalledTimes(1)
  expect(picked).not.toHaveBeenCalled()
})

it('shows the service that still listens when turning on another one failed after its confirmation', async () => {
  chosen = 'acme'
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  picked.mockRejectedValueOnce(new Error('disk full'))
  renderWithProviders(<DuplexVoiceRow />)
  await choose(NOVA.label)
  const confirm = await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN)
  // Until it is confirmed the other one hears, so the row stays with that.
  expect(screen.getByRole('combobox', { name: 'Service' })).toHaveTextContent('Acme Live')
  expect(screen.queryByText('Uses your AWS account, about 1 to 2 cents a minute.')).toBeNull()
  await userEvent.click(confirm)
  expect(await screen.findByTestId('desktop-agent-live-voice-error', {}, CHAIN)).toBeVisible()
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Service' })).toHaveTextContent('Acme Live'), CHAIN)
  expect(screen.queryByTestId('nova-sonic-ready')).toBeNull()
})

it('stays off when the account was confirmed and turning it on failed', async () => {
  picked.mockRejectedValueOnce(new Error('disk full'))
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(await screen.findByTestId('desktop-agent-live-voice-error', {}, CHAIN)).toBeVisible()
  await waitFor(async () => expect(await theSwitch()).not.toBeChecked(), CHAIN)
  expect(await theSwitch()).toBeEnabled()
})

it.each([['acme'], [NOVA.name]])('leaves a later Turn off alone when the confirmation comes after it, with %s picked', async name => {
  chosen = name
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  let answer = () => {}
  confirmed.mockImplementationOnce(() => new Promise(done => { answer = () => { grant = { profile: 'dictation', region: 'us-east-1' }; done({} as never) } }))
  renderWithProviders(<DuplexVoiceRow />)
  if (name === 'acme') await choose(NOVA.label)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  await turn()
  await waitFor(() => expect(picked).toHaveBeenCalledWith(''), CHAIN)
  answer()
  await waitFor(async () => expect(await theSwitch()).not.toBeChecked(), CHAIN)
  expect(picked).toHaveBeenCalledTimes(1)
})

it('leaves a later Turn off alone also when the tab was left in between', async () => {
  chosen = 'acme'
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  let answer = () => {}
  confirmed.mockImplementationOnce(() => new Promise(done => { answer = () => { grant = { profile: 'dictation', region: 'us-east-1' }; done({} as never) } }))
  const { unmount } = renderWithProviders(<DuplexVoiceRow />)
  await choose(NOVA.label)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  unmount()
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  await waitFor(() => expect(picked).toHaveBeenCalledWith(''), CHAIN)
  await act(async () => answer())
  expect(picked).toHaveBeenCalledTimes(1)
})

it('leaves a Turn off alone when the confirmation before it comes while another is on its way', async () => {
  const answers: (() => void)[] = []
  confirmed.mockImplementation((_service, shown) => new Promise(done => { answers.push(() => { grant = { profile: shown.profile, region: shown.region }; done({} as never) }) }))
  chosen = 'acme'
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  const { unmount } = renderWithProviders(<DuplexVoiceRow />)
  await choose(NOVA.label)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  await turn()
  await waitFor(() => expect(picked).toHaveBeenCalledWith(''), CHAIN)
  unmount()
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  const profile = await screen.findByLabelText('AWS profile', {}, CHAIN)
  await userEvent.clear(profile)
  await userEvent.type(profile, 'voice')
  fireEvent.blur(profile)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  await waitFor(() => expect(answers).toHaveLength(2), CHAIN)
  await act(async () => answers[0]())
  expect(picked.mock.calls).toEqual([['']])
  await act(async () => answers[1]())
  await waitFor(() => expect(picked.mock.calls).toEqual([[''], [NOVA.name]]), CHAIN)
})

it('says under the field what a profile is, with the way to get one beside it', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  expect(await screen.findByText(/^The name you use with aws --profile, such as default\./, {}, CHAIN)).toBeVisible()
  expect(screen.getByRole('link', { name: 'How to get a profile' })).toHaveAttribute('href', expect.stringMatching(/computer-use\.md#an-aws-profile-for-amazon-nova-sonic$/))
})

it('is not on once its confirmation was withdrawn elsewhere, and can still be turned off', async () => {
  chosen = NOVA.name
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN)).toBeVisible()
  expect(screen.queryByTestId('nova-sonic-ready')).toBeNull()
  await turn()
  await waitFor(() => expect(picked.mock.calls).toEqual([['']]), CHAIN)
})

it('turns nothing on when the account is not confirmed', async () => {
  confirmed.mockRejectedValueOnce(new Error('another account'))
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(await screen.findByTestId('aws-consent-bedrock-voice-write-error', {}, CHAIN)).toBeVisible()
  expect(picked).not.toHaveBeenCalled()
})

it('forgets the account while it is off, and asks for the profile again once it is turned on', async () => {
  grant = { profile: 'voice', region: 'eu-north-1' }
  renderWithProviders(<DuplexVoiceRow />)
  const forget = await screen.findByRole('button', { name: 'Forget the confirmed AWS account' }, CHAIN)
  expect(screen.queryByTestId('aws-consent-account')).toBeNull()
  // Which one, by its last four digits alone.
  expect(screen.getByTestId('nova-sonic-account')).toHaveTextContent(/^AWS account …9012$/)
  expect(forget).toHaveAccessibleDescription('AWS account …9012')
  expect(document.body).not.toHaveTextContent('123456789012')
  asked.mockImplementation(() => new Promise(() => {}))  // asking AWS again takes seconds
  await userEvent.click(forget)
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Forget the confirmed AWS account' })).toBeNull(), CHAIN)
  await turn()
  // The fields keep what was confirmed.
  expect(await screen.findByLabelText('AWS profile', {}, CHAIN)).toHaveValue('voice')
  expect(screen.queryByTestId('nova-sonic-ready')).toBeNull()
  expect(picked).not.toHaveBeenCalled()
})

it('says that the sign-in of a confirmed account ran out, and asks AWS again', async () => {
  grant = { profile: 'voice', region: 'us-east-1' }
  chosen = NOVA.name
  signedIn = false
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText(/Sign in to AWS again, then press “Retry”/, {}, CHAIN)).toBeVisible()
  // Not the AWS CLI's own words beside it, and no Ready.
  expect(screen.queryByText(/the sign-in ran out/)).toBeNull()
  expect(screen.queryByTestId('nova-sonic-ready')).toBeNull()
  signedIn = true
  await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(screen.queryByText(/Sign in to AWS again/)).toBeNull(), CHAIN)
  expect(asked).toHaveBeenCalledWith('bedrock-voice', grant, true)
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toBeVisible()
})

it('says on the first load that the confirmation is gone because the account changed', async () => {
  // The gateway says it once: it takes the confirmation away with that answer.
  chosen = NOVA.name
  const plain = asked.getMockImplementation() as typeof api.awsConsent
  asked.mockImplementationOnce(async () => ({ ...await plain('bedrock-voice', { profile: 'voice', region: 'us-east-1' }), revokedOnAccountChange: true }))
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByTestId('aws-consent-account-changed', {}, CHAIN)).toBeVisible()
  expect(screen.getByLabelText('AWS profile')).toHaveValue('voice')
})

it('keeps saying that the account changed when the row reads the confirmation again', async () => {
  // The retry's own answer says it. With the confirmation gone the row then asks about the same profile.
  chosen = NOVA.name
  signedIn = false
  grant = { profile: 'dictation', region: 'us-east-1' }
  // As the page's own client: what was read is not read again because a part of the row is drawn anew.
  renderWithProviders(<DuplexVoiceRow />).queryClient.setDefaultOptions({ queries: { staleTime: Infinity, retry: false } })
  const again = await screen.findByRole('button', { name: 'Retry' }, CHAIN)
  signedIn = true
  const plain = asked.getMockImplementation() as typeof api.awsConsent
  asked.mockImplementationOnce(async (service, target) => { grant = null; return { ...await plain(service as string, target as never), revokedOnAccountChange: true } })
  await userEvent.click(again)
  expect(await screen.findByLabelText('AWS profile', {}, CHAIN)).toHaveValue('dictation')
  expect(await screen.findByTestId('aws-consent-account-changed', {}, CHAIN)).toBeVisible()
})

it('asks again when the window is looked at: a start may have taken the confirmation away', async () => {
  grant = { profile: 'voice', region: 'us-east-1' }
  chosen = NOVA.name
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByTestId('nova-sonic-ready', {}, CHAIN)).toBeVisible()
  grant = null
  act(() => { focusManager.setFocused(false); focusManager.setFocused(true) })
  expect(await screen.findByLabelText('AWS profile', {}, CHAIN)).toHaveValue('voice')
  expect(screen.getByRole('button', { name: 'Confirm and enable' })).toBeVisible()
  focusManager.setFocused(undefined)
})

it('confirms nothing without a profile name', async () => {
  asked.mockResolvedValue({ profile: '', region: 'us-east-1', granted: false } as AwsConsentStatus)
  renderWithProviders(<DuplexVoiceRow />)
  await turn()
  const field = await screen.findByLabelText('AWS profile', {}, CHAIN)
  expect(field).toHaveValue('')
  // Nothing in the box that looks like a value, and the next step shows with what it waits for.
  expect(field).not.toHaveAttribute('placeholder')
  const confirm = screen.getByRole('button', { name: 'Confirm and enable' })
  expect(confirm).toBeDisabled()
  expect(confirm).toHaveAccessibleDescription('Enter an AWS profile first')
  expect(asked.mock.calls).toEqual([['bedrock-voice']])
  expect(screen.queryByTestId('aws-consent-bedrock-voice')).toBeNull()
})

it('says what this computer lacks once it is turned on, and offers nothing but to forget the account then', async () => {
  entry = { ...NOVA, available: false, reason: 'Install the AWS CLI first.' }
  const { unmount } = renderWithProviders(<DuplexVoiceRow />)
  await waitFor(() => expect(asked).toHaveBeenCalled(), CHAIN)
  expect(screen.queryByText('Install the AWS CLI first.')).toBeNull()
  await turn()
  expect(await screen.findByText('Install the AWS CLI first.', {}, CHAIN)).toBeVisible()
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
  expect(picked).not.toHaveBeenCalled()
  unmount()

  grant = { profile: 'voice', region: 'us-east-1' }
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByRole('button', { name: 'Forget the confirmed AWS account' }, CHAIN)).toBeVisible()
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
})
