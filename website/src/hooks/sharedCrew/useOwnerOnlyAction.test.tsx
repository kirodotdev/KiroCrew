import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, renderHook, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../api/client'
import OwnerOnly from '../../components/OwnerOnly'
import { useOwnerOnlyAction } from './useOwnerOnlyAction'

vi.unmock('./useOwnerOnlyAction')

vi.mock('../../api/client', () => ({
  api: { viewerOwnerOk: vi.fn(), viewerOwnerOnlyActions: vi.fn() },
}))

const ownerOk = vi.mocked(api.viewerOwnerOk)
const actions = vi.mocked(api.viewerOwnerOnlyActions)

const wrap = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

beforeEach(() => {
  ownerOk.mockReset().mockResolvedValue(false)
  actions.mockReset().mockResolvedValue(['bot.delete'])
})

describe('useOwnerOnlyAction', () => {
  it('holds only what the gateway lists for a teammate', async () => {
    const wrapper = wrap()
    const listed = renderHook(() => useOwnerOnlyAction('bot.delete'), { wrapper })
    const open = renderHook(() => useOwnerOnlyAction('session.delete'), { wrapper })
    await waitFor(() => expect(listed.result.current).toBe(true))
    await waitFor(() => expect(open.result.current).toBe(false))
  })

  it('asks nothing and holds nothing while there is nothing to hold', async () => {
    const { result } = renderHook(() => useOwnerOnlyAction('bot.delete', undefined, false), { wrapper: wrap() })
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(result.current).toBe(false)
    expect(ownerOk).not.toHaveBeenCalled()
    expect(actions).not.toHaveBeenCalled()
  })

  it.each([
    ['a gateway that lists nothing', () => actions.mockResolvedValue(null)],
    ['a failed read', () => actions.mockRejectedValue(new Error('down'))],
  ])('holds the action after %s', async (_name, arrange) => {
    arrange()
    const { result } = renderHook(() => useOwnerOnlyAction('bot.delete'), { wrapper: wrap() })
    await waitFor(() => expect(actions).toHaveBeenCalled())
    await waitFor(() => expect(result.current).toBe(true))
  })

  it.each([
    ['the gateway has not answered', () => ownerOk.mockReturnValue(new Promise(() => {}))],
    ['the read failed', () => ownerOk.mockRejectedValue(new Error('down'))],
  ])('holds the action while %s', async (_name, arrange) => {
    arrange()
    const { result } = renderHook(() => useOwnerOnlyAction('bot.delete'), { wrapper: wrap() })
    await waitFor(() => expect(ownerOk).toHaveBeenCalled())
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(result.current).toBe(true)
  })

  it.each([
    ['the owner', true],
    ['anyone on a gateway too old to say who the viewer is', null],
  ])('never holds anything for %s, nor asks for the list', async (_name, answer) => {
    ownerOk.mockResolvedValue(answer)
    const { result } = renderHook(() => useOwnerOnlyAction('bot.delete'), { wrapper: wrap() })
    await waitFor(() => expect(result.current).toBe(false))
    expect(actions).not.toHaveBeenCalled()
  })
})

describe('OwnerOnly', () => {
  it('turns every control off for a teammate, under one notice', async () => {
    render(<OwnerOnly action="bot.delete"><button type="button">Delete</button></OwnerOnly>, { wrapper: wrap() })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled())
    expect(await screen.findAllByTestId('owner-only-notice')).toHaveLength(1)
  })

  it('shows the owner the controls alone', async () => {
    ownerOk.mockResolvedValue(true)
    render(<OwnerOnly action="bot.delete"><button type="button">Delete</button></OwnerOnly>, { wrapper: wrap() })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled())
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
  })

  it('says the read failed, and never that the viewer is not the owner', async () => {
    ownerOk.mockRejectedValue(new Error('gateway unreachable'))
    render(<OwnerOnly action="bot.delete"><button type="button">Delete</button></OwnerOnly>, { wrapper: wrap() })
    expect(await screen.findByRole('alert')).toHaveTextContent('gateway unreachable')
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled()
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
    expect(screen.queryByRole('button', { name: /agent/i })).toBeNull()
  })

  it('offers the agent hand-off only where the host turns it on', async () => {
    ownerOk.mockRejectedValue(new Error('gateway unreachable'))
    render(<OwnerOnly action="bot.delete" askAgent><button type="button">Delete</button></OwnerOnly>, { wrapper: wrap() })
    await screen.findByRole('alert')
    expect(screen.getByRole('button', { name: /agent/i })).toBeEnabled()
  })
})
