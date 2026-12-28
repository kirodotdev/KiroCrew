/** A dismissed question's draft on the desktop agent panel goes back to the panel's own field,
 *  even when the retirement frame takes the compact card off the page before the dismiss reply. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor } from '@testing-library/react'
const restore = vi.hoisted(() => vi.fn(() => true))
vi.mock('../../utils/composerRestore', async (actual) => ({ ...(await actual<object>()), restoreToComposer: restore }))
import { endDesktopAgentPageCase, field, mount, openIsland, resetDesktopAgentPageCase, SLOT, state, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { store as appStore } from '../../store'
import { useComposerCards } from '../../hooks/useWebSocket'
import { resolveQuestionCard, setQuestionCard } from '../../store/chatSlice'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

const QUESTIONS = [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }]

beforeEach(() => { resetDesktopAgentPageCase(); restore.mockClear(); localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing') })
afterEach(() => { endDesktopAgentPageCase() })

describe('desktop agent panel: a dismissed question\u2019s draft', () => {
  it('goes to the panel field when the retirement frame beats the dismiss reply', async () => {
    const hook = renderHook(() => useComposerCards(appStore.dispatch))
    const detach = appStore.subscribe(hook.result.current.onQuestionStateChange)
    let land: (value: unknown) => void = () => {}
    vi.spyOn(api, 'answerQuestion').mockImplementation((() => new Promise((resolve) => { land = resolve })) as never)
    try {
      mount(state('running'), appStore)
      await viewIs('mark')
      act(() => { appStore.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-panel', questions: QUESTIONS })) })
      fireEvent.change(await screen.findByTestId('compact-question-answer'), { target: { value: 'ap-south-1' } })
      fireEvent.click(screen.getByTestId('compact-question-dismiss'))
      fireEvent.change(screen.getByTestId('compact-question-answer'), { target: { value: 'ap-south-2' } })
      act(() => hook.result.current.onQuestionCardResolved({ slot: SLOT, ask_id: 'ask-panel', reason: 'dismissed' }))
      await waitFor(() => expect(screen.queryByTestId('compact-question-card')).toBeNull())
      await act(async () => { land({ ok: true }) })
      await waitFor(() => expect(appStore.getState().chat.questionRequestsInFlight?.['ask-panel']).toBeFalsy())

      expect(restore).not.toHaveBeenCalled()
      await openIsland().catch(() => {})
      expect(field().value).toContain('ap-south-2')
    } finally {
      detach()
      hook.unmount()
      act(() => { appStore.dispatch(resolveQuestionCard({ ask_id: 'ask-panel' })) })
    }
  })
})
