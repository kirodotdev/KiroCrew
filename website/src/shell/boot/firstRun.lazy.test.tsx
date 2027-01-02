/**
 * The first-run chapters load on first use: a load that owes no chapter never
 * imports them, and the first chapter that opens does. The host still forgets
 * a finished tour's progress.
 */
import { act, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import { FirstRunChapters, useFirstRunChapters } from './firstRun'

const loaded = vi.hoisted(() => ({ imports: 0 }))
// Counts each call of the chunk's import, the moment a mount asks for it.
vi.mock('../../lib/freshChunkImport', () => ({
  freshChunkImport: <M,>(importChunk: () => Promise<M>) => () => {
    loaded.imports += 1
    return importChunk()
  },
}))
vi.mock('./FirstRunChapters', () => ({
  default: ({ firstRun }: { firstRun: { showAgentImport: boolean } }) => (
    <div data-testid="chapters" data-import={String(firstRun.showAgentImport)} />
  ),
}))

const markOnboarded = vi.fn()

function Host({ importOnboarded, onboarded }: { importOnboarded: boolean; onboarded: boolean }) {
  const firstRun = useFirstRunChapters({ onboarded, importOnboarded, themeBootReady: true, markOnboarded })
  return <FirstRunChapters firstRun={firstRun} onboarded={onboarded} markOnboarded={markOnboarded} markImportOnboarded={vi.fn()} />
}

describe('first-run chapters load on first use', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('mc-onboarded', '1')
  })

  it('imports nothing for an onboarded load, and loads the chapters once one opens', async () => {
    renderWithProviders(<Host importOnboarded onboarded />)
    // Flushes the mount's effects; a mount that asked for the chunk has counted by now.
    await act(async () => {})
    expect(screen.queryByTestId('chapters')).toBeNull()
    expect(loaded.imports).toBe(0)

    act(() => { window.dispatchEvent(new CustomEvent('mc-start-import', { detail: {} })) })
    // Waits across the lazy import of the chapters.
    const chapters = await screen.findByTestId('chapters', {}, { timeout: 5000 })
    expect(chapters).toHaveAttribute('data-import', 'true')
    expect(loaded.imports).toBe(1)
  })

  it('forgets a first run\'s progress once onboarded, with the flow not loaded', () => {
    localStorage.setItem('mc-onboarding-step', '3')
    sessionStorage.setItem('mc-onboarding-step', '3')
    sessionStorage.setItem('mc-onboarding-profile', '{"role":"developer"}')
    renderWithProviders(<Host importOnboarded onboarded />)
    expect(screen.queryByTestId('chapters')).toBeNull()
    expect(localStorage.getItem('mc-onboarding-step')).toBeNull()
    expect(sessionStorage.getItem('mc-onboarding-step')).toBeNull()
    expect(sessionStorage.getItem('mc-onboarding-profile')).toBeNull()
  })
})
