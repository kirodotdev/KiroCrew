import { vi } from 'vitest'

type AnyMock = ReturnType<typeof vi.fn>
type Answer = Parameters<AnyMock['mockImplementation']>[0]

const probe: Answer = () => undefined

/**
 * The answer `mock` gives on every call. `getMockImplementation()` reports it only
 * while no one-shot answer is queued; with one queued it reports that one instead.
 * Swapping in a probe tells the two apart without calling the mock, and with
 * nothing queued the swap leaves the mock as it was.
 */
function persistentAnswer(mock: AnyMock): Answer | undefined {
  const answer = mock.getMockImplementation()
  mock.mockImplementation(probe)
  const queued = mock.getMockImplementation() !== probe
  if (queued) {
    // The probe stays as the mock's answer; the throw keeps the caller from relying on it.
    throw new Error(`captureMockDefaults: ${mock.getMockName()} has a one-shot answer queued, which a restore would `
      + 'give on every call. Write its default as vi.fn(impl) or with a persistent setter.')
  }
  mock.mockImplementation(answer as Answer)
  return answer
}

/**
 * Takes the answer every mock on `holder` has now (its factory default) and returns
 * a function that puts each mock back on it, with no calls recorded. Call that in
 * `beforeEach`: `vi.clearAllMocks()` keeps an answer an earlier test set, and
 * `vi.resetAllMocks()` drops a default written as `vi.fn().mockResolvedValue(x)`.
 * A mock with a one-shot answer queued at capture is refused, because its persistent
 * answer cannot be read past the queue; the refusal leaves that mock answering
 * `undefined`, so the throw is meant to fail the file's setup, not to be caught.
 */
export function captureMockDefaults(holder: object): () => void {
  const defaults = Object.values(holder)
    .filter((value): value is AnyMock => vi.isMockFunction(value))
    .map(mock => [mock, persistentAnswer(mock)] as const)
  return () => {
    for (const [mock, answer] of defaults) {
      mock.mockReset()
      if (answer) mock.mockImplementation(answer)
    }
  }
}
