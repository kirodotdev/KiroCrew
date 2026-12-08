/** The schedule surfaces' small text stays readable.
 *
 *  A hint is 11px text under a field label. Dimming it with `text-muted/70`
 *  gives about 3.3:1 on the light theme, under the 4.5:1 that WCAG 1.4.3 asks
 *  of text this small. Hierarchy comes from size, not opacity, so every hint
 *  uses full `text-muted`. The template cards' 12px cadence line followed the
 *  same idiom at `text-muted/80` (about 4.2:1).
 */

import { render, screen } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import JobForm from '../components/JobForm'
import ScheduleTemplateGallery from '../components/ScheduleTemplateGallery'
import TelegramDestinationSelect from '../components/TelegramDestinationSelect'
import type { CronJob } from '../types'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    models: vi.fn().mockResolvedValue({ models: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    channelTargets: vi.fn().mockResolvedValue([]),
    channelTopics: vi.fn().mockResolvedValue([]),
  },
}))

const job = { id: 'hc1', name: 'poller', message: 'Check the queue.', schedule: '', enabled: true, every_secs: 3600 } as CronJob

describe('schedule text contrast', () => {
  it('draws the vertical form without any dimmed muted text', async () => {
    const { container } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={job} />)
    const hint = await screen.findByText('A short label for this job')
    expect(hint).toHaveClass('text-muted')
    expect(container.querySelectorAll('[class*="text-muted/"]')).toHaveLength(0)
  })

  it('draws every template card cadence line at full strength', () => {
    const { baseElement } = render(<ScheduleTemplateGallery open onClose={() => {}} onPick={() => {}} />)
    const cadence = Array.from(baseElement.querySelectorAll('span.text-\\[12px\\].font-medium'))
    expect(cadence.length).toBeGreaterThan(0)
    for (const el of cadence) expect(el.className).not.toMatch(/text-muted\//)
  })

  it('draws the Telegram destination hint at full strength', async () => {
    renderWithProviders(<TelegramDestinationSelect value="user:1" onChange={() => {}} labelled />)
    const hint = await screen.findByText('Your private chat, or one of its topics. A topic shows up here after you send a message in it.')
    expect(hint.className).not.toMatch(/text-muted\//)
  })
})
