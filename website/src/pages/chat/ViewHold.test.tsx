/**
 * The chat page's hold in React: what reads the real store, who is not held, and what is left
 * when the page goes. What a held page shows, and what input does to it, is proven on the real
 * page in `src/test/ChatPage.switchHold.test.tsx`.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Provider } from 'react-redux'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api/client', () => ({ api: {} }))

import { useAppDispatch, useAppSelector, useAppStore, type AppStore } from '../../store'
import { setActiveSlot, switchSlot } from '../../store/chatSlice'
import { createConnectedTestStore } from '../../test/helpers'
import { LiveStore, ViewHoldHost, useViewHold, useViewHoldGate } from './ViewHold'

/** The frames the page asked for: none runs by itself. */
const frames = vi.fn()

beforeEach(() => {
  frames.mockReset()
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => { frames(); return 1 })
})
afterEach(() => { vi.restoreAllMocks() })

/** A store with session `a` open. */
function openStore() {
  const store = createConnectedTestStore() as unknown as AppStore
  store.dispatch(setActiveSlot('a'))
  return store
}

/** The row of session `b`: what the sidebar's own row does at a click. */
function Row() {
  const dispatch = useAppDispatch()
  const hold = useViewHold()
  return <button data-session-row="b" onClick={() => { hold.begin('b'); dispatch(switchSlot.pending('r-b', 'b')) }}>row b</button>
}

let pageStore: AppStore | null = null
function Page({ single = true }: { single?: boolean }) {
  useViewHoldGate(single)
  pageStore = useAppStore()
  return <p data-testid="shown">{useAppSelector(s => s.chat.activeSlot)}</p>
}

const mount = (store: AppStore, page = <Page />) => render(
  <Provider store={store}><ViewHoldHost><LiveStore><Row /></LiveStore>{page}</ViewHoldHost></Provider>,
)
const shown = () => screen.getByTestId('shown').textContent

describe('a click on a session whose rows are not here', () => {
  it('leaves the page the real store to read and watch', async () => {
    const store = openStore()
    mount(store)
    await userEvent.click(screen.getByText('row b'))
    expect(shown()).toBe('a')
    expect(pageStore).toBe(store)
  })

  it('moves the page at once when it draws more than one chat', async () => {
    mount(openStore(), <Page single={false} />)
    await userEvent.click(screen.getByText('row b'))
    expect(shown()).toBe('b')
  })

  it('on a page that goes away leaves nothing behind', async () => {
    const view = mount(openStore())
    await userEvent.click(screen.getByText('row b'))
    view.unmount()
    expect(fireEvent.keyDown(document.body, { key: 'Enter' })).toBe(true)
  })
})

it('outside a chat page there is nothing to hold', async () => {
  const store = openStore()
  render(<Provider store={store}><LiveStore><Row /></LiveStore></Provider>)
  await userEvent.click(screen.getByText('row b'))
  expect(store.getState().chat.activeSlot).toBe('b')
  expect(frames).not.toHaveBeenCalled()
})
