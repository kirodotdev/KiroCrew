/**
 * The update dialogs decide their own opening, so they tell the shell whether
 * they are on screen (`onOpenChange`); the app release-notes dialog waits behind
 * them. Unmounting reports them closed.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import UpdateModal from '../components/UpdateModal'

afterEach(() => { delete (window as unknown as { updateAPI?: unknown }).updateAPI })

describe('UpdateModal onOpenChange', () => {
  it('reports open while the ready dialog shows, and closed once it unmounts', async () => {
    ;(window as unknown as { updateAPI?: object }).updateAPI = { armsOnQuit: true, install: vi.fn().mockResolvedValue(undefined) }
    const onOpenChange = vi.fn()
    const view = renderWithProviders(<UpdateModal onOpenChange={onOpenChange} />)
    await waitFor(() => expect(onOpenChange).toHaveBeenLastCalledWith(false))
    await act(async () => { view.queryClient.setQueryData(['update-state'], { state: 'downloaded', version: '9.9.9' }) })
    await screen.findByRole('dialog', undefined, { timeout: 5000 })
    expect(onOpenChange).toHaveBeenLastCalledWith(true)
    view.unmount()
    expect(onOpenChange).toHaveBeenLastCalledWith(false)
  })

  it('reports closed while held, though an update is ready', async () => {
    ;(window as unknown as { updateAPI?: object }).updateAPI = { armsOnQuit: true, install: vi.fn().mockResolvedValue(undefined) }
    const onOpenChange = vi.fn()
    const view = renderWithProviders(<UpdateModal held onOpenChange={onOpenChange} />)
    await act(async () => { view.queryClient.setQueryData(['update-state'], { state: 'downloaded', version: '9.9.9' }) })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(onOpenChange).not.toHaveBeenCalledWith(true)
  })
})
