/**
 * The client secret line of a remote MCP server row. The secret is typed into a
 * masked field and sent once; the row never draws it back, so these tests pin
 * that the typed value appears nowhere in the rendered page after Save.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

const { setSecret, clearSecret } = vi.hoisted(() => ({ setSecret: vi.fn(), clearSecret: vi.fn() }))

vi.mock('../../api/client', () => ({
  api: {
    mcpClientSecretSet: (...a: unknown[]) => setSecret(...a),
    mcpClientSecretClear: (...a: unknown[]) => clearSecret(...a),
  },
}))

vi.mock('../../utils/errorReport', async importOriginal => {
  const mod = await importOriginal<typeof import('../../utils/errorReport')>()
  return { ...mod, sendErrorToChat: vi.fn() }
})

const held = vi.hoisted(() => ({ on: false }))
vi.mock('../../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: () => held.on }))

import McpRowClientSecret, { clientSecretHref } from './McpRowClientSecret'
import { recordError, sendErrorToChat } from '../../utils/errorReport'
import { ApiError } from '../../api/apiError'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation } from '../../components/NavigationLeaveGuard'
import type { McpServer } from '../../types'

const SECRET = 'fake-client-secret-value-123'

function server(clientSecret: McpServer['clientSecret'], name = 'notes', extra: Partial<McpServer> = {}): McpServer {
  return { name, type: 'http', url: 'https://mcp.example.com/mcp', clientSecret, clientSecretTarget: 'target-digest', ...extra } as unknown as McpServer
}

function draw(s: McpServer, entry = '/capabilities?tab=mcp-servers') {
  const linked = new URLSearchParams(entry.split('?')[1] ?? '').get('server') === s.name
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <McpRowClientSecret server={s} linked={linked} />
    </MemoryRouter>,
  )
}

const input = () => screen.queryByTestId('mcp-client-secret-input') as HTMLInputElement | null
/** Remove asks first; this confirms it in the dialog. */
async function confirmRemove() {
  fireEvent.click(screen.getByRole('button', { name: /remove/i }))
  const dialog = await screen.findByRole('dialog')
  expect(dialog.textContent).toMatch(/cannot be shown again/)
  fireEvent.click(within(dialog).getByRole('button', { name: /remove/i }))
}
const state = () => screen.getByTestId('mcp-client-secret-state').textContent ?? ''

describe('McpRowClientSecret', () => {
  beforeEach(() => {
    held.on = false
    setSecret.mockReset().mockResolvedValue({ ok: true })
    clearSecret.mockReset().mockResolvedValue({ ok: true })
  })
  afterEach(() => vi.restoreAllMocks())

  it('draws nothing for a server whose entry names no OAuth client', () => {
    const { container } = draw(server(undefined))
    expect(container.textContent).toBe('')
  })

  it('reads an unset secret as optional, since a public client needs none', () => {
    draw(server('none'))
    expect(state()).toBe('optional, for a confidential client')
    expect(screen.getByTestId('mcp-client-secret-state').className).toContain('text-muted')
  })

  it('reads an unset secret as missing on a client-credentials server', () => {
    draw(server('none', 'notes', { clientSecretRequired: true }))
    expect(state()).toBe('not set')
    expect(screen.getByTestId('mcp-client-secret-state').className).toContain('text-warn')
  })

  it('shows a teammate the state and who may change it, with no control', () => {
    held.on = true
    draw(server('vault'))
    expect(state()).not.toBe('')
    expect(screen.getByTestId('mcp-client-secret-owner-only')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /remove|replace/i })).toBeNull()
  })

  it('opens a masked field on Add', () => {
    draw(server('none'))
    expect(input()).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    expect(input()?.type).toBe('password')
    expect(input()?.autocomplete).toBe('off')
  })

  it('sends the typed secret once and draws it nowhere afterwards', async () => {
    draw(server('none'))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    fireEvent.click(screen.getByRole('button', { name: /save/i }))
    await waitFor(() => expect(setSecret).toHaveBeenCalledWith('notes', 'target-digest', SECRET))
    await waitFor(() => expect(input()).toBeNull())
    expect(document.body.innerHTML).not.toContain(SECRET)
  })

  it('offers Replace and Remove for a saved secret, and Remove clears it once confirmed', async () => {
    draw(server('vault'))
    expect(state()).toMatch(/saved/i)
    fireEvent.click(screen.getByRole('button', { name: /remove/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /cancel/i }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(clearSecret).not.toHaveBeenCalled()
    await confirmRemove()
    await waitFor(() => expect(clearSecret).toHaveBeenCalledWith('notes', 'target-digest'))
    expect(screen.getByRole('button', { name: /replace/i })).toBeTruthy()
  })

  it('names a secret from the server config and offers no field', () => {
    draw(server('config'))
    expect(state()).toMatch(/config/i)
    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })

  it('shows an error when saving fails and keeps the secret out of it', async () => {
    setSecret.mockRejectedValue(new Error(`bad ${SECRET}`))
    draw(server('none'))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    fireEvent.click(screen.getByRole('button', { name: /save/i }))
    await screen.findByTestId('mcp-client-secret-error')
    expect(screen.getByTestId('mcp-client-secret-error').textContent).not.toContain(SECRET)
    // The open field keeps it for a retry, in the live value only, never in markup.
    expect(input()?.value).toBe(SECRET)
    expect(document.body.innerHTML).not.toContain(SECRET)
    // No hand-off beside the unsaved secret.
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it('opens the field of the row the chat notice links to', () => {
    draw(server('none', 'my notes'), clientSecretHref('my notes'))
    expect(input()?.type).toBe('password')
  })

  it('keeps the other rows closed when the link names another server', () => {
    draw(server('none'), clientSecretHref('other'))
    expect(input()).toBeNull()
  })

  it('says why no session would use a saved secret and offers no field', () => {
    draw(server('unavailable', 'notes', { clientSecretUnavailable: 'storage_off' }), clientSecretHref('notes'))
    expect(state()).toMatch(/saving MCP sign-ins is off/)
    expect(screen.queryAllByRole('button')).toHaveLength(0)
    expect(input()).toBeNull()
  })

  it('keeps a pressed button focusable while its request runs', async () => {
    let finish: () => void = () => {}
    setSecret.mockReturnValue(new Promise(r => { finish = () => r({ ok: true }) }))
    draw(server('none'))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    const save = screen.getByRole('button', { name: /save/i })
    save.focus()
    fireEvent.click(save)
    await waitFor(() => expect(save.getAttribute('aria-busy')).toBe('true'))
    expect((save as HTMLButtonElement).disabled).toBe(false)
    expect(document.activeElement).toBe(save)
    finish()
  })

  it('offers the agent hand-off when a removal fails, but not beside an unsaved secret', async () => {
    clearSecret.mockRejectedValue(new Error('500'))
    draw(server('vault'))
    await confirmRemove()
    const err = await screen.findByTestId('mcp-client-secret-error')
    expect(err.textContent).toMatch(/not removed/)
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeTruthy()
    // Opening the field for a replacement drops the error and its hand-off.
    fireEvent.click(screen.getByRole('button', { name: /replace/i }))
    expect(screen.queryByTestId('mcp-client-secret-error')).toBeNull()
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it('says the client changed, closes the field and drops the typed secret on a stale row', async () => {
    setSecret.mockRejectedValue(new ApiError(409, 'changed', JSON.stringify({ code: 'target_changed' })))
    draw(server('none'))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    fireEvent.click(screen.getByRole('button', { name: /save/i }))
    const err = await screen.findByTestId('mcp-client-secret-error')
    expect(err.textContent).toMatch(/OAuth client changed/)
    expect(input()).toBeNull()
    expect(document.body.innerHTML).not.toContain(SECRET)
  })

  it('keeps the field read-only while a save runs', async () => {
    setSecret.mockReturnValue(new Promise(() => {}))
    draw(server('none'))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    fireEvent.click(screen.getByRole('button', { name: /save/i }))
    await waitFor(() => expect(input()?.readOnly).toBe(true))
  })

  it('keeps its row listed through a Save, offering no discard while it runs', async () => {
    let settle: (v: unknown) => void = () => {}
    setSecret.mockReturnValue(new Promise((_ok, fail) => { settle = fail }))
    let ask: ReturnType<typeof useMayLeaveForNavigation> = () => true
    function Probe() { ask = useMayLeaveForNavigation(); return null }
    const onDraftChange = vi.fn()
    render(
      <MemoryRouter>
        <NavigationLeaveGuardProvider>
          <Probe />
          <McpRowClientSecret server={server('none')} onDraftChange={onDraftChange} />
        </NavigationLeaveGuardProvider>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    expect(onDraftChange).toHaveBeenLastCalledWith('notes', true)
    onDraftChange.mockClear()
    fireEvent.click(screen.getByRole('button', { name: /save/i }))
    await waitFor(() => expect(input()?.readOnly).toBe(true))
    expect(onDraftChange).not.toHaveBeenCalledWith('notes', false)
    expect(ask()).toBe(true)
    await act(async () => { settle(new Error('500')) })
    await screen.findByTestId('mcp-client-secret-error')
    expect(input()?.value).toBe(SECRET)
    expect(onDraftChange).not.toHaveBeenCalledWith('notes', false)
    let allowed: boolean | undefined
    act(() => { allowed = ask() })
    expect(allowed).toBe(false)
  })

  it('releases the leave guard when a refresh takes the field away from an open draft', () => {
    const onDraftChange = vi.fn()
    const at = (s: McpServer) => (
      <MemoryRouter initialEntries={['/capabilities?tab=mcp-servers']}>
        <McpRowClientSecret server={s} onDraftChange={onDraftChange} />
      </MemoryRouter>
    )
    const { rerender } = render(at(server('none')))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    expect(onDraftChange).toHaveBeenLastCalledWith('notes', true)
    rerender(at(server('config')))
    expect(input()).toBeNull()
    expect(onDraftChange).toHaveBeenLastCalledWith('notes', false)
    expect(document.body.innerHTML).not.toContain(SECRET)
  })

  it('hands Ask the agent no earlier failure once the row is redrawn for another client', async () => {
    // As the api client does: a failed request is journalled with its detail.
    recordError({ message: 'zzq-earlier-store-failure', source: 'api', detail: 'zzq-store-detail' })
    setSecret.mockRejectedValue(new Error('zzq-earlier-store-failure'))
    const { rerender } = draw(server('none'))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    fireEvent.click(screen.getByRole('button', { name: /save/i }))
    await screen.findByTestId('mcp-client-secret-error')
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
    rerender(
      <MemoryRouter initialEntries={['/capabilities?tab=mcp-servers']}>
        <McpRowClientSecret server={server('none', 'notes', { clientSecretTarget: 'another-client' })} />
      </MemoryRouter>,
    )
    expect(screen.getByTestId('mcp-client-secret-error').textContent).toMatch(/OAuth client changed/)
    fireEvent.click(screen.getByRole('button', { name: /ask the agent/i }))
    const prompt = vi.mocked(sendErrorToChat).mock.calls.at(-1)?.[0] ?? ''
    expect(prompt).toMatch(/OAuth client changed/)
    expect(prompt).not.toContain('zzq-earlier-store-failure')
    expect(prompt).not.toContain('zzq-store-detail')
  })

  it('drops an open draft when the row is redrawn for another OAuth client', () => {
    const { rerender } = draw(server('none'))
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    rerender(
      <MemoryRouter initialEntries={['/capabilities?tab=mcp-servers']}>
        <McpRowClientSecret server={server('none', 'notes', { clientSecretTarget: 'another-client' })} />
      </MemoryRouter>,
    )
    expect(input()).toBeNull()
    expect(screen.getByTestId('mcp-client-secret-error').textContent).toMatch(/OAuth client changed/)
    expect(setSecret).not.toHaveBeenCalled()
  })

  it('asks before a navigation discards a typed secret, and lets it go once discarded', async () => {
    let ask: ReturnType<typeof useMayLeaveForNavigation> = () => true
    function Probe() { ask = useMayLeaveForNavigation(); return null }
    render(
      <MemoryRouter>
        <NavigationLeaveGuardProvider>
          <Probe />
          <McpRowClientSecret server={server('none')} />
        </NavigationLeaveGuardProvider>
      </MemoryRouter>,
    )
    expect(ask()).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: /add/i }))
    fireEvent.change(input()!, { target: { value: SECRET } })
    let allowed: boolean | undefined
    act(() => { allowed = ask() })
    expect(allowed).toBe(false)
    fireEvent.click(await screen.findByRole('button', { name: /discard secret/i }))
    await waitFor(() => expect(input()).toBeNull())
    expect(ask()).toBe(true)
    expect(document.body.innerHTML).not.toContain(SECRET)
  })
})
