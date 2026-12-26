import { describe, expect, it } from 'vitest'

import { ApiError } from '../api/client'
import { agentSwitchErrorNotice, agentSwitchFailureMessage, agentSwitchFailureNotice, isCrewModeLockedError, isMemberNeedsNewChatError, isTurnInFlightError } from '../utils/agentSwitchFeedback'
import chatReducer, { setAgentSwitchNotice } from '../store/chatSlice'

/** The gateway's real refusal shape for a mid-turn switch (chat_handlers.py). */
const turnInFlight409 = () => new ApiError(
  409,
  'a turn is in flight',
  JSON.stringify({ error: 'a turn is in flight', code: 'turn_in_flight' }),
)

describe('agent switch failure feedback', () => {
  it('surfaces the message a real ApiError carries', () => {
    // The production error shape, not a hand-rolled stand-in: this is what
    // `api.chatSlotAgent` actually rejects with, so the test proves the real
    // plumbing supplies something useful rather than that the helper reads a
    // field the app never sets.
    const error = new ApiError(400, 'invalid agent name', JSON.stringify({ error: 'invalid agent name' }))
    expect(agentSwitchFailureMessage(error)).toBe('invalid agent name')
  })

  it('surfaces a slot that no longer exists', () => {
    const error = new ApiError(404, 'not found', JSON.stringify({ error: 'not found' }))
    expect(agentSwitchFailureMessage(error)).toBe('not found')
  })

  it('preserves the new-conversation instruction for a pinned private chat', () => {
    const message = 'This conversation belongs to its original member. Start a new conversation to choose a different member.'
    const error = new ApiError(409, message, JSON.stringify({ error: message, code: 'member_session_pinned' }))
    expect(agentSwitchFailureMessage(error)).toBe(message)
    expect(isTurnInFlightError(error)).toBe(false)
  })

  it('maps a 409 turn_in_flight to the specific retry-later copy', () => {
    // The keyboard cycles (Alt+Shift model/agent cycling) have no disabled
    // state, so this copy is the only way the user learns the switch was
    // refused because a turn is running — not because anything is broken.
    expect(agentSwitchFailureMessage(turnInFlight409()))
      .toBe('A turn is running — try again when it finishes.')
    expect(isTurnInFlightError(turnInFlight409())).toBe(true)
  })

  it('detects the refusal structurally, without the ApiError class', () => {
    // Several switch-surface suites vi.mock('../api/client') with factories
    // that export no ApiError, and their components call this helper inside
    // failure handlers. An instanceof against the (then-undefined) class
    // would throw there, so the check must hold for any error carrying the
    // ApiError SHAPE — this plain object is exactly what those suites see.
    const shapedError = {
      status: 409,
      message: 'a turn is in flight',
      body: JSON.stringify({ error: 'a turn is in flight', code: 'turn_in_flight' }),
    }
    expect(isTurnInFlightError(shapedError)).toBe(true)
    expect(agentSwitchFailureMessage(shapedError))
      .toBe('A turn is running — try again when it finishes.')
  })

  it('matches on the structured code, not the 409 status alone', () => {
    // A different 409 (e.g. slot_busy) keeps its own server message.
    const other409 = new ApiError(
      409,
      'slot is busy',
      JSON.stringify({ error: 'slot is busy', code: 'slot_busy' }),
    )
    expect(agentSwitchFailureMessage(other409)).toBe('slot is busy')
    expect(isTurnInFlightError(other409)).toBe(false)
  })

  it('requires the 409 status alongside the code word', () => {
    // The code travels in the body; a non-409 reuse of the word elsewhere
    // must not trip the busy copy.
    const non409 = new ApiError(
      400,
      'bad request',
      JSON.stringify({ error: 'bad request', code: 'turn_in_flight' }),
    )
    expect(agentSwitchFailureMessage(non409)).toBe('bad request')
    expect(isTurnInFlightError(non409)).toBe(false)
  })

  it('falls back to generic copy when the rejection carries no message', () => {
    // A network-layer rejection is not an ApiError and may carry no usable
    // text; the user still has to be told something happened.
    expect(agentSwitchFailureMessage(new Error(''))).toBe('Something went wrong')
    expect(agentSwitchFailureMessage('offline')).toBe('Something went wrong')
    expect(agentSwitchFailureMessage(null)).toBe('Something went wrong')
  })

  it('stores and clears the shared chat notice', () => {
    const initial = chatReducer(undefined, { type: 'test/init' })
    const failed = chatReducer(initial, setAgentSwitchNotice('invalid agent name'))
    expect(failed.agentSwitchNotice?.message).toBe('invalid agent name')
    // A repeat of the same message must be a fresh value, or the App shell's
    // expiry effect keeps the first notice's timer instead of restarting it.
    const repeated = chatReducer(failed, setAgentSwitchNotice('invalid agent name'))
    expect(repeated.agentSwitchNotice).not.toBe(failed.agentSwitchNotice)
    expect(chatReducer(failed, setAgentSwitchNotice(null)).agentSwitchNotice).toBeNull()
  })

  it('names the crewmate and offers a new chat when a chat with history refuses it', () => {
    // The gateway's real refusal (agent_switch.py) for a crewmate with its own
    // memory picked in a conversation that already has messages.
    const error = new ApiError(
      409,
      "Open a new conversation to use this bot's memory.",
      JSON.stringify({ error: "Open a new conversation to use this bot's memory.", code: 'member_memory_requires_new_conversation' }),
    )
    expect(isMemberNeedsNewChatError(error)).toBe(true)
    expect(agentSwitchFailureNotice(error, 'kirocrew-contributor')).toEqual({
      message: 'kirocrew-contributor has its own memory, so it can only start a new chat. This chat keeps its current agent.',
      newChatAgent: 'kirocrew-contributor',
      error: true,
    })
  })

  it('offers no new chat for any other refusal', () => {
    const pinned = new ApiError(409, 'pinned', JSON.stringify({ error: 'pinned', code: 'member_session_pinned' }))
    expect(agentSwitchFailureNotice(pinned, 'writer')).toEqual({ message: 'pinned', error: true })
    expect(agentSwitchFailureNotice(turnInFlight409(), 'writer').newChatAgent).toBeUndefined()
    const non409 = new ApiError(400, 'bad', JSON.stringify({ error: 'bad', code: 'member_memory_requires_new_conversation' }))
    expect(isMemberNeedsNewChatError(non409)).toBe(false)
  })

  it('marks every failure as an error, the refused crewmate pick included', () => {
    const invalid = new ApiError(400, 'invalid agent name', JSON.stringify({ error: 'invalid agent name' }))
    expect(agentSwitchErrorNotice(invalid)).toEqual({ message: 'invalid agent name', error: true })
    expect(agentSwitchErrorNotice(turnInFlight409())).toEqual({ message: agentSwitchFailureMessage(turnInFlight409()), error: true })
    expect(agentSwitchFailureNotice(turnInFlight409(), 'writer').error).toBe(true)
    const memberNeedsNewChat = new ApiError(409, 'm', JSON.stringify({ error: 'm', code: 'member_memory_requires_new_conversation' }))
    expect(agentSwitchFailureNotice(memberNeedsNewChat, 'writer').error).toBe(true)
  })

  it('keeps the error marker through the reducer and stores a plain string as non-error', () => {
    const initial = chatReducer(undefined, { type: 'test/init' })
    expect(chatReducer(initial, setAgentSwitchNotice({ message: 'e', error: true })).agentSwitchNotice).toEqual({ message: 'e', error: true })
    expect(chatReducer(initial, setAgentSwitchNotice('info')).agentSwitchNotice).toEqual({ message: 'info' })
  })

  it('stores a notice that carries a new-chat offer', () => {
    const initial = chatReducer(undefined, { type: 'test/init' })
    const next = chatReducer(initial, setAgentSwitchNotice({ message: 'm', newChatAgent: 'writer' }))
    expect(next.agentSwitchNotice).toEqual({ message: 'm', newChatAgent: 'writer' })
  })
})

describe('a switch refused because the chat is in conductor mode', () => {
  /** The gateway's real refusal (`_crew_mode_lock_refusal` in agent_switch.py). */
  const crewModeLocked409 = () => new ApiError(
    409,
    'this chat is in conductor mode, which stays on its own agent',
    JSON.stringify({ error: 'this chat is in conductor mode, which stays on its own agent', code: 'crew_mode_locked' }),
  )
  const blockedCopy = "Switching to writer was blocked because conductor mode can't be turned off for this chat."

  it('shows the conductor mode copy, not the raw server error', () => {
    expect(isCrewModeLockedError(crewModeLocked409())).toBe(true)
    expect(agentSwitchFailureMessage(crewModeLocked409(), 'writer')).toBe(blockedCopy)
  })

  it('is plain status on the shared notice, not an error card', () => {
    expect(agentSwitchFailureNotice(crewModeLocked409(), 'writer')).toEqual({ message: blockedCopy })
  })

  it('leaves other 409s alone', () => {
    expect(isCrewModeLockedError(turnInFlight409())).toBe(false)
  })
})
