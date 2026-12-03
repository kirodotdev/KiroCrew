/**
 * A follow-up card's start that the gateway refuses names the refusal: the
 * server's reason goes ahead of the card's recovery text, and the rejection
 * reaches the browser console. Covers the create itself refused, the
 * project scoping refused (which deletes the new session), and the switch to
 * the new session refused.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

const mocks = vi.hoisted(() => ({
  createChatSlot: vi.fn(), chatSlotProject: vi.fn(), deleteChatSlot: vi.fn(), dashboardConfig: vi.fn(), chatSlotDetail: vi.fn(),
}))
vi.mock('../api/client', async () => {
  const { ApiError } = await import('../api/apiError')
  return {
    SEARCH_MIN_CHARS: 2,
    ApiError,
    api: new Proxy(mocks as Record<string, unknown>, {
      get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
    }),
  }
})

import { store } from '../store'
import { ApiError } from '../api/apiError'
import { useOpenFollowupSession } from '../pages/useChatPageSlotSwitches'

const FAIL = {
  notCreated: 'The new chat could not be opened. Press the button again to retry.',
  noSession: 'no session', notSent: 'not sent', notSentKept: 'kept', unconfirmed: 'unconfirmed', notOpened: 'not opened', notFocused: 'not focused',
}
const item = { title: 't', description: 'd', prompt: 'do the thing' }

function wrapper({ children }: { children: ReactNode }) {
  return <Provider store={store}>{children}</Provider>
}

function start() {
  const { result } = renderHook(() => useOpenFollowupSession({
    dispatch: store.dispatch, send: vi.fn(), setActionError: vi.fn(),
  }), { wrapper })
  return result.current.openFollowupSession(item, {
    project: '/workspace/project', originSlot: null, originTs: undefined, originIndex: 0,
    mode: 'prefill', started: 'started', fail: FAIL,
  })
}

let warn: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  mocks.dashboardConfig.mockResolvedValue({})
  mocks.deleteChatSlot.mockResolvedValue({})
  warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
})
afterEach(() => {
  warn.mockRestore()
  vi.clearAllMocks()
})

describe('follow-up Start in new chat refused', () => {
  it('names the create refusal ahead of the retry text and logs it', async () => {
    mocks.createChatSlot.mockRejectedValue(new ApiError(409, 'SERVER REASON: the create was refused'))

    await expect(start()).rejects.toThrow(`SERVER REASON: the create was refused. ${FAIL.notCreated}`)
    expect(warn).toHaveBeenCalledWith('[followup] new session not created:', expect.objectContaining({ message: 'SERVER REASON: the create was refused' }))
  })

  it('names the project refusal after deleting the new session', async () => {
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-followup-new', incarnation: 1, title: 'x' })
    mocks.chatSlotProject.mockRejectedValue(new ApiError(400, 'Not a directory'))

    await expect(start()).rejects.toThrow(`Not a directory. ${FAIL.notCreated}`)
    expect(mocks.deleteChatSlot).toHaveBeenCalledWith('chat-followup-new', 1)
    expect(warn).toHaveBeenCalledTimes(1)
  })

  it('names the switch refusal ahead of the not-opened text and logs it', async () => {
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-followup-switch', incarnation: 1, title: 'x' })
    mocks.chatSlotProject.mockResolvedValue({})
    mocks.chatSlotDetail.mockRejectedValue(new ApiError(503, 'SERVER REASON: the switch was refused'))

    await expect(start()).rejects.toThrow(`SERVER REASON: the switch was refused. ${FAIL.notOpened}`)
    expect(warn).toHaveBeenCalledWith('[followup] new session not opened:', expect.anything())
  })

  it('keeps the card text alone when the rejection has no message', async () => {
    mocks.createChatSlot.mockRejectedValue(new Error(''))

    await expect(start()).rejects.toThrow(new Error(FAIL.notCreated))
  })
})
