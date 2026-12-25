import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import KiroCliCopiedNotice from './KiroCliCopiedNotice'
import { api } from '../api/client'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasBundleStatus: vi.fn(),
      kiroCliCopiedNoticeDismiss: vi.fn(),
      kasLoginStatus: vi.fn(),
    },
  }
})

const kasBundleStatus = vi.mocked(api.kasBundleStatus)
const dismiss = vi.mocked(api.kiroCliCopiedNoticeDismiss)
const kasLoginStatus = vi.mocked(api.kasLoginStatus)

/** Ceiling for the one status read the banner waits on, on a loaded worker. */
const READ_TIMEOUT_MS = 5_000

function setup(copied: boolean, company = '') {
  kasBundleStatus.mockResolvedValue(
    { kiro_cli_sign_in_copied: copied, kiro_cli_sign_in_copied_company: company } as never,
  )
  kasLoginStatus.mockResolvedValue(
    { authenticated: true, provider: 'Enterprise', identity: 'identity_center', transport: 'device' } as never,
  )
}

describe('KiroCliCopiedNotice', () => {
  beforeEach(() => {
    kasBundleStatus.mockReset()
    dismiss.mockReset()
    kasLoginStatus.mockReset()
  })

  it('names the company host the gateway copied', async () => {
    setup(true, 'company.awsapps.com')
    renderWithProviders(<KiroCliCopiedNotice />)
    expect(await screen.findByTestId('kiro-cli-copied-notice', {}, { timeout: READ_TIMEOUT_MS })).toHaveTextContent(
      'Signed in with your Kiro CLI account (company.awsapps.com).',
    )
  })

  it('names an AWS Builder ID when no host is sent', async () => {
    setup(true)
    renderWithProviders(<KiroCliCopiedNotice />)
    expect(await screen.findByTestId('kiro-cli-copied-notice', {}, { timeout: READ_TIMEOUT_MS })).toHaveTextContent(
      'Signed in with your Kiro CLI account (AWS Builder ID).',
    )
  })

  it('shows nothing when the gateway owes no banner', async () => {
    setup(false)
    renderWithProviders(<KiroCliCopiedNotice />)
    await waitFor(() => expect(kasBundleStatus).toHaveBeenCalled(), { timeout: READ_TIMEOUT_MS })
    expect(screen.queryByTestId('kiro-cli-copied-notice')).toBeNull()
  })

  it('closing it records that on the gateway, and it stays gone', async () => {
    setup(true)
    dismiss.mockResolvedValue({ kiro_cli_sign_in_copied: false })
    renderWithProviders(<KiroCliCopiedNotice />)
    const notice = await screen.findByTestId('kiro-cli-copied-notice', {}, { timeout: READ_TIMEOUT_MS })
    fireEvent.click(notice.querySelector('button[aria-label]') as HTMLElement)
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(1), { timeout: READ_TIMEOUT_MS })
    expect(screen.queryByTestId('kiro-cli-copied-notice')).toBeNull()
  })

  it('Switch account opens the sign-in dialog Settings uses', async () => {
    setup(true)
    renderWithProviders(<KiroCliCopiedNotice />)
    fireEvent.click(await screen.findByTestId('kiro-cli-copied-switch-account', {}, { timeout: READ_TIMEOUT_MS }))
    expect(await screen.findByTestId('kiro-sign-in-dialog', {}, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
  })
})
