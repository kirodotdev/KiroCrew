/**
 * A chat's selected run and step, shared by every view of that chat: the in-chat
 * run card sets it and the side panel's Workflows tab reads it.
 */
import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { getKasSelection, resetKasSelections, useKasSelection } from './kasSelection'

afterEach(() => {
  resetKasSelections()
})

describe('useKasSelection', () => {
  it('shows a selection made in one view of a chat in every view of that chat only', () => {
    // Given: two views of chat-1 and one of chat-2
    const card = renderHook(() => useKasSelection('chat-1'))
    const panel = renderHook(() => useKasSelection('chat-1'))
    const other = renderHook(() => useKasSelection('chat-2'))

    // When: the run card selects step code of run wf_1
    act(() => card.result.current[1]({ workflowId: 'wf_1', nodeId: 'code', path: 'loop/iter-1/code' }))

    // Then: the panel of the same chat shows it, the other chat shows nothing
    expect(panel.result.current[0]).toEqual({ workflowId: 'wf_1', nodeId: 'code', path: 'loop/iter-1/code' })
    expect(other.result.current[0]).toBeNull()
  })

  it('returns every view of the chat to the run list when one clears the selection', () => {
    // Given: two views of chat-1 showing run wf_1
    const card = renderHook(() => useKasSelection('chat-1'))
    const panel = renderHook(() => useKasSelection('chat-1'))
    act(() => card.result.current[1]({ workflowId: 'wf_1' }))

    // When: the panel goes back to the list
    act(() => panel.result.current[1](null))

    // Then: both views show no selection
    expect(card.result.current[0]).toBeNull()
    expect(panel.result.current[0]).toBeNull()
  })

  it('keeps the selection after the views that showed it close', () => {
    // Given: a view of chat-1 that selected run wf_1
    const view = renderHook(() => useKasSelection('chat-1'))
    act(() => view.result.current[1]({ workflowId: 'wf_1' }))

    // When: the view closes
    view.unmount()

    // Then: the selection is still there for the next view of that chat
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'wf_1' })
    expect(renderHook(() => useKasSelection('chat-1')).result.current[0]).toEqual({ workflowId: 'wf_1' })
  })
})
