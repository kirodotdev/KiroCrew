import { describe, expect, it } from 'vitest'

import type { PullRequestCheck, PullRequestSource, PullRequestStatus } from '../types'
import { selectedSourceStatus } from '../components/PullRequestPanel'

// The selected tab's CI must be the one the backend projects into the chip cache
// for the same payload (`status_from_full_payload`): for GitLab the pipeline
// aggregate (`ciStatus`), not the per-job buckets.

function job(name: string, bucket: PullRequestCheck['bucket'], status: string): PullRequestCheck {
  return { name, workflow: 'test', status, conclusion: status, bucket, url: '', startedAt: '', completedAt: '' }
}

const gitlabMr = {
  provider: 'gitlab',
  url: 'https://gitlab.com/acme/service/-/merge_requests/7',
  state: 'opened',
  draft: false,
  checks: [],
  partialSections: [],
  failedSections: [],
} as PullRequestSource

// The chip cache's entry for the URL (the sidebar chip and unselected tabs read it).
function cachedFor(ci: PullRequestStatus['ci']): PullRequestStatus {
  return { state: 'open', ci, mergeable: 'mergeable', mergeStateStatus: 'clean' }
}

describe('selected GitLab tab CI glyph', () => {
  it('reads passed for a pipeline whose only red job is allow_failure', () => {
    // GitLab folds an allow_failure job's failure into a `success` pipeline.
    const source = {
      ...gitlabMr,
      ciStatus: 'passed',
      checks: [job('unit', 'passed', 'SUCCESS'), job('lint (allowed to fail)', 'failed', 'FAILED')],
    } as PullRequestSource
    const cached = cachedFor('passed')
    expect(selectedSourceStatus(source, cached).ci).toBe(cached.ci)
  })

  it('reads failed for a failed pipeline whose failing job is past the jobs read', () => {
    // The jobs read stopped at its page limit: the failing job is past it.
    const source = {
      ...gitlabMr,
      ciStatus: 'failed',
      checks: [job('unit', 'passed', 'SUCCESS'), job('lint', 'passed', 'SUCCESS')],
      partialSections: ['checks'],
    } as PullRequestSource
    const cached = cachedFor('failed')
    expect(selectedSourceStatus(source, cached).ci).toBe(cached.ci)
  })

  it('still rolls up the checks for a provider with no aggregate', () => {
    const source = {
      ...gitlabMr,
      provider: 'github',
      state: 'OPEN',
      checks: [job('unit', 'passed', 'COMPLETED'), job('e2e', 'failed', 'COMPLETED')],
    } as PullRequestSource
    expect(selectedSourceStatus(source, cachedFor('passed')).ci).toBe('failed')
  })

  it('reads failed for a failed pipeline whose jobs read failed, not the cached running', () => {
    // The jobs read failed (`checks` empty); the kept chip glyph is older.
    const source = {
      ...gitlabMr,
      ciStatus: 'failed',
      checks: [],
      partialSections: ['checks'],
      failedSections: ['checks'],
    } as PullRequestSource
    expect(selectedSourceStatus(source, cachedFor('running')).ci).toBe('failed')
  })

  it('rolls up the checks when the aggregate is not a value the tab draws', () => {
    // A plugin may stamp any string; only the three glyph values are read.
    const source = {
      ...gitlabMr,
      ciStatus: 'success',
      checks: [job('unit', 'passed', 'SUCCESS'), job('e2e', 'pending', 'RUNNING')],
    } as PullRequestSource
    expect(selectedSourceStatus(source, cachedFor('passed')).ci).toBe('running')
  })
})
