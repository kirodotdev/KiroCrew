import { describe, it, expect, vi } from 'vitest'
import { screen, waitFor, act, fireEvent } from '@testing-library/react'
import { onlineManager } from '@tanstack/react-query'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import MemoryDocCard from '../pages/overview/MemoryDocCard'

// The card sends the text it loaded as the Save's `base`, so the gateway can refuse
// a draft started from an older copy. `read` and `write` are the card's own props:
// each test hands it the reads it should see and reads back what its Save sent.
const REFUSED = 'This document changed after it was opened here, so nothing was saved.'
function mount(first: string) {
  const read = vi.fn<(store?: string) => Promise<{ content?: string }>>().mockResolvedValue({ content: first })
  const write = vi.fn<(content: string, store?: string, base?: string) => Promise<unknown>>().mockResolvedValue({ ok: true })
  const view = renderWithProviders(
    <MemoryDocCard docKey="preferences" store="" title="Preferences" rows={4} placeholder="" read={read} write={write} />,
  )
  const box = () => screen.getByRole('textbox', { name: 'Preferences' })
  const type = (value: string) => fireEvent.change(box(), { target: { value } })
  const ready = () => waitFor(() => expect(screen.getByRole('button', { name: /^Saved?$/ })).toBeEnabled())
  const save = async () => { await ready(); fireEvent.click(screen.getByRole('button', { name: /^Saved?$/ })) }
  const backgroundRead = async (content: string) => {
    read.mockResolvedValue({ content })
    await act(async () => { await view.queryClient.refetchQueries({ queryKey: ['memory-doc', 'preferences', ''] }) })
  }
  return { read, write, box, type, ready, save, backgroundRead }
}

describe('MemoryDocCard sends the loaded text as the base of its Save', () => {
  it('keeps the base of a draft when a later read brings a newer text', async () => {
    const card = mount('loaded text')
    await card.ready()
    card.type('loaded text, my edit')
    await card.backgroundRead('loaded text, their edit')
    card.write.mockRejectedValue(Object.assign(new Error(REFUSED), { status: 409 }))
    await card.save()
    await waitFor(() => expect(card.write).toHaveBeenCalledWith('loaded text, my edit', undefined, 'loaded text'))
    // The refused Save says why and gives the box back with what the user typed.
    expect(await screen.findByText(REFUSED)).toBeInTheDocument()
    expect(card.box()).toHaveValue('loaded text, my edit')
    expect(card.box()).not.toHaveAttribute('readonly')
  })

  it('takes no typing while its Save is in flight, and starts the next draft from the text on screen', async () => {
    const card = mount('loaded text')
    await card.ready()
    let finishSave!: (value: unknown) => void
    card.write.mockImplementationOnce(() => new Promise(resolve => { finishSave = resolve }))
    card.type('first edit')
    await card.save()
    await waitFor(() => expect(card.write).toHaveBeenCalledWith('first edit', undefined, 'loaded text'))
    // A slow Save: the box shows it is busy, keeps focus and accepts no key, so no
    // draft outlives the Save and no key the box took is dropped.
    expect(card.box()).toHaveAttribute('readonly')
    expect(card.box()).toHaveAttribute('aria-busy', 'true')
    expect(screen.getByRole('button', { name: 'Saving…' })).toHaveAttribute('aria-busy', 'true')
    await userEvent.type(card.box(), ' and more')
    expect(card.box()).toHaveValue('first edit')
    expect(card.box()).toHaveFocus()
    // The gateway stores its own form of the text, and another writer adds a line.
    card.read.mockResolvedValue({ content: 'first edit\n- their line\n' })
    await act(async () => { finishSave({ ok: true }) })
    await waitFor(() => expect(card.box()).toHaveValue('first edit\n- their line\n'))
    await card.ready()
    expect(card.box()).toHaveFocus()
    expect(card.box()).not.toHaveAttribute('readonly')
    card.type('second edit')
    await card.save()
    await waitFor(() => expect(card.write).toHaveBeenLastCalledWith('second edit', undefined, 'first edit\n- their line\n'))
  })

  it('saves and reads back while the browser reports itself offline', async () => {
    const card = mount('loaded text')
    await card.ready()
    onlineManager.setOnline(false)
    try {
      card.type('offline edit')
      // The read after the Save runs too, so the next draft starts from the stored text.
      card.read.mockResolvedValue({ content: 'offline edit\n' })
      await card.save()
      await waitFor(() => expect(card.write).toHaveBeenCalledWith('offline edit', undefined, 'loaded text'))
      await waitFor(() => expect(card.box()).toHaveValue('offline edit\n'))
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it('reads again on a reconnect only after a failed read, and keeps the draft and its base', async () => {
    const card = mount('loaded text')
    const reconnect = () => act(async () => { onlineManager.setOnline(false); onlineManager.setOnline(true) })
    await card.ready()
    card.type('my edit')
    await reconnect()
    expect(card.read).toHaveBeenCalledTimes(1)
    card.read.mockRejectedValueOnce(Object.assign(new Error('gateway unreachable'), { status: 403 }))
    await card.backgroundRead('newer text')
    expect(await screen.findByText('gateway unreachable')).toBeInTheDocument()
    await reconnect()
    await card.ready()
    expect(card.read).toHaveBeenCalledTimes(3)
    card.write.mockImplementationOnce(() => new Promise(() => {}))
    await card.save()
    await reconnect()
    expect(card.read).toHaveBeenCalledTimes(3)
    expect(card.box()).toHaveValue('my edit')
    await waitFor(() => expect(card.write).toHaveBeenCalledWith('my edit', undefined, 'loaded text'))
  })
})
