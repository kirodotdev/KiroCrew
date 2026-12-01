/**
 * The follow-up close chip when the client's worker stamps and the server's close
 * disagree: the client still has sessions stamped with the conductor, so
 * `closeAskFor` expects a question and the chip does not arm, but the server's
 * close preview counts no workers and the setting is off, so the close itself asks
 * nothing. The chip must then arm, not close on that one click.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'

const chatConfig = vi.hoisted(() => ({ confirmCloseSession: false }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => chatConfig }))

const deleteSlot = vi.hoisted(() => vi.fn((key: string) => async () => ({ type: 'staleWorkers/deleteSlot/fulfilled', payload: key })))
vi.mock('../store/chatSlice', async (importOriginal) => {
  const real = await importOriginal<Record<string, unknown> & { deleteSlot: { fulfilled: unknown; rejected: unknown } }>()
  return {
    ...real,
    deleteSlot: Object.assign(deleteSlot, { fulfilled: real.deleteSlot.fulfilled, rejected: real.deleteSlot.rejected }),
  }
})

import FollowUpBar from '../components/FollowUpBar'
import { api } from '../api/client'
import { store } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { closeAskFor, closeSessionAsking } from '../hooks/useSessionActions'
import { stubAppConfirm } from './appConfirmStub'
import type { ChatSlot } from '../types'

const COND = 'stale-cond'
const CLOSE = { label: 'Done here' }
const row = (key: string, patch: Partial<ChatSlot> = {}) => ({ key, messages: 1, running: false, ...patch }) as ChatSlot

describe('close chip over stale worker stamps', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    deleteSlot.mockClear()
    chatConfig.confirmCloseSession = false
    store.dispatch(sseSlots([row(COND, { crew_mode_root: true }), row('stale-w1', { crew_root: COND })]))
    vi.spyOn(api, 'chatSlotClosePreview').mockResolvedValue({ workers: 0 })
  })

  it('runs onNoAsk instead of closing when the final decision asks nothing', async () => {
    const ask = stubAppConfirm(true)
    const onNoAsk = vi.fn()
    expect(closeAskFor(COND)).not.toBeNull()
    act(() => closeSessionAsking(store.dispatch, COND, onNoAsk))
    await waitFor(() => expect(onNoAsk).toHaveBeenCalledTimes(1))
    expect(deleteSlot).not.toHaveBeenCalled()
    expect(ask).not.toHaveBeenCalled()
  })

  it('arms on the first click and closes only on the second', async () => {
    stubAppConfirm(true)
    render(
      <FollowUpBar
        options={[]}
        picked={new Set()}
        onSelect={() => {}}
        action={CLOSE}
        onAction={(_action, armInstead) => closeSessionAsking(store.dispatch, COND, armInstead)}
        actionNeedsSecondClick={() => closeAskFor(COND) === null}
        actionScope={COND}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: /Done here/ }))
    const armed = await screen.findByRole('button', { name: /^Click again to close/ })
    expect(deleteSlot).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(armed) })
    await waitFor(() => expect(deleteSlot).toHaveBeenCalledWith(COND))
    expect(deleteSlot).toHaveBeenCalledTimes(1)
  })
})
