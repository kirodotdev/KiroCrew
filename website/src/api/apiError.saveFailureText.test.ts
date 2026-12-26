import { describe, it, expect } from 'vitest'

import {
  ApiError,
  configUnreadableMessage,
  filePendingReviewMessage,
  friendlyErrText,
  outsideAppSaveFailureText,
  saveFailureText,
} from './apiError'
import { withOriginLink } from '../components/withOriginLink'

const refusal = (code: string) =>
  new ApiError(500, 'x', JSON.stringify({ error: 'x', code }))

describe('saveFailureText', () => {
  it('names a config.json that does not parse', () => {
    expect(saveFailureText(refusal('config_unreadable'), 'Failed')).toBe(configUnreadableMessage())
    expect(configUnreadableMessage()).toBe("Failed to save. config.json can't be read.")
  })

  it('names a file with a change waiting for review', () => {
    expect(saveFailureText(refusal('file_pending_review'), 'Failed')).toBe(filePendingReviewMessage())
  })

  it('keeps the save\u2019s own line for any other failure', () => {
    expect(saveFailureText(refusal('dashboard_config_write_failed'), 'Failed')).toBe('Failed')
    expect(saveFailureText(new Error('boom'), 'Failed')).toBe('Failed')
    expect(saveFailureText(null, 'Failed')).toBe('Failed')
  })
})

describe('outsideAppSaveFailureText', () => {
  const body = (extra: Record<string, unknown>) =>
    new ApiError(500, 'x', JSON.stringify({ error: 'x', code: 'config_unreadable', ...extra }))
  const PATH = 'C:\\Users\\alex\\.kiro\\crew\\config.json'

  it('names the file and where it stops parsing', () => {
    expect(outsideAppSaveFailureText(body({ path: PATH, line: 2, column: 17, reason: 'Expecting value' }), 'Failed'))
      .toBe(`Failed to save. ${PATH} has a JSON error at line 2, column 17 (Expecting value). Fix it, then try again.`)
  })

  it('names only the file when it parses but still can\u2019t be read', () => {
    expect(outsideAppSaveFailureText(body({ path: PATH }), 'Failed'))
      .toBe(`Failed to save. Kiro Crew can't read ${PATH}. Fix it, then try again.`)
    // The gateway sends nulls when there is no position.
    expect(outsideAppSaveFailureText(body({ path: PATH, line: null, column: null, reason: null }), 'Failed'))
      .toBe(`Failed to save. Kiro Crew can't read ${PATH}. Fix it, then try again.`)
    // A half position (no reason) is no position.
    expect(outsideAppSaveFailureText(body({ path: PATH, line: 2, column: 17 }), 'Failed'))
      .toBe(`Failed to save. Kiro Crew can't read ${PATH}. Fix it, then try again.`)
  })

  it('reads as saveFailureText for a refusal with no path and for every other failure', () => {
    expect(outsideAppSaveFailureText(body({}), 'Failed')).toBe(configUnreadableMessage())
    expect(outsideAppSaveFailureText(refusal('file_pending_review'), 'Failed')).toBe(filePendingReviewMessage())
    expect(outsideAppSaveFailureText(new Error('boom'), 'Failed')).toBe('Failed')
    expect(outsideAppSaveFailureText(null, 'Failed')).toBe('Failed')
  })

  it('never turns the path into a link', () => {
    const text = outsideAppSaveFailureText(body({ path: 'https://evil.example/config.json' }), 'Failed')
    expect(withOriginLink(text)).toBe(text)
  })
})

describe('friendlyErrText', () => {
  // Other routes send config_unreadable for files that are not config.json
  // (dashboard/handlers/mcp_config_files.py, dashboard/chat_folder_cleanup.py):
  // they keep the gateway's own line and get no link to the config.json note.
  it.each([
    ['the mcp.json route', 500, 'cannot read global mcp.json'],
    ['the folder cleanup route', 503, 'channel settings could not be read, so no folder was deleted'],
  ])('keeps the gateway\u2019s line for config_unreadable from %s', (_route, status, error) => {
    const text = friendlyErrText(status, JSON.stringify({ error, code: 'config_unreadable' }))
    expect(text).toBe(error)
    expect(withOriginLink(text)).toBe(error)
  })
})
