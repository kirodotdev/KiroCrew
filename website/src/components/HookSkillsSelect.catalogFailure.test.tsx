import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import HookSkillsSelect from './HookSkillsSelect'
import { api } from '../api/client'

vi.mock('../api/client', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, skills: vi.fn() } }
})

const NOTICE = /could not load the skill catalog/i

describe('HookSkillsSelect reports a skill catalog that failed to load', () => {
  beforeEach(() => {
    vi.mocked(api.skills).mockReset()
  })

  it('names the failure instead of an empty list', async () => {
    vi.mocked(api.skills).mockRejectedValue(new Error('gateway down'))
    renderWithProviders(<HookSkillsSelect selected={[]} onChange={vi.fn()} />)
    expect(await screen.findByText(NOTICE)).toBeInTheDocument()
  })

  it('names the failure beside the open dropdown, which can only list no skills', async () => {
    vi.mocked(api.skills).mockRejectedValue(new Error('gateway down'))
    const { queryClient } = renderWithProviders(<HookSkillsSelect selected={[]} onChange={vi.fn()} />)
    await waitFor(() => expect(queryClient.getQueryState(['skills'])?.status).toBe('error'))
    fireEvent.click(screen.getByRole('button', { name: /add skill/i }))
    expect(await screen.findByText(/no matching skills/i)).toBeInTheDocument()
    expect(await screen.findByText(NOTICE)).toBeInTheDocument()
  })

  it('keeps the open dropdown under the trigger when the notice pushes the trigger down', async () => {
    let fail: (e: Error) => void = () => {}
    vi.mocked(api.skills).mockImplementation(() => new Promise((_, reject) => { fail = reject }))
    renderWithProviders(<HookSkillsSelect selected={[]} onChange={vi.fn()} />)
    const trigger = screen.getByRole('button', { name: /add skill/i })
    let bottom = 132
    vi.spyOn(trigger, 'getBoundingClientRect').mockImplementation(() => ({
      top: bottom - 32, left: 40, bottom, right: 140, width: 100, height: 32, x: 40, y: bottom - 32, toJSON: () => ({}),
    }))
    fireEvent.click(trigger)
    const panel = (await screen.findByPlaceholderText(/filter/i)).closest('div.fixed') as HTMLElement
    expect(panel.style.top).toBe('136px')

    bottom = 180
    fail(new Error('gateway down'))
    expect(await screen.findByText(NOTICE)).toBeInTheDocument()
    await waitFor(() => expect(panel.style.top).toBe('184px'))
  })

  it('keeps the chips of already chosen skills next to the notice', async () => {
    vi.mocked(api.skills).mockRejectedValue(new Error('gateway down'))
    renderWithProviders(<HookSkillsSelect selected={['dev-fleet/pod-e2e']} onChange={vi.fn()} />)
    expect(await screen.findByText(NOTICE)).toBeInTheDocument()
    expect(screen.getByText('pod-e2e')).toBeInTheDocument()
  })

  it('shows no notice when the catalog loads, and the dropdown lists it', async () => {
    vi.mocked(api.skills).mockResolvedValue([{ key: 'dev-fleet/pod-e2e', name: 'pod-e2e' }] as never)
    renderWithProviders(<HookSkillsSelect selected={[]} onChange={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: /add skill/i }))
    expect(await screen.findByText('pod-e2e')).toBeInTheDocument()
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument()
  })

  it('shows no notice for an empty catalog that loaded', async () => {
    vi.mocked(api.skills).mockResolvedValue([] as never)
    const { queryClient } = renderWithProviders(<HookSkillsSelect selected={[]} onChange={vi.fn()} />)
    await waitFor(() => expect(queryClient.getQueryState(['skills'])?.status).toBe('success'))
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument()
  })
})
