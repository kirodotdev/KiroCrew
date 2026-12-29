// The setup guide's auto-cleanup step offers a command to copy and paste into a
// shell. The gateway builds the same command with Python's shlex.join for the
// reaper refusal, so the page must quote the profile and region the same way:
// a value with a space or `;` has to reach install-reaper.sh as one argument,
// and the two places must never print different commands.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import ArtifactDeployPage from '../pages/ArtifactDeployPage'

function installFetch(defaultProfile: string) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const u = String(url)
    const ok = (data: unknown) => ({
      ok: true, status: 200, json: async () => data,
      text: async () => JSON.stringify(data), headers: { get: () => null },
    }) as unknown as Response
    if (u.startsWith('/api/artifacts')) return ok({ artifacts: [] })
    if (u.endsWith('/list')) return ok({ sites: [], configured: true })
    if (u.endsWith('/pending')) return ok({ pending: [] })
    if (u.includes('/profiles')) {
      return ok({
        profiles: [{ name: defaultProfile, region: 'us-west-2', account: '1', verified_at: '', note: '' }],
        default: defaultProfile, available: [],
      })
    }
    return ok({ profile: defaultProfile, region: 'us-west-2', reaperInstallScript: '/s/install-reaper.sh' })
  }))
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter><ArtifactDeployPage /></MemoryRouter>
    </QueryClientProvider>,
  )
}

async function cleanupCommandFor(region: string): Promise<string> {
  fireEvent.click(await screen.findByRole('button', { name: /New profile/ }))
  fireEvent.change(screen.getByLabelText('Region'), { target: { value: region } })
  const code = (await screen.findAllByText(/install-reaper\.sh --profile/, { selector: 'code' }))
  expect(code).toHaveLength(1)
  return code[0].textContent ?? ''
}

describe('Artifact Deploy: the auto-cleanup command in the setup guide', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('quotes a profile and region that carry shell syntax as shlex.join does', async () => {
    installFetch('my prof')
    renderPage()
    await screen.findByText('my prof')
    // python3 -c "import shlex; print(shlex.join(['/s/install-reaper.sh',
    //   '--profile', 'my prof', '--region', 'us-east-1;x']))"
    expect(await cleanupCommandFor('us-east-1;x'))
      .toBe("/s/install-reaper.sh --profile 'my prof' --region 'us-east-1;x'")
  })

  it('leaves plain words bare, so the common command reads as typed', async () => {
    installFetch('default')
    renderPage()
    await screen.findByText('default')
    expect(await cleanupCommandFor('us-east-1'))
      .toBe('/s/install-reaper.sh --profile default --region us-east-1')
  })

  it('quotes the region the profile form will save, not the raw keystrokes', async () => {
    installFetch('default')
    renderPage()
    await screen.findByText('default')
    // The form saves `npRegion.trim() || 'us-west-2'`; the command follows it.
    expect(await cleanupCommandFor('  eu-central-1  '))
      .toBe('/s/install-reaper.sh --profile default --region eu-central-1')
    fireEvent.change(screen.getByLabelText('Region'), { target: { value: '   ' } })
    expect(screen.getByText(/install-reaper\.sh --profile/, { selector: 'code' }).textContent)
      .toBe('/s/install-reaper.sh --profile default --region us-west-2')
  })
})
