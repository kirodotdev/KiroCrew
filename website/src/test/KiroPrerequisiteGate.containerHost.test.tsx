/**
 * KiroPrerequisiteGate in a container whose host restricts user namespaces: the
 * fix is a profile on that host, so the screen gives it in place of
 * `kirocrew service install`.
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import KiroPrerequisiteGate from '../components/KiroPrerequisiteGate'
import { renderWithProviders } from './helpers'

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: {
    kiroPrerequisite: vi.fn(),
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: { acp_backend: 'kiro' } }),
    acpBackends: vi.fn().mockResolvedValue({ backends: [] }),
  },
}))

vi.mock('../providers/adapters/acp', () => ({ clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn() }))

import { api } from '../api/client'
import { status } from './KiroPrerequisiteGateTestUtils'

const dockerGuide = readFileSync(join(process.cwd(), '../docs/guides/docker.md'), 'utf8')

it('gives the host profile of the Docker guide, never service install', async () => {
  vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
    installed: true,
    sandbox_unavailable: true,
    sandbox_failure_kind: 'no_backend',
    sandbox_detail: 'unshare(CLONE_NEWNS) failed with errno 1 (EPERM)',
    sandbox_remedy: 'container_apparmor_userns',
  }))

  renderWithProviders(
    <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
  )

  expect(await screen.findByText('How to fix')).toBeInTheDocument()
  expect(screen.queryByText('kirocrew service install')).not.toBeInTheDocument()
  expect(screen.queryByText(/provides no OS-level sandbox/)).not.toBeInTheDocument()
  // What a reader pastes is what the Docker guide documents.
  const profile = screen.getByText(/apparmor_parser -r/).textContent ?? ''
  expect(profile).toContain('profile kirocrew-docker')
  expect(dockerGuide).toContain(profile)
  const startBlock = screen.getByText(/--security-opt apparmor=kirocrew-docker/)
  // The download address is wider than the block: it wraps, so none of it is hidden.
  expect(startBlock).toHaveClass('whitespace-pre-wrap', '[overflow-wrap:anywhere]')
  const start = startBlock.textContent ?? ''
  expect(dockerGuide).toContain(start)
  // A failed download or rename stops the chain while the old container still runs.
  expect(start.replace(/ \\\n\s+/g, ' ').split('\n').map(step => step.replace(/^((?:docker )?\w+).*?( &&)?$/, '$1$2')))
    .toEqual(['curl &&', 'docker rename &&', 'docker stop &&', 'docker run'])
  // The volumes come from the old container, whatever their names are, and it is kept.
  expect(start).toContain('--volumes-from kirocrew-old')
  expect(start).not.toMatch(/ -v /)
  // Compose names its volume after the project, so it keeps its own way to start.
  expect(screen.getByText('docker compose up -d', { selector: 'button code' })).toBeInTheDocument()
  expect(screen.getByText('- apparmor:kirocrew-docker')).toBeInTheDocument()
  expect(dockerGuide).toContain('`- apparmor:kirocrew-docker`')
  const href = screen.getByRole('link', { name: /Docker guide/ }).getAttribute('href') ?? ''
  expect(href).toMatch(/docs\/guides\/docker\.md#hosts-that-restrict-user-namespaces$/)
  expect(dockerGuide).toContain('#### Hosts that restrict user namespaces')
})
