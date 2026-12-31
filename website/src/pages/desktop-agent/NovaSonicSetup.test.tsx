/** Settings > Computer Use: Amazon Nova Sonic asks for an AWS profile, a region and the owner's confirmation. */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { beforeEach, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { focusManager } from '@tanstack/react-query'
import { api, type AwsConsentStatus } from '../../api/client'
import { renderWithProviders } from '../../test/helpers'
import DuplexVoiceRow from './DuplexVoiceRow'

const NOVA = { name: 'amazon-nova-sonic', label: 'Amazon Nova Sonic', description: 'the gateway’s English', builtin: false, available: true, reason: null, action: null, error: false }
const USE = 'Use Amazon Nova Sonic'
/** The row reads the providers, then the confirmation, then the gate its own: three answers in a row. */
const CHAIN = { timeout: 10_000 }

let grant: { profile: string; region: string } | null
let entry: typeof NOVA | (Omit<typeof NOVA, 'reason' | 'available'> & { reason: string; available: boolean })
let chosen: string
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
  signedIn = true
  others = []
  vi.spyOn(api, 'getDuplexVoiceChoice').mockImplementation(async () => ({ chosen, providers: [entry, ...others] }))
  picked = vi.spyOn(api, 'setDuplexVoiceChoice').mockImplementation(async name => { chosen = name; return { chosen: name } })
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

it('starts from the dictation profile, and one press confirms the account and turns it on', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  const profile = await screen.findByLabelText('AWS profile', {}, CHAIN)
  expect(profile).toHaveValue('dictation')
  expect(screen.queryByText('the gateway’s English')).toBeNull()
  expect(screen.queryByRole('button', { name: USE })).toBeNull()

  await userEvent.clear(profile)
  await userEvent.type(profile, 'voice')
  // While the field differs from what was looked up, nothing can be confirmed.
  expect(screen.queryByRole('button', { name: 'Confirm and enable' })).toBeNull()
  fireEvent.blur(profile)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(confirmed).toHaveBeenCalledWith('bedrock-voice', { profile: 'voice', region: 'us-east-1', account: '123456789012' }, { profile: 'voice', region: 'us-east-1' })

  const off = await screen.findByRole('button', { name: 'Turn off Amazon Nova Sonic' }, CHAIN)
  expect(picked.mock.calls).toEqual([[NOVA.name]])
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
  // On: the account and the region show, and Turn off is the one way to stop it.
  expect(await screen.findByTestId('aws-consent-region', {}, CHAIN)).toHaveTextContent('us-east-1')
  expect(screen.queryByRole('button', { name: 'Withdraw confirmation' })).toBeNull()
  const green = screen.getByText('Confirmed').className

  await userEvent.click(off)
  expect(await screen.findByRole('button', { name: USE }, CHAIN)).toBeVisible()
  expect(await screen.findByRole('button', { name: 'Withdraw confirmation' }, CHAIN)).toBeVisible()
  expect(screen.getByText(/It is off and costs nothing/)).toBeVisible()
  expect(screen.getByText('Confirmed').className).not.toBe(green)
})

it('offers Use when the account was confirmed and turning it on failed', async () => {
  picked.mockRejectedValueOnce(new Error('disk full'))
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(await screen.findByRole('button', { name: USE }, CHAIN)).toBeEnabled()
  expect(await screen.findByTestId('desktop-agent-live-voice-error', {}, CHAIN)).toBeVisible()
})

it.each([['acme', 'Acme Live'], [NOVA.name, NOVA.label]])('leaves a later Turn off alone when the confirmation comes after it, with %s picked', async (name, label) => {
  chosen = name
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  let answer = () => {}
  confirmed.mockImplementationOnce(() => new Promise(done => { answer = () => { grant = { profile: 'dictation', region: 'us-east-1' }; done({} as never) } }))
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  await userEvent.click(screen.getByRole('button', { name: `Turn off ${label}` }))
  await waitFor(() => expect(picked).toHaveBeenCalledWith(''), CHAIN)
  answer()
  expect(await screen.findByRole('button', { name: USE }, CHAIN)).toBeVisible()
  expect(picked).toHaveBeenCalledTimes(1)
})

it('leaves a later Turn off alone also when the tab was left in between', async () => {
  chosen = 'acme'
  others = [{ ...NOVA, name: 'acme', label: 'Acme Live' }]
  let answer = () => {}
  confirmed.mockImplementationOnce(() => new Promise(done => { answer = () => { grant = { profile: 'dictation', region: 'us-east-1' }; done({} as never) } }))
  const { unmount } = renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  unmount()
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await screen.findByRole('button', { name: 'Turn off Acme Live' }, CHAIN))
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
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  await userEvent.click(screen.getByRole('button', { name: 'Turn off Acme Live' }))
  await waitFor(() => expect(picked).toHaveBeenCalledWith(''), CHAIN)
  unmount()
  renderWithProviders(<DuplexVoiceRow />)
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

it('says under the field what to do without a profile, and links the section of the guide', async () => {
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText(/No profile yet\? Run aws configure/, {}, CHAIN)).toBeVisible()
  const [file, section] = screen.getByRole('link', { name: 'How to get a profile' }).getAttribute('href')!.split('/blob/main/')[1].split('#')
  const headings = readFileSync(resolve(process.cwd(), '..', file), 'utf8').split('\n').filter(line => line.startsWith('#'))
  expect(headings.map(line => line.replace(/^#+ /, '').toLowerCase().replaceAll(' ', '-'))).toContain(section)
})

it('is not on once its confirmation was withdrawn elsewhere, and can still be turned off', async () => {
  chosen = NOVA.name
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN)).toBeVisible()
  expect(screen.queryByText('Amazon Nova Sonic is on')).toBeNull()
  expect(screen.getByRole('button', { name: 'Turn off Amazon Nova Sonic' })).toBeVisible()
})

it('turns nothing on when the account is not confirmed', async () => {
  confirmed.mockRejectedValueOnce(new Error('another account'))
  renderWithProviders(<DuplexVoiceRow />)
  await userEvent.click(await screen.findByRole('button', { name: 'Confirm and enable' }, CHAIN))
  expect(await screen.findByTestId('aws-consent-bedrock-voice-write-error', {}, CHAIN)).toBeVisible()
  expect(picked).not.toHaveBeenCalled()
})

it('asks for the profile again once the confirmation is withdrawn', async () => {
  grant = { profile: 'voice', region: 'eu-north-1' }
  renderWithProviders(<DuplexVoiceRow />)
  const withdraw = await screen.findByRole('button', { name: 'Withdraw confirmation' }, CHAIN)
  asked.mockImplementation(() => new Promise(() => {}))  // asking AWS again takes seconds
  await userEvent.click(withdraw)
  // The fields keep what was confirmed, and the old receipt is gone at once.
  expect(await screen.findByLabelText('AWS profile', {}, CHAIN)).toHaveValue('voice')
  expect(screen.queryByText('Confirmed')).toBeNull()
  expect(screen.queryByRole('button', { name: USE })).toBeNull()
})

it('says that the sign-in of a confirmed account ran out, and asks AWS again', async () => {
  grant = { profile: 'voice', region: 'us-east-1' }
  chosen = NOVA.name
  signedIn = false
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText(/Sign in to AWS again, then press “Retry”/, {}, CHAIN)).toBeVisible()
  // Not the AWS CLI's own words beside it.
  expect(screen.queryByText(/the sign-in ran out/)).toBeNull()
  signedIn = true
  await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(screen.queryByText(/Sign in to AWS again/)).toBeNull(), CHAIN)
  expect(asked).toHaveBeenCalledWith('bedrock-voice', grant, true)
})

it('says on the first load that the confirmation is gone because the account changed', async () => {
  // The gateway says it once: it takes the confirmation away with that answer.
  const plain = asked.getMockImplementation() as typeof api.awsConsent
  asked.mockImplementationOnce(async () => ({ ...await plain('bedrock-voice', { profile: 'voice', region: 'us-east-1' }), revokedOnAccountChange: true }))
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByTestId('aws-consent-account-changed', {}, CHAIN)).toBeVisible()
  expect(screen.getByLabelText('AWS profile')).toHaveValue('voice')
})

it('keeps saying that the account changed when the row reads the confirmation again', async () => {
  // The retry's own answer says it. With the confirmation gone the row then asks about the same profile.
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
  expect(await screen.findByTestId('aws-consent-region', {}, CHAIN)).toBeVisible()
  grant = null
  act(() => { focusManager.setFocused(false); focusManager.setFocused(true) })
  expect(await screen.findByLabelText('AWS profile', {}, CHAIN)).toHaveValue('voice')
  expect(screen.getByRole('button', { name: 'Confirm and enable' })).toBeVisible()
  focusManager.setFocused(undefined)
})

it('confirms nothing without a profile name', async () => {
  asked.mockResolvedValue({ profile: '', region: 'us-east-1', granted: false } as AwsConsentStatus)
  renderWithProviders(<DuplexVoiceRow />)
  const field = await screen.findByLabelText('AWS profile', {}, CHAIN)
  expect(field).toHaveValue('')
  // Nothing in the box that looks like a value, and the next step shows with what it waits for.
  expect(field).not.toHaveAttribute('placeholder')
  const confirm = screen.getByRole('button', { name: 'Confirm and enable' })
  expect(confirm).toBeDisabled()
  expect(confirm).toHaveAccessibleDescription('Enter an AWS profile first')
  expect(asked.mock.calls).toEqual([['bedrock-voice']])
  expect(screen.getByText(/The name you use with aws --profile/)).toBeVisible()
  expect(screen.queryByTestId('aws-consent-bedrock-voice')).toBeNull()
})

it('says what this computer lacks, and offers nothing but to withdraw then', async () => {
  entry = { ...NOVA, available: false, reason: 'Install the AWS CLI first.' }
  const { unmount } = renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByText('Install the AWS CLI first.', {}, CHAIN)).toBeVisible()
  await waitFor(() => expect(asked).toHaveBeenCalled(), CHAIN)
  expect(screen.queryByRole('button', { name: USE })).toBeNull()
  expect(screen.queryByLabelText('AWS profile')).toBeNull()
  unmount()

  grant = { profile: 'voice', region: 'us-east-1' }
  renderWithProviders(<DuplexVoiceRow />)
  expect(await screen.findByRole('button', { name: 'Withdraw confirmation' }, CHAIN)).toBeVisible()
  expect(screen.queryByRole('button', { name: USE })).toBeNull()
})
