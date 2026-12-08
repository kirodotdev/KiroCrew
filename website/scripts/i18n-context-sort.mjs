#!/usr/bin/env node
/**
 * Put the `entries` of `src/i18n/en.context.json` in key order.
 *
 * Key order gives every description its own place in the file. Two branches that
 * each add one then change different lines and merge without a conflict, unless
 * their keys sort next to each other; at the end of the file every addition
 * would touch the same closing lines. `contextSidecar.test.ts` fails on an entry
 * out of order. Only the order of `entries` changes: every key and value keeps
 * its bytes, and the output is serialized the way the file is written by hand.
 *
 *   npm run i18n:context:sort
 *   npm run i18n:context:sort -- --replay <commit>
 *   npm run i18n:context:sort -- --replay <base>..<tip>
 *
 * `--replay` first applies the entries a commit added, changed or deleted against
 * its parent (or what `<tip>` did since `<base>`), and its `_comment` edit if it
 * made one, to the file as it stands. It
 * resolves the one conflict a branch that appended its entries at the end gets
 * from the key order: take main's side of the file, then replay the branch's own
 * change (website/docs/i18n-catalog.md has the steps). A key the file also changed
 * since that parent, to something else, keeps the file's value: the script names
 * each such key with both values and exits 1, so a person picks the value.
 */
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import { inKeyOrder, replayConflicts, replayEntries, replayRange } from './lib/i18n-context-order.mjs'

const WEBSITE = path.join(path.dirname(fileURLToPath(import.meta.url)), '..')
const FILE = path.join(WEBSITE, 'src', 'i18n', 'en.context.json')
const REPO_PATH = 'website/src/i18n/en.context.json'

/** The sidecar as committed at `revision`. */
function sidecarAt(revision) {
  const text = execFileSync('git', ['show', `${revision}:${REPO_PATH}`], {
    cwd: WEBSITE,
    encoding: 'utf-8',
    maxBuffer: 64 * 1024 * 1024,
  })
  return JSON.parse(text)
}

const args = process.argv.slice(2)
const replay = args[0] === '--replay' && args.length === 2 ? args[1] : null
if (args.length > 0 && !replay) {
  console.error('usage: i18n-context-sort.mjs [--replay <commit> | --replay <base>..<tip>]')
  process.exit(2)
}

const sidecar = JSON.parse(fs.readFileSync(FILE, 'utf-8'))
let conflicts = []
let replayedRange = null
if (replay) {
  replayedRange = replayRange(replay)
  if (!replayedRange) {
    console.error(`--replay needs <commit> or <base>..<tip> (two dots), got ${replay}`)
    process.exit(2)
  }
  const { base, tip } = replayedRange
  const [before, after] = [sidecarAt(base), sidecarAt(tip)]
  // The branch's own `_comment` edit rides along, like its entry changes.
  const comment = side => ({ _comment: side._comment })
  conflicts = [
    ...replayConflicts(comment(sidecar), comment(before), comment(after)),
    ...replayConflicts(sidecar.entries, before.entries, after.entries),
  ]
  sidecar._comment = replayEntries(comment(sidecar), comment(before), comment(after))._comment
  sidecar.entries = replayEntries(sidecar.entries, before.entries, after.entries)
}
const keys = Object.keys(sidecar.entries)
sidecar.entries = inKeyOrder(sidecar.entries)
const ordered = Object.keys(sidecar.entries)
const moved = keys.filter((key, index) => key !== ordered[index]).length
fs.writeFileSync(FILE, `${JSON.stringify(sidecar, null, 2)}\n`)
console.log(`src/i18n/en.context.json: ${keys.length} entries in key order (${moved} moved)`)
if (conflicts.length > 0) {
  const { base, tip } = replayedRange
  const shown = value => (value === undefined ? '(deleted)' : JSON.stringify(value))
  const [count, keeps, setEach] =
    conflicts.length === 1 ? ['a key', 'it keeps', 'Set it'] : [`${conflicts.length} keys`, 'each keeps', 'Set each one']
  console.error(`--replay: the file and ${tip} both changed ${count} since ${base}, so ${keeps} the file's value:`)
  for (const [key, current, changed] of conflicts) {
    console.error(`  ${key}\n    file:   ${shown(current)}\n    ${tip}: ${shown(changed)}`)
  }
  console.error(`${setEach} to the value it should have, then add the file.`)
  process.exitCode = 1
}
