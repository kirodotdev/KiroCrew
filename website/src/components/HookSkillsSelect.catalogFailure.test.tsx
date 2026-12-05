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
