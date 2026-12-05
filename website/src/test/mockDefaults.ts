import { vi } from 'vitest'

type AnyMock = ReturnType<typeof vi.fn>

/**
 * Takes the answer every mock on `holder` has now (its factory default) and returns
 * a function that puts each mock back on it, with no calls recorded. Call that in
 * `beforeEach`: `vi.clearAllMocks()` keeps an answer an earlier test set, and
 * `vi.resetAllMocks()` drops a default written as `vi.fn().mockResolvedValue(x)`.
 */
export function captureMockDefaults(holder: object): () => void {
  const defaults = Object.values(holder)
    .filter((value): value is AnyMock => vi.isMockFunction(value))
    .map(mock => [mock, mock.getMockImplementation()] as const)
  return () => {
    for (const [mock, answer] of defaults) {
      mock.mockReset()
      if (answer) mock.mockImplementation(answer)
    }
  }
}
