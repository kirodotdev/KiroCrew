/**
 * KAS background jobs left Feature previews: they are on in every KAS chat that
 * gets them. Settings > Developer > Feature previews shows no switch for them, and
 * settings search opens the Auto background switch where it lives now
 * (Chat > Advanced), drawn with no condition.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../api/client'
import { __resetPreviewFlagServerSyncForTests, usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { PREVIEW_FLAGS } from '../utils/previewFlags'
import { applyLockedControls } from '../utils/editionLocks'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { settingEntryOffered } from '../components/commandPalette/settingsSearchCore'
import { createAppSlotPush, noteAppSlotFrame, resetAppSlotPushForTests, setAppSlotPushConnected } from '../utils/appSlotPush'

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

describe('KAS background jobs are out of Feature previews', () => {
  it('draws no switch and no Auto background row there', async () => {
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    expect(screen.queryByRole('switch', { name: 'Kiro Agent background jobs' })).toBeNull()
    expect(screen.queryByTestId('kas-auto-background')).toBeNull()
    expect(PREVIEW_FLAGS.some(k => k.endsWith('kas-background-jobs'))).toBe(false)
  })

  it('lets settings search open the Auto background switch in Chat > Advanced', () => {
    const hits = SETTINGS_REGISTRY.filter(e => e.configKey === 'agent.kas_auto_background')
    expect(hits.map(e => [e.id, e.tab, e.params])).toEqual([
      ['chat.move-long-commands-to-the-background-automatically', 'chat', { sub: 'advanced' }],
    ])
    const governance = { decisionsEnabled: true, tipsEnabled: true, updateSwitches: { app: true, gateway: true } }
    expect(settingEntryOffered(hits[0], governance)).toBe(true)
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
