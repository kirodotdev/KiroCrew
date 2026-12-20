/**
 * Settings > Developer > Feature previews: the "KAS background jobs" card.
 *
 * A title, its cost line and the switch, off by default. Its switch is the gateway's
 * `dashboard.feature_previews.kas_background_jobs`, the one stored setting that turns
 * KAS's own background jobs on for a person's plain KAS chats; an LTS build shows no card.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../api/client'
import { __resetPreviewFlagServerSyncForTests, usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { PREVIEW_KAS_BACKGROUND_JOBS, previewFlagConfigPath } from '../utils/previewFlags'
import { applyLockedControls, LOCKED_FEATURE_PREVIEWS } from '../utils/editionLocks'
import { createAppSlotPush, noteAppSlotFrame, resetAppSlotPushForTests, setAppSlotPushConnected } from '../utils/appSlotPush'

/** The row's one visible line: what it costs. What it does is in its tip. */
const LINE = 'Each job that ends starts a turn, which uses credits.'

function WithSync() {
  usePreviewFlagServerSync()
  return <FeaturePreviewsSection />
}

function renderSection() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })}>
      <MemoryRouter initialEntries={['/settings']}>
        <WithSync />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  localStorage.clear()
  applyLockedControls([])
  __resetPreviewFlagServerSyncForTests()
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { feature_previews: {} } } as never)
  vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({
    enabled: false, endpoint: '', configured_endpoint: 'https://api.typesafe.ai/v1/systemone', permits: false,
  })
})

afterEach(() => {
  cleanup()
  act(() => { __resetPreviewFlagServerSyncForTests() })
  applyLockedControls([])
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('Feature previews: KAS background jobs', () => {
  it('is a title, one line and a switch that reads off by default', async () => {
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    const toggle = screen.getByRole('switch', { name: 'Kiro Agent background jobs' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText(LINE)).toBeInTheDocument()
    const row = toggle.closest('[data-settings-row]') ?? toggle.parentElement!.parentElement!
    expect(within(row as HTMLElement).queryByRole('button', { name: /see what it looks like/i })).toBeNull()
    expect(within(row as HTMLElement).queryByRole('img')).toBeNull()
  })

  it('sends each toggle to the gateway as the one stored setting', async () => {
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    await act(async () => { screen.getByRole('switch', { name: 'Kiro Agent background jobs' }).click() })
    await waitFor(() => expect(patch).toHaveBeenCalledWith(previewFlagConfigPath(PREVIEW_KAS_BACKGROUND_JOBS), true))
    expect(previewFlagConfigPath(PREVIEW_KAS_BACKGROUND_JOBS)).toBe('dashboard.feature_previews.kas_background_jobs')
  })

  it('shows no card when the edition locks Feature previews', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    expect(screen.queryByRole('switch', { name: 'Kiro Agent background jobs' })).toBeNull()
  })
})

/* The gateway's background-task frames (`dashboard/background_tasks.py`). A
   dashboard that has no view for them yet must take them as it takes any frame it
   does not know: dropped, with no app embed told to re-read. */
const FRAMES = [
  { type: 'background_task_update', data: { slot: 'chat-1', task: { id: 'toolu_1', status: 'running' } } },
  { type: 'background_tasks_reset', data: { slot: 'chat-1' } },
  { type: 'background_wake_state', data: { slot: 'chat-1', wake_paused_until: null } },
  { type: 'background_wake_turn', data: { slot: 'chat-1', task_id: 'toolu_1' } },
  { type: 'background_wake_turn_end', data: { slot: 'chat-1' } },
]

describe('background-task frames on a dashboard that does not read them', () => {
  afterEach(() => resetAppSlotPushForTests())

  it.each(FRAMES)('decodes $type and signals no app embed', ({ type, data }) => {
    resetAppSlotPushForTests(() => 'app-a', () => null, () => 'user')
    setAppSlotPushConnected(true)
    const onChange = vi.fn()
    const stop = createAppSlotPush('app-a', ['slots:all']).watch('chat-1', { onChange })
    expect(() => noteAppSlotFrame(type, data)).not.toThrow()
    expect(onChange).not.toHaveBeenCalled()
    stop()
  })
})
