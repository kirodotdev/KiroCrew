import { beforeEach, describe, expect, it, vi } from 'vitest'

const report = vi.fn()
// What the mocked request does, swapped per test: a plain function, so a
// rejection or throw is the request's own failure and not a mock's.
let behave: () => unknown = () => undefined
vi.mock('../api/client', () => ({
  api: {
    reportOnboardingStep: (sent: unknown) => {
      report(sent)
      return behave()
    },
  },
}))

import { reportOnboardingStep } from '../lib/onboardingTelemetry'

describe('reportOnboardingStep', () => {
  beforeEach(() => {
    report.mockReset()
    behave = () => Promise.resolve(undefined)
  })

  it('sends only the step and how it ended', () => {
    reportOnboardingStep({ step: 'start', action: 'skip' })
    expect(report).toHaveBeenCalledWith({ step: 'start', action: 'skip' })
  })

  it('swallows a rejected request', async () => {
    let caught = false
    behave = () => ({
      then: (_ok: unknown, fail: (e: unknown) => void) => {
        caught = true
        fail('offline')
      },
    })
    expect(() => reportOnboardingStep({ step: 'tour', action: 'done' })).not.toThrow()
    await new Promise(r => setTimeout(r, 0))
    expect(caught).toBe(true)
  })

  it('swallows a synchronous throw', () => {
    behave = () => {
      throw 'boom'
    }
    expect(() => reportOnboardingStep({ step: 'import', action: 'skip' })).not.toThrow()
  })
})
