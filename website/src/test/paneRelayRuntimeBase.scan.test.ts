/**
 * RFC rfc-remote-crew-pane-relay Phase 2b build-check: no SPA call site may build
 * a gateway URL that bypasses the runtime base, or a relayed pane's request escapes
 * the capability prefix and hits the hub instead of the remote.
 *
 * fetch, XMLHttpRequest, WebSocket and EventSource are rebased globally by
 * installBasePathShims (basePath.ts), so a root-relative string there is fine. The
 * transports that NO shim wraps are Worker and SharedWorker: one constructed from
 * a root-absolute or absolute gateway URL string would load from the hub, not under
 * the prefix. A worker built from `new URL(x, import.meta.url)`
 * is safe -- `import.meta.url` already carries the prefix when the bundle is served
 * through the relay. This scan fails on a root-absolute Worker URL literal.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'

function* walkSourceFiles(root: string): Generator<string> {
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    const full = path.join(root, entry.name)
    if (entry.isDirectory()) {
      if (entry.name === 'node_modules') continue
      yield* walkSourceFiles(full)
    } else if (/\.(ts|tsx)$/.test(entry.name)) {
      yield full
    }
  }
}

// Worker / SharedWorker constructed with a string that starts with "/" or an
// absolute http(s)/ws(s) URL -- i.e. not relative to import.meta.url.
const ROOT_ABSOLUTE_WORKER =
  /new\s+(?:Shared)?Worker\s*\(\s*(['"`])(?:\/(?!\/)|https?:|wss?:)/

describe('pane-relay runtime base: no transport bypasses it', () => {
  it('no Worker/SharedWorker is built from a root-absolute gateway URL', () => {
    const offenders: string[] = []
    // vitest runs with the website dir as cwd; scan its src/ tree.
    const srcRoot = path.join(process.cwd(), 'src')
    for (const file of walkSourceFiles(srcRoot)) {
      if (/\.test\.(ts|tsx)$/.test(file) || file.includes(`${path.sep}test${path.sep}`)) continue
      const text = readFileSync(file, 'utf8')
      if (ROOT_ABSOLUTE_WORKER.test(text)) offenders.push(file)
    }
    expect(offenders, `build a worker URL from new URL(x, import.meta.url), not a root-absolute path:\n${offenders.join('\n')}`).toEqual([])
  })
})
