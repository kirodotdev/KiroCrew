// The note chip's tag from the reply tail to the chip: reader, derivation, ChatInput.
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, renderHook } from '@testing-library/react'
import { useFollowUpChips } from '../pages/chat/page/followUpChips'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { defaultProps } from './ChatInputTestUtils'
import { deriveFollowUpOptions } from '../app-sdk/protocol/options'
import { MAX_NOTE_OFFERS, optionActionOf, optionActionsOf, stripOptionActionTag } from '../app-sdk/protocol/optionActionTag'
import type { ChatMessage } from '../types'

const tag = (body: string) => `<!-- option-action:${body} -->`
const assistant = (content: string, ts = '1'): ChatMessage =>
  ({ role: 'assistant', content, ts }) as unknown as ChatMessage
const user = (content: string, ts = '2'): ChatMessage =>
  ({ role: 'user', content, ts }) as unknown as ChatMessage
const note = (content: string, meta: Record<string, unknown> = {}, ts = '3'): ChatMessage =>
  ({ role: 'inject', cls: 'reconcile-note', content, ts, meta: { noteSession: 'sess', ...meta } }) as unknown as ChatMessage
const error = (ts = '4'): ChatMessage => ({ role: 'error', content: 'boom', ts }) as unknown as ChatMessage

describe('optionActionsOf reads note tags at the reply tail', () => {
  it('offers a note with its label, in any case, after an [OPTIONS:] line', () => {
    expect(optionActionsOf(`Waiting.\n[OPTIONS: Show the log]\n<!-- OPTION-ACTION:NOTE=Wait for CI -->`).notes).toEqual(['Wait for CI'])
  })

  it('offers the note beside a close, from one stacked block', () => {
    const offer = optionActionsOf(`Waiting.\n${tag('note=Wait for CI')}\n<!-- keep-visible -->\n${tag('close=Done')}`)
    expect(offer.notes).toEqual(['Wait for CI'])
    expect(offer.close).toEqual({ label: 'Done' })
  })

  it(`offers at most ${MAX_NOTE_OFFERS} note, the first one, so the action group keeps two buttons`, () => {
    expect(MAX_NOTE_OFFERS).toBe(1)
    const body = ['a', 'b', 'c'].map(l => tag(`note=Wait ${l}`)).join('\n')
    expect(optionActionsOf(`Waiting.\n${body}\n${tag('close=Done')}`).notes).toEqual(['Wait a'])
  })

  it('skips a broken note tag and keeps the others', () => {
    expect(optionActionsOf(`Waiting.\n${tag('note=  ')}\n${tag('note')}\n${tag('nope=x')}\n${tag('note=Wait for CI')}`).notes).toEqual(['Wait for CI'])
  })

  it('offers nothing when prose follows, or the block sits in an open fence', () => {
    expect(optionActionsOf(`${tag('note=Wait')}\nMore words.`).notes).toEqual([])
    const fenced = `\`\`\`\n${tag('note=Wait')}\n${tag('close=Done')}`
    expect(optionActionsOf(fenced)).toEqual({ close: null, notes: [] })
    expect(stripOptionActionTag(fenced)).toBe(fenced)
  })

  it('reads the close past a later note line', () => {
    expect(optionActionOf(`Done.\n${tag('close=Done')}\n${tag('note=Wait')}`)).toEqual({ label: 'Done' })
  })

  it('strips every live option-action line, and nothing above them', () => {
    expect(stripOptionActionTag(`Waiting.\n[OPTIONS: A]\n${tag('note=Wait')}\n${tag('close=Done')}`)).toBe('Waiting.\n[OPTIONS: A]')
  })
})

describe('deriveFollowUpOptions carries the notes', () => {
  it('offers the notes beside the options of the same row', () => {
    const d = deriveFollowUpOptions([assistant(`Waiting.\n[OPTIONS: Show the log]\n${tag('note=Wait for CI')}`)], false)
    expect(d.followUpOptions).toEqual(['Show the log'])
    expect(d.followUpNotes).toEqual(['Wait for CI'])
  })

  it('offers a notes-only row', () => {
    const d = deriveFollowUpOptions([assistant(`Waiting.\n${tag('note=Wait for CI')}`)], false)
    expect(d.followUpOptions).toEqual([])
    expect(d.followUpNotes).toEqual(['Wait for CI'])
    expect(d.followUpSourceKey).not.toBeNull()
  })

  it('stops offering once a chip note answered the row, as a sent reply does', () => {
    const offer = assistant(`Waiting.\n[OPTIONS: Show the log]\n${tag('note=Wait for CI')}`)
    const d = deriveFollowUpOptions([offer, note('Wait for CI', { optionAction: 'note' })], false)
    expect(d).toEqual(deriveFollowUpOptions([offer, user('Show the log')], false))
    expect(d.followUpOptions).toEqual([])
    expect(d.followUpNotes).toEqual([])
  })

  it('CONTROL: a plain note under the row leaves the offer standing', () => {
    const offer = assistant(`Waiting.\n${tag('note=Wait for CI')}`)
    expect(deriveFollowUpOptions([offer, note('board is green')], false).followUpNotes).toEqual(['Wait for CI'])
  })

  it('offers no note across a failed newer request, and still re-offers its options', () => {
    const d = deriveFollowUpOptions([assistant(`Waiting.\n[OPTIONS: Show the log]\n${tag('note=Wait')}`), user('go'), error()], false)
    expect(d.followUpOptions).toEqual(['Show the log'])
    expect(d.followUpNotes).toEqual([])
  })

  it('offers no note from a row its failed turn flushed', () => {
    const d = deriveFollowUpOptions([assistant(`Waiting.\n${tag('note=Wait')}`), error()], false)
    expect(d.followUpNotes).toEqual([])
  })
})

describe('useFollowUpChips offers no note while the turn runs', () => {
  const notesFor = (turnRunning: boolean) => renderHook(() => useFollowUpChips({
    messages: [assistant(`Waiting.\n[OPTIONS: Show the log]\n${tag('note=Wait for CI')}`)],
    isStreaming: false, turnRunning, pendingQuestion: null, activeSlot: 's',
    inputRef: { current: '' }, setInput: () => {}, prefillEdited: false, setPrefillEdited: () => {},
  })).result.current

  it('keeps the options mid-turn and drops the notes, which the gateway would refuse', () => {
    const mid = notesFor(true)
    expect(mid.followUpOptions).toEqual(['Show the log'])
    expect(mid.followUpNotes).toEqual([])
    expect(notesFor(false).followUpNotes).toEqual(['Wait for CI'])
  })
})

describe('ChatInput renders note chips from the host props', () => {
  const chip = () => document.querySelector('[data-option-action="note"]') as HTMLElement | null

  it('renders a notes-only bar and hands the label to the host on click', () => {
    const onFollowUpNote = vi.fn(() => Promise.resolve())
    const onFollowUpSelect = vi.fn()
    renderWithProviders(
      <ChatInput {...defaultProps} followUpOptions={[]} onFollowUpSelect={onFollowUpSelect} followUpSourceKey="7"
        followUpNotes={['Wait for CI']} onFollowUpNote={onFollowUpNote} />,
    )
    fireEvent.click(chip()!)
    expect(onFollowUpNote).toHaveBeenCalledWith('Wait for CI')
    expect(onFollowUpSelect).not.toHaveBeenCalled()
  })

  it('renders no note chip without a handler', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} followUpOptions={['A']} onFollowUpSelect={vi.fn()} followUpNotes={['Wait for CI']} />,
    )
    expect(chip()).toBeNull()
  })
})
