/**
 * `useChatLauncher().requestDelete` (App Kit seam level 121): an app's page asks for the
 * delete of a chat it may launch. The dashboard's own dialog names the chat and the app,
 * nothing is sent before its button is pressed, one question is open at a time, a page
 * that left the screen asks nothing, and a refused delete rejects instead of reading as done.
 */
import React from 'react'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AppApiProvider, useChatLauncher } from '../app-sdk'
import AppConfirmHost from '../components/AppConfirmHost'
import { store } from '../store'
import { clearUndeletableHistory } from '../store/chatSlice'
import { sseSlots } from '../store/dashboardSlice'
import { promptStashKey } from '../utils/promptStash'
import type { ChatSlot } from '../types'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

let calls: string[]
let meta: () => Response | Promise<Response>
let onScreen: boolean
let deleted: () => Response

beforeEach(() => {
  calls = []
  onScreen = true
  meta = () => json({ key: 'dashboard_notes', title: 'Shopping list' })
  deleted = () => json({ ok: true })
  store.dispatch(sseSlots([]))
  store.dispatch(clearUndeletableHistory())
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost')
    const method = (init?.method ?? 'GET').toUpperCase()
    calls.push(`${method} ${decodeURIComponent(url.pathname)}${url.search}`)
    if (url.pathname === '/api/apps/notes') return json({ name: 'notes', displayName: 'Notes', manifest: {} })
    return method === 'DELETE' ? deleted() : meta()
  }))
})

afterEach(() => { vi.unstubAllGlobals(); localStorage.clear() })

const DELETE = 'DELETE /api/sessions/dashboard:notes?app_launch=notes'

function mountLauncher() {
  render(<AppConfirmHost />)
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <AppApiProvider appName="notes" appVersion="1" allowedApiPaths={['/api/apps/notes/*']} allowedEvents={[]}
      subscribeFn={() => () => {}} navigateFn={() => {}} notifyFn={() => {}} active={onScreen}>
      {children}
    </AppApiProvider>
  )
  return renderHook(() => useChatLauncher(), { wrapper })
}

const launcher = () => mountLauncher().result

describe('requestDelete', () => {
  it('names the chat and the app, and deletes only on the press', async () => {
    const result = launcher()
    let answer: Promise<string> | undefined
    act(() => { answer = result.current.requestDelete({ slotKey: 'notes' }) })
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Shopping list')
    expect(dialog.textContent).toContain('The app Notes asks to delete this chat')
    expect(dialog.textContent).not.toContain('still answering')
    expect(calls).not.toContain(DELETE)
    fireEvent.click(screen.getByRole('button', { name: 'Delete chat' }))
    await expect(answer).resolves.toBe('deleted')
    expect(calls.filter(c => c === DELETE)).toHaveLength(1)
  })

  it('says that an answer is running', async () => {
    store.dispatch(sseSlots([{ key: 'notes', title: 'Groceries', running: true } as unknown as ChatSlot]))
    const result = launcher()
    act(() => { void result.current.requestDelete({ slotKey: 'notes' }) })
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('Groceries')
    expect(dialog.textContent).toContain('This chat is still answering')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  })

  it('keeps the chat on Cancel, and answers a second ask while one is open', async () => {
    const result = launcher()
    let first: Promise<string> | undefined
    act(() => { first = result.current.requestDelete({ slotKey: 'notes' }) })
    await screen.findByRole('dialog')
    await expect(result.current.requestDelete({ slotKey: 'notes-2' })).resolves.toBe('kept')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await expect(first).resolves.toBe('kept')
    expect(calls).not.toContain(DELETE)
  })

  it.each([
    ['is hidden', ({ rerender }: ReturnType<typeof mountLauncher>) => { onScreen = false; rerender() }],
    ['is unmounted', ({ unmount }: ReturnType<typeof mountLauncher>) => unmount()],
  ])('asks nothing for a page that %s meanwhile', async (_name, leave) => {
    let answerMeta = (_response: Response) => {}
    meta = () => new Promise(resolve => { answerMeta = resolve })
    const launched = mountLauncher()
    const answer = launched.result.current.requestDelete({ slotKey: 'notes' })
    leave(launched)
    answerMeta(json({ key: 'dashboard_notes', title: 'Shopping list' }))
    await expect(answer).resolves.toBe('kept')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(calls).not.toContain(DELETE)
  })

  it.each([
    ['takes the prompts parked in the chat with it', () => json({ ok: true }), true],
    ['leaves them when nothing was deleted', () => json({ ok: false }), false],
  ])('%s', async (_name, response, gone) => {
    const own = `${promptStashKey('notes')}1`, other = `${promptStashKey('notes-2')}1`
    localStorage.setItem(own, 'draft')
    localStorage.setItem(other, 'draft')
    deleted = response
    const result = launcher()
    let answer: Promise<string> | undefined
    act(() => { answer = result.current.requestDelete({ slotKey: 'notes' }) })
    fireEvent.click(await screen.findByRole('button', { name: 'Delete chat' }))
    await expect(answer).resolves.toBe('deleted')
    expect(localStorage.getItem(own) === null).toBe(gone)
    expect(localStorage.getItem(other)).toBe('draft')
  })

  it('asks nothing for a chat that does not exist', async () => {
    meta = () => json({ error: 'slot not found' }, 404)
    const result = launcher()
    await expect(result.current.requestDelete({ slotKey: 'notes' })).resolves.toBe('deleted')
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('counts a chat with no saved history yet as deleted', async () => {
    store.dispatch(sseSlots([{ key: 'notes', title: 'Groceries' } as unknown as ChatSlot]))
    deleted = () => json({ ok: false })
    const result = launcher()
    let answer: Promise<string> | undefined
    act(() => { answer = result.current.requestDelete({ slotKey: 'notes' }) })
    fireEvent.click(await screen.findByRole('button', { name: 'Delete chat' }))
    await expect(answer).resolves.toBe('deleted')
  })

  it.each([
    ['its own prompts go too', true],
    ['the prompts stay when an earlier delete took the chat', false],
  ])('counts a chat as deleted when only its channel link release is unsaved, and says so: %s', async (_name, removed) => {
    const own = `${promptStashKey('notes')}1`
    localStorage.setItem(own, 'draft')
    deleted = () => json({ ok: false, code: 'channel_link_release_unsaved', deleted: removed }, 503)
    const result = launcher()
    let answer: Promise<string> | undefined
    act(() => { answer = result.current.requestDelete({ slotKey: 'notes' }) })
    fireEvent.click(await screen.findByRole('button', { name: 'Delete chat' }))
    await expect(answer).resolves.toBe('deleted')
    expect(localStorage.getItem(own) === null).toBe(removed)
    expect(store.getState().chat.undeletableHistory).toEqual({
      key: 'dashboard:notes', title: 'Shopping list', code: 'channel_link_release_unsaved',
    })
  })

  it('rejects when the gateway did not delete it, and can ask again', async () => {
    deleted = () => json({ error: 'not removed', code: 'session_files_not_removed' }, 409)
    const result = launcher()
    let answer: Promise<string> | undefined
    act(() => { answer = result.current.requestDelete({ slotKey: 'notes' }); answer.catch(() => {}) })
    fireEvent.click(await screen.findByRole('button', { name: 'Delete chat' }))
    await expect(answer).rejects.toMatchObject({ status: 409 })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    act(() => { void result.current.requestDelete({ slotKey: 'notes' }) })
    expect(await screen.findByRole('dialog')).toBeTruthy()
  })
})
