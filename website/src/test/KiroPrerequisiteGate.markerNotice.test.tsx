/**
 * SetupMarkerWriteNotice: when a Dismiss sticks and when a new failure shows the
 * notice again. The gate's own marker-write flow is in
 * KiroPrerequisiteGate.agentChoice.test.tsx.
 */
import { fireEvent, screen } from '@testing-library/react'
import { useLayoutEffect, useRef } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { SetupMarkerWriteNotice } from '../components/KiroPrerequisiteGate'
import { renderWithProviders } from './helpers'

const NOTICE = 'kiro-gate-marker-write-error'

function Notice({ failed }: { failed: boolean }) {
  return <SetupMarkerWriteNotice failed={failed} retrying={false} message={null} onRetry={() => {}} />
}

/** Presses Dismiss once, in a layout effect: right after the commit that first
 *  shows the notice, before any passive effect of that commit runs. */
function DismissOnShow({ failed, onPress }: { failed: boolean; onPress: () => void }) {
  const pressed = useRef(false)
  useLayoutEffect(() => {
    const dismiss = screen.queryByRole('button', { name: 'Dismiss' })
    if (dismiss && !pressed.current) {
      pressed.current = true
      onPress()
      dismiss.click()
    }
  })
  return <Notice failed={failed} />
}

describe('SetupMarkerWriteNotice', () => {
  it('keeps the notice dismissed when the Dismiss lands right after the commit that shows it', () => {
    const onPress = vi.fn()
    const view = renderWithProviders(<DismissOnShow failed={false} onPress={onPress} />)
    view.rerender(<DismissOnShow failed onPress={onPress} />)
    expect(onPress).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('shows the notice again for a new failure, not for a re-render of the same one', () => {
    const view = renderWithProviders(<Notice failed />)
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId(NOTICE)).toBeNull()
    view.rerender(<Notice failed />)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
    view.rerender(<Notice failed={false} />)
    view.rerender(<Notice failed />)
    expect(screen.getByTestId(NOTICE)).toBeInTheDocument()
  })
})
