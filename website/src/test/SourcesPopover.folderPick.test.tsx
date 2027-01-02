import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useState } from 'react'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createConnectedTestStore } from './helpers'

const mocks = vi.hoisted(() => ({ installApp: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
  }),
}))
vi.mock('../rum', () => ({ recordEvent: vi.fn() }))
vi.mock('../components/RegistryManager', () => ({ default: () => <div /> }))

import SourcesPopover from '../components/appstore/SourcesPopover'

const setBridge = (bridge: unknown) => {
  ;(window as { folderPickAPI?: unknown }).folderPickAPI = bridge
}

function visit(onError = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const view = render(
    <Provider store={createConnectedTestStore()}><QueryClientProvider client={qc}>
      <SourcesPopover open onOpenChange={() => {}} onError={onError} />
    </QueryClientProvider></Provider>,
  )
  return { ...view, onError }
}
const box = () => screen.getByRole<HTMLInputElement>('textbox', { name: 'App directory path' })
const chooser = () => screen.findByRole('button', { name: 'Choose folder' })

beforeEach(() => {
  vi.clearAllMocks()
  mocks.installApp.mockResolvedValue({ name: 'notes' })
})
afterEach(() => {
  delete (window as { folderPickAPI?: unknown }).folderPickAPI
})

function ControlledSources() {
  const [open, setOpen] = useState(true)
  return <SourcesPopover open={open} onOpenChange={setOpen} onError={() => {}} />
}

describe('the folder button in Install from Path', () => {
  it('is not a button without the desktop bridge', async () => {
    visit()
    await waitFor(() => expect(box()).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Choose folder' })).toBeNull()
  })

  it('is not a button when the shell says this window cannot pick here', async () => {
    const available = vi.fn().mockResolvedValue(false)
    setBridge({ available, pick: vi.fn() })
    visit()
    await waitFor(() => expect(available).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByRole('button', { name: 'Choose folder' })).toBeNull()
  })

  it('fills the box with the picked folder, keeps it as the draft and installs only on Install', async () => {
    const pick = vi.fn().mockResolvedValue('/Users/me/apps/notes')
    setBridge({ available: vi.fn().mockResolvedValue(true), pick })
    const first = visit()
    fireEvent.change(box(), { target: { value: '/Users/me/apps' } })

    fireEvent.click(await chooser())
    await waitFor(() => expect(box()).toHaveValue('/Users/me/apps/notes'))
    expect(pick).toHaveBeenCalledWith('/Users/me/apps')
    expect(box()).toHaveFocus()
    expect(mocks.installApp).not.toHaveBeenCalled()
    first.unmount()

    visit()
    expect(box()).toHaveValue('/Users/me/apps/notes')
    fireEvent.keyDown(box(), { key: 'Enter' })
    await waitFor(() => expect(mocks.installApp).toHaveBeenCalledWith('/Users/me/apps/notes'))
  })

  it('leaves the box alone on cancel and says to type the path when the chooser cannot open', async () => {
    const pick = vi.fn().mockResolvedValueOnce(null).mockRejectedValueOnce(new Error('dialog failed'))
    setBridge({ available: vi.fn().mockResolvedValue(true), pick })
    visit()
    fireEvent.change(box(), { target: { value: '/typed/path' } })

    fireEvent.click(await chooser())
    await waitFor(() => expect(pick).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Choose folder' })).toBeEnabled())
    expect(box()).toHaveValue('/typed/path')
    expect(screen.queryByText('The folder chooser could not open. Type the path instead.')).toBeNull()

    fireEvent.click(await chooser())
    expect(await screen.findByText('The folder chooser could not open. Type the path instead.')).toBeInTheDocument()
    expect(box()).toHaveValue('/typed/path')

    fireEvent.change(box(), { target: { value: '/typed/other' } })
    expect(screen.queryByText('The folder chooser could not open. Type the path instead.')).toBeNull()
  })

  it('ignores presses while the chooser is open and keeps keyboard focus for a retry', async () => {
    let answer: (path: string | null) => void = () => {}
    const pick = vi.fn(() => new Promise<string | null>(ok => { answer = ok }))
    setBridge({ available: vi.fn().mockResolvedValue(true), pick })
    visit()

    const button = await chooser()
    button.focus()
    fireEvent.click(button)
    await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'))
    expect(button).toBeEnabled()
    expect(button).toHaveFocus()
    fireEvent.click(button)
    expect(pick).toHaveBeenCalledTimes(1)

    await act(async () => answer(null))
    expect(button).not.toHaveAttribute('aria-disabled')
    expect(button).toHaveFocus()
    fireEvent.click(button)
    await waitFor(() => expect(pick).toHaveBeenCalledTimes(2))
  })

  it('drops an earlier chooser failure when the popover opens again', async () => {
    setBridge({ available: vi.fn().mockResolvedValue(true), pick: vi.fn().mockRejectedValue(new Error('dialog failed')) })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    const view = render(
      <Provider store={createConnectedTestStore()}><QueryClientProvider client={qc}>
        <ControlledSources />
      </QueryClientProvider></Provider>,
    )
    fireEvent.change(box(), { target: { value: '/Users/me/apps/notes' } })
    fireEvent.click(await chooser())
    expect(await screen.findByText('The folder chooser could not open. Type the path instead.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Install' }))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'App directory path' })).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: 'Manage app sources' }))
    await waitFor(() => expect(box()).toBeInTheDocument())
    expect(screen.queryByText('The folder chooser could not open. Type the path instead.')).toBeNull()
    view.unmount()
  })

  it('keeps a folder picked while an earlier install runs', async () => {
    let finish: (_: { name: string }) => void = () => {}
    mocks.installApp.mockImplementation(() => new Promise(ok => { finish = ok }))
    setBridge({ available: vi.fn().mockResolvedValue(true), pick: vi.fn().mockResolvedValue('/Users/me/apps/todo') })
    visit()
    fireEvent.change(box(), { target: { value: '/Users/me/apps/notes' } })
    fireEvent.click(screen.getByRole('button', { name: 'Install' }))
    await waitFor(() => expect(mocks.installApp).toHaveBeenCalledWith('/Users/me/apps/notes'))

    fireEvent.click(await chooser())
    await waitFor(() => expect(box()).toHaveValue('/Users/me/apps/todo'))
    await act(async () => finish({ name: 'notes' }))
    expect(box()).toHaveValue('/Users/me/apps/todo')
  })

  it('keeps a folder picked after an earlier install closed the popover', async () => {
    let finish: (_: { name: string }) => void = () => {}
    mocks.installApp.mockImplementation(() => new Promise(ok => { finish = ok }))
    let answer: (path: string | null) => void = () => {}
    setBridge({ available: vi.fn().mockResolvedValue(true), pick: vi.fn(() => new Promise<string | null>(ok => { answer = ok })) })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    const view = render(
      <Provider store={createConnectedTestStore()}><QueryClientProvider client={qc}>
        <ControlledSources />
      </QueryClientProvider></Provider>,
    )
    fireEvent.change(box(), { target: { value: '/Users/me/apps/notes' } })
    fireEvent.click(screen.getByRole('button', { name: 'Install' }))
    await waitFor(() => expect(mocks.installApp).toHaveBeenCalledWith('/Users/me/apps/notes'))
    fireEvent.click(await chooser())

    await act(async () => finish({ name: 'notes' }))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'App directory path' })).toBeNull())
    await act(async () => answer('/Users/me/apps/todo'))
    view.unmount()

    visit()
    await chooser()
    expect(box()).toHaveValue('/Users/me/apps/todo')
  })

  it('keeps a folder picked while an earlier install runs and then fails', async () => {
    let fail: (_: Error) => void = () => {}
    mocks.installApp.mockImplementation(() => new Promise((_, no) => { fail = no }))
    setBridge({ available: vi.fn().mockResolvedValue(true), pick: vi.fn().mockResolvedValue('/Users/me/apps/todo') })
    const first = visit()
    fireEvent.change(box(), { target: { value: '/Users/me/apps/notes' } })
    fireEvent.click(screen.getByRole('button', { name: 'Install' }))
    await waitFor(() => expect(mocks.installApp).toHaveBeenCalledWith('/Users/me/apps/notes'))

    fireEvent.click(await chooser())
    await waitFor(() => expect(box()).toHaveValue('/Users/me/apps/todo'))
    await act(async () => fail(new Error('no manifest')))
    await waitFor(() => expect(first.onError).toHaveBeenCalledWith('no manifest'))
    first.unmount()

    visit()
    await chooser()
    expect(box()).toHaveValue('/Users/me/apps/todo')
  })
})
