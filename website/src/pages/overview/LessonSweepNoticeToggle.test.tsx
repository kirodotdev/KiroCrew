import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import LessonSweepNoticeToggle, { LESSON_SWEEP_NOTICE_KEY } from './LessonSweepNoticeToggle'

const { api } = vi.hoisted(() => ({
  api: {
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    // ThemeProvider in the shared wrapper reads these on mount.
    themes: vi.fn(),
    themeDetail: vi.fn(),
    themeBoot: vi.fn(),
  },
}))
vi.mock('../../api/client', () => ({ api }))

beforeEach(() => {
  vi.resetAllMocks()
  api.themes.mockResolvedValue({ themes: [] })
  api.themeDetail.mockResolvedValue({})
  api.themeBoot.mockResolvedValue({})
  api.patchConfig.mockResolvedValue({ ok: true })
})

const theSwitch = () => screen.getByRole('switch')

describe('LessonSweepNoticeToggle', () => {
  it.each([
    ['no stored value', {}],
    ['a quoted "true"', { memory: { show_lesson_sweep_notice: 'true' } }],
  ])('shows off for %s, the reading the gateway makes', async (_case, config) => {
    api.kirocrewConfig.mockResolvedValue(config)
    renderWithProviders(<LessonSweepNoticeToggle />)

    await waitFor(() => expect(theSwitch()).not.toHaveAttribute('aria-disabled', 'true'))
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false')
  })

  it('shows on for a stored true and turns it off through the config PATCH', async () => {
    api.kirocrewConfig.mockResolvedValue({ memory: { show_lesson_sweep_notice: true } })
    renderWithProviders(<LessonSweepNoticeToggle />)
    await waitFor(() => expect(theSwitch()).toHaveAttribute('aria-checked', 'true'))

    await userEvent.click(theSwitch())

    expect(api.patchConfig).toHaveBeenCalledWith(LESSON_SWEEP_NOTICE_KEY, false)
  })

  it('says why the switch is unavailable when the setting cannot be read, and retries', async () => {
    api.kirocrewConfig.mockRejectedValueOnce(new Error('gateway down'))
    api.kirocrewConfig.mockResolvedValue({ memory: { show_lesson_sweep_notice: true } })
    renderWithProviders(<LessonSweepNoticeToggle />)

    expect(await screen.findByRole('alert')).toHaveTextContent('gateway down')
    expect(theSwitch()).toHaveAttribute('aria-disabled', 'true')
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))

    await waitFor(() => expect(theSwitch()).toHaveAttribute('aria-checked', 'true'))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('keeps the save failure in view when the read after it fails too', async () => {
    api.kirocrewConfig.mockResolvedValueOnce({ memory: {} })
    api.kirocrewConfig.mockRejectedValue(new Error('gateway down'))
    api.patchConfig.mockRejectedValue(new Error('denied'))
    renderWithProviders(<LessonSweepNoticeToggle />)
    await waitFor(() => expect(theSwitch()).not.toHaveAttribute('aria-disabled', 'true'))

    await userEvent.click(theSwitch())

    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2))
    expect(screen.getAllByRole('alert').map(a => a.textContent).join(' ')).toContain('denied')
  })

  it('says so when the save is refused', async () => {
    api.kirocrewConfig.mockResolvedValue({ memory: {} })
    api.patchConfig.mockRejectedValue(new Error('denied'))
    renderWithProviders(<LessonSweepNoticeToggle />)
    await waitFor(() => expect(theSwitch()).not.toHaveAttribute('aria-disabled', 'true'))

    await userEvent.click(theSwitch())

    expect(await screen.findByRole('alert')).toHaveTextContent('denied')
  })
})
