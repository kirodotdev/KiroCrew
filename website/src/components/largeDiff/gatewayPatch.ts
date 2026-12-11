/**
 * The gateway engine of the over-budget pair renderer (`PierreFilePair`): the
 * gateway computes the patch of a file it can read (`git diff --no-index` on
 * its side, no browser jsdiff), and the browser only fetches the hunks.
 *
 * A caller passes it only when the pair on screen IS the gateway's pair for
 * that path and base (the panel's clean buffer against HEAD, say): a pair the
 * gateway cannot see (unsaved edits, a transcript's recorded texts) keeps the
 * browser engine.
 */
import { fetchWholePatch, pollFileDiffSummary } from '../../api/fileDiff'
import type { FileDiffBase } from '../../api/fileDiffTypes'

export interface GatewayDiffSource {
  path: string
  base?: FileDiffBase
  slot?: string | null
}

/** The unified patch of `source`, or a rejection when the gateway has no
 *  patch to give (an error reason, a clean file, a media kind); the caller
 *  then falls back to the browser engine. */
export async function computeGatewayPatch(source: GatewayDiffSource, name: string, signal: AbortSignal): Promise<string> {
  const summary = await pollFileDiffSummary({ path: source.path, base: source.base ?? 'head', slot: source.slot, view: 'text' }, { signal })
  // A clean answer for a pair that renders as over budget means the file moved
  // under the pair; the browser engine diffs the texts actually on screen.
  if ((summary.status !== 'modified' && summary.status !== 'untracked') || summary.view !== 'text') {
    throw new Error(`gateway diff unavailable: ${summary.reason ?? summary.status}`)
  }
  return fetchWholePatch(summary.diff_id, name, signal)
}
