/**
 * The app page's Bot memory control reads the stored choice and saves a change at once.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getAppBotMemory: vi.fn(),
  setAppBotMemory: vi.fn(),
}))
vi.mock('../api/client', () => ({ api }))

import AppDetailBotMemory from './AppDetailBotMemory'
import { i18nT } from '../i18n/t'

function renderIt() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><AppDetailBotMemory appName="bridge" /></QueryClientProvider>)
  return within(screen.getByTestId('app-bot-memory-choice'))
}

beforeEach(() => {
  vi.resetAllMocks()
  // The gateway's stored value: a save changes what the next read answers.
  let stored = 'read'
  api.getAppBotMemory.mockImplementation(async () => ({ memory: stored }))
  api.setAppBotMemory.mockImplementation(async (_name: string, memory: string) => { stored = memory; return { memory } })
})

describe('AppDetailBotMemory', () => {
  it('shows the stored choice and saves read and write, then read again', async () => {
    const choice = renderIt()
    const read = await choice.findByRole('radio', { name: i18nT('components.appstore.botMemoryChoice.read') })
    const readWrite = choice.getByRole('radio', { name: i18nT('components.appstore.botMemoryChoice.read_write') })
    await waitFor(() => expect((read as HTMLInputElement).checked).toBe(true))
    fireEvent.click(readWrite)
    await waitFor(() => expect(api.setAppBotMemory).toHaveBeenCalledWith('bridge', 'read_write'))
    await waitFor(() => expect((readWrite as HTMLInputElement).checked).toBe(true))
    expect(await screen.findByRole('status')).toHaveTextContent(i18nT('components.appstore.botMemoryChoice.saved'))
    fireEvent.click(read)
    await waitFor(() => expect(api.setAppBotMemory).toHaveBeenLastCalledWith('bridge', 'read'))
  })

  it('keeps the stored choice and says why when a save fails', async () => {
    api.setAppBotMemory.mockRejectedValue(new Error('Bot memory was not saved'))
    const choice = renderIt()
    const readWrite = await choice.findByRole('radio', { name: i18nT('components.appstore.botMemoryChoice.read_write') })
    await waitFor(() => expect(readWrite).not.toBeDisabled())
    fireEvent.click(readWrite)
    expect(await screen.findByText('Bot memory was not saved')).toBeInTheDocument()
    expect((readWrite as HTMLInputElement).checked).toBe(false)
  })

  it('shows no choice as holding while the setting cannot be read', async () => {
    api.getAppBotMemory.mockRejectedValue(new Error('Bot memory could not be read'))
    const choice = renderIt()
    expect(await screen.findByText('Bot memory could not be read')).toBeInTheDocument()
    for (const radio of choice.getAllByRole('radio') as HTMLInputElement[]) expect(radio.checked).toBe(false)
  })
})
