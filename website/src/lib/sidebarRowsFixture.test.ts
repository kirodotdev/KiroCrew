/**
 * The person's session list against the fixture the desktop agent's roster is
 * checked against too (test/fixtures/sidebar_rows.json): the chat page's surface
 * filter, then `crewModeView`, as the sidebar applies them.
 */
import { describe, expect, it } from 'vitest'
import fixture from '../../../test/fixtures/sidebar_rows.json'
import { turnOffCrewModeAsLts } from '../test/crewModeOff'
import { isChatPageSurface } from '../utils/channelOrigin'
import { crewModeView, mateThreadsHidingSessions } from './crewMode'

interface Row {
  key: string; mode?: string; surface?: string; crew_root?: string; crew_mode_root?: boolean
  mate_root?: string; bot_sessions_listed?: boolean; slack_list_hidden?: boolean
  pending_approval?: boolean; needs_input?: boolean
}

describe('the shared sidebar rows fixture', () => {
  for (const c of (fixture as { cases: { name: string; lts: boolean; rows: Row[]; expected: string[] }[] }).cases) {
    it(c.name, () => {
      if (c.lts) turnOffCrewModeAsLts()
      const page = c.rows.filter(r => isChatPageSurface(r.surface ?? r.mode))
      expect(crewModeView(page, false, mateThreadsHidingSessions(c.rows)).map(r => r.key)).toEqual(c.expected)
    })
  }
})
