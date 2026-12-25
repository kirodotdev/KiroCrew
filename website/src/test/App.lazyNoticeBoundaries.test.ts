import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

// A lazy launch notice whose chunk fails to load (an upgrade that dropped it)
// rejects its import. Suspense does not catch that, so without its own error
// boundary the root boundary replaces the whole dashboard with its crash screen,
// even for a user the notice would never show to.
const APP = readFileSync(join(__dirname, '..', 'App.tsx'), 'utf8')

describe('App lazy launch notices', () => {
  it.each(['KiroSignInNotice', 'KasEngineNotice', 'YoloMigrationNotice', 'KiroCliRemovedNotice'])(
    'mounts %s inside its own error boundary',
    name => {
      const at = APP.indexOf(`<${name}`)
      expect(at).toBeGreaterThan(-1)
      const boundary = APP.lastIndexOf('<ErrorBoundary', at)
      const closed = APP.lastIndexOf('</ErrorBoundary>', at)
      expect(boundary).toBeGreaterThan(-1)
      expect(boundary).toBeGreaterThan(closed)
    },
  )
})
