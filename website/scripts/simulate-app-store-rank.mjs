#!/usr/bin/env node
// Simulate four weeks of the App Store's Recommended order, before and after a
// change to website/src/components/appstore/usageRank.ts, on the published usage
// scores. Used for docs/request-for-change/rfc-app-store-recommended-score-slots.md.
//
//   node scripts/simulate-app-store-rank.mjs [--before <git rev>] [--scores <file>]
//
// "before" is usageRank.ts at --before (default ba32841ff00c, the head of #49220,
// a fixed best-8); "after" is the working tree. Both are the real code, bundled
// with esbuild. --scores defaults to the live https://apps.crew.kiro.dev/usage-scores.json.
//
// Model, deliberately small. Each app's TRUE open rate is its published score.
// One extra app, "new-gem", is better than all of them (0.09) but new, so its
// first score is the catalog mean. Every day 400 browsers each see a first
// screen; a row at position p gets 1 / log2(p + 2) of a view. Each week an app
// gets 100 person-days of use on its own plus 30,000 split by its share of
// views, and its next score is the script's open rate, shrunk toward the mean
// with a 1,000 person-day prior (the uninstall factor is left out). Scores are
// refreshed weekly.
import { execFileSync } from 'node:child_process'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { build } from 'esbuild'

const args = process.argv.slice(2)
const opt = (name, dflt) => {
  const i = args.indexOf(name)
  return i >= 0 ? args[i + 1] : dflt
}
const WEBSITE = resolve(import.meta.dirname, '..')
const FILE = 'src/components/appstore/usageRank.ts'

async function load(source, label) {
  const dir = mkdtempSync(join(tmpdir(), `rank-${label}-`))
  const result = await build({
    stdin: { contents: source, resolveDir: join(WEBSITE, 'src/components/appstore'), loader: 'ts' },
    bundle: true, format: 'esm', platform: 'node', write: false,
  })
  const out = join(dir, 'rank.mjs')
  writeFileSync(out, result.outputFiles[0].text)
  return (await import(out)).rankByUsage
}

const beforeRev = opt('--before', 'ba32841ff00c')
const before = await load(
  execFileSync('git', ['show', `${beforeRev}:website/${FILE}`], { cwd: WEBSITE, encoding: 'utf8' }), 'before')
const after = await load(readFileSync(join(WEBSITE, FILE), 'utf8'), 'after')
const scoresDoc = opt('--scores')
  ? JSON.parse(readFileSync(opt('--scores'), 'utf8'))
  : await (await fetch('https://apps.crew.kiro.dev/usage-scores.json')).json()
const published = scoresDoc.scores

// mulberry32, so a run is repeatable.
function prng(seed) {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const USERS = 400, WEEKS = 4, BASE = 100, EXPOSURE = 30000, PRIOR = 1000, TOP = 10
const truth = { ...published, 'new-gem': 0.09 }
const names = Object.keys(truth)
const mean = names.reduce((s, n) => s + truth[n], 0) / names.length
const apps = names.map(name => ({ name, displayName: name }))
const best8 = Object.keys(published).sort((a, b) => published[b] - published[a]).slice(0, 8)

function run(rank, seed) {
  const rnd = prng(seed)
  let scores = { ...published, 'new-gem': mean }
  const weeks = []
  for (let w = 0; w < WEEKS; w++) {
    const views = Object.fromEntries(names.map(n => [n, 0]))
    for (let d = 0; d < 7; d++) {
      for (let u = 0; u < USERS; u++) {
        const out = rank(apps, { seed: `w${w}d${d}:${seed}:${u}`, scores })
        out.slice(0, TOP).forEach((a, p) => { views[a.name] += 1 / Math.log2(p + 2) })
      }
    }
    const total = names.reduce((s, n) => s + views[n], 0)
    const byScore = [...names].sort((a, b) => scores[b] - scores[a])
    weeks.push({
      top10: byScore.slice(0, TOP),
      best8Share: best8.reduce((s, n) => s + views[n], 0) / total,
      gemRank: byScore.indexOf('new-gem') + 1,
      shown: names.filter(n => views[n] / total >= 0.02).length,
    })
    const next = {}
    for (const n of names) {
      const on = BASE + (EXPOSURE * views[n]) / total
      const q = truth[n]
      // Normal approximation to Binomial(on, q).
      const z = Math.sqrt(-2 * Math.log(rnd() || 1e-12)) * Math.cos(2 * Math.PI * rnd())
      const opened = Math.max(0, on * q + z * Math.sqrt(on * q * (1 - q)))
      next[n] = (opened + PRIOR * mean) / (on + PRIOR)
    }
    scores = next
  }
  return weeks
}

const median = xs => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)]
const pct = x => `${Math.round(x * 100)}%`

// Today there is no weekly refresh, so the scores hold still: how often each
// app is on a browser's first screen over 28 days x 400 browsers.
{
  const order = Object.keys(published).sort((a, b) => published[b] - published[a])
  const real = order.map(name => ({ name, displayName: name })).concat(
    ['new-a', 'new-b', 'new-c', 'new-d'].map(name => ({ name, displayName: name })))
  const freq = rank => {
    const seen = Object.fromEntries(real.map(a => [a.name, 0]))
    for (let d = 0; d < 28; d++) for (let u = 0; u < USERS; u++) {
      for (const a of rank(real, { seed: `d${d}:${u}`, scores: published }).slice(0, TOP)) seen[a.name]++
    }
    return n => pct(seen[n] / (28 * USERS))
  }
  const [fb, fa] = [freq(before), freq(after)]
  console.log('\n## scores held still (no refresh): share of browser-days on the first screen')
  console.log('| score rank | app | score | before | after |')
  console.log('|---|---|---|---|---|')
  for (const i of [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 15, 23, 35]) {
    console.log(`| ${i + 1} | ${order[i]} | ${published[order[i]]} | ${fb(order[i])} | ${fa(order[i])} |`)
  }
  console.log(`| - | an app with no score | - | ${fb('new-a')} | ${fa('new-a')} |`)
}

const RUNS = 20
for (const [label, rank] of [['before', before], ['after', after]]) {
  const runs = Array.from({ length: RUNS }, (_, s) => run(rank, s + 1))
  console.log(`\n## ${label}`)
  console.log('| week | views on the week-0 best 8 | apps with >= 2% of views | new-gem score rank | top 10 by score (run 1) |')
  console.log('|---|---|---|---|---|')
  for (let w = 0; w < WEEKS; w++) {
    const at = runs.map(r => r[w])
    console.log(`| ${w + 1} | ${pct(at.reduce((s, x) => s + x.best8Share, 0) / RUNS)} | ${median(at.map(x => x.shown))} | ${median(at.map(x => x.gemRank))} | ${runs[0][w].top10.join(', ')} |`)
  }
}
