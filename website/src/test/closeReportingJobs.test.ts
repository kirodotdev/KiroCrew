/**
 * A chat that scheduled jobs report to asks before it closes, even with
 * "Confirm Before Closing Session" off, and names the jobs (#45688). While it is
 * closed their results arrive as notifications instead of in the chat. Only a
 * script job's result lands in the chat that owns it, so only script jobs ask.
 *
 * Which jobs count is read from the cached ['cron-jobs'] list at close time,
 * never fetched: no cached list, no prompt, exactly as before.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { closeConfirmPrompt, decideClosePrompt, reportingJobNames } from '../lib/closeConfirmPrompt'
import { queryClient } from '../api/queryClient'
import { cronJobsQuery } from '../api/cronJobsQuery'
import { api } from '../api/client'
import { confirmText } from './appConfirmStub'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import type { CronJob } from '../types'

const KEY = 'chat-1-1796203388'

function state(): RootState {
  return createTestStore({
    dashboard: { slots: [{ key: KEY, title: 'S1', messages: 2, running: false }] } as unknown as RootState['dashboard'],
    chat: { activeSlot: KEY, slotHistory: [] } as unknown as RootState['chat'],
  }).getState()
}

// A script job: the only kind whose result the server puts in the owning chat.
const job = (over: Partial<CronJob> = {}): CronJob => ({
  id: 'j1', name: 'Morning digest', message: 'digest', enabled: true, schedule: 'every 24h',
  last_status: 'ok', script: 'digest.py', session_key: `dashboard:${KEY}`, ...over,
})

const seed = (jobs: CronJob[]) => queryClient.setQueryData(cronJobsQuery.queryKey, jobs)

const ONE = 'The scheduled job “Morning digest” reports to this chat. While the chat is closed, '
  + 'its results arrive as notifications instead, until you reopen it.'

afterEach(() => {
  queryClient.removeQueries({ queryKey: cronJobsQuery.queryKey })
  vi.restoreAllMocks()
})

describe('closing a chat a scheduled job reports to', () => {
  it('asks with the setting off and names the job, on every close path', () => {
    seed([job()])
    const ask = closeConfirmPrompt(state(), KEY, { settingOn: false })
    expect(ask).not.toBeNull()
    expect(confirmText(ask!)).toContain(ONE)
    // The setting line is for a chat with nothing to name.
    expect(confirmText(ask!)).not.toContain('is turned on in Settings')
    // The ⌥⇧W alias (no busy check) asks too.
    expect(closeConfirmPrompt(state(), KEY, { settingOn: false, checkBusy: false })).not.toBeNull()
    // With the setting on the job line replaces the setting line.
    expect(confirmText(closeConfirmPrompt(state(), KEY, { settingOn: true })!)).toContain(ONE)
  })

  it('names the first three jobs and counts the rest', () => {
    seed(['A', 'B', 'C', 'D', 'E'].map((name, i) => job({ id: `j${i}`, name })))
    expect(confirmText(closeConfirmPrompt(state(), KEY, { settingOn: false })!))
      .toContain('The scheduled jobs “A”, “B”, “C”, and 2 more report to this chat.')
  })

  it('does not ask for a paused job, a job another chat owns or an ownerless one', () => {
    const others = [
      job({ id: 'paused', name: 'Paused', enabled: false }),
      job({ id: 'other', name: 'Another chat', session_key: 'dashboard:chat-9-1' }),
      job({ id: 'none', name: 'Ownerless', session_key: null }),
    ]
    expect(reportingJobNames(KEY, [...others, job()])).toEqual(['Morning digest'])
    seed(others)
    expect(closeConfirmPrompt(state(), KEY, { settingOn: false })).toBeNull()
  })

  it('does not ask for an agent job, whose result goes to its own tab and the bell', () => {
    const agent = job({ id: 'agent', name: 'Agent digest', script: null, command: null })
    expect(reportingJobNames(KEY, [agent])).toEqual([])
    seed([agent])
    expect(closeConfirmPrompt(state(), KEY, { settingOn: false })).toBeNull()
  })

  it('does not ask for a command job, whose output goes to the bell', () => {
    // A command wins over a script at run time, so one carrying both does not ask.
    const cmd = job({ id: 'cmd', name: 'Command', script: null, command: 'echo hi' })
    const both = job({ id: 'both', name: 'Both', command: 'echo hi' })
    expect(reportingJobNames(KEY, [cmd, both])).toEqual([])
  })

  it('does not ask for a silent script job, which delivers nowhere', () => {
    const silent = job({ id: 'silent', name: 'Quiet', silent: true })
    expect(reportingJobNames(KEY, [silent])).toEqual([])
    seed([silent])
    expect(closeConfirmPrompt(state(), KEY, { settingOn: false })).toBeNull()
  })

  it('asks for a script job with a channel or a pinned destination, which also lands in the chat', () => {
    const jobs = [
      job({ id: 'slack', name: 'Slack post', channel: 'C0TEAM123' }),
      job({ id: 'pin', name: 'Pinned', channel_type: 'telegram', target_id: 'user:42' }),
    ]
    expect(reportingJobNames(KEY, jobs)).toEqual(['Slack post', 'Pinned'])
    seed(jobs)
    expect(confirmText(closeConfirmPrompt(state(), KEY, { settingOn: false })!))
      .toContain('The scheduled jobs “Slack post” and “Pinned” report to this chat.')
  })

  it('asks for a channel-born chat, whose job is owned by the transport key of its folded tab', () => {
    // The server delivers `slack:<ts>`'s result into the `slack_<ts>` tab.
    const channel = job({ id: 'chan', name: 'Channel digest', session_key: 'slack:1712793600.000100' })
    expect(reportingJobNames('slack_1712793600.000100', [channel])).toEqual(['Channel digest'])
    expect(reportingJobNames(KEY, [channel])).toEqual([])
  })

  it('fails open with no cached job list, never fetching it, and reads the list at the next close', () => {
    const crons = vi.spyOn(api, 'crons')
    const preview = vi.spyOn(api, 'chatSlotClosePreview')
    const decide = vi.fn()
    decideClosePrompt(state, KEY, { settingOn: false }, decide)
    // Decided synchronously, without a prompt and without a request.
    expect(decide).toHaveBeenCalledWith(null)
    expect(crons).not.toHaveBeenCalled()
    expect(preview).not.toHaveBeenCalled()

    seed([job()])
    decideClosePrompt(state, KEY, { settingOn: false }, decide)
    expect(confirmText(decide.mock.calls[1][0])).toContain(ONE)
    expect(crons).not.toHaveBeenCalled()
  })
})
