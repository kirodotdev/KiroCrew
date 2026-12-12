import { describe, it, expect } from 'vitest'
import path from 'node:path'
import { feedNotes } from '../../scripts/lib/releases-fixtures.mjs'

const REPO = path.resolve(__dirname, '../../..')

// Runs the real scripts/feed_release_notes.py over the repo's CHANGELOG.md, so
// it needs python3 (or PYTHON) on PATH. The shipped 0.14.0 section stays
// byte-identical and carries the thread emoji the script writes as a \U escape
// past U+FFFF (#46116): this pins that the reader decodes it, which JSON.parse
// cannot. The Python tests pin the escape itself.
describe('feedNotes', () => {
  it('reads back an emoji the feed writes past U+FFFF', () => {
    expect(feedNotes('0.14.0', REPO)).toContain('\u{1F9F5}')
  })

  it('reads back a section with no emoji', () => {
    expect(feedNotes('0.12.2', REPO)).toMatch(/\S/)
  })
})
