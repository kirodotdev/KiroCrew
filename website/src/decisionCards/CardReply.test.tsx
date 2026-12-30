/** A reply typed on a card: its box, what sends it, and what the words outlive. */
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DecisionCardBody } from './DecisionCardBody'
import { dropOldReplyDrafts, replyDraft, saveReplyDraft } from './replyDraft'
import type { DecisionCard } from '../api/decisionCards'
import { isDraftKey } from '../lib/paneDraftMirror'

vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => true }))
const sendMode = { now: 'enter' }
vi.mock('../hooks/useComposerSendMode', () => ({ useComposerSendMode: () => sendMode.now }))

const CARD = {
  card_id: 'a'.repeat(32), open_id: 'o1', created_at: 't1', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose', title: 'Ship it?',
  answers: [{ id: 'a', label: 'Ship', send: 'Ship it', recommended: true }, { id: 'b', label: 'Wait', send: 'Wait' }, { id: 'c', label: 'Drop', send: 'Drop' }],
} as DecisionCard

const onAnswer = vi.fn()
function Body({ card = CARD }: { card?: DecisionCard }) {
  const [all, setAll] = useState(false)
  return <DecisionCardBody card={card} botName="Ada" titleId="t" evidenceNow all={all} onAll={setAll} onAnswer={onAnswer} />
}
const show = (card = CARD) => render(<QueryClientProvider client={new QueryClient()}><Body card={card} /></QueryClientProvider>)
const toggle = () => screen.getByRole('button', { name: 'Type a reply' })
const box = () => screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Type a reply' })
const send = () => screen.getByRole('button', { name: 'Send' })
const picked = () => screen.getAllByRole('radio').filter(r => r.getAttribute('aria-checked') === 'true').map(r => r.textContent)

describe('a reply typed on a card', () => {
  beforeEach(() => { localStorage.clear(); onAnswer.mockReset(); sendMode.now = 'enter' })
  afterEach(() => { localStorage.clear() })

  it('opens with the cursor in it and no answer picked, and gives the pick back once closed, its words kept', async () => {
    const user = userEvent.setup()
    show()
    await user.click(screen.getByRole('radio', { name: 'Wait' }))
    await user.click(toggle())
    expect(box()).toHaveFocus()
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    expect(picked()).toEqual([])
    await user.keyboard('Only Ann')
    await user.click(toggle())
    await waitFor(() => expect(screen.queryByRole('textbox')).toBeNull())
    expect(toggle()).toHaveFocus()
    expect(picked()).toEqual(['Wait'])
    await user.click(toggle())
    expect(box()).toHaveValue('Only Ann')
    expect(onAnswer).not.toHaveBeenCalled()
  })

  it('sends the words as they were typed, and nothing while they are blank', async () => {
    const user = userEvent.setup()
    show()
    await user.click(toggle())
    expect(send()).toBeDisabled()
    await user.keyboard('   {Enter}')
    expect(send()).toBeDisabled()
    expect(onAnswer).not.toHaveBeenCalled()
    await user.keyboard('Go{Shift>}{Enter}{/Shift}now ')
    await user.click(send())
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(CARD, '_typed', '   Go\nnow ')
  })

  it('sends at Return as the chat\'s own box does, and starts a new line where that one does', async () => {
    const user = userEvent.setup()
    // A phone, or the setting that sends at Ctrl+Return.
    sendMode.now = 'ctrl-enter'
    const { unmount } = show()
    await user.click(toggle())
    await user.keyboard('One{Enter}two')
    expect(box()).toHaveValue('One\ntwo')
    expect(onAnswer).not.toHaveBeenCalled()
    unmount()
    sendMode.now = 'enter'
    show()
    box().focus()
    await user.keyboard('{Enter}')
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(CARD, '_typed', 'One\ntwo')
  })

  it('does not send at the Return that picks a word while one is being composed', () => {
    show()
    fireEvent.click(toggle())
    fireEvent.compositionStart(box())
    fireEvent.change(box(), { target: { value: 'ni hao' } })
    fireEvent.keyDown(box(), { key: 'Enter', isComposing: true })
    fireEvent.keyDown(box(), { key: 'Enter', keyCode: 229 })
    // WebKit ends the composition first and sends the key after it.
    fireEvent.compositionEnd(box(), { data: '你好' })
    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(onAnswer).not.toHaveBeenCalled()
    fireEvent.keyDown(document, { key: 'Escape', isComposing: true })
    expect(box()).toBeInTheDocument()
  })

  it('picks an answer pressed while it is open, and closes', async () => {
    show()
    fireEvent.click(toggle())
    fireEvent.change(box(), { target: { value: 'Hm' } })
    fireEvent.click(screen.getByRole('radio', { name: 'Wait' }))
    await waitFor(() => expect(screen.queryByRole('textbox')).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: 'Wait' }))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(CARD, 'b', 'Wait')
    expect(replyDraft(CARD).text).toBe('Hm')
  })

  it('is there again after a reload, for its own question only', () => {
    const first = show()
    fireEvent.click(toggle())
    fireEvent.change(box(), { target: { value: 'Half a thou' } })
    first.unmount()
    // Back under a new open, it is the same question.
    const again = show({ ...CARD, open_id: 'o2' })
    expect(box()).toHaveValue('Half a thou')
    again.unmount()
    show({ ...CARD, created_at: 't2' })
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('goes once no card that old can be open, and takes nothing else with it', () => {
    const DAY = 24 * 60 * 60 * 1000
    vi.useFakeTimers({ toFake: ['Date'] })
    try {
      vi.setSystemTime(0)
      saveReplyDraft(CARD, { text: 'Old', open: true })
      localStorage.setItem('mc-decision-reply:broken', '{')
      localStorage.setItem('another-key', '{')
      vi.setSystemTime(7 * DAY)
      const other = { ...CARD, card_id: 'b'.repeat(32) }
      saveReplyDraft(other, { text: 'New', open: true })
      dropOldReplyDrafts()
      expect(replyDraft(CARD).text).toBe('Old')
      vi.setSystemTime(8 * DAY + 1)
      dropOldReplyDrafts()
      expect(replyDraft(CARD).text).toBe('')
      expect(replyDraft(other).text).toBe('New')
      expect(localStorage).toHaveLength(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('starts a new line at Ctrl+Return where that is the chat\'s own way, and sends at Return', async () => {
    const user = userEvent.setup()
    sendMode.now = 'enter-ctrl-newline'
    show()
    await user.click(toggle())
    await user.keyboard('One{Control>}{Enter}{/Control}two')
    expect(box()).toHaveValue('One\ntwo')
    expect(onAnswer).not.toHaveBeenCalled()
    await user.keyboard('{Enter}')
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(CARD, '_typed', 'One\ntwo')
  })

  it('does not send while the Return that opened it is still held', () => {
    saveReplyDraft(CARD, { text: 'Half a thou', open: true })
    show()
    fireEvent.keyDown(box(), { key: 'Enter', repeat: true })
    expect(onAnswer).not.toHaveBeenCalled()
    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(onAnswer).toHaveBeenCalledOnce()
  })

  it('opens on the words another tab typed since, and leaves the draft of another card alone', () => {
    show()
    const other = { ...CARD, card_id: 'b'.repeat(32) }
    // What another tab does.
    saveReplyDraft(CARD, { text: 'From the other tab', open: false })
    saveReplyDraft(other, { text: 'Another card', open: false })
    fireEvent.click(toggle())
    expect(box()).toHaveValue('From the other tab')
    expect(replyDraft(CARD)).toEqual({ text: 'From the other tab', open: true })
    expect(replyDraft(other).text).toBe('Another card')
  })

  it('does not bring back words that another tab cleared', () => {
    saveReplyDraft(CARD, { text: 'Old words', open: false })
    show()
    // What another tab does.
    saveReplyDraft(CARD, { text: '', open: true })
    fireEvent.click(toggle())
    expect(box()).toHaveValue('')
    expect(replyDraft(CARD).text).toBe('')
  })

  it('keeps the words on screen when the browser takes no more', () => {
    show()
    fireEvent.click(toggle())
    fireEvent.change(box(), { target: { value: 'Saved' } })
    const full = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
    try {
      fireEvent.change(box(), { target: { value: 'Saved and more' } })
      fireEvent.click(toggle())
      fireEvent.click(toggle())
      expect(box()).toHaveValue('Saved and more')
    } finally {
      full.mockRestore()
    }
  })

  it('is a draft that a relayed pane\'s host keeps', () => {
    saveReplyDraft(CARD, { text: 'Mine', open: true })
    expect(isDraftKey('local', localStorage.key(0)!)).toBe(true)
  })
})
