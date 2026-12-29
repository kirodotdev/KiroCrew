import { act } from '@testing-library/react'

/**
 * Wait for a closed Radix menu, context menu, select or dialog to hand focus back.
 *
 * Radix restores focus on a zero-delay timer after the closed content unmounts. A
 * test that ends before that timer lets the restore land in the next test, where it
 * blurs or steals whatever that test focused; integration/setup.ts fails such a
 * test. Timers of equal delay run in the order they were set, so this one runs
 * after the restore the test's own close scheduled.
 */
export async function waitForMenuFocusRestore(): Promise<void> {
  await act(() => new Promise<void>((resolve) => { setTimeout(resolve, 0) }))
}
