/**
 * `useUpdateFlow().changelogSettled`: the app release-notes dialog waits for the
 * host's What's new to decide, so the flag must be set on every branch of that
 * decision, a failed fetch included, or the app dialog would wait the whole load.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { createConnectedTestStore, createTestStore, renderWithProviders } from './helpers'
import { api } from '../api/client'
import { useUpdateFlow } from '../shell/updates/updateFlow'
import type { RootState } from '../store'

function Probe() {
  const flow = useUpdateFlow()
  return <div data-testid="probe">{`${flow.changelogSettled}:${flow.showChangelog}`}</div>
}

const store = () => createConnectedTestStore({
  dashboard: { status: { version: '0.3.0' } } as unknown as RootState['dashboard'],
})
const probe = () => screen.getByTestId('probe').textContent

let changelog: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  changelog = vi.spyOn(api, 'changelog').mockResolvedValue({ content: '## [0.3.0]\n- new\n' })
})

describe('changelogSettled', () => {
  it('is unsettled until the running version is known', () => {
    renderWithProviders(<Probe />, { store: createTestStore() })
    expect(probe()).toBe('false:false')
    expect(changelog).not.toHaveBeenCalled()
  })

  it('settles at once when this version was already seen', async () => {
    localStorage.setItem('mc-last-version', '0.3.0')
    renderWithProviders(<Probe />, { store: store() })
    await waitFor(() => expect(probe()).toBe('true:false'))
    expect(changelog).not.toHaveBeenCalled()
  })

  it('settles at once on a first visit', async () => {
    renderWithProviders(<Probe />, { store: store() })
    await waitFor(() => expect(probe()).toBe('true:false'))
  })

  it('settles with What’s new open when this load owes it', async () => {
    localStorage.setItem('mc-last-version', '0.2.0')
    renderWithProviders(<Probe />, { store: store() })
    await waitFor(() => expect(probe()).toBe('true:true'))
  })

  it('settles with nothing to show when no section qualifies', async () => {
    localStorage.setItem('mc-last-version', '0.2.0')
    changelog.mockResolvedValue({ content: '## [0.1.0]\n- old\n' })
    renderWithProviders(<Probe />, { store: store() })
    await waitFor(() => expect(probe()).toBe('true:false'))
  })

  it('settles when the fetch fails', async () => {
    localStorage.setItem('mc-last-version', '0.2.0')
    changelog.mockRejectedValue(new Error('offline'))
    renderWithProviders(<Probe />, { store: store() })
    await waitFor(() => expect(probe()).toBe('true:false'))
    expect(localStorage.getItem('mc-last-version')).toBe('0.2.0')
  })
})
