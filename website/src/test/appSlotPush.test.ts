/**
 * The dashboard socket's per-slot change signal for app embeds: an app is
 * signalled for the slots it owns and for those its declared `slots:*` scopes
 * admit, the signal carries nothing, owner and origin are read at delivery,
 * and connectivity reaches every watcher.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  createAppSlotPush,
  grantedEvents,
  noteAppSlotChanged,
  noteAppSlotFrame,
  noteAppSlotRows,
  resetAppSlotPushForTests,
  setAppSlotPushConnected,
} from '../utils/appSlotPush'
import type { ChatSlot } from '../types'

const owners = new Map<string, string>()
const listed = new Map<string, Partial<ChatSlot>>()
const origins = new Map<string, string>()

function watcher() {
  return { onChange: vi.fn(), onConnection: vi.fn() }
}

beforeEach(() => {
  owners.clear()
  listed.clear()
  origins.clear()
  resetAppSlotPushForTests(
    (key) => owners.get(key) ?? null,
    (key) => listed.get(key) ?? null,
    (key) => origins.get(key) ?? null,
  )
})

afterEach(() => {
  resetAppSlotPushForTests()
})

describe('appSlotPush', () => {
  it('signals a slot change to the app that owns the slot, with no payload', () => {
    owners.set('s1', 'spec-builder')
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotFrame('chat_chunk', { slot: 's1', content: 'secret text' })
    expect(w.onChange).toHaveBeenCalledTimes(1)
    expect(w.onChange).toHaveBeenCalledWith()
  })

  it('signals a stream catch-up by slot key, still gated on ownership', () => {
    owners.set('s1', 'spec-builder')
    owners.set('s2', 'other-app')
    const w1 = watcher()
    const w2 = watcher()
    createAppSlotPush('spec-builder').watch('s1', w1)
    createAppSlotPush('spec-builder').watch('s2', w2)
    noteAppSlotChanged('s1')
    noteAppSlotChanged('s2')
    expect(w1.onChange).toHaveBeenCalledTimes(1)
    expect(w2.onChange).not.toHaveBeenCalled()
  })

  it('signals a resolved elicitation, which rewrites its card row', () => {
    owners.set('s1', 'spec-builder')
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotFrame('elicitation_resolved', { id: 'r1', action: 'accept', slot: 's1' })
    expect(w.onChange).toHaveBeenCalledTimes(1)
  })

  it('signals a title change, which names its slot in `key`', () => {
    owners.set('s1', 'spec-builder')
    owners.set('s2', 'other-app')
    const w1 = watcher()
    const w2 = watcher()
    createAppSlotPush('spec-builder').watch('s1', w1)
    createAppSlotPush('spec-builder').watch('s2', w2)
    noteAppSlotFrame('slot_title', { key: 's1', title: 'Renamed' })
    noteAppSlotFrame('slot_title', { key: 's2', title: 'Renamed' })
    expect(w1.onChange).toHaveBeenCalledTimes(1)
    expect(w2.onChange).not.toHaveBeenCalled()
  })

  it('does not read `key` as the slot for frames that name it in `slot`', () => {
    owners.set('s1', 'spec-builder')
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotFrame('chat_message', { key: 's1' })
    expect(w.onChange).not.toHaveBeenCalled()
  })

  it('does not signal an app for a slot another app owns', () => {
    owners.set('s1', 'other-app')
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotFrame('chat_message', { slot: 's1' })
    expect(w.onChange).not.toHaveBeenCalled()
  })

  it('does not signal any app for an unowned or unlisted slot', () => {
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotFrame('chat_message', { slot: 's1' })
    expect(w.onChange).not.toHaveBeenCalled()
  })

  it('reads ownership at delivery, so a slot that changes hands stops signalling', () => {
    owners.set('s1', 'spec-builder')
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotFrame('chat_done', { slot: 's1' })
    owners.set('s1', 'other-app')
    noteAppSlotFrame('chat_done', { slot: 's1' })
    expect(w.onChange).toHaveBeenCalledTimes(1)
  })

  it('ignores frames that do not change the slot read, and frames for other slots', () => {
    owners.set('s1', 'spec-builder')
    owners.set('s2', 'spec-builder')
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotFrame('voice_chunk', { slot: 's1' })
    noteAppSlotFrame('subagent_spawn', { slot: 's1' })
    noteAppSlotFrame('chat_chunk', { slot: 's2' })
    noteAppSlotFrame('chat_chunk', null)
    noteAppSlotFrame('chat_chunk', { slot: 42 })
    expect(w.onChange).not.toHaveBeenCalled()
  })

  it('stops signalling once unwatched', () => {
    owners.set('s1', 'spec-builder')
    const w = watcher()
    const off = createAppSlotPush('spec-builder').watch('s1', w)
    off()
    noteAppSlotFrame('chat_chunk', { slot: 's1' })
    setAppSlotPushConnected(true)
    expect(w.onChange).not.toHaveBeenCalled()
    expect(w.onConnection).not.toHaveBeenCalled()
  })

  it('reports connectivity to every watcher, and again on each reconnect', () => {
    owners.set('s1', 'spec-builder')
    const push = createAppSlotPush('spec-builder')
    const w = watcher()
    push.watch('s1', w)
    expect(push.connected('s1')).toBe(false)
    setAppSlotPushConnected(true)
    setAppSlotPushConnected(true)
    expect(push.connected('s1')).toBe(true)
    setAppSlotPushConnected(false)
    expect(push.connected('s1')).toBe(false)
    expect(w.onConnection.mock.calls).toEqual([[true], [true], [false]])
  })

  it('reads a slot the app does not own, or one not listed yet, as not live', () => {
    owners.set('theirs', 'ops-mission-control')
    const push = createAppSlotPush('spec-builder')
    const mine = watcher()
    const theirs = watcher()
    const unlisted = watcher()
    owners.set('mine', 'spec-builder')
    push.watch('mine', mine)
    push.watch('theirs', theirs)
    push.watch('unlisted', unlisted)
    setAppSlotPushConnected(true)
    expect(push.connected('mine')).toBe(true)
    expect(push.connected('theirs')).toBe(false)
    expect(push.connected('unlisted')).toBe(false)
    expect(mine.onConnection.mock.calls).toEqual([[true]])
    expect(theirs.onConnection.mock.calls).toEqual([[false]])
    expect(unlisted.onConnection.mock.calls).toEqual([[false]])
    // Ownership is read live: the slot arriving in the list makes it live.
    owners.set('unlisted', 'spec-builder')
    expect(push.connected('unlisted')).toBe(true)
  })

  it('signals a watched slot when its listed row shows a new row or a new turn', () => {
    owners.set('s1', 'spec-builder')
    listed.set('s1', { key: 's1', messages: 0, running: false })
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotRows([{ key: 's1', messages: 0, running: false }])
    expect(w.onChange).not.toHaveBeenCalled()
    noteAppSlotRows([{ key: 's1', messages: 1, running: true }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
    expect(w.onChange).toHaveBeenCalledWith()
    noteAppSlotRows([{ key: 's1', messages: 1, running: true }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
  })

  it('signals on the first row of a slot that was not listed at watch time', () => {
    // A page creates a session, mounts the embed and posts at once: the first
    // list that names the slot can already carry the posted row.
    owners.set('s1', 'spec-builder')
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotRows([{ key: 's1', messages: 1, running: true }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
    noteAppSlotRows([{ key: 's1', messages: 1, running: true }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
  })

  it('takes the row this tab lists at watch time as the baseline', () => {
    // The embed read the slot at mount, so a list that repeats the listed row
    // is quiet, and the page's post right after the mount is the change.
    owners.set('s1', 'spec-builder')
    listed.set('s1', { key: 's1', messages: 0, running: false, queue_depth: 0 })
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotRows([{ key: 's1', messages: 0, running: false, queue_depth: 0 }])
    expect(w.onChange).not.toHaveBeenCalled()
    noteAppSlotRows([{ key: 's1', messages: 1, running: true, queue_depth: 0 }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['stopping', false, true],
    ['queue_depth', 0, 1],
    ['pending_approval', false, true],
  ] as const)('signals when %s moves', (field, before, after) => {
    owners.set('s1', 'spec-builder')
    listed.set('s1', { key: 's1', messages: 2, running: true, [field]: before } as Partial<ChatSlot>)
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotRows([{ key: 's1', messages: 2, running: true, [field]: after } as Partial<ChatSlot>])
    expect(w.onChange).toHaveBeenCalledTimes(1)
  })

  it('signals when needs_full_chat turns on and when it turns off', () => {
    owners.set('s1', 'spec-builder')
    listed.set('s1', { key: 's1', messages: 2, running: false, needs_full_chat: false })
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotRows([{ key: 's1', messages: 2, running: false, needs_full_chat: true }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
    noteAppSlotRows([{ key: 's1', messages: 2, running: false, needs_full_chat: false }])
    expect(w.onChange).toHaveBeenCalledTimes(2)
  })

  it('reads a slot_patch row as stating only the fields it carries', () => {
    owners.set('s1', 'spec-builder')
    listed.set('s1', { key: 's1', messages: 3, running: false })
    const w = watcher()
    createAppSlotPush('spec-builder').watch('s1', w)
    noteAppSlotRows([{ key: 's1', title: 'Renamed', pinned: true }])
    expect(w.onChange).not.toHaveBeenCalled()
    noteAppSlotRows([{ key: 's1', running: true }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
    // The omitted `messages` kept its value: an unchanged full row is quiet.
    noteAppSlotRows([{ key: 's1', messages: 3, running: true }])
    expect(w.onChange).toHaveBeenCalledTimes(1)
  })

  it('signals only the owning app, and ignores rows of unwatched slots', () => {
    owners.set('s1', 'other-app')
    owners.set('s2', 'spec-builder')
    listed.set('s1', { key: 's1', messages: 0 })
    listed.set('s2', { key: 's2', messages: 0 })
    const w1 = watcher()
    const w2 = watcher()
    createAppSlotPush('spec-builder').watch('s1', w1)
    createAppSlotPush('spec-builder').watch('s2', w2)
    noteAppSlotRows([
      { key: 's1', messages: 1 },
      { key: 's2', messages: 0 },
      { key: 's3', messages: 9 },
    ])
    expect(w1.onChange).not.toHaveBeenCalled()
    expect(w2.onChange).not.toHaveBeenCalled()
    noteAppSlotRows(undefined)
    noteAppSlotRows([null as unknown as ChatSlot, { key: 42 } as unknown as ChatSlot])
    expect(w2.onChange).not.toHaveBeenCalled()
  })

  it('forgets the baseline once the last watcher of a slot leaves', () => {
    owners.set('s1', 'spec-builder')
    const push = createAppSlotPush('spec-builder')
    const first = watcher()
    const off = push.watch('s1', first)
    noteAppSlotRows([{ key: 's1', messages: 0 }])
    off()
    // The next watch starts with no baseline, so the same row the old watch saw
    // is a first sight that signals, not a repeat of the old watch's row.
    const second = watcher()
    push.watch('s1', second)
    noteAppSlotRows([{ key: 's1', messages: 0 }])
    expect(second.onChange).toHaveBeenCalledTimes(1)
    expect(first.onChange).toHaveBeenCalledTimes(1)
  })

  describe('declared slot scopes', () => {
    it('with no declaration, signals and reads live only its own slots', () => {
      origins.set('user-tab', 'user')
      owners.set('theirs', 'other-app')
      const push = createAppSlotPush('watcher-app')
      const userTab = watcher()
      const theirs = watcher()
      push.watch('user-tab', userTab)
      push.watch('theirs', theirs)
      setAppSlotPushConnected(true)
      noteAppSlotFrame('chat_done', { slot: 'user-tab' })
      noteAppSlotFrame('chat_done', { slot: 'theirs' })
      expect(userTab.onChange).not.toHaveBeenCalled()
      expect(theirs.onChange).not.toHaveBeenCalled()
      expect(push.connected('user-tab')).toBe(false)
      expect(userTab.onConnection.mock.calls).toEqual([[false]])
    })

    it('under slots:user, signals a user-origin slot and no other', () => {
      origins.set('user-tab', 'user')
      origins.set('cron-tab', 'cron')
      owners.set('theirs', 'other-app')
      origins.set('theirs', 'app')
      const push = createAppSlotPush('watcher-app', ['slots:user'])
      const userTab = watcher()
      const cronTab = watcher()
      const untagged = watcher()
      const theirs = watcher()
      push.watch('user-tab', userTab)
      push.watch('cron-tab', cronTab)
      push.watch('untagged', untagged)
      push.watch('theirs', theirs)
      setAppSlotPushConnected(true)
      for (const slot of ['user-tab', 'cron-tab', 'untagged', 'theirs']) noteAppSlotFrame('chat_done', { slot })
      expect(userTab.onChange).toHaveBeenCalledTimes(1)
      expect(cronTab.onChange).not.toHaveBeenCalled()
      expect(untagged.onChange).not.toHaveBeenCalled()
      expect(theirs.onChange).not.toHaveBeenCalled()
      expect(push.connected('user-tab')).toBe(true)
      expect(push.connected('cron-tab')).toBe(false)
      expect(userTab.onConnection.mock.calls).toEqual([[true]])
    })

    it('reads origin at delivery, so a slot that stops being a user slot goes quiet', () => {
      origins.set('s1', 'user')
      const w = watcher()
      createAppSlotPush('watcher-app', ['slots:user']).watch('s1', w)
      noteAppSlotChanged('s1')
      origins.delete('s1')
      noteAppSlotChanged('s1')
      expect(w.onChange).toHaveBeenCalledTimes(1)
    })

    it.each([['slots:all'], ['*']])('under %s, signals any listed slot and no unlisted one', (scope) => {
      owners.set('theirs', 'other-app')
      listed.set('theirs', { key: 'theirs', messages: 0 })
      const push = createAppSlotPush('watcher-app', [scope])
      const theirs = watcher()
      const unowned = watcher()
      push.watch('theirs', theirs)
      push.watch('unowned', unowned)
      setAppSlotPushConnected(true)
      noteAppSlotFrame('chat_done', { slot: 'theirs' })
      noteAppSlotFrame('chat_done', { slot: 'unowned' })
      expect(theirs.onChange).toHaveBeenCalledTimes(1)
      expect(unowned.onChange).not.toHaveBeenCalled()
      expect(push.connected('theirs')).toBe(true)
      expect(push.connected('unowned')).toBe(false)
    })

    it('does not signal another app\'s slot under slots:app:<name>, which needs that app\'s opt-in', () => {
      owners.set('theirs', 'other-app')
      const push = createAppSlotPush('watcher-app', ['slots:app:other-app'])
      const w = watcher()
      push.watch('theirs', w)
      setAppSlotPushConnected(true)
      noteAppSlotFrame('chat_done', { slot: 'theirs' })
      expect(w.onChange).not.toHaveBeenCalled()
      expect(push.connected('theirs')).toBe(false)
    })

    it('scopes one app\'s declaration to that app\'s watchers', () => {
      origins.set('user-tab', 'user')
      const declared = watcher()
      const plain = watcher()
      createAppSlotPush('declares', ['slots:user']).watch('user-tab', declared)
      createAppSlotPush('plain').watch('user-tab', plain)
      noteAppSlotChanged('user-tab')
      expect(declared.onChange).toHaveBeenCalledTimes(1)
      expect(plain.onChange).not.toHaveBeenCalled()
    })
  })

  describe('grantedEvents', () => {
    it('keeps every declared entry when no approved set is stored', () => {
      expect(grantedEvents(['slots:user', 'chat_done'], null)).toEqual(['slots:user', 'chat_done'])
      expect(grantedEvents(undefined, undefined)).toEqual([])
    })

    it('drops a declared entry the owner has not approved yet', () => {
      expect(grantedEvents(['slots:user', 'chat_done'], ['chat_done'])).toEqual(['chat_done'])
      expect(grantedEvents(['slots:user'], [])).toEqual([])
    })
  })

  it('is fed every decoded frame by the socket router', () => {
    const src = readFileSync(
      path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'hooks', 'useWebSocket.ts'),
      'utf-8',
    )
    const decode = src.indexOf('decodeFrame(e.data)')
    const note = src.indexOf('noteAppSlotFrame(type, data)')
    const router = src.indexOf('switch (type)', decode)
    expect(decode).toBeGreaterThan(-1)
    expect(note).toBeGreaterThan(decode)
    expect(note).toBeLessThan(router)
  })
})
