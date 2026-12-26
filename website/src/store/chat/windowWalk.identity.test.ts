/** A walk for a switch that names a conversation reads every page of that one alone. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../api/client'
import type { ChatMessage } from '../../types'
import { walkWindowBackTo } from './windowWalk'

vi.mock('../../api/client')

const row = (mid: string) => ({ role: 'user', content: mid, cls: 'msg msg-u', ts: '2026-12-14T09:00:00+00:00', meta: { mid } }) as unknown as ChatMessage
const first = { key: 'a', boundedRead: true, readStartedAt: 0, messages: [row('m-9')], nextBefore: 8, hasMore: true, running: false, stopping: false, total: 9, queue: [] } as unknown as Parameters<typeof walkWindowBackTo>[1]
const older = { messages: [row('m-1'), row('m-8')], next_before: 0, has_more: false, total: 9 }
const newest = { messages: [row('m-9')], next_before: 8, has_more: true, total: 9 }
const read = api.chatSlotDetail as ReturnType<typeof vi.fn>

describe('walkWindowBackTo for a named conversation', () => {
  beforeEach(() => { read.mockReset() })

  it('names it on the older pages and on the last read of the newest one', async () => {
    read.mockResolvedValueOnce(older).mockResolvedValueOnce(newest)
    const walked = await walkWindowBackTo('a', first, [row('m-1')], undefined, undefined, '9f')
    expect(walked.messages.map(m => m.content)).toEqual(['m-1', 'm-8', 'm-9'])
    expect(read.mock.calls.map(call => [call[2], call[4]])).toEqual([[8, '9f'], [undefined, '9f']])
  })

  it('fails when a later page is of another one', async () => {
    const gone = Object.assign(new Error('not found'), { status: 404 })
    read.mockResolvedValueOnce(older).mockRejectedValueOnce(gone)
    await expect(walkWindowBackTo('a', first, [row('m-1')], undefined, undefined, '9f')).rejects.toBe(gone)
  })
})
