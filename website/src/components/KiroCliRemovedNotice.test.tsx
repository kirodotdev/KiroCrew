import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import KiroCliRemovedNotice from './KiroCliRemovedNotice'
import { api, type KasBundleStatus } from '../api/client'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasBundleStatus: vi.fn(),
      kiroCliRemovedNoticeDismiss: vi.fn(),
    },
  }
})

const kasBundleStatus = vi.mocked(api.kasBundleStatus)
const dismiss = vi.mocked(api.kiroCliRemovedNoticeDismiss)

function status(notice: boolean): KasBundleStatus {
  return {
    enabled: true,
    pinned_version: '0.66.33',
    runs_version: '0.66.33',
    installed: null,
    installing: false,
    progress: { done: 0, total: 0 },
    error: '',
    route: null,
    kiro_cli_removed_notice: notice,
  }
}

describe('KiroCliRemovedNotice', () => {
  beforeEach(() => {
    kasBundleStatus.mockReset()
    dismiss.mockReset()
    dismiss.mockResolvedValue({ kiro_cli_removed_notice: false })
  })

  it('shows once to an install that used Kiro CLI and closes for good on Got it', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    renderWithProviders(<KiroCliRemovedNotice firstRunDone chapterOpen={false} />)
    const dialog = await screen.findByTestId('kiro-cli-removed-notice')
    expect(dialog.textContent).toMatch(/no longer uses Kiro CLI/)
    expect(dialog.textContent).toMatch(/Kiro Agent/)
    expect(dialog.textContent).toMatch(/Agent Harness/)
    // Windows has no OS sandbox for these chats: the notice says so plainly.
    expect(dialog.textContent).toMatch(/On Windows, a saved Kiro CLI choice now runs without an OS sandbox/)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('kiro-cli-removed-notice-ok')))
    fireEvent.click(screen.getByTestId('kiro-cli-removed-notice-ok'))
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull())
  })

  it('stays open with an error when the dismiss fails, and closes on a successful retry', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    dismiss.mockRejectedValueOnce(new Error('gateway down'))
    renderWithProviders(<KiroCliRemovedNotice firstRunDone chapterOpen={false} />)
    fireEvent.click(await screen.findByTestId('kiro-cli-removed-notice-ok'))
    const error = await screen.findByTestId('kiro-cli-removed-notice-error')
    expect(error.textContent).toMatch(/Could not save/)
    expect(screen.getByTestId('kiro-cli-removed-notice')).toBeTruthy()
    expect(screen.getByTestId('kiro-cli-removed-notice-ok').textContent).toMatch(/Try again/)
    fireEvent.click(screen.getByTestId('kiro-cli-removed-notice-ok'))
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull())
  })

  it('after a failed save, Escape closes it for this visit without another save', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    dismiss.mockRejectedValueOnce(new Error('read-only data home'))
    renderWithProviders(<KiroCliRemovedNotice firstRunDone chapterOpen={false} />)
    fireEvent.click(await screen.findByTestId('kiro-cli-removed-notice-ok'))
    await screen.findByTestId('kiro-cli-removed-notice-error')
    fireEvent.keyDown(screen.getByTestId('kiro-cli-removed-notice'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull())
    // No dismissal was recorded, so the notice comes back on the next visit.
    expect(dismiss).toHaveBeenCalledTimes(1)
  })

  it('shows nothing when the gateway does not ask for it', async () => {
    kasBundleStatus.mockResolvedValue(status(false))
    renderWithProviders(<KiroCliRemovedNotice firstRunDone chapterOpen={false} />)
    await waitFor(() => expect(kasBundleStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull()
    expect(dismiss).not.toHaveBeenCalled()
  })

  it('never shows during first run, and posts no dismissal for it', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    const { rerender } = renderWithProviders(<KiroCliRemovedNotice firstRunDone={false} chapterOpen />)
    await waitFor(() => expect(kasBundleStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull()
    // First run finishes: the notice shows now, and was never dismissed unseen.
    rerender(<KiroCliRemovedNotice firstRunDone chapterOpen={false} />)
    expect(await screen.findByTestId('kiro-cli-removed-notice')).toBeTruthy()
    expect(dismiss).not.toHaveBeenCalled()
  })

  it('a replay or the Settings importer opened before the status loads posts no dismissal', async () => {
    let answer: (value: KasBundleStatus) => void = () => {}
    kasBundleStatus.mockReturnValue(new Promise<KasBundleStatus>(resolve => { answer = resolve }))
    const { rerender } = renderWithProviders(<KiroCliRemovedNotice firstRunDone chapterOpen />)
    answer(status(true))
    await waitFor(() => expect(kasBundleStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull()
    // The replay closes: the notice appears, still undismissed.
    rerender(<KiroCliRemovedNotice firstRunDone chapterOpen={false} />)
    expect(await screen.findByTestId('kiro-cli-removed-notice')).toBeTruthy()
    expect(dismiss).not.toHaveBeenCalled()
  })

  it('the settings link closes it too', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    renderWithProviders(<KiroCliRemovedNotice firstRunDone chapterOpen={false} />)
    fireEvent.click(await screen.findByTestId('kiro-cli-removed-notice-settings'))
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(1))
  })
})
