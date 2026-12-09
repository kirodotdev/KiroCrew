/**
 * A notice that hides during a gateway outage takes its frame with it (#34355).
 *
 * When the element that holds a hidden `ErrorNotice` paints an error look of its
 * own (a danger or warn fill or border), hiding only the notice leaves an empty
 * red or amber box. So that element hides too (`OnlineOnly` with the notice's
 * message), or it is listed here with why: its box says something of its own,
 * or its notice never shows a gateway call's failure and so never hides.
 *
 * shortcut: the scan looks up to 14 lines above the notice for its holding
 * element and knows only the fill and border classes in LOOK; a frame drawn by
 * a component, a style object or a class held in a variable is not seen.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const SRC = join(__dirname, '..')

const LOOK = /(bg-danger|bg-warn|border-danger|border-warn|danger-subtle|warn-subtle|bg-red-|border-red-)/
const OPEN = /<(div|span|section|p|li|motion\.div)\b/g
const CLOSE = /<\/(div|span|section|p|li|motion\.div)>/g

/** Holders whose box says something of its own besides the notice, or whose
 *  notice never hides offline. */
const ALLOWED: Record<string, string> = {
  'pages/ArtifactDetailPage.tsx': 'the "local changes not yet published" banner: its own sentence and Snapshot stay',
  'components/VoiceStatusBar.tsx': 'a mic or transcription error in its own words with no report: nothing records it as a gateway failure, so the notice, its bar and the kept-recording buttons stay offline',
}

export function shells(text: string): number[] {
  const lines = text.split('\n')
  const found: number[] = []
  lines.forEach((line, i) => {
    if (!/<ErrorNotice(?![A-Za-z])/.test(line)) return
    if (/^\s*(\*|\/\/)/.test(line)) return
    let depth = 0
    for (let j = i - 1; j >= Math.max(0, i - 14); j--) {
      const t = lines[j]
      if (/^\s*(\*|\/\/|\{\/\*)/.test(t)) continue
      depth += (t.match(CLOSE) ?? []).length
      const opens = (t.match(OPEN) ?? []).length - (t.match(/\/>/g) ?? []).length
      if (opens > 0) {
        if (depth === 0) {
          if (LOOK.test(t) && !t.includes('OnlineOnly')) found.push(i + 1)
          return
        }
        depth -= opens
      }
    }
  })
  return found
}

function sources(): string[] {
  return (readdirSync(SRC, { recursive: true }) as string[])
    .map(p => p.split('\\').join('/'))
    .filter(p => p.endsWith('.tsx') && !p.includes('.test.') && !p.includes('/stories/'))
}

describe('a hidden notice leaves no empty error frame', () => {
  it('every error-styled holder of a hidden notice hides with it', () => {
    const found: Record<string, number[]> = {}
    for (const file of sources()) {
      if (file in ALLOWED) continue
      const hits = shells(readFileSync(join(SRC, file), 'utf8'))
      if (hits.length) found[file] = hits
    }
    expect(found).toEqual({})
  })

  it('finds a red holder around a hidden notice, and not one wrapped', () => {
    expect(shells('<div className="bg-danger/10">\n  <ErrorNotice message={e} />\n</div>')).toEqual([2])
    expect(shells('<OnlineOnly message={e}><div className="bg-danger/10">\n  <ErrorNotice message={e} />\n</div></OnlineOnly>')).toEqual([])
    expect(shells('<div className="flex gap-2">\n  <ErrorNotice message={e} />\n</div>')).toEqual([])
  })
})
