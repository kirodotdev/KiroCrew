/**
 * `GET /api/releases` bodies for the Settings > About harness, produced by
 * running the REAL backend parser over the repo's REAL CHANGELOG.md, and the
 * desktop feed's release notes from the REAL scripts/feed_release_notes.py.
 *
 * Not written by hand and not checked in: that is what makes the shots evidence
 * rather than decoration, and it means the payload cannot drift from the
 * changelog the way a committed copy would. (A committed copy also re-adds the
 * changelog's own prose to the diff, which the brand-name gate reads as new
 * misspellings of the product name.)
 *
 * Used by capture-releases.mjs; feedNotes also by its test.
 */
import { execFileSync } from 'node:child_process'
import { parse } from 'yaml'

/** Scenario name -> `ReleasesPayload`, keyed by the version the build claims. */
export function realReleasePayloads(scenarios = [['real', '0.2.0'], ['prerelease', '0.2.0-rc.1'], ['stable', '0.1.2']]) {
  const py = [
    'import json, pathlib, sys',
    'sys.path.insert(0, "src")',
    'from kiro_crew.changelog import build_release_list',
    'md = pathlib.Path("CHANGELOG.md").read_text()',
    'out = {}',
    `for name, ver in ${JSON.stringify(scenarios)}:`,
    '    rels = build_release_list(md, ver)',
    '    out[name] = {"current_version": ver, "releases": [r._asdict() for r in rels],',
    '                 "stale": any(r.in_progress for r in rels)}',
    'print(json.dumps(out))',
  ].join('\n')
  const raw = execFileSync(process.env.PYTHON || 'python3', ['-c', py], {
    cwd: '..', encoding: 'utf8', maxBuffer: 32 * 1024 * 1024,
  })
  return JSON.parse(raw)
}

/**
 * What scripts/feed_release_notes.py writes into the desktop feed for `version`.
 * It prints a YAML double-quoted scalar, not JSON: an emoji arrives as `\UXXXXXXXX`,
 * which JSON.parse refuses. `root` is the repository checkout; the default is
 * the parent of website/, where the capture scripts run.
 */
export function feedNotes(version, root = '..') {
  return parse(execFileSync(process.env.PYTHON || 'python3', ['scripts/feed_release_notes.py', version], { cwd: root, encoding: 'utf8' }))
}
