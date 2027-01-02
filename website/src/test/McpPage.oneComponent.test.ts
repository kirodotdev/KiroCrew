/** Customize and Settings show one MCP Servers page, not two copies kept alike by hand. */
import { readdirSync, readFileSync } from 'node:fs'
import { basename, join, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = resolve(__dirname, '..')
const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
  .filter(p => /\.tsx?$/.test(p) && !/\.test\.tsx?$/.test(p) && !/(^|[\\/])test[\\/]/.test(p))
  .map(p => [basename(p), readFileSync(join(SRC, p), 'utf8')] as const)
const importers = (module: string) => files
  .filter(([, source]) => new RegExp(`(?:from\\s|import\\()\\s*'\\.[\\w./-]*/${module}'`).test(source))
  .map(([name]) => name)
  .sort()

describe('the MCP Servers page in Customize and in Settings', () => {
  it('is the same component in both places', () => {
    expect(importers('McpPage')).toEqual(['CapabilitiesPage.tsx', 'ConnectionsMcpPanel.tsx'])
  })

  it.each(['McpTab', 'McpBrowse', 'McpManagement'])('is the only page that shows %s', module => {
    expect(importers(module)).toEqual(['McpPage.tsx'])
  })
})
