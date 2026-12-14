// Fail the build when a first-load chunk names an English key the first load does not carry.
//
// Usage:
//   npm run analyze && node scripts/check-en-catalog-split.mjs
//   node scripts/check-en-catalog-split.mjs [path/to/dist]
//
// A build keeps in the first load only the English keys the first load's source
// names, and loads the rest after it (scripts/lib/enCatalogSplit.mjs). The plugin
// decides from a walk of the SOURCE import graph. This gate checks the decision
// against what the build EMITTED: no string in a first-load chunk (the `main`
// entry and its static imports, the set check-bundle-size.mjs totals) may name a
// left-out key, which would render as the bare key on the first screen.
//
// Reads `dist/bundle-report.json` and `dist/en-catalog-split.json`, both written
// only by an analyze build. Exit codes: 1 = a breach; 2/3 = the bundle report is
// missing or malformed; 4 = the split report is missing, malformed or empty;
// 5 = no `main` entry chunk.
import { readFileSync } from 'fs'
import path from 'path'
import { pathToFileURL } from 'url'
import { failGate, firstLoadFiles, loadSummaryOrExit } from './lib/bundleReport.mjs'
import { SPLIT_REPORT_FILE, restKeyIndex, restKeysNamed } from './lib/enCatalogSplit.mjs'

export function main(argv = process.argv.slice(2)) {
  const dist = path.resolve(argv[0] ?? 'dist')
  const summary = loadSummaryOrExit(path.join(dist, 'bundle-report.json'))
  let split
  try {
    split = JSON.parse(readFileSync(path.join(dist, SPLIT_REPORT_FILE), 'utf8'))
  } catch (err) {
    failGate(`cannot read ${path.join(dist, SPLIT_REPORT_FILE)} (${err.message}). The analyze build writes it; re-run \`npm run analyze\`.`, 4)
  }
  if (split?.version !== 1 || !Array.isArray(split.restKeys)) {
    failGate(`${SPLIT_REPORT_FILE} is not a version 1 split report.`, 4)
  }
  // An empty rest means the split did not run, and the gate would pass over an unsplit catalog.
  if (split.restKeys.length === 0) failGate(`${SPLIT_REPORT_FILE} leaves no key out of the first load: the split did not run.`, 4)
  const files = firstLoadFiles(summary)
  if (!files) failGate("no 'main' entry chunk in bundle-report.json.", 5)

  const index = restKeyIndex(split.restKeys)
  const breaches = []
  for (const file of files.filter((f) => f.endsWith('.js'))) {
    for (const k of restKeysNamed(readFileSync(path.join(dist, file), 'utf8'), index)) breaches.push(`${file}: names ${k}`)
  }
  if (breaches.length > 0) {
    failGate(
      `${breaches.length} English catalog split breach(es) on the first load:\n`
        + breaches.slice(0, 40).map((b) => `  ${b}`).join('\n')
        + '\nThe walk in scripts/lib/enCatalogSplit.mjs missed a first-load module; '
        + 'fix the walk rather than listing keys.',
    )
  }
  process.stdout.write(
    `en catalog split: ${split.restKeys.length} keys load after first paint; `
      + `${files.length} first-load chunks name none of them.\n`,
  )
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main()
}
