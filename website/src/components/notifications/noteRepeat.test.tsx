/** A note an app said again: its frame counts on the listed row, and the row, the feed and
 *  the detail panel say how often; the detail panel mutes its kind. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import '../../i18n/all'
import { api } from '../../api/client'
import reducer, { addNotification, noteRepeated } from '../../store/notificationsSlice'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import type { Notification } from '../../types'
import NotificationDetailPanel from './NotificationDetailPanel'
import { noteRepeat, repeatText } from './noteRepeat'

const NOTE: Notification = { kind: 'app', ts: '2026-01-01T00:00:00+00:00', title: 'Files cannot sign in', body: '', channel: 'files.signin', source: 'files' }
const AT = '2026-01-01T00:20:00+00:00'

afterEach(() => vi.restoreAllMocks())

describe('a repeated note', () => {
  it('counts on the listed row and on no other', () => {
    let state = reducer(undefined, addNotification(NOTE))
    state = reducer(state, noteRepeated({ ts: 'gone', repeats: 2, repeated_at: AT }))
    state = reducer(state, noteRepeated({ ts: NOTE.ts, repeats: 'x', repeated_at: AT }))
    expect(state.items[0].repeats).toBeUndefined()
    state = reducer(state, noteRepeated({ ts: NOTE.ts, repeats: 4, repeated_at: AT }))
    expect(state.items).toHaveLength(1)
    expect(state.items[0]).toMatchObject({ repeats: 4, repeated_at: AT })
  })

  it('says how often and when last, and nothing for a note said once or a malformed row', () => {
    const now = Date.parse(AT) + 120_000
    expect(repeatText({ ...NOTE, repeats: 4, repeated_at: AT }, now)).toBe('4 times · 2m ago')
    expect(repeatText(NOTE, now)).toBe('')
    expect(noteRepeat(1, AT)).toEqual({})
    expect(noteRepeat(3, 'never')).toEqual({})
  })

  it('is counted in the detail panel, which mutes its kind', async () => {
    const mute = vi.spyOn(api, 'muteNotificationKind').mockResolvedValue({ ok: true })
    const n = { ...NOTE, repeats: 4, repeated_at: AT }
    renderWithProviders(<NotificationDetailPanel n={n} onClose={vi.fn()} />, { store: createTestStore() })
    expect(screen.getByTestId('notif-repeats')).toHaveTextContent('4 times · ')
    fireEvent.click(screen.getByTestId('mute-note-kind'))
    expect(await screen.findByTestId('note-kind-muted')).toHaveTextContent('notifications like “Files cannot sign in”')
    expect(mute).toHaveBeenCalledWith(NOTE.ts)
    expect(screen.queryByTestId('mute-note-kind')).toBeNull()
  })
})
