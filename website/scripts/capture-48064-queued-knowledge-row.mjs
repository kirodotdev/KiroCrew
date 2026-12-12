/**
 * Screenshot + assertion for a queued knowledge send's bubble (#48064).
 *
 * A send with a picked knowledge block that waited in the queue is stored with
 * only the envelope mark (`meta.knowledgeEnvelope`) and no `meta.knowledge`.
 * Its text still opens with the injected `[KNOWLEDGE CONTEXT ...]` block, which
 * the bubble must hide. Drives a built SPA with every /api/** call answered from
 * fixtures; exits non-zero when the block shows in the bubble.
 *
 * Usage: node scripts/capture-48064-queued-knowledge-row.mjs [outDir] [distDir] [label]
 */
import { mkdirSync } from 'node:fs'
import { openTranscriptHarness } from './lib/transcript-harness.mjs'

const OUT = process.argv[2] || '../temp-screenshots/48064-queued-knowledge-row'
const DIST = process.argv[3] || undefined
const LABEL = process.argv[4] || 'after'
const SLOT = 'chat-queued-knowledge'
const PROJECT = '/home/user/workspace/KiroCrew'
mkdirSync(OUT, { recursive: true })

// Same shape as useKnowledgeFetch.expandKnowledgeBlock and contentHash.
const block = [
  '[KNOWLEDGE CONTEXT — injected by user from knowledge library]\n',
  '## Release checklist (docs/release.md)\nTag the build, then publish the wheel and the npm package.\n',
  '[END KNOWLEDGE CONTEXT]\n',
].join('\n')
function contentHash(text) {
  let h = 5381
  for (let i = 0; i < text.length; i++) h = ((h << 5) + h + text.charCodeAt(i)) | 0
  return (h >>> 0).toString(36)
}
const head = block.trimEnd()
const mark = { len: head.length, hash: contentHash(head) }
const typed = 'Which step comes after the tag?'

const t0 = Date.now() / 1000 - 600
const slots = [{
  key: SLOT,
  title: 'Release questions',
  running: false,
  last_message: 'Publishing comes next.',
  messages: 3,
  agent: 'kirocrew',
  memory_mode: 'persistent',
  project: PROJECT,
  modified: Math.floor(Date.now() / 1000),
  source_links: [],
  source_links_total: 0,
}]
const detail = {
  running: false,
  has_more: false,
  total: 3,
  queue: [],
  project: PROJECT,
  messages: [
    { role: 'user', ts: t0, content: 'Summarise the release steps.' },
    // The row the drain persists for a send that waited in the queue.
    { role: 'user', ts: t0 + 60, content: block + '\n' + typed, meta: { knowledgeEnvelope: mark, sendId: 's-48064' } },
    { role: 'assistant', ts: t0 + 90, content: 'Publishing comes next: the wheel, then the npm package.' },
  ],
}

const { page, load, close } = await openTranscriptHarness({ slot: SLOT, project: PROJECT, slots, detail, dist: DIST })
let failed = false
for (const theme of ['dark', 'light']) {
  await load(theme, { settle: 2500 })
  const shown = await page.getByText('KNOWLEDGE CONTEXT', { exact: false }).count()
  const ok = shown === 0 && (await page.getByText(typed).count()) > 0
  console.log(ok ? 'PASS' : 'FAIL', LABEL, theme, `knowledge-block-shown=${shown}`)
  failed ||= !ok
  await page.screenshot({ path: `${OUT}/queued-knowledge-row-${LABEL}-${theme}.png` })
  console.log('wrote', `${OUT}/queued-knowledge-row-${LABEL}-${theme}.png`)
}
await close()
process.exit(failed ? 1 : 0)
