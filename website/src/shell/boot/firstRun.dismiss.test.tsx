import { useState } from 'react'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError } from '../../api/client'
import { FILE_PENDING_REVIEW_URL } from '../../api/apiError'
import { renderWithProviders } from '../../test/helpers'
import { FirstRunChapters, requestOnboardingReplay, useFirstRunChapters } from './firstRun'

// Spread the real module: the import flow branches on `error instanceof ApiError`.
vi.mock('../../api/client', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return {
    ...mod,
    api: {
      onboardingImportScan: vi.fn(),
      onboardingImportApply: vi.fn(),
      onboardingImportState: vi.fn(),
      kirocrewConfig: vi.fn(),
      patchConfig: vi.fn(),
      reportOnboardingStep: vi.fn(),
    },
  }
})

const markOnboarded = vi.fn()
const markImportOnboarded = vi.fn()

/** The real first-run host, with the given completion flags. */
function Host({ importOnboarded = false, onboarded = false }: { importOnboarded?: boolean; onboarded?: boolean }) {
  const firstRun = useFirstRunChapters({
    onboarded,
    importOnboarded,
    themeBootReady: true,
    markOnboarded,
  })
  return (
    <FirstRunChapters
      firstRun={firstRun}
      onboarded={onboarded}
      markOnboarded={markOnboarded}
      markImportOnboarded={markImportOnboarded}
    />
  )
}

const scanFailed = () =>
  new ApiError(500, 'request failed', '{"error":"request failed","code":"scan_failed"}')

describe('first run: Ask the agent from the importer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.onboardingImportScan).mockRejectedValue(scanFailed())
    vi.mocked(api.onboardingImportState).mockResolvedValue({ ok: true })
  })

  it('closes the importer without finishing the chapter, and can open it again', async () => {
    renderWithProviders(<Host />)
    await screen.findByRole('heading', { name: 'We could not scan agent setup' })

    await userEvent.click(within(screen.getByTestId('agent-import-scan-error')).getByText('Ask the agent'))

    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'We could not scan agent setup' })).not.toBeInTheDocument()
    })
    // Nothing was imported or skipped, so no chapter is marked done and the tour,
    // which follows a finished import, does not open over the chat.
    expect(markImportOnboarded).not.toHaveBeenCalled()
    expect(markOnboarded).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    // Import setup, from Settings, opens it again instead of doing nothing.
    act(() => { window.dispatchEvent(new CustomEvent('mc-start-import')) })

    expect(await screen.findByRole('heading', { name: 'We could not scan agent setup' })).toBeInTheDocument()
  })
})

describe('first run: Import setup leads straight to Customize', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { user_role: '', user_technical_level: '' } } as never)
    vi.mocked(api.patchConfig).mockResolvedValue({} as never)
  })

  it('opens the tour once import is done, with no Privacy chapter before it', async () => {
    renderWithProviders(<Host importOnboarded />)
    expect(await screen.findByText('Pick your look')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: 'Privacy' })).not.toBeInTheDocument()
    expect(markOnboarded).not.toHaveBeenCalled()
  })
})

/** The first-run host with live flags: marking a chapter done sets its flag, as `useTheme` does. */
function LiveHost({ importDone = false, tourDone = false }: { importDone?: boolean; tourDone?: boolean }) {
  const [importOnboarded, setImportOnboarded] = useState(importDone)
  const [onboarded, setOnboarded] = useState(tourDone)
  const markTour = () => setOnboarded(true)
  const firstRun = useFirstRunChapters({ onboarded, importOnboarded, themeBootReady: true, markOnboarded: markTour })
  return (
    <FirstRunChapters
      firstRun={firstRun}
      onboarded={onboarded}
      markOnboarded={markTour}
      markImportOnboarded={() => setImportOnboarded(true)}
    />
  )
}

describe('first run counts each chapter it finishes, once', () => {
  const NOTHING_TO_IMPORT = {
    sources: [{ id: 'codex', name: 'Codex', detected: false, categories: [] }],
    skipped: [],
    merge_only: true,
  }
  const SOMETHING_TO_IMPORT = {
    sources: [{
      id: 'claude_code',
      name: 'Claude Code',
      detected: true,
      detail: '~/.claude',
      categories: [{ id: 'skills', label: 'Skills', count: 4 }],
    }],
    skipped: [],
    merge_only: true,
  }
  const SKIP_ALL = { name: 'Skip all setup and onboarding' }
  const reports = () => vi.mocked(api.reportOnboardingStep).mock.calls.map(([sent]) => sent)

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.onboardingImportScan).mockResolvedValue(NOTHING_TO_IMPORT as never)
    vi.mocked(api.onboardingImportState).mockResolvedValue({ ok: true })
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { user_role: '', user_technical_level: '' } } as never)
    vi.mocked(api.patchConfig).mockResolvedValue({} as never)
    vi.mocked(api.reportOnboardingStep).mockResolvedValue(undefined as never)
  })

  it('import, then the tour, in order', async () => {
    vi.mocked(api.onboardingImportScan).mockResolvedValue(SOMETHING_TO_IMPORT as never)
    renderWithProviders(<LiveHost />)
    await screen.findByRole('heading', { name: 'Choose sources' })

    await userEvent.click(screen.getByRole('button', { name: 'Skip import' }))

    await screen.findByText('Pick your look')
    expect(reports()).toEqual([{ step: 'import', action: 'skip' }])

    await userEvent.click(screen.getByRole('button', SKIP_ALL))

    await waitFor(() => expect(screen.queryByText('Pick your look')).not.toBeInTheDocument())
    expect(reports()).toEqual([
      { step: 'import', action: 'skip' },
      { step: 'tour', action: 'skip' },
    ])
  })

  it('an Import setup that passes by itself is not a step the person took', async () => {
    renderWithProviders(<LiveHost />)
    // Nothing to import: the chapter finishes alone, and the tour follows.
    await screen.findByText('Pick your look')
    expect(api.onboardingImportState).toHaveBeenCalledWith({ completed: true })
    expect(reports()).toEqual([])
  })

  it('Skip all on Import setup skips the tour too', async () => {
    vi.mocked(api.onboardingImportScan).mockRejectedValue(scanFailed())
    renderWithProviders(<LiveHost />)
    await screen.findByRole('heading', { name: 'We could not scan agent setup' })

    await userEvent.click(screen.getByRole('button', SKIP_ALL))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(reports()).toEqual([
      { step: 'import', action: 'skip' },
      { step: 'tour', action: 'skip' },
    ])
  })

  it('after a restart in the middle, a chapter already finished is not counted again', async () => {
    renderWithProviders(<LiveHost importDone />)
    await screen.findByText('Pick your look')

    await userEvent.click(screen.getByRole('button', SKIP_ALL))

    await waitFor(() => expect(screen.queryByText('Pick your look')).not.toBeInTheDocument())
    expect(reports()).toEqual([{ step: 'tour', action: 'skip' }])
  })

  it('a replay of first run counts nothing', async () => {
    renderWithProviders(<LiveHost importDone tourDone />)
    act(() => {
      window.dispatchEvent(new CustomEvent('mc-start-import', { detail: { continueOnboarding: true } }))
    })
    await screen.findByText('Pick your look')

    await userEvent.click(screen.getByRole('button', SKIP_ALL))

    await waitFor(() => expect(screen.queryByText('Pick your look')).not.toBeInTheDocument())
    expect(api.onboardingImportState).toHaveBeenCalled()
    expect(reports()).toEqual([])
  })

  it('the /onboarding address replays first run for a user who finished it', async () => {
    renderWithProviders(<LiveHost importDone tourDone />)
    act(() => { requestOnboardingReplay() })
    // Chain: the replay -> the empty import scan -> its completion write -> the tour.
    expect(await screen.findByText('Pick your look', {}, { timeout: 5000 })).toBeInTheDocument()
  })

  // On a fresh load at /onboarding the route asks before the host's flags answer.
  it('a replay asked for on a fresh load waits for the host flags, then plays through', async () => {
    function BootingHost({ ready }: { ready: boolean }) {
      const firstRun = useFirstRunChapters({
        onboarded: ready, importOnboarded: ready, themeBootReady: ready, markOnboarded,
      })
      return <FirstRunChapters firstRun={firstRun} onboarded={ready} markOnboarded={markOnboarded} markImportOnboarded={markImportOnboarded} />
    }
    requestOnboardingReplay()
    const { rerender } = renderWithProviders(<BootingHost ready={false} />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(api.onboardingImportScan).not.toHaveBeenCalled()

    rerender(<BootingHost ready />)
    // Chain: the held replay -> the empty import scan -> its completion write -> the tour.
    expect(await screen.findByText('Pick your look', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(api.onboardingImportScan).toHaveBeenCalledTimes(1)
    expect(reports()).toEqual([])
  })
})

describe('first run while config.json has a change waiting for review', () => {
  const pendingReview = () => new ApiError(
    409,
    'request failed',
    '{"error":"config.json was changed outside Kiro Crew","code":"file_pending_review"}',
  )
  const SKIP_ALL = { name: 'Skip all setup and onboarding' }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.onboardingImportScan).mockResolvedValue({
      sources: [{
        id: 'claude_code',
        name: 'Claude Code',
        detected: true,
        detail: '~/.claude',
        categories: [{ id: 'skills', label: 'Skills', count: 1 }],
      }],
      skipped: [],
      merge_only: true,
    } as never)
    vi.mocked(api.onboardingImportState).mockRejectedValue(pendingReview())
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { user_role: '', user_technical_level: '' } } as never)
    vi.mocked(api.patchConfig).mockRejectedValue(pendingReview())
    vi.mocked(api.reportOnboardingStep).mockResolvedValue(undefined as never)
  })

  // A new tab draws first run again over Settings -> Security, so a link there
  // only opens this same screen: the notice names the chapter's own way out.
  it('Skip all on Import setup names Close setup for now, not a link back into first run', async () => {
    renderWithProviders(<Host />)
    await screen.findByRole('heading', { name: 'Choose sources' })

    await userEvent.click(screen.getByRole('button', SKIP_ALL))

    const notice = await screen.findByTestId('agent-import-completion-error')
    expect(notice).toHaveTextContent(
      'Failed to save. This settings file was changed outside Kiro Crew. Press Close setup for now, '
      + 'review the change in Settings → Security, then try again.',
    )
    expect(within(notice).queryByRole('link')).toBeNull()

    await userEvent.click(within(notice).getByRole('button', { name: 'Close setup for now' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(markOnboarded).toHaveBeenCalled()
  })

  it('Skip all on Customize with an answer picked names Skip all as the way out', async () => {
    renderWithProviders(<Host importOnboarded />)
    await screen.findByText('Pick your look')
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await userEvent.click(await screen.findByRole('radio', { name: 'Developer' }))

    await userEvent.click(screen.getByRole('button', SKIP_ALL))

    const notice = await screen.findByTestId('onboarding-profile-save-error')
    expect(notice).toHaveTextContent(
      'Failed to save. This settings file was changed outside Kiro Crew. Press Skip all, '
      + 'review the change in Settings → Security, then try again.',
    )
    expect(within(notice).queryByRole('link')).toBeNull()

    await userEvent.click(screen.getByRole('button', SKIP_ALL))

    await waitFor(() => expect(markOnboarded).toHaveBeenCalled())
  })

  // A replay is not first run: a new tab opens the app, so the notice keeps the
  // link, which leaves this window and its answers in place.
  it('a replay of Import setup keeps the link to the review', async () => {
    renderWithProviders(<Host importOnboarded onboarded />)
    act(() => { window.dispatchEvent(new CustomEvent('mc-start-import')) })
    await screen.findByRole('heading', { name: 'Choose sources' })

    await userEvent.click(screen.getByRole('button', { name: 'Skip import' }))

    const notice = await screen.findByTestId('agent-import-completion-error')
    const link = within(notice).getByRole('link', { name: 'Review the change' })
    expect(link).toHaveAttribute('href', FILE_PENDING_REVIEW_URL)
    expect(link).toHaveAttribute('target', '_blank')
    expect(notice).not.toHaveTextContent('Press Close setup for now')
  })
})
