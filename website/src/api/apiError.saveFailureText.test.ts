import { describe, it, expect } from 'vitest'

import {
  ApiError,
  configUnreadableMessage,
  filePendingReviewMessage,
  friendlyErrText,
  saveFailureText,
} from './apiError'
import { withOriginLink } from '../components/withOriginLink'

const refusal = (code: string) =>
  new ApiError(500, 'x', JSON.stringify({ error: 'x', code }))

describe('saveFailureText', () => {
  it('names a config.json that does not parse', () => {
    expect(saveFailureText(refusal('config_unreadable'), 'Failed')).toBe(configUnreadableMessage())
    expect(configUnreadableMessage()).toBe("config.json can't be read, so nothing was saved.")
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
