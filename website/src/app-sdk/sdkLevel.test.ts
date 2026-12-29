import { readdirSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { APP_SDK_LEVEL, levelFromPaths } from './sdkLevel'

// Vitest runs from website/; the URL of this module is not a file URL under happy-dom.
const LEVEL_DIR = join(process.cwd(), 'src', 'app-sdk', 'levels')

describe('APP_SDK_LEVEL', () => {
  it('is the highest level file in levels/', () => {
    const numbers = readdirSync(LEVEL_DIR)
      .map((n) => /^([1-9][0-9]*)\.txt$/.exec(n)?.[1])
      .filter((n) => n !== undefined)
      .map(Number)
    expect(numbers.length).toBeGreaterThan(0)
    expect(APP_SDK_LEVEL).toBe(Math.max(...numbers))
  })

  it('takes the highest number whatever order the paths arrive in', () => {
    expect(levelFromPaths(['./levels/93.txt', './levels/91.txt', './levels/92.txt'])).toBe(93)
    expect(levelFromPaths(['./levels/92.txt', './levels/93.txt', './levels/91.txt'])).toBe(93)
  })

  it('ignores names that are not a level and never goes below the floor', () => {
    const floor = levelFromPaths([])
    expect(levelFromPaths([`./levels/0${floor + 1}.txt`, './levels/notes.txt', './levels/999.md'])).toBe(floor)
  })
})
