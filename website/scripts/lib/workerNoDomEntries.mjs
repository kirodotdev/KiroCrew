/**
 * Worker bundles resolve packages to entries that do not touch the DOM.
 *
 * A worker bundle is built with the same `browser` export condition as the
 * page, so a package that ships a DOM-only `browser` entry next to a plain one
 * hands the worker code that reads `document` while the module loads. A Web
 * Worker has no `document`: the module throws before it can run, and the worker
 * dies. `decode-named-character-reference` (pulled in by micromark, so by every
 * remark parse) is one: its `browser` entry decodes entities through
 * `document.createElement('i')`, and its `worker` / default entry uses a table.
 *
 * Only worker bundles get this plugin (`worker.plugins` in vite.config.ts); the
 * page keeps the smaller DOM entry. `worker.plugins` runs only when workers are
 * bundled, though: the dev server serves a worker's imports from the page's
 * pre-bundled deps, so `workerNoDomEntriesDevPlugin` points the whole dev
 * server (page and workers) at the same entries.
 */
import path from 'node:path'

/** Package name -> the file inside it that a worker loads. */
export const WORKER_ENTRIES = {
  'decode-named-character-reference': 'index.js',
}

export function workerNoDomEntriesPlugin({ root = process.cwd() } = {}) {
  return {
    name: 'kirocrew-worker-no-dom-entries',
    enforce: 'pre',
    resolveId(id) {
      const file = WORKER_ENTRIES[id]
      if (!file) return null
      // The package's `exports` hide its package.json, so name the file by path.
      return path.join(root, 'node_modules', id, file)
    },
  }
}

/**
 * The dev server's half: an alias, which the dep pre-bundler also honours, so
 * a worker's pre-bundled imports no longer carry the DOM entry. The page shares
 * those pre-bundles and gets the DOM-free entry too, in dev only.
 */
export function workerNoDomEntriesDevPlugin({ root = process.cwd() } = {}) {
  return {
    name: 'kirocrew-worker-no-dom-entries-dev',
    apply: 'serve',
    config: () => ({
      resolve: {
        alias: Object.entries(WORKER_ENTRIES).map(([id, file]) => ({
          find: new RegExp(`^${id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`),
          replacement: path.join(root, 'node_modules', id, file),
        })),
      },
    }),
  }
}
