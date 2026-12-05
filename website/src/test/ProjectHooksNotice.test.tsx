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

import ProjectHooksNotice from '../pages/chat/ProjectHooksNotice'
import { isProjectHooksNotice } from '../pages/chat/projectHooksNoticeMatch'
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
    expect(getProjectHooksConsent).toHaveBeenCalledWith('/work/repo')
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
    expect(within(notice).getByText('BLOCKED-ROW-TEXT')).toBeTruthy()
    expect(within(notice).getByTestId('project-hooks-notice-toggle').textContent).toBe('Turn off')
    expect(within(notice).getByRole('button', { name: /ask the agent/i })).toBeTruthy()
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
    expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', false)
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
    await waitFor(() => expect(setProjectHooksConsent).toHaveBeenLastCalledWith('/work/repo', false))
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
    expect(setProjectHooksConsent).toHaveBeenCalledWith('/work/repo', true)
  })

  it('lists each hook event and command, read-only, behind Show commands', () => {
    render(<ProjectHooksNotice message={row('off')} askAgent={false} />)
    const list = screen.getByTestId('project-hooks-notice-commands')
    expect(list.tagName).toBe('DETAILS')
    expect(list.textContent).toContain('before a tool runs')
    expect(list.textContent).toContain('echo guard')
    expect(list.querySelectorAll('li')).toHaveLength(1)
  })
})
