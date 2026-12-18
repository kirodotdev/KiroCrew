import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const setProjectHooksConsent = vi.fn()
const getProjectHooksConsent = vi.fn()
vi.mock('../api/client', () => ({
  api: {
    setProjectHooksConsent: (...a: unknown[]) => setProjectHooksConsent(...a),
    getProjectHooksConsent: (...a: unknown[]) => getProjectHooksConsent(...a),
  },
}))

import { ApiError } from '../api/apiError'
import ProjectHooksNotice from '../pages/chat/ProjectHooksNotice'
import { isNewestProjectHooksRow, isProjectHooksNotice } from '../pages/chat/projectHooksNoticeMatch'
import type { ChatMessage } from '../types'

const row = (state: string, folder = '/work/repo'): ChatMessage =>
  ({
    role: 'notice',
    content: 'ℹ Project hooks are running because you trusted this folder in kiro-cli.',
    meta: {
      kind: 'spec_hooks',
      project_hooks: state,
      project_hooks_folder: folder,
      project_hooks_commands: [{ event: 'PreToolUse', when: 'before a tool runs', command: 'echo guard' }, { bad: 1 }],
    },
  }) as unknown as ChatMessage

describe('ProjectHooksNotice', () => {
  beforeEach(() => {
    setProjectHooksConsent.mockReset()
    getProjectHooksConsent.mockReset()
  })
  afterEach(() => setProjectHooksConsent.mockReset())

  it('says it could not check when the read fails, and keeps the row state', async () => {
    getProjectHooksConsent.mockRejectedValue(new Error('folder is not an existing directory'))
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    await waitFor(() =>
      expect(screen.getByTestId('project-hooks-notice-read-error').textContent).toContain('could not check'),
    )
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn on')
  })

  it('never lets an older read undo a newer save', async () => {
    let answerMountRead: (v: { state: string; enabled: boolean }) => void = () => {}
    getProjectHooksConsent
      .mockImplementationOnce(() => new Promise((resolve) => { answerMountRead = resolve }))
      .mockResolvedValue({ state: 'on', enabled: true })
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: true })
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off'))
    answerMountRead({ state: 'unset', enabled: false })  // the stale "off" arrives last
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off')
  })

  it('shows the real state on a reloaded row, not the state it was written in', async () => {
    // Turned on earlier, then the chat reloaded: the row still says off.
    getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: true })
    const message = row('off')
    ;(message.meta as Record<string, unknown>).project_hooks_saved_text =
      'ℹ Project hooks are running because you turned them on for this folder.'
    render(<ProjectHooksNotice message={message} askAgent={false} />)
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off'))
    expect(document.body.textContent).toContain('running because you turned them on')
    expect(getProjectHooksConsent).toHaveBeenCalledWith('/work/repo', 'kas')
  })

  it('reads back the Claude settings tier on a Claude settings row', async () => {
    // KAS hooks run in this folder, but its Claude settings file is still held.
    getProjectHooksConsent.mockImplementation(async (_f: string, tier: string) =>
      tier === 'claude' ? { state: 'on', enabled: false } : { state: 'on', enabled: true },
    )
    const claudeRow = row('off')
    ;(claudeRow.meta as Record<string, unknown>).project_hooks_tier = 'claude'
    render(<ProjectHooksNotice message={claudeRow} askAgent={false} />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalledWith('/work/repo', 'claude'))
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn on')
  })

  it('reads a Claude card back for the files its row listed', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: false })
    const claudeRow = row('off')
    const meta = claudeRow.meta as Record<string, unknown>
    meta.project_hooks_tier = 'claude'
    meta.project_hooks_claude_prints = { 'settings.local.json': 'a'.repeat(64) }
    render(<ProjectHooksNotice message={claudeRow} askAgent={false} />)
    await waitFor(() =>
      expect(getProjectHooksConsent).toHaveBeenCalledWith('/work/repo', 'claude', undefined, ['settings.local.json']),
    )
  })

  it('keeps the KAS row on while only the Claude settings are held', async () => {
    getProjectHooksConsent.mockImplementation(async (_f: string, tier: string) =>
      tier === 'claude' ? { state: 'on', enabled: false } : { state: 'on', enabled: true },
    )
    render(<ProjectHooksNotice message={row('on')} askAgent={false} />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalledWith('/work/repo', 'kas'))
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off')
  })

  it('offers only Turn off on a blocked row, even after a read-back', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'off', enabled: false, blocked: true })
    const r = row('blocked')
    render(<ProjectHooksNotice message={r} askAgent={false} />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalled())
    await new Promise((res) => setTimeout(res, 0))
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off')
    expect(isProjectHooksNotice(r)).toBe(true)
  })

  it('renders a blocked row in the blocked tone with Turn off and the agent hand-off', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: true, blocked: true })
    const r = row('blocked')
    r.content = 'ℹ BLOCKED-ROW-TEXT'
    render(<ProjectHooksNotice message={r} askAgent />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalled())
    await act(async () => {})
    const notice = screen.getByTestId('project-hooks-notice-blocked')
    // The failed read is announced: an ErrorNotice alert inside the one card.
    const alert = within(notice).getByRole('alert')
    expect(alert.getAttribute('data-testid')).toBe('project-hooks-notice-blocked-error')
    expect(within(alert).getByText('BLOCKED-ROW-TEXT')).toBeTruthy()
    expect(within(alert).getByRole('button', { name: /ask the agent/i })).toBeTruthy()
    expect(screen.getAllByTestId('notice-card')).toHaveLength(1)
    expect(within(notice).getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off')
  })

  it.each(['off', 'on', 'kiro_cli'])('announces no alert on a %s row', async (state) => {
    getProjectHooksConsent.mockResolvedValue({ state, enabled: state !== 'off', blocked: false })
    render(<ProjectHooksNotice message={row(state)} askAgent />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByTestId('project-hooks-notice-toggle')).toBeTruthy()
  })

  it('says the hooks run once a blocked row reads again', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: true, blocked: false })
    const r = row('blocked')
    r.content = 'BLOCKED-ROW-TEXT'
    ;(r.meta as Record<string, unknown>).project_hooks_on_text = 'ON-TEXT-FROM-GATEWAY'
    render(<ProjectHooksNotice message={r} askAgent={false} />)
    await waitFor(() => expect(screen.getByText('ON-TEXT-FROM-GATEWAY')).toBeTruthy())
    expect(document.body.textContent).not.toContain('BLOCKED-ROW-TEXT')
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off')
  })

  it('clears a blocked card by itself once the gateway reads the file again', async () => {
    vi.useFakeTimers()
    try {
      getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: true, blocked: true })
      const r = row('blocked')
      r.content = 'BLOCKED-ROW-TEXT'
      ;(r.meta as Record<string, unknown>).project_hooks_on_text = 'ON-TEXT-FROM-GATEWAY'
      render(<ProjectHooksNotice message={r} askAgent={false} />)
      await act(async () => {})
      expect(screen.getByTestId('project-hooks-notice-blocked')).toBeTruthy()
      const card = screen.getByTestId('notice-card')
      expect(card.getAttribute('data-tone')).toBe('blocked')
      getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: true, blocked: false })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15_000)
      })
      expect(screen.getByText('ON-TEXT-FROM-GATEWAY')).toBeTruthy()
      expect(screen.queryByTestId('project-hooks-notice-blocked')).toBeNull()
      // The same card stays mounted; only its tone and text change.
      expect(screen.getByTestId('notice-card')).toBe(card)
      expect(card.getAttribute('data-tone')).toBe('info')
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows the gateway blocked text when a Turn on lands blocked', async () => {
    getProjectHooksConsent.mockResolvedValueOnce({ state: 'unset', enabled: false, blocked: false })
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: true })
    const r = row('off')
    const meta = r.meta as Record<string, unknown>
    meta.project_hooks_blocked_text = 'BLOCKED-TEXT-FROM-GATEWAY'
    render(<ProjectHooksNotice message={r} askAgent={false} />)
    getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: false, blocked: true })
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() => expect(screen.getByText('BLOCKED-TEXT-FROM-GATEWAY')).toBeTruthy())
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off')
  })

  it('matches only its own tags', () => {
    expect(isProjectHooksNotice(row('kiro_cli'))).toBe(true)
    expect(isProjectHooksNotice(row('other'))).toBe(false)
    expect(isProjectHooksNotice(row('off', ''))).toBe(false)
    expect(isProjectHooksNotice({ ...row('off'), role: 'assistant' } as ChatMessage)).toBe(false)
  })

  it('turns hooks off for the row folder when kiro-cli started them', async () => {
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: false })
    render(<ProjectHooksNotice message={row('kiro_cli')} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-saved')).toBeTruthy())
    expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', false, 'kas', {})
  })

  it('records a Claude settings row choice for the Claude tier only', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'unset', enabled: false })
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: true })
    const claudeRow = row('off')
    const meta = claudeRow.meta as Record<string, unknown>
    meta.project_hooks_tier = 'claude'
    meta.project_hooks_claude_prints = { 'settings.json': 'a'.repeat(64) }
    render(<ProjectHooksNotice message={claudeRow} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    // The yes names the digests the row showed, so a changed file is refused.
    await waitFor(() =>
      expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', true, 'claude', {
        prints: { 'settings.json': 'a'.repeat(64) },
      }),
    )
  })

  it('says the settings changed when the gateway refuses a stale Turn on', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'unset', enabled: false })
    setProjectHooksConsent.mockImplementation(async () => {
      throw new ApiError(409, 'changed', JSON.stringify({ error: 'changed', code: 'project_hooks_consent_stale' }))
    })
    const claudeRow = row('off')
    ;(claudeRow.meta as Record<string, unknown>).project_hooks_tier = 'claude'
    render(<ProjectHooksNotice message={claudeRow} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() =>
      expect(screen.getByTestId('project-hooks-notice-error').textContent).toContain('changed after this row'),
    )
    // The step leads, and the heading names the tier this card changes.
    const error = screen.getByTestId('project-hooks-notice-error').textContent ?? ''
    expect(error).toContain("Couldn't change Claude Code settings")
    expect(error).toContain("Start a new chat to see this folder's current settings.")
  })

  it('keeps the project hooks heading on a KAS card', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'unset', enabled: false })
    setProjectHooksConsent.mockImplementation(async () => {
      throw new ApiError(409, 'changed', JSON.stringify({ error: 'changed', code: 'project_hooks_consent_changed' }))
    })
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() =>
      expect(screen.getByTestId('project-hooks-notice-error').textContent).toContain(
        "Couldn't change project hooks",
      ),
    )
  })

  it('says the new state next to Saved after a successful Turn on', async () => {
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: true })
    const message = row('off')
    ;(message.meta as Record<string, unknown>).project_hooks_saved_text =
      'ℹ Project hooks are running because you turned them on for this folder.'
    render(<ProjectHooksNotice message={message} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-saved')).toBeTruthy())
    expect(document.body.textContent).toContain('running because you turned them on')
    expect(document.body.textContent).not.toContain('are off for this folder')
    // The opposite link stays, so the owner can undo the click from the same card.
    const undo = screen.getByTestId('project-hooks-notice-toggle')
    expect(undo.textContent).toBe('Turn off')
    fireEvent.click(undo)
    await waitFor(() => expect(setProjectHooksConsent).toHaveBeenLastCalledWith('/work/repo', false, 'kas', {}))
    // Back to the row's own state: its own text, and Turn on again.
    await waitFor(() =>
      expect(document.body.textContent).not.toContain('running because you turned them on'),
    )
    expect(document.body.textContent).toContain('trusted this folder in kiro-cli')
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn on')
  })

  it('turns hooks on from the off row and shows a refusal', async () => {
    setProjectHooksConsent.mockImplementation(async () => { throw new Error('refused') })
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-error').textContent).toContain('Reload the page'))
    expect(screen.getByTestId('project-hooks-notice-error').textContent).not.toContain('refused')
    expect(screen.getByTestId('project-hooks-notice-error-details').textContent).toContain('refused')
    expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', true, 'kas', {})
  })

  it('turns on only the hooks its row was drawn from, and says so when they changed', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'unset', enabled: false, blocked: false })
    setProjectHooksConsent.mockImplementation(async () => {
      throw new ApiError(409, 'changed', JSON.stringify({ error: 'changed', code: 'project_hooks_consent_changed' }))
    })
    const r = row('off')
    ;(r.meta as Record<string, unknown>).project_hooks_fingerprint = 'f'.repeat(64)
    render(<ProjectHooksNotice message={r} askAgent={false} />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalled())
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() =>
      expect(screen.getByTestId('project-hooks-notice-error').textContent).toContain('Send a message to see the new list'),
    )
    expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', true, 'kas', {
      fingerprint: 'f'.repeat(64),
    })
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn on')
  })

  it('offers no click when its own record of choices cannot be read, and names the file', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'off', enabled: false, blocked: true, record_blocked: true })
    const r = row('on')
    ;(r.meta as Record<string, unknown>).project_hooks_record_text =
      'ℹ Blocked: Kiro Crew can\'t read its record of your hook choices. Delete /data/project_hooks_consent.json to start over.'
    render(<ProjectHooksNotice message={r} askAgent />)
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-blocked')).toBeTruthy())
    const alert = within(screen.getByTestId('project-hooks-notice-blocked')).getByRole('alert')
    expect(alert.textContent).toContain('Delete /data/project_hooks_consent.json to start over.')
    expect(screen.queryByTestId('project-hooks-notice-toggle')).toBeNull()
  })

  it.each(['off', 'on', 'blocked'])('draws an older %s row as plain history: no link, no alert, no read-back', async (state) => {
    getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: true, blocked: true })
    const r = row(state)
    r.content = 'ℹ OLD-ROW-TEXT'
    render(<ProjectHooksNotice message={r} askAgent live={false} />)
    await act(async () => {})
    expect(screen.getByTestId('project-hooks-notice-history').textContent).toContain('OLD-ROW-TEXT')
    expect(screen.queryByTestId('project-hooks-notice-toggle')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(getProjectHooksConsent).not.toHaveBeenCalled()
  })

  it('keeps only the newest project-hooks row of a chat live', () => {
    const first = row('blocked')
    first.ts = '1'
    const reply = { role: 'assistant', content: 'ok', ts: '2' } as ChatMessage
    const second = row('on')
    second.ts = '3'
    const messages = [first, reply, second]
    expect(isNewestProjectHooksRow(first, messages)).toBe(false)
    expect(isNewestProjectHooksRow(second, messages)).toBe(true)
  })

  it('keeps the newest row of each folder live when a chat moves between folders', () => {
    const a1 = row('off', '/work/a')
    a1.ts = '1'
    const b1 = row('on', '/work/b')
    b1.ts = '2'
    const a2 = row('on', '/work/a')
    a2.ts = '3'
    expect(isNewestProjectHooksRow(a1, [a1, b1])).toBe(true)
    expect(isNewestProjectHooksRow(b1, [a1, b1])).toBe(true)
    expect(isNewestProjectHooksRow(a1, [a1, b1, a2])).toBe(false)
    expect(isNewestProjectHooksRow(b1, [a1, b1, a2])).toBe(true)
  })

  it('keeps a folder\'s Claude settings card and its KAS card live on their own', () => {
    const kas = row('on')
    kas.ts = '1'
    const claude = row('off')
    claude.ts = '2'
    ;(claude.meta as Record<string, unknown>).project_hooks_tier = 'claude'
    const kasAgain = row('on')
    kasAgain.ts = '3'
    expect(isNewestProjectHooksRow(kas, [kas, claude])).toBe(true)
    expect(isNewestProjectHooksRow(claude, [kas, claude])).toBe(true)
    // A newer KAS row replaces only the older KAS row, never the Claude one.
    expect(isNewestProjectHooksRow(claude, [kas, claude, kasAgain])).toBe(true)
    expect(isNewestProjectHooksRow(kas, [kas, claude, kasAgain])).toBe(false)
  })

  it('keeps a folder\'s KAS card and each harness backend card live on their own', () => {
    const harness = (backend: string, ts: string) => {
      const r = row('on', '/work/repo')
      r.ts = ts
      ;(r.meta as Record<string, unknown>).project_hooks_tier = 'harness'
      ;(r.meta as Record<string, unknown>).project_hooks_backend = backend
      return r
    }
    const kas = row('on', '/work/repo')
    kas.ts = '1'
    const oc = harness('opencode', '2')
    const mimo = harness('mimocode', '3')
    const messages = [kas, oc, mimo]
    // Three independent identities in one folder: each stays live, none displaces another.
    expect(isNewestProjectHooksRow(kas, messages)).toBe(true)
    expect(isNewestProjectHooksRow(oc, messages)).toBe(true)
    expect(isNewestProjectHooksRow(mimo, messages)).toBe(true)
    // A newer KAS row supersedes only the older KAS row, leaving both harness cards live.
    const kas2 = row('off', '/work/repo')
    kas2.ts = '4'
    const after = [kas, oc, mimo, kas2]
    expect(isNewestProjectHooksRow(kas, after)).toBe(false)
    expect(isNewestProjectHooksRow(kas2, after)).toBe(true)
    expect(isNewestProjectHooksRow(oc, after)).toBe(true)
    expect(isNewestProjectHooksRow(mimo, after)).toBe(true)
  })

  it('turns a blocked folder off from its blocked card', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'on', enabled: true, blocked: true })
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: false })
    const r = row('blocked')
    r.content = 'ℹ BLOCKED-ROW-TEXT'
    ;(r.meta as Record<string, unknown>).project_hooks_saved_text = 'ℹ OFF-TEXT-FROM-GATEWAY'
    render(<ProjectHooksNotice message={r} askAgent />)
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-blocked')).toBeTruthy())
    getProjectHooksConsent.mockResolvedValue({ state: 'off', enabled: false, blocked: false })
    fireEvent.click(within(screen.getByTestId('project-hooks-notice-blocked')).getByTestId('project-hooks-notice-toggle'))
    await waitFor(() => expect(screen.getByText('OFF-TEXT-FROM-GATEWAY')).toBeTruthy())
    expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', false, 'kas', {})
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn on')
  })

  it('names its own chat when it saves, so that chat does not repeat the result', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'unset', enabled: false, blocked: false })
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: true })
    const r = row('off')
    ;(r.meta as Record<string, unknown>).project_hooks_chat = 'chat-7'
    render(<ProjectHooksNotice message={r} askAgent={false} />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalled())
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() =>
      expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', true, 'kas', { chat: 'chat-7' }),
    )
  })

  it('tells the owner to start a new chat when the config changed under the card', async () => {
    // A 409 `project_hooks_config_changed`: the bytes moved between the card and the
    // click. Reloading re-shows the same stale card, so the copy must say to start a new
    // chat in this folder, never "Reload the page".
    setProjectHooksConsent.mockImplementation(async () => {
      throw new ApiError(409, 'config changed', JSON.stringify({ code: 'project_hooks_config_changed' }))
    })
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() =>
      expect(screen.getByTestId('project-hooks-notice-error').textContent).toContain('new chat in this folder'),
    )
    expect(screen.getByTestId('project-hooks-notice-error').textContent).not.toContain('Reload the page')
  })

  it('says it cannot approve a blocked config, not that the config changed', async () => {
    setProjectHooksConsent.mockImplementation(async () => {
      throw new ApiError(409, 'blocked', JSON.stringify({ code: 'project_hooks_config_blocked' }))
    })
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() =>
      expect(screen.getByTestId('project-hooks-notice-error').textContent).toContain('cannot approve'),
    )
    const text = screen.getByTestId('project-hooks-notice-error').textContent ?? ''
    expect(text).not.toContain('Reload the page')
    expect(text).not.toContain('changed since this card')
  })

  it('reads each card back for its own tier: harness with its backend, Claude with its files', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'unset', enabled: false })
    const harness = row('off')
    Object.assign(harness.meta as Record<string, unknown>, {
      project_hooks_tier: 'harness',
      project_hooks_backend: 'opencode',
    })
    const { unmount } = render(<ProjectHooksNotice message={harness} askAgent={false} />)
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalledWith('/work/repo', 'harness', 'opencode'))
    unmount()
    const claude = row('off')
    Object.assign(claude.meta as Record<string, unknown>, {
      project_hooks_tier: 'claude',
      project_hooks_claude_prints: { 'settings.json': 'a'.repeat(64) },
    })
    render(<ProjectHooksNotice message={claude} askAgent={false} />)
    await waitFor(() =>
      expect(getProjectHooksConsent).toHaveBeenCalledWith('/work/repo', 'claude', undefined, ['settings.json']),
    )
  })

  it('a harness card sends its tier, backend and the digest as a one-entry prints map', async () => {
    setProjectHooksConsent.mockResolvedValue({ ok: true, enabled: true })
    const message = row('off')
    const digest = 'a'.repeat(64)
    Object.assign(message.meta as Record<string, unknown>, {
      project_hooks_tier: 'harness',
      project_hooks_backend: 'opencode',
      project_hooks_digest: digest,
    })
    render(<ProjectHooksNotice message={message} askAgent={false} />)
    fireEvent.click(screen.getByTestId('project-hooks-notice-toggle'))
    await waitFor(() => expect(screen.getByTestId('project-hooks-notice-saved')).toBeTruthy())
    expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', true, 'harness', {
      backend: 'opencode',
      prints: { opencode: digest },
    })
  })

  it('lists each hook event and command, read-only, behind Show commands', async () => {
    getProjectHooksConsent.mockResolvedValue({ state: 'unset', enabled: false })
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    const card = screen.getByTestId('notice-card')
    const show = within(card).getByTestId('project-hooks-notice-show-commands')
    expect(within(card).getByTestId('project-hooks-notice-toggle')).toBeTruthy()
    expect(show.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByTestId('project-hooks-notice-commands')).toBeNull()
    fireEvent.click(show)
    const list = within(card).getByTestId('project-hooks-notice-commands')
    expect(list.textContent).toContain('before a tool runs')
    expect(list.textContent).toContain('echo guard')
    expect(list.querySelectorAll('li')).toHaveLength(1)
    expect(show.getAttribute('aria-expanded')).toBe('true')
    // Let the mount read-back settle inside act() so it does not warn after the test.
    await waitFor(() => expect(getProjectHooksConsent).toHaveBeenCalled())
  })
})
