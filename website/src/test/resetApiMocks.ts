import { vi } from 'vitest'

/** Every mocked api call drops the answers an earlier test gave it, so each test
 *  starts from its own file's and block's `beforeEach` and from nothing else. The
 *  other mocks (a fake canvas, a module's own fakes) keep their implementations. */
export function resetApiMocks(api: object): void {
  for (const fn of Object.values(api)) if (vi.isMockFunction(fn)) fn.mockReset()
}
