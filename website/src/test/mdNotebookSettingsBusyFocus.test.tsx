/**
 * The md-notebook Settings and connect-form controls that run a request keep
 * keyboard focus while it runs. A native `disabled` control leaves the tab
 * order, so a keyboard user who pressed it would lose focus to the page body
 * until the request settled. Each control uses `aria-disabled` plus a busy
 * guard instead, and ignores a second press while the first request is in
 * flight. The controls that unmount when their request succeeds (the
 * Remove-vault confirm and Clear token) hand focus on rather than let it fall
 * to the page body, and the connect form takes it when it replaces Settings.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react'
import type { Vault } from '../apps/md-notebook/types'
import { i18nT } from '../i18n/t'

const h = vi.hoisted(() => ({ register: vi.fn(), unregister: vi.fn(), pickFolder: vi.fn() }))
vi.mock('../apps/md-notebook/api', () => ({
  ApiError: class extends Error {},
  notesApi: { pickFolder: h.pickFolder },
  knowledgeRegister: h.register,
  knowledgeUnregister: h.unregister,
}))

const { SettingsPage } = await import('../apps/md-notebook/SettingsPage')
const { ConnectVault } = await import('../apps/md-notebook/ConnectVault')

const baseProps = {
  vaults: [],
  activeVaultId: null,
  hasPat: false,
  hasGhAuth: false,
  autoSync: false,
  autoSyncMins: 5,
  autoCommit: false,
  syncPrefsError: null,
  shortcut: { key: 's', mod: true } as const,
  onClose: vi.fn(),
  onSwitchVault: vi.fn(),
  onConnect: vi.fn(),
  onForget: vi.fn(async () => {}),
  onSetKnowledge: vi.fn(async () => {}),
  onAutoSync: vi.fn(),
  onAutoSyncMins: vi.fn(),
  onAutoCommit: vi.fn(),
  onSetShortcut: vi.fn(),
  onRecordingChange: vi.fn(),
}

const ALPHA: Vault = {
  id: 'zz-a', name: 'zz-alpha', repo: 'zz/alpha', branch: 'main', localPath: '/zz/alpha', readOnly: false,
}
const BETA: Vault = {
  id: 'zz-b', name: 'zz-beta', repo: 'zz/beta', branch: 'main', localPath: '/zz/beta', readOnly: false,
}

beforeEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('md-notebook/SettingsPage busy focus', () => {
  it('keeps focus on the Save token button while it runs and ignores a second press', async () => {
    let settle: () => void = () => {}
    const onSetPat = vi.fn(() => new Promise<void>(resolve => { settle = resolve }))
    render(<SettingsPage {...baseProps} onSetPat={onSetPat} />)

    // Type a token so the field-empty native disable clears and the button is
    // reachable; find it by its accessible name.
    const input = screen.getByLabelText('Access token (optional)') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'zz-token' } })

    const button = screen.getByRole('button', { name: 'Save' })
    button.focus()
    fireEvent.click(button)

    // While busy the button is aria-disabled, NOT natively disabled, so it
    // stays in the tab order and keeps focus.
    await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'))
    expect(button).not.toBeDisabled()
    expect(button).toHaveFocus()

    // A second press while busy is ignored.
    fireEvent.click(button)

    settle()
    await waitFor(() => expect(button).not.toHaveAttribute('aria-disabled'))
    // Counted after the save settles, so a second save started by the second
    // press would already show here.
    expect(onSetPat).toHaveBeenCalledTimes(1)
  })

  it('keeps focus on a vault Knowledge switch while it runs and ignores a second press', async () => {
    let settle: (r: { sourceId: string; fileCount: number }) => void = () => {}
    h.register.mockReturnValue(new Promise(resolve => { settle = resolve }))
    const onSetKnowledge = vi.fn(async () => {})
    render(
      <SettingsPage
        {...baseProps}
        vaults={[ALPHA]}
        activeVaultId="zz-a"
        onSetPat={vi.fn()}
        onSetKnowledge={onSetKnowledge}
      />,
    )

    const toggle = screen.getByRole('switch', { name: /knowledge/i })
    toggle.focus()
    fireEvent.click(toggle)

    await waitFor(() => expect(toggle).toHaveAttribute('aria-disabled', 'true'))
    expect(toggle).not.toBeDisabled()
    expect(toggle).toHaveFocus()

    fireEvent.click(toggle)

    settle({ sourceId: 'zz-src', fileCount: 1 })
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    expect(h.register).toHaveBeenCalledTimes(1)
    expect(onSetKnowledge).toHaveBeenCalledTimes(1)
    expect(toggle).toHaveFocus()
  })

  it('keeps each vault Knowledge switch busy until its own request settles', async () => {
    const settles: Array<(r: { sourceId: string; fileCount: number }) => void> = []
    h.register.mockImplementation(() => new Promise(resolve => { settles.push(resolve) }))
    render(
      <SettingsPage
        {...baseProps}
        vaults={[ALPHA, BETA]}
        activeVaultId="zz-a"
        onSetPat={vi.fn()}
        onSetKnowledge={vi.fn(async () => {})}
      />,
    )
    const [first, second] = screen.getAllByRole('switch', { name: /knowledge/i })

    fireEvent.click(first)
    await waitFor(() => expect(first).toHaveAttribute('aria-disabled', 'true'))
    fireEvent.click(second)
    await waitFor(() => expect(second).toHaveAttribute('aria-disabled', 'true'))

    // Starting the second vault's request leaves the first one guarded.
    expect(first).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(first)
    expect(h.register).toHaveBeenCalledTimes(2)

    // The first request settling leaves the second one guarded.
    settles[0]({ sourceId: 'zz-src-a', fileCount: 1 })
    await waitFor(() => expect(first).not.toHaveAttribute('aria-disabled'))
    expect(second).toHaveAttribute('aria-disabled', 'true')

    settles[1]({ sourceId: 'zz-src-b', fileCount: 1 })
    await waitFor(() => expect(second).not.toHaveAttribute('aria-disabled'))
    expect(h.register).toHaveBeenCalledTimes(2)
  })

  it('keeps focus on the Remove-vault confirm while it runs, through a failure, and ignores a second press', async () => {
    let fail: (e: Error) => void = () => {}
    const onForget = vi.fn(() => new Promise<void>((_, reject) => { fail = reject }))
    render(
      <SettingsPage
        {...baseProps}
        vaults={[ALPHA, BETA]}
        activeVaultId="zz-a"
        onSetPat={vi.fn()}
        onForget={onForget}
      />,
    )
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[0])

    const confirm = screen.getByRole('button', { name: 'Remove it' })
    confirm.focus()
    fireEvent.click(confirm)

    await waitFor(() => expect(confirm).toHaveAttribute('aria-disabled', 'true'))
    expect(confirm).not.toBeDisabled()
    expect(confirm).toHaveFocus()

    fireEvent.click(confirm)

    // A refused removal keeps the confirm row, and focus stays on its button.
    fail(new Error('zz-forget-broke'))
    await waitFor(() => expect(confirm).not.toHaveAttribute('aria-disabled'))
    expect(onForget).toHaveBeenCalledTimes(1)
    expect(confirm).toHaveFocus()
  })

  it('hands focus to the Vaults heading when a removal succeeds and the confirm row goes away', async () => {
    render(
      <SettingsPage {...baseProps} vaults={[ALPHA, BETA]} activeVaultId="zz-a" onSetPat={vi.fn()} />,
    )
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[0])
    const confirm = screen.getByRole('button', { name: 'Remove it' })
    confirm.focus()
    fireEvent.click(confirm)

    await waitFor(() => expect(screen.queryByRole('button', { name: 'Remove it' })).toBeNull())
    expect(baseProps.onForget).toHaveBeenCalledWith('zz-a')
    expect(screen.getByText(i18nT('apps.mdNotebook.settings.vaultsSection'))).toHaveFocus()
  })

  it('keeps focus on Clear token while it runs and ignores a second press', async () => {
    let settle: () => void = () => {}
    const onSetPat = vi.fn(() => new Promise<void>(resolve => { settle = resolve }))
    render(<SettingsPage {...baseProps} hasPat onSetPat={onSetPat} />)

    const clear = screen.getByRole('button', { name: 'Clear' })
    clear.focus()
    fireEvent.click(clear)

    await waitFor(() => expect(clear).toHaveAttribute('aria-disabled', 'true'))
    expect(clear).not.toBeDisabled()
    expect(clear).toHaveFocus()

    fireEvent.click(clear)

    settle()
    await waitFor(() => expect(clear).not.toHaveAttribute('aria-disabled'))
    expect(onSetPat).toHaveBeenCalledTimes(1)
    expect(onSetPat).toHaveBeenCalledWith('')
  })

  it('hands focus to the access status line when Clear token succeeds and the button goes away', async () => {
    const onSetPat = vi.fn(async () => {})
    const { rerender } = render(<SettingsPage {...baseProps} hasPat onSetPat={onSetPat} />)
    const clear = screen.getByRole('button', { name: 'Clear' })
    clear.focus()
    fireEvent.click(clear)
    await screen.findByText(i18nT('apps.mdNotebook.settings.tokenCleared'))

    // The page refreshes its auth state from the reply, which unmounts Clear.
    rerender(<SettingsPage {...baseProps} hasPat={false} onSetPat={onSetPat} />)
    expect(screen.queryByRole('button', { name: 'Clear' })).toBeNull()
    expect(screen.getByText(i18nT('apps.mdNotebook.settings.authNone'))).toHaveFocus()
  })

  it('leaves focus where the user moved it while Clear token ran', async () => {
    let settle: () => void = () => {}
    const onSetPat = vi.fn(() => new Promise<void>(resolve => { settle = resolve }))
    const { rerender } = render(<SettingsPage {...baseProps} hasPat onSetPat={onSetPat} />)
    const clear = screen.getByRole('button', { name: 'Clear' })
    clear.focus()
    fireEvent.click(clear)
    const field = screen.getByLabelText('Access token (optional)')
    field.focus()

    settle()
    await screen.findByText(i18nT('apps.mdNotebook.settings.tokenCleared'))
    rerender(<SettingsPage {...baseProps} hasPat={false} onSetPat={onSetPat} />)
    expect(field).toHaveFocus()
  })
})

describe('md-notebook/ConnectVault busy focus', () => {
  it('keeps focus on the folder chooser while it is open and ignores a second press', async () => {
    let settle: (r: { path: string | null; cancelled: boolean }) => void = () => {}
    h.pickFolder.mockReturnValue(new Promise(resolve => { settle = resolve }))
    render(<ConnectVault onConnected={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: i18nT('apps.mdNotebook.connect.attachTab') }))

    // By its text, not its role name: the button sits inside the folder field's
    // <label>, which some test DOMs fold into the button's accessible name.
    const choose = screen
      .getByText(i18nT('apps.mdNotebook.connect.choose'))
      .closest('button') as HTMLButtonElement
    choose.focus()
    fireEvent.click(choose)

    await waitFor(() => expect(choose).toHaveAttribute('aria-disabled', 'true'))
    expect(choose).not.toBeDisabled()
    expect(choose).toHaveFocus()

    fireEvent.click(choose)

    settle({ path: '/zz/picked', cancelled: false })
    await waitFor(() => expect(choose).not.toHaveAttribute('aria-disabled'))
    expect(h.pickFolder).toHaveBeenCalledTimes(1)
    expect(choose).toHaveFocus()
  })

  it('takes focus on its title when it replaces Settings with focus on the page body', () => {
    render(<ConnectVault onConnected={vi.fn()} focusTitle />)
    expect(screen.getByText(i18nT('apps.mdNotebook.connect.title'))).toHaveFocus()
  })

  it('leaves focus alone on a fresh load, when it replaced nothing', () => {
    render(<ConnectVault onConnected={vi.fn()} />)
    expect(screen.getByText(i18nT('apps.mdNotebook.connect.title'))).not.toHaveFocus()
  })

  it('leaves focus alone when another control holds it', () => {
    const elsewhere = document.createElement('button')
    document.body.appendChild(elsewhere)
    elsewhere.focus()
    try {
      render(<ConnectVault onConnected={vi.fn()} focusTitle />)
      expect(elsewhere).toHaveFocus()
    } finally {
      elsewhere.remove()
    }
  })
})
