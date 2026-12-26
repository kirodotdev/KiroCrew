/**
 * An edit the gateway refuses leaves the Mochi panel as it was.
 *
 * On a chat whose older messages were moved to an archive the gateway refuses
 * "Edit & resend" (409 `rewind_rotated_chat`) and runs nothing. The panel keeps
 * the edited message, the rows after it and the draft as they are until an edit
 * is taken, and no other message can be picked meanwhile. A refusal leaves edit
 * mode with the draft kept as a plain message, and it never falls back to a
 * plain send.
 */
import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18nT } from '../../../i18n/t'

// The server's row shape: `ts`, an ISO string, and no `timestamp`.
const rows = [
  { role: 'user', content: 'first question', ts: '2026-12-01T10:00:00.000001+00:00' },
  { role: 'assistant', content: 'first answer', ts: '2026-12-01T10:00:01.000001+00:00' },
  { role: 'user', content: 'second question', ts: '2026-12-01T10:01:00.000001+00:00' },
  { role: 'assistant', content: 'second answer', ts: '2026-12-01T10:01:01.000001+00:00' },
]

type EditResult = { ok: boolean; refused?: boolean; code?: string; message?: string }
const refused: EditResult = { ok: false, refused: true, code: 'rewind_rotated_chat', message: 'fork the chat to edit it' }

// The first history read answers the transcript; any later one fails the way
// the bridge reports a failed read, with no rows.
const getChatHistory = vi.fn()
const editResend = vi.fn<(text: string, ts: string) => Promise<EditResult>>()
const sendMessage = vi.fn(() => Promise.resolve())

vi.mock('../src/mochiApi', () => ({
  api: {
    getChatHistory: () => getChatHistory(),
    editResend: (text: string, ts: string) => editResend(text, ts),
    sendMessage: (text: string) => sendMessage(text),
    stopGeneration: () => {},
  },
}))

// A dropped file uploads to `/up/<name>`.
vi.mock('../panel/composerDrop', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../panel/composerDrop')>()),
  ingestFiles: async (files: File[]) => ({ images: [], files: files.map((f) => `/up/${f.name}`) }),
}))

vi.mock('../panel/panelBridge', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../panel/panelBridge')>()),
  reportStat: vi.fn(),
}))

import { ChatPanel } from '../src/renderer/ChatPanel'

function bubbles(container: HTMLElement): string {
  return Array.from(container.querySelectorAll('.msg-bubble')).map((el) => el.textContent ?? '').join('|')
}

async function drop(box: HTMLElement, name: string): Promise<void> {
  const file = new File(['x'], name)
  await act(async () => {
    fireEvent.drop(box, { dataTransfer: { items: [{ kind: 'file', getAsFile: () => file }], files: [] } })
  })
}

async function startEdit(container: HTMLElement, text: string): Promise<HTMLTextAreaElement> {
  await act(async () => {})
  fireEvent.click(screen.getAllByLabelText(i18nT('apps.mochi.chatPanel.edit_resend'))[0])
  const box = container.querySelector('textarea') as HTMLTextAreaElement
  fireEvent.change(box, { target: { value: text } })
  return box
}

describe('mochi ChatPanel edit refused by the gateway', () => {
  beforeEach(() => {
    getChatHistory.mockReset()
    getChatHistory.mockResolvedValueOnce(rows).mockResolvedValue([])
    editResend.mockReset()
    sendMessage.mockClear()
  })
  afterEach(cleanup)

  it('keeps the transcript and the draft, leaves edit mode and says so plainly', async () => {
    editResend.mockResolvedValue(refused)
    const { container } = render(<ChatPanel />)
    const box = await startEdit(container, 'first question, edited')
    await act(async () => {
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    await act(async () => {})

    expect(editResend).toHaveBeenCalledWith('first question, edited', rows[0].ts)
    expect(sendMessage).not.toHaveBeenCalled()
    expect(getChatHistory).toHaveBeenCalledTimes(1)
    expect(bubbles(container)).toContain('first question')
    expect(bubbles(container)).toContain('second answer')
    expect(screen.queryByText(i18nT('apps.mochi.chat.edit_mode'))).toBeNull()
    expect(box.value).toBe('first question, edited')
    expect(container.textContent).toContain(i18nT('apps.mochi.chat.edit_unavailable'))
    expect(container.textContent).not.toContain('fork')
  })

  it('keeps the transcript and the draft on a refusal with no reason', async () => {
    editResend.mockResolvedValue({ ok: false, refused: true })
    const { container } = render(<ChatPanel />)
    const box = await startEdit(container, 'first question, edited')
    await act(async () => {
      fireEvent.keyDown(box, { key: 'Enter' })
    })

    expect(sendMessage).not.toHaveBeenCalled()
    expect(bubbles(container)).toContain('second answer')
    expect(box.value).toBe('first question, edited')
    expect(screen.queryByText(i18nT('pages.chatPage.send_failed'))).not.toBeNull()
  })

  it('does not let another message be picked while the edit is pending', async () => {
    let answer: (r: EditResult) => void = () => {}
    editResend.mockImplementation(() => new Promise<EditResult>((resolve) => { answer = resolve }))
    const { container } = render(<ChatPanel />)
    const box = await startEdit(container, 'first question, edited')
    await act(async () => {
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    fireEvent.click(screen.getAllByLabelText(i18nT('apps.mochi.chatPanel.edit_resend'))[1])
    expect(box.value).toBe('first question, edited')
    await act(async () => {
      answer(refused)
    })

    expect(box.value).toBe('first question, edited')
    expect(editResend).toHaveBeenCalledTimes(1)
  })

  it('keeps a file dropped while the edit was pending, and only that one', async () => {
    let answer: (r: EditResult) => void = () => {}
    editResend.mockImplementation(() => new Promise<EditResult>((resolve) => { answer = resolve }))
    const { container } = render(<ChatPanel />)
    const box = await startEdit(container, 'first question, edited')
    await drop(box, 'a.txt')
    await act(async () => {
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    await drop(box, 'b.txt')
    await act(async () => {
      answer({ ok: true })
    })

    expect(editResend.mock.calls[0][0]).toContain('/up/a.txt')
    // The sent file is named by the edited message, no longer by the composer.
    expect(bubbles(container)).toContain('/up/a.txt')
    const outside = container.textContent?.replace(bubbles(container), '')
    expect(outside).toContain('b.txt')
    expect(outside).not.toContain('a.txt')
  })

  it('hides Cancel while the edit is pending, so it cannot look cancelled', async () => {
    let answer: (r: EditResult) => void = () => {}
    editResend.mockImplementation(() => new Promise<EditResult>((resolve) => { answer = resolve }))
    const { container } = render(<ChatPanel />)
    const box = await startEdit(container, 'first question, edited')
    expect(screen.queryByText(i18nT('apps.mochi.chat.edit_cancel'))).not.toBeNull()
    await act(async () => {
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(screen.queryByText(i18nT('apps.mochi.chat.edit_cancel'))).toBeNull()
    await act(async () => {
      answer(refused)
    })
  })
})
