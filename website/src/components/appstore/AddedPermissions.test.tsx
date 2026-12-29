/** What an update adds: every permission the gateway can name has words, in both windows. */
import { cleanup, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import AddedPermissions from './AddedPermissions'
import TrustAppModal from './TrustAppModal'
import { addedBy, updateAskOf, withUpdateAsk, type AddedPermissionSet } from './updateAsk'

// Written for the gateway's own test (`test/test_app_update_ask.py`): each permission it asks for.
const ADDED = JSON.parse(readFileSync(join(__dirname, '../../../../test/fixtures/app_update_added.json'), 'utf8')) as Required<AddedPermissionSet>
const names = [...Object.keys(ADDED.permissions), 'desktop']
const ask = { version: '2.0.0', added: ADDED, consent: 'abc' }

afterEach(cleanup)

const listed = (root: HTMLElement) => [...root.querySelectorAll('[data-permission]')].map(row => row.getAttribute('data-permission'))

describe('AddedPermissions', () => {
  it('has words for each permission an update can add', () => {
    render(<AddedPermissions app="demo" added={ADDED} />)
    const root = screen.getByTestId('added-permissions')
    expect(listed(root)).toEqual(names)
    for (const name of names) {
      const row = root.querySelector(`[data-permission="${name}"]`) as HTMLElement
      expect(within(row).queryByText(name), name).toBeNull()
      expect(row.textContent?.trim(), name).not.toBe('')
    }
  })

  it('shows one it has no words for by its name', () => {
    render(<AddedPermissions app="demo" added={{ permissions: { somethingNew: true } }} />)
    expect(screen.getByText('somethingNew')).toBeInTheDocument()
  })

  it('names every window by what it is, and the one that opens by itself', () => {
    const windows = [
      { id: 'pet', kind: 'overlay', displays: 'all', openOnEnable: true }, { id: 'chat', kind: 'panel' },
      { id: 'snip', kind: 'panel' }, { id: 'worker', kind: 'background' },
    ]
    render(<AddedPermissions app="demo" added={{ desktop: { windows } }} />)
    const line = (text: RegExp) => screen.getByText(text).parentElement?.textContent
    expect(line(/over every display/)).toMatch(/^pet/)
    expect(line(/stay above your other windows/)).toMatch(/^chatsnip/)
    expect(line(/opens by itself/)).toMatch(/^pet/)
    expect(screen.getByText('worker').parentElement?.children).toHaveLength(2)
  })

  it('names the keys of a shortcut on every platform, with no new window too', () => {
    const own = { id: 'toggle', accelerator: 'Alt+M', platformAccelerators: { macos: 'CommandOrControl+Shift+M' } }
    const windowsOwn = { id: 'snap', accelerator: 'CommandOrControl+S', platformAccelerators: { windows: 'Alt+S' } }
    const shortcuts = [own, windowsOwn, { id: 'grab', accelerator: 'CommandOrControl+G' }]
    render(<AddedPermissions app="demo" added={{ desktop: { shortcuts } }} />)
    expect(screen.getByText('toggle').parentElement?.textContent).toBe('togglemacOS: Cmd+Shift+MWindows, Linux: Alt+M')
    expect(screen.getByText('snap').parentElement?.textContent).toBe('snapmacOS: Cmd+SWindows: Alt+SLinux: Ctrl+S')
    expect(screen.getByText('grab').parentElement?.textContent).toBe('grabCmd/Ctrl+G')
    expect(screen.queryByText(/opens by itself/)).toBeNull()
  })

  it('names of a changed chat launch what changed, and of a new one no key', () => {
    const launch = (chatLaunch: unknown) => {
      cleanup()
      render(<AddedPermissions app="demo" added={{ permissions: { chatLaunch } }} />)
      return screen.getByTestId('added-permissions').textContent ?? ''
    }
    expect(launch({ changed: true, agents: ['editor'] })).toContain('editor')
    expect(launch({ changed: true, agents: ['editor'], keyPrefix: 'demo-x-', gains: [{ agents: ['editor', 'writer'], memoryModes: ['persistent'] }] }))
      .toMatch(/editor.*keyPrefix: demo-x-.*memoryModes \(editor, writer\): persistent/)
    expect(launch({ changed: true, agents: ['editor'], folder: '' })).toMatch(/editor.*folder: ""/)
    const gains = [{ agents: ['editor'], memoryModes: ['persistent', 'incognito'] }, { agents: ['writer'], memoryModes: ['incognito'] }]
    expect(launch({ changed: true, gains })).toMatch(/memoryModes \(editor\): persistent, incognito.*memoryModes \(writer\): incognito/)
    expect(launch({ changed: true, keyPrefix: 'demo-x-' })).toContain('keyPrefix: demo-x-')
    const whole = { keyPrefix: 'demo-', agents: ['writer'], folder: 'Notes', memoryModes: ['persistent'] }
    expect(launch(whole)).toMatch(/writer.*Notes/)
    expect(launch(whole)).not.toMatch(/demo-|memoryModes/)
    expect(launch({ ...whole, memoryModes: ['persistent', 'temporary'] })).toContain('memoryModes: persistent, temporary')
  })

  it('is listed whole in the trust window, so its yes covers both', () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <TrustAppModal app={{ name: 'demo', retryInstalls: true, replacesInstalled: true, adds: ask }}
          pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />
      </QueryClientProvider>,
    )
    expect(listed(within(screen.getByRole('dialog')).getByTestId('added-permissions'))).toEqual(names)
  })
})

describe('updateAsk', () => {
  const refused = Object.assign(new Error('asks for more'), { body: JSON.stringify({ code: 'app_update_adds_permissions', ...ask }) })

  it('reads the list off a rejected call, a stream result and a trust refusal', () => {
    expect(updateAskOf(refused)).toEqual(ask)
    expect(updateAskOf({ code: 'app_update_adds_permissions', ...ask })).toEqual(ask)
    const trust = { code: 'app_execution_denied', ...ask }
    expect([updateAskOf(trust), addedBy(trust)]).toEqual([null, ask])
    expect(addedBy(new Error('x'))).toBeNull()
  })

  it('repeats the call with the yes, and asks again when the list changed', async () => {
    const call = vi.fn()
      .mockRejectedValueOnce(refused)
      .mockResolvedValueOnce({ code: 'app_update_adds_permissions', ...ask, consent: 'def' })
      .mockResolvedValueOnce({ ok: true })
    const asked = vi.fn().mockResolvedValue(true)
    expect(await withUpdateAsk(call, asked)).toEqual({ declined: false, result: { ok: true } })
    expect(call.mock.calls).toEqual([[undefined], ['abc'], ['def']])
    expect(asked).toHaveBeenCalledTimes(2)
  })

  it('stops at a no, and passes any other failure on', async () => {
    const call = vi.fn().mockRejectedValue(refused)
    expect(await withUpdateAsk(call, () => Promise.resolve(false))).toEqual({ declined: true })
    expect(call).toHaveBeenCalledTimes(1)
    // A no forgets every yes given on the way: the next press starts with none.
    const later = vi.fn()
      .mockRejectedValueOnce(refused).mockRejectedValueOnce(refused).mockResolvedValueOnce({ ok: true })
    const answers = [true, false]
    expect(await withUpdateAsk(later, () => Promise.resolve(answers.shift()!))).toEqual({ declined: true })
    await withUpdateAsk(later, () => Promise.resolve(true))
    expect(later.mock.calls).toEqual([[undefined], ['abc'], [undefined]])
    await expect(withUpdateAsk(() => Promise.reject(new Error('busy')), () => Promise.resolve(true))).rejects.toThrow('busy')
  })
})
