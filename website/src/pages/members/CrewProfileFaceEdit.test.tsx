import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { CrewAvatarOverride } from '../../components/CrewAvatar'

/* The Profile card's face as the door to the Bot's avatar: click it, pick, and
 * Apply saves the Bot through `PUT /api/agents/{name}` with `avatar` alone.
 * The builder is stubbed: its own tiers are pinned in CrewAvatarBuilder.test;
 * here each tier's pick goes through this host's save. */

const api = vi.hoisted(() => ({
  kirocrewAgents: vi.fn(),
  updateKirocrewAgent: vi.fn(),
  uploadCrewAvatar: vi.fn(),
}))
vi.mock('../../api/client', () => ({ api }))

/** One button per tier; each applies the pick a real builder would hand over. */
const PICKS: Record<string, CrewAvatarOverride | null> = {
  icon: { kind: 'icon', pose: 'wave', bg: 'teal' },
  face: { kind: 'ghost', traits: { eyes: 'wink' } as never },
  picture: { kind: 'image', pendingData: 'data:image/png;base64,AAEC' },
  pack: { kind: 'pack', id: 'robots' },
  reset: null,
}
vi.mock('../../components/CrewAvatarBuilder', () => ({
  default: (p: {
    open: boolean
    value: CrewAvatarOverride | null
    applySaves?: { saving: boolean; error: string }
    onCancel: () => void
    onSave: (next: CrewAvatarOverride | null) => void
  }) => p.open ? (
    <div role="dialog" data-testid="builder-stub" data-value={JSON.stringify(p.value)}>
      {Object.entries(PICKS).map(([tier, pick]) => (
        <button key={tier} type="button" disabled={p.applySaves?.saving} onClick={() => p.onSave(pick)}>{`apply-${tier}`}</button>
      ))}
      <button type="button" disabled={p.applySaves?.saving} onClick={p.onCancel}>cancel</button>
      {p.applySaves?.error && <div data-testid="builder-error">{p.applySaves.error}</div>}
    </div>
  ) : null,
}))

import CrewProfileFaceEdit from './CrewProfileFaceEdit'

const stored = (avatar: unknown) => ({ agents: [{ name: 'oncall', avatar }, { name: 'other', avatar: {} }] })

function mount(enabled = true, onDraftChange?: (dirty: boolean, busy: boolean) => void) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  render(
    <QueryClientProvider client={client}>
      <CrewProfileFaceEdit enabled={enabled} name="oncall" size={84} onDraftChange={onDraftChange}>
        <span data-testid="face">face</span>
      </CrewProfileFaceEdit>
    </QueryClientProvider>,
  )
  return { invalidate }
}

/** The builder commits after the record read AND its `React.lazy` import, so
 *  the wait is bounded explicitly rather than by the 1s default. */
const BUILDER_OPEN_TIMEOUT_MS = 5000
const openBuilder = async () => {
  fireEvent.click(screen.getByRole('button', { name: 'Edit avatar' }))
  return screen.findByTestId('builder-stub', undefined, { timeout: BUILDER_OPEN_TIMEOUT_MS })
}

beforeEach(() => {
  api.kirocrewAgents.mockResolvedValue(stored({ kind: 'icon', pose: 'sit', bg: 'blue' }))
  api.updateKirocrewAgent.mockResolvedValue({ name: 'oncall' })
  api.uploadCrewAvatar.mockResolvedValue({ ok: true, staged: true, token: 'tok-1' })
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

describe('CrewProfileFaceEdit', () => {
  it('draws the face alone, with no door, when not enabled', () => {
    mount(false)
    expect(screen.getByTestId('face')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Edit avatar' })).toBeNull()
  })

  it('opens the builder on the stored record, read fresh', async () => {
    mount()
    const builder = await openBuilder()
    expect(api.kirocrewAgents).toHaveBeenCalledTimes(1)
    expect(JSON.parse(builder.dataset.value ?? 'null')).toEqual({ kind: 'icon', pose: 'sit', bg: 'blue' })
  })

  it('is a keyboard button with the "Edit avatar" name', async () => {
    mount()
    const door = screen.getByRole('button', { name: 'Edit avatar' })
    expect(door.tagName).toBe('BUTTON')
    door.focus()
    expect(document.activeElement).toBe(door)
  })

  it.each([
    ['icon', { kind: 'icon', pose: 'wave', bg: 'teal' }],
    ['face', { kind: 'ghost', traits: { eyes: 'wink' } }],
    ['pack', { kind: 'pack', id: 'robots' }],
    ['reset', null],
  ])('Apply on the %s tier saves the avatar alone and closes', async (tier, avatar) => {
    const { invalidate } = mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: `apply-${tier}` }))
    await waitFor(() => expect(screen.queryByTestId('builder-stub')).toBeNull())
    expect(api.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { avatar })
    expect(api.uploadCrewAvatar).not.toHaveBeenCalled()
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['kirocrew-agents'] })
  })

  it('Apply on the picture tier stages the upload, then promotes it', async () => {
    mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: 'apply-picture' }))
    await waitFor(() => expect(screen.queryByTestId('builder-stub')).toBeNull())
    expect(api.uploadCrewAvatar).toHaveBeenCalledWith('oncall', expect.any(Blob))
    expect(api.updateKirocrewAgent).toHaveBeenCalledWith('oncall', {
      avatar: { kind: 'image', promote: true, token: 'tok-1' },
    })
  })

  it('a failed upload shows the error, keeps the builder open and saves nothing', async () => {
    api.uploadCrewAvatar.mockResolvedValue({ ok: false, error: 'too big' })
    mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: 'apply-picture' }))
    expect((await screen.findByTestId('builder-error')).textContent).toBe('too big')
    expect(api.updateKirocrewAgent).not.toHaveBeenCalled()
  })

  it('a refused save shows the error and keeps the builder open', async () => {
    api.updateKirocrewAgent.mockResolvedValue({ error: 'Only the owner can do that' })
    const { invalidate } = mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: 'apply-icon' }))
    expect((await screen.findByTestId('builder-error')).textContent).toBe('Only the owner can do that')
    expect(screen.getByTestId('builder-stub')).toBeTruthy()
    expect(invalidate).not.toHaveBeenCalled()
  })

  it('a save that throws shows its message', async () => {
    api.updateKirocrewAgent.mockRejectedValue(new Error('HTTP 500'))
    mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: 'apply-pack' }))
    expect((await screen.findByTestId('builder-error')).textContent).toBe('HTTP 500')
  })

  it('holds the builder while the save is in flight', async () => {
    let finish: (v: unknown) => void = () => {}
    api.updateKirocrewAgent.mockReturnValue(new Promise(r => { finish = r }))
    mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: 'apply-icon' }))
    await waitFor(() => expect((screen.getByRole('button', { name: 'cancel' }) as HTMLButtonElement).disabled).toBe(true))
    finish({ name: 'oncall' })
    await waitFor(() => expect(screen.queryByTestId('builder-stub')).toBeNull())
  })

  it('tells the host while the builder holds a pick and while it saves', async () => {
    let finish: (v: unknown) => void = () => {}
    api.updateKirocrewAgent.mockReturnValue(new Promise(r => { finish = r }))
    const onDraftChange = vi.fn()
    mount(true, onDraftChange)
    await openBuilder()
    expect(onDraftChange).toHaveBeenLastCalledWith(true, false)
    fireEvent.click(screen.getByRole('button', { name: 'apply-icon' }))
    await waitFor(() => expect(onDraftChange).toHaveBeenLastCalledWith(true, true))
    finish({ name: 'oncall' })
    await waitFor(() => expect(onDraftChange).toHaveBeenLastCalledWith(false, false))
  })

  it('Cancel closes without saving', async () => {
    mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: 'cancel' }))
    expect(screen.queryByTestId('builder-stub')).toBeNull()
    expect(api.updateKirocrewAgent).not.toHaveBeenCalled()
    expect(api.uploadCrewAvatar).not.toHaveBeenCalled()
  })

  it('hands back the reaction keys the stored record keeps for its tier', async () => {
    api.kirocrewAgents.mockResolvedValue(stored({ kind: 'pack', id: 'cats', expressions: { done: 'happy' } }))
    mount()
    await openBuilder()
    fireEvent.click(screen.getByRole('button', { name: 'apply-pack' }))
    await waitFor(() => expect(api.updateKirocrewAgent).toHaveBeenCalled())
    expect(api.updateKirocrewAgent).toHaveBeenCalledWith('oncall', {
      avatar: { kind: 'pack', id: 'robots', expressions: { done: 'happy' } },
    })
  })

  it('a failed record read says so and opens nothing', async () => {
    api.kirocrewAgents.mockRejectedValue(new Error('offline'))
    mount()
    fireEvent.click(screen.getByRole('button', { name: 'Edit avatar' }))
    expect(await screen.findByTestId('crew-profile-face-read-error')).toBeTruthy()
    expect(screen.queryByTestId('builder-stub')).toBeNull()
  })
})
